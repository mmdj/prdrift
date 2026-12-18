"""The numbers that score a ranking of code chunks, and the keyword filter of the search text.

Pure functions with no model and no file access: experiments/code_retrieval.py feeds them the
places of the right chunks and the texts of the code. The keyword filter drops the LLM's code
keywords that name nothing in the searched code (DRIFT-95 Part 2, rules fixed before the run). The rejected search methods (BM25, hybrid, two-step) are in the code
at the git tag retrieval-gate-full.
"""

import math
import re
import statistics
from collections import Counter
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


# A word part found in more than this share of the chunks says nothing about where a requirement
# lives (self, return, text): it is generic. Chosen before any run; 25%, not less, so that a domain
# word of a small codebase is not called generic.
GENERIC_WORD_SHARE = 0.25


@dataclass(frozen=True)
class CodeWords:
    """The words of the code a keyword is compared with, and those too common to mean anything."""

    words: frozenset[str]
    generic_words: frozenset[str]


def collect_words(chunk_texts: Sequence[str]) -> frozenset[str]:
    """Return every word of the chunks."""
    words: set[str] = set()
    for text in chunk_texts:
        words.update(split_into_words(text))
    return frozenset(words)


def find_generic_words(chunk_texts: Sequence[str]) -> frozenset[str]:
    """Return the words found in more than GENERIC_WORD_SHARE of the chunks.

    Counted over a whole codebase, not over a few files: in three chunks every word is in a third
    of them, so a small piece of code would call all its words generic.
    """
    chunk_count_by_word: Counter[str] = Counter()
    for text in chunk_texts:
        # A set: a word repeated in one chunk counts that chunk once.
        chunk_count_by_word.update(set(split_into_words(text)))
    return frozenset(
        word
        for word, chunk_count in chunk_count_by_word.items()
        if chunk_count > GENERIC_WORD_SHARE * len(chunk_texts)
    )


def is_keyword_in_code(keyword: str, code_words: CodeWords) -> bool:
    """Say whether every word part of a keyword that is not generic is a word of the code.

    "stripCodeFence" is in code that has strip_code_fence; "fence_remover" is not in code that has
    "fence" but no "remover"; a keyword of generic parts only ("get_text") is never kept.
    """
    specific_parts = [
        part for part in split_into_words(keyword) if part not in code_words.generic_words
    ]
    if not specific_parts:
        return False
    return all(part in code_words.words for part in specific_parts)


def keep_code_keywords(keywords: Sequence[str], code_words: CodeWords) -> list[str]:
    """Return the keywords that name something in the code, in their order."""
    return [keyword for keyword in keywords if is_keyword_in_code(keyword, code_words)]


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
