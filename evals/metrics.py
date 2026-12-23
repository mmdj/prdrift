"""The numbers of an eval run, made from the raw results of its cases (PRD F-16).

Pure functions with no model and no file access. Three levels: extraction (are the requirements of
the PRD found?), drift (is each status of the PR check right?) and retrieval (does the code search
find the right code?). A case that could not be run is left out of every number and named; an
unusable answer of the model is a wrong answer and stays in.

The intervals are too narrow for our cases: the formula takes every requirement as an independent
try, but many cases share one PRD and repeat its requirements. Read them as "at least this unsure".
"""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from evals.case_result import (
    CaseResult,
    DriftCaseResult,
    ExtractionCaseResult,
    RequirementSearchResult,
    RetrievalCaseResult,
    StatusResult,
)
from evals.matching import clean_quote_end
from prdrift.application.accounting import LedgerTotals, sum_ledger_entries
from prdrift.domain.models import Status

RECALL_CUTOFFS = (5, 10, 20)

# The statuses PRDrift sets itself; NOT_IN_THIS_PR is set only by a person (ADR-0024).
MACHINE_STATUSES: tuple[Status, ...] = (
    "DONE",
    "MISSING",
    "CONTRADICTED",
    "NEEDS_DECISION",
    "NOT_VERIFIED",
)
# The statuses that tell a team "the code does not do what the PRD says".
ALARM_STATUSES: frozenset[Status] = frozenset({"MISSING", "CONTRADICTED"})

INTERVAL_CONFIDENCE = 0.90
# Halving the search range this many times leaves a gap far below the two printed digits.
INTERVAL_SEARCH_STEPS = 60


def count_at_most(hit_count: int, total: int, share: float) -> float:
    """Return the chance of at most hit_count hits in total tries when each try hits with share.

    Each term is summed as exp(log of the term): math.comb of a large total is too big for a
    float (1200 tries overflow), while its logarithm, from math.lgamma, is not.
    """
    if share <= 0.0:
        return 1.0
    if share >= 1.0:
        return 1.0 if hit_count >= total else 0.0
    log_share = math.log(share)
    log_rest = math.log1p(-share)
    log_total_factorial = math.lgamma(total + 1)
    return sum(
        math.exp(
            log_total_factorial
            - math.lgamma(hits + 1)
            - math.lgamma(total - hits + 1)
            + hits * log_share
            + (total - hits) * log_rest
        )
        for hits in range(hit_count + 1)
    )


def find_share_by_halving(is_below: Callable[[float], bool]) -> float:
    """Return the share where is_below turns from True to False, searched in [0, 1] by halving."""
    low, high = 0.0, 1.0
    for _ in range(INTERVAL_SEARCH_STEPS):
        middle = (low + high) / 2
        if is_below(middle):
            low = middle
        else:
            high = middle
    return low


def compute_exact_interval(
    hit_count: int, total: int, confidence: float = INTERVAL_CONFIDENCE
) -> tuple[float, float]:
    """Return the exact (Clopper-Pearson) interval of a share: hit_count hits out of total.

    Unlike a bootstrap, it stays honest at 100%: 20 hits of 20 give about 0.86-1.00 at 90%,
    because 20 tries cannot rule out a true share of 0.86. Each end cuts off (1 - confidence) / 2.
    """
    if total < 1 or not 0 <= hit_count <= total:
        raise ValueError(f"need 0 <= hits <= total and total >= 1, got {hit_count} of {total}")
    tail = (1 - confidence) / 2
    lower = 0.0
    if hit_count > 0:
        # Below the lower end, this many hits or more would be rarer than the tail.
        lower = find_share_by_halving(
            lambda share: 1 - count_at_most(hit_count - 1, total, share) < tail
        )
    upper = 1.0
    if hit_count < total:
        # Above the upper end, this many hits or fewer would be rarer than the tail.
        upper = find_share_by_halving(lambda share: count_at_most(hit_count, total, share) > tail)
    return lower, upper


@dataclass(frozen=True)
class Share:
    """A share kept as its counts, because "7 of 9" says how little data is behind 0.78."""

    hit_count: int
    total: int

    @property
    def value(self) -> float | None:
        """Return the share, or None when nothing was counted: 0 of 0 is not a bad result."""
        if self.total == 0:
            return None
        return self.hit_count / self.total

    @property
    def interval(self) -> tuple[float, float] | None:
        """Return the exact 90% interval, or None when nothing was counted."""
        if self.total == 0:
            return None
        return compute_exact_interval(self.hit_count, self.total)


@dataclass(frozen=True)
class PrecisionRecall:
    """How many of the found items are right, and how many of the right items are found."""

    precision: Share
    recall: Share

    @property
    def f1(self) -> float | None:
        """Return the harmonic mean of both; None when there was nothing to find.

        With no found items precision is undefined, but recall is 0, and so is F1.
        """
        if self.recall.value is None:
            return None
        if self.precision.value is None or self.precision.value + self.recall.value == 0:
            return 0.0
        return (
            2
            * self.precision.value
            * self.recall.value
            / (self.precision.value + self.recall.value)
        )


@dataclass(frozen=True)
class ExtractionMetrics:
    """The extraction level: every requirement of every PRD counts the same."""

    case_count: int
    requirements: PrecisionRecall
    # Extracted requirements whose quote is really in the PRD.
    valid_quotes: Share


@dataclass(frozen=True)
class DriftMetrics:
    """The drift level: every requirement of every PR counts the same."""

    case_count: int
    # Precision: how many alarms are about a real gap. Recall: how many real gaps are reported.
    drift: PrecisionRecall
    right_statuses: Share
    by_status: dict[Status, PrecisionRecall]
    # Cases with the right yes or no; cases the product does not judge are left out.
    right_undocumented_behaviour: Share


@dataclass(frozen=True)
class RetrievalMetrics:
    """The retrieval level: every requirement with labelled code counts the same."""

    case_count: int
    # By k: requirements with a labelled part among the first k chunks.
    recall_at: dict[int, Share]
    # Mean of 1 / place of the first labelled part, 0 when none is found; None without requirements.
    mrr: float | None
    # By k: requirements of several parts with all of them among the first k chunks.
    all_parts_at: dict[int, Share]
    # By k: requirements left out of both shares, because their PR has at most k chunks.
    small_pull_request_count_at: dict[int, int]
    # Requirements of the same cases without a label: they are in none of the numbers above.
    unlabelled_count: int


@dataclass(frozen=True)
class EvalMetrics:
    """The numbers of one run, or of one group of its cases; None for a level without cases."""

    extraction: ExtractionMetrics | None
    drift: DriftMetrics | None
    retrieval: RetrievalMetrics | None
    # Cases that could not be run: they are in none of the levels.
    failed_case_ids: list[str]


def compute_metrics(results: Sequence[CaseResult]) -> EvalMetrics:
    """Return the metrics of every level the results hold."""
    extractions = [result.extraction for result in results if result.extraction is not None]
    drifts = [result.drift for result in results if result.drift is not None]
    retrievals = [result.retrieval for result in results if result.retrieval is not None]
    return EvalMetrics(
        extraction=compute_extraction_metrics(extractions) if extractions else None,
        drift=compute_drift_metrics(drifts) if drifts else None,
        retrieval=compute_retrieval_metrics(retrievals) if retrievals else None,
        failed_case_ids=[result.case_id for result in results if result.outcome == "error"],
    )


def count_extra_requirements(extraction: ExtractionCaseResult) -> int:
    """Count the extracted requirements that match none of the PRD, a repeated quote once.

    A repeat of a matched quote is not extra: the requirement is right, only said twice.
    """
    matched_ids = {planted.extracted_req_id for planted in extraction.planted}
    matched_quotes = {
        clean_quote_end(requirement.quote)
        for requirement in extraction.extracted
        if requirement.req_id in matched_ids
    }
    all_quotes = {clean_quote_end(requirement.quote) for requirement in extraction.extracted}
    return len(all_quotes - matched_quotes)


def compute_extraction_metrics(extractions: Sequence[ExtractionCaseResult]) -> ExtractionMetrics:
    """Return precision, recall and quote validity over all the extraction cases."""
    planted = [requirement for extraction in extractions for requirement in extraction.planted]
    matched_count = sum(requirement.extracted_req_id is not None for requirement in planted)
    extra_count = sum(count_extra_requirements(extraction) for extraction in extractions)
    extracted_count = sum(len(extraction.extracted) for extraction in extractions)
    ungrounded_count = sum(len(extraction.ungrounded_ids) for extraction in extractions)
    return ExtractionMetrics(
        case_count=len(extractions),
        requirements=PrecisionRecall(
            precision=Share(matched_count, matched_count + extra_count),
            recall=Share(matched_count, len(planted)),
        ),
        valid_quotes=Share(extracted_count - ungrounded_count, extracted_count),
    )


def is_real_gap(status: StatusResult) -> bool:
    """Say whether the code really misses or breaks this requirement.

    A case may accept NEEDS_DECISION next to MISSING ("anything but DONE"); it is a gap too. A
    requirement that only NOT_VERIFIED fits is not: its code is in a file the check did not read.
    """
    accepted = set(status.accepted_statuses)
    return "DONE" not in accepted and bool(accepted & ALARM_STATUSES)


def compute_drift_metrics(drifts: Sequence[DriftCaseResult]) -> DriftMetrics:
    """Return how well the gaps are found, and how right each status is, over all drift cases."""
    statuses = [status for drift in drifts for status in drift.statuses]
    judged = [
        drift.is_undocumented_behaviour_right
        for drift in drifts
        if drift.is_undocumented_behaviour_right is not None
    ]
    return DriftMetrics(
        case_count=len(drifts),
        drift=compute_gap_metrics(statuses),
        right_statuses=Share(sum(status.is_right for status in statuses), len(statuses)),
        by_status={
            status_name: compute_status_metrics(statuses, status_name)
            for status_name in MACHINE_STATUSES
        },
        right_undocumented_behaviour=Share(sum(judged), len(judged)),
    )


def compute_gap_metrics(statuses: Sequence[StatusResult]) -> PrecisionRecall:
    """Return how many alarms are real and how many real gaps are reported.

    MISSING in place of CONTRADICTED still tells the team about the gap, so it counts here; the
    numbers by status show the mix-up. An accepted NEEDS_DECISION reports the gap too.
    """
    alarms = [status for status in statuses if status.status in ALARM_STATUSES]
    gaps = [status for status in statuses if is_real_gap(status)]
    reported_count = sum(gap.is_right or gap.status in ALARM_STATUSES for gap in gaps)
    return PrecisionRecall(
        precision=Share(sum(is_real_gap(alarm) for alarm in alarms), len(alarms)),
        recall=Share(reported_count, len(gaps)),
    )


def compute_status_metrics(
    statuses: Sequence[StatusResult], status_name: Status
) -> PrecisionRecall:
    """Return precision and recall of one status.

    A requirement with several accepted statuses expects none of them for sure, so it counts in
    the precision of the status it got, and in the recall of none.
    """
    given = [status for status in statuses if status.status == status_name]
    expected = [status for status in statuses if status.accepted_statuses == (status_name,)]
    return PrecisionRecall(
        precision=Share(sum(status.is_right for status in given), len(given)),
        recall=Share(sum(status.is_right for status in expected), len(expected)),
    )


def compute_retrieval_metrics(retrievals: Sequence[RetrievalCaseResult]) -> RetrievalMetrics:
    """Return recall at each cutoff, MRR and the shares of requirements found with all parts."""
    reciprocal_places = [
        compute_reciprocal_place(requirement)
        for retrieval in retrievals
        for requirement in retrieval.requirements
    ]
    recall_at: dict[int, Share] = {}
    all_parts_at: dict[int, Share] = {}
    small_pull_request_count_at: dict[int, int] = {}
    for cutoff in RECALL_CUTOFFS:
        # With at most k chunks everything is in the top k, whatever the search does.
        searched = [
            requirement
            for retrieval in retrievals
            if retrieval.chunk_count > cutoff
            for requirement in retrieval.requirements
        ]
        several_parts = [requirement for requirement in searched if len(requirement.code_parts) > 1]
        recall_at[cutoff] = Share(
            sum(count_parts_in_top(requirement, cutoff) > 0 for requirement in searched),
            len(searched),
        )
        all_parts_at[cutoff] = Share(
            sum(
                count_parts_in_top(requirement, cutoff) == len(requirement.code_parts)
                for requirement in several_parts
            ),
            len(several_parts),
        )
        small_pull_request_count_at[cutoff] = len(reciprocal_places) - len(searched)
    return RetrievalMetrics(
        case_count=len(retrievals),
        recall_at=recall_at,
        mrr=sum(reciprocal_places) / len(reciprocal_places) if reciprocal_places else None,
        all_parts_at=all_parts_at,
        small_pull_request_count_at=small_pull_request_count_at,
        unlabelled_count=sum(retrieval.unlabelled_count for retrieval in retrievals),
    )


def compute_reciprocal_place(requirement: RequirementSearchResult) -> float:
    """Return 1 / place of the first labelled part, 0 when none was found."""
    places = [part.place for part in requirement.code_parts if part.place is not None]
    return 1 / min(places) if places else 0.0


def count_parts_in_top(requirement: RequirementSearchResult, cutoff: int) -> int:
    """Count the labelled parts among the first cutoff chunks; a part not found has no place."""
    return sum(part.place is not None and part.place <= cutoff for part in requirement.code_parts)


def sum_case_cost(result: CaseResult) -> LedgerTotals | None:
    """Return the tokens, dollars and time of one case; None when it made no call (cached)."""
    if not result.ledger_entries:
        return None
    return sum_ledger_entries(result.ledger_entries)


def format_share(share: Share) -> str:
    """Return "7 of 9 = 0.78 (90% interval 0.45-0.96)", or "n/a" when nothing was counted."""
    if share.value is None or share.interval is None:
        return "n/a"
    lower, upper = share.interval
    return (
        f"{share.hit_count} of {share.total} = {share.value:.2f} "
        f"(90% interval {lower:.2f}-{upper:.2f})"
    )


def format_number(value: float | None) -> str:
    """Return a number with two digits, or "n/a" when it is undefined."""
    return "n/a" if value is None else f"{value:.2f}"


def format_case_cost(cost: LedgerTotals | None) -> str:
    """Return "1200 + 300 tokens, $0.0012, 3.4 s"; the price is "n/a" for a free provider."""
    if cost is None:
        return "no calls"
    price = "n/a" if cost.cost_usd is None else f"${cost.cost_usd:.4f}"
    seconds = cost.total_duration_ms / 1000
    return f"{cost.input_tokens} + {cost.output_tokens} tokens, {price}, {seconds:.1f} s"


def format_precision_recall(name: str, scores: PrecisionRecall) -> str:
    """Return one line with precision, recall and F1."""
    return (
        f"{name}: precision {format_share(scores.precision)}, "
        f"recall {format_share(scores.recall)}, F1 {format_number(scores.f1)}"
    )


def describe_metrics(metrics: EvalMetrics) -> list[str]:
    """Return the metrics as lines of text, only for the levels that were run."""
    lines = []
    if metrics.extraction is not None:
        extraction = metrics.extraction
        lines.append(format_precision_recall("extraction", extraction.requirements))
        lines.append(f"extraction, valid quotes: {format_share(extraction.valid_quotes)}")
    if metrics.drift is not None:
        drift = metrics.drift
        lines.append(format_precision_recall("drift", drift.drift))
        lines.append(f"drift, right statuses: {format_share(drift.right_statuses)}")
        for status_name, scores in drift.by_status.items():
            lines.append(format_precision_recall(f"drift, {status_name}", scores))
        lines.append(
            "drift, right yes or no on undocumented behaviour: "
            f"{format_share(drift.right_undocumented_behaviour)}"
        )
    if metrics.retrieval is not None:
        retrieval = metrics.retrieval
        for cutoff, share in retrieval.recall_at.items():
            line = f"retrieval, recall@{cutoff}: {format_share(share)}"
            small_count = retrieval.small_pull_request_count_at[cutoff]
            if small_count > 0:
                line += f"; {small_count} left out: at most {cutoff} chunks to choose from"
            lines.append(line)
        lines.append(f"retrieval, MRR: {format_number(retrieval.mrr)}")
        for cutoff, share in retrieval.all_parts_at.items():
            lines.append(f"retrieval, all parts in the top {cutoff}: {format_share(share)}")
        lines.append(f"retrieval, requirements without a label: {retrieval.unlabelled_count}")
    if metrics.failed_case_ids:
        lines.append(f"not run, in no number: {', '.join(metrics.failed_case_ids)}")
    return lines
