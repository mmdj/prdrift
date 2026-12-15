"""The parts of a GitHub webhook payload that PRDrift uses.

A module of its own because both application/triggers.py and application/ingest_webhook.py read
these models, and ingest_webhook.py calls triggers.py: in either of the two they would make an
import cycle. The payload is untrusted input (CLAUDE.md rule 4).
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class GitHubPayloadModel(BaseModel):
    """Base of the payload models: GitHub sends many more fields than we read, so drop them."""

    model_config = ConfigDict(extra="ignore")


class Repository(GitHubPayloadModel):
    """The repository a delivery came from."""

    # GitHub's own id: it stays the same when the repository is renamed, so documents of prd:
    # files are stored under it.
    id: int
    full_name: str


class HeadCommit(GitHubPayloadModel):
    """The last commit of the PR branch."""

    sha: str


class BaseBranch(GitHubPayloadModel):
    """The branch the PR goes into: the diff is taken against it (PRD F-07).

    The payload also has the branch's "sha", left out here on purpose: GitHub can keep an old
    commit there after the branch moved. A run asks for the branch's last commit instead.
    """

    ref: str


class PullRequest(GitHubPayloadModel):
    """The pull request of a pull_request event."""

    number: int
    head: HeadCommit
    base: BaseBranch
    draft: bool = False
    # Set by GitHub on a closed PR: merged or closed without a merge (ADR-0016 feature state).
    merged: bool = False
    merged_at: datetime | None = None
    # The merge commit; GitHub sends it for open PRs too (a test merge), so it counts only with
    # merged = true.
    merge_commit_sha: str | None = None


class PullRequestEvent(GitHubPayloadModel):
    """Payload of the pull_request event."""

    action: str
    repository: Repository
    pull_request: PullRequest


class CommentAuthor(GitHubPayloadModel):
    """The GitHub user who wrote a comment."""

    login: str


class Comment(GitHubPayloadModel):
    """A comment of an issue_comment event; the body may hold a PRDrift command (PRD F-12, F-04)."""

    body: str
    # Recorded as approved_by when the comment is /drift approve.
    user: CommentAuthor
    # OWNER, MEMBER, COLLABORATOR, CONTRIBUTOR, NONE...: who may run a command (triggers.py).
    author_association: str


class Issue(GitHubPayloadModel):
    """The issue a comment belongs to; GitHub treats every PR as an issue too."""

    number: int
    # GitHub adds this object (a few links) only when the issue is a pull request.
    pull_request: dict[str, object] | None = None

    @property
    def is_pull_request(self) -> bool:
        """Say whether this issue is a pull request."""
        return self.pull_request is not None


class IssueCommentEvent(GitHubPayloadModel):
    """Payload of the issue_comment event."""

    action: str
    repository: Repository
    issue: Issue
    comment: Comment
