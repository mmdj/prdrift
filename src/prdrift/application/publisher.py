"""Where the application publishes a check result: the Publisher port (PRD F-14).

No SDK and no HTTP here (ARCHITECTURE §4). The first implementation is GitHub
(adapters/vcs/github.py); a second one (the dashboard, or another code host) gives the reason this
port exists (AP-3). It raises the code host errors of application/diff_source.py.
"""

from abc import abstractmethod
from typing import Protocol


class Publisher(Protocol):
    """Anything that can show one comment on a pull request and keep it up to date."""

    @abstractmethod
    def publish_pull_request_comment(self, repository: str, number: int, body: str) -> str:
        """Create our one PR comment, or update it if it exists; return the comment's URL.

        The body must contain the comment marker of domain/pull_request_comment.py: it is how the
        next run finds the same comment instead of adding a second one.
        """
        ...
