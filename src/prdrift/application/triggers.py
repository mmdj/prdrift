"""Decide whether a GitHub event starts a check, and why not when it does not (PRD F-12).

A check costs money, and the comment text and its author come from outside (CLAUDE.md rule 4). So
the comment must be exactly the known command and come from someone with access to the repository;
nothing else from the comment text is used, and it is never logged.
"""

import logging
from enum import Enum

from prdrift.application.webhook_events import IssueCommentEvent, PullRequestEvent
from prdrift.config import RepositoryConfig

logger = logging.getLogger(__name__)

# Other actions, such as closed or labeled, do not change the code under review.
PULL_REQUEST_ACTIONS = frozenset({"opened", "synchronize", "reopened", "ready_for_review"})
CHECK_COMMAND_TEXT = "/drift check"
# People with access to the repository; anyone else could spend our money on model calls.
COMMAND_AUTHOR_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})


class Trigger(Enum):
    """What started a check."""

    PULL_REQUEST = "pull_request"
    COMMENT_COMMAND = "comment_command"


def log_skipped(repository: str, number: int, reason: str) -> None:
    """Write why an event starts no check."""
    logger.info("skipped %s#%d: %s", repository, number, reason)


def is_comment_command(comment_body: str) -> bool:
    """Say whether the first line of a comment is exactly the check command."""
    first_line = comment_body.partition("\n")[0]
    return first_line.strip().lower() == CHECK_COMMAND_TEXT


def decide_pull_request_trigger(
    event: PullRequestEvent, repository_config: RepositoryConfig
) -> Trigger | None:
    """Return PULL_REQUEST when a pull_request event must start a check, otherwise None."""
    repository = event.repository.full_name
    number = event.pull_request.number
    if event.action not in PULL_REQUEST_ACTIONS:
        log_skipped(repository, number, f"action {event.action!r} starts no check")
        return None
    if not repository_config.triggers.on_pull_request:
        log_skipped(repository, number, "triggers.on_pull_request is off")
        return None
    if event.pull_request.draft:
        log_skipped(repository, number, "the pull request is a draft")
        return None
    return Trigger.PULL_REQUEST


def decide_comment_trigger(
    event: IssueCommentEvent, repository_config: RepositoryConfig
) -> Trigger | None:
    """Return COMMENT_COMMAND when an issue_comment event must start a check, otherwise None."""
    repository = event.repository.full_name
    number = event.issue.number
    # Deleting or editing an old comment also sends this event, and must not start a paid check.
    if event.action != "created":
        log_skipped(repository, number, f"comment action {event.action!r} starts no check")
        return None
    if not event.issue.is_pull_request:
        log_skipped(repository, number, "the comment is on an issue, not on a pull request")
        return None
    if not is_comment_command(event.comment.body):
        log_skipped(repository, number, "the comment is not the check command")
        return None
    if not repository_config.triggers.comment_command:
        log_skipped(repository, number, "triggers.comment_command is off")
        return None
    association = event.comment.author_association
    if association not in COMMAND_AUTHOR_ASSOCIATIONS:
        log_skipped(
            repository, number, f"comment author association {association!r} may not run it"
        )
        return None
    return Trigger.COMMENT_COMMAND


def decide_trigger(
    event: PullRequestEvent | IssueCommentEvent, repository_config: RepositoryConfig
) -> Trigger | None:
    """Return what makes this event start a check, or None when it starts nothing."""
    if isinstance(event, PullRequestEvent):
        return decide_pull_request_trigger(event, repository_config)
    return decide_comment_trigger(event, repository_config)
