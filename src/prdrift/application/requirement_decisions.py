"""Decisions on requirements from a PR comment: "/drift approve" and "/drift reject" (ADR-0018).

The webhook calls decide_from_comment() before the check, so the check that follows already uses
the new decisions. A command that cannot be done raises DecisionError, and the webhook shows its
message on top of the normal check: a typo in a command never hides the check a PR already has.
"""

import logging

from prdrift.application.snapshot_store import (
    DocumentKey,
    DocumentReviewState,
    RepositoryKey,
    SnapshotStore,
)
from prdrift.application.triggers import DecisionCommand, read_decision_command
from prdrift.application.webhook_events import IssueCommentEvent
from prdrift.config import REPOSITORY_CONFIG_FILE_NAME, DocumentMapping, RepositoryConfig
from prdrift.domain.models import Requirement, RequirementDecision, RequirementReview
from prdrift.domain.requirement_review import review_requirements

logger = logging.getLogger(__name__)


class DecisionError(Exception):
    """A decision command cannot be done; the message goes into the PR comment."""


def review_newest_version(review_state: DocumentReviewState) -> RequirementReview:
    """Return the newest requirements sorted by the decisions made so far."""
    newest = review_state.newest
    return review_requirements(
        newest.requirements, review_state.decisions, newest.snapshot.markdown
    )


def find_document_entry(repository_config: RepositoryConfig, name: str) -> DocumentMapping | None:
    """Return the documents entry that names this document or prd: file, or None."""
    for document in repository_config.documents:
        if name in (document.document, document.prd):
            return document
    return None


def list_decided_already(command: DecisionCommand, review: RequirementReview) -> list[Requirement]:
    """Return the requirements whose current content already has the decision the command asks."""
    if command.decision == "accepted":
        # A lost requirement is still in force with its accepted content: nothing to accept.
        return review.accepted + review.lost
    else:
        return review.not_a_requirement


def choose_decided_requirements(
    command: DecisionCommand, review: RequirementReview, newest_requirements: list[Requirement]
) -> tuple[list[Requirement], list[Requirement]]:
    """Return the requirements to decide on and those that have this decision already.

    Raises DecisionError for an id the newest version does not have, for accepting a requirement
    whose quote is not in the PRD, and for "/drift reject" without ids: rejecting every waiting
    requirement at once is never what a PM means.
    """
    if not command.req_ids:
        if command.decision == "not_a_requirement":
            raise DecisionError(
                f"{command.document_name}: name the requirements that are not requirements, "
                f"for example '/drift reject {command.document_name} REQ-003'"
            )
        # Without ids: every requirement that waits, the ones the last comment listed.
        return review.waiting, []
    # A lost requirement can be decided on too: a PM may reject one the model dropped.
    decidable = newest_requirements + review.lost
    newest_by_id = {requirement.req_id: requirement for requirement in decidable}
    unknown_ids = [req_id for req_id in command.req_ids if req_id not in newest_by_id]
    if unknown_ids:
        raise DecisionError(
            f"{command.document_name}: the newest version has no {', '.join(unknown_ids)}"
        )
    if command.decision == "accepted":
        ungrounded_ids = [
            requirement.req_id
            for requirement in review.ungrounded
            if requirement.req_id in command.req_ids
        ]
        if ungrounded_ids:
            raise DecisionError(
                f"{command.document_name}: cannot accept {', '.join(ungrounded_ids)}: "
                "the quote is not in the PRD word for word, so nothing proves the requirement"
            )
    already_ids = {requirement.req_id for requirement in list_decided_already(command, review)}
    to_decide = []
    decided_already = []
    # dict.fromkeys(): each id once, in the order of the comment.
    for req_id in dict.fromkeys(command.req_ids):
        if req_id in already_ids:
            decided_already.append(newest_by_id[req_id])
        else:
            # Another decision before, or none: the PM decides now or changes their mind.
            to_decide.append(newest_by_id[req_id])
    return to_decide, decided_already


def describe_decision(
    command: DecisionCommand,
    version_number: int,
    decided: list[Requirement],
    decided_already: list[Requirement],
) -> str:
    """Return the line that tells the PR which requirements were decided."""
    name = command.document_name
    parts = []
    if decided:
        ids_text = ", ".join(requirement.req_id for requirement in decided)
        # "it is" for one requirement, "they are" for more (review of DRIFT-15).
        if len(decided) == 1:
            pronoun = "it is"
        else:
            pronoun = "they are"
        if command.decision == "accepted":
            parts.append(
                f"Accepted {ids_text} of {name} version {version_number}: {pronoun} checked "
                "from now on."
            )
        else:
            reason_text = ""
            if command.reason:
                reason_text = f" ({command.reason})"
            parts.append(
                f"Marked {ids_text} of {name} version {version_number} as not a "
                f"requirement{reason_text}: {pronoun} never checked."
            )
    if decided_already:
        ids_text = ", ".join(requirement.req_id for requirement in decided_already)
        if command.decision == "accepted":
            parts.append(f"{ids_text} accepted already.")
        else:
            parts.append(f"{ids_text} marked as not a requirement already.")
    if not parts:
        return f"Nothing waits in version {version_number} of {name}: nothing changed."
    return " ".join(parts)


def load_review_state_to_decide(
    document_key: DocumentKey,
    missing_message: str,
    snapshot_store: SnapshotStore,
    tenant_id: str,
) -> DocumentReviewState:
    """Return the newest set and the decisions of a document; DecisionError if it has none."""
    if not snapshot_store.keeps_approvals:
        raise DecisionError(
            "approval needs PRDRIFT_STORAGE=postgres on the PRDrift server: file storage keeps "
            "no approvals"
        )
    review_state = snapshot_store.load_document_review(tenant_id, document_key)
    if review_state is None:
        raise DecisionError(missing_message)
    return review_state


def find_document_to_decide(
    name: str,
    repository_config: RepositoryConfig,
    repository: RepositoryKey,
    task_document_name: str | None,
) -> tuple[DocumentKey, str]:
    """Return the key of the document a command names and what to say if nothing is stored yet.

    Raises DecisionError for a name that neither .prdrift.yml nor the PR's branch links.
    """
    if task_document_name is not None and name == task_document_name:
        # A Jira card belongs to the tenant, like a registered document.
        missing_message = (
            f"{name}: the card is not read yet; '/drift check' reads it and lists its "
            "requirements first"
        )
        return DocumentKey(name=name), missing_message
    document = find_document_entry(repository_config, name)
    if document is None:
        raise DecisionError(
            f"{name}: no documents entry of {REPOSITORY_CONFIG_FILE_NAME} names it, and it is not "
            "the Jira card of this branch, so it cannot be approved in this pull request"
        )
    if document.document is not None:
        missing_message = (
            f"{name}: no document is registered under this name; register it with "
            f"'prdrift ingest {{file}} --name {name}' first"
        )
        return DocumentKey(name=name), missing_message
    # A prd: file belongs to this repository.
    missing_message = (
        f"{name}: no requirement list is stored yet; a check of a pull request that changes "
        "its paths extracts it first"
    )
    return DocumentKey(name=name, repository=repository), missing_message


def decide_from_comment(
    event: IssueCommentEvent,
    repository_config: RepositoryConfig,
    repository: RepositoryKey,
    snapshot_store: SnapshotStore,
    tenant_id: str,
    run_id: str,
    task_document_name: str | None = None,
) -> str:
    """Store the decisions of "/drift approve" or "/drift reject"; return what happened.

    Raises DecisionError when the command cannot be done here. Only names in .prdrift.yml of the
    base branch count, and task_document_name ("jira:DRIFT-41"), the card this PR's branch links
    to: a comment can never decide on a document this repository or this PR does not use.
    """
    command = read_decision_command(event.comment.body)
    if command is None:
        raise ValueError("the comment is not a decision command")
    name = command.document_name
    document_key, missing_message = find_document_to_decide(
        name, repository_config, repository, task_document_name
    )
    review_state = load_review_state_to_decide(
        document_key, missing_message, snapshot_store, tenant_id
    )

    newest = review_state.newest
    decided, decided_already = choose_decided_requirements(
        command, review_newest_version(review_state), newest.requirements
    )
    if decided:
        snapshot_store.save_requirement_decisions(
            tenant_id,
            newest.set_id,
            [
                RequirementDecision(
                    requirement=requirement, decision=command.decision, reason=command.reason
                )
                for requirement in decided
            ],
            event.comment.user.login,
            "pr_command",
        )
    logger.info(
        "run %s: %s version %d: %s %s by %s",
        run_id,
        name,
        newest.version_number,
        command.decision,
        [requirement.req_id for requirement in decided],
        event.comment.user.login,
    )
    return describe_decision(command, newest.version_number, decided, decided_already)
