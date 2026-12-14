"""Tests for unified diff parsing: changed files, their kind and their changed lines."""

from prdrift.domain.diff import (
    ChangedFile,
    find_changed_line_ranges,
    parse_unified_diff,
    unquote_git_path,
)


def make_diff(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def test_an_empty_diff_has_no_files():
    assert parse_unified_diff("") == []


def test_an_added_file_has_every_line_changed():
    diff = make_diff(
        "diff --git a/src/billing.py b/src/billing.py",
        "new file mode 100644",
        "index 0000000..1111111",
        "--- /dev/null",
        "+++ b/src/billing.py",
        "@@ -0,0 +1,3 @@",
        "+def total(items):",
        "+    return sum(items)",
        "+",
    )

    assert parse_unified_diff(diff) == [
        ChangedFile(
            path="src/billing.py",
            change_kind="added",
            changed_line_ranges=((1, 3),),
            patch="@@ -0,0 +1,3 @@\n+def total(items):\n+    return sum(items)\n+",
        )
    ]


def test_a_modified_file_marks_only_the_added_lines_of_its_hunks():
    diff = make_diff(
        "diff --git a/src/billing.py b/src/billing.py",
        "index 1111111..2222222 100644",
        "--- a/src/billing.py",
        "+++ b/src/billing.py",
        "@@ -10,4 +10,4 @@ def total(items):",
        "     subtotal = sum(items)",
        "-    return subtotal",
        "+    discount = min(subtotal * 0.1, 50)",
        "+    return subtotal - discount",
        "     # end",
        "@@ -40,2 +40,3 @@ def refund(order):",
        "     order.refund()",
        "+    order.save()",
        "     return order",
    )

    [changed_file] = parse_unified_diff(diff)

    assert changed_file.change_kind == "modified"
    assert changed_file.changed_line_ranges == ((11, 12), (41, 41))


def test_lines_only_removed_mark_the_lines_on_both_sides_of_the_gap():
    patch = make_diff(
        "@@ -5,4 +5,2 @@",
        " first = 1",
        "-second = 2",
        "-third = 3",
        " fourth = 4",
    )

    assert find_changed_line_ranges(patch) == ((5, 6),)


def test_a_removal_at_the_end_of_the_file_marks_the_last_line():
    patch = make_diff("@@ -1,2 +1,1 @@", " kept = 1", "-removed = 2")

    assert find_changed_line_ranges(patch) == ((1, 2),)


def test_a_removal_at_the_end_of_a_hunk_is_marked_before_the_next_hunk_starts():
    patch = make_diff(
        "@@ -1,2 +1,1 @@",
        " kept = 1",
        "-removed = 2",
        "@@ -10,1 +9,2 @@",
        " later = 10",
        "+added = 11",
    )

    assert find_changed_line_ranges(patch) == ((1, 2), (10, 10))


def test_a_removed_line_that_starts_with_dashes_is_a_removal_not_a_header():
    patch = make_diff("@@ -1,2 +1,1 @@", "--- a comment in SQL", " select 1")

    assert find_changed_line_ranges(patch) == ((1, 1),)


def test_neighbouring_changed_lines_merge_into_one_range():
    patch = make_diff("@@ -1,2 +1,4 @@", "+a = 1", " b = 2", "+c = 3", "+d = 4")

    assert find_changed_line_ranges(patch) == ((1, 1), (3, 4))


def test_a_no_newline_marker_changes_no_line_number():
    patch = make_diff(
        "@@ -1,1 +1,2 @@",
        "-value = 1",
        "\\ No newline at end of file",
        "+value = 2",
        "+other = 3",
        "\\ No newline at end of file",
    )

    assert find_changed_line_ranges(patch) == ((1, 2),)


def test_a_patch_without_hunks_has_no_changed_lines():
    assert find_changed_line_ranges("") == ()
    assert find_changed_line_ranges("--- a/x.py\n+++ b/x.py\n") == ()


def test_a_deleted_file_keeps_its_old_path_and_has_no_changed_lines():
    diff = make_diff(
        "diff --git a/src/old.py b/src/old.py",
        "deleted file mode 100644",
        "index 1111111..0000000",
        "--- a/src/old.py",
        "+++ /dev/null",
        "@@ -1,2 +0,0 @@",
        "-import os",
        "-print(os.name)",
    )

    assert parse_unified_diff(diff) == [
        ChangedFile(
            path="src/old.py",
            change_kind="deleted",
            changed_line_ranges=(),
            patch="@@ -1,2 +0,0 @@\n-import os\n-print(os.name)",
        )
    ]


def test_a_rename_without_changes_has_both_paths_and_no_changed_lines():
    diff = make_diff(
        "diff --git a/src/old name.py b/src/new name.py",
        "similarity index 100%",
        "rename from src/old name.py",
        "rename to src/new name.py",
    )

    assert parse_unified_diff(diff) == [
        ChangedFile(path="src/new name.py", previous_path="src/old name.py", change_kind="renamed")
    ]


def test_a_rename_with_changes_marks_the_lines_of_the_new_file():
    diff = make_diff(
        "diff --git a/src/a.py b/src/b.py",
        "similarity index 80%",
        "rename from src/a.py",
        "rename to src/b.py",
        "index 1111111..2222222 100644",
        "--- a/src/a.py",
        "+++ b/src/b.py",
        "@@ -1,1 +1,2 @@",
        " value = 1",
        "+other = 2",
    )

    [changed_file] = parse_unified_diff(diff)

    assert changed_file.path == "src/b.py"
    assert changed_file.previous_path == "src/a.py"
    assert changed_file.changed_line_ranges == ((2, 2),)


def test_a_binary_file_is_marked_and_has_no_changed_lines():
    diff = make_diff(
        "diff --git a/assets/logo.png b/assets/logo.png",
        "index 1111111..2222222 100644",
        "Binary files a/assets/logo.png and b/assets/logo.png differ",
    )

    assert parse_unified_diff(diff) == [
        ChangedFile(path="assets/logo.png", change_kind="modified", is_binary=True)
    ]


def test_a_git_binary_patch_is_marked_binary():
    diff = make_diff(
        "diff --git a/data/model.bin b/data/model.bin",
        "new file mode 100644",
        "index 0000000..2222222",
        "GIT binary patch",
        "literal 4",
        "LcmZQzU|;|M00aO5",
    )

    [changed_file] = parse_unified_diff(diff)

    assert changed_file.is_binary
    assert changed_file.change_kind == "added"


def test_a_path_with_spaces_and_the_trailing_tab_of_git_is_read_whole():
    diff = make_diff(
        "diff --git a/docs/my notes.md b/docs/my notes.md",
        "index 1111111..2222222 100644",
        "--- a/docs/my notes.md\t",
        "+++ b/docs/my notes.md\t",
        "@@ -1 +1 @@",
        "-old",
        "+new",
    )

    [changed_file] = parse_unified_diff(diff)

    assert changed_file.path == "docs/my notes.md"
    assert changed_file.changed_line_ranges == ((1, 1),)


def test_a_quoted_non_ascii_path_is_decoded_from_its_octal_bytes():
    shin = "\N{HEBREW LETTER SHIN}"
    diff = make_diff(
        'diff --git "a/docs/\\327\\251.md" "b/docs/\\327\\251.md"',
        "new file mode 100644",
        "--- /dev/null",
        '+++ "b/docs/\\327\\251.md"',
        "@@ -0,0 +1 @@",
        "+text",
    )

    [changed_file] = parse_unified_diff(diff)

    assert changed_file.path == f"docs/{shin}.md"


def test_unquote_git_path_decodes_escapes_and_leaves_plain_paths_alone():
    assert unquote_git_path("src/plain.py") == "src/plain.py"
    assert unquote_git_path('"a/say \\"hi\\".txt"') == 'a/say "hi".txt'
    assert unquote_git_path('"a/back\\\\slash\\ttab"') == "a/back\\slash\ttab"
    assert unquote_git_path('"') == '"'


def test_windows_line_endings_in_the_diff_give_the_same_files():
    diff = make_diff(
        "diff --git a/src/a.py b/src/a.py",
        "--- a/src/a.py",
        "+++ b/src/a.py",
        "@@ -1 +1,2 @@",
        " value = 1",
        "+other = 2",
    )

    assert parse_unified_diff(diff.replace("\n", "\r\n")) == parse_unified_diff(diff)


def test_several_files_come_back_in_diff_order():
    diff = make_diff(
        "diff --git a/b.py b/b.py",
        "--- a/b.py",
        "+++ b/b.py",
        "@@ -1 +1 @@",
        "-x = 1",
        "+x = 2",
        "diff --git a/a.py b/a.py",
        "deleted file mode 100644",
        "--- a/a.py",
        "+++ /dev/null",
        "@@ -1 +0,0 @@",
        "-y = 1",
    )

    assert [changed_file.path for changed_file in parse_unified_diff(diff)] == ["b.py", "a.py"]


def test_text_before_the_first_file_header_is_skipped():
    diff = "From 1234 Mon Sep 17 00:00:00 2001\nSubject: change\n\n" + make_diff(
        "diff --git a/a.py b/a.py", "--- a/a.py", "+++ b/a.py", "@@ -1 +1 @@", "-a", "+b"
    )

    assert [changed_file.path for changed_file in parse_unified_diff(diff)] == ["a.py"]


def test_a_section_whose_path_cannot_be_read_is_skipped():
    diff = make_diff("diff --git broken", "index 1111111..2222222 100644")

    assert parse_unified_diff(diff) == []
