import base64
import io
from pathlib import Path

import docx
import pytest
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from prdrift.adapters.documents import docx_reader
from prdrift.adapters.documents.docx_reader import read_docx_snapshot


def write_test_docx(path: Path, discount: str = "10%") -> None:
    """Save a small PRD: two headings, two list items, an empty and a plain paragraph."""
    document = docx.Document()
    document.add_heading("Order discounts", level=1)  # paragraph 0
    document.add_heading("Requirements", level=2)  # paragraph 1
    first_item = document.add_paragraph(  # paragraph 2
        f"Orders of 100 or more get a {discount} discount.", style="List Bullet"
    )
    document.add_paragraph("The discount is never more than 50.", style="List Bullet")  # 3
    document.add_paragraph("")  # paragraph 4: empty, must be skipped
    document.add_paragraph("Staff accounts never get the discount.")  # paragraph 5
    document.add_comment(first_item.runs, text="Shekels or euros?", author="Anna")
    document.save(str(path))


def test_markdown_lines(tmp_path):
    path = tmp_path / "prd.docx"
    write_test_docx(path)
    snapshot = read_docx_snapshot(path)
    assert snapshot.markdown.splitlines() == [
        "# Order discounts",
        "",
        "## Requirements",
        "",
        "- Orders of 100 or more get a 10% discount.",
        "",
        "- The discount is never more than 50.",
        "",
        "Staff accounts never get the discount.",
    ]


def test_every_written_block_has_an_anchor(tmp_path):
    path = tmp_path / "prd.docx"
    write_test_docx(path)
    snapshot = read_docx_snapshot(path)
    # 6 paragraphs, one of them empty.
    assert len(snapshot.anchors) == 5
    # The plain paragraph keeps its original index 5, although the empty paragraph 4 was skipped.
    assert snapshot.anchors[-1].anchor_id == "p-0005"


def test_list_item_heading_path(tmp_path):
    path = tmp_path / "prd.docx"
    write_test_docx(path)
    snapshot = read_docx_snapshot(path)
    first_item_anchor = snapshot.anchors[2]
    assert first_item_anchor.heading_path == ("Order discounts", "Requirements")
    assert first_item_anchor.snapshot_line == 5


def test_comment_is_attached_to_its_paragraph(tmp_path):
    path = tmp_path / "prd.docx"
    write_test_docx(path)
    snapshot = read_docx_snapshot(path)
    assert len(snapshot.comments) == 1
    comment = snapshot.comments[0]
    assert (comment.author, comment.text, comment.anchor_id) == (
        "Anna",
        "Shekels or euros?",
        "p-0002",
    )


def test_one_changed_word_changes_content_hash(tmp_path):
    first_path = tmp_path / "v1.docx"
    second_path = tmp_path / "v2.docx"
    write_test_docx(first_path, discount="10%")
    write_test_docx(second_path, discount="15%")
    assert (
        read_docx_snapshot(first_path).content_hash != read_docx_snapshot(second_path).content_hash
    )


def add_tracked_change(paragraph, change_tag: str, text_tag: str, text: str) -> None:
    """Append a tracked insertion (w:ins + w:t) or deletion (w:del + w:delText) to a paragraph."""
    change = OxmlElement(change_tag)
    change.set(qn("w:id"), "90")
    change.set(qn("w:author"), "Anna")
    run = OxmlElement("w:r")
    text_element = OxmlElement(text_tag)
    text_element.set(qn("xml:space"), "preserve")
    text_element.text = text
    run.append(text_element)
    change.append(run)
    paragraph._p.append(change)


def test_tracked_insertion_is_kept_and_deletion_is_dropped(tmp_path):
    document = docx.Document()
    paragraph = document.add_paragraph("Orders of 100 or more get a")
    add_tracked_change(paragraph, "w:ins", "w:t", " 15%")
    add_tracked_change(paragraph, "w:del", "w:delText", " 10%")
    add_tracked_change(paragraph, "w:ins", "w:t", " discount.")
    path = tmp_path / "tracked.docx"
    document.save(str(path))
    snapshot = read_docx_snapshot(path)
    assert snapshot.markdown.strip() == "Orders of 100 or more get a 15% discount."


def test_table_row_is_one_block_with_its_own_anchor(tmp_path):
    document = docx.Document()
    document.add_heading("Requirements", level=1)  # paragraph 0
    table = document.add_table(rows=2, cols=2)  # paragraphs 1-4, one per cell
    table.cell(0, 0).text = "ID"
    table.cell(0, 1).text = "Requirement"
    table.cell(1, 0).text = "R-1"
    table.cell(1, 1).text = "Orders of 100 or more get a 10% discount."
    document.add_comment(table.cell(1, 1).paragraphs[0].runs, text="Shekels?", author="Anna")
    document.add_paragraph("Staff accounts never get the discount.")  # paragraph 5
    path = tmp_path / "table.docx"
    document.save(str(path))
    snapshot = read_docx_snapshot(path)
    assert snapshot.markdown.splitlines() == [
        "# Requirements",
        "",
        "| ID | Requirement |",
        "",
        "| R-1 | Orders of 100 or more get a 10% discount. |",
        "",
        "Staff accounts never get the discount.",
    ]
    assert [anchor.anchor_id for anchor in snapshot.anchors] == [
        "p-0000",
        "p-0001",
        "p-0003",
        "p-0005",
    ]
    assert snapshot.comments[0].anchor_id == "p-0003"


def test_merged_cell_text_appears_once(tmp_path):
    document = docx.Document()
    table = document.add_table(rows=1, cols=2)
    merged_cell = table.cell(0, 0).merge(table.cell(0, 1))
    merged_cell.text = "Applies to all orders"
    path = tmp_path / "merged.docx"
    document.save(str(path))
    assert read_docx_snapshot(path).markdown.strip() == "| Applies to all orders |"


def test_snapshot_lists_cannot_be_changed(tmp_path):
    path = tmp_path / "prd.docx"
    write_test_docx(path)
    snapshot = read_docx_snapshot(path)
    # Tuples have no append(): the snapshot stays as it was read.
    assert isinstance(snapshot.anchors, tuple)
    assert isinstance(snapshot.comments, tuple)


def add_numbering(paragraph, list_id: int) -> None:
    """Give a paragraph its own list numbering (<w:numPr>), as Google Docs exports do."""
    numbering = OxmlElement("w:numPr")
    level = OxmlElement("w:ilvl")
    level.set(qn("w:val"), "0")
    number_id = OxmlElement("w:numId")
    number_id.set(qn("w:val"), str(list_id))
    numbering.append(level)
    numbering.append(number_id)
    paragraph._p.get_or_add_pPr().append(numbering)


def test_normal_paragraph_with_numbering_is_a_list_item(tmp_path):
    document = docx.Document()
    numbered = document.add_paragraph("Orders under 100 get no discount.")
    add_numbering(numbered, list_id=1)
    switched_off = document.add_paragraph("Not a list item.")
    add_numbering(switched_off, list_id=0)
    path = tmp_path / "numbered.docx"
    document.save(str(path))
    assert read_docx_snapshot(path).markdown.splitlines() == [
        "- Orders under 100 get no discount.",
        "",
        "Not a list item.",
    ]


def test_heading_path_when_document_starts_at_heading_2(tmp_path):
    document = docx.Document()
    document.add_heading("PRD Reviewer", level=2)
    document.add_heading("1. Overview", level=3)
    document.add_heading("1.1 Purpose", level=4)
    document.add_heading("1.2 Background", level=4)
    document.add_heading("2. Audience", level=3)
    path = tmp_path / "levels.docx"
    document.save(str(path))
    heading_paths = [anchor.heading_path for anchor in read_docx_snapshot(path).anchors]
    assert heading_paths[3] == ("PRD Reviewer", "1. Overview", "1.2 Background")
    assert heading_paths[4] == ("PRD Reviewer", "2. Audience")


def test_heading_path_when_a_level_is_skipped(tmp_path):
    document = docx.Document()
    document.add_heading("Discounts", level=1)
    document.add_heading("Limits", level=3)  # Heading 2 skipped
    document.add_heading("Receipt", level=2)
    path = tmp_path / "skipped.docx"
    document.save(str(path))
    heading_paths = [anchor.heading_path for anchor in read_docx_snapshot(path).anchors]
    assert heading_paths[1] == ("Discounts", "Limits")
    assert heading_paths[2] == ("Discounts", "Receipt")


def test_bullet_sign_inside_list_item_text_is_removed(tmp_path):
    document = docx.Document()
    document.add_paragraph("•PRDs are central to product development.", style="List Bullet")
    document.add_paragraph("-5% for staff orders.", style="List Bullet")
    path = tmp_path / "bullets.docx"
    document.save(str(path))
    assert read_docx_snapshot(path).markdown.splitlines() == [
        "- PRDs are central to product development.",
        "",
        "- -5% for staff orders.",
    ]


def add_numbering_with_level(paragraph, list_id: int, level: int) -> None:
    """Give a paragraph list numbering at a nesting level (<w:ilvl w:val=level/>)."""
    add_numbering(paragraph, list_id)
    paragraph._p.pPr.numPr.ilvl.set(qn("w:val"), str(level))


def test_nested_list_items_are_indented(tmp_path):
    document = docx.Document()
    for text, level in [
        ("Price Level Alerts", 0),
        ("Acceptance Criteria:", 1),
        ("Alert fires within 30 seconds of condition being met", 2),
    ]:
        add_numbering_with_level(document.add_paragraph(text), list_id=1, level=level)
    path = tmp_path / "nested.docx"
    document.save(str(path))
    assert read_docx_snapshot(path).markdown.splitlines() == [
        "- Price Level Alerts",
        "",
        "  - Acceptance Criteria:",
        "",
        "    - Alert fires within 30 seconds of condition being met",
    ]


# The smallest valid PNG: one transparent pixel.
ONE_PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def test_picture_becomes_a_placeholder_with_its_alt_text(tmp_path):
    document = docx.Document()
    document.add_paragraph("The system talks to these services:")
    document.add_picture(io.BytesIO(ONE_PIXEL_PNG))
    picture_properties = next(document.paragraphs[-1]._p.iter(qn("wp:docPr")))
    picture_properties.set("name", "image3.png")
    picture_properties.set("descr", "\u0420\u0438\u0441. 1")
    document.add_paragraph("\u0420\u0438\u0441. 1")
    path = tmp_path / "figure.docx"
    document.save(str(path))
    assert read_docx_snapshot(path).markdown.splitlines() == [
        "The system talks to these services:",
        "",
        "[Figure: \u0420\u0438\u0441. 1 (image3.png) — not transcribed]",
        "",
        "\u0420\u0438\u0441. 1",
    ]


@pytest.mark.parametrize(
    "file_bytes",
    [
        b"",  # an empty file
        b"plain text saved with a .docx name",  # not a zip archive
        b"PK\x05\x06" + b"\x00" * 18,  # an empty zip archive: no Word parts inside
    ],
)
def test_broken_file_gives_one_clear_error(tmp_path, file_bytes):
    path = tmp_path / "broken.docx"
    path.write_bytes(file_bytes)

    with pytest.raises(ValueError, match="broken.docx is not a valid .docx file"):
        read_docx_snapshot(path)


def test_main_works_when_stdout_is_not_a_real_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "prd.docx"
    write_test_docx(path)
    # A plain StringIO has no reconfigure(), unlike the console.
    output = io.StringIO()
    monkeypatch.setattr("sys.stdout", output)
    monkeypatch.setattr("sys.argv", ["docx_reader", str(path)])

    docx_reader.main()

    assert "Anchors:" in output.getvalue()
