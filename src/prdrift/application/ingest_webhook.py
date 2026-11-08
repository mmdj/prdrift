"""GitHub webhook deliveries: the signature check and the parts of the payload PRDrift uses.

It lives in application/, not in the FastAPI route, because the planned Lambda ingress will
check and parse the same deliveries (ARCHITECTURE §4). The payload is untrusted input
(CLAUDE.md rule 4): its signature is checked before anything reads it.
"""

import hashlib
import hmac

from pydantic import BaseModel, ConfigDict

SIGNATURE_PREFIX = "sha256="


def verify_github_signature(secret: str, body: bytes, header: str | None) -> bool:
    """Return True when the X-Hub-Signature-256 header is the HMAC-SHA256 of the body."""
    if header is None:
        return False
    expected_signature = (
        SIGNATURE_PREFIX + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    )
    # compare_digest takes the same time wherever the first wrong character is, so an attacker
    # cannot guess the signature one character at a time by measuring the answer time.
    # Both sides as bytes: with str it raises TypeError on a non-ASCII header.
    return hmac.compare_digest(expected_signature.encode("utf-8"), header.encode("utf-8"))


class GitHubPayloadModel(BaseModel):
    """Base of the payload models: GitHub sends many more fields than we read, so drop them."""

    model_config = ConfigDict(extra="ignore")


class Repository(GitHubPayloadModel):
    """The repository a delivery came from."""

    full_name: str


class HeadCommit(GitHubPayloadModel):
    """The last commit of the PR branch."""

    sha: str


class BaseBranch(GitHubPayloadModel):
    """The branch the PR goes into: the diff is taken against it (PRD F-07)."""

    ref: str
    sha: str


class PullRequest(GitHubPayloadModel):
    """The pull request of a pull_request event."""

    number: int
    head: HeadCommit
    base: BaseBranch
    draft: bool = False


class PullRequestEvent(GitHubPayloadModel):
    """Payload of the pull_request event."""

    action: str
    repository: Repository
    pull_request: PullRequest


class Comment(GitHubPayloadModel):
    """A comment of an issue_comment event; the body may hold `/drift check` (PRD F-12)."""

    body: str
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
