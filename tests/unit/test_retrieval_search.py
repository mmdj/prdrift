"""Tests for the search methods and place scores of the retrieval gate experiments."""

import pytest

from experiments.retrieval_search import (
    BM25Index,
    compute_similarities,
    fuse_rankings,
    rank_by_scores,
    rank_two_step,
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


def test_equal_scores_keep_input_order() -> None:
    assert rank_by_scores([0.5, 0.9, 0.5, 0.9]) == [1, 3, 0, 2]


def test_bm25_prefers_the_document_with_the_rare_shared_word() -> None:
    index = BM25Index(["def parse_config(): pass", "def strip_code_fence(): pass", "x = 1"])

    scores = index.score("strip the fence")

    assert rank_by_scores(scores)[0] == 1
    assert scores[2] == 0.0


def test_bm25_with_no_shared_word_scores_zero_and_keeps_pool_order() -> None:
    index = BM25Index(["def alpha(): pass", "def beta(): pass"])

    scores = index.score("\u05de\u05e4\u05ea\u05d7 \u05e9\u05dc \u05db\u05e8\u05d8\u05d9\u05e1")

    assert scores == [0.0, 0.0]
    assert rank_by_scores(scores) == [0, 1]


def test_bm25_on_an_empty_pool_scores_nothing() -> None:
    assert BM25Index([]).score("anything") == []


def test_fusion_sums_reciprocal_places() -> None:
    # Candidate 0 is 2nd and 1st (1/62 + 1/61); candidate 1 is 1st and 3rd (1/61 + 1/63).
    assert fuse_rankings([[1, 0, 2], [0, 2, 1]]) == [0, 1, 2]


def test_fusion_ties_go_to_the_lower_index_every_time() -> None:
    # Candidates 0 and 1 swap places: equal sums.
    first = fuse_rankings([[0, 1], [1, 0]])
    second = fuse_rankings([[1, 0], [0, 1]])

    assert first == second == [0, 1]


@pytest.mark.parametrize(
    "rankings",
    [
        [[0, 1], [0, 2]],
        [[0, 0, 1], [0, 1, 2]],
        [[0, 1, 2], [0, 1]],
    ],
)
def test_fusion_refuses_rankings_that_are_not_the_same_candidates_once(
    rankings: list[list[int]],
) -> None:
    with pytest.raises(ValueError, match="exactly once"):
        fuse_rankings(rankings)


def test_fusion_needs_a_ranking() -> None:
    with pytest.raises(ValueError, match="no rankings"):
        fuse_rankings([])


def test_similarities_are_cosines() -> None:
    assert compute_similarities([1.0, 0.0], [[2.0, 0.0], [0.0, 3.0], [-1.0, 0.0]]) == [
        1.0,
        0.0,
        -1.0,
    ]


def test_two_step_puts_the_chunks_of_the_best_files_first() -> None:
    similarities = [0.9, 0.1, 0.8, 0.7, 0.2]
    files = ["a.py", "a.py", "b.py", "c.py", "c.py"]

    # Best file is a.py (0.9), then b.py (0.8); its weak chunk 1 still comes before c.py.
    assert rank_two_step(similarities, files, file_count=2) == [0, 2, 1, 3, 4]


def test_two_step_handles_a_file_with_one_chunk() -> None:
    similarities = [0.3, 0.95, 0.2]
    files = ["big.py", "single.py", "big.py"]

    assert rank_two_step(similarities, files, file_count=1) == [1, 0, 2]


def test_two_step_with_more_files_than_exist_is_the_dense_order() -> None:
    similarities = [0.3, 0.95, 0.2]

    assert rank_two_step(similarities, ["a", "b", "a"], file_count=10) == [1, 0, 2]


def test_two_step_refuses_bad_input() -> None:
    with pytest.raises(ValueError, match="2 similarities for 1 candidates"):
        rank_two_step([0.1, 0.2], ["a.py"], file_count=1)
    with pytest.raises(ValueError, match="at least 1"):
        rank_two_step([0.1], ["a.py"], file_count=0)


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
