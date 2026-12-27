"""Word adapter: read a .docx file into a Markdown snapshot with anchors and comments."""

import io
import logging
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path

import docx
from docx.oxml.ns import qn
from docx.oxml.xmlchemy import BaseOxmlElement
from docx.text.paragraph import Paragraph

from prdrift.config import configure_logging
from prdrift.domain.models import Anchor, DocComment, Snapshot
from prdrift.domain.requirements import collapse_whitespace
from prdrift.domain.snapshot import add_open_heading, compute_sha256

logger = logging.getLogger(__name__)

# python-docx has no public API for tracked changes, comment positions or the cells of a table
# row without merged-cell repeats, and it skips content controls without a word, so this module
# reads the XML itself.
TEXT_TAG = qn("w:t")
# Tabs and line breaks inside a paragraph; each becomes a space.
BREAK_TAGS = (qn("w:tab"), qn("w:br"), qn("w:cr"))
COMMENT_START_TAG = qn("w:commentRangeStart")
PARAGRAPH_TAG = qn("w:p")
TABLE_TAG = qn("w:tbl")
ROW_TAG = qn("w:tr")
CELL_TAG = qn("w:tc")
# A picture, chart or shape placed in the text.
DRAWING_TAG = qn("w:drawing")
TEXT_BOX_TAG = qn("w:txbxContent")
# A content control: a fill-in field of a template. It can hold a few words of a paragraph, or
# whole paragraphs, tables, rows and cells.
CONTROL_TAG = qn("w:sdt")
CONTROL_CONTENT_TAG = qn("w:sdtContent")
# The old place of text moved with tracked changes. The new place is <w:moveTo>.
MOVED_AWAY_TAG = qn("w:moveFrom")
# Content stored twice: <mc:Choice> for new programs, <mc:Fallback> for old ones.
# python-docx does not know the "mc" and "wps" prefixes, so qn() cannot build these names.
MARKUP_COMPATIBILITY = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
CHOICE_TAG = MARKUP_COMPATIBILITY + "Choice"
FALLBACK_TAG = MARKUP_COMPATIBILITY + "Fallback"
# From <w:drawing> to a single shape; a group of shapes or a picture has another last element.
SINGLE_SHAPE_PATH = (
    f"*/{qn('a:graphic')}/{qn('a:graphicData')}/"
    "{http://schemas.microsoft.com/office/word/2010/wordprocessingShape}wsp"
)
# Bullet signs that converted documents sometimes keep inside the text of a list item.
# A plain "-" is not here: it can be part of the meaning, as in "-5%".
BULLET_SIGNS = "•◦▪▫●○■□‣⁃·"


def describe_figure(drawing_element: BaseOxmlElement) -> str:
    """Return a placeholder line for a picture, e.g. "[Figure: Fig. 1 (image3.jpg) — not transcribed]".

    Pictures are not read yet (ADR-0011 turns them into text later); the placeholder tells the
    reader and the model that a figure was here.
    """
    # <wp:docPr> holds the picture's file name and its alt text (descr), often the caption.
    properties = next(drawing_element.iter(qn("wp:docPr")), None)
    alt_text = properties.get("descr", "") if properties is not None else ""
    file_name = properties.get("name", "") if properties is not None else ""
    if alt_text and file_name:
        label = f"{alt_text} ({file_name})"
    else:
        label = alt_text or file_name or "no caption"
    return f"[Figure: {label} — not transcribed]"


def is_text_box(drawing_element: BaseOxmlElement) -> bool:
    """Return True if the drawing is one shape with text in it, not a picture or a diagram."""
    shape = drawing_element.find(SINGLE_SHAPE_PATH)
    return shape is not None and next(shape.iter(TEXT_BOX_TAG), None) is not None


def is_ignored_control(control_element: BaseOxmlElement) -> bool:
    """Return True for a control nobody filled in and for an automatic table of contents."""
    properties = control_element.find(qn("w:sdtPr"))
    if properties is None:
        return False
    # Word sets this mark while the control shows its hint ("Click or tap here to enter text").
    hint_mark = properties.find(qn("w:showingPlcHdr"))
    if hint_mark is not None and hint_mark.get(qn("w:val")) not in ("0", "false", "off"):
        return True
    # A table of contents repeats every heading, so a quote could get its anchor there.
    gallery = properties.find(f"{qn('w:docPartObj')}/{qn('w:docPartGallery')}")
    return gallery is not None and gallery.get(qn("w:val")) == "Table of Contents"


def is_second_copy(fallback_element: BaseOxmlElement) -> bool:
    """Return True if the main copy (<mc:Choice>) has text or a drawing that we can read.

    For some emoji the main copy is only a character code, and the text is in the fallback.
    """
    alternatives = fallback_element.getparent()
    return any(
        next(choice.iter(TEXT_TAG, DRAWING_TAG), None) is not None
        for choice in alternatives.iterchildren(CHOICE_TAG)
    )


def is_ignored(element: BaseOxmlElement) -> bool:
    """Return True if the element is inside a part of the document that must not be read."""
    for ancestor in element.iterancestors(MOVED_AWAY_TAG, FALLBACK_TAG, CONTROL_TAG):
        if ancestor.tag == MOVED_AWAY_TAG:
            return True
        if ancestor.tag == FALLBACK_TAG and is_second_copy(ancestor):
            return True
        if ancestor.tag == CONTROL_TAG and is_ignored_control(ancestor):
            return True
    return False


def iter_through_controls(parent: BaseOxmlElement, *tags: str) -> Iterator[BaseOxmlElement]:
    """Yield the children with these tags in document order, also from content controls."""
    for child in parent.iterchildren(*tags, CONTROL_TAG, CONTROL_CONTENT_TAG):
        if child.tag in tags:
            yield child
        else:
            yield from iter_through_controls(child, *tags)


def get_visible_text(paragraph_element: BaseOxmlElement) -> str:
    """Return the text Word shows in a paragraph, tracked insertions and figure placeholders included.

    Text deleted with tracked changes is stored as <w:delText>, not <w:t>, so it is skipped.
    The text of a text box belongs to the paragraph that holds the box.
    """
    pieces = []
    current_paragraph = paragraph_element
    for element in paragraph_element.iter(TEXT_TAG, DRAWING_TAG, *BREAK_TAGS):
        if is_ignored(element):
            continue
        # A text box has its own paragraphs: a space keeps their text apart from the text around.
        parent_paragraph = next(element.iterancestors(PARAGRAPH_TAG))
        if parent_paragraph is not current_paragraph:
            pieces.append(" ")
            current_paragraph = parent_paragraph
        if element.tag == TEXT_TAG:
            pieces.append(element.text or "")
        elif element.tag == DRAWING_TAG:
            # The text of a text box is read on its own, so the box needs no placeholder.
            if not is_text_box(element):
                pieces.append(" " + describe_figure(element) + " ")
        else:
            pieces.append(" ")
    return collapse_whitespace("".join(pieces))


def get_comment_ids(paragraph_element: BaseOxmlElement) -> list[str]:
    """Return the ids of comments that start in this paragraph (<w:commentRangeStart w:id=...>)."""
    return [mark.get(qn("w:id")) for mark in paragraph_element.iter(COMMENT_START_TAG)]


def get_heading_level(paragraph: Paragraph) -> int | None:
    """Return 1 for "Title", N for "Heading N", and None for any other style."""
    style_name = paragraph.style.name if paragraph.style else ""
    if style_name == "Title":
        return 1
    if style_name.startswith("Heading "):
        level = style_name.removeprefix("Heading ")
        if level.isdigit():
            return int(level)
    return None


def is_list_item(paragraph: Paragraph) -> bool:
    """Return True for a list style ("List Paragraph", "List Bullet"...) or own list numbering."""
    style_name = paragraph.style.name if paragraph.style else ""
    if style_name.startswith("List"):
        return True
    # Google Docs and LibreOffice keep the "Normal" style and add <w:numPr> to the paragraph.
    paragraph_properties = paragraph._p.pPr
    if paragraph_properties is None or paragraph_properties.numPr is None:
        return False
    # type: ignore: python-docx types the child elements of <w:pPr> as untyped descriptors.
    list_id = paragraph_properties.numPr.numId  # type: ignore[attr-defined]
    # numId 0 is Word's way to switch numbering off for this paragraph.
    return list_id is not None and list_id.val != 0


def get_list_level(paragraph: Paragraph) -> int:
    """Return the nesting level of a list item: 0 for the top level, 1 for one step in, etc."""
    paragraph_properties = paragraph._p.pPr
    if paragraph_properties is None or paragraph_properties.numPr is None:
        return 0
    # <w:ilvl w:val="1"/> next to the list id; Word leaves it out for the top level.
    level = paragraph_properties.numPr.ilvl  # type: ignore[attr-defined]  # untyped, as above
    return level.val if level is not None else 0


def get_cell_paragraphs(cell_element: BaseOxmlElement) -> list[BaseOxmlElement]:
    """Return the paragraphs of a table cell, those of nested tables included.

    Paragraphs of a text box are left out: get_visible_text() reads them with the paragraph that
    holds the box.
    """
    return [
        paragraph
        for paragraph in cell_element.iter(PARAGRAPH_TAG)
        if next(paragraph.iterancestors(TEXT_BOX_TAG), None) is None
    ]


def read_table_row(row_element: BaseOxmlElement) -> tuple[list[str], list[str], int]:
    """Return the cell texts, the comment ids and the paragraph count of one table row."""
    cell_texts = []
    comment_ids = []
    paragraph_count = 0
    # row.cells repeats merged cells; the raw <w:tc> list has every cell exactly once.
    for cell_element in iter_through_controls(row_element, CELL_TAG):
        cell_paragraphs = get_cell_paragraphs(cell_element)
        paragraph_count += len(cell_paragraphs)
        paragraph_texts = [get_visible_text(paragraph) for paragraph in cell_paragraphs]
        cell_texts.append(" ".join(text for text in paragraph_texts if text))
        for paragraph in cell_paragraphs:
            comment_ids.extend(get_comment_ids(paragraph))
    return cell_texts, comment_ids, paragraph_count


def read_docx_snapshot(path: Path) -> Snapshot:
    """Convert a .docx file into an immutable Snapshot."""
    # Read the file once: the hash and the text must come from the same bytes.
    file_bytes = path.read_bytes()
    try:
        document = docx.Document(io.BytesIO(file_bytes))
    # A .docx is a zip archive with fixed parts inside. Not a zip at all (a renamed or cut file)
    # gives BadZipFile; a zip without those parts gives KeyError. Both are bad input, not a bug,
    # so the CLI shows one line instead of a traceback.
    except (zipfile.BadZipFile, KeyError) as error:
        raise ValueError(f"{path.name} is not a valid .docx file: {error}") from error

    blocks: list[str] = []
    anchors: list[Anchor] = []
    anchor_id_by_comment_id: dict[str, str] = {}
    # Open headings as (level, text), from the top down (see add_open_heading()).
    open_headings: list[tuple[int, str]] = []
    # Counts every paragraph of the body, table cells included, written to the snapshot or not.
    paragraph_index = 0

    def add_block(block: str, first_paragraph_index: int, comment_ids: list[str]) -> None:
        """Append one Markdown block with its anchor; comments starting in it point to it."""
        anchor_id = f"p-{first_paragraph_index:04d}"
        anchors.append(
            Anchor(
                anchor_id=anchor_id,
                paragraph_index=first_paragraph_index,
                heading_path=tuple(heading_text for _, heading_text in open_headings),
                # Blocks are separated by one blank line, so block number k starts at line 2k - 1.
                snapshot_line=2 * len(blocks) + 1,
            )
        )
        blocks.append(block)
        for comment_id in comment_ids:
            anchor_id_by_comment_id.setdefault(comment_id, anchor_id)

    # Paragraphs and tables in document order.
    for element in iter_through_controls(document.element.body, PARAGRAPH_TAG, TABLE_TAG):
        if element.tag == PARAGRAPH_TAG:
            text = get_visible_text(element)
            comment_ids = get_comment_ids(element)
            current_index = paragraph_index
            paragraph_index += 1
            if not text:
                continue
            paragraph = Paragraph(element, document)
            heading_level = get_heading_level(paragraph)
            if heading_level is not None:
                open_headings = add_open_heading(open_headings, heading_level, text)
                add_block("#" * heading_level + " " + text, current_index, comment_ids)
            elif is_list_item(paragraph):
                # "•Item" → "Item"; a paragraph made only of a bullet sign keeps its text.
                item_text = text.lstrip(BULLET_SIGNS).lstrip() or text
                # Two spaces per level make a nested Markdown list.
                indent = "  " * get_list_level(paragraph)
                add_block(indent + "- " + item_text, current_index, comment_ids)
            else:
                add_block(text, current_index, comment_ids)
        else:
            # One table row = one line "| cell | cell |", so a quote from a row has one anchor.
            for row in iter_through_controls(element, ROW_TAG):
                cell_texts, comment_ids, paragraph_count = read_table_row(row)
                current_index = paragraph_index
                paragraph_index += paragraph_count
                if any(cell_texts):
                    add_block("| " + " | ".join(cell_texts) + " |", current_index, comment_ids)

    markdown = "\n\n".join(blocks) + "\n"

    comments = tuple(
        DocComment(
            comment_id=str(comment.comment_id),
            author=comment.author,
            text=collapse_whitespace(comment.text),
            # None when the commented paragraph is empty or the start mark is missing.
            anchor_id=anchor_id_by_comment_id.get(str(comment.comment_id)),
        )
        for comment in document.comments
    )

    logger.debug("Read %s: %d blocks, %d comments", path.name, len(anchors), len(comments))
    return Snapshot(
        source_kind="docx",
        source_name=path.name,
        source_hash=compute_sha256(file_bytes),
        content_hash=compute_sha256(markdown.encode("utf-8")),
        markdown=markdown,
        anchors=tuple(anchors),
        comments=comments,
    )


def main() -> None:
    """Print the snapshot of the .docx file given on the command line."""
    configure_logging()
    if len(sys.argv) != 2:
        sys.exit("Usage: python -m prdrift.adapters.documents.docx_reader <file.docx>")
    path = Path(sys.argv[1])
    if not path.is_file():
        sys.exit(f"File not found: {path}")

    # Windows writes redirected output (> file.md) in the ANSI code page, which has no Cyrillic or
    # Hebrew letters; UTF-8 works for every language.
    # A stream replaced by an IDE or a test may have no reconfigure(); it stays as it is.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    snapshot = read_docx_snapshot(path)
    print(snapshot.markdown)
    print("Anchors:")
    for anchor in snapshot.anchors:
        print(
            f"  {anchor.anchor_id}  line {anchor.snapshot_line}  {' > '.join(anchor.heading_path)}"
        )
    print("Comments:")
    for comment in snapshot.comments:
        print(f"  [{comment.anchor_id}] {comment.author}: {comment.text}")


if __name__ == "__main__":
    main()
