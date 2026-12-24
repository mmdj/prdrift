"""Decide whether a GitHub event starts a check, and why not when it does not (PRD F-12).

A check costs money, and the comment text and its author come from outside (CLAUDE.md rule 4). So
the comment must be exactly a known command and come from someone with access to the repository.
Nothing else from the comment text is used and it is never logged, except the document name and
the requirement ids of "/drift approve" and "/drift reject", which are only compared with the
names in .prdrift.yml and the ids of the stored list (PRD F-04, ADR-0018).
"""

import logging
import re
from dataclasses import dataclass
from enum import Enum

from prdrift.application.webhook_events import IssueCommentEvent, PullRequestEvent
from prdrift.config import RepositoryConfig
from prdrift.domain.models import Decision

logger = logging.getLogger(__name__)

# Other actions, such as closed or labeled, do not change the code under review. A merged PR
# (closed with merged = true) is only recorded, by the webhook route (ADR-0016).
PULL_REQUEST_ACTIONS = frozenset({"opened", "synchronize", "reopened", "ready_for_review"})
CHECK_COMMAND_TEXT = "/drift check"
# Followed by a document name and, for some requirements only, their ids, then an optional reason:
# "/drift approve pricing", "/drift approve docs/pricing.md REQ-003",
# "/drift reject pricing REQ-006 a goal, not a rule".
DECISION_COMMAND_PREFIXES: dict[str, Decision] = {
    "/drift approve ": "accepted",
    "/drift reject ": "not_a_requirement",
}
# Room for a document name, about 400 ids and a reason. A longer first line is no command a person
# writes, and anyone can send one: GitHub allows 65,536 characters in a comment.
MAX_COMMAND_LINE_CHARACTERS = 4_000
# Ids may be separated by spaces or commas, as people write them: "REQ-001, REQ-002".
# One simple pattern per word, not one for the whole line: nested repeats would need time that
# grows with the square of the length, and the webhook route answers nobody else meanwhile.
COMMAND_WORD = re.compile(r"[^\s,]+")
REQ_ID_WORD = re.compile(r"REQ-[0-9]{3,}", re.IGNORECASE)
# A reason is a short note; a longer text is cut, because it goes into the comment and the database.
MAX_REASON_CHARACTERS = 200
# People with access to the repository; anyone else could spend our money on model calls, or
# approve a requirement list that every later check then trusts.
COMMAND_AUTHOR_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})


class Trigger(Enum):
    """What started a check."""

    PULL_REQUEST = "pull_request"
    COMMENT_COMMAND = "comment_command"
    # "/drift approve" or "/drift reject": decide on requirements of a document, then check.
    DECISION_COMMAND = "decision_command"


@dataclass(frozen=True)
class DecisionCommand:
    """A "/drift approve" or "/drift reject" comment, read into its parts (ADR-0018)."""

    decision: Decision
    document_name: str
    # Upper case; empty means every waiting requirement.
    req_ids: tuple[str, ...]
    # The words after the ids, kept with a "not a requirement" decision; None when there are none.
    reason: str | None = None


def log_skipped(repository: str, number: int, reason: str) -> None:
    """Write why an event starts no check."""
    logger.info("skipped %s#%d: %s", repository, number, reason)


def read_first_line(comment_body: str) -> str:
    """Return the first line of a comment without the spaces around it."""
    return comment_body.partition("\n")[0].strip()


def is_comment_command(comment_body: str) -> bool:
    """Say whether the first line of a comment is exactly the check command."""
    return read_first_line(comment_body).lower() == CHECK_COMMAND_TEXT


def split_decision_arguments(arguments: str) -> tuple[str, tuple[str, ...], str | None]:
    """Split the text after the command into the document name, the ids and the reason.

    A reason is read only after ids: a name may hold spaces itself ("price list"), so words after
    a name without ids belong to the name.
    """
    name_end = 0
    req_ids: list[str] = []
    for word in COMMAND_WORD.finditer(arguments):
        # An id at the very start stands in the place of the name.
        if word.start() > 0 and REQ_ID_WORD.fullmatch(word.group()):
            req_ids.append(word.group().upper())
        elif req_ids:
            # The first word after the ids starts the reason; it keeps its own spaces and commas.
            return arguments[:name_end].strip(), tuple(req_ids), arguments[word.start() :]
        else:
            name_end = word.end()
    if not req_ids:
        return arguments.strip(), (), None
    return arguments[:name_end].strip(), tuple(req_ids), None


def read_decision_command(comment_body: str) -> DecisionCommand | None:
    """Return the parts of a "/drift approve" or "/drift reject" comment, or None otherwise."""
    first_line = read_first_line(comment_body)
    for prefix, decision in DECISION_COMMAND_PREFIXES.items():
        # The command word in any case, like the check command; the name exactly as written,
        # because it must match a name in .prdrift.yml.
        if not first_line.lower().startswith(prefix):
            continue
        if len(first_line) > MAX_COMMAND_LINE_CHARACTERS:
            # Logged, because the author of a real command would otherwise find no trace of it.
            logger.info(
                "a decision command of %d characters is not read: the limit is %d",
                len(first_line),
                MAX_COMMAND_LINE_CHARACTERS,
            )
            return None
        name, req_ids, reason = split_decision_arguments(first_line[len(prefix) :])
        if not name:
            return None
        if reason is not None:
            reason = reason[:MAX_REASON_CHARACTERS]
        return DecisionCommand(
            decision=decision, document_name=name, req_ids=req_ids, reason=reason
        )
    return None


def read_comment_trigger(comment_body: str) -> Trigger | None:
    """Return which command the comment is, or None when it is no command."""
    if is_comment_command(comment_body):
        return Trigger.COMMENT_COMMAND
    if read_decision_command(comment_body) is not None:
        return Trigger.DECISION_COMMAND
    return None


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
    """Return the command of an issue_comment event that must run, otherwise None."""
    repository = event.repository.full_name
    number = event.issue.number
    # Deleting or editing an old comment also sends this event, and must not start a paid check.
    if event.action != "created":
        log_skipped(repository, number, f"comment action {event.action!r} starts no check")
        return None
    if not event.issue.is_pull_request:
        log_skipped(repository, number, "the comment is on an issue, not on a pull request")
        return None
    trigger = read_comment_trigger(event.comment.body)
    if trigger is None:
        log_skipped(repository, number, "the comment is no PRDrift command")
        return None
    # One switch for every command: a decision command also runs a check afterwards.
    if not repository_config.triggers.comment_command:
        log_skipped(repository, number, "triggers.comment_command is off")
        return None
    association = event.comment.author_association
    if association not in COMMAND_AUTHOR_ASSOCIATIONS:
        log_skipped(
            repository, number, f"comment author association {association!r} may not run it"
        )
        return None
    return trigger


def decide_trigger(
    event: PullRequestEvent | IssueCommentEvent, repository_config: RepositoryConfig
) -> Trigger | None:
    """Return what makes this event start a check, or None when it starts nothing."""
    if isinstance(event, PullRequestEvent):
        return decide_pull_request_trigger(event, repository_config)
    return decide_comment_trigger(event, repository_config)
