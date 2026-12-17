"""The code of another project, cut into chunks: the pool of a held-out pair.

The codebase is a frozen copy: its files sit in a git-ignored folder, and the pairs file records
the SHA-256 of each one, so a file changed after the set was frozen stops the run before any chunk
is cut. Reading a git repository at a commit, as the rejected held-out set (a) needed, is in the code
at the git tag retrieval-gate-full.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from prdrift import config
from prdrift.adapters.retrieval.tree_sitter_chunker import chunk_source_file
from prdrift.domain.code_chunks import CodeChunk
from prdrift.domain.snapshot import compute_sha256


@dataclass(frozen=True)
class Codebase:
    """A frozen copy of one project's files at one version."""

    repository: str
    commit: str
    # The folder of the copy from the repo root, and the SHA-256 of every file of the pool by its
    # path inside that folder.
    local_folder: str
    file_hashes: tuple[tuple[str, str], ...]

    @property
    def name(self) -> str:
        """Return a short name for logs and reports, such as "local/slova@frozen-2026-12-11"."""
        return f"{self.repository}@{self.commit}"


def make_codebase(repository: str, commit: str, spec: dict[str, Any]) -> Codebase:
    """Return the codebase a pairs file describes; fail fast when it names no frozen copy."""
    if "local_folder" not in spec or "files" not in spec:
        raise ValueError(f"{repository}: the pairs file must give its local_folder and files")
    return Codebase(
        repository,
        commit,
        local_folder=spec["local_folder"],
        file_hashes=tuple(sorted(spec["files"].items())),
    )


def chunk_frozen_copy(
    codebase: Codebase, repo_root: Path = config.REPO_ROOT
) -> dict[str, list[CodeChunk]]:
    """Return the chunks of every file of a frozen copy; stop when a file is missing or changed.

    Every listed file is cut, whatever its language: a file the chunker cannot parse (HTML)
    becomes windows of lines, as it would for a client.
    """
    folder = repo_root / codebase.local_folder
    chunks_by_path: dict[str, list[CodeChunk]] = {}
    for relative_path, expected_hash in codebase.file_hashes:
        file_path = folder / relative_path
        if not file_path.is_file():
            raise FileNotFoundError(f"{codebase.name}: {relative_path} is missing from {folder}")
        content = file_path.read_bytes()
        if compute_sha256(content) != expected_hash:
            raise ValueError(
                f"{codebase.name}: {relative_path} changed after the set was frozen (SHA-256)"
            )
        chunks = chunk_source_file(relative_path, content.decode("utf-8"))
        if chunks:
            chunks_by_path[relative_path] = chunks
    return chunks_by_path
