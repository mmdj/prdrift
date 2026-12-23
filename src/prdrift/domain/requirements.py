"""Requirement IDs and identity (ADR-0014): the code numbers requirements, the quote identifies them.

Pure functions, no I/O. normalise_quote() is the one rule for "the same text": the quote key and the
grounding check (domain/grounding.py) both use it, so they can never disagree.
"""

import hashlib
import json
import logging
import re
import unicodedata
from typing import Any

from prdrift.domain.models import ExtractedRequirement, Requirement

logger = logging.getLogger(__name__)

# Signs of typography that no Unicode category describes. \N{...} names each character, because
# several of them look the same on screen.
SPECIAL_TYPOGRAPHY = {
    "\N{DOUBLE LOW-9 QUOTATION MARK}": '"',
    "\N{SINGLE LOW-9 QUOTATION MARK}": "'",
    # Hebrew writes them inside abbreviations; most keyboards give a plain quote instead.
    "\N{HEBREW PUNCTUATION GERSHAYIM}": '"',
    "\N{HEBREW PUNCTUATION GERESH}": "'",
    "\N{MINUS SIGN}": "-",
    "\N{HORIZONTAL ELLIPSIS}": "...",
    # Russian texts write the same word with or without the two dots over this letter.
    "\N{CYRILLIC SMALL LETTER IO}": "\N{CYRILLIC SMALL LETTER IE}",
}
# The last character of the first Unicode plane: it holds the signs of all modern languages.
LAST_CHARACTER_TO_FOLD = 0xFFFF


def make_typography_folding() -> dict[int, str]:
    """Return the table for str.translate() that turns typography into plain characters.

    Word, web pages and models write the same sign in many ways. The Unicode category says which
    signs are the same: every dash becomes "-", every opening or closing quotation mark a plain
    one, and invisible signs (text direction, soft hyphen, zero-width space) are removed. Digits
    and other punctuation are not in the table: "50" and "500", ">" and ">=" are different rules.
    """
    folding = {}
    for code in range(LAST_CHARACTER_TO_FOLD + 1):
        character = chr(code)
        category = unicodedata.category(character)
        if category == "Pd":  # punctuation, dash
            folding[code] = "-"
        elif category in ("Pi", "Pf"):  # punctuation, initial or final quote
            folding[code] = "'" if "SINGLE" in unicodedata.name(character) else '"'
        elif category == "Cf":  # invisible format character
            folding[code] = ""
    return folding | str.maketrans(SPECIAL_TYPOGRAPHY)


TYPOGRAPHY_FOLDING = make_typography_folding()

# One pair of Markdown emphasis or code marks: **text**, __text__, *text*, _text_ or `text`.
# \1 makes the closing mark the same as the opening one. As in Markdown itself, the opening mark
# stands before a non-space and the closing mark after one, so "price * 2" keeps its star. Neither
# mark may touch a letter or digit outside the pair, so max_discount_rate and 2*x keep theirs.
# The marked text is at most MAX_MARKED_TEXT_LENGTH characters: without a limit, every mark that has
# no pair (field names like _id) would make the search read the whole rest of the document, and a
# long technical PRD would take seconds instead of milliseconds.
MAX_MARKED_TEXT_LENGTH = 300
MARKDOWN_MARK_PAIR = re.compile(
    rf"(?<!\w)(\*\*|__|\*|_|`)(?=\S)(.{{1,{MAX_MARKED_TEXT_LENGTH}}}?)(?<=\S)\1(?!\w)"
)


# neutralise_closing_tag() in application/prompt_loader.py writes "<\/diff>" into the prompt in
# place of "</diff>". A quote the model copied from the prompt must still match the original text.
NEUTRALISED_TAG_START = re.compile(r"<(\s*)\\/")


def collapse_whitespace(text: str) -> str:
    """Replace every run of spaces, tabs and newlines with one space."""
    # split() with no argument cuts on any whitespace and drops empty pieces.
    return " ".join(text.split())


def remove_markdown_marks(text: str) -> str:
    """Remove paired Markdown emphasis and code marks; single "*" and "_" stay."""
    # Nested marks such as ***text*** need a second pass: one pass removes only the outer pair.
    # The loop ends because every removal makes the text shorter.
    while True:
        text, removed_count = MARKDOWN_MARK_PAIR.subn(r"\2", text)
        if removed_count == 0:
            return text


def normalise_quote(quote: str) -> str:
    """Return the quote in one standard form, so cosmetic edits do not change it.

    Folds letter case, typography (make_typography_folding()), neutralised closing tags
    ("<\\/diff>" back to "</diff>"), whitespace and paired Markdown marks. Digits and other
    punctuation stay: "-5%" and "5%" must remain different texts.
    """
    # casefold() is lower() that also works for every language. It runs before the folding table,
    # so a capital yo becomes a small one first and then folds too.
    text = quote.casefold().translate(TYPOGRAPHY_FOLDING)
    # Whitespace comes after the table: a removed invisible sign may leave two spaces.
    text = collapse_whitespace(NEUTRALISED_TAG_START.sub(r"<\1/", text))
    return remove_markdown_marks(text)


def make_quote_key(quote: str) -> str:
    """Return the identity of a quote: the sha256 hex of its normalised text."""
    return hashlib.sha256(normalise_quote(quote).encode("utf-8")).hexdigest()


def assign_requirement_ids(extracted: list[ExtractedRequirement]) -> list[Requirement]:
    """Number requirements REQ-001, REQ-002, ... in the given (document) order and add quote keys."""
    requirements = []
    first_id_by_key: dict[str, str] = {}
    for number, extracted_requirement in enumerate(extracted, start=1):
        req_id = format_requirement_id(number)
        quote_key = make_quote_key(extracted_requirement.quote)
        if quote_key in first_id_by_key:
            # One sentence can hold two obligations (prompt rule 2), so both stay: merging them
            # would lose one. Their identity across versions is not unique, so warn.
            logger.warning(
                "%s has the same quote as %s; matching them across versions is ambiguous",
                req_id,
                first_id_by_key[quote_key],
            )
        else:
            first_id_by_key[quote_key] = req_id
        requirements.append(
            Requirement(**extracted_requirement.model_dump(), req_id=req_id, quote_key=quote_key)
        )
    return requirements


def validate_stored_requirement(stored_item: dict[str, Any]) -> Requirement:
    """Validate one requirement read from a JSON file; its quote_key is always computed again.

    The key comes from the quote alone, so computing it is free and needs no LLM call. Files from
    prompts v1-v4 have no quote_key, and a file saved before normalise_quote() changed holds an
    old one; both get the current key, and old results stay usable without a new extraction.
    """
    quote = stored_item.get("quote")
    # A missing quote or a quote that is not text (null in the file) must fail in the validation
    # below with a clear message, not here with an AttributeError.
    quote_key = make_quote_key(quote) if isinstance(quote, str) else ""
    return Requirement.model_validate({**stored_item, "quote_key": quote_key})


def format_requirement_id(number: int) -> str:
    """Return the display id of a number: 7 → "REQ-007", 1000 → "REQ-1000"."""
    return f"REQ-{number:03d}"


def read_requirement_number(req_id: str) -> int:
    """Return the number of a display id: "REQ-007" → 7."""
    return int(req_id.removeprefix("REQ-"))


def find_unused_id(candidates: list[Requirement], used_ids: set[str]) -> str | None:
    """Return the id of the first candidate whose id no new requirement has taken, or None."""
    for candidate in candidates:
        if candidate.req_id not in used_ids:
            return candidate.req_id
    return None


def carry_over_requirement_ids(
    previous_requirements: list[Requirement],
    new_requirements: list[Requirement],
    next_number: int,
) -> tuple[list[Requirement], int]:
    """Give new requirements the ids they had before, by quote_key (ADR-0014, point 4).

    A requirement whose quote_key is in the previous list keeps that requirement's id; any other
    requirement gets the next free number, in document order. Returns the renumbered requirements
    and the next free number after them. next_number must be above every number ever given in the
    document: then a removed requirement's number is never given again.

    One sentence can hold two requirements. Those with an unchanged text take their own ids first,
    so an id does not move to the other rule when the model drops one of them. The rest are new
    readings and take the ids that are left, in the order of the previous list. An id may be in the
    list more than once, with every reading of it that is known; it is given once.
    """
    previous_by_key: dict[str, list[Requirement]] = {}
    for previous in previous_requirements:
        previous_by_key.setdefault(previous.quote_key, []).append(previous)

    used_ids: set[str] = set()
    id_by_position: dict[int, str] = {}
    for position, requirement in enumerate(new_requirements):
        same_text = [
            previous
            for previous in previous_by_key.get(requirement.quote_key, [])
            if previous.text == requirement.text
        ]
        req_id = find_unused_id(same_text, used_ids)
        if req_id is not None:
            id_by_position[position] = req_id
            used_ids.add(req_id)

    renumbered = []
    for position, requirement in enumerate(new_requirements):
        req_id = id_by_position.get(position)
        if req_id is None:
            same_quote = previous_by_key.get(requirement.quote_key, [])
            req_id = find_unused_id(same_quote, used_ids)
        if req_id is None:
            req_id = format_requirement_id(next_number)
            next_number += 1
        used_ids.add(req_id)
        renumbered.append(requirement.model_copy(update={"req_id": req_id}))
    return renumbered, next_number


def make_content_hash(requirement: Requirement) -> str:
    """Return the sha256 of what a check is sent of one requirement: a decision follows it.

    The id and the anchor are left out: the id is a display number (ADR-0014), and the anchor is
    computed again on every run. Everything else counts, because another text, category or flag
    can change a check (ADR-0018).
    """
    content = requirement.model_dump(mode="json", exclude={"anchor_id", "req_id"})
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode("utf-8")).hexdigest()
