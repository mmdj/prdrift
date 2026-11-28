"""Markdown adapter: read a .md file into a Snapshot with one anchor per non-empty line."""

import logging
from pathlib import Path

from prdrift.domain.models import Snapshot
from prdrift.domain.snapshot import build_markdown_anchors, compute_sha256

logger = logging.getLogger(__name__)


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
    # Built in the domain: the text of a Jira card becomes a snapshot the same way.
    anchors = build_markdown_anchors(markdown)

    logger.debug("Read %s: %d blocks", path.name, len(anchors))
    return Snapshot(
        source_kind="markdown",
        source_name=path.name,
        source_hash=compute_sha256(file_bytes),
        content_hash=compute_sha256(markdown.encode("utf-8")),
        markdown=markdown,
        anchors=anchors,
        # Plain Markdown has no reviewer comments.
        comments=(),
    )
