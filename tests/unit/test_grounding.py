from prdrift.domain.grounding import (
    collapse_whitespace,
    find_ungrounded_ids,
    is_quote_in_source,
)
from prdrift.domain.models import Requirement

PRD_EXCERPT = """## Requirements
- Orders with a total of 100 or more get a 10% discount.
- The discount is never
  more than 50.
"""


def test_collapse_whitespace_joins_runs_into_one_space():
    assert collapse_whitespace("  never  more\n\tthan 50 ") == "never more than 50"


def test_exact_quote_is_found():
    quote = "Orders with a total of 100 or more get a 10% discount."
    assert is_quote_in_source(quote, PRD_EXCERPT)


def test_quote_with_other_whitespace_is_found():
    # The excerpt breaks the line after "never"; the quote has a double space there.
    assert is_quote_in_source("The discount is never  more than 50.", PRD_EXCERPT)


def test_quote_with_other_letter_case_is_found():
    # The model lowered the first letter of a sentence it quoted.
    assert is_quote_in_source("the discount is never more than 50.", PRD_EXCERPT)


def test_changed_word_ending_is_not_found():
    # "Order" instead of "Orders": the model rewrote the text, not just the case.
    assert not is_quote_in_source("Order with a total of 100 or more", PRD_EXCERPT)


def test_paraphrase_is_not_found():
    assert not is_quote_in_source("Orders above 100 get 10% off.", PRD_EXCERPT)


def test_empty_quote_is_not_found():
    # "" in "any text" is True in Python; the check must not accept it.
    assert not is_quote_in_source("  \n ", PRD_EXCERPT)


def test_find_ungrounded_ids_returns_only_the_invented_quote():
    grounded_requirement = Requirement(
        req_id="REQ-001",
        text="10% discount from 100.",
        quote="a total of 100 or more get a 10% discount",
        category="functional",
    )
    invented_requirement = Requirement(
        req_id="REQ-002",
        text="Discount is capped.",
        quote="The discount is capped at 50.",  # not in the excerpt
        category="limit",
    )
    requirements = [grounded_requirement, invented_requirement]
    assert find_ungrounded_ids(requirements, PRD_EXCERPT) == ["REQ-002"]
