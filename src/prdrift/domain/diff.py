"""Unified diff parsing: which files a PR changed, how, and which of their lines (PRD F-07, F-10).

A unified diff is the text "git diff" prints and GitHub returns for a PR. Retrieval needs two facts
from it per file: whether the file still exists as text at the head commit, and which lines of that
version the PR added or changed, so that the code around them can be preferred.

The noise filter over this list of files (ADR-0015) is here too: it drops the files a check
should not read (ignored_paths, lock files, generated files, binaries, serialized assets, files
with no changed line) and says why for each one, so the PR comment can list what was not read.
assemble_unified_diff() joins the kept files into one diff again.

Paths from GitHub always use "/", on every operating system, so they are matched as PurePosixPath:
it works on the text only and never looks at the disk. full_match reads "*" as "inside one folder"
and "**" as "any number of folders"; fnmatch would let "*" cross "/" and catch nested files.
"""

import re
from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel

from prdrift.domain.code_chunks import split_into_lines

ChangeKind = Literal["added", "modified", "deleted", "renamed"]
# The first and the last line of a range in the head version of a file, counted from 1, both
# included, like the line numbers of a CodeChunk.
LineRange = tuple[int, int]

FILE_HEADER_PREFIX = "diff --git "
# "@@ -12,5 +14,7 @@": only the first line number of the head version is needed; the counts are
# not, because the lines of the hunk are read one by one.
HUNK_HEADER_PATTERN = re.compile(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
# Git puts a path in double quotes when it has a quote, a backslash or a control character, and
# also a non-ASCII letter unless core.quotePath is false. Inside, a backslash starts an escape.
QUOTED_PATH_PATTERN = r'"(?:[^"\\]|\\.)*"'
HEADER_PATHS_PATTERN = re.compile(rf"({QUOTED_PATH_PATTERN}|\S+) ({QUOTED_PATH_PATTERN}|\S+)")
# The one-letter escapes git writes inside a quoted path; any other character is an octal byte.
PATH_ESCAPES = {"a": "\a", "b": "\b", "t": "\t", "n": "\n", "v": "\v", "f": "\f", "r": "\r"}
# The same escapes the other way round, for writing a quoted path.
PATH_ESCAPE_LETTERS = {character: letter for letter, character in PATH_ESCAPES.items()}
NO_FILE = "/dev/null"
# GitHub's file list does not say a file's mode; an assembled diff writes the mode of a regular
# file, which is what almost every changed file has.
DEFAULT_FILE_MODE = "100644"

# How many dropped files a PR comment names; the rest are counted, so a PR of 3000 asset files
# does not fill the comment with paths.
MAX_NAMED_DROPPED_FILES = 10

# Why the noise filter dropped a file. The PR comment names the reason next to the file.
DropReason = Literal[
    # The path matches ignored_paths in .prdrift.yml: the team chose not to check it.
    "ignored_path",
    # A dependency lock file: written by a package manager, not by a person.
    "lock_file",
    # Minified, compiled or code-generated output: its source is checked, not the output.
    "generated_file",
    # Images, fonts, archives, compiled libraries: no text lines to read.
    "binary_file",
    # Scene, prefab and animation files of game engines: mostly numbers and internal IDs.
    "serialized_asset",
    # GitHub sent no patch for a changed file (too large to show): the file was not read.
    "no_patch",
    # Only the path or the file mode changed: there is no changed line to check.
    "no_changed_lines",
    # Kept by the filter, but a PR over the size cap reads it at the head commit and could not:
    # over the size limit, not UTF-8 text, or gone. Not set by the noise filter itself.
    "unreadable_at_head",
]

# Every "*.lock" file (yarn.lock, uv.lock, poetry.lock, Cargo.lock, Podfile.lock) is written and
# updated by a package manager, not by a person.
LOCK_FILE_SUFFIX = ".lock"
# Lock files whose names do not end with ".lock".
LOCK_FILE_NAMES = frozenset({"go.sum", "package-lock.json", "packages.lock.json", "pnpm-lock.yaml"})
# Endings of file names that tools generate from a readable source, which stays in the check.
# Compared with the end of the lower-case name, so endings with two dots ("_pb2.py", ".min.js")
# work too. ".designer.cs" is not here on purpose: WinForms keeps the form a developer drew in
# that file, so a UI requirement may be implemented only there.
GENERATED_FILE_ENDINGS = (
    ".min.js",
    ".min.css",
    ".js.map",
    ".css.map",
    "_pb2.py",
    "_pb2.pyi",
    "_pb2_grpc.py",
    ".pb.go",
    ".pb.cc",
    ".pb.h",
    ".pb.swift",
    ".g.dart",
    ".freezed.dart",
    ".g.cs",
    ".generated.cs",
)
BINARY_FILE_SUFFIXES = frozenset(
    {
        # Images and design files.
        ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".tif", ".tiff", ".psd",
        ".tga", ".exr", ".hdr",
        # Documents, archives and packages.
        ".pdf", ".zip", ".gz", ".tgz", ".tar", ".7z", ".rar", ".jar", ".whl", ".nupkg",
        # Compiled code.
        ".exe", ".dll", ".so", ".dylib", ".a", ".o", ".lib", ".class", ".pyc", ".wasm",
        # Fonts.
        ".ttf", ".otf", ".woff", ".woff2", ".eot",
        # Sound, video and 3D models.
        ".mp3", ".wav", ".ogg", ".mp4", ".mov", ".avi", ".webm", ".fbx", ".blend", ".obj",
    }
)  # fmt: skip
# Serialized game engine assets (Unity). ".asset" and ".json" are kept on purpose: numbers and
# limits of a feature often live there (ADR-0015, decision 5).
SERIALIZED_ASSET_SUFFIXES = frozenset(
    {
        ".prefab",
        ".unity",
        ".anim",
        ".controller",
        ".overridecontroller",
        ".meta",
        ".mat",
        ".mask",
        ".physicmaterial",
        ".playable",
        ".spriteatlas",
        ".lighting",
    }
)


class ChangedFile(BaseModel, frozen=True):
    """One file of a diff: its path at the head, how it changed and which of its lines."""

    # The path at the head commit; for a deleted file, the path it had before.
    path: str
    # The path before a rename; None when the file kept its path.
    previous_path: str | None = None
    change_kind: ChangeKind
    # Git prints only "Binary files differ" for such a file: it has no lines to compare.
    is_binary: bool = False
    # Lines of the head version that the PR added or changed, sorted, without overlaps. Where lines
    # were only removed, the line before and the line after the gap count as changed.
    changed_line_ranges: tuple[LineRange, ...] = ()
    # The hunks of this file, from its first "@@" line, without the file headers: the "patch"
    # GitHub sends per file. "" when the file has no hunk (a pure rename, a mode change, a binary
    # file); None when the patch was never read (GitHub leaves it out for very large files).
    patch: str | None = ""


class PullRequestFiles(BaseModel, frozen=True):
    """The changed files a code host listed for a PR, and how many the PR changed in all."""

    changed_files: tuple[ChangedFile, ...]
    # The code host's own count; more than len(changed_files) when its list stopped early.
    total_file_count: int


class DroppedFile(BaseModel, frozen=True):
    """A changed file the noise filter left out of the check, and why."""

    path: str
    reason: DropReason


class FilteredFiles(BaseModel, frozen=True):
    """The result of the noise filter: files to check, files left out and files never listed."""

    kept_files: tuple[ChangedFile, ...]
    dropped_files: tuple[DroppedFile, ...]
    # Changed files the code host did not list at all (GitHub lists at most 3000). Their paths
    # are unknown, so only the number can be reported.
    unlisted_file_count: int = 0


def name_dropped_files(dropped_files: Sequence[DroppedFile]) -> str:
    """Return up to 10 dropped files with their reasons and how many more, for a PR comment."""
    named_files = [
        f"{dropped_file.path} ({dropped_file.reason.replace('_', ' ')})"
        for dropped_file in dropped_files[:MAX_NAMED_DROPPED_FILES]
    ]
    text = ", ".join(named_files)
    more_count = len(dropped_files) - len(named_files)
    if more_count > 0:
        text += f", and {more_count} more"
    return text


def describe_unlisted_files(unlisted_file_count: int) -> str:
    """Return the sentence that counts the changed files the code host did not list."""
    return f"{unlisted_file_count} changed files were not listed by GitHub (it lists at most 3000)"


def find_changed_line_ranges(patch: str) -> tuple[LineRange, ...]:
    """Return the ranges of head-version lines that the hunks of one file's patch add or change.

    The patch is the part of a unified diff that starts at the first "@@" line; lines before it
    (the file headers) are skipped, so a whole file section of a diff works too.
    """
    changed_lines: set[int] = set()
    # The head-version number of the next line of the hunk; None before the first hunk.
    next_line: int | None = None
    # True after removed lines that no added line has replaced yet.
    has_pending_removal = False
    for line in split_into_lines(patch):
        hunk_header = HUNK_HEADER_PATTERN.match(line)
        if hunk_header is not None or line.startswith(" "):
            if has_pending_removal and next_line is not None:
                add_removal_neighbours(changed_lines, next_line)
            has_pending_removal = False
        if hunk_header is not None:
            next_line = int(hunk_header.group(1))
        elif next_line is None:
            continue
        elif line.startswith("+"):
            changed_lines.add(next_line)
            next_line += 1
            has_pending_removal = False
        elif line.startswith("-"):
            has_pending_removal = True
        elif line.startswith(" "):
            next_line += 1
        # "\ No newline at end of file" and an empty line at the end change no line number.
    if has_pending_removal and next_line is not None:
        add_removal_neighbours(changed_lines, next_line)
    return merge_into_ranges(changed_lines)


def add_removal_neighbours(changed_lines: set[int], next_line: int) -> None:
    """Mark the head-version lines on both sides of a gap where lines were only removed.

    The removed lines sat between next_line - 1 and next_line. A file emptied by the PR has no
    lines left, so nothing is marked for it (line 0 does not exist).
    """
    for line_number in (next_line - 1, next_line):
        if line_number >= 1:
            changed_lines.add(line_number)


def merge_into_ranges(line_numbers: set[int]) -> tuple[LineRange, ...]:
    """Return the line numbers as sorted ranges of consecutive lines."""
    ranges: list[LineRange] = []
    for line_number in sorted(line_numbers):
        if ranges and ranges[-1][1] == line_number - 1:
            ranges[-1] = (ranges[-1][0], line_number)
        else:
            ranges.append((line_number, line_number))
    return tuple(ranges)


def parse_unified_diff(diff: str) -> list[ChangedFile]:
    """Return one ChangedFile per file section of a git-style unified diff, in diff order.

    A section whose path cannot be read is skipped rather than guessed: a wrong path would make
    retrieval read the wrong file.
    """
    changed_files = []
    for section in split_into_file_sections(diff):
        changed_file = parse_file_section(section)
        if changed_file is not None:
            changed_files.append(changed_file)
    return changed_files


def split_into_file_sections(diff: str) -> list[list[str]]:
    """Return the lines of the diff grouped by file, each group starting at its "diff --git" line.

    Lines inside a hunk always start with "+", "-", " " or "\\", so a line that starts with
    "diff --git " is always the header of the next file.
    """
    sections: list[list[str]] = []
    for line in split_into_lines(diff):
        if line.startswith(FILE_HEADER_PREFIX):
            sections.append([line])
        elif sections:
            sections[-1].append(line)
    return sections


def parse_file_section(section: list[str]) -> ChangedFile | None:
    """Return the changed file of one section, or None when its path cannot be read."""
    old_path, new_path = read_header_paths(section[0].removeprefix(FILE_HEADER_PREFIX))
    change_kind: ChangeKind = "modified"
    is_binary = False
    for line in section[1:]:
        if line.startswith("@@"):
            break
        if line.startswith("new file mode"):
            change_kind = "added"
        elif line.startswith("deleted file mode"):
            change_kind = "deleted"
        elif line.startswith("rename from "):
            old_path = unquote_git_path(line.removeprefix("rename from "))
            change_kind = "renamed"
        elif line.startswith("rename to "):
            new_path = unquote_git_path(line.removeprefix("rename to "))
            change_kind = "renamed"
        elif line.startswith("Binary files ") or line == "GIT binary patch":
            is_binary = True
        elif line.startswith("--- "):
            old_path = read_marker_path(line.removeprefix("--- "), "a/", old_path)
        elif line.startswith("+++ "):
            new_path = read_marker_path(line.removeprefix("+++ "), "b/", new_path)

    if change_kind == "deleted":
        path = old_path
    else:
        path = new_path
    if not path:
        return None
    previous_path = None
    if change_kind == "renamed" and old_path != new_path:
        previous_path = old_path
    return ChangedFile(
        path=path,
        previous_path=previous_path,
        change_kind=change_kind,
        is_binary=is_binary,
        changed_line_ranges=find_changed_line_ranges("\n".join(section)),
        patch=read_hunks(section),
    )


def read_hunks(section: list[str]) -> str:
    """Return the lines of a file section from its first "@@" line on, or "" with no hunk.

    Like GitHub's per-file patch, it has no newline at the end. A hunk line never is empty (it
    starts with "+", "-", " " or "\\"), so only the line end of the diff itself is removed.
    """
    for index, line in enumerate(section):
        if line.startswith("@@"):
            return "\n".join(section[index:]).rstrip("\n")
    return ""


def read_header_paths(header: str) -> tuple[str | None, str | None]:
    """Return the old and new path of "a/{old} b/{new}", or None for a path that is unclear.

    Unquoted paths may hold spaces, so the header is first read as one path written twice, which
    is every file that kept its path. A renamed file with spaces stays unclear here; its "rename
    from" and "rename to" lines give both paths anyway.
    """
    # "a/{path} b/{path}" is 2 * len(path) + 5 characters long.
    path_length = (len(header) - 5) // 2
    path = header[2 : 2 + path_length]
    if header == f"a/{path} b/{path}":
        return path, path
    match = HEADER_PATHS_PATTERN.fullmatch(header)
    if match is None:
        return None, None
    old_path = unquote_git_path(match.group(1)).removeprefix("a/")
    new_path = unquote_git_path(match.group(2)).removeprefix("b/")
    return old_path, new_path


def read_marker_path(marker: str, prefix: str, current_path: str | None) -> str | None:
    """Return the path of a "---" or "+++" line, or current_path for /dev/null (no file there).

    Git ends such a line with a tab when the path has a space; the tab is not part of the path.
    """
    marker = marker.removesuffix("\t")
    if marker == NO_FILE:
        return current_path
    return unquote_git_path(marker).removeprefix(prefix)


def unquote_git_path(text: str) -> str:
    """Return a path as it is on disk; a path in double quotes has its escapes decoded.

    Inside quotes git writes every byte of a non-ASCII letter as a backslash and three octal
    digits, so the bytes are collected first and decoded as UTF-8 at the end.
    """
    if len(text) < 2 or not (text.startswith('"') and text.endswith('"')):
        return text
    body = text[1:-1]
    path_bytes = bytearray()
    index = 0
    while index < len(body):
        character = body[index]
        if character != "\\" or index + 1 == len(body):
            path_bytes.extend(character.encode("utf-8", errors="replace"))
            index += 1
            continue
        escaped = body[index + 1]
        octal_digits = body[index + 1 : index + 4]
        if len(octal_digits) == 3 and all(digit in "01234567" for digit in octal_digits):
            path_bytes.append(int(octal_digits, 8) & 0xFF)
            index += 4
        else:
            path_bytes.extend(PATH_ESCAPES.get(escaped, escaped).encode("utf-8"))
            index += 2
    return path_bytes.decode("utf-8", errors="replace")


def matches_any_pattern(file_path: str, patterns: Sequence[str]) -> bool:
    """Say whether a repository path matches at least one glob pattern."""
    path = PurePosixPath(file_path)
    return any(path.full_match(pattern) for pattern in patterns)


def find_noise_reason(file_path: str) -> DropReason | None:
    """Return why a path is noise by its name alone, or None for a file worth reading."""
    file_name = PurePosixPath(file_path).name.lower()
    suffix = PurePosixPath(file_name).suffix
    if file_name in LOCK_FILE_NAMES or suffix == LOCK_FILE_SUFFIX:
        return "lock_file"
    if file_name.endswith(GENERATED_FILE_ENDINGS):
        return "generated_file"
    if suffix in BINARY_FILE_SUFFIXES:
        return "binary_file"
    if suffix in SERIALIZED_ASSET_SUFFIXES:
        return "serialized_asset"
    return None


def find_drop_reason(changed_file: ChangedFile, ignored_paths: Sequence[str]) -> DropReason | None:
    """Return why the noise filter drops this file, or None when the check should read it.

    The team's own ignored_paths come first, so the comment names the rule the team wrote.
    """
    if matches_any_pattern(changed_file.path, ignored_paths):
        return "ignored_path"
    noise_reason = find_noise_reason(changed_file.path)
    if noise_reason is not None:
        return noise_reason
    if changed_file.is_binary:
        return "binary_file"
    if changed_file.patch is None:
        return "no_patch"
    # An added file with no hunk is empty and a deleted one is gone: both are real changes, which
    # a requirement may ask for. Only a modified or renamed file without hunks changed no line.
    # Both facts are asked, so a file built with changed lines but without its patch text stays.
    has_no_hunks = "@@" not in changed_file.patch
    has_no_changed_lines = not changed_file.changed_line_ranges
    if (
        changed_file.change_kind in ("modified", "renamed")
        and has_no_hunks
        and has_no_changed_lines
    ):
        return "no_changed_lines"
    return None


def filter_changed_files(
    changed_files: Sequence[ChangedFile],
    ignored_paths: Sequence[str],
    total_file_count: int | None = None,
) -> FilteredFiles:
    """Split a PR's changed files into the ones to check and the dropped ones (ADR-0015).

    total_file_count is how many files the PR changed by the code host's count; when it is more
    than the files given, the rest were never listed and are reported as a number.
    """
    kept_files: list[ChangedFile] = []
    dropped_files: list[DroppedFile] = []
    for changed_file in changed_files:
        reason = find_drop_reason(changed_file, ignored_paths)
        if reason is None:
            kept_files.append(changed_file)
        else:
            dropped_files.append(DroppedFile(path=changed_file.path, reason=reason))
    unlisted_file_count = 0
    if total_file_count is not None:
        unlisted_file_count = max(total_file_count - len(changed_files), 0)
    return FilteredFiles(
        kept_files=tuple(kept_files),
        dropped_files=tuple(dropped_files),
        unlisted_file_count=unlisted_file_count,
    )


def assemble_unified_diff(changed_files: Sequence[ChangedFile]) -> str:
    """Join the files' own patches into one git-style unified diff, in the given order (ADR-0015).

    Both ways of reading a PR end here: the diff GitHub returns in one request, parsed and
    filtered, and the patches of its file list. So the check, the exact cache and the comment see
    the same text for the same files, whichever way the PR was read. Lines git prints but the
    check does not need ("index", "similarity index") are not written.
    """
    return "".join(format_file_section(changed_file) for changed_file in changed_files)


def format_file_section(changed_file: ChangedFile) -> str:
    """Return the section of one file: its "diff --git" header lines, then its patch."""
    old_path = changed_file.previous_path or changed_file.path
    new_path = changed_file.path
    lines = [
        f"{FILE_HEADER_PREFIX}{quote_git_path('a/' + old_path)} {quote_git_path('b/' + new_path)}"
    ]
    # The real mode is not in GitHub's file list; parse_file_section() only needs the words.
    if changed_file.change_kind == "added":
        lines.append(f"new file mode {DEFAULT_FILE_MODE}")
    elif changed_file.change_kind == "deleted":
        lines.append(f"deleted file mode {DEFAULT_FILE_MODE}")
    elif changed_file.previous_path is not None:
        lines.append(f"rename from {quote_git_path(old_path)}")
        lines.append(f"rename to {quote_git_path(new_path)}")
    if changed_file.patch:
        old_marker = quote_git_path("a/" + old_path)
        new_marker = quote_git_path("b/" + new_path)
        if changed_file.change_kind == "added":
            old_marker = NO_FILE
        if changed_file.change_kind == "deleted":
            new_marker = NO_FILE
        lines.append(f"--- {old_marker}")
        lines.append(f"+++ {new_marker}")
        lines.append(changed_file.patch)
    return "\n".join(lines) + "\n"


def quote_git_path(path: str) -> str:
    """Return a path as git writes it in a diff: in double quotes when it has a special character.

    The reverse of unquote_git_path(). A quote, a backslash or a control character would break
    the line it stands on, so such a path is quoted with escapes. Non-ASCII letters stay as they
    are (git's core.quotePath = false): unquote_git_path() reads them either way.
    """
    if not any(character in '"\\' or is_control_character(character) for character in path):
        return path
    escaped = []
    for character in path:
        if character in '"\\':
            escaped.append("\\" + character)
        elif character in PATH_ESCAPE_LETTERS:
            escaped.append("\\" + PATH_ESCAPE_LETTERS[character])
        elif is_control_character(character):
            escaped.append(f"\\{ord(character):03o}")
        else:
            escaped.append(character)
    return '"' + "".join(escaped) + '"'


def is_control_character(character: str) -> bool:
    """Say whether a character is an ASCII control character (below space, or DEL)."""
    return ord(character) < 0x20 or ord(character) == 0x7F
