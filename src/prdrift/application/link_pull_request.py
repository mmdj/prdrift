"""Find what a pull request is checked against (PRD F-06): its Jira card, or PRDs by its files.

A branch named "DRIFT-41-{slug}" links the PR to card DRIFT-41, but only when .prdrift.yml of the
base branch names the project DRIFT: the branch name is written by the PR author (R-17), so a key
of any other project is ignored.

Paths from GitHub always use "/", on every operating system, so they are matched as PurePosixPath:
it works on the text only and never looks at the disk. full_match reads "*" as "inside one folder"
and "**" as "any number of folders"; fnmatch would let "*" cross "/" and catch nested files.
"""

import re
from collections.abc import Sequence
from pathlib import PurePosixPath

from prdrift.config import DocumentMapping, RepositoryConfig


def matches_any_pattern(file_path: str, patterns: list[str]) -> bool:
    """Say whether a repository path matches at least one glob pattern."""
    path = PurePosixPath(file_path)
    return any(path.full_match(pattern) for pattern in patterns)


def find_linked_documents(
    repository_config: RepositoryConfig, changed_files: Sequence[str]
) -> list[DocumentMapping]:
    """Return the documents whose paths match a changed file that is not ignored, in config order."""
    checked_files = [
        file_path
        for file_path in changed_files
        if not matches_any_pattern(file_path, repository_config.ignored_paths)
    ]
    linked_documents = []
    for document in repository_config.documents:
        if any(matches_any_pattern(file_path, document.paths) for file_path in checked_files):
            linked_documents.append(document)
    return linked_documents


def find_task_key(repository_config: RepositoryConfig, branch_name: str) -> str | None:
    """Return the Jira key a branch name starts with, like "DRIFT-41" in "DRIFT-41-add-cap".

    None when the config names no Jira project, or the branch does not start with a key of that
    project: "OTHER-5-fix", "DRIFT-41x" and "feature/DRIFT-41" link no card.
    """
    if repository_config.jira is None:
        return None
    project = repository_config.jira.project
    # re.escape(): the project key is checked by the config, but escaping costs nothing. The key
    # ends the name or is followed by "-", so "DRIFT-41" never matches "DRIFT-410" or "DRIFT-41x".
    # The number has no leading zero, like a real Jira key (check_jira_issue_key() wants that).
    match = re.match(rf"({re.escape(project)}-[1-9][0-9]*)(?:-|$)", branch_name)
    if match is None:
        return None
    return match.group(1)
