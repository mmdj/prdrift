"""Sort the requirements of a new version by the decisions a person made (ADR-0018). No I/O.

A decision belongs to the content of one requirement (make_content_hash()). A person's decision
stays in force while its quote is in the PRD: the same content in a later version needs no
question, and a new reading of an unchanged quote, or a requirement the model dropped, does not
undo it. Only quotes nobody has decided on are asked.
"""

from prdrift.domain.grounding import is_quote_in_source
from prdrift.domain.models import (
    Requirement,
    RequirementDecision,
    RequirementReview,
    RewordedRequirement,
)
from prdrift.domain.requirements import make_content_hash


def find_latest_decisions(
    decisions: list[RequirementDecision],
) -> dict[tuple[str, str], RequirementDecision]:
    """Return the latest decision per (quote_key, content hash), the most recent one last.

    Decisions come oldest first. A later decision on the same content replaces the earlier one
    (a person changed their mind) and moves to the end: a dict keeps the place where a key first
    came, so without pop() an old content decided again would still look old.
    """
    latest_decisions: dict[tuple[str, str], RequirementDecision] = {}
    for decision in decisions:
        content_key = (decision.requirement.quote_key, make_content_hash(decision.requirement))
        latest_decisions.pop(content_key, None)
        latest_decisions[content_key] = decision
    return latest_decisions


def group_decisions_by_quote(
    latest_decisions: dict[tuple[str, str], RequirementDecision],
) -> dict[str, list[RequirementDecision]]:
    """Return the latest decisions of every quote, the most recent first."""
    by_quote: dict[str, list[RequirementDecision]] = {}
    for decision in reversed(list(latest_decisions.values())):
        by_quote.setdefault(decision.requirement.quote_key, []).append(decision)
    return by_quote


def keep_reading_in_force(decided: Requirement, newest: Requirement) -> Requirement:
    """Return the decided content with the id and anchor of the newest extraction."""
    return decided.model_copy(update={"req_id": newest.req_id, "anchor_id": newest.anchor_id})


def review_requirements(
    newest_requirements: list[Requirement],
    decisions: list[RequirementDecision],
    snapshot_markdown: str,
) -> RequirementReview:
    """Return which requirements are accepted, waiting, read anew or lost, given the decisions."""
    latest_decisions = find_latest_decisions(decisions)
    decisions_by_quote = group_decisions_by_quote(latest_decisions)
    # Contents decided already and matched by a newest requirement, so a second requirement on the
    # same quote (one sentence, two obligations) is not paired with the same decision.
    used_contents: set[tuple[str, str]] = set()

    accepted = []
    not_a_requirement = []
    unmatched = []
    for requirement in newest_requirements:
        content_key = (requirement.quote_key, make_content_hash(requirement))
        decision = latest_decisions.get(content_key)
        if decision is None:
            unmatched.append(requirement)
            continue
        used_contents.add(content_key)
        if decision.decision == "accepted":
            accepted.append(requirement)
        else:
            not_a_requirement.append(requirement)

    new = []
    new_readings = []
    for requirement in unmatched:
        decision = take_unused_decision(decisions_by_quote, requirement.quote_key, used_contents)
        if decision is None:
            new.append(requirement)
        elif decision.decision == "accepted":
            # The quote is unchanged, so the PRD did not change here: the model reads it anew.
            in_force = keep_reading_in_force(decision.requirement, requirement)
            new_readings.append(RewordedRequirement(before=in_force, after=requirement))
        else:
            not_a_requirement.append(requirement)

    return RequirementReview(
        accepted=accepted,
        new=new,
        new_readings=new_readings,
        lost=find_lost_requirements(
            newest_requirements, latest_decisions, used_contents, snapshot_markdown
        ),
        not_a_requirement=not_a_requirement,
        document_order=[requirement.req_id for requirement in newest_requirements],
    )


def take_unused_decision(
    decisions_by_quote: dict[str, list[RequirementDecision]],
    quote_key: str,
    used_contents: set[tuple[str, str]],
) -> RequirementDecision | None:
    """Return the most recent decision on this quote no other requirement uses yet, and mark it."""
    for decision in decisions_by_quote.get(quote_key, []):
        content_key = (quote_key, make_content_hash(decision.requirement))
        if content_key not in used_contents:
            used_contents.add(content_key)
            return decision
    return None


def find_lost_requirements(
    newest_requirements: list[Requirement],
    latest_decisions: dict[tuple[str, str], RequirementDecision],
    used_contents: set[tuple[str, str]],
    snapshot_markdown: str,
) -> list[Requirement]:
    """Return accepted requirements the newest extraction dropped although the PRD still has them.

    A quote that is gone from the snapshot means the PRD removed the requirement: nothing to ask.
    A quote that is still there means the model lost it: it stays checked, and a person is told.
    """
    newest_quote_keys = {requirement.quote_key for requirement in newest_requirements}
    lost = []
    lost_quote_keys = set()
    # The most recent decision of each quote first, so an older reading is never brought back.
    for content_key, decision in reversed(list(latest_decisions.items())):
        requirement = decision.requirement
        quote_key = requirement.quote_key
        if content_key in used_contents or quote_key in newest_quote_keys:
            continue
        if quote_key in lost_quote_keys:
            continue
        lost_quote_keys.add(quote_key)
        if decision.decision != "accepted":
            continue
        if is_quote_in_source(requirement.quote, snapshot_markdown):
            lost.append(requirement)
    return lost
