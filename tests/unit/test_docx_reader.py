import base64
import io
from pathlib import Path

import docx
import pytest
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn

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


# Exported from Google Docs: a table, a drop-down (an inline content control), a text box, a comment
# and a paragraph moved in the "Suggesting" mode. The author name in it is invented.
GOOGLE_DOCS_FILE = Path(__file__).parents[1] / "fixtures" / "google_docs_elements.docx"

# The tests below build the XML by hand after the Word format: Google Docs writes neither a control
# around whole paragraphs nor <w:moveFrom>.
NAMESPACES = (
    nsdecls("w", "wp", "a")
    + ' xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
    + ' xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"'
    + ' xmlns:wpg="http://schemas.microsoft.com/office/word/2010/wordprocessingGroup"'
    + ' xmlns:v="urn:schemas-microsoft-com:vml"'
)
HINT_MARK = "<w:showingPlcHdr/>"
CONTENTS_MARK = (
    '<w:docPartObj><w:docPartGallery w:val="Table of Contents"/><w:docPartUnique/></w:docPartObj>'
)


def make_run(text: str) -> str:
    return f'<w:r><w:t xml:space="preserve">{text}</w:t></w:r>'


def make_paragraph(text: str) -> str:
    return f"<w:p>{make_run(text)}</w:p>"


def make_control(content: str, properties: str = "") -> str:
    return f"<w:sdt><w:sdtPr>{properties}</w:sdtPr><w:sdtContent>{content}</w:sdtContent></w:sdt>"


def make_cell(content: str) -> str:
    return f"<w:tc>{content}</w:tc>"


def make_text_box(*texts: str) -> str:
    """Return a run with a text box as Word stores it: the same text for new and old versions."""
    box = "".join(make_paragraph(text) for text in texts)
    box = f"<w:txbxContent>{box}</w:txbxContent>"
    return (
        '<w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><wp:inline>'
        '<wp:docPr id="1" name="Text Box 1"/><a:graphic><a:graphicData uri="shape">'
        f"<wps:wsp><wps:txbx>{box}</wps:txbx></wps:wsp>"
        "</a:graphicData></a:graphic></wp:inline></w:drawing></mc:Choice>"
        f"<mc:Fallback><w:pict><v:textbox>{box}</v:textbox></w:pict></mc:Fallback>"
        "</mc:AlternateContent></w:r>"
    )


def read_lines_of_body(tmp_path: Path, body_xml: str) -> list[str]:
    """Save a document with this XML between two plain paragraphs and return its snapshot blocks."""
    document = docx.Document()
    document.add_paragraph("Before.")
    last_paragraph = document.add_paragraph("After.")
    for element in parse_xml(f"<w:body {NAMESPACES}>{body_xml}</w:body>"):
        last_paragraph._p.addprevious(element)
    path = tmp_path / "prd.docx"
    document.save(str(path))
    return read_docx_snapshot(path).markdown.strip().split("\n\n")


def test_file_exported_from_google_docs():
    snapshot = read_docx_snapshot(GOOGLE_DOCS_FILE)
    assert snapshot.markdown.strip().split("\n\n") == [
        "[Order discounts]",
        "{Orders of 100 or more get a 10% discount.}",
        "| [The receipt shows the discount.] |",
        # The chosen value of a drop-down.
        "The discount is capped at 50",
        # A text box: once, and without "[Figure: ...]".
        "[Discounts] do not add up ]",
        # Moved out of the table: only in the new place.
        "Staff accounts never get the discount.",
    ]
    # The comment points to the paragraph it was written on; the text itself does not change.
    comment = snapshot.comments[0]
    assert (comment.author, comment.text, comment.anchor_id) == ("Anna", "let's do 15%", "p-0002")


@pytest.mark.parametrize(
    ("body_xml", "expected_blocks"),
    [
        pytest.param(
            make_control(make_paragraph("Rule 1.") + make_paragraph("Rule 2.")),
            ["Rule 1.", "Rule 2."],
            id="whole paragraphs",
        ),
        pytest.param(
            make_control(make_paragraph("Rule 1.") + make_control(make_paragraph("Rule 2."))),
            ["Rule 1.", "Rule 2."],
            id="nested controls",
        ),
        pytest.param(
            f"<w:p>{make_run('The cap is ')}{make_control(make_run('50'))}{make_run('.')}</w:p>",
            ["The cap is 50."],
            id="words inside a paragraph",
        ),
        pytest.param(
            make_control(f"<w:tbl><w:tr>{make_cell(make_paragraph('Rule 1.'))}</w:tr></w:tbl>"),
            ["| Rule 1. |"],
            id="whole table",
        ),
        pytest.param(
            "<w:tbl>"
            + make_control(f"<w:tr>{make_cell(make_paragraph('Row in a control'))}</w:tr>")
            + f"<w:tr>{make_cell(make_paragraph('R-1'))}"
            + make_control(make_cell(make_paragraph("Cell in a control")))
            + make_cell(make_control(make_paragraph("Text in a control")))
            + "</w:tr></w:tbl>",
            ["| Row in a control |", "| R-1 | Cell in a control | Text in a control |"],
            id="table row, cell and cell text",
        ),
        pytest.param(
            make_control(make_paragraph("\u05d4\u05e0\u05d7\u05d4 \u05e2\u05d3 50.")),
            ["\u05d4\u05e0\u05d7\u05d4 \u05e2\u05d3 50."],
            id="Hebrew text",
        ),
        pytest.param(make_control(""), [], id="control with no content"),
        pytest.param(make_control("<w:p/>"), [], id="control with an empty paragraph"),
        pytest.param("<w:sdt/>", [], id="control with no parts"),
    ],
)
def test_text_in_a_content_control_is_read(tmp_path, body_xml, expected_blocks):
    assert read_lines_of_body(tmp_path, body_xml) == ["Before.", *expected_blocks, "After."]


def test_heading_and_anchor_inside_a_control(tmp_path):
    document = docx.Document()
    heading = document.add_heading("Discounts", level=1)  # paragraph 0
    rule = document.add_paragraph("The cap is 50.", style="List Bullet")  # paragraph 1
    document.add_comment(rule.runs, text="Shekels?", author="Anna")
    control = parse_xml(f"<w:sdt {NAMESPACES}><w:sdtContent/></w:sdt>")
    heading._p.addprevious(control)
    control[0].extend([heading._p, rule._p])
    path = tmp_path / "prd.docx"
    document.save(str(path))

    snapshot = read_docx_snapshot(path)

    assert snapshot.markdown == "# Discounts\n\n- The cap is 50.\n"
    assert snapshot.anchors[1].heading_path == ("Discounts",)
    assert snapshot.comments[0].anchor_id == "p-0001"


def test_hint_of_a_control_nobody_filled_in_is_not_read(tmp_path):
    hint = "Click or tap here to enter text."
    body_xml = (
        make_control(make_paragraph(hint), HINT_MARK)
        + f"<w:p>{make_run('Owner: ')}{make_control(make_run(hint), HINT_MARK)}</w:p>"
        # The cell stays, empty: without it the next cell would move one column to the left.
        + f"<w:tbl><w:tr>{make_control(make_cell(make_paragraph(hint)), HINT_MARK)}"
        + f"{make_cell(make_paragraph('Rule 1.'))}</w:tr></w:tbl>"
        # The mark can be there and switched off.
        + make_control(make_paragraph("Rule 2."), '<w:showingPlcHdr w:val="0"/>')
    )
    assert read_lines_of_body(tmp_path, body_xml) == [
        "Before.",
        "Owner:",
        "|  | Rule 1. |",
        "Rule 2.",
        "After.",
    ]


def test_automatic_table_of_contents_is_not_read(tmp_path):
    body_xml = make_control(make_paragraph("1. Discounts 3"), CONTENTS_MARK)
    assert read_lines_of_body(tmp_path, body_xml) == ["Before.", "After."]


def test_cover_page_is_read(tmp_path):
    # Word marks a cover page the same way as a table of contents, only with another gallery name.
    cover_mark = '<w:docPartObj><w:docPartGallery w:val="Cover Pages"/></w:docPartObj>'
    body_xml = make_control(make_paragraph("Applies to all shops."), cover_mark)
    assert read_lines_of_body(tmp_path, body_xml) == ["Before.", "Applies to all shops.", "After."]


def test_moved_text_is_read_only_in_its_new_place(tmp_path):
    moved = make_run("Moved rule.")
    body_xml = (
        f'<w:p><w:moveFrom w:id="1" w:author="Anna">{moved}</w:moveFrom></w:p>'
        + make_paragraph("Rule 1.")
        + f'<w:p><w:moveTo w:id="2" w:author="Anna">{moved}</w:moveTo></w:p>'
    )
    assert read_lines_of_body(tmp_path, body_xml) == ["Before.", "Rule 1.", "Moved rule.", "After."]


def test_text_box_is_read_once_and_apart_from_the_text_around(tmp_path):
    box = make_text_box("Box 1.", "Box 2.")
    body_xml = (
        f"<w:p>{make_run('Left.')}{box}{make_run('Right.')}</w:p>"
        f"<w:tbl><w:tr>{make_cell(f'<w:p>{box}</w:p>')}</w:tr></w:tbl>"
    )
    assert read_lines_of_body(tmp_path, body_xml) == [
        "Before.",
        "Left. Box 1. Box 2. Right.",
        "| Box 1. Box 2. |",
        "After.",
    ]


def make_drawing(name: str, content: str) -> str:
    """Return a paragraph with one drawing: a shape or a group of shapes."""
    return (
        f'<w:p><w:r><w:drawing><wp:inline><wp:docPr id="1" name="{name}"/><a:graphic>'
        f'<a:graphicData uri="drawing">{content}</a:graphicData>'
        "</a:graphic></wp:inline></w:drawing></w:r></w:p>"
    )


def test_group_of_shapes_keeps_its_figure_placeholder(tmp_path):
    box = f"<w:txbxContent>{make_paragraph('Client')}</w:txbxContent>"
    shape = f"<wps:wsp><wps:txbx>{box}</wps:txbx></wps:wsp>"
    body_xml = make_drawing("Group 1", f"<wpg:wgp>{shape}</wpg:wgp>")
    assert read_lines_of_body(tmp_path, body_xml) == [
        "Before.",
        "[Figure: Group 1 — not transcribed] Client",
        "After.",
    ]


def test_shape_without_text_keeps_its_figure_placeholder(tmp_path):
    body_xml = make_drawing("Arrow 1", "<wps:wsp/>")
    assert read_lines_of_body(tmp_path, body_xml) == [
        "Before.",
        "[Figure: Arrow 1 — not transcribed]",
        "After.",
    ]


def test_fallback_is_read_when_the_main_copy_has_no_text(tmp_path):
    # Word stores some emoji this way: a character code for new versions, the text for old ones.
    body_xml = (
        f"<w:p>{make_run('Status: ')}<w:r><mc:AlternateContent>"
        '<mc:Choice Requires="w16se"/><mc:Fallback><w:t>\u2705</w:t></mc:Fallback>'
        "</mc:AlternateContent></w:r></w:p>"
    )
    assert read_lines_of_body(tmp_path, body_xml) == ["Before.", "Status: \u2705", "After."]
