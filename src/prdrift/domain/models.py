"""Domain models for PRDrift. Pure data: no I/O, no SDK imports."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# Kinds of original documents a snapshot can be made from.
SourceKind = Literal["docx", "markdown"]

# Allowed requirement categories; any other string fails validation.
Category = Literal["functional", "limit", "ui", "data", "security", "other"]

# Allowed results of checking one requirement against one PR (PRD F-08).
# DONE: implemented. CONTRADICTED: the code does the opposite. MISSING: belongs to this PR but not
# done. NOT_IN_THIS_PR: the PR does not touch it. NEEDS_DECISION: unclear, a human must decide.
Status = Literal["DONE", "CONTRADICTED", "MISSING", "NOT_IN_THIS_PR", "NEEDS_DECISION"]

# "REQ-" plus three or more digits: the counter never reuses a number, so a long-lived document
# goes past REQ-999 (ADR-0014). [0-9], not \d: \d also accepts digits of other scripts (Arabic-
# Indic digits, for example), and the database CHECK (adapters/storage/postgres.py) refuses them.
REQ_ID_PATTERN = r"^REQ-[0-9]{3,}$"
# A sha256 hex digest: exactly 64 characters 0-9 and a-f.
QUOTE_KEY_PATTERN = r"^[0-9a-f]{64}$"


class ExtractedRequirement(BaseModel):
    """One requirement exactly as the model returns it: no ID, the code assigns IDs (ADR-0014)."""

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


class Requirement(ExtractedRequirement):
    """One requirement extracted from the source PRD, with the fields our code adds.

    Only ExtractedRequirement is sent to the model, so the model never sees these fields.
    """

    # Display ID like "REQ-001" or "REQ-1000" (REQ_ID_PATTERN), assigned by domain/requirements.py.
    req_id: str = Field(pattern=REQ_ID_PATTERN)
    # sha256 of the normalised quote: the same requirement in another run has the same key.
    quote_key: str = Field(pattern=QUOTE_KEY_PATTERN)
    # Snapshot anchor of the quote; None when no snapshot line contains it.
    anchor_id: str | None = None


class ExtractionResult(BaseModel):
    """The model's whole answer for one extraction call."""

    requirements: list[ExtractedRequirement]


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


class DocumentCheckResult(BaseModel):
    """The check of a PR against one source PRD: one section of the PR comment."""

    # Path of the PRD in the repository, from .prdrift.yml.
    document_name: str
    check_result: CheckResult


class CodeChange(BaseModel):
    """What a branch changed since it left the base branch: the "Files changed" view of a PR."""

    model_config = ConfigDict(frozen=True)

    # Branch names as the user gave them, e.g. "main" and "feature/discount".
    base_ref: str
    head_ref: str
    # The commit where the head branch started from the base branch.
    merge_base_sha: str
    head_sha: str
    # A tuple, not a list, for the same reason as in Snapshot: frozen=True does not freeze a list.
    changed_files: tuple[str, ...]
    # Unified diff from the merge base to the head. Untrusted input (rule 4): it is data for the
    # model, never instructions.
    diff: str


class Anchor(BaseModel):
    """The address of one snapshot block in the original document."""

    model_config = ConfigDict(frozen=True)

    # Stable ID like "p-0005": "p-" plus the paragraph index with four digits.
    anchor_id: str
    # Position of the paragraph among all paragraphs of the document body (table cells included),
    # counted from 0. A table row points to the first paragraph of its first cell.
    paragraph_index: int
    # Headings above this block, from the top level down; a heading includes itself.
    heading_path: tuple[str, ...]
    # Line number of the block in the snapshot Markdown, counted from 1.
    snapshot_line: int


class DocComment(BaseModel):
    """One reviewer comment from the original document."""

    model_config = ConfigDict(frozen=True)

    comment_id: str
    author: str
    text: str
    # Anchor of the paragraph where the comment starts; None if that paragraph is not in the snapshot.
    anchor_id: str | None = None


class Snapshot(BaseModel):
    """Canonical Markdown copy of a source document (AP-12). Never edited, only rebuilt."""

    model_config = ConfigDict(frozen=True)

    source_kind: SourceKind
    # File name of the original, for people reading reports.
    source_name: str
    # sha256 of the original file bytes: "must the file be converted again?"
    source_hash: str
    # sha256 of the Markdown text: "must requirements be extracted again?"
    content_hash: str
    markdown: str
    # Tuples, not lists: frozen=True only blocks assigning a field, a list could still be changed.
    anchors: tuple[Anchor, ...]
    comments: tuple[DocComment, ...]
