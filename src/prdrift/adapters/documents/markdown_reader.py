"""Markdown adapter: read a .md file into a Snapshot with one anchor per non-empty line."""

import logging
from pathlib import Path

from prdrift.domain.models import Anchor, Snapshot
from prdrift.domain.snapshot import compute_sha256

logger = logging.getLogger(__name__)


def get_heading_level(line: str) -> int | None:
    """Return N for a Markdown heading of N "#" signs (1 to 6), None for any other line."""
    # The number of "#" signs at the start: the line minus the line without them.
    level = len(line) - len(line.lstrip("#"))
    # "#tag" without a space after the signs is not a heading in Markdown.
    if 1 <= level <= 6 and line[level:].startswith(" "):
        return level
    return None


def read_markdown_snapshot(path: Path) -> Snapshot:
    """Convert a .md file into an immutable Snapshot; the text itself is kept as is."""
    # Read the file once: the hash and the text must come from the same bytes.
    file_bytes = path.read_bytes()
    # "utf-8-sig" drops the byte order mark some Windows editors put at the start of the file;
    # with it the first line would not start with "#".
    text = file_bytes.decode("utf-8-sig")
    # Windows ("\r\n") and old Mac ("\r") line endings become "\n", so the same text on any system
    # gives the same content_hash.
    markdown = text.replace("\r\n", "\n").replace("\r", "\n")

    anchors: list[Anchor] = []
    # Open headings as (level, text), from the top down, the same way as in the docx reader.
    open_headings: list[tuple[int, str]] = []
    # splitlines(), not split("\n"): find_anchor_for_quote cuts lines the same way, so snapshot_line
    # stays right even with rare separators such as U+2028 from text pasted out of Word.
    for line_number, line in enumerate(markdown.splitlines(), start=1):
        stripped_line = line.strip()
        if not stripped_line:
            continue
        heading_level = get_heading_level(stripped_line)
        if heading_level is not None:
            # A new heading closes every open heading at its level and below.
            open_headings = [
                (level, heading_text)
                for level, heading_text in open_headings
                if level < heading_level
            ]
            heading_text = stripped_line.lstrip("#").strip()
            open_headings.append((heading_level, heading_text))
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

    logger.debug("Read %s: %d blocks", path.name, len(anchors))
    return Snapshot(
        source_kind="markdown",
        source_name=path.name,
        source_hash=compute_sha256(file_bytes),
        content_hash=compute_sha256(markdown.encode("utf-8")),
        markdown=markdown,
        anchors=tuple(anchors),
        # Plain Markdown has no reviewer comments.
        comments=(),
    )
