"""NOT_VERIFIED for a requirement that may sit in a file the check never read (ADR-0015)."""

from typing import get_args

import pytest

from prdrift.domain.diff import MAX_NAMED_DROPPED_FILES, DroppedFile, FilteredFiles
from prdrift.domain.models import Category, CheckResult, RequirementStatus
from prdrift.domain.unread_files import (
    NOT_VERIFIED_REASON_SEPARATOR,
    UnreadFiles,
    add_dropped_files,
    describe_unread_files,
    find_unread_files,
    mark_not_verified,
)
from tests.fakes import make_requirement

DONE = RequirementStatus(
    req_id="REQ-001", status="DONE", reason="rate is 10%", diff_quote="rate = 0.10"
)
MISSING = RequirementStatus(req_id="REQ-002", status="MISSING", reason="no cap in the code")
CONTRADICTED = RequirementStatus(
    req_id="REQ-003", status="CONTRADICTED", reason="15% for small orders", diff_quote="0.15"
)
NEEDS_DECISION = RequirementStatus(req_id="REQ-004", status="NEEDS_DECISION", reason="gate: x")
# REQ-002 is a cap: a limit, which an image can never implement.
REQUIREMENTS = [
    make_requirement("REQ-001", category="functional"),
    make_requirement("REQ-002", category="limit"),
    make_requirement("REQ-003", category="functional"),
    make_requirement("REQ-004", category="functional"),
]
LOGO = DroppedFile(path="static/logo.png", reason="binary_file")
PREFAB = DroppedFile(path="Assets/Shop.prefab", reason="serialized_asset")
IGNORED_CAP = DroppedFile(path="legacy/cap.py", reason="ignored_path")


def make_result(*statuses: RequirementStatus) -> CheckResult:
    return CheckResult(statuses=list(statuses), undocumented_behaviour=["logs the total"])


def make_filtered_files(*dropped_files: DroppedFile, unlisted_file_count: int = 0):
    return FilteredFiles(
        kept_files=(), dropped_files=dropped_files, unlisted_file_count=unlisted_file_count
    )


def test_only_files_that_can_hold_a_feature_are_unread_evidence():
    filtered_files = make_filtered_files(
        DroppedFile(path="legacy/cap.py", reason="ignored_path"),
        DroppedFile(path="yarn.lock", reason="lock_file"),
        DroppedFile(path="app.min.js", reason="generated_file"),
        DroppedFile(path="logo.png", reason="binary_file"),
        DroppedFile(path="Shop.prefab", reason="serialized_asset"),
        DroppedFile(path="big_table.py", reason="no_patch"),
        DroppedFile(path="moved.py", reason="no_changed_lines"),
    )

    unread_files = find_unread_files(filtered_files)

    assert [dropped_file.path for dropped_file in unread_files.dropped_files] == [
        "legacy/cap.py",
        "logo.png",
        "Shop.prefab",
        "big_table.py",
    ]


def test_missing_becomes_not_verified_and_names_the_unread_files():
    unread_files = UnreadFiles(
        dropped_files=(DroppedFile(path="legacy/cap.py", reason="ignored_path"),)
    )

    result = mark_not_verified(make_result(DONE, MISSING), unread_files, REQUIREMENTS)

    assert result.statuses == [
        DONE,
        RequirementStatus(
            req_id="REQ-002",
            status="NOT_VERIFIED",
            reason="no cap in the code"
            + NOT_VERIFIED_REASON_SEPARATOR
            + "it may sit in files PRDrift did not read: legacy/cap.py (ignored path)",
        ),
    ]
    assert result.undocumented_behaviour == ["logs the total"]


def test_a_status_based_on_read_code_stays_when_other_files_were_dropped():
    unread_files = UnreadFiles(dropped_files=(DroppedFile(path="logo.png", reason="binary_file"),))
    statuses = (DONE, CONTRADICTED, NEEDS_DECISION)

    result = mark_not_verified(make_result(*statuses), unread_files, REQUIREMENTS)

    assert result.statuses == list(statuses)


def test_nothing_unread_keeps_missing():
    result = mark_not_verified(
        make_result(DONE, MISSING), UnreadFiles(dropped_files=()), REQUIREMENTS
    )

    assert result.statuses == [DONE, MISSING]


def test_only_noise_dropped_keeps_missing():
    # A PR that updates a lock file must still report what it forgot.
    unread_files = find_unread_files(
        make_filtered_files(DroppedFile(path="yarn.lock", reason="lock_file"))
    )

    result = mark_not_verified(make_result(MISSING), unread_files, REQUIREMENTS)

    assert result.statuses == [MISSING]


def test_running_the_rule_twice_changes_nothing_more():
    unread_files = UnreadFiles(dropped_files=(PREFAB,))
    once = mark_not_verified(make_result(MISSING), unread_files, REQUIREMENTS)
    assert once.statuses[0].status == "NOT_VERIFIED"

    assert mark_not_verified(once, unread_files, REQUIREMENTS) == once


def test_files_beyond_the_list_count_as_unread():
    unread_files = find_unread_files(make_filtered_files(unlisted_file_count=500))

    result = mark_not_verified(make_result(MISSING), unread_files, REQUIREMENTS)

    assert result.statuses[0].status == "NOT_VERIFIED"
    assert result.statuses[0].reason.endswith(
        "500 changed files were not listed by GitHub (it lists at most 3000)"
    )


def test_ten_files_are_named_and_the_rest_counted():
    dropped_files = tuple(
        DroppedFile(path=f"assets/level {number}.prefab", reason="serialized_asset")
        for number in range(12)
    )
    unread_files = UnreadFiles(dropped_files=dropped_files, unlisted_file_count=3)

    text = describe_unread_files(unread_files)

    assert "assets/level 9.prefab (serialized asset)" in text
    assert "level 10.prefab" not in text
    assert text.endswith(
        ", and 2 more; 3 changed files were not listed by GitHub (it lists at most 3000)"
    )


def test_exactly_ten_files_are_all_named_and_nothing_is_counted():
    dropped_files = tuple(
        DroppedFile(path=f"assets/level {number}.prefab", reason="serialized_asset")
        for number in range(MAX_NAMED_DROPPED_FILES)
    )

    text = describe_unread_files(UnreadFiles(dropped_files=dropped_files))

    assert text.endswith("assets/level 9.prefab (serialized asset)")
    assert "more" not in text


def test_unicode_paths_are_named_as_they_are():
    unread_files = UnreadFiles(
        dropped_files=(DroppedFile(path="docs/ündér räte.png", reason="binary_file"),)
    )

    assert "docs/ündér räte.png (binary file)" in describe_unread_files(unread_files)


def test_an_image_does_not_hide_a_forgotten_limit():
    # A web PR that adds a logo must still report the rate limit it forgot.
    unread_files = UnreadFiles(dropped_files=(LOGO,))

    result = mark_not_verified(make_result(MISSING), unread_files, REQUIREMENTS)

    assert result.statuses == [MISSING]


@pytest.mark.parametrize("category", ["functional", "limit", "security"])
def test_an_image_never_holds_a_rule(category: Category):
    requirements = [make_requirement("REQ-002", category=category)]

    result = mark_not_verified(make_result(MISSING), UnreadFiles((LOGO,)), requirements)

    assert result.statuses == [MISSING]


@pytest.mark.parametrize("category", ["ui", "other"])
def test_an_image_may_hold_what_a_person_sees(category: Category):
    requirements = [make_requirement("REQ-002", category=category)]

    result = mark_not_verified(make_result(MISSING), UnreadFiles((LOGO,)), requirements)

    assert result.statuses[0].status == "NOT_VERIFIED"
    assert result.statuses[0].reason.endswith("static/logo.png (binary file)")


@pytest.mark.parametrize("category", get_args(Category))
def test_a_prefab_may_hold_a_requirement_of_any_category(category: Category):
    # In Unity a prefab keeps numbers and the method a button calls (ADR-0015).
    requirements = [make_requirement("REQ-002", category=category)]

    result = mark_not_verified(make_result(MISSING), UnreadFiles((PREFAB,)), requirements)

    assert result.statuses[0].status == "NOT_VERIFIED"
    assert result.statuses[0].reason.endswith("Assets/Shop.prefab (serialized asset)")


def test_each_requirement_names_only_the_files_that_may_hold_it():
    ui_missing = RequirementStatus(req_id="REQ-005", status="MISSING", reason="no badge shown")
    requirements = [*REQUIREMENTS, make_requirement("REQ-005", category="ui")]
    unread_files = UnreadFiles(dropped_files=(LOGO, IGNORED_CAP))

    result = mark_not_verified(make_result(MISSING, ui_missing), unread_files, requirements)

    limit_reason, ui_reason = (status.reason for status in result.statuses)
    assert limit_reason.endswith("did not read: legacy/cap.py (ignored path)")
    assert ui_reason.endswith("static/logo.png (binary file), legacy/cap.py (ignored path)")


def test_unlisted_files_count_for_a_limit_even_when_only_an_image_was_dropped():
    unread_files = UnreadFiles(dropped_files=(LOGO,), unlisted_file_count=5)

    result = mark_not_verified(make_result(MISSING), unread_files, REQUIREMENTS)

    assert result.statuses[0].status == "NOT_VERIFIED"
    assert "logo.png" not in result.statuses[0].reason
    assert result.statuses[0].reason.endswith(
        NOT_VERIFIED_REASON_SEPARATOR
        + "5 changed files were not listed by GitHub (it lists at most 3000)"
    )


@pytest.mark.parametrize(
    "path", ["assets/logo.png", "legacy/package-lock.json", "legacy/api_pb2.py", "bin/app.exe"]
)
def test_an_ignored_path_does_not_hide_the_file_type(path: str):
    # The team ignores the folder, but the file still cannot hold a limit.
    unread_files = UnreadFiles((DroppedFile(path=path, reason="ignored_path"),))

    assert mark_not_verified(make_result(MISSING), unread_files, REQUIREMENTS).statuses == [MISSING]


def test_a_compiled_program_does_not_hide_a_forgotten_button():
    requirements = [make_requirement("REQ-002", category="ui")]
    unread_files = UnreadFiles((DroppedFile(path="bin/app.exe", reason="binary_file"),))

    assert mark_not_verified(make_result(MISSING), unread_files, requirements).statuses == [MISSING]


def test_a_requirement_the_caller_does_not_know_counts_every_unread_file():
    # Nothing is reported MISSING on a guess.
    result = mark_not_verified(make_result(MISSING), UnreadFiles((LOGO,)), requirements=[])

    assert result.statuses[0].status == "NOT_VERIFIED"


def test_files_unreadable_at_the_head_join_the_unread_files_once():
    unread_files = UnreadFiles(dropped_files=(IGNORED_CAP,), unlisted_file_count=2)
    unreadable = DroppedFile(path="src/big_table.py", reason="unreadable_at_head")
    same_path = DroppedFile(path="legacy/cap.py", reason="unreadable_at_head")

    joined = add_dropped_files(unread_files, [unreadable, same_path])

    assert joined.dropped_files == (IGNORED_CAP, unreadable)
    assert joined.unlisted_file_count == 2


def test_a_file_unreadable_at_the_head_turns_missing_into_not_verified():
    unreadable = DroppedFile(path="src/big_table.py", reason="unreadable_at_head")
    unread_files = add_dropped_files(UnreadFiles(dropped_files=()), [unreadable])

    result = mark_not_verified(make_result(MISSING), unread_files, REQUIREMENTS)

    [status] = result.statuses
    assert status.status == "NOT_VERIFIED"
    assert "src/big_table.py (unreadable at head)" in status.reason
