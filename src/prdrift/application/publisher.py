"""Where the application publishes a check result: the Publisher port (PRD F-14, ADR-0020).

No SDK and no HTTP here (ARCHITECTURE §4). The first implementation is GitHub
(adapters/vcs/github.py); a second one (the dashboard, or another code host) gives the reason this
port exists (AP-3). It raises the code host errors of application/diff_source.py.

The application keeps our comment of each PR in a PullRequestCommentStore (files or the table
pull_request_comments) and passes it to the publisher, so the next run updates the comment by its
id and never searches a long PR conversation for it. The publisher decides from that stored
comment whether to update it in place (the same result) or to minimize it as outdated and add a
new one at the bottom (a changed result).
"""

from abc import abstractmethod
from dataclasses import dataclass
from typing import Protocol

from prdrift.application.snapshot_store import RepositoryKey


@dataclass(frozen=True)
class PullRequestComment:
    """Our visible comment on a pull request and the result it shows."""

    # The REST id: PATCH /issues/comments/{comment_id} updates the comment.
    comment_id: int
    # The GraphQL id: minimizeComment needs it to fold the comment as outdated.
    node_id: str
    # make_result_fingerprint() of the body (domain/pull_request_comment.py).
    result_fingerprint: str


class Publisher(Protocol):
    """Anything that can show one visible comment on a pull request and keep it up to date."""

    @abstractmethod
    def publish_pull_request_comment(
        self,
        repository: str,
        number: int,
        body: str,
        *,
        result_fingerprint: str,
        stored_comment: PullRequestComment | None,
    ) -> PullRequestComment:
        """Publish the body as our one visible PR comment and return the comment that shows it.

        The same fingerprint as stored_comment updates that comment in place; another one folds it
        as outdated and adds a new comment at the bottom. Without a stored comment the publisher
        looks for ours by the comment marker of domain/pull_request_comment.py, so the body must
        contain it.
        """
        ...


class PullRequestCommentStore(Protocol):
    """Anything that remembers our comment of each pull request between runs."""

    @abstractmethod
    def load_comment(
        self, tenant_id: str, repository: RepositoryKey, number: int
    ) -> PullRequestComment | None:
        """Return the comment stored for this PR, or None when none is stored."""
        ...

    @abstractmethod
    def save_comment(
        self, tenant_id: str, repository: RepositoryKey, number: int, comment: PullRequestComment
    ) -> None:
        """Store the comment of this PR, replacing the one stored before.

        Raise StorageWriteError when it cannot be written: the caller decides what that means.
        """
        ...
