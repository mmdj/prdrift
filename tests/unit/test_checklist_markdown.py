from datetime import UTC, datetime, timedelta, timezone

from prdrift.domain.checklist import JudgedStatus, build_checklist
from prdrift.domain.checklist_markdown import (
    EMPTY_LIST_NOTE,
    render_checklist_markdown,
)
from prdrift.domain.models import RequirementStatus
from tests.fakes import make_requirement

FINISHED_AT = datetime(2026, 11, 29, 14, 5, tzinfo=UTC)
# "maximum 20%" in Hebrew and "no more than 20%" in Russian, as escapes: no such letters in code.
HEBREW_TEXT = "\u05de\u05e7\u05e1\u05d9\u05de\u05d5\u05dd 20%"
CYRILLIC_TEXT = "\u043d\u0435 \u0431\u043e\u043b\u044c\u0448\u0435 20%"


def make_judged_status(
    req_id: str = "REQ-001",
    diff_quote: str | None = None,
    finished_at: datetime = FINISHED_AT,
    is_merged: bool = True,
) -> JudgedStatus:
    """Return a DONE status from PR 12."""
    return JudgedStatus(
        status=RequirementStatus(
            req_id=req_id, status="DONE", reason="Because.", diff_quote=diff_quote
        ),
        repository="github/11",
        pull_request_number=12,
        is_merged=is_merged,
        run_id="run-a",
        finished_at=finished_at,
    )


def find_rows(markdown: str) -> list[str]:
    """Return the table rows without the header and the separator."""
    return [
        line
        for line in markdown.splitlines()
        if line.startswith("| REQ-") and not line.startswith("| REQ-ID ")
    ]


def test_no_approved_list_is_one_line_without_a_table():
    markdown = render_checklist_markdown(build_checklist("pricing", None, None, []))

    assert markdown == "No approved requirements for pricing."


def test_an_empty_approved_list_has_a_header_and_a_note_but_no_table():
    markdown = render_checklist_markdown(build_checklist("pricing", 3, [], []))

    assert "## Requirements checklist: pricing, version 3" in markdown
    assert "0 requirements." in markdown
    assert EMPTY_LIST_NOTE in markdown
    assert "| REQ-ID |" not in markdown


def test_header_has_name_version_and_counts_then_rows_sorted_by_id():
    requirements = [make_requirement("REQ-010", quote="b"), make_requirement("REQ-002", quote="a")]
    checklist = build_checklist("pricing", 4, requirements, [make_judged_status("REQ-010")])

    markdown = render_checklist_markdown(checklist)

    assert markdown.startswith("## Requirements checklist: pricing, version 4\n")
    assert "2 requirements: 1 DONE, 1 NOT CHECKED." in markdown
    rows = find_rows(markdown)
    assert rows[0].startswith("| REQ-002 |")
    assert "| NOT CHECKED |" in rows[0]
    assert rows[1].startswith("| REQ-010 |")
    assert "| DONE |" in rows[1]
    assert "PR #12, 2026-11-29 14:05 UTC" in rows[1]


def test_a_status_from_a_pull_request_not_merged_says_so():
    requirement = make_requirement("REQ-001")
    judged_status = make_judged_status("REQ-001", is_merged=False)

    markdown = render_checklist_markdown(
        build_checklist("pricing", 1, [requirement], [judged_status])
    )

    assert "| PR #12 (not merged), 2026-11-29 14:05 UTC |" in find_rows(markdown)[0]


def test_flags_are_shown_in_their_own_cell():
    requirement = make_requirement(critical=True, ambiguous=True)

    markdown = render_checklist_markdown(build_checklist("pricing", 1, [requirement], []))

    assert "| critical, ambiguous |" in find_rows(markdown)[0]


def test_source_time_is_shown_in_utc():
    israel_time = FINISHED_AT.astimezone(timezone(timedelta(hours=2)))
    judged = make_judged_status(finished_at=israel_time)

    markdown = render_checklist_markdown(
        build_checklist("pricing", 1, [make_requirement()], [judged])
    )

    assert "2026-11-29 14:05 UTC" in markdown


def test_pipes_backticks_new_lines_and_html_stay_inside_one_cell():
    hostile_text = "a | b `code` <script>x</script>\nnext line @someone"
    requirement = make_requirement(text=hostile_text, quote=hostile_text)
    judged = make_judged_status(diff_quote=hostile_text)

    markdown = render_checklist_markdown(build_checklist("pricing", 1, [requirement], [judged]))

    rows = find_rows(markdown)
    assert len(rows) == 1
    # Seven columns give eight cell borders; every pipe from the text is escaped.
    assert rows[0].replace("\\|", "").count("|") == 8
    assert "<script>" not in rows[0]
    assert "\\`code\\`" in rows[0]
    assert "<br>next line" in rows[0]
    assert "@someone" not in rows[0]


def test_document_name_cannot_add_html_or_a_mention():
    markdown = render_checklist_markdown(build_checklist("<b>@team</b>", None, None, []))

    assert "<b>" not in markdown
    assert "@team" not in markdown


def test_hebrew_and_cyrillic_text_is_kept_as_is():
    requirement = make_requirement(text=CYRILLIC_TEXT, quote=HEBREW_TEXT)

    markdown = render_checklist_markdown(build_checklist(HEBREW_TEXT, 1, [requirement], []))

    assert f"## Requirements checklist: {HEBREW_TEXT}, version 1" in markdown
    assert CYRILLIC_TEXT in find_rows(markdown)[0]
    assert HEBREW_TEXT in find_rows(markdown)[0]
