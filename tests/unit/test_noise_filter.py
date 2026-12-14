"""Tests for the noise filter over a PR's changed files (ADR-0015)."""

import pytest

from prdrift.domain.diff import (
    ChangedFile,
    DroppedFile,
    filter_changed_files,
    find_noise_reason,
    parse_unified_diff,
)

CODE_PATCH = "@@ -1 +1 @@\n-old = 1\n+new = 2"


def make_file(path: str, **fields) -> ChangedFile:
    """Return a modified text file with one changed line, unless fields say otherwise."""
    fields.setdefault("change_kind", "modified")
    fields.setdefault("patch", CODE_PATCH)
    fields.setdefault("changed_line_ranges", ((1, 1),))
    return ChangedFile(path=path, **fields)


def make_diff(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def kept_paths(changed_files: list[ChangedFile], ignored_paths: list[str]) -> list[str]:
    result = filter_changed_files(changed_files, ignored_paths)
    return [changed_file.path for changed_file in result.kept_files]


def test_code_files_are_kept_in_their_order():
    files = [make_file("src/b.py"), make_file("src/a.py")]

    result = filter_changed_files(files, [])

    assert result.kept_files == tuple(files)
    assert result.dropped_files == ()
    assert result.unlisted_file_count == 0


def test_an_empty_change_list_gives_an_empty_result():
    result = filter_changed_files([], ["docs/**"])

    assert result.kept_files == ()
    assert result.dropped_files == ()


def test_ignored_paths_drop_matching_files_with_the_reason():
    files = [make_file("docs/guide.md"), make_file("src/app.py")]

    result = filter_changed_files(files, ["docs/**"])

    assert kept_paths(files, ["docs/**"]) == ["src/app.py"]
    assert result.dropped_files == (DroppedFile(path="docs/guide.md", reason="ignored_path"),)


def test_one_star_stays_inside_one_folder():
    files = [make_file("vendor/lib.py"), make_file("vendor/deep/lib.py")]

    assert kept_paths(files, ["vendor/*"]) == ["vendor/deep/lib.py"]


def test_a_pattern_that_matches_everything_drops_every_file():
    files = [make_file("src/app.py"), make_file("README.md"), make_file("a/b/c/d.txt")]

    result = filter_changed_files(files, ["**"])

    assert result.kept_files == ()
    assert [dropped.reason for dropped in result.dropped_files] == ["ignored_path"] * 3


def test_ignored_paths_win_over_the_built_in_reason():
    # The comment names the rule the team wrote, not ours.
    result = filter_changed_files([make_file("web/yarn.lock")], ["web/**"])

    assert result.dropped_files == (DroppedFile(path="web/yarn.lock", reason="ignored_path"),)


@pytest.mark.parametrize(
    ("path", "expected_reason"),
    [
        ("package-lock.json", "lock_file"),
        ("backend/uv.lock", "lock_file"),
        ("ios/Podfile.lock", "lock_file"),
        ("rust/Cargo.lock", "lock_file"),
        ("web/pnpm-lock.yaml", "lock_file"),
        ("go.sum", "lock_file"),
        ("static/app.min.js", "generated_file"),
        ("static/app.js.map", "generated_file"),
        ("proto/order_pb2.py", "generated_file"),
        ("cpp/order.pb.cc", "generated_file"),
        ("cpp/order.pb.h", "generated_file"),
        ("ios/Order.pb.swift", "generated_file"),
        ("lib/order.g.dart", "generated_file"),
        ("lib/order.freezed.dart", "generated_file"),
        ("assets/logo.PNG", "binary_file"),
        ("fonts/inter.woff2", "binary_file"),
        ("bin/tool.dll", "binary_file"),
        ("Assets/Prefabs/Button.prefab", "serialized_asset"),
        ("Assets/Scenes/Main.unity", "serialized_asset"),
        ("Assets/Scripts/Shop.cs.meta", "serialized_asset"),
    ],
)
def test_built_in_noise_is_found_by_file_name(path, expected_reason):
    assert find_noise_reason(path) == expected_reason


@pytest.mark.parametrize(
    "path",
    [
        "src/app.py",
        # Numbers and limits of a feature often live in these, so they are read (ADR-0015).
        "Assets/Config/shop.asset",
        "config/limits.json",
        "package.json",
        "docs/lock.md",
        # A folder named like a lock file does not make its files noise.
        "yarn.lock/readme.md",
        "Makefile",
        # Hand-written code next to generated files keeps its usual endings.
        "cpp/order.cc",
        "cpp/order.h",
        "lib/order.dart",
        # WinForms keeps the drawn form here: buttons and fields a requirement may ask for.
        "Forms/Main.Designer.cs",
    ],
)
def test_files_worth_reading_are_not_noise(path):
    assert find_noise_reason(path) is None


def test_a_binary_file_without_a_known_suffix_is_dropped_as_binary():
    binary_file = make_file("tools/firmware", is_binary=True, patch=None, changed_line_ranges=())

    result = filter_changed_files([binary_file], [])

    assert result.dropped_files == (DroppedFile(path="tools/firmware", reason="binary_file"),)


def test_a_file_whose_patch_was_never_read_is_reported_as_not_read():
    # GitHub leaves the patch out of a file too large to show; the file is not binary.
    large_file = make_file("src/huge_table.py", patch=None, changed_line_ranges=())

    result = filter_changed_files([large_file], [])

    assert result.kept_files == ()
    assert result.dropped_files == (DroppedFile(path="src/huge_table.py", reason="no_patch"),)


def test_a_rename_without_changes_is_dropped_as_no_changed_lines():
    renamed_file = make_file(
        "src/new name.py",
        previous_path="src/old name.py",
        change_kind="renamed",
        patch="",
        changed_line_ranges=(),
    )

    result = filter_changed_files([renamed_file], [])

    assert result.dropped_files == (DroppedFile(path="src/new name.py", reason="no_changed_lines"),)


def test_a_file_with_changed_lines_but_no_patch_text_is_kept():
    # A ChangedFile built without its patch text still says which lines changed.
    changed_file = ChangedFile(
        path="src/a.py", change_kind="modified", changed_line_ranges=((1, 2),)
    )

    assert kept_paths([changed_file], []) == ["src/a.py"]


def test_a_rename_with_changes_is_kept():
    renamed_file = make_file("src/b.py", previous_path="src/a.py", change_kind="renamed")

    assert kept_paths([renamed_file], []) == ["src/b.py"]


def test_a_mode_change_and_a_pure_rename_from_a_diff_are_dropped():
    diff = make_diff(
        "diff --git a/scripts/run.sh b/scripts/run.sh",
        "old mode 100644",
        "new mode 100755",
        "diff --git a/src/old.py b/src/new.py",
        "similarity index 100%",
        "rename from src/old.py",
        "rename to src/new.py",
    )

    result = filter_changed_files(parse_unified_diff(diff), [])

    assert result.kept_files == ()
    assert [dropped.reason for dropped in result.dropped_files] == ["no_changed_lines"] * 2


def test_an_emptied_file_is_kept_because_its_lines_were_removed():
    # Every line removed leaves no changed line in the head version, but the hunk is a change.
    diff = make_diff(
        "diff --git a/src/legacy.py b/src/legacy.py",
        "index 1111111..2222222 100644",
        "--- a/src/legacy.py",
        "+++ b/src/legacy.py",
        "@@ -1,2 +0,0 @@",
        "-import os",
        "-print(os.name)",
    )

    assert kept_paths(parse_unified_diff(diff), []) == ["src/legacy.py"]


def test_added_empty_and_deleted_files_are_kept():
    # Both are real changes that a requirement may ask for.
    added_empty = make_file(
        "pkg/__init__.py", change_kind="added", patch="", changed_line_ranges=()
    )
    deleted = make_file("src/old.py", change_kind="deleted", changed_line_ranges=())

    assert kept_paths([added_empty, deleted], []) == ["pkg/__init__.py", "src/old.py"]


def test_unicode_and_spaces_in_paths_are_matched_as_text():
    files = [make_file("docs/ガイド del usuario.md"), make_file("src/über modul.py")]

    result = filter_changed_files(files, ["docs/**"])

    assert [changed_file.path for changed_file in result.kept_files] == ["src/über modul.py"]
    assert result.dropped_files == (
        DroppedFile(path="docs/ガイド del usuario.md", reason="ignored_path"),
    )


def test_files_the_code_host_did_not_list_are_counted():
    files = [make_file(f"src/file_{number}.py") for number in range(3000)]

    result = filter_changed_files(files, [], total_file_count=3500)

    assert len(result.kept_files) == 3000
    assert result.unlisted_file_count == 500


def test_exactly_the_listed_number_leaves_nothing_unlisted():
    files = [make_file(f"src/file_{number}.py") for number in range(3000)]

    assert filter_changed_files(files, [], total_file_count=3000).unlisted_file_count == 0


def test_a_count_below_the_listed_files_does_not_go_negative():
    files = [make_file("src/a.py"), make_file("src/b.py")]

    assert filter_changed_files(files, [], total_file_count=1).unlisted_file_count == 0
