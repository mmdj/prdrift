"""Quality gate: check that every quote really exists in the source text. Pure, no I/O."""

from prdrift.domain.models import Requirement


def normalize(text: str) -> str:
    """Collapse every run of spaces, tabs and newlines into one space."""
    # split() with no argument cuts on any whitespace and drops empty pieces.
    words = text.split()
    return " ".join(words)


def quote_found(quote: str, source: str) -> bool:
    """True if the quote appears verbatim in the source (whitespace-insensitive, case-sensitive)."""
    clean_quote = normalize(quote)
    # An empty string is "in" any text, so an empty quote must fail explicitly.
    if clean_quote == "":
        return False
    return clean_quote in normalize(source)


def ungrounded(requirements: list[Requirement], source: str) -> list[str]:
    """Return the ids of requirements whose quote is not found in the source."""
    bad_ids = []
    for req in requirements:
        if not quote_found(req.quote, source):
            bad_ids.append(req.req_id)
    return bad_ids
