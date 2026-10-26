"""Word adapter: read a .docx file into a Markdown snapshot with anchors and comments."""

import io
import logging
import sys
import zipfile
from pathlib import Path

import docx
from docx.oxml.ns import qn
from docx.oxml.xmlchemy import BaseOxmlElement
from docx.table import _Row
from docx.text.paragraph import Paragraph

from prdrift.config import configure_logging
from prdrift.domain.models import Anchor, DocComment, Snapshot
from prdrift.domain.requirements import collapse_whitespace
from prdrift.domain.snapshot import compute_sha256

logger = logging.getLogger(__name__)

# python-docx has no public API for tracked changes, comment positions or the cells of a table
# row without merged-cell repeats, so this module reads the paragraph XML (paragraph._p).
TEXT_TAG = qn("w:t")
# Tabs and line breaks inside a paragraph; each becomes a space.
BREAK_TAGS = (qn("w:tab"), qn("w:br"), qn("w:cr"))
COMMENT_START_TAG = qn("w:commentRangeStart")
PARAGRAPH_TAG = qn("w:p")
# A picture, chart or shape placed in the text.
DRAWING_TAG = qn("w:drawing")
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


def get_visible_text(paragraph_element: BaseOxmlElement) -> str:
    """Return the text Word shows in a paragraph, tracked insertions and figure placeholders included.

    Text deleted with tracked changes is stored as <w:delText>, not <w:t>, so it is skipped.
    """
    pieces = []
    for element in paragraph_element.iter(TEXT_TAG, DRAWING_TAG, *BREAK_TAGS):
        if element.tag == TEXT_TAG:
            pieces.append(element.text or "")
        elif element.tag == DRAWING_TAG:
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
    list_id = paragraph_properties.numPr.numId
    # numId 0 is Word's way to switch numbering off for this paragraph.
    return list_id is not None and list_id.val != 0


def get_list_level(paragraph: Paragraph) -> int:
    """Return the nesting level of a list item: 0 for the top level, 1 for one step in, etc."""
    paragraph_properties = paragraph._p.pPr
    if paragraph_properties is None or paragraph_properties.numPr is None:
        return 0
    # <w:ilvl w:val="1"/> next to the list id; Word leaves it out for the top level.
    level = paragraph_properties.numPr.ilvl
    return level.val if level is not None else 0


def read_table_row(row: _Row) -> tuple[list[str], list[str], int]:
    """Return the cell texts, the comment ids and the paragraph count of one table row."""
    cell_texts = []
    comment_ids = []
    paragraph_count = 0
    # row.cells repeats merged cells; the raw <w:tc> list has every cell exactly once.
    for cell_element in row._tr.tc_lst:
        cell_paragraphs = list(cell_element.iter(PARAGRAPH_TAG))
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
    # Open headings as (level, text), from the top down. Levels are stored, not list positions,
    # because a document may start at Heading 2 or skip a level.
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
    for item in document.iter_inner_content():
        if isinstance(item, Paragraph):
            text = get_visible_text(item._p)
            comment_ids = get_comment_ids(item._p)
            current_index = paragraph_index
            paragraph_index += 1
            if not text:
                continue
            heading_level = get_heading_level(item)
            if heading_level is not None:
                # A new heading closes every open heading at its level and below.
                open_headings = [
                    (level, heading_text)
                    for level, heading_text in open_headings
                    if level < heading_level
                ]
                open_headings.append((heading_level, text))
                add_block("#" * heading_level + " " + text, current_index, comment_ids)
            elif is_list_item(item):
                # "•Item" → "Item"; a paragraph made only of a bullet sign keeps its text.
                item_text = text.lstrip(BULLET_SIGNS).lstrip() or text
                # Two spaces per level make a nested Markdown list.
                indent = "  " * get_list_level(item)
                add_block(indent + "- " + item_text, current_index, comment_ids)
            else:
                add_block(text, current_index, comment_ids)
        else:
            # One table row = one line "| cell | cell |", so a quote from a row has one anchor.
            for row in item.rows:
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
