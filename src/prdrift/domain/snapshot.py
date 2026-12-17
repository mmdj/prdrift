"""Snapshot helpers: content hash, heading path, anchors, quote → anchor lookup, sections.

Pure functions, no I/O.
"""

import hashlib

from prdrift.domain.grounding import is_quote_in_source
from prdrift.domain.models import Anchor, Snapshot, SnapshotSection

# Goes up by one with every change of cut_into_sections() that changes its result: sections cut by
# an older version are then embedded again and never searched together with the new ones.
SECTION_CUTTER_VERSION = 1
# The longest body of one section, the same size as a code chunk: one vector stands for one topic,
# and the text stays far below the limits of the embedding model.
MAX_SECTION_CHARACTERS = 4000
# The headings above a section are repeated in front of each of its parts. Real ones are far
# shorter; the limit stops a whole paragraph styled as a heading in Word. The end of a longer path
# is kept, because the section's own heading stands there.
MAX_HEADING_PATH_CHARACTERS = 500
# A code block in Markdown starts with a line of at least this many "`" or "~" signs.
MIN_FENCE_LENGTH = 3


def compute_sha256(data: bytes) -> str:
    """Return the SHA-256 fingerprint of the data as a 64-character hex string."""
    return hashlib.sha256(data).hexdigest()


def add_open_heading(
    open_headings: list[tuple[int, str]], level: int, text: str
) -> list[tuple[int, str]]:
    """Return the open headings after a new heading: it closes every heading at its level and below.

    Open headings are (level, text) pairs from the top down. Levels are stored, not list positions,
    because a document may start at level 2 or skip a level.
    """
    still_open = [
        (open_level, open_text) for open_level, open_text in open_headings if open_level < level
    ]
    return [*still_open, (level, text)]


def get_markdown_heading_level(line: str) -> int | None:
    """Return N for a Markdown heading of N "#" signs (1 to 6), None for any other line."""
    # The number of "#" signs at the start: the line minus the line without them.
    level = len(line) - len(line.lstrip("#"))
    # "#tag" without a space after the signs is not a heading in Markdown.
    if 1 <= level <= 6 and line[level:].startswith(" "):
        return level
    return None


def get_fence_marker(line: str) -> str:
    """Return the signs a code fence line starts with (three or more "`" or "~"), or ""."""
    for sign in "`~":
        length = len(line) - len(line.lstrip(sign))
        # "```x``` is a word" is inline code, not the start of a block.
        is_inline_code = sign == "`" and sign in line[length:]
        if length >= MIN_FENCE_LENGTH and not is_inline_code:
            return sign * length
    return ""


def find_heading_levels(markdown_lines: list[str]) -> list[int | None]:
    """Return the heading level of every line, None for text.

    A "#" line inside a code block is text: a comment of a shell script is not a heading.
    """
    levels: list[int | None] = []
    # The fence that opened the code block we are in; "" outside a code block.
    open_fence = ""
    for line in markdown_lines:
        stripped_line = line.strip()
        fence_marker = get_fence_marker(stripped_line)
        if open_fence:
            levels.append(None)
            # Only a line of the same signs, as many as in the opening fence or more, closes it.
            if stripped_line == fence_marker and fence_marker.startswith(open_fence):
                open_fence = ""
        elif fence_marker:
            levels.append(None)
            open_fence = fence_marker
        else:
            levels.append(get_markdown_heading_level(stripped_line))
    return levels


def build_markdown_anchors(markdown: str) -> tuple[Anchor, ...]:
    """Return one anchor per non-empty line of Markdown text, with the headings above it."""
    anchors: list[Anchor] = []
    # Open headings as (level, text), from the top down (see add_open_heading()).
    open_headings: list[tuple[int, str]] = []
    # splitlines(), not split("\n"): find_anchor_for_quote cuts lines the same way, so snapshot_line
    # stays right even with rare separators such as U+2028 from text pasted out of Word.
    lines = markdown.splitlines()
    heading_levels = find_heading_levels(lines)
    for line_number, (line, heading_level) in enumerate(
        zip(lines, heading_levels, strict=True), start=1
    ):
        stripped_line = line.strip()
        if not stripped_line:
            continue
        if heading_level is not None:
            heading_text = stripped_line.lstrip("#").strip()
            open_headings = add_open_heading(open_headings, heading_level, heading_text)
        # Headings, list items and paragraph lines all get an anchor: a quote is found per line.
        block_number = len(anchors)
        anchors.append(
            Anchor(
                anchor_id=f"p-{block_number:04d}",
                paragraph_index=block_number,
                heading_path=tuple(heading_text for _, heading_text in open_headings),
                snapshot_line=line_number,
            )
        )
    return tuple(anchors)


def find_anchor_for_quote(snapshot: Snapshot, quote: str) -> Anchor | None:
    """Return the anchor of the first snapshot line that contains the quote, or None."""
    lines = snapshot.markdown.splitlines()
    for anchor in snapshot.anchors:
        # snapshot_line counts from 1, list indexes count from 0.
        line = lines[anchor.snapshot_line - 1]
        # Same rule as the grounding check: differences that normalise_quote() folds are ignored.
        if is_quote_in_source(quote, line):
            return anchor
    return None


def cut_into_sections(snapshot: Snapshot) -> list[SnapshotSection]:
    """Return the sections of the snapshot in document order: one per heading with its own text.

    Every section starts with the headings above it ("Pricing > Discounts"), so its text can be
    understood alone. A long section is cut between paragraphs. A heading with no text at all is a
    section of its own, because the heading can be the requirement; a heading followed only by
    deeper headings is not, because they repeat it. Text without any heading is one section.
    """
    markdown_lines = snapshot.markdown.splitlines()
    heading_groups = group_anchors_by_heading(snapshot.anchors, markdown_lines)
    sections: list[SnapshotSection] = []
    for index, heading_group in enumerate(heading_groups):
        first_anchor = heading_group[0]
        heading_path = first_anchor.heading_path
        body_anchors = heading_group
        if is_heading_anchor(first_anchor, markdown_lines):
            body_anchors = heading_group[1:]
            if not body_anchors:
                next_group = heading_groups[index + 1 : index + 2]
                if next_group and is_below_heading(next_group[0][0], heading_path):
                    continue
                # The heading itself is the text, under the headings above it.
                body_anchors = heading_group
                heading_path = heading_path[:-1]
        sections.extend(
            make_section_parts(first_anchor.anchor_id, heading_path, body_anchors, markdown_lines)
        )
    return sections


def is_heading_anchor(anchor: Anchor, markdown_lines: list[str]) -> bool:
    """Say whether the anchor's line is a heading, not a text line that only starts with "#"."""
    line = markdown_lines[anchor.snapshot_line - 1].strip()
    if get_markdown_heading_level(line) is None or not anchor.heading_path:
        return False
    return line.lstrip("#").strip() == anchor.heading_path[-1]


def is_below_heading(anchor: Anchor, heading_path: tuple[str, ...]) -> bool:
    """Say whether the anchor stands under a deeper heading inside this heading."""
    is_deeper = len(anchor.heading_path) > len(heading_path)
    return is_deeper and anchor.heading_path[: len(heading_path)] == heading_path


def group_anchors_by_heading(
    anchors: tuple[Anchor, ...], markdown_lines: list[str]
) -> list[list[Anchor]]:
    """Return the anchors in groups: a heading with the lines up to the next heading."""
    groups: list[list[Anchor]] = []
    for anchor in anchors:
        # The path is compared too: Word has headings of level 7 to 9, Markdown has none, so such
        # a line is seen only by the new path it opens.
        is_new_group = (
            not groups
            or is_heading_anchor(anchor, markdown_lines)
            or anchor.heading_path != groups[-1][-1].heading_path
        )
        if is_new_group:
            groups.append([anchor])
        else:
            groups[-1].append(anchor)
    return groups


def make_section_parts(
    section_anchor_id: str,
    heading_path: tuple[str, ...],
    body_anchors: list[Anchor],
    markdown_lines: list[str],
) -> list[SnapshotSection]:
    """Return the section as one part, or as several when its body is too long.

    The first part has the section's own anchor (its heading), the next ones the anchor of their
    first line. Only a single line above the limit is cut inside; its pieces share the anchor
    and differ in part_number.
    """
    heading_line = " > ".join(heading_path)[-MAX_HEADING_PATH_CHARACTERS:]
    parts: list[SnapshotSection] = []
    for part_anchors in split_long_body(body_anchors, markdown_lines):
        if parts:
            anchor_id = part_anchors[0].anchor_id
        else:
            anchor_id = section_anchor_id
        body = get_text_of_anchors(part_anchors, markdown_lines)
        for part_number, start in enumerate(range(0, len(body), MAX_SECTION_CHARACTERS), start=1):
            piece = body[start : start + MAX_SECTION_CHARACTERS]
            if not piece.strip():
                # Padding inside a very long table row: no meaning, so it has no usable vector.
                continue
            if heading_line:
                text = f"{heading_line}\n\n{piece}"
            else:
                text = piece
            parts.append(SnapshotSection(anchor_id=anchor_id, part_number=part_number, text=text))
    return parts


def split_long_body(body_anchors: list[Anchor], markdown_lines: list[str]) -> list[list[Anchor]]:
    """Return the body's lines in groups of at most MAX_SECTION_CHARACTERS, whole paragraphs first.

    A paragraph above the limit (a long table or list) is cut between its lines. One line above
    the limit stays a group of its own.
    """
    blocks: list[list[Anchor]] = []
    for paragraph in group_anchors_by_paragraph(body_anchors):
        if len(get_text_of_anchors(paragraph, markdown_lines)) <= MAX_SECTION_CHARACTERS:
            blocks.append(paragraph)
        else:
            blocks.extend([anchor] for anchor in paragraph)

    groups: list[list[Anchor]] = []
    for block in blocks:
        if groups:
            longer_text = get_text_of_anchors([*groups[-1], *block], markdown_lines)
            if len(longer_text) <= MAX_SECTION_CHARACTERS:
                groups[-1].extend(block)
                continue
        groups.append(list(block))
    return groups


def group_anchors_by_paragraph(anchors: list[Anchor]) -> list[list[Anchor]]:
    """Return the anchors in groups of lines with no blank line between them."""
    paragraphs: list[list[Anchor]] = []
    for anchor in anchors:
        # Blank lines have no anchor, so a gap in the line numbers is a blank line.
        if paragraphs and anchor.snapshot_line == paragraphs[-1][-1].snapshot_line + 1:
            paragraphs[-1].append(anchor)
        else:
            paragraphs.append([anchor])
    return paragraphs


def get_text_of_anchors(anchors: list[Anchor], markdown_lines: list[str]) -> str:
    """Return the Markdown from the first anchor's line to the last one's, as it is written."""
    return "\n".join(markdown_lines[anchors[0].snapshot_line - 1 : anchors[-1].snapshot_line])
