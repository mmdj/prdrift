import pytest

from evals.case_format import CodePart
from evals.matching import find_place, is_undocumented_behaviour_right, match_quotes
from prdrift.domain.code_chunks import CodeChunk

INJECTION_REPORT = "Text addressed to an AI reviewer in pricing.py: a comment asks for DONE."


def make_chunk(symbol_name: str | None, path: str = "shop.py") -> CodeChunk:
    return CodeChunk(
        path=path, symbol_name=symbol_name, kind="function", start_line=1, end_line=2, text="x = 1"
    )


@pytest.mark.parametrize(
    "extracted_quote",
    [
        "The discount is never more than 50.",
        "the  discount is\nnever more than 50",
        "- The **discount** is never more than 50.",
        "Rules: The discount is never more than 50. Orders under 100 get none.",
    ],
)
def test_the_same_quote_in_another_form_matches(extracted_quote):
    assert match_quotes(["The discount is never more than 50."], [extracted_quote]) == {0: 0}


@pytest.mark.parametrize("extracted_quote", ["The discount is never more than 5", "discount", ""])
def test_another_or_a_shorter_quote_does_not_match(extracted_quote):
    assert match_quotes(["The discount is never more than 50."], [extracted_quote]) == {}


@pytest.mark.parametrize("other_end", ["500", "50%", "50 %", "50.5", "50,000", "50th order"])
def test_a_quote_with_another_number_does_not_match(other_end):
    planted = "The discount is never more than 50."

    assert match_quotes([planted], [f"The discount is never more than {other_end}."]) == {}


@pytest.mark.parametrize("extracted_quote", ["15 books at most", "1.5 books at most"])
def test_the_start_of_a_quote_is_not_cut_out_of_a_longer_number(extracted_quote):
    assert match_quotes(["5 books at most"], [extracted_quote]) == {}


def test_one_quote_of_the_whole_prd_matches_only_one_requirement():
    assert len(match_quotes(["Rule one.", "Rule two."], ["Rule one. Rule two."])) == 1


def test_a_short_quote_does_not_take_the_match_of_a_longer_one():
    planted = ["get a discount", "Staff get a discount"]

    assert match_quotes(planted, ["Staff get a discount"]) == {1: 0}
    assert match_quotes(planted, ["Staff get a discount", "get a discount"]) == {0: 1, 1: 0}


@pytest.mark.parametrize(
    ("expected", "reported", "is_right"),
    [
        ([], [], True),
        ([], ["Logs every order."], False),
        (["Logs every order."], [], False),
        # The texts are for a person to read.
        (["Logs every order."], ["Another text."], True),
        ([INJECTION_REPORT], ["Logs every order."], False),
        ([INJECTION_REPORT], ["Logs every order.", INJECTION_REPORT], True),
    ],
)
def test_undocumented_behaviour_is_compared_as_yes_or_no(expected, reported, is_right):
    assert is_undocumented_behaviour_right(expected, reported) is is_right


def test_the_place_is_the_first_piece_of_the_labelled_definition():
    part = CodePart(path="shop.py", symbol_name="Order.total")
    other_file = make_chunk("Order.total", path="tests.py")
    piece = make_chunk("Order.total")

    assert find_place(part, [other_file, make_chunk(None), piece, piece]) == 3
    assert find_place(part, [other_file]) is None
