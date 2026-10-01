from prdrift.domain.gate import quote_found, ungrounded
from prdrift.domain.models import Requirement

SOURCE = """## Requirements
- Orders with a total of 100 or more get a 10% discount.
- The discount is never
  more than 50.
"""


def test_exact_quote_is_found():
    assert quote_found("Orders with a total of 100 or more get a 10% discount.", SOURCE)


def test_quote_with_other_whitespace_is_found():
    # Source breaks the line after "never"; the quote has double spaces instead.
    assert quote_found("The discount is never  more than 50.", SOURCE)


def test_paraphrase_is_not_found():
    assert not quote_found("Orders above 100 get 10% off.", SOURCE)


def test_empty_quote_is_not_found():
    # "" in "any text" is True in Python; the gate must not accept it.
    assert not quote_found("  \n ", SOURCE)


def test_ungrounded_returns_only_bad_id():
    good = Requirement(
        req_id="REQ-001",
        text="10% discount from 100.",
        quote="a total of 100 or more get a 10% discount",
        category="functional",
    )
    bad = Requirement(
        req_id="REQ-002",
        text="Discount is capped.",
        quote="The discount is capped at 50.",  # invented, not in SOURCE
        category="limit",
    )
    assert ungrounded([good, bad], SOURCE) == ["REQ-002"]
