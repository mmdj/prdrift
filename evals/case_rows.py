"""One table row per eval case: what it was run with, what it cost and how much of it is right.

evals/run_evals.py saves the rows of a run as a CSV next to its report, and
experiments/eval_summary.py adds up the rows of many runs. The file may be committed, so a row holds
no text of a provider, only the outcome of the case.
"""

import csv
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from evals.case_format import Level
from evals.case_result import CaseResult, Outcome
from evals.metrics import PrecisionRecall, Share, compute_metrics
from evals.report import describe_problems
from prdrift.application.accounting import LedgerEntry, choose_entries_of_kind
from prdrift.application.search_queries import REWRITE_PROMPT_NAME
from prdrift.domain.cost import LOCAL_EMBEDDING_PROVIDER, is_free_call

NOTHING_COUNTED = PrecisionRecall(precision=Share(0, 0), recall=Share(0, 0))


@dataclass(frozen=True)
class RunSettings:
    """What is the same for every case of a run."""

    # The folder with the raw results; it starts with the time of the run.
    run_name: str
    code_version: str
    extraction_prompt_version: str
    # For a check of the whole diff; over the size cap the product has one prompt version.
    check_prompt_version: str
    # k: how many chunks of code one requirement is shown when the PR is over the size cap.
    chunks_per_requirement: int
    # An answer from the cache costs nothing, so such a run does not measure the price.
    uses_cache: bool


class CaseRow(BaseModel, frozen=True):
    """One case of one run; the fields are the columns of the CSV, in this order."""

    run_name: str
    code_version: str
    uses_cache: bool
    case_id: str
    level: Level
    # Both are None in a --retrieval-only run, which calls no LLM.
    provider: str | None
    model: str | None
    # True when every call to this LLM is free, so its $ 0 is shown as "free".
    is_free_model: bool
    prompt_version: str
    chunks_per_requirement: int
    # None when the whole diff was checked.
    search_model: str | None
    outcome: Outcome
    is_right: bool
    # The counts behind precision and recall: shares of several cases cannot be averaged.
    precision_hits: int
    precision_total: int
    recall_hits: int
    recall_total: int
    input_tokens: int
    output_tokens: int
    # The calls that give the answer: the check of the PR or the extraction from the PRD.
    answer_usd: float
    # The search text of each requirement: paid once per requirement, not for every PR.
    search_text_usd: float
    # The code of the PR and the search texts, embedded for the code search.
    embedding_usd: float
    paid_call_count: int
    # Paid calls without token counts: their price is unknown and is missing from the $ above.
    unpriced_call_count: int
    seconds: float


def make_case_row(result: CaseResult, settings: RunSettings) -> CaseRow:
    """Return the row of one case."""
    entries = result.ledger_entries
    llm_entries = choose_entries_of_kind(entries, "llm")
    paid_entries = [entry for entry in entries if not is_free_entry(entry)]
    scores = compute_case_scores(result)
    if result.level == "extraction":
        prompt_version = settings.extraction_prompt_version
    else:
        prompt_version = settings.check_prompt_version
    is_free_model = (
        result.provider is not None
        and result.model is not None
        and is_free_call(result.provider, result.model)
    )
    return CaseRow(
        run_name=settings.run_name,
        code_version=settings.code_version,
        uses_cache=settings.uses_cache,
        case_id=result.case_id,
        level=result.level,
        provider=result.provider,
        model=result.model,
        is_free_model=is_free_model,
        prompt_version=prompt_version,
        chunks_per_requirement=settings.chunks_per_requirement,
        search_model=find_case_search_model(result),
        outcome=result.outcome,
        # The same test as the "What went wrong" column of the report.
        is_right=not describe_problems(result),
        precision_hits=scores.precision.hit_count,
        precision_total=scores.precision.total,
        recall_hits=scores.recall.hit_count,
        recall_total=scores.recall.total,
        input_tokens=sum(entry.input_tokens or 0 for entry in entries),
        output_tokens=sum(entry.output_tokens or 0 for entry in entries),
        answer_usd=sum_known_costs(
            [entry for entry in llm_entries if entry.prompt_name != REWRITE_PROMPT_NAME]
        ),
        search_text_usd=sum_known_costs(
            [entry for entry in llm_entries if entry.prompt_name == REWRITE_PROMPT_NAME]
        ),
        embedding_usd=sum_known_costs(choose_entries_of_kind(entries, "embedding")),
        paid_call_count=len(paid_entries),
        unpriced_call_count=sum(entry.cost_usd is None for entry in paid_entries),
        seconds=sum(entry.duration_ms for entry in entries) / 1000,
    )


def is_free_entry(entry: LedgerEntry) -> bool:
    """Say whether the call costs nothing: a free provider or a model on this machine."""
    if entry.call_kind == "embedding" and entry.provider == LOCAL_EMBEDDING_PROVIDER:
        return True
    return is_free_call(entry.provider, entry.model)


def sum_known_costs(entries: Sequence[LedgerEntry]) -> float:
    """Return the dollars of the calls that have a price; free calls add nothing."""
    return sum((entry.cost_usd for entry in entries if entry.cost_usd is not None), 0.0)


def compute_case_scores(result: CaseResult) -> PrecisionRecall:
    """Return precision and recall of one case; nothing is counted for a case that was not run."""
    metrics = compute_metrics([result])
    if metrics.extraction is not None:
        return metrics.extraction.requirements
    if metrics.drift is not None:
        return metrics.drift.drift
    return NOTHING_COUNTED


def find_case_search_model(result: CaseResult) -> str | None:
    """Return the model that searched the code of this case, or None when nothing was searched."""
    if result.drift is not None:
        return result.drift.search_model
    if result.retrieval is not None:
        return result.retrieval.search_model
    return None


def write_case_rows(rows: Sequence[CaseRow], path: Path) -> None:
    """Write the rows as a CSV with a header line; None becomes an empty cell."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # newline="": the csv module writes the line ends itself.
    with path.open("w", encoding="utf-8", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, list(CaseRow.model_fields), lineterminator="\n")
        writer.writeheader()
        writer.writerows(row.model_dump() for row in rows)
