"""NOT_VERIFIED: what the check did not find may sit in a file PRDrift never read (ADR-0015).

The model sees only the files the noise filter kept. When it does not find a requirement there,
the requirement may still be implemented in a file that was left out: a path the team ignores, an
image, a scene or prefab, a file GitHub sent without a patch, or a file beyond GitHub's list of
3000. Then MISSING would be a guess, so it becomes NOT_VERIFIED with those files named (the
ADR-0003 rule: low confidence means "say so").

Only files that can hold the requirement count. A lock file, generated output and a file whose
path or mode alone changed hold none, so a PR that updates package-lock.json still reports
MISSING. For the others the file type decides (domain/file_kinds.py): an image counts for what a
person sees and never for a limit, so a PR that adds a logo still reports a forgotten rate limit.
Pure functions, no I/O.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from prdrift.domain.diff import (
    DroppedFile,
    DropReason,
    FilteredFiles,
    describe_unlisted_files,
    name_dropped_files,
)
from prdrift.domain.file_kinds import find_holdable_categories
from prdrift.domain.models import Category, CheckResult, Requirement, RequirementStatus

# Drop reasons of files that may hold a requirement's implementation.
EVIDENCE_DROP_REASONS: frozenset[DropReason] = frozenset(
    {"ignored_path", "binary_file", "serialized_asset", "no_patch", "unreadable_at_head"}
)
# Between the model's own reason and the files it could not see.
NOT_VERIFIED_REASON_SEPARATOR = " | not verified: "


@dataclass(frozen=True)
class UnreadFiles:
    """The changed files the check never read and that may hold a requirement's implementation."""

    dropped_files: tuple[DroppedFile, ...]
    # Changed files the code host did not list at all: their paths are unknown.
    unlisted_file_count: int = 0

    @property
    def is_empty(self) -> bool:
        """Say whether every file that could hold evidence was read."""
        return not self.dropped_files and self.unlisted_file_count == 0


def find_unread_files(filtered_files: FilteredFiles) -> UnreadFiles:
    """Return the dropped and unlisted files that may hold evidence, in the filter's order."""
    return UnreadFiles(
        dropped_files=tuple(
            dropped_file
            for dropped_file in filtered_files.dropped_files
            if dropped_file.reason in EVIDENCE_DROP_REASONS
        ),
        unlisted_file_count=filtered_files.unlisted_file_count,
    )


def add_dropped_files(
    unread_files: UnreadFiles, dropped_files: Sequence[DroppedFile]
) -> UnreadFiles:
    """Return the unread files with more dropped files after them; a path already there is kept once.

    A PR over the size cap is read file by file at its head commit, and a file the noise filter kept
    may still be unreadable there: it joins the files the check did not read.
    """
    known_paths = {dropped_file.path for dropped_file in unread_files.dropped_files}
    new_files = tuple(
        dropped_file for dropped_file in dropped_files if dropped_file.path not in known_paths
    )
    return UnreadFiles(
        dropped_files=unread_files.dropped_files + new_files,
        unlisted_file_count=unread_files.unlisted_file_count,
    )


def describe_unread_files(unread_files: UnreadFiles) -> str:
    """Return the unread files as one line: up to 10 named with their reasons, the rest counted."""
    parts = []
    if unread_files.dropped_files:
        parts.append(
            "it may sit in files PRDrift did not read: "
            + name_dropped_files(unread_files.dropped_files)
        )
    if unread_files.unlisted_file_count > 0:
        parts.append(describe_unlisted_files(unread_files.unlisted_file_count))
    return "; ".join(parts)


def select_unread_files(unread_files: UnreadFiles, category: Category | None) -> UnreadFiles:
    """Return the unread files that may hold a requirement of this category.

    None is a requirement the caller does not know: every unread file counts, so nothing is
    reported MISSING on a guess.
    """
    if category is None:
        return unread_files
    return UnreadFiles(
        dropped_files=tuple(
            dropped_file
            for dropped_file in unread_files.dropped_files
            if category in find_holdable_categories(dropped_file.path)
        ),
        unlisted_file_count=unread_files.unlisted_file_count,
    )


def mark_not_verified(
    check_result: CheckResult, unread_files: UnreadFiles, requirements: Sequence[Requirement]
) -> CheckResult:
    """Return the result with each MISSING that unread files may hold turned into NOT_VERIFIED.

    Which unread files may hold a requirement depends on its category and on the file types
    (select_unread_files()).
    DONE, CONTRADICTED and NEEDS_DECISION stay: they rest on code the check did read. The model's
    reason is kept, and the unread files are named after it. Running it twice changes nothing.
    """
    if unread_files.is_empty:
        return check_result
    category_by_id = {requirement.req_id: requirement.category for requirement in requirements}
    statuses = []
    for requirement_status in check_result.statuses:
        requirement_unread_files = select_unread_files(
            unread_files, category_by_id.get(requirement_status.req_id)
        )
        if requirement_status.status == "MISSING" and not requirement_unread_files.is_empty:
            unread_text = describe_unread_files(requirement_unread_files)
            statuses.append(
                RequirementStatus(
                    req_id=requirement_status.req_id,
                    status="NOT_VERIFIED",
                    reason=requirement_status.reason + NOT_VERIFIED_REASON_SEPARATOR + unread_text,
                )
            )
        else:
            statuses.append(requirement_status)
    return CheckResult(
        statuses=statuses, undocumented_behaviour=check_result.undocumented_behaviour
    )


def split_not_verified_reason(reason: str) -> tuple[str, str | None]:
    """Return the model's own reason and the unread files of a NOT_VERIFIED reason.

    The files are None when the reason has no separator, so any reason can be shown.
    """
    model_reason, separator, unread_text = reason.partition(NOT_VERIFIED_REASON_SEPARATOR)
    if not separator:
        return reason, None
    return model_reason, unread_text
