"""Saved results of the experiments as JSON Lines: one JSON object per line, appended as they come.

A run stopped in the middle of a write (Ctrl+C, a crash) leaves a cut last line. Reading skips such
a line with a warning, so the next run scores that entry again instead of failing on start; the
next append first ends the cut line, so the new entry never sticks to it.
"""

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def read_json_lines(path: Path) -> list[dict[str, Any]]:
    """Return the objects of a JSON Lines file in order; no file means none, a broken line is skipped."""
    if not path.is_file():
        return []
    # errors="replace": a run stopped in the middle of a non-ASCII letter leaves half its bytes,
    # which would fail the whole file; replaced, they only break the cut line, which is skipped.
    text = path.read_text(encoding="utf-8", errors="replace")
    records = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as error:
            logger.warning("%s line %d is not whole JSON, skipped: %s", path, line_number, error)
    return records


def append_json_line(path: Path, record: dict[str, Any]) -> None:
    """Append one object as a line; a cut last line left by a stopped run is ended first."""
    path.parent.mkdir(parents=True, exist_ok=True)
    needs_line_break = False
    if path.is_file() and path.stat().st_size > 0:
        with path.open("rb") as existing_file:
            existing_file.seek(-1, 2)
            needs_line_break = existing_file.read(1) != b"\n"
    with path.open("a", encoding="utf-8") as lines_file:
        if needs_line_break:
            lines_file.write("\n")
        lines_file.write(json.dumps(record, ensure_ascii=False) + "\n")
