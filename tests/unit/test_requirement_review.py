"""Sorting the newest requirements by the decisions a person made (ADR-0018)."""

from prdrift.domain.models import RequirementDecision
from prdrift.domain.requirement_review import review_requirements
from tests.fakes import make_requirement

PRD_MARKDOWN = "# Pricing\n\nOrders get 10% off.\n\nThe discount is capped at 50.\n"
DISCOUNT = make_requirement("REQ-001", text="Orders get 10% off.", quote="Orders get 10% off.")
CAP = make_requirement(
    "REQ-002", text="The discount is capped.", quote="The discount is capped at 50."
)


def accept(requirement):
    return RequirementDecision(requirement=requirement, decision="accepted")


def reject(requirement):
    return RequirementDecision(requirement=requirement, decision="not_a_requirement")


def test_with_no_decision_every_requirement_is_new():
    review = review_requirements([DISCOUNT, CAP], [], PRD_MARKDOWN)

    assert review.accepted == []
    assert review.new == [DISCOUNT, CAP]
    assert review.has_questions


def test_an_accepted_content_is_accepted_again_in_a_later_version_without_a_question():
    # A later version: another anchor and another id, the same content.
    same_in_new_version = DISCOUNT.model_copy(update={"anchor_id": "p-0007"})

    review = review_requirements([same_in_new_version, CAP], [accept(DISCOUNT)], PRD_MARKDOWN)

    assert review.accepted == [same_in_new_version]
    assert review.new == [CAP]


def test_a_new_reading_of_an_accepted_quote_keeps_the_accepted_one_checked():
    # PM review of DRIFT-15: the PRD sentence did not change, only the words of the model.
    new_reading = DISCOUNT.model_copy(update={"text": "Every order gets 10% off."})

    review = review_requirements([new_reading], [accept(DISCOUNT)], PRD_MARKDOWN)

    assert review.waiting == []
    [reading] = review.new_readings
    assert (reading.before.text, reading.after.text) == (
        "Orders get 10% off.",
        "Every order gets 10% off.",
    )
    assert [requirement.text for requirement in review.checked] == ["Orders get 10% off."]


def test_the_accepted_reading_keeps_the_id_and_anchor_of_the_new_extraction():
    renumbered = DISCOUNT.model_copy(
        update={"req_id": "REQ-009", "anchor_id": "p-0002", "text": "Another reading."}
    )

    review = review_requirements([renumbered], [accept(DISCOUNT)], PRD_MARKDOWN)

    [in_force] = review.checked
    assert (in_force.req_id, in_force.anchor_id, in_force.text) == (
        "REQ-009",
        "p-0002",
        "Orders get 10% off.",
    )


def test_accepting_the_new_reading_makes_it_the_one_in_force():
    new_reading = DISCOUNT.model_copy(update={"text": "Every order gets 10% off."})

    review = review_requirements(
        [new_reading], [accept(DISCOUNT), accept(new_reading)], PRD_MARKDOWN
    )

    assert review.accepted == [new_reading]
    assert review.new_readings == []


def test_a_second_requirement_on_a_decided_quote_is_new():
    # One sentence, two obligations: the second one was never decided.
    second = DISCOUNT.model_copy(update={"req_id": "REQ-005", "text": "Only on weekdays."})

    review = review_requirements([DISCOUNT, second], [accept(DISCOUNT)], PRD_MARKDOWN)

    assert review.accepted == [DISCOUNT]
    assert review.new == [second]


def test_a_new_reading_of_a_rejected_quote_stays_rejected():
    new_reading = CAP.model_copy(update={"text": "The cap is 50."})

    review = review_requirements([new_reading], [reject(CAP)], PRD_MARKDOWN)

    assert review.not_a_requirement == [new_reading]
    assert review.waiting == []


def test_not_a_requirement_is_never_checked_and_never_asked_again():
    review = review_requirements([DISCOUNT, CAP], [reject(CAP)], PRD_MARKDOWN)

    assert review.accepted == []
    assert review.new == [DISCOUNT]
    assert review.not_a_requirement == [CAP]


def test_the_latest_decision_on_a_content_wins():
    review = review_requirements([CAP], [reject(CAP), accept(CAP)], PRD_MARKDOWN)

    assert review.accepted == [CAP]
    assert review.not_a_requirement == []


def test_an_accepted_requirement_the_model_dropped_is_lost_while_the_prd_has_it():
    review = review_requirements([DISCOUNT], [accept(DISCOUNT), accept(CAP)], PRD_MARKDOWN)

    assert review.lost == [CAP]
    assert review.has_questions
    # Still in force: the PRD did not remove it, the model only dropped it.
    assert review.checked == [DISCOUNT, CAP]


def test_a_requirement_whose_sentence_left_the_prd_is_removed_without_a_question():
    markdown_without_cap = "# Pricing\n\nOrders get 10% off.\n"

    review = review_requirements([DISCOUNT], [accept(DISCOUNT), accept(CAP)], markdown_without_cap)

    assert review.lost == []
    assert not review.has_questions


def test_a_lost_quote_is_found_in_the_prd_despite_typography():
    # The grounding rule: typographic quotes and case do not make a quote "gone".
    markdown = "# Pricing\n\nTHE DISCOUNT IS CAPPED AT 50.\n"

    review = review_requirements([], [accept(CAP)], markdown)

    assert review.lost == [CAP]


def test_a_rejected_requirement_the_model_dropped_is_not_lost():
    review = review_requirements([DISCOUNT], [accept(DISCOUNT), reject(CAP)], PRD_MARKDOWN)

    assert review.lost == []


READING_A = make_requirement("REQ-001", text="Reading A.", quote="Orders get 10% off.")
READING_B = make_requirement("REQ-001", text="Reading B.", quote="Orders get 10% off.")
READING_C = make_requirement("REQ-001", text="Reading C.", quote="Orders get 10% off.")


def test_a_content_decided_again_is_the_most_recent_decision():
    # Review of DRIFT-15: A, then B, then A again; a new reading C keeps A in force, not B.
    decisions = [accept(READING_A), accept(READING_B), accept(READING_A)]

    review = review_requirements([READING_C], decisions, PRD_MARKDOWN)

    assert review.new_readings[0].before.text == "Reading A."


def test_a_later_reject_of_a_lost_quote_is_not_brought_back():
    # A, then B accepted, then A rejected: the latest decision on the quote is a reject.
    decisions = [accept(READING_A), accept(READING_B), reject(READING_A)]

    review = review_requirements([], decisions, PRD_MARKDOWN)

    assert review.lost == []


def test_checked_requirements_follow_the_document_and_lost_ones_come_last():
    first = make_requirement("REQ-001", text="First.", quote="Orders get 10% off.")
    second = make_requirement("REQ-002", text="Second.", quote="The discount is capped at 50.")
    third = make_requirement("REQ-003", text="Third.", quote="The discount is capped")
    second_read_anew = second.model_copy(update={"text": "Second, read anew."})
    lost = make_requirement("REQ-004", text="Lost.", quote="Orders get")

    review = review_requirements(
        [first, second_read_anew, third],
        [accept(first), accept(second), accept(third), accept(lost)],
        PRD_MARKDOWN,
    )

    assert [requirement.req_id for requirement in review.checked] == [
        "REQ-001",
        "REQ-002",
        "REQ-003",
        "REQ-004",
    ]
