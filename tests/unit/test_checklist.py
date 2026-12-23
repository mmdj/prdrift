from datetime import UTC, datetime, timedelta
from typing import get_args

import pytest

from prdrift.domain.checklist import (
    ELLIPSIS,
    MAX_QUOTE_CHARACTERS,
    NOT_CHECKED,
    STATUS_ORDER,
    JudgedStatus,
    build_checklist,
    shorten_quote,
)
from prdrift.domain.models import RequirementStatus, Status
from tests.fakes import make_requirement

FIRST_FINISH = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
# "maximum 20%" in Hebrew and "no more than 20%" in Russian, as escapes: no such letters in code.
HEBREW_TEXT = "\u05de\u05e7\u05e1\u05d9\u05de\u05d5\u05dd 20%"
CYRILLIC_TEXT = "\u043d\u0435 \u0431\u043e\u043b\u044c\u0448\u0435 20%"


def make_judged_status(
    req_id: str = "REQ-001",
    status: Status = "DONE",
    pull_request_number: int = 7,
    run_id: str = "run-a",
    finished_at: datetime = FIRST_FINISH,
    diff_quote: str | None = None,
    is_merged: bool = True,
    repository: str = "github/11",
) -> JudgedStatus:
    """Return one status of a finished run."""
    return JudgedStatus(
        status=RequirementStatus(
            req_id=req_id, status=status, reason="Because.", diff_quote=diff_quote
        ),
        repository=repository,
        pull_request_number=pull_request_number,
        is_merged=is_merged,
        run_id=run_id,
        finished_at=finished_at,
    )


def test_no_approved_list_gives_a_checklist_without_items_and_version():
    checklist = build_checklist("pricing", None, None, [make_judged_status()])

    assert checklist.has_approved_list is False
    assert checklist.items == ()


@pytest.mark.parametrize(
    ("version_number", "approved_requirements"),
    [(1, None), (None, [])],
)
def test_a_version_without_a_list_or_a_list_without_a_version_is_refused(
    version_number, approved_requirements
):
    with pytest.raises(ValueError, match="both"):
        build_checklist("pricing", version_number, approved_requirements, [])


def test_an_empty_approved_list_is_still_an_approved_list():
    checklist = build_checklist("pricing", 2, [], [])

    assert checklist.has_approved_list is True
    assert checklist.version_number == 2
    assert checklist.items == ()
    assert checklist.count_by_status() == {}


def test_an_item_carries_text_quote_flags_status_evidence_and_source():
    requirement = make_requirement(
        "REQ-001", text="Cap the discount.", quote="max 20%", critical=True, ambiguous=True
    )
    judged = make_judged_status(diff_quote="return min(discount, 20)", pull_request_number=12)

    item = build_checklist("pricing", 1, [requirement], [judged]).items[0]

    assert item.req_id == "REQ-001"
    assert item.text == "Cap the discount."
    assert item.quote == "max 20%"
    assert item.is_critical is True
    assert item.is_ambiguous is True
    assert item.status == "DONE"
    assert item.evidence == "return min(discount, 20)"
    assert item.source is not None
    assert item.source.pull_request_number == 12
    assert item.source.is_merged
    assert item.source.run_id == "run-a"
    assert item.source.finished_at == FIRST_FINISH


def test_a_requirement_no_run_judged_is_not_checked():
    item = build_checklist("pricing", 1, [make_requirement("REQ-001")], []).items[0]

    assert item.status == NOT_CHECKED
    assert item.evidence is None
    assert item.source is None


def test_the_newest_run_across_pull_requests_wins_in_any_order():
    older = make_judged_status(status="MISSING", pull_request_number=3, run_id="run-z")
    newer = make_judged_status(
        status="DONE",
        pull_request_number=9,
        run_id="run-a",
        finished_at=FIRST_FINISH + timedelta(minutes=1),
    )

    for statuses in ([older, newer], [newer, older]):
        item = build_checklist("pricing", 1, [make_requirement()], statuses).items[0]
        assert item.status == "DONE"
        assert item.source is not None
        assert item.source.pull_request_number == 9


def test_on_the_same_finish_time_the_higher_run_id_wins_in_any_order():
    low = make_judged_status(status="DONE", run_id="run-a")
    high = make_judged_status(status="CONTRADICTED", run_id="run-b")

    for statuses in ([low, high], [high, low]):
        item = build_checklist("pricing", 1, [make_requirement()], statuses).items[0]
        assert item.status == "CONTRADICTED"
        assert item.source is not None
        assert item.source.run_id == "run-b"


@pytest.mark.parametrize("later_status", ["NOT_IN_THIS_PR", "MISSING", "NEEDS_DECISION"])
def test_a_later_status_of_another_kind_does_not_hide_a_done(later_status):
    done = make_judged_status(status="DONE", pull_request_number=1, run_id="run-z")
    later = make_judged_status(
        status=later_status,
        pull_request_number=2,
        run_id="run-a",
        finished_at=FIRST_FINISH + timedelta(days=1),
    )

    for statuses in ([done, later], [later, done]):
        item = build_checklist("pricing", 1, [make_requirement()], statuses).items[0]
        assert item.status == "DONE"
        assert item.source is not None
        assert item.source.pull_request_number == 1


@pytest.mark.parametrize("is_merged", [False, True])
@pytest.mark.parametrize("later_status", ["MISSING", "NEEDS_DECISION", "NOT_VERIFIED"])
def test_a_newer_run_of_the_same_pull_request_replaces_its_done(later_status, is_merged):
    # Push 1 wrote the code, push 2 of the same PR removed it.
    first_push = make_judged_status(status="DONE", run_id="run-z", is_merged=is_merged)
    second_push = make_judged_status(
        status=later_status,
        run_id="run-a",
        finished_at=FIRST_FINISH + timedelta(hours=1),
        is_merged=is_merged,
    )

    for statuses in ([first_push, second_push], [second_push, first_push]):
        item = build_checklist("pricing", 1, [make_requirement()], statuses).items[0]
        assert item.status == later_status


def test_a_done_of_another_pull_request_is_shown_after_this_one_removed_its_code():
    other_done = make_judged_status(status="DONE", pull_request_number=3)
    first_push = make_judged_status(
        status="DONE", pull_request_number=7, finished_at=FIRST_FINISH + timedelta(hours=1)
    )
    second_push = make_judged_status(
        status="MISSING", pull_request_number=7, finished_at=FIRST_FINISH + timedelta(hours=2)
    )

    statuses = [other_done, first_push, second_push]
    item = build_checklist("pricing", 1, [make_requirement()], statuses).items[0]

    assert item.status == "DONE"
    assert item.source is not None
    assert item.source.pull_request_number == 3


def test_the_same_number_in_another_repository_is_another_pull_request():
    done = make_judged_status(status="DONE", repository="github/11")
    missing = make_judged_status(
        status="MISSING", repository="github/12", finished_at=FIRST_FINISH + timedelta(hours=1)
    )

    item = build_checklist("pricing", 1, [make_requirement()], [done, missing]).items[0]

    assert item.status == "DONE"


def test_a_later_contradicted_replaces_a_done():
    done = make_judged_status(status="DONE", pull_request_number=1)
    contradicted = make_judged_status(
        status="CONTRADICTED", pull_request_number=2, finished_at=FIRST_FINISH + timedelta(hours=1)
    )

    item = build_checklist("pricing", 1, [make_requirement()], [contradicted, done]).items[0]

    assert item.status == "CONTRADICTED"
    assert item.source is not None
    assert item.source.pull_request_number == 2


def test_without_a_decisive_status_the_newest_other_status_is_shown():
    missing = make_judged_status(status="MISSING", run_id="run-z")
    not_in_pull_request = make_judged_status(
        status="NOT_IN_THIS_PR", run_id="run-a", finished_at=FIRST_FINISH + timedelta(hours=1)
    )

    statuses = [not_in_pull_request, missing]
    item = build_checklist("pricing", 1, [make_requirement()], statuses).items[0]

    assert item.status == "NOT_IN_THIS_PR"


def test_a_status_of_a_requirement_outside_the_approved_version_is_ignored():
    statuses = [make_judged_status("REQ-001"), make_judged_status("REQ-002", status="MISSING")]

    checklist = build_checklist("pricing", 2, [make_requirement("REQ-001")], statuses)

    assert [item.req_id for item in checklist.items] == ["REQ-001"]
    assert checklist.count_by_status() == {"DONE": 1}


def test_items_are_sorted_by_requirement_number_not_by_text():
    requirements = [
        make_requirement("REQ-1000", quote="a"),
        make_requirement("REQ-002", quote="b"),
        make_requirement("REQ-999", quote="c"),
    ]

    checklist = build_checklist("pricing", 1, requirements, [])

    assert [item.req_id for item in checklist.items] == ["REQ-002", "REQ-999", "REQ-1000"]


def test_status_order_names_every_status_of_the_models():
    # A new Status (NOT_VERIFIED, DEFERRED) must get a place in the header counts.
    assert set(STATUS_ORDER) == set(get_args(Status)) | {NOT_CHECKED}
    assert len(STATUS_ORDER) == len(set(STATUS_ORDER))


def test_counts_follow_the_status_order_and_skip_zero():
    requirements = [make_requirement(f"REQ-00{number}", quote=str(number)) for number in (1, 2, 3)]
    statuses = [make_judged_status("REQ-001"), make_judged_status("REQ-002", status="MISSING")]

    checklist = build_checklist("pricing", 1, requirements, statuses)

    assert list(checklist.count_by_status().items()) == [
        ("MISSING", 1),
        ("DONE", 1),
        (NOT_CHECKED, 1),
    ]


def test_a_long_quote_and_long_evidence_are_cut_with_an_ellipsis():
    long_text = "x" * (MAX_QUOTE_CHARACTERS + 50)
    requirement = make_requirement(quote=long_text)
    judged = make_judged_status(diff_quote=long_text)

    item = build_checklist("pricing", 1, [requirement], [judged]).items[0]

    assert len(item.quote) == MAX_QUOTE_CHARACTERS
    assert item.quote.endswith(ELLIPSIS)
    assert item.evidence is not None
    assert len(item.evidence) == MAX_QUOTE_CHARACTERS
    assert item.evidence.endswith(ELLIPSIS)


def test_a_quote_of_exactly_the_limit_is_kept_whole():
    text = "y" * MAX_QUOTE_CHARACTERS

    assert shorten_quote(text) == text


def test_hebrew_and_cyrillic_text_is_kept_as_is():
    requirement = make_requirement(text=CYRILLIC_TEXT, quote=HEBREW_TEXT)

    item = build_checklist("pricing", 1, [requirement], []).items[0]

    assert item.text == CYRILLIC_TEXT
    assert item.quote == HEBREW_TEXT
