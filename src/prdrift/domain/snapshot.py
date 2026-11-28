"""Snapshot helpers: content hash, heading path, Markdown anchors and quote → anchor lookup.

Pure functions, no I/O.
"""

import hashlib

from prdrift.domain.grounding import is_quote_in_source
from prdrift.domain.models import Anchor, Snapshot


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


def build_markdown_anchors(markdown: str) -> tuple[Anchor, ...]:
    """Return one anchor per non-empty line of Markdown text, with the headings above it."""
    anchors: list[Anchor] = []
    # Open headings as (level, text), from the top down (see add_open_heading()).
    open_headings: list[tuple[int, str]] = []
    # splitlines(), not split("\n"): find_anchor_for_quote cuts lines the same way, so snapshot_line
    # stays right even with rare separators such as U+2028 from text pasted out of Word.
    for line_number, line in enumerate(markdown.splitlines(), start=1):
        stripped_line = line.strip()
        if not stripped_line:
            continue
        heading_level = get_markdown_heading_level(stripped_line)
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
