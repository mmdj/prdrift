"""Sorting the newest requirements by the decisions a person made (ADR-0018)."""

import pytest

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


def test_the_accepted_reading_takes_the_anchor_of_the_new_extraction():
    moved = DISCOUNT.model_copy(update={"anchor_id": "p-0002", "text": "Another reading."})

    review = review_requirements([moved], [accept(DISCOUNT)], PRD_MARKDOWN)

    [in_force] = review.checked
    assert (in_force.req_id, in_force.anchor_id, in_force.text) == (
        "REQ-001",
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


SENTENCE = "Users can export reports and admins can delete them."
EXPORT = make_requirement("REQ-001", text="Users can export reports.", quote=SENTENCE)
DELETE = make_requirement("REQ-002", text="Only admins can delete reports.", quote=SENTENCE)
SHARE = make_requirement("REQ-003", text="Users can share reports.", quote=SENTENCE)


def test_a_dropped_requirement_is_lost_although_its_sentence_gave_another_one():
    review = review_requirements([EXPORT], [accept(EXPORT), accept(DELETE)], SENTENCE)

    assert review.accepted == [EXPORT]
    assert review.lost == [DELETE]
    assert review.checked == [EXPORT, DELETE]


def test_one_merged_reading_of_two_requirements_keeps_both_checked_under_their_ids():
    merged = EXPORT.model_copy(update={"text": "Users export reports; admins delete them."})

    review = review_requirements([merged], [accept(EXPORT), accept(DELETE)], SENTENCE)

    assert review.checked == [EXPORT, DELETE]
    assert review.new_readings[0].after == merged
    assert review.lost == [DELETE]


def test_of_three_requirements_in_one_sentence_each_dropped_one_is_lost():
    decisions = [accept(EXPORT), accept(DELETE), accept(SHARE)]

    review = review_requirements([DELETE], decisions, SENTENCE)

    assert review.accepted == [DELETE]
    # The most recently decided first: another order would change the check cache key.
    assert [requirement.req_id for requirement in review.lost] == ["REQ-003", "REQ-001"]


def test_a_lost_requirement_that_comes_back_is_accepted_without_a_question():
    review = review_requirements([EXPORT, DELETE], [accept(EXPORT), accept(DELETE)], SENTENCE)

    assert review.accepted == [EXPORT, DELETE]
    assert not review.has_questions


def test_an_undecided_requirement_does_not_take_the_decision_of_a_dropped_one():
    # Nobody decided on DELETE yet: it must be asked, and EXPORT stays checked as lost.
    review = review_requirements([DELETE], [accept(EXPORT)], SENTENCE)

    assert review.waiting == [DELETE]
    assert review.lost == [EXPORT]


def test_a_new_reading_of_the_accepted_one_does_not_take_the_reject_of_its_neighbour():
    new_reading = EXPORT.model_copy(update={"text": "Reports can be exported."})

    review = review_requirements([new_reading], [accept(EXPORT), reject(DELETE)], SENTENCE)

    assert review.checked == [EXPORT]
    assert review.not_a_requirement == []


def test_an_older_accepted_reading_is_not_reported_as_lost():
    decisions = [accept(READING_A), accept(READING_B)]

    review = review_requirements([READING_B], decisions, PRD_MARKDOWN)

    assert review.accepted == [READING_B]
    assert review.lost == []


def test_a_second_copy_of_an_accepted_requirement_waits_and_loses_nothing():
    # The copy has its own id, and nobody decided on that id yet.
    twin = DISCOUNT.model_copy(update={"req_id": "REQ-005"})

    review = review_requirements([DISCOUNT, twin], [accept(DISCOUNT)], PRD_MARKDOWN)

    assert review.accepted == [DISCOUNT]
    assert review.waiting == [twin]
    assert review.lost == []


def test_an_accepted_text_under_the_id_of_its_neighbour_does_not_double_that_id():
    # REQ-001 is read anew, so the accepted text of REQ-001 came back with the id of REQ-002.
    export_read_anew = EXPORT.model_copy(update={"text": "Reports can be exported."})
    export_under_other_id = EXPORT.model_copy(update={"req_id": "REQ-002"})

    review = review_requirements(
        [export_read_anew, export_under_other_id], [accept(EXPORT), accept(DELETE)], SENTENCE
    )

    assert review.checked == [EXPORT, DELETE]
    assert review.lost == []


def test_a_stored_list_with_a_moved_id_keeps_both_accepted_requirements_checked():
    # A list stored before ids followed the text: DELETE has the id of the dropped EXPORT.
    delete_under_other_id = DELETE.model_copy(update={"req_id": "REQ-001"})

    review = review_requirements(
        [delete_under_other_id], [accept(EXPORT), accept(DELETE)], SENTENCE
    )

    assert review.checked == [EXPORT, DELETE]


# The model gave a sentence that PRD_MARKDOWN does not have.
INVENTED = make_requirement(
    "REQ-003", text="Refunds take 3 days.", quote="Refunds are paid within 3 days."
)


def test_a_requirement_with_an_invented_quote_neither_waits_nor_is_checked():
    review = review_requirements([DISCOUNT, INVENTED], [], PRD_MARKDOWN)

    assert review.ungrounded == [INVENTED]
    assert review.waiting == [DISCOUNT]
    assert review.checked == []


def test_an_invented_quote_accepted_before_is_not_checked_any_more():
    review = review_requirements(
        [DISCOUNT, INVENTED], [accept(DISCOUNT), accept(INVENTED)], PRD_MARKDOWN
    )

    assert review.checked == [DISCOUNT]
    assert review.ungrounded == [INVENTED]
    assert review.lost == []


def test_ungrounded_requirements_follow_the_document_whatever_was_decided():
    undecided = make_requirement("REQ-002", quote="Refunds are free.")

    review = review_requirements([undecided, INVENTED], [accept(INVENTED)], PRD_MARKDOWN)

    assert review.ungrounded == [undecided, INVENTED]


def test_a_new_reading_of_an_accepted_invented_quote_is_ungrounded_too():
    new_reading = INVENTED.model_copy(update={"text": "Refunds are fast."})

    review = review_requirements([new_reading], [accept(INVENTED)], PRD_MARKDOWN)

    assert review.ungrounded == [new_reading]
    assert review.new_readings == []
    assert review.checked == []


@pytest.mark.parametrize("text", ["Refunds take 3 days.", "Refunds are fast."])
def test_a_rejected_invented_quote_is_not_shown_again(text):
    # The same content, then a new reading of the rejected quote.
    in_new_version = INVENTED.model_copy(update={"text": text})

    review = review_requirements([in_new_version], [reject(INVENTED)], PRD_MARKDOWN)

    assert review.not_a_requirement == [in_new_version]
    assert review.ungrounded == []


def test_an_accepted_requirement_stays_checked_when_the_model_changes_its_quote():
    # The real case: the model changed the ending of one word, so the quote is another one and
    # the requirement got a new id. The PRD still has the accepted sentence.
    changed_quote = make_requirement(
        "REQ-003", text="The discount is capped.", quote="The discounts are capped at 50."
    )

    review = review_requirements(
        [DISCOUNT, changed_quote], [accept(DISCOUNT), accept(CAP)], PRD_MARKDOWN
    )

    assert review.checked == [DISCOUNT, CAP]
    assert review.lost == [CAP]
    assert review.ungrounded == [changed_quote]


@pytest.mark.parametrize(
    ("prd_text", "quote"),
    [
        ("The **total** is final.", "the total is final."),
        ("Orders of 100\u2013200 get\n10% off.", "Orders of 100-200 get 10% off."),
        # Hebrew "a discount of 50 NIS", with the Hebrew mark and with a plain quote inside.
        (
            "\u05d4\u05e0\u05d7\u05d4 50 \u05e9\u05f4\u05d7",
            '\u05d4\u05e0\u05d7\u05d4 50 \u05e9"\u05d7',
        ),
        # Russian "Discount 10%", with a capital and with a small first letter.
        (
            "\u0421\u043a\u0438\u0434\u043a\u0430 10%",
            "\u0441\u043a\u0438\u0434\u043a\u0430 10%",
        ),
    ],
    ids=["case and bold", "dash and new line", "Hebrew", "Cyrillic"],
)
def test_a_quote_that_differs_only_in_typography_is_accepted_and_checked(prd_text, quote):
    requirement = make_requirement("REQ-001", quote=quote)

    review = review_requirements([requirement], [accept(requirement)], prd_text)

    assert review.checked == [requirement]
    assert review.ungrounded == []


@pytest.mark.parametrize(
    ("prd_text", "quote"),
    [
        # Hebrew "a discount of 50" and "a discount of 500".
        (
            "\u05d4\u05e0\u05d7\u05d4 \u05e9\u05dc 50",
            "\u05d4\u05e0\u05d7\u05d4 \u05e9\u05dc 500",
        ),
        # Russian "discount 10%" with another word ending.
        (
            "\u0441\u043a\u0438\u0434\u043a\u0430 10%",
            "\u0441\u043a\u0438\u0434\u043a\u0438 10%",
        ),
    ],
    ids=["Hebrew", "Cyrillic"],
)
def test_a_quote_with_another_number_or_word_is_ungrounded(prd_text, quote):
    requirement = make_requirement("REQ-001", quote=quote)

    review = review_requirements([requirement], [accept(requirement)], prd_text)

    assert review.checked == []
    assert review.ungrounded == [requirement]
