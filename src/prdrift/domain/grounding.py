"""Grounding check: every quote from the model must exist word for word in the source text.

Pure functions, no I/O. This is the cheap, deterministic check that catches invented quotes.
"""

from prdrift.domain.models import Requirement


def collapse_whitespace(text: str) -> str:
    """Replace every run of spaces, tabs and newlines with one space."""
    # split() with no argument cuts on any whitespace and drops empty pieces.
    return " ".join(text.split())


def is_quote_in_source(quote: str, source_text: str) -> bool:
    """Return True if the quote appears in the source text.

    Whitespace and letter case differences are ignored; any other change of a letter is not.
    """
    # Models often lower the first letter of a quote ("The discount" → "the discount"); that is not
    # an invented quote. casefold() is lower() that also works for every language.
    clean_quote = collapse_whitespace(quote).casefold()
    # An empty string is "in" any text, so an empty quote must fail explicitly.
    if not clean_quote:
        return False
    return clean_quote in collapse_whitespace(source_text).casefold()


def find_ungrounded_ids(requirements: list[Requirement], source_text: str) -> list[str]:
    """Return the ids of requirements whose quote is not found in the source text."""
    return [
        requirement.req_id
        for requirement in requirements
        if not is_quote_in_source(requirement.quote, source_text)
    ]
