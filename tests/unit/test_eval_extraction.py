from experiments.eval_extraction import phrase_in_quote
from tests.fakes import make_requirement


def test_phrase_is_found_in_a_quote_with_bold_marks_and_other_case():
    # The model kept the Markdown bold of the PRD in its quote; the expected phrase has none.
    requirement = make_requirement(quote="The discount is **never** more than 50.")
    assert phrase_in_quote("discount is never more than 50", requirement)


def test_other_number_is_not_found():
    requirement = make_requirement(quote="The discount is never more than 50.")
    assert not phrase_in_quote("never more than 40", requirement)
