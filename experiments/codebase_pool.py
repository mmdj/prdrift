"""The code of another repository at one commit, cut into chunks: the pool of a held-out pair.

The held-out pairs of the retrieval gate (experiments/retrieval_gate_method.md, stage 2) come
from other projects, each pinned to a commit. A repository is cloned once into
data/heldout_repos/ (git-ignored) without file contents, and each commit is checked out into a
detached git worktree beside it; the files are only read, nothing of them is run. The package
paths of a repository say what is product code there: tests and vendored third-party folders are
left out, as the SDK folders of the private set.
"""

import logging
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from prdrift import config
from prdrift.adapters.retrieval.tree_sitter_chunker import chunk_source_file
from prdrift.domain.code_chunks import CodeChunk

logger = logging.getLogger(__name__)

REPOSITORIES_DIR = config.DATA_DIR / "heldout_repos"
WORKTREES_DIR = REPOSITORIES_DIR / "_commits"
# Tests are not product code; vendored folders hold someone else's code.
LEFT_OUT_FOLDERS = frozenset(
    {"tests", "test", "testing", "packages", "vendor", "_vendor", "external"}
)


@dataclass(frozen=True)
class Codebase:
    """One repository at one commit, and the paths that hold its package."""

    repository: str
    commit: str
    package_paths: tuple[str, ...]

    @property
    def name(self) -> str:
        """Return a short name for logs and reports, such as "psf/requests@0192aac24123"."""
        return f"{self.repository}@{self.commit[:12]}"


def run_git(repository_dir: Path, arguments: Sequence[str]) -> str:
    """Run one git command in a clone and return its output; a git error stops the run."""
    completed = subprocess.run(
        ["git", "-C", str(repository_dir), *arguments],
        capture_output=True,
        check=True,
        encoding="utf-8",
        errors="replace",
    )
    return completed.stdout


def clone_repository(repository: str, repositories_dir: Path = REPOSITORIES_DIR) -> Path:
    """Return the local clone of a GitHub repository, made once without file contents."""
    clone_dir = repositories_dir / repository.split("/")[1]
    if not clone_dir.is_dir():
        logger.info("Cloning %s into %s", repository, clone_dir)
        repositories_dir.mkdir(parents=True, exist_ok=True)
        # blob:none: the history only; the files of a commit are fetched when it is checked out.
        subprocess.run(
            [
                "git",
                "clone",
                "--quiet",
                "--filter=blob:none",
                "--no-checkout",
                f"https://github.com/{repository}.git",
                str(clone_dir),
            ],
            check=True,
        )
    return clone_dir


def check_out_commit(repository: str, commit: str) -> Path:
    """Return a folder with the files of one commit (a detached git worktree of the clone)."""
    clone_dir = clone_repository(repository)
    worktree_dir = WORKTREES_DIR / f"{clone_dir.name}-{commit[:12]}"
    if not worktree_dir.is_dir():
        run_git(
            clone_dir,
            ["worktree", "add", "--detach", "--force", str(worktree_dir.resolve()), commit],
        )
    return worktree_dir


def is_package_file(path: str, package_paths: Sequence[str]) -> bool:
    """Say whether a path is a Python file of the package: not a test, not vendored code."""
    if not path.endswith(".py"):
        return False
    folders = path.split("/")[:-1]
    file_name = path.rsplit("/", maxsplit=1)[-1]
    if any(folder in LEFT_OUT_FOLDERS for folder in folders):
        return False
    if file_name.startswith("test_") or file_name.endswith("_test.py"):
        return False
    if file_name == "conftest.py":
        return False
    return any(path == prefix or path.startswith(f"{prefix}/") for prefix in package_paths)


def chunk_folder(folder: Path, package_paths: Sequence[str]) -> dict[str, list[CodeChunk]]:
    """Return the chunks of every package file under a folder, by path relative to it."""
    chunks_by_path: dict[str, list[CodeChunk]] = {}
    for file_path in sorted(folder.rglob("*.py")):
        relative_path = file_path.relative_to(folder).as_posix()
        if not is_package_file(relative_path, package_paths):
            continue
        text = file_path.read_text(encoding="utf-8", errors="replace")
        chunks = chunk_source_file(relative_path, text)
        if chunks:
            chunks_by_path[relative_path] = chunks
    return chunks_by_path


def chunk_codebase(codebase: Codebase) -> dict[str, list[CodeChunk]]:
    """Return the chunks of a codebase's package, checked out and cut once per call."""
    worktree_dir = check_out_commit(codebase.repository, codebase.commit)
    return chunk_folder(worktree_dir, codebase.package_paths)


def count_chunks(chunks_by_path: dict[str, list[CodeChunk]]) -> int:
    """Return the number of chunks of a pool."""
    return sum(len(chunks) for chunks in chunks_by_path.values())
