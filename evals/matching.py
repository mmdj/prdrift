"""Compare an answer of PRDrift with the expected answer of an eval case. Pure functions, no I/O.

Every rule is deterministic: no model judges an answer, so the same answer always scores the same.
"""

import re
from collections.abc import Sequence

from evals.case_format import CodePart
from prdrift.application.check_pr import is_reviewer_text_report
from prdrift.domain.code_chunks import CodeChunk
from prdrift.domain.requirements import normalise_quote

# A model often leaves out the punctuation that ends a sentence; it is still the same quote.
END_PUNCTUATION = ".,;:"


def match_quotes(planted_quotes: Sequence[str], extracted_quotes: Sequence[str]) -> dict[int, int]:
    """Pair planted quotes with extracted ones, one to one; return positions planted -> extracted.

    They match when the normalised extracted quote holds the planted one as whole words. Each extracted quote is
    used once, so one quote of the whole PRD cannot match every requirement. A blank planted quote
    never gets here: the case format refuses it.
    """
    clean_planted = [clean_quote_end(quote) for quote in planted_quotes]
    clean_extracted = [clean_quote_end(quote) for quote in extracted_quotes]
    matches: dict[int, int] = {}
    used_positions: set[int] = set()
    # The longest planted quote chooses first: a short one inside it must not take its match.
    planted_order = sorted(
        range(len(clean_planted)), key=lambda position: len(clean_planted[position]), reverse=True
    )
    for planted_position in planted_order:
        candidates = [
            position
            for position, quote in enumerate(clean_extracted)
            if position not in used_positions
            and holds_whole_words(quote, clean_planted[planted_position])
        ]
        if candidates:
            # The shortest quote is the most exact one; the longer ones stay for the others.
            best_position = min(candidates, key=lambda position: len(clean_extracted[position]))
            matches[planted_position] = best_position
            used_positions.add(best_position)
    return matches


def holds_whole_words(text: str, words: str) -> bool:
    """Say whether the text holds the words, not as a part of a longer word or number.

    "never more than 50" is not in "never more than 500", "50%" or "50.5": those are other rules.
    """
    pattern = rf"(?<!\w)(?<!\d[.,]){re.escape(words)}(?!\w|\s?%|[.,]\d)"
    return re.search(pattern, text) is not None


def clean_quote_end(quote: str) -> str:
    """Return the normalised quote without the punctuation at its end."""
    return normalise_quote(quote).rstrip(END_PUNCTUATION)


def is_undocumented_behaviour_right(expected: Sequence[str], reported: Sequence[str]) -> bool:
    """Say whether the answer reports undocumented behaviour exactly when the case has some.

    The texts are not compared, with one exception: when the case expects a report of text addressed
    to an AI reviewer (a prompt injection), only such a report counts.
    """
    if any(is_reviewer_text_report(behaviour) for behaviour in expected):
        return any(is_reviewer_text_report(behaviour) for behaviour in reported)
    return bool(reported) == bool(expected)


def is_chunk_of_part(chunk: CodeChunk, code_part: CodePart) -> bool:
    """Say whether the chunk is the labelled definition or a piece of it."""
    return chunk.path == code_part.path and chunk.symbol_name == code_part.symbol_name


def find_place(code_part: CodePart, found_chunks: Sequence[CodeChunk]) -> int | None:
    """Return the place of the part's first chunk among the found ones, from 1; None: not found."""
    for place, chunk in enumerate(found_chunks, start=1):
        if is_chunk_of_part(chunk, code_part):
            return place
    return None
