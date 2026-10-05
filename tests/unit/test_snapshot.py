from prdrift.domain.models import Anchor, Snapshot
from prdrift.domain.snapshot import compute_sha256, find_anchor_for_quote

MARKDOWN = "# Requirements\n\nOrders with a total of 100 or more get a 10% discount.\n"


def make_snapshot() -> Snapshot:
    return Snapshot(
        source_kind="markdown",
        source_name="prd.md",
        source_hash="not-used-here",
        content_hash=compute_sha256(MARKDOWN.encode("utf-8")),
        markdown=MARKDOWN,
        anchors=[
            Anchor(
                anchor_id="p-0000",
                paragraph_index=0,
                heading_path=["Requirements"],
                snapshot_line=1,
            ),
            Anchor(
                anchor_id="p-0001",
                paragraph_index=1,
                heading_path=["Requirements"],
                snapshot_line=3,
            ),
        ],
        comments=[],
    )


def test_same_bytes_give_same_hash():
    assert compute_sha256(b"10% discount") == compute_sha256(b"10% discount")


def test_one_changed_character_gives_different_hash():
    assert compute_sha256(b"10% discount") != compute_sha256(b"15% discount")


def test_quote_split_by_extra_spaces_is_found():
    anchor = find_anchor_for_quote(make_snapshot(), "total of  100\nor more")
    assert anchor is not None
    assert anchor.anchor_id == "p-0001"


def test_paraphrase_has_no_anchor():
    assert find_anchor_for_quote(make_snapshot(), "Orders above 100 get 10% off.") is None
