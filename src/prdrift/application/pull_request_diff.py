"""Read a PR's diff the way ADR-0015 decides: one request when it can, the file list otherwise.

Two ways lead to the same text:
- fast: GitHub returns the whole diff in one request; it is parsed into files, filtered and
  joined again. Used for a PR without ignored_paths that GitHub can return whole.
- assembled: GitHub lists the changed files, each with its own patch (up to 3000); they are
  filtered and joined. Used when GitHub refuses the whole diff (406) and whenever ignored_paths
  is set, so a team's own rule never depends on the PR's size.

Both ways drop the same files with the same noise filter (domain/diff.py) and end in
assemble_unified_diff(), so the diff of a PR does not change when it grows past the 406 limit.
One exception: a single file too large for GitHub to show its patch in the list is in the whole
diff but dropped as "no_patch" on the assembled way, and reported as not read.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from prdrift.application.diff_source import DiffSource, DiffTooLargeError
from prdrift.domain.diff import (
    FilteredFiles,
    assemble_unified_diff,
    filter_changed_files,
    parse_unified_diff,
)
from prdrift.domain.models import CodeChange

logger = logging.getLogger(__name__)

# How many dropped files the "nothing to check" comment names; the rest are counted.
MAX_NAMED_DROPPED_FILES = 10


class NothingToCheckError(Exception):
    """Every file the PR changed was left out by ignored_paths or the noise filter.

    The message says which files and why, for the PR comment; no LLM call is made.
    """


@dataclass(frozen=True)
class PullRequestDiff:
    """A PR's changes after the noise filter, and what the filter left out."""

    # Its diff holds only the kept files; its changed_files are all the files the code host
    # listed, because linking a PR to its PRD reads every changed path.
    code_change: CodeChange
    filtered_files: FilteredFiles


def read_pull_request_diff(
    diff_source: DiffSource, repository: str, number: int, ignored_paths: Sequence[str]
) -> PullRequestDiff:
    """Return the PR's filtered diff, read in one request or assembled from the file list."""
    if not ignored_paths:
        try:
            whole_change = diff_source.get_pull_request_change(repository, number)
        except DiffTooLargeError:
            logger.info(
                "%s#%d: GitHub refused the whole diff; building it from the file list",
                repository,
                number,
            )
        else:
            filtered_files = filter_changed_files(parse_unified_diff(whole_change.diff), ())
            code_change = whole_change.model_copy(
                update={"diff": assemble_unified_diff(filtered_files.kept_files)}
            )
            log_filtered_files(repository, number, filtered_files)
            return PullRequestDiff(code_change=code_change, filtered_files=filtered_files)

    # The refs first, the files second: if a push lands between the two reads, the files are
    # newer than head_sha, and the check before publishing sees a moved head and publishes nothing.
    refs = diff_source.get_pull_request_refs(repository, number)
    listed_files = diff_source.list_pull_request_files(repository, number)
    filtered_files = filter_changed_files(
        listed_files.changed_files, ignored_paths, listed_files.total_file_count
    )
    code_change = CodeChange(
        **refs.model_dump(),
        changed_files=tuple(changed_file.path for changed_file in listed_files.changed_files),
        diff=assemble_unified_diff(filtered_files.kept_files),
    )
    log_filtered_files(repository, number, filtered_files)
    return PullRequestDiff(code_change=code_change, filtered_files=filtered_files)


def log_filtered_files(repository: str, number: int, filtered_files: FilteredFiles) -> None:
    """Log how many files the filter kept and dropped, and each dropped file with its reason."""
    logger.info(
        "%s#%d: noise filter kept %d files, dropped %d, %d not listed by the code host",
        repository,
        number,
        len(filtered_files.kept_files),
        len(filtered_files.dropped_files),
        filtered_files.unlisted_file_count,
    )
    for dropped_file in filtered_files.dropped_files:
        logger.debug(
            "%s#%d: dropped %s: %s", repository, number, dropped_file.path, dropped_file.reason
        )


def describe_nothing_to_check(filtered_files: FilteredFiles) -> str:
    """Return the PR comment text for a PR whose every file was left out of the check."""
    dropped_files = filtered_files.dropped_files
    if not dropped_files and filtered_files.unlisted_file_count == 0:
        return "this pull request changes no file, so there is nothing to check"
    named_files = [
        f"{dropped_file.path} ({dropped_file.reason.replace('_', ' ')})"
        for dropped_file in dropped_files[:MAX_NAMED_DROPPED_FILES]
    ]
    text = (
        "every file this pull request changed was left out by ignored_paths in .prdrift.yml or by "
        "the noise filter (lock files, generated files, binary files, serialized assets, files "
        "without a readable change), so nothing is checked"
    )
    if named_files:
        text += ": " + ", ".join(named_files)
    more_count = len(dropped_files) - len(named_files)
    if more_count > 0:
        text += f", and {more_count} more"
    if filtered_files.unlisted_file_count > 0:
        text += (
            f"; {filtered_files.unlisted_file_count} more files were not listed by GitHub "
            "(it lists at most 3000)"
        )
    return text
