"""Local git adapter: read what a branch changed since it left the base branch.

Usage: prdrift check cases/criteria.md --repo ../drift-sandbox --base main --head case4-wrong-rate
Debug (prints the raw diff):
    uv run python -m prdrift.adapters.vcs.local_git ../drift-sandbox main case4-wrong-rate
"""

import io
import logging
import os
import subprocess
import sys
from pathlib import Path

from prdrift.config import configure_logging
from prdrift.domain.models import CodeChange

logger = logging.getLogger(__name__)

# Settings for every git call, so the output does not depend on the user's or the repo's config.
# core.quotePath=false: file names like "café.py" come back as text, not as octal escapes.
# diff.noprefix / diff.mnemonicPrefix=false: diff headers always read "a/file b/file".
GIT_SETTINGS = (
    "-c",
    "core.quotePath=false",
    "-c",
    "diff.noprefix=false",
    "-c",
    "diff.mnemonicPrefix=false",
)


class GitCommandError(RuntimeError):
    """A git command failed, or git is not installed."""


class InvalidRefError(ValueError):
    """A branch name that is empty or could be read as a git option."""


def check_ref(ref: str) -> None:
    """Raise InvalidRefError for a branch name that is empty or could be read as a git option.

    Branch names come from the PR author (untrusted input). A name like "--output=x" would be read
    by git as an option, not a branch, so it is rejected before any git command runs.
    """
    if not ref:
        raise InvalidRefError("Branch name is empty")
    if ref.startswith("-"):
        raise InvalidRefError(f"Branch name must not start with '-': {ref!r}")


def get_git_environment() -> dict[str, str]:
    """Return a copy of the environment without GIT_* variables.

    Git hooks export GIT_DIR, GIT_INDEX_FILE and others; they would make git ignore cwd and work
    on a different repository.
    """
    return {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}


def run_git(repo_path: Path, *args: str) -> str:
    """Run one git command in the repository and return its output."""
    # A list of arguments and no shell: every item reaches git as exactly one argument, so a ";"
    # or a space inside a branch name can never start a second command.
    command = ["git", *GIT_SETTINGS, *args]
    logger.debug("Running %s in %s", " ".join(command), repo_path)
    try:
        completed = subprocess.run(
            command,
            cwd=repo_path,
            env=get_git_environment(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            # A file in another encoding (e.g. cp1251) must not break reading the whole diff:
            # undecodable bytes become "�", the rest of the diff stays readable.
            errors="replace",
            # check=False: we read returncode ourselves to raise our own error with git's stderr.
            check=False,
        )
    except FileNotFoundError as error:
        raise GitCommandError(
            "git is not installed or not on PATH; install it from git-scm.com"
        ) from error
    if completed.returncode != 0:
        # Only the command itself: the fixed GIT_SETTINGS would hide it in the message.
        raise GitCommandError(f"git {' '.join(args)} failed: {completed.stderr.strip()}")
    return completed.stdout


def get_code_change(repo_path: Path, base_ref: str, head_ref: str) -> CodeChange:
    """Return the diff of head_ref against the point where it left base_ref (like a PR)."""
    check_ref(base_ref)
    check_ref(head_ref)

    merge_base_sha = run_git(repo_path, "merge-base", base_ref, head_ref).strip()
    head_sha = run_git(repo_path, "rev-parse", head_ref).strip()
    # From the merge base, not from base_ref: commits added to main after the branch started are
    # not part of this PR and must not show up in its diff.
    # --no-ext-diff / --no-textconv: no external diff program or converter from the config runs.
    diff = run_git(
        repo_path, "diff", "--no-color", "--no-ext-diff", "--no-textconv", merge_base_sha, head_sha
    )
    changed_files_text = run_git(repo_path, "diff", "--name-only", merge_base_sha, head_sha)

    return CodeChange(
        base_ref=base_ref,
        head_ref=head_ref,
        head_sha=head_sha,
        changed_files=tuple(changed_files_text.splitlines()),
        diff=diff,
    )


def read_file_at_commit(repo_path: Path, commit_sha: str, path: str) -> str | None:
    """Return the file's text at the commit, or None when it is not there.

    A HeadFileReader for chunk_pull_request() when the PR is a local branch.
    """
    try:
        return run_git(repo_path, "show", f"{commit_sha}:{path}")
    except GitCommandError:
        return None


def main() -> None:
    """Print the head commit, the changed files and the diff of a branch."""
    configure_logging()
    if len(sys.argv) != 4:
        sys.exit("Usage: python -m prdrift.adapters.vcs.local_git <repo> <base> <head>")
    repo_path = Path(sys.argv[1])
    if not repo_path.is_dir():
        sys.exit(f"Folder not found: {repo_path}")

    # The diff may contain any language; the Windows console code page cannot print all of them.
    # newline="\n": otherwise Windows writes "\r\n", and a diff saved with "> file" differs from git's.
    # A stream replaced by an IDE or a test may have no reconfigure(); it stays as it is.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    try:
        code_change = get_code_change(repo_path, sys.argv[2], sys.argv[3])
    except (GitCommandError, InvalidRefError) as error:
        # A typo in a branch name is user input, not a program bug: one line, no traceback.
        sys.exit(str(error))
    print(f"head: {code_change.head_sha}")
    print("changed files:")
    for file_name in code_change.changed_files:
        print(f"  {file_name}")
    print(code_change.diff, end="")


if __name__ == "__main__":
    main()
