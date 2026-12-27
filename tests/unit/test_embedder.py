"""Tests for the vector comparison functions of the embedder port."""

import math

import numpy as np
import pytest

from prdrift.application.embedder import (
    SearchEmbedders,
    VectorSizeError,
    cosine_similarity,
    rank_by_similarity,
)
from tests.fakes import ClosingFakeEmbedder, FakeEmbedder


def test_the_second_embedder_of_a_pair_is_closed_when_closing_the_first_fails():
    passage_embedder = ClosingFakeEmbedder()
    pair = SearchEmbedders(
        query_embedder=ClosingFakeEmbedder(close_error=RuntimeError("connection lost")),
        passage_embedder=passage_embedder,
    )

    with pytest.raises(RuntimeError, match="connection lost"):
        pair.close()
    assert passage_embedder.is_closed


def test_cosine_of_a_vector_with_itself_is_one():
    assert math.isclose(cosine_similarity([0.9, 0.1, 0.0], [0.9, 0.1, 0.0]), 1.0)


def test_cosine_of_perpendicular_vectors_is_zero():
    assert math.isclose(cosine_similarity([1.0, 0.0], [0.0, 1.0]), 0.0, abs_tol=1e-12)


def test_cosine_ignores_the_length_of_a_vector():
    assert math.isclose(cosine_similarity([1.0, 2.0], [10.0, 20.0]), 1.0)


def test_cosine_of_opposite_vectors_is_minus_one():
    assert math.isclose(cosine_similarity([1.0, 2.0], [-1.0, -2.0]), -1.0)


def test_cosine_with_a_zero_vector_is_zero_not_nan():
    similarity = cosine_similarity([0.0, 0.0, 0.0], [1.0, 1.0, 1.0])

    assert similarity == 0.0
    assert not math.isnan(similarity)


def test_cosine_of_two_zero_vectors_is_zero():
    assert cosine_similarity([0.0, 0.0], [0.0, 0.0]) == 0.0


def test_cosine_accepts_numpy_arrays():
    assert math.isclose(cosine_similarity(np.array([3.0, 4.0]), np.array([3.0, 4.0])), 1.0)


def test_cosine_returns_a_plain_float():
    assert type(cosine_similarity([1.0, 0.0], [1.0, 1.0])) is float


def test_cosine_of_vectors_of_different_sizes_names_both_sizes():
    with pytest.raises(VectorSizeError, match="3 and 2"):
        cosine_similarity([1.0, 0.0, 0.0], [1.0, 0.0])


def test_rank_puts_the_most_similar_candidate_first():
    candidates = [
        [0.0, 0.1, 0.9],  # unrelated
        [0.8, 0.2, 0.1],  # close
        [0.7, 0.4, 0.1],  # a little further
    ]

    assert rank_by_similarity([0.9, 0.1, 0.0], candidates) == [1, 2, 0]


def test_rank_puts_a_zero_candidate_after_the_related_ones_without_nan():
    candidates = [[0.0, 0.0, 0.0], [0.8, 0.2, 0.1]]

    assert rank_by_similarity([0.9, 0.1, 0.0], candidates) == [1, 0]


def test_rank_with_a_zero_query_keeps_the_input_order():
    # Every similarity is 0.0, so a stable sort leaves the candidates as they came.
    candidates = [[0.1, 0.2], [0.3, 0.4], [0.5, 0.6]]

    assert rank_by_similarity([0.0, 0.0], candidates) == [0, 1, 2]


def test_rank_keeps_the_input_order_of_equal_candidates():
    candidates = [[1.0, 0.0], [0.0, 1.0], [1.0, 0.0]]

    assert rank_by_similarity([1.0, 0.0], candidates) == [0, 2, 1]


def test_rank_of_no_candidates_is_empty():
    assert rank_by_similarity([1.0, 0.0], []) == []


def test_rank_with_a_candidate_of_another_size_names_both_sizes():
    with pytest.raises(VectorSizeError, match="2 and 3"):
        rank_by_similarity([1.0, 0.0], [[1.0, 0.0, 0.0]])


def test_rank_with_candidates_of_mixed_sizes_names_both_sizes():
    # Vectors of two models mixed in one list: a clear error, not NumPy's "inhomogeneous shape".
    with pytest.raises(VectorSizeError, match="2 and 3"):
        rank_by_similarity([1.0, 0.0], [[1.0, 0.0], [1.0, 0.0, 0.0]])


def test_rank_with_numpy_candidates_of_mixed_sizes_names_both_sizes():
    candidates = [np.array([1.0, 0.0]), np.array([1.0, 0.0, 0.0])]

    with pytest.raises(VectorSizeError, match="2 and 3"):
        rank_by_similarity([1.0, 0.0], candidates)


def test_rank_rejects_a_list_of_vectors_as_the_query():
    with pytest.raises(ValueError, match="expected one vector"):
        rank_by_similarity([[1.0, 0.0], [0.0, 1.0]], [[1.0, 0.0]])


def test_rank_rejects_a_single_vector_as_the_candidates():
    with pytest.raises(ValueError, match="expected a list of vectors"):
        rank_by_similarity([1.0, 0.0], [1.0, 0.0])


def test_cosine_rejects_a_list_of_vectors_instead_of_one():
    # Taking the first row silently would return 0.0 here instead of failing.
    with pytest.raises(ValueError, match="expected one vector"):
        cosine_similarity([[0.0, 1.0], [1.0, 0.0]], [1.0, 0.0])


def test_cosine_rejects_a_single_number():
    with pytest.raises(ValueError, match="expected one vector"):
        cosine_similarity(1.0, [1.0, 0.0])


def test_rank_returns_plain_ints():
    order = rank_by_similarity([1.0, 0.0], [[0.0, 1.0], [1.0, 0.0]])

    assert all(type(index) is int for index in order)


def test_fake_embedder_gives_the_same_vector_for_the_same_text():
    embedder = FakeEmbedder()

    first_run = embedder.embed(["price is capped at 1000"])
    second_run = FakeEmbedder().embed(["price is capped at 1000"])

    assert first_run == second_run


def test_fake_embedder_gives_unit_vectors_of_its_size():
    embedder = FakeEmbedder(vector_size=8)

    vectors = embedder.embed(["one", "two"])

    assert [len(vector) for vector in vectors] == [8, 8]
    assert all(math.isclose(math.hypot(*vector), 1.0) for vector in vectors)


def test_fake_embedder_keeps_what_it_was_asked():
    embedder = FakeEmbedder()

    embedder.embed(["one", "two"])
    embedder.embed([])

    assert embedder.calls == [["one", "two"], []]
