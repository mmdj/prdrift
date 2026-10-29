"""Snapshot helpers: content hash, heading path and quote → anchor lookup.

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
