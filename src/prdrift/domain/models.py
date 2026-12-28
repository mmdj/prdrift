"""Domain models for PRDrift. Pure data: no I/O, no SDK imports."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Kinds of original documents a snapshot can be made from. "jira" is the "Done when" section of a
# Jira card: requirements from it are AI-extracted from task text, not written as a PRD (F-05).
SourceKind = Literal["docx", "markdown", "jira"]

# Allowed requirement categories; any other string fails validation.
Category = Literal["functional", "limit", "ui", "data", "security", "other"]

# Allowed results of checking one requirement against one PR (PRD F-08).
# DONE: implemented. CONTRADICTED: the code does the opposite. MISSING: the check did not find it
# implemented in this PR. NOT_IN_THIS_PR: a person decided it is not this PR's job; only a person
# sets it, a model answer NOT_IN_THIS_PR becomes MISSING (ADR-0024). NOT_VERIFIED: not found in
# the files the check read, and it may sit in a file it left out; only the code sets it
# (domain/unread_files.py, ADR-0015). NEEDS_DECISION: unclear, a human must decide.
Status = Literal[
    "DONE", "CONTRADICTED", "MISSING", "NOT_IN_THIS_PR", "NOT_VERIFIED", "NEEDS_DECISION"
]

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

    @field_validator("phase")
    @classmethod
    def raise_phase_to_first(cls, phase: int) -> int:
        """Return the phase, or 1 for a smaller number: a PRD may call its first phase "Phase 0".

        Not refused: one odd number would throw away the whole answer, which is already paid for.
        """
        return max(phase, 1)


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


# What a person decided about one requirement (ADR-0018): checked, or never checked.
Decision = Literal["accepted", "not_a_requirement"]


class RequirementDecision(BaseModel):
    """A decision on one requirement exactly as the person saw it (ADR-0018)."""

    requirement: Requirement
    decision: Decision
    # Why it is not a requirement ("a goal, not a rule"); optional, for the person who asks later.
    reason: str | None = None


class RewordedRequirement(BaseModel):
    """The same quote read another way: the accepted content before, the new reading after."""

    before: Requirement
    after: Requirement


class RequirementReview(BaseModel):
    """The requirements of the newest version, sorted by the decisions made so far (ADR-0018).

    A requirement a person accepted stays in force while its quote is in the PRD: a new reading of
    the same quote, or an extraction that drops it, changes nothing that is checked.
    """

    # Accepted with this exact content: checked.
    accepted: list[Requirement]
    # Never decided: their quote has no decision yet. The only ones that wait.
    new: list[Requirement]
    # The model reads an accepted quote differently now. The accepted content stays checked; the
    # new reading is only shown, and a person may accept it instead.
    new_readings: list[RewordedRequirement] = Field(default_factory=list)
    # Accepted earlier, no longer extracted, but the quote is still in the PRD: the model lost them.
    # They stay checked with the accepted content.
    lost: list[Requirement] = Field(default_factory=list)
    # Marked "not a requirement": never checked, never asked again while the quote stays.
    not_a_requirement: list[Requirement] = Field(default_factory=list)
    # The model gave a quote that is not in the PRD, so nothing proves the requirement: never
    # checked and cannot be accepted, also when a person accepted it before.
    ungrounded: list[Requirement] = Field(default_factory=list)
    # The ids of the newest version in document order, so the check and its table follow the PRD.
    document_order: list[str] = Field(default_factory=list)

    @property
    def waiting(self) -> list[Requirement]:
        """Return the requirements that wait for a decision."""
        return self.new

    @property
    def checked(self) -> list[Requirement]:
        """Return what a PR check is sent: the requirements in force in document order, then lost.

        Lost requirements have no place in the newest version, so they come last.
        """
        in_force = self.accepted + [reading.before for reading in self.new_readings]
        position = {req_id: index for index, req_id in enumerate(self.document_order)}
        # sorted() keeps the order of ids it does not know, after the known ones.
        in_force = sorted(
            in_force, key=lambda requirement: position.get(requirement.req_id, len(position))
        )
        return in_force + self.lost

    @property
    def has_questions(self) -> bool:
        """Say whether a person has anything to decide or to look at.

        Ungrounded requirements are not counted: they are shown in a part of their own.
        """
        return bool(self.new or self.new_readings or self.lost)


class DocumentCheckResult(BaseModel):
    """The check of a PR against one source PRD: one section of the PR comment."""

    # The name from .prdrift.yml (a registered name, or the path of a prd: file), or "jira:{key}"
    # for the Jira card the PR's branch links to.
    document_name: str
    # None when no requirement of the document is accepted yet: then it is not checked.
    check_result: CheckResult | None
    # The newest version the requirements come from; None when the store keeps no decisions.
    version_number: int | None = None
    # The decisions on that version; None when the store keeps no decisions.
    review: RequirementReview | None = None
    # False with file storage, which keeps no decisions: the check used every requirement whose
    # quote is in the PRD.
    is_approval_kept: bool = True
    # Not checked, because their quote is not in the PRD; filled with both kinds of storage.
    ungrounded: list[Requirement] = Field(default_factory=list)
    # The Jira key when the document is the PR's card ("jira:DRIFT-41"); None for a PRD.
    task_key: str | None = None
    # True when the PR was over the size cap and each requirement was checked on its own on the
    # code the search found for it (ADR-0025): then undocumented behaviour is not judged.
    is_checked_on_retrieved_code: bool = False


class PullRequestRefs(BaseModel):
    """The branches and the head commit of a PR, without its diff."""

    model_config = ConfigDict(frozen=True)

    base_ref: str
    head_ref: str
    head_sha: str


class CodeChange(BaseModel):
    """What a branch changed since it left the base branch: the "Files changed" view of a PR."""

    model_config = ConfigDict(frozen=True)

    # Branch names as the user gave them, e.g. "main" and "feature/discount".
    base_ref: str
    head_ref: str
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


class SnapshotSection(BaseModel):
    """One piece of a snapshot cut at its headings: the headings above it and the text under them."""

    model_config = ConfigDict(frozen=True)

    # The anchor of the section's first line in the snapshot.
    anchor_id: str
    # 1, or 2, 3 ... for the next pieces of one very long line, which all share its anchor.
    part_number: int = 1
    text: str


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
