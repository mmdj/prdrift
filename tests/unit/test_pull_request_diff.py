"""Tests for reading a PR's diff in one request or assembled from its file list (ADR-0015)."""

import logging

import pytest

from prdrift.adapters.vcs.github import convert_listed_file
from prdrift.application.diff_source import CodeHostTemporaryError, DiffTooLargeError
from prdrift.application.pull_request_diff import (
    describe_nothing_to_check,
    read_pull_request_diff,
)
from prdrift.domain.diff import (
    MAX_NAMED_DROPPED_FILES,
    ChangedFile,
    DroppedFile,
    FilteredFiles,
    PullRequestFiles,
    assemble_unified_diff,
    find_changed_line_ranges,
    parse_unified_diff,
    quote_git_path,
    unquote_git_path,
)
from prdrift.domain.models import CodeChange
from tests.fakes import FakeGitHubClient

REPOSITORY = "octo-org/shop"
NUMBER = 7
BASE_SHA = "b" * 40
HEAD_SHA = "a" * 40

# The whole diff as GitHub returns it in one request: "index" lines, a tab after a path with a
# space, a quoted non-ASCII path, a binary file, a lock file and a rename without changes.
WHOLE_DIFF = (
    "diff --git a/src/pricing.py b/src/pricing.py\n"
    "index 1111111..2222222 100644\n"
    "--- a/src/pricing.py\n"
    "+++ b/src/pricing.py\n"
    "@@ -1,2 +1,3 @@\n"
    " def price(total):\n"
    "-    return total\n"
    "+    discount = min(total * 0.1, 50)\n"
    "+    return total - discount\n"
    "diff --git a/src/new module.py b/src/new module.py\n"
    "new file mode 100644\n"
    "index 0000000..3333333\n"
    "--- /dev/null\n"
    "+++ b/src/new module.py\t\n"
    "@@ -0,0 +1 @@\n"
    "+CAP = 50\n"
    "diff --git a/src/old.py b/src/old.py\n"
    "deleted file mode 100644\n"
    "index 4444444..0000000\n"
    "--- a/src/old.py\n"
    "+++ /dev/null\n"
    "@@ -1 +0,0 @@\n"
    "-OLD = 1\n"
    "diff --git a/src/cart.py b/src/basket.py\n"
    "similarity index 90%\n"
    "rename from src/cart.py\n"
    "rename to src/basket.py\n"
    "index 5555555..6666666 100644\n"
    "--- a/src/cart.py\n"
    "+++ b/src/basket.py\n"
    "@@ -1 +1 @@\n"
    "-class Cart:\n"
    "+class Basket:\n"
    "diff --git a/src/a.py b/src/moved.py\n"
    "similarity index 100%\n"
    "rename from src/a.py\n"
    "rename to src/moved.py\n"
    "diff --git a/yarn.lock b/yarn.lock\n"
    "index 7777777..8888888 100644\n"
    "--- a/yarn.lock\n"
    "+++ b/yarn.lock\n"
    "@@ -1 +1 @@\n"
    "-left-pad@1.0.0\n"
    "+left-pad@1.3.0\n"
    "diff --git a/logo.png b/logo.png\n"
    "index 9999999..aaaaaaa 100644\n"
    "Binary files a/logo.png and b/logo.png differ\n"
    "diff --git a/src/win.py b/src/win.py\n"
    "index ddddddd..eeeeeee 100644\n"
    "--- a/src/win.py\n"
    "+++ b/src/win.py\n"
    "@@ -1,2 +1,2 @@\n"
    " a = 1\r\n"
    "-b = 2\r\n"
    "+b = 3\r\n"
    'diff --git "a/docs/caf\\303\\251.md" "b/docs/caf\\303\\251.md"\n'
    "index bbbbbbb..ccccccc 100644\n"
    '--- "a/docs/caf\\303\\251.md"\n'
    '+++ "b/docs/caf\\303\\251.md"\n'
    "@@ -1 +1 @@\n"
    "-old\n"
    "+new\n"
)
# The same PR as GitHub's file list gives it: one item per file, each with its own patch.
LISTED_FILES = [
    {
        "filename": "src/pricing.py",
        "status": "modified",
        "changes": 3,
        "patch": "@@ -1,2 +1,3 @@\n def price(total):\n-    return total\n"
        "+    discount = min(total * 0.1, 50)\n+    return total - discount",
    },
    {"filename": "src/new module.py", "status": "added", "changes": 1, "patch": "@@ -0,0 +1 @@\n+CAP = 50"},
    {"filename": "src/old.py", "status": "removed", "changes": 1, "patch": "@@ -1 +0,0 @@\n-OLD = 1"},
    {
        "filename": "src/basket.py",
        "previous_filename": "src/cart.py",
        "status": "renamed",
        "changes": 2,
        "patch": "@@ -1 +1 @@\n-class Cart:\n+class Basket:",
    },
    {"filename": "src/moved.py", "previous_filename": "src/a.py", "status": "renamed", "changes": 0},
    {
        "filename": "yarn.lock",
        "status": "modified",
        "changes": 2,
        "patch": "@@ -1 +1 @@\n-left-pad@1.0.0\n+left-pad@1.3.0",
    },
    {"filename": "logo.png", "status": "modified", "changes": 0, "sha": "d" * 40},
    # Windows line ends: GitHub keeps "\r" inside the patch, also on its last line.
    {
        "filename": "src/win.py",
        "status": "modified",
        "changes": 2,
        "patch": "@@ -1,2 +1,2 @@\n a = 1\r\n-b = 2\r\n+b = 3\r",
    },
    {"filename": "docs/café.md", "status": "modified", "changes": 2, "patch": "@@ -1 +1 @@\n-old\n+new"},
]  # fmt: skip


def make_code_change(diff: str, changed_files: tuple[str, ...]) -> CodeChange:
    return CodeChange(
        base_ref="main",
        head_ref="feature",
        merge_base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
        changed_files=changed_files,
        diff=diff,
    )


def make_listed_files() -> PullRequestFiles:
    changed_files = tuple(convert_listed_file(item, REPOSITORY) for item in LISTED_FILES)
    return PullRequestFiles(changed_files=changed_files, total_file_count=len(changed_files))


def make_github(change_error: Exception | None = None, total_file_count: int | None = None):
    listed_files = make_listed_files()
    if total_file_count is not None:
        listed_files = listed_files.model_copy(update={"total_file_count": total_file_count})
    paths = tuple(str(item["filename"]) for item in LISTED_FILES)
    return FakeGitHubClient(
        code_change=make_code_change(WHOLE_DIFF, paths),
        change_error=change_error,
        pull_request_files=listed_files,
    )


def test_assembled_diff_of_a_small_pull_request_equals_the_filtered_whole_diff():
    whole_github = make_github()
    assembled_github = make_github(change_error=DiffTooLargeError("too large"))

    whole = read_pull_request_diff(whole_github, REPOSITORY, NUMBER, ())
    assembled = read_pull_request_diff(assembled_github, REPOSITORY, NUMBER, ())

    assert whole_github.file_list_requests == []
    assert assembled_github.file_list_requests == [(REPOSITORY, NUMBER)]
    assert assembled.code_change == whole.code_change
    assert assembled.filtered_files == whole.filtered_files


def test_both_ways_drop_the_noise_and_keep_the_code():
    pull_request_diff = read_pull_request_diff(make_github(), REPOSITORY, NUMBER, ())

    kept_paths = [changed_file.path for changed_file in pull_request_diff.filtered_files.kept_files]
    assert kept_paths == [
        "src/pricing.py",
        "src/new module.py",
        "src/old.py",
        "src/basket.py",
        "src/win.py",
        "docs/café.md",
    ]
    assert pull_request_diff.filtered_files.dropped_files == (
        DroppedFile(path="src/moved.py", reason="no_changed_lines"),
        DroppedFile(path="yarn.lock", reason="lock_file"),
        DroppedFile(path="logo.png", reason="binary_file"),
    )
    diff = pull_request_diff.code_change.diff
    assert "left-pad" not in diff
    assert "logo.png" not in diff
    assert "+    return total - discount\n" in diff
    # Linking reads every changed path, the dropped ones too.
    assert "yarn.lock" in pull_request_diff.code_change.changed_files


def test_ignored_paths_skip_the_whole_diff_and_drop_their_files():
    github = make_github()

    pull_request_diff = read_pull_request_diff(github, REPOSITORY, NUMBER, ["docs/**"])

    assert github.change_requests == []
    assert DroppedFile(path="docs/café.md", reason="ignored_path") in (
        pull_request_diff.filtered_files.dropped_files
    )
    assert "café" not in pull_request_diff.code_change.diff


def test_windows_line_ends_give_the_same_diff_on_both_ways():
    whole_section = (
        "diff --git a/src/win.py b/src/win.py\n"
        "--- a/src/win.py\n"
        "+++ b/src/win.py\n"
        "@@ -1 +1 @@\n"
        "-a = 1\r\n"
        "+a = 2\r\n"
    )
    # GitHub keeps "\r" in the per-file patch, also on its last line, which has no "\n".
    listed_file = convert_listed_file(
        {
            "filename": "src/win.py",
            "status": "modified",
            "changes": 2,
            "patch": "@@ -1 +1 @@\n-a = 1\r\n+a = 2\r",
        },
        REPOSITORY,
    )
    [whole_file] = parse_unified_diff(whole_section)

    assert listed_file == whole_file
    assert "\r" not in assemble_unified_diff([listed_file])


def test_each_dropped_file_is_logged_with_its_reason(caplog):
    caplog.set_level(logging.DEBUG, logger="prdrift.application.pull_request_diff")

    read_pull_request_diff(make_github(), REPOSITORY, NUMBER, ())

    assert "dropped yarn.lock: lock_file" in caplog.text
    assert "dropped logo.png: binary_file" in caplog.text
    assert "dropped src/moved.py: no_changed_lines" in caplog.text
    assert "dropped src/pricing.py" not in caplog.text


def test_files_the_code_host_did_not_list_are_counted():
    github = make_github(change_error=DiffTooLargeError("too large"), total_file_count=3005)

    pull_request_diff = read_pull_request_diff(github, REPOSITORY, NUMBER, ())

    assert pull_request_diff.filtered_files.unlisted_file_count == 3005 - len(LISTED_FILES)


def test_other_code_host_errors_are_not_swallowed():
    github = make_github(change_error=CodeHostTemporaryError("GitHub is down"))

    with pytest.raises(CodeHostTemporaryError):
        read_pull_request_diff(github, REPOSITORY, NUMBER, ())
    assert github.file_list_requests == []


@pytest.mark.parametrize(
    "changed_file",
    [
        ChangedFile(path="src/a.py", change_kind="modified", patch="@@ -1 +1 @@\n-a\n+b"),
        ChangedFile(path="src/new.py", change_kind="added", patch="@@ -0,0 +1 @@\n+a"),
        ChangedFile(path="src/empty.py", change_kind="added", patch=""),
        ChangedFile(path="src/gone.py", change_kind="deleted", patch="@@ -1 +0,0 @@\n-a"),
        ChangedFile(
            path="src/new name.py",
            previous_path="src/old name.py",
            change_kind="renamed",
            patch="@@ -1 +1 @@\n-a\n+b",
        ),
        ChangedFile(path="docs/naïve 日本.md", change_kind="modified", patch="@@ -1 +1 @@\n-a\n+b"),
        ChangedFile(path='src/say "hi".py', change_kind="modified", patch="@@ -1 +1 @@\n-a\n+b"),
        ChangedFile(
            path="src/back\\slash\ttab.py", change_kind="modified", patch="@@ -1 +1 @@\n-a\n+b"
        ),
        ChangedFile(
            path="src/no newline.py",
            change_kind="modified",
            patch="@@ -1 +1 @@\n-a\n\\ No newline at end of file\n+b\n\\ No newline at end of file",
        ),
    ],
    ids=["modified", "added", "empty", "deleted", "renamed", "unicode", "quote", "escapes", "eof"],
)
def test_an_assembled_file_reads_back_as_the_same_file(changed_file):
    patch = changed_file.patch or ""
    with_line_ranges = changed_file.model_copy(
        update={"changed_line_ranges": find_changed_line_ranges(patch)}
    )

    [read_back] = parse_unified_diff(assemble_unified_diff([changed_file]))

    assert read_back == with_line_ranges


def test_no_files_assemble_into_an_empty_diff():
    assert assemble_unified_diff([]) == ""


@pytest.mark.parametrize(
    "path",
    ["plain/path.py", "with space.py", 'quote".py', "back\\slash.py", "new\nline.py", "café.py"],
)
def test_a_quoted_path_reads_back_as_the_same_path(path):
    assert unquote_git_path(quote_git_path(path)) == path


def test_only_paths_with_special_characters_are_quoted():
    assert quote_git_path("src/café.py") == "src/café.py"
    assert quote_git_path('a"b') == '"a\\"b"'
    assert quote_git_path("a\x01b") == '"a\\001b"'


def test_nothing_to_check_names_the_dropped_files_with_their_reasons():
    filtered_files = FilteredFiles(
        kept_files=(),
        dropped_files=(DroppedFile(path="yarn.lock", reason="lock_file"),),
    )

    text = describe_nothing_to_check(filtered_files)

    assert "yarn.lock (lock file)" in text
    assert "nothing is checked" in text


def test_nothing_to_check_names_only_the_first_files_and_counts_the_rest():
    dropped_files = tuple(
        DroppedFile(path=f"assets/{index}.prefab", reason="serialized_asset") for index in range(15)
    )
    filtered_files = FilteredFiles(
        kept_files=(), dropped_files=dropped_files, unlisted_file_count=4
    )

    text = describe_nothing_to_check(filtered_files)

    assert f"assets/{MAX_NAMED_DROPPED_FILES - 1}.prefab" in text
    assert f"assets/{MAX_NAMED_DROPPED_FILES}.prefab" not in text
    assert f"and {15 - MAX_NAMED_DROPPED_FILES} more" in text
    assert "4 changed files were not listed by GitHub" in text


def test_nothing_to_check_for_a_pull_request_without_files():
    text = describe_nothing_to_check(FilteredFiles(kept_files=(), dropped_files=()))

    assert text == "this pull request changes no file, so there is nothing to check"
