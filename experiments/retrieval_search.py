"""The numbers that score a ranking of code chunks, and a splitter of code names into words.

Pure functions with no model and no file access: experiments/code_retrieval.py feeds them the
places of the right chunks. The rejected search methods (BM25, hybrid, two-step) are in the code
at the git tag retrieval-gate-full.
"""

import math
import re
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass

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


@dataclass(frozen=True)
class PlaceSummary:
    """How a list of places (1 = first) scores: recall at each cutoff, MRR, median and worst."""

    recall_at: dict[int, float]
    mrr: float
    median_place: float
    worst_place: int


INTERVAL_CONFIDENCE = 0.90
# Halving the search range this many times leaves a gap far below the two printed digits.
INTERVAL_SEARCH_STEPS = 60


def count_at_most(hit_count: int, total: int, share: float) -> float:
    """Return the chance of at most hit_count hits in total tries when each try hits with share.

    Each term is summed as exp(log of the term): math.comb of a large total is too big for a
    float (1200 tries overflow), while its logarithm, from math.lgamma, is not.
    """
    if share <= 0.0:
        return 1.0
    if share >= 1.0:
        return 1.0 if hit_count >= total else 0.0
    log_share = math.log(share)
    log_rest = math.log1p(-share)
    log_total_factorial = math.lgamma(total + 1)
    return sum(
        math.exp(
            log_total_factorial
            - math.lgamma(hits + 1)
            - math.lgamma(total - hits + 1)
            + hits * log_share
            + (total - hits) * log_rest
        )
        for hits in range(hit_count + 1)
    )


def find_share_by_halving(is_below: Callable[[float], bool]) -> float:
    """Return the share where is_below turns from True to False, searched in [0, 1] by halving."""
    low, high = 0.0, 1.0
    for _ in range(INTERVAL_SEARCH_STEPS):
        middle = (low + high) / 2
        if is_below(middle):
            low = middle
        else:
            high = middle
    return low


def compute_exact_interval(
    hit_count: int, total: int, confidence: float = INTERVAL_CONFIDENCE
) -> tuple[float, float]:
    """Return the exact (Clopper-Pearson) interval of a share: hit_count hits out of total.

    Unlike a bootstrap, it stays honest at 100%: 20 hits of 20 give about 0.86-1.00 at 90%,
    because 20 tries cannot rule out a true share of 0.86. Each end cuts off (1 - confidence) / 2.
    """
    if total < 1 or not 0 <= hit_count <= total:
        raise ValueError(f"need 0 <= hits <= total and total >= 1, got {hit_count} of {total}")
    tail = (1 - confidence) / 2
    lower = 0.0
    if hit_count > 0:
        # Below the lower end, this many hits or more would be rarer than the tail.
        lower = find_share_by_halving(
            lambda share: 1 - count_at_most(hit_count - 1, total, share) < tail
        )
    upper = 1.0
    if hit_count < total:
        # Above the upper end, this many hits or fewer would be rarer than the tail.
        upper = find_share_by_halving(lambda share: count_at_most(hit_count, total, share) > tail)
    return lower, upper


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
