import shutil
from pathlib import Path

from prdrift.adapters.documents.markdown_reader import read_markdown_snapshot
from prdrift.domain.snapshot import compute_sha256, find_anchor_for_quote

CASES_DIR = Path(__file__).parents[2] / "cases"
TITLE = "Order discounts — PRD v1"


def read_discount_prd(tmp_path: Path):
    path = tmp_path / "prd_discount.md"
    shutil.copy(CASES_DIR / "prd_discount.md", path)
    return read_markdown_snapshot(path)


def test_every_non_empty_line_gets_an_anchor(tmp_path):
    snapshot = read_discount_prd(tmp_path)
    # Title, 3 headings, 1 background line, 5 list items, 2 note lines.
    assert len(snapshot.anchors) == 12
    assert [anchor.anchor_id for anchor in snapshot.anchors[:3]] == ["p-0000", "p-0001", "p-0002"]
    assert [anchor.paragraph_index for anchor in snapshot.anchors] == list(range(12))


def test_anchor_points_to_its_line(tmp_path):
    snapshot = read_discount_prd(tmp_path)
    lines = snapshot.markdown.split("\n")
    for anchor in snapshot.anchors:
        assert lines[anchor.snapshot_line - 1].strip()
    assert lines[snapshot.anchors[0].snapshot_line - 1] == "# " + TITLE


def test_heading_path(tmp_path):
    snapshot = read_discount_prd(tmp_path)
    # A heading includes itself.
    assert snapshot.anchors[0].heading_path == (TITLE,)
    assert snapshot.anchors[3].heading_path == (TITLE, "Requirements")
    # "## Notes" closes "## Requirements".
    assert snapshot.anchors[-1].heading_path == (TITLE, "Notes")


def test_quote_finds_its_list_item(tmp_path):
    snapshot = read_discount_prd(tmp_path)
    anchor = find_anchor_for_quote(snapshot, "The discount is never more than 50.")
    assert anchor is not None
    assert anchor.heading_path == (TITLE, "Requirements")


def test_line_endings_are_normalised(tmp_path):
    windows_path = tmp_path / "windows.md"
    unix_path = tmp_path / "unix.md"
    windows_path.write_bytes(b"# Title\r\n\r\n- Item\r\n")
    unix_path.write_bytes(b"# Title\n\n- Item\n")
    windows_snapshot = read_markdown_snapshot(windows_path)
    unix_snapshot = read_markdown_snapshot(unix_path)

    assert "\r" not in windows_snapshot.markdown
    # Different bytes, same text: a new source_hash but the same content_hash.
    assert windows_snapshot.source_hash != unix_snapshot.source_hash
    assert windows_snapshot.content_hash == unix_snapshot.content_hash
    assert windows_snapshot.source_hash == compute_sha256(windows_path.read_bytes())


def test_unicode_line_separator_keeps_anchors_on_their_lines(tmp_path):
    path = tmp_path / "prd.md"
    # U+2028 (line separator) often comes with text pasted from Word or a web page.
    path.write_text("# Title\nFirst part second part\n- Staff get no discount.\n", encoding="utf-8")
    snapshot = read_markdown_snapshot(path)
    anchor = find_anchor_for_quote(snapshot, "Staff get no discount.")
    assert anchor is not None
    assert anchor.anchor_id == snapshot.anchors[-1].anchor_id


def test_hash_signs_without_space_are_not_a_heading(tmp_path):
    path = tmp_path / "prd.md"
    path.write_text("# Title\n#hashtag line\n", encoding="utf-8")
    snapshot = read_markdown_snapshot(path)
    assert snapshot.anchors[1].heading_path == ("Title",)
