"""Find the source PRDs a pull request belongs to, by the files it changes (PRD F-06).

Paths from GitHub always use "/", on every operating system, so they are matched as PurePosixPath:
it works on the text only and never looks at the disk. full_match reads "*" as "inside one folder"
and "**" as "any number of folders"; fnmatch would let "*" cross "/" and catch nested files.
"""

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
