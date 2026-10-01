"""Domain models for PRDrift. Pure data: no I/O, no SDK imports."""

from typing import Literal

from pydantic import BaseModel, Field

# Allowed requirement categories; any other string fails validation.
Category = Literal["functional", "limit", "ui", "data", "security", "other"]


class Requirement(BaseModel):
    """One requirement extracted from the source PRD."""

    # Stable ID like "REQ-001": "REQ-" plus exactly three digits.
    req_id: str = Field(pattern=r"^REQ-\d{3}$")
    # One atomic, testable statement in plain English.
    text: str
    # Verbatim text from the source PRD (checked by domain/grounding.py).
    quote: str
    category: Category
    # True if missing this requirement is a serious problem.
    critical: bool = False
    # True if the PRD wording allows more than one reading.
    ambiguous: bool = False
    # Why it is ambiguous; None when ambiguous is False.
    ambiguity_reason: str | None = None
    # Delivery phase; 1 = first release.
    phase: int = 1


class ExtractionResult(BaseModel):
    """The model's whole answer for one extraction call."""

    requirements: list[Requirement]
