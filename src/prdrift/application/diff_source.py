"""Where the application gets a PR's changes from: the DiffSource port and the code host errors.

No SDK and no HTTP here (ARCHITECTURE §4). The first implementation is GitHub
(adapters/vcs/github.py). adapters/vcs/local_git.py does not implement this port yet: it reads two
branches of a folder, not a PR by number, and the CLI that calls it needs no switch between the two.

The errors below belong to the code host as a whole, so the Publisher port raises them too.
"""

from abc import abstractmethod
from datetime import datetime
from typing import Protocol

from prdrift.domain.diff import PullRequestFiles
from prdrift.domain.models import CodeChange, PullRequestRefs


class CodeHostError(Exception):
    """The code host (GitHub) refused or failed a request; the message is one line for a person."""


class CodeHostSetupError(CodeHostError):
    """Trying again will not help until someone fixes the setup: a wrong token, no access, no PR."""


class CodeHostTemporaryError(CodeHostError):
    """Trying again later can help: a rate limit, a timeout, a network error or a 5xx answer."""

    def __init__(self, message: str, retry_at: datetime | None = None) -> None:
        super().__init__(message)
        # When the code host said we may try again (UTC); None when it did not say.
        self.retry_at = retry_at


class UnusableFileError(CodeHostError):
    """The file cannot be used as text: not a file, too large, not UTF-8 or a path we do not read.

    Unlike the other code host errors, people in the repository can fix it, so the PR comment
    says what is wrong.
    """


class DiffTooLargeError(CodeHostError):
    """The code host does not return a diff this large in one request (ADR-0015).

    Not a dead end: application/pull_request_diff.py then builds the diff from the file list.
    """


class DiffSource(Protocol):
    """Anything that can return the changes of one pull request."""

    @abstractmethod
    def get_pull_request_change(self, repository: str, number: int) -> CodeChange:
        """Return the PR's diff from its base and its changed files; raise a CodeHostError."""
        ...

    @abstractmethod
    def get_pull_request_refs(self, repository: str, number: int) -> PullRequestRefs:
        """Return the PR's branches and head commit without its diff; raise a CodeHostError.

        Cheap and never too large, so a run can read the PR's config before it decides how to
        read the diff.
        """
        ...

    @abstractmethod
    def list_pull_request_files(self, repository: str, number: int) -> PullRequestFiles:
        """Return the PR's changed files with their own patches; raise a CodeHostError.

        Works also for a PR too large for one diff (ADR-0015); a list cut by the code host says
        so through total_file_count.
        """
        ...

    @abstractmethod
    def get_pull_request_head_sha(self, repository: str, number: int) -> str:
        """Return the SHA of the PR's last commit as it is now; raise a CodeHostError."""
        ...

    @abstractmethod
    def get_branch_head_sha(self, repository: str, branch: str) -> str:
        """Return the SHA of the branch's last commit as it is now; raise a CodeHostError.

        A run reads the config and the PRDs at the head of the PR's base branch. The base commit
        named in the PR itself is not enough: GitHub may keep an older one.
        """
        ...
