import logging

import pytest
from pydantic import ValidationError

from prdrift.domain.models import ExtractedRequirement
from prdrift.domain.requirements import (
    MAX_MARKED_TEXT_LENGTH,
    assign_requirement_ids,
    carry_over_requirement_ids,
    collapse_whitespace,
    format_requirement_id,
    make_content_hash,
    make_quote_key,
    normalise_quote,
    read_requirement_number,
    validate_stored_requirement,
)
from tests.fakes import make_requirement

QUOTE = "The discount is never more than 50."


def make_extracted(quote: str, text: str = "Some rule.") -> ExtractedRequirement:
    return ExtractedRequirement(text=text, quote=quote, category="limit")


def test_collapse_whitespace_joins_runs_into_one_space():
    assert collapse_whitespace("  never  more\n\tthan 50 ") == "never more than 50"


@pytest.mark.parametrize(
    "edited_quote",
    [
        "The discount  is never\n more than 50. ",  # whitespace
        "the DISCOUNT is never more than 50.",  # letter case
        "The discount is never more than **50**.",  # bold
        "The discount is __never__ more than 50.",  # bold with underscores
        "The discount is *never* more than 50.",  # italic
        "The discount is _never_ more than 50.",  # italic with underscores
        "The discount is never more than `50`.",  # inline code
        "The discount is ***never*** more than 50.",  # bold and italic at once
    ],
)
def test_cosmetic_edits_keep_the_quote_key(edited_quote):
    assert make_quote_key(edited_quote) == make_quote_key(QUOTE)


@pytest.mark.parametrize(
    ("typographic", "plain"),
    [
        (
            "\N{LEFT-POINTING DOUBLE ANGLE QUOTATION MARK}free\N{RIGHT-POINTING DOUBLE ANGLE QUOTATION MARK}",
            '"free"',
        ),
        ("\N{LEFT DOUBLE QUOTATION MARK}free\N{RIGHT DOUBLE QUOTATION MARK}", '"free"'),
        ("\N{DOUBLE LOW-9 QUOTATION MARK}free\N{LEFT DOUBLE QUOTATION MARK}", '"free"'),
        ("user\N{RIGHT SINGLE QUOTATION MARK}s cart", "user's cart"),
        ("from 100 \N{EN DASH} 200", "from 100 - 200"),
        ("from 100 \N{EM DASH} 200", "from 100 - 200"),
        ("sent by e\N{HYPHEN}mail", "sent by e-mail"),
        ("sent by e\N{NON-BREAKING HYPHEN}mail", "sent by e-mail"),
        ("\u05d1\N{HEBREW PUNCTUATION MAQAF}SMS", "\u05d1-SMS"),
        ("\N{MINUS SIGN}5%", "-5%"),
        (
            "\N{SINGLE LEFT-POINTING ANGLE QUOTATION MARK}free\N{SINGLE RIGHT-POINTING ANGLE QUOTATION MARK}",
            "'free'",
        ),
        ("\N{SINGLE LOW-9 QUOTATION MARK}free\N{LEFT SINGLE QUOTATION MARK}", "'free'"),
        ("\u05de\u05e2\N{HEBREW PUNCTUATION GERSHAYIM}\u05de", '\u05de\u05e2"\u05de'),
        ("\u05e6\N{HEBREW PUNCTUATION GERESH}\u05e7", "\u05e6'\u05e7"),
        ("and so on\N{HORIZONTAL ELLIPSIS}", "and so on..."),
        ("dis\N{SOFT HYPHEN}count", "discount"),
        ("zero\N{ZERO WIDTH SPACE}width", "zerowidth"),
        ("\N{ZERO WIDTH NO-BREAK SPACE}First line", "First line"),
        # The mark stands between two spaces: one space is left, not two.
        ("SMS \N{RIGHT-TO-LEFT MARK} \u05d9\u05d5\u05dd", "SMS \u05d9\u05d5\u05dd"),
        ("the \N{LEFT-TO-RIGHT MARK}**cap**", "the cap"),
        # The capital letter is folded too: casefold() runs first.
        ("\N{CYRILLIC CAPITAL LETTER IO}", "\N{CYRILLIC SMALL LETTER IE}"),
    ],
)
def test_typography_is_folded_to_plain_characters(typographic, plain):
    assert normalise_quote(typographic) == normalise_quote(plain)


@pytest.mark.parametrize(
    "text",
    [
        "max_discount is 50",
        "max_discount_rate is 50",
        "price * 2 and fee * 3",
        "2*x and 3*y",
        "a__b__c",
        "a lone ** here",
        # The closing "_" touches a letter, so this is a name, not italic text.
        "_private_name is set",
    ],
)
def test_single_marks_and_marks_inside_words_stay(text):
    assert normalise_quote(text) == text.casefold()


def test_marked_text_longer_than_the_limit_keeps_its_marks():
    long_text = "x" * (MAX_MARKED_TEXT_LENGTH + 1)
    assert normalise_quote(f"**{long_text}**") == f"**{long_text}**"


def test_many_marks_without_a_pair_stay():
    # Field names like _id in a long technical PRD: each mark has no pair. Before the length limit
    # this text took about 9 seconds; a slow test run here means the limit is gone.
    text = "the field _id is required " * 5000
    assert normalise_quote(text) == text.strip()


@pytest.mark.parametrize(
    ("copied_from_the_prompt", "original"),
    [
        (r"# <\/diff>", "# </diff>"),
        (r"a < \/ document > b", "a < / document > b"),
    ],
)
def test_neutralised_closing_tag_is_folded_back(copied_from_the_prompt, original):
    # neutralise_closing_tag() adds one backslash; a quote copied from the prompt keeps its key.
    assert make_quote_key(copied_from_the_prompt) == make_quote_key(original)


@pytest.mark.parametrize(
    ("quote", "other_quote"),
    [
        ("A fee of -5%.", "A fee of 5%."),
        ("never more than 50", "never more than 500"),
        ("never more than 5.0", "never more than 50"),
        ("total > 100", "total >= 100"),
        ("return a - b", "return a + b"),
        ("not able", "notable"),
        ("Is it free?", "Is it free!"),
        ("a 5 % fee", "a 5 fee"),
    ],
)
def test_signs_that_carry_meaning_are_not_folded(quote, other_quote):
    assert make_quote_key(quote) != make_quote_key(other_quote)


def test_different_quotes_give_different_keys():
    assert make_quote_key(QUOTE) != make_quote_key("The discount is never more than 40.")


def test_quote_key_is_a_sha256_hex_digest():
    quote_key = make_quote_key(QUOTE)
    assert len(quote_key) == 64
    assert set(quote_key) <= set("0123456789abcdef")


def test_ids_follow_the_given_order_and_each_requirement_gets_its_key():
    extracted = [make_extracted("First rule."), make_extracted("Second rule.")]

    requirements = assign_requirement_ids(extracted)

    assert [requirement.req_id for requirement in requirements] == ["REQ-001", "REQ-002"]
    assert [requirement.quote for requirement in requirements] == ["First rule.", "Second rule."]
    assert requirements[1].quote_key == make_quote_key("Second rule.")
    assert requirements[0].category == "limit"
    assert requirements[0].anchor_id is None


def test_empty_answer_gives_no_requirements():
    assert assign_requirement_ids([]) == []


def test_duplicate_quotes_keep_both_requirements_and_warn(caplog):
    # One sentence with two obligations (prompt rule 2): the model may quote it twice.
    extracted = [
        make_extracted(QUOTE, text="The discount has a cap."),
        make_extracted("Other rule."),
        make_extracted(QUOTE.upper(), text="The cap is 50."),
    ]

    with caplog.at_level(logging.WARNING):
        requirements = assign_requirement_ids(extracted)

    assert [requirement.req_id for requirement in requirements] == ["REQ-001", "REQ-002", "REQ-003"]
    assert requirements[0].quote_key == requirements[2].quote_key
    assert "REQ-003 has the same quote as REQ-001" in caplog.text


def test_stored_requirement_without_a_key_gets_one():
    stored_item = {"req_id": "REQ-001", "text": "x", "quote": QUOTE, "category": "limit"}

    requirement = validate_stored_requirement(stored_item)

    assert requirement.quote_key == make_quote_key(QUOTE)


def test_stored_requirement_with_an_old_key_gets_the_current_one():
    # A file saved before the normalisation rules changed holds a key made by the old rules.
    stored_item = {
        "req_id": "REQ-001",
        "text": "x",
        "quote": QUOTE,
        "quote_key": "0" * 64,
        "category": "limit",
    }

    assert validate_stored_requirement(stored_item).quote_key == make_quote_key(QUOTE)


def test_stored_requirement_with_a_null_quote_fails_validation():
    stored_item = {"req_id": "REQ-001", "text": "x", "quote": None, "category": "limit"}

    with pytest.raises(ValidationError, match="quote"):
        validate_stored_requirement(stored_item)


def test_stored_requirement_without_a_quote_fails_validation():
    with pytest.raises(ValidationError, match="quote"):
        validate_stored_requirement({"req_id": "REQ-001", "text": "x", "category": "limit"})


def test_numbering_goes_past_999_with_four_digits():
    extracted = [make_extracted(f"Rule {number}.") for number in range(1, 1001)]

    requirements = assign_requirement_ids(extracted)

    assert requirements[998].req_id == "REQ-999"
    assert requirements[999].req_id == "REQ-1000"


def ids_of(requirements):
    return [requirement.req_id for requirement in requirements]


def test_first_version_is_numbered_from_the_next_free_number():
    new = [make_requirement("REQ-001", quote="a"), make_requirement("REQ-002", quote="b")]

    renumbered, next_number = carry_over_requirement_ids([], new, next_number=1)

    assert ids_of(renumbered) == ["REQ-001", "REQ-002"]
    assert next_number == 3


def test_unchanged_quote_keeps_its_id_and_a_new_one_at_the_top_gets_the_next_number():
    previous = [make_requirement("REQ-001", quote="a"), make_requirement("REQ-002", quote="b")]
    # The extraction numbers from REQ-001 again; a new requirement stands first.
    new = [
        make_requirement("REQ-001", quote="new rule"),
        make_requirement("REQ-002", quote="a"),
        make_requirement("REQ-003", quote="b"),
    ]

    renumbered, next_number = carry_over_requirement_ids(previous, new, next_number=3)

    assert ids_of(renumbered) == ["REQ-003", "REQ-001", "REQ-002"]
    assert next_number == 4


def test_edited_quote_gets_a_new_id():
    previous = [make_requirement("REQ-001", quote="Orders of 100 get 10% off.")]
    new = [make_requirement("REQ-001", quote="Orders of 200 get 10% off.")]

    renumbered, next_number = carry_over_requirement_ids(previous, new, next_number=2)

    assert ids_of(renumbered) == ["REQ-002"]
    assert next_number == 3


def test_cosmetic_edit_of_a_quote_keeps_its_id():
    previous = [make_requirement("REQ-001", quote="Orders of 100 get 10% off.")]
    new = [make_requirement("REQ-001", quote="Orders  of 100 get **10%** off.")]

    renumbered, _ = carry_over_requirement_ids(previous, new, next_number=2)

    assert ids_of(renumbered) == ["REQ-001"]


def test_removed_requirement_id_is_not_given_to_a_new_one():
    # REQ-002 was removed in this version; the counter is already past it.
    previous = [make_requirement("REQ-001", quote="a"), make_requirement("REQ-003", quote="c")]
    new = [
        make_requirement("REQ-001", quote="a"),
        make_requirement("REQ-002", quote="c"),
        make_requirement("REQ-003", quote="d"),
    ]

    renumbered, next_number = carry_over_requirement_ids(previous, new, next_number=4)

    assert ids_of(renumbered) == ["REQ-001", "REQ-003", "REQ-004"]
    assert next_number == 5


def test_two_requirements_from_one_sentence_take_the_old_ids_in_order():
    previous = [make_requirement("REQ-004", quote="a"), make_requirement("REQ-005", quote="a")]
    new = [
        make_requirement("REQ-001", quote="a", text="First half."),
        make_requirement("REQ-002", quote="a", text="Second half."),
        make_requirement("REQ-003", quote="a", text="A third one."),
    ]

    renumbered, next_number = carry_over_requirement_ids(previous, new, next_number=6)

    assert ids_of(renumbered) == ["REQ-004", "REQ-005", "REQ-006"]
    assert next_number == 7


def test_carry_over_keeps_the_other_fields_and_leaves_the_input_as_it_was():
    previous = [make_requirement("REQ-007", quote="a")]
    new = [
        make_requirement("REQ-001", quote="a", category="limit", critical=True, anchor_id="p-0003")
    ]

    [renumbered], _ = carry_over_requirement_ids(previous, new, next_number=8)

    assert renumbered.req_id == "REQ-007"
    assert (renumbered.category, renumbered.critical, renumbered.anchor_id) == (
        "limit",
        True,
        "p-0003",
    )
    assert new[0].req_id == "REQ-001"


def test_counter_past_999_gives_four_digits():
    renumbered, next_number = carry_over_requirement_ids(
        [], [make_requirement("REQ-001", quote="a")], next_number=1000
    )

    assert ids_of(renumbered) == ["REQ-1000"]
    assert next_number == 1001


def test_requirement_number_is_read_back_from_its_id():
    assert read_requirement_number("REQ-007") == 7
    assert read_requirement_number("REQ-1000") == 1000
    assert format_requirement_id(7) == "REQ-007"


def test_an_id_known_in_two_readings_is_given_once():
    previous = [
        make_requirement("REQ-001", text="First reading.", quote="a"),
        make_requirement("REQ-001", text="Second reading.", quote="a"),
    ]
    new = [
        make_requirement("REQ-001", text="Second reading.", quote="a"),
        make_requirement("REQ-002", text="Another rule.", quote="a"),
    ]

    renumbered, next_number = carry_over_requirement_ids(previous, new, next_number=2)

    assert ids_of(renumbered) == ["REQ-001", "REQ-002"]
    assert next_number == 3


def test_the_id_follows_the_text_when_the_model_drops_the_first_of_two_requirements():
    previous = [
        make_requirement("REQ-001", text="Users can export.", quote="a"),
        make_requirement("REQ-002", text="Admins can delete.", quote="a"),
    ]
    new = [make_requirement("REQ-001", text="Admins can delete.", quote="a")]

    renumbered, next_number = carry_over_requirement_ids(previous, new, next_number=3)

    assert ids_of(renumbered) == ["REQ-002"]
    assert next_number == 3


def test_a_new_reading_takes_the_id_its_unchanged_neighbour_left():
    previous = [
        make_requirement("REQ-001", text="Users can export.", quote="a"),
        make_requirement("REQ-002", text="Admins can delete.", quote="a"),
    ]
    # The new reading stands first, but REQ-002 already belongs to the unchanged text.
    new = [
        make_requirement("REQ-001", text="Reports can be exported.", quote="a"),
        make_requirement("REQ-002", text="Admins can delete.", quote="a"),
        make_requirement("REQ-003", text="Reports can be shared.", quote="a"),
    ]

    renumbered, _ = carry_over_requirement_ids(previous, new, next_number=3)

    assert ids_of(renumbered) == ["REQ-001", "REQ-002", "REQ-003"]


def test_the_content_hash_ignores_the_id_and_the_anchor():
    first = make_requirement("REQ-001", quote="a", anchor_id="p-0001")
    renumbered = make_requirement("REQ-007", quote="a", anchor_id="p-0009")

    assert make_content_hash(first) == make_content_hash(renumbered)


@pytest.mark.parametrize(
    "changed_field",
    [{"text": "Another reading."}, {"critical": True}, {"category": "security"}, {"phase": 2}],
)
def test_the_content_hash_changes_with_what_a_check_is_sent(changed_field):
    original = make_requirement("REQ-001", quote="a")
    changed = make_requirement("REQ-001", quote="a", **changed_field)

    assert make_content_hash(original) != make_content_hash(changed)
