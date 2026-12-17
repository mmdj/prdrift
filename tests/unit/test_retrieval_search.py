"""Tests for the search methods and place scores of the retrieval gate experiments."""

import pytest

from experiments.retrieval_search import (
    compute_exact_interval,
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
