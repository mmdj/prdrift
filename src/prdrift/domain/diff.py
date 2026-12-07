"""Unified diff parsing: which files a PR changed, how, and which of their lines (PRD F-07, F-10).

A unified diff is the text "git diff" prints and GitHub returns for a PR. Retrieval needs two facts
from it per file: whether the file still exists as text at the head commit, and which lines of that
version the PR added or changed, so that the code around them can be preferred. The noise filter
over this list of files (ADR-0015) belongs here too.
"""

import re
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
NO_FILE = "/dev/null"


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
    )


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
