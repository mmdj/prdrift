"""Domain models for PRDrift. Pure data: no I/O, no SDK imports."""

from typing import Literal

from pydantic import BaseModel, Field

# Allowed requirement categories; any other string fails validation.
Category = Literal["functional", "limit", "ui", "data", "security", "other"]

# Allowed results of checking one requirement against one PR (PRD F-08).
# DONE: implemented. CONTRADICTED: the code does the opposite. MISSING: belongs to this PR but not
# done. NOT_IN_THIS_PR: the PR does not touch it. NEEDS_DECISION: unclear, a human must decide.
Status = Literal["DONE", "CONTRADICTED", "MISSING", "NOT_IN_THIS_PR", "NEEDS_DECISION"]

REQ_ID_PATTERN = r"^REQ-\d{3}$"


class Requirement(BaseModel):
    """One requirement extracted from the source PRD."""

    # Stable ID like "REQ-001": "REQ-" plus exactly three digits.
    req_id: str = Field(pattern=REQ_ID_PATTERN)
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


class RequirementStatus(BaseModel):
    """The result of checking one requirement against one PR diff."""

    req_id: str = Field(pattern=REQ_ID_PATTERN)
    status: Status
    # Why the model chose this status, in plain words.
    reason: str
    # Verbatim diff line(s) that prove the status; None when there is no code to quote.
    diff_quote: str | None = None


class CheckResult(BaseModel):
    """The model's whole answer for one PR check."""

    statuses: list[RequirementStatus]
    # Behaviour in the diff that no requirement describes; an empty list means none.
    undocumented_behaviour: list[str]
