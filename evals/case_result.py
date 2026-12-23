"""The raw result of one eval case, as evals/run_evals.py saves it: one JSON file per case.

It holds what the metrics and the report need, so both can be made again without a model call.
"""

from typing import Literal

from pydantic import BaseModel

from evals.case_format import CaseKind, CodePart, Group, Level
from prdrift.application.accounting import LedgerEntry
from prdrift.domain.models import Category, Requirement, Status

# answered: PRDrift gave an answer, right or wrong. invalid_answer: the model's answer was cut off or
# broke the schema, so everything the case expects counts as wrong. error: the case could not be run
# (provider down, bad case), so it says nothing about quality.
Outcome = Literal["answered", "invalid_answer", "error"]


class PlantedRequirementResult(BaseModel, frozen=True):
    """One requirement the PRD holds, and which extracted requirement has its quote."""

    quote: str
    # The label of the case: the wording allows more than one reading.
    is_ambiguous: bool
    # None: the extraction missed it.
    extracted_req_id: str | None


class ExtractionCaseResult(BaseModel, frozen=True):
    """What the extraction found in the PRD, next to what it should find."""

    prompt_version: str
    planted: list[PlantedRequirementResult]
    extracted: list[Requirement]
    # Extracted requirements whose quote is not in the PRD.
    ungrounded_ids: list[str]


class StatusResult(BaseModel, frozen=True):
    """One requirement of a drift case: the statuses that count as right and the one it got."""

    req_id: str
    text: str
    category: Category
    # The PRD sets a higher target for critical requirements.
    critical: bool
    accepted_statuses: tuple[Status, ...]
    # None after an invalid answer.
    status: Status | None
    reason: str | None = None
    diff_quote: str | None = None
    is_right: bool


class DriftCaseResult(BaseModel, frozen=True):
    """What the check said about the PR, next to what it should say."""

    prompt_version: str
    statuses: list[StatusResult]
    # Side by side for a person to read; only "some or none" is compared.
    expected_undocumented_behaviour: list[str]
    reported_undocumented_behaviour: list[str]
    # None when the product does not judge it: a PR over the size cap is checked one requirement at
    # a time (ADR-0025).
    is_undocumented_behaviour_right: bool | None
    # The model that searched the code; None when the whole diff was checked or the run stopped
    # before the search.
    search_model: str | None = None


class FoundChunkResult(BaseModel, frozen=True):
    """One chunk the search returned: where it is, not its code."""

    path: str
    symbol_name: str | None
    start_line: int
    end_line: int
    similarity: float


class CodePartResult(BaseModel, frozen=True):
    """One labelled code part and its place in the search result, from 1; None when not found."""

    code_part: CodePart
    place: int | None


class RequirementSearchResult(BaseModel, frozen=True):
    """What the search found for one requirement, the nearest chunk first."""

    req_id: str
    text: str
    code_parts: list[CodePartResult]
    found_chunks: list[FoundChunkResult]


class RetrievalCaseResult(BaseModel, frozen=True):
    """The code search of one case, without the check after it."""

    search_model: str
    # How many chunks the search chose from.
    chunk_count: int
    # Requirements of the case without code_parts: they are not searched.
    unlabelled_count: int
    requirements: list[RequirementSearchResult]


class CaseResult(BaseModel, frozen=True):
    """One case of one eval run. Exactly one of the three answers is set, none after an error."""

    case_id: str
    level: Level
    kind: CaseKind
    group: Group
    # None in a --retrieval-only run, which calls no LLM.
    provider: str | None
    model: str | None
    # The id of this case's calls in the ledger.
    run_id: str
    outcome: Outcome
    # Why there is no usable answer; None when the outcome is "answered".
    error: str | None = None
    extraction: ExtractionCaseResult | None = None
    drift: DriftCaseResult | None = None
    retrieval: RetrievalCaseResult | None = None
    # Tokens, cost and time of every call this case made; empty when the answer was cached.
    ledger_entries: list[LedgerEntry]
