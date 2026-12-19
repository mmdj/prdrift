import io
import shutil
import subprocess
from pathlib import Path

import pytest

from prdrift.adapters.vcs import local_git
from prdrift.adapters.vcs.local_git import (
    GitCommandError,
    get_code_change,
    get_git_environment,
    read_file_at_commit,
)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

# Fixed identity and line endings, so the test does not depend on the machine's git config.
TEST_GIT_SETTINGS = [
    "-c",
    "user.name=Test",
    "-c",
    "user.email=test@example.com",
    "-c",
    "core.autocrlf=false",
]


def git(repo_path: Path, *args: str) -> str:
    """Run git in the test repository and return its output."""
    completed = subprocess.run(
        ["git", *TEST_GIT_SETTINGS, *args],
        cwd=repo_path,
        # Without GIT_* variables: inside a git hook they would point git at the real repo.
        env=get_git_environment(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return completed.stdout.strip()


def commit_file(repo_path: Path, file_name: str, text: str, message: str) -> None:
    """Write one file and commit it."""
    (repo_path / file_name).write_text(text, encoding="utf-8")
    git(repo_path, "add", file_name)
    git(repo_path, "commit", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repo where main moved on after the feature branch started.

    main:    first ── later main commit (touches notes.md)
               └── feature (changes pricing.py)
    """
    git(tmp_path, "init", "-b", "main")
    commit_file(tmp_path, "pricing.py", "def total(prices):\n    return sum(prices)\n", "first")

    git(tmp_path, "switch", "-c", "feature")
    commit_file(
        tmp_path,
        "pricing.py",
        "def total(prices):\n    return sum(prices) * 0.9\n",
        "add discount",
    )

    git(tmp_path, "switch", "main")
    commit_file(tmp_path, "notes.md", "Later work on main.\n", "later main commit")
    return tmp_path


def test_diff_has_only_the_feature_change(repo):
    code_change = get_code_change(repo, "main", "feature")

    assert "+    return sum(prices) * 0.9" in code_change.diff
    # The later main commit is not part of the branch, so it must not be in its diff.
    assert "notes.md" not in code_change.diff
    assert code_change.changed_files == ("pricing.py",)


def test_head_sha_is_the_last_commit_of_the_branch(repo):
    code_change = get_code_change(repo, "main", "feature")

    assert code_change.head_sha == git(repo, "rev-parse", "feature")


def test_unknown_branch_raises_git_command_error(repo):
    with pytest.raises(GitCommandError, match="no-such-branch"):
        get_code_change(repo, "main", "no-such-branch")


def test_folder_that_is_not_a_repo_raises_git_command_error(tmp_path):
    with pytest.raises(GitCommandError):
        get_code_change(tmp_path, "main", "feature")


def test_ref_that_looks_like_an_option_runs_no_git(repo, monkeypatch):
    def fail_if_called(*args, **kwargs):
        raise AssertionError("git must not run for a rejected branch name")

    monkeypatch.setattr(local_git.subprocess, "run", fail_if_called)
    with pytest.raises(ValueError, match="must not start with '-'"):
        get_code_change(repo, "main", "--output=x")


def test_missing_git_raises_git_command_error(repo, monkeypatch):
    def no_git(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(local_git.subprocess, "run", no_git)
    with pytest.raises(GitCommandError, match="not installed"):
        get_code_change(repo, "main", "feature")


def test_file_in_another_encoding_does_not_break_the_diff(repo):
    git(repo, "switch", "feature")
    # "caf" + byte E9: "e acute" in Latin-1, not valid UTF-8.
    (repo / "legacy.txt").write_bytes(b"caf\xe9\n")
    git(repo, "add", "legacy.txt")
    git(repo, "commit", "-m", "add a Latin-1 file")

    code_change = get_code_change(repo, "main", "feature")

    assert "+caf\ufffd" in code_change.diff  # the bad byte became the replacement character
    assert "+    return sum(prices) * 0.9" in code_change.diff  # the rest is still readable


def test_non_ascii_file_name_is_plain_text(repo):
    git(repo, "switch", "feature")
    commit_file(repo, "café.py", "VALUE = 1\n", "add a file with an accent in its name")

    code_change = get_code_change(repo, "main", "feature")

    assert "café.py" in code_change.changed_files


def test_user_diff_settings_do_not_change_the_format(repo):
    # A developer may like diffs without the a/ b/ prefixes; PRDrift must not depend on it.
    git(repo, "config", "diff.noprefix", "true")

    code_change = get_code_change(repo, "main", "feature")

    assert "diff --git a/pricing.py b/pricing.py" in code_change.diff


def test_git_dir_from_the_environment_is_ignored(repo, monkeypatch):
    # A git hook exports GIT_DIR; without cleaning it, git would look there instead of repo.
    monkeypatch.setenv("GIT_DIR", str(repo / "no-such-dir"))

    code_change = get_code_change(repo, "main", "feature")

    assert code_change.changed_files == ("pricing.py",)


def test_main_prints_one_line_for_an_unknown_branch(repo, monkeypatch):
    monkeypatch.setattr("sys.argv", ["local_git", str(repo), "main", "no-such-branch"])

    with pytest.raises(SystemExit) as exit_info:
        local_git.main()

    assert "no-such-branch" in str(exit_info.value.code)


def test_main_prints_one_line_for_a_ref_like_an_option(repo, monkeypatch):
    monkeypatch.setattr("sys.argv", ["local_git", str(repo), "main", "--output=x"])

    with pytest.raises(SystemExit) as exit_info:
        local_git.main()

    assert "must not start with '-'" in str(exit_info.value.code)


def test_main_works_when_stdout_is_not_a_real_file(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An IDE or a parent program may give a plain StringIO, which has no reconfigure().
    output = io.StringIO()
    monkeypatch.setattr("sys.stdout", output)
    monkeypatch.setattr("sys.argv", ["local_git", str(repo), "main", "feature"])

    local_git.main()

    assert "pricing.py" in output.getvalue()


def test_a_file_is_read_as_it_was_at_the_commit(repo):
    first_sha = git(repo, "rev-list", "--max-parents=0", "HEAD")

    text = read_file_at_commit(repo, first_sha, "pricing.py")

    assert text == "def total(prices):\n    return sum(prices)\n"


def test_a_file_missing_at_the_commit_reads_as_none(repo):
    head_sha = git(repo, "rev-parse", "HEAD")

    assert read_file_at_commit(repo, head_sha, "no_such_file.py") is None
