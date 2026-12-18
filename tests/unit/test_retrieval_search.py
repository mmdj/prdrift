"""Tests for the search methods and place scores of the retrieval gate experiments."""

import pytest

from experiments.retrieval_search import (
    CodeWords,
    collect_words,
    compute_exact_interval,
    find_generic_words,
    is_keyword_in_code,
    keep_code_keywords,
    split_into_words,
    summarize_places,
)


def test_code_names_are_split_into_lower_case_words() -> None:
    assert split_into_words("def strip_code_fence(rawText): HTTPError2") == [
        "def",
        "strip",
        "code",
        "fence",
        "raw",
        "text",
        "http",
        "error",
        "2",
    ]


def test_a_non_latin_word_stays_whole() -> None:
    assert split_into_words("\u05d4\u05de\u05e4\u05ea\u05d7 key") == [
        "\u05d4\u05de\u05e4\u05ea\u05d7",
        "key",
    ]


def test_places_give_recall_mrr_median_and_worst() -> None:
    summary = summarize_places([1, 2, 6, 25])

    assert summary.recall_at == {5: 0.5, 10: 0.75, 20: 0.75}
    assert summary.mrr == pytest.approx((1 + 1 / 2 + 1 / 6 + 1 / 25) / 4)
    assert summary.median_place == 4
    assert summary.worst_place == 25


def test_places_must_exist_and_count_from_one() -> None:
    with pytest.raises(ValueError, match="no places"):
        summarize_places([])
    with pytest.raises(ValueError, match="from 1"):
        summarize_places([0, 3])


def test_a_perfect_score_still_gets_a_lower_end() -> None:
    lower, upper = compute_exact_interval(20, 20)

    # 20 of 20 cannot rule out a true share of 0.86: 0.05 ** (1 / 20) = 0.8609.
    assert lower == pytest.approx(0.05 ** (1 / 20), abs=1e-6)
    assert upper == 1.0


def test_no_hits_still_gets_an_upper_end() -> None:
    lower, upper = compute_exact_interval(0, 20)

    assert lower == 0.0
    assert upper == pytest.approx(1 - 0.05 ** (1 / 20), abs=1e-6)


@pytest.mark.parametrize(
    ("hit_count", "total", "expected"),
    [
        # Reference values from scipy.stats.beta.ppf, the textbook Clopper-Pearson formula.
        (16, 21, (0.563024, 0.901156)),
        (7, 9, (0.450358, 0.958977)),
        (19, 20, (0.783894, 0.997439)),
        (1, 1, (0.05, 1.0)),
    ],
)
def test_exact_interval_matches_the_textbook_values(
    hit_count: int, total: int, expected: tuple[float, float]
) -> None:
    assert compute_exact_interval(hit_count, total) == pytest.approx(expected, abs=1e-6)


def test_a_wider_confidence_gives_a_wider_interval() -> None:
    narrow = compute_exact_interval(16, 21, confidence=0.80)
    wide = compute_exact_interval(16, 21, confidence=0.95)

    assert wide[0] < narrow[0] < 16 / 21 < narrow[1] < wide[1]


@pytest.mark.parametrize(("hit_count", "total"), [(0, 0), (3, 2), (-1, 5)])
def test_impossible_counts_are_refused(hit_count: int, total: int) -> None:
    with pytest.raises(ValueError, match="need 0 <= hits <= total"):
        compute_exact_interval(hit_count, total)


def test_exact_interval_works_for_a_large_sample() -> None:
    # math.comb(1200, 600) does not fit a float; the log form must still give the textbook value
    # (scipy.stats.beta.ppf: 0.475861, 0.524139).
    assert compute_exact_interval(600, 1200) == pytest.approx((0.475861, 0.524139), abs=1e-6)


def make_code_words(words, generic_words=()):
    return CodeWords(frozenset(words), frozenset(generic_words))


def test_a_word_in_more_than_a_quarter_of_the_chunks_is_generic():
    # "self" is in 2 of 4 chunks (50%), "fence" in 1 of 4 (25%, not more than the limit).
    chunk_texts = [
        "def strip_code_fence(self): pass",
        "def read_snapshot(self): pass",
        "class Ledger: pass",
        "class Prompt: pass",
    ]

    generic_words = find_generic_words(chunk_texts)

    assert {"self", "pass"} <= generic_words
    assert "fence" not in generic_words
    assert {"strip", "code", "fence", "snapshot", "ledger"} <= collect_words(chunk_texts)


def test_a_word_repeated_in_one_chunk_counts_that_chunk_once():
    chunk_texts = ["fence fence fence fence", "ledger", "prompt", "snapshot"]

    assert "fence" not in find_generic_words(chunk_texts)


def test_no_chunks_give_no_words():
    assert collect_words([]) == frozenset()
    assert find_generic_words([]) == frozenset()


def test_camel_case_and_snake_case_of_one_name_match():
    code_words = make_code_words(collect_words(["def strip_code_fence(text): pass"]))

    assert is_keyword_in_code("stripCodeFence", code_words)
    assert is_keyword_in_code("strip_code_fence", code_words)


def test_a_keyword_with_one_part_missing_from_the_code_is_dropped():
    code_words = make_code_words(["fence", "strip"])

    assert not is_keyword_in_code("fence_remover", code_words)


def test_generic_parts_are_ignored_and_a_keyword_of_only_generic_parts_is_dropped():
    code_words = make_code_words(["get", "text", "fence"], generic_words=["get", "text"])

    assert is_keyword_in_code("get_fence_text", code_words)
    assert not is_keyword_in_code("get_text", code_words)


def test_a_keyword_without_letters_or_digits_is_dropped():
    assert not is_keyword_in_code("--", make_code_words(["fence"]))


def test_a_non_latin_keyword_is_compared_whole():
    # A Hebrew word is one part: it is kept only when the code has that same word.
    hebrew = "\u05de\u05e4\u05ea\u05d7"

    assert is_keyword_in_code(hebrew, make_code_words([hebrew]))
    assert not is_keyword_in_code(hebrew, make_code_words(["fence"]))


def test_kept_keywords_keep_their_order_and_all_can_be_dropped():
    code_words = make_code_words(["ledger", "snapshot", "fence"])

    assert keep_code_keywords(["snapshot", "remover", "Ledger"], code_words) == [
        "snapshot",
        "Ledger",
    ]
    assert keep_code_keywords(["remover", "deleter"], code_words) == []
    assert keep_code_keywords([], code_words) == []
