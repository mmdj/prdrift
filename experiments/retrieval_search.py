"""Ways to rank code chunks for a requirement, and the numbers that score a ranking.

Pure functions with no model and no file access: experiments/code_retrieval.py feeds them cached
vectors and chunk texts, so every search method is compared on the same inputs in seconds.

Search methods (retrieval gate method, lever L5):
- dense: by cosine similarity of the vectors (prdrift.application.embedder.rank_by_similarity);
- BM25: by shared words, with code names split into words (strip_code_fence -> strip, code, fence);
- hybrid: the dense and BM25 rankings fused by Reciprocal Rank Fusion;
- two-step: files first, each scored by its best chunk, then the chunks inside the best files.
Every ranking holds every candidate exactly once, so the place of any chunk is defined.
"""

import math
import re
import statistics
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike

from prdrift.application.embedder import check_same_size, to_unit_rows, to_unit_vector

# Okapi BM25 defaults: K1 limits how much a word repeated in one chunk counts, B how much a long
# chunk is pulled down.
BM25_K1 = 1.5
BM25_B = 0.75
# The constant of Reciprocal Rank Fusion: a chunk gets 1 / (60 + place) from every ranking. 60 is
# the value of the original paper; it keeps one first place from beating two good places.
RRF_CONSTANT = 60
RECALL_CUTOFFS = (5, 10, 20)

# A word is a run of letters or digits; "_" splits words, as in snake_case names.
WORD_PATTERN = re.compile(r"[^\W_]+")
# Inside one word: an all-capital run (HTTP), a capitalised or lower-case run (Fence), or digits.
# Letters outside A-Z (Hebrew, accented) make no match here and keep the whole word.
CAMEL_CASE_PART_PATTERN = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def split_into_words(text: str) -> list[str]:
    """Return the lower-case words of a text, with camelCase and snake_case names split."""
    words: list[str] = []
    for token in WORD_PATTERN.findall(text):
        parts = CAMEL_CASE_PART_PATTERN.findall(token)
        if "".join(parts) != token:
            # Not a pure Latin name (Hebrew, mixed scripts): keep the word whole.
            parts = [token]
        words.extend(part.lower() for part in parts)
    return words


def rank_by_scores(scores: Sequence[float]) -> list[int]:
    """Return the candidate indexes, the highest score first; equal scores keep input order."""
    order = np.argsort(-np.asarray(scores, dtype=np.float64), kind="stable")
    return [int(index) for index in order]


class BM25Index:
    """Scores texts against a query by shared words (Okapi BM25), built once for a pool."""

    def __init__(self, documents: Sequence[str]) -> None:
        self.word_counts = [Counter(split_into_words(document)) for document in documents]
        self.lengths = [sum(counts.values()) for counts in self.word_counts]
        self.average_length = statistics.fmean(self.lengths) if self.lengths else 0.0
        document_frequency: Counter[str] = Counter()
        for counts in self.word_counts:
            document_frequency.update(counts.keys())
        document_count = len(documents)
        # The usual BM25 weight of a word: rare words count more. The +1 keeps it above zero for
        # a word found in most chunks.
        self.word_weights = {
            word: math.log(1 + (document_count - frequency + 0.5) / (frequency + 0.5))
            for word, frequency in document_frequency.items()
        }

    def score(self, query: str) -> list[float]:
        """Return one score per document; 0.0 for a document that shares no word with the query."""
        query_words = set(split_into_words(query))
        scores = []
        for counts, length in zip(self.word_counts, self.lengths, strict=True):
            score = 0.0
            length_factor = 1 - BM25_B + BM25_B * length / max(self.average_length, 1e-9)
            for word in query_words:
                count = counts.get(word, 0)
                if count:
                    score += (
                        self.word_weights[word]
                        * count
                        * (BM25_K1 + 1)
                        / (count + BM25_K1 * length_factor)
                    )
            scores.append(score)
        return scores


def fuse_rankings(rankings: Sequence[Sequence[int]], constant: int = RRF_CONSTANT) -> list[int]:
    """Return one ranking from several by Reciprocal Rank Fusion; ties go to the lower index.

    Every ranking must hold the candidates 0..n-1, each once. A candidate at place p of a ranking gets
    1 / (constant + p) from it; the fused order is by the sum.
    """
    if not rankings:
        raise ValueError("no rankings to fuse")
    candidate_count = len(rankings[0])
    every_candidate = list(range(candidate_count))
    # Each ranking must hold every candidate exactly once: a repeated or missing index would add
    # a candidate that does not exist or drop one that does.
    if any(sorted(ranking) != every_candidate for ranking in rankings):
        raise ValueError("every ranking to fuse must hold each candidate 0..n-1 exactly once")
    fused_scores = [0.0] * candidate_count
    for ranking in rankings:
        for place, candidate in enumerate(ranking, start=1):
            fused_scores[candidate] += 1 / (constant + place)
    return rank_by_scores(fused_scores)


def compute_similarities(query: ArrayLike, candidates: ArrayLike) -> list[float]:
    """Return the cosine similarity of the query to every candidate vector."""
    query_vector = to_unit_vector(query)
    candidate_rows = to_unit_rows(candidates)
    if candidate_rows.size == 0:
        return []
    check_same_size(query_vector.size, candidate_rows.shape[1])
    return [float(value) for value in candidate_rows @ query_vector]


def rank_two_step(
    similarities: Sequence[float], file_of_candidate: Sequence[str], file_count: int
) -> list[int]:
    """Return the chunks of the best files first, then every other chunk; each part by similarity.

    A file scores as its best chunk. Equal file scores keep the order of first appearance, and
    equal chunk similarities keep input order, so the ranking is deterministic.
    """
    if len(similarities) != len(file_of_candidate):
        raise ValueError(
            f"got {len(similarities)} similarities for {len(file_of_candidate)} candidates"
        )
    if file_count < 1:
        raise ValueError(f"file_count must be at least 1, got {file_count}")
    best_score_by_file: dict[str, float] = {}
    for similarity, file_path in zip(similarities, file_of_candidate, strict=True):
        best_score_by_file[file_path] = max(
            similarity, best_score_by_file.get(file_path, -math.inf)
        )
    file_paths = list(best_score_by_file)
    file_order = rank_by_scores([best_score_by_file[path] for path in file_paths])
    top_files = {file_paths[index] for index in file_order[:file_count]}

    chunk_order = rank_by_scores(similarities)
    in_top_files = [index for index in chunk_order if file_of_candidate[index] in top_files]
    elsewhere = [index for index in chunk_order if file_of_candidate[index] not in top_files]
    return in_top_files + elsewhere


@dataclass(frozen=True)
class PlaceSummary:
    """How a list of places (1 = first) scores: recall at each cutoff, MRR, median and worst."""

    recall_at: dict[int, float]
    mrr: float
    median_place: float
    worst_place: int


def summarize_places(
    places: Sequence[int], cutoffs: Sequence[int] = RECALL_CUTOFFS
) -> PlaceSummary:
    """Return the scores of the places where the implementing chunks landed."""
    if not places:
        raise ValueError("no places to summarize")
    if min(places) < 1:
        raise ValueError("a place counts from 1")
    place_count = len(places)
    return PlaceSummary(
        recall_at={
            cutoff: sum(1 for place in places if place <= cutoff) / place_count
            for cutoff in cutoffs
        },
        mrr=sum(1 / place for place in places) / place_count,
        median_place=statistics.median(places),
        worst_place=max(places),
    )
