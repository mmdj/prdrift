"""Sort the requirements of a new version by the decisions a person made (ADR-0018). No I/O.

A decision belongs to one requirement: its id and its content (make_decision_key()). A decision
stays in force while its quote is in the PRD: the same content in a later version needs no
question, and a new reading of an unchanged quote, or a requirement the model dropped, does not
undo it. One sentence can hold several requirements, so a new reading is matched by the quote and
the id together: carry_over_requirement_ids() keeps the id of a requirement between versions.

A requirement whose quote is not in the PRD is ungrounded: the model shortened the sentence or
invented the requirement, and the code cannot tell which. So no "accepted" counts for it, not even
one stored before. A "not a requirement" still counts.
"""

from prdrift.domain.grounding import find_ungrounded_ids, is_quote_in_source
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
    """Return the latest decision per (requirement id, content hash), the most recent one last.

    Decisions come oldest first. A later decision on the same content replaces the earlier one
    (a person changed their mind) and moves to the end: a dict keeps the place where a key first
    came, so without pop() an old content decided again would still look old.
    """
    latest_decisions: dict[tuple[str, str], RequirementDecision] = {}
    for decision in decisions:
        decision_key = make_decision_key(decision.requirement)
        latest_decisions.pop(decision_key, None)
        latest_decisions[decision_key] = decision
    return latest_decisions


def make_decision_key(requirement: Requirement) -> tuple[str, str]:
    """Return what a decision is found by: the requirement id and the content hash.

    The content alone is not enough. When one sentence holds several requirements, an accepted text
    can come back under the id of its neighbour; accepted by content only, it would be checked
    twice, and two different requirements would have one id.
    """
    return (requirement.req_id, make_content_hash(requirement))


def find_decisions_in_force(
    latest_decisions: dict[tuple[str, str], RequirementDecision],
) -> dict[tuple[str, str], RequirementDecision]:
    """Return the most recent decision per (quote_key, requirement id).

    A person may have accepted two readings of one requirement over time. Both have the same id,
    and only the later one is in force. Two requirements of one sentence have two ids.
    """
    # The decisions come oldest first, so a later one replaces an earlier one with the same key.
    return {
        make_requirement_key(decision.requirement): decision
        for decision in latest_decisions.values()
    }


def make_requirement_key(requirement: Requirement) -> tuple[str, str]:
    """Return what tells a requirement from every other one: its quote_key and its id."""
    return (requirement.quote_key, requirement.req_id)


def keep_reading_in_force(decided: Requirement, newest: Requirement) -> Requirement:
    """Return the decided content with the anchor of the newest extraction."""
    return decided.model_copy(update={"anchor_id": newest.anchor_id})


def review_requirements(
    newest_requirements: list[Requirement],
    decisions: list[RequirementDecision],
    snapshot_markdown: str,
) -> RequirementReview:
    """Return which requirements are accepted, waiting, read anew, lost or ungrounded."""
    latest_decisions = find_latest_decisions(decisions)
    decisions_in_force = find_decisions_in_force(latest_decisions)
    ungrounded_ids = set(find_ungrounded_ids(newest_requirements, snapshot_markdown))
    # Decided requirements the newest extraction still has; the accepted ones left over are lost.
    found_keys: set[tuple[str, str]] = set()

    accepted = []
    not_a_requirement = []
    ungrounded = []
    unmatched = []
    for requirement in newest_requirements:
        decision = latest_decisions.get(make_decision_key(requirement))
        if decision is None:
            unmatched.append(requirement)
            continue
        found_keys.add(make_requirement_key(decision.requirement))
        if decision.decision == "not_a_requirement":
            not_a_requirement.append(requirement)
        elif requirement.req_id in ungrounded_ids:
            ungrounded.append(requirement)
        else:
            accepted.append(requirement)

    new = []
    new_readings = []
    for requirement in unmatched:
        requirement_key = make_requirement_key(requirement)
        decision = decisions_in_force.get(requirement_key)
        if decision is not None:
            found_keys.add(requirement_key)
        if decision is not None and decision.decision == "not_a_requirement":
            not_a_requirement.append(requirement)
        elif requirement.req_id in ungrounded_ids:
            ungrounded.append(requirement)
        elif decision is None:
            new.append(requirement)
        else:
            # The quote is unchanged, so the PRD did not change here: the model reads it anew.
            in_force = keep_reading_in_force(decision.requirement, requirement)
            new_readings.append(RewordedRequirement(before=in_force, after=requirement))

    # The two loops found the accepted ones first; a reader expects the order of the document.
    ungrounded.sort(key=newest_requirements.index)

    return RequirementReview(
        accepted=accepted,
        new=new,
        new_readings=new_readings,
        lost=find_lost_requirements(decisions_in_force, found_keys, snapshot_markdown),
        not_a_requirement=not_a_requirement,
        ungrounded=ungrounded,
        document_order=[requirement.req_id for requirement in newest_requirements],
    )


def find_lost_requirements(
    decisions_in_force: dict[tuple[str, str], RequirementDecision],
    found_keys: set[tuple[str, str]],
    snapshot_markdown: str,
) -> list[Requirement]:
    """Return accepted requirements the newest extraction dropped although the PRD still has them.

    A quote that is gone from the snapshot means the PRD removed the requirement: nothing to ask.
    A quote that is still there means the model lost it: it stays checked, and a person is told.
    This also holds when another requirement of the same sentence was found. The most recently
    decided comes first: the order is a part of the check cache key, so it must stay the same.
    """
    return [
        decision.requirement
        for requirement_key, decision in reversed(decisions_in_force.items())
        if requirement_key not in found_keys
        and decision.decision == "accepted"
        and is_quote_in_source(decision.requirement.quote, snapshot_markdown)
    ]
