"""NOT_VERIFIED for a requirement that may sit in a file the check never read (ADR-0015)."""

from prdrift.domain.diff import MAX_NAMED_DROPPED_FILES, DroppedFile, FilteredFiles
from prdrift.domain.models import CheckResult, RequirementStatus
from prdrift.domain.unread_files import (
    NOT_VERIFIED_REASON_SEPARATOR,
    UnreadFiles,
    describe_unread_files,
    find_unread_files,
    mark_not_verified,
)

DONE = RequirementStatus(
    req_id="REQ-001", status="DONE", reason="rate is 10%", diff_quote="rate = 0.10"
)
MISSING = RequirementStatus(req_id="REQ-002", status="MISSING", reason="no cap in the code")
CONTRADICTED = RequirementStatus(
    req_id="REQ-003", status="CONTRADICTED", reason="15% for small orders", diff_quote="0.15"
)
NEEDS_DECISION = RequirementStatus(req_id="REQ-004", status="NEEDS_DECISION", reason="gate: x")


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

    result = mark_not_verified(make_result(DONE, MISSING), unread_files)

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

    result = mark_not_verified(make_result(*statuses), unread_files)

    assert result.statuses == list(statuses)


def test_nothing_unread_keeps_missing():
    result = mark_not_verified(make_result(DONE, MISSING), UnreadFiles(dropped_files=()))

    assert result.statuses == [DONE, MISSING]


def test_only_noise_dropped_keeps_missing():
    # A PR that updates a lock file must still report what it forgot.
    unread_files = find_unread_files(
        make_filtered_files(DroppedFile(path="yarn.lock", reason="lock_file"))
    )

    result = mark_not_verified(make_result(MISSING), unread_files)

    assert result.statuses == [MISSING]


def test_running_the_rule_twice_changes_nothing_more():
    unread_files = UnreadFiles(dropped_files=(DroppedFile(path="a.png", reason="binary_file"),))
    once = mark_not_verified(make_result(MISSING), unread_files)

    assert mark_not_verified(once, unread_files) == once


def test_files_beyond_the_list_count_as_unread():
    unread_files = find_unread_files(make_filtered_files(unlisted_file_count=500))

    result = mark_not_verified(make_result(MISSING), unread_files)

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
