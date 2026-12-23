"""The Markdown report of an eval run (PRD F-16). Pure functions: raw results in, text out.

The report is committed to a public repository, so it names a failed call by the type of its error
only: the message of a provider may hold an account id or an address. The raw results keep it all.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import get_args

from evals.case_format import Group
from evals.case_result import (
    CaseResult,
    DriftCaseResult,
    ExtractionCaseResult,
    RetrievalCaseResult,
)
from evals.metrics import (
    RECALL_CUTOFFS,
    DriftMetrics,
    ExtractionMetrics,
    PrecisionRecall,
    RetrievalMetrics,
    Share,
    compute_metrics,
    find_extra_quotes,
    find_wrong_flags,
    sum_case_cost,
    summarize_costs,
)
from prdrift.application.accounting import LedgerTotals, choose_entries_of_kind
from prdrift.application.check_pr import PROMPT_NAME as CHECK_PROMPT_NAME
from prdrift.application.extract_requirements import PROMPT_NAME as EXTRACTION_PROMPT_NAME
from prdrift.domain.pull_request_comment import make_table_cell

# With fewer expected answers than this, the numbers of a status say next to nothing.
MIN_EXPECTED_COUNT = 5
MAX_QUOTE_CHARACTERS = 80

INTERVAL_NOTE = (
    'Every share is shown as "7 of 9 = 0.78 (0.45-0.96)": the count, the share and its exact 90% '
    "interval. The true uncertainty is larger than the interval: it takes every requirement as an "
    'independent try, but many cases share one PRD and repeat its requirements. "n/a" means that '
    "there was nothing to count."
)
DRIFT_NOTE = (
    "A gap is a requirement the code misses or breaks. Precision: how many `MISSING` and "
    "`CONTRADICTED` answers are about a real gap. Recall: how many real gaps are reported."
)
PRECISION_RECALL_HEADER = "| {name} | Precision | Recall | F1 |\n|---|---|---|---|"


@dataclass(frozen=True)
class RunInfo:
    """What the results do not say about their run."""

    started_at: datetime
    git_commit: str
    # The folder with the raw results, on the machine that ran the evals.
    results_folder_name: str


def build_report(results: Sequence[CaseResult], run_info: RunInfo) -> str:
    """Return the whole report of a run as Markdown."""
    metrics = compute_metrics(results)
    sections = [build_header(results, run_info), INTERVAL_NOTE, build_level_table(results)]
    if metrics.failed_case_ids:
        sections.append(
            "**Not run, only the tokens and dollars they cost are counted:** "
            + ", ".join(metrics.failed_case_ids)
            + "."
        )
    if metrics.extraction is not None:
        sections.append(build_extraction_section(metrics.extraction))
    if metrics.drift is not None:
        sections.append(build_drift_section(metrics.drift))
    if metrics.retrieval is not None:
        sections.append(build_retrieval_section(metrics.retrieval))
    sections += [build_group_section(results), build_cost_section(results)]
    sections.append(build_case_section(results))
    return "\n\n".join(sections) + "\n"


def build_header(results: Sequence[CaseResult], run_info: RunInfo) -> str:
    """Return the title and what was run: model, prompts, search model, code version."""
    models = sorted({f"{result.provider}, {result.model}" for result in results if result.model})
    title = "; ".join(models) or "code search only"
    lines = [
        f"# Eval report: {title}",
        "",
        f"- Started: {run_info.started_at:%Y-%m-%d %H:%M} UTC",
        f"- Code version: `{run_info.git_commit}`",
        f"- Cases: {len(results)}",
        f"- Prompts: {', '.join(find_prompt_versions(results)) or 'none'}",
        f"- Search model: {', '.join(find_search_models(results)) or 'not used'}",
        f"- Raw results: `evals/results/{run_info.results_folder_name}/` (not in git)",
    ]
    return "\n".join(lines)


def find_prompt_versions(results: Sequence[CaseResult]) -> list[str]:
    """Return every prompt of the run with its version, also of an answer from the cache."""
    prompts = {
        f"{entry.prompt_name} {entry.prompt_version}"
        for result in results
        for entry in choose_entries_of_kind(result.ledger_entries, "llm")
    }
    for result in results:
        if result.extraction is not None:
            prompts.add(f"{EXTRACTION_PROMPT_NAME} {result.extraction.prompt_version}")
        if result.drift is not None:
            prompts.add(f"{CHECK_PROMPT_NAME} {result.drift.prompt_version}")
    return sorted(prompts)


def find_search_models(results: Sequence[CaseResult]) -> list[str]:
    """Return the code search models of the run; usually one or none."""
    models = {result.drift.search_model for result in results if result.drift is not None}
    models |= {result.retrieval.search_model for result in results if result.retrieval is not None}
    return sorted(model for model in models if model is not None)


def build_level_table(results: Sequence[CaseResult]) -> str:
    """Return the main numbers: one row per level."""
    return "\n".join(
        [
            "## Totals",
            "",
            "| Level | Cases | Precision | Recall | F1 |",
            "|---|---|---|---|---|",
            *(f"| {row}" for row in build_level_rows(results)),
        ]
    )


def build_level_rows(results: Sequence[CaseResult]) -> list[str]:
    """Return the row of each level that these results hold, without the first "|"."""
    metrics = compute_metrics(results)
    rows = []
    if metrics.extraction is not None:
        cells = format_precision_recall(metrics.extraction.requirements)
        rows.append(f"extraction | {metrics.extraction.case_count} | {cells} |")
    if metrics.drift is not None:
        cells = format_precision_recall(metrics.drift.drift)
        rows.append(f"drift | {metrics.drift.case_count} | {cells} |")
    if metrics.retrieval is not None:
        deepest_cutoff = max(RECALL_CUTOFFS)
        recall = format_share(metrics.retrieval.recall_at[deepest_cutoff])
        rows.append(
            f"retrieval | {metrics.retrieval.case_count} | - | @{deepest_cutoff}: {recall} | - |"
        )
    return rows


def build_extraction_section(extraction: ExtractionMetrics) -> str:
    """Return the numbers of the extraction level that the totals do not show."""
    return "\n".join(
        [
            "## Extraction",
            "",
            f"- Quotes that are really in the PRD: {format_share(extraction.valid_quotes)}",
            "- Right `ambiguous` flags on the found requirements: "
            + format_share(extraction.right_ambiguity_flags),
        ]
    )


def build_drift_section(drift: DriftMetrics) -> str:
    """Return the drift level by status and by category, and the numbers the PRD has targets for."""
    false_alarms = "n/a"
    if drift.clean_case_count > 0:
        false_alarms = (
            f"{drift.false_alarm_count / drift.clean_case_count:.2f} "
            f"({drift.false_alarm_count} in {drift.clean_case_count} PRs)"
        )
    if drift.unanswered_clean_case_count > 0:
        false_alarms += f"; left out for an unusable answer: {drift.unanswered_clean_case_count}"
    lines = [
        "## Drift",
        "",
        DRIFT_NOTE,
        "",
        f"- Recall on critical requirements: {format_share(drift.critical_recall)}",
        "- False alarms per PR where everything is done and nothing is added: " + false_alarms,
        f"- Right statuses: {format_share(drift.right_statuses)}",
        "- Right yes or no on undocumented behaviour: "
        + format_share(drift.right_undocumented_behaviour),
        "",
        PRECISION_RECALL_HEADER.format(name="Status"),
    ]
    for status, scores in drift.by_status.items():
        lines.append(f"| `{status}` | {format_precision_recall(scores)} |")
    rare_statuses = [
        f"`{status}` ({scores.recall.total})"
        for status, scores in drift.by_status.items()
        if scores.recall.total < MIN_EXPECTED_COUNT
    ]
    if rare_statuses:
        lines += [
            "",
            f"Expected fewer than {MIN_EXPECTED_COUNT} times, so these rows prove little: "
            + ", ".join(rare_statuses)
            + ".",
        ]
    lines += ["", PRECISION_RECALL_HEADER.format(name="Category")]
    for category, scores in drift.by_category.items():
        lines.append(f"| {category} | {format_precision_recall(scores)} |")
    return "\n".join(lines)


def build_retrieval_section(retrieval: RetrievalMetrics) -> str:
    """Return the code search numbers at each cutoff."""
    lines = [
        "## Retrieval",
        "",
        f"- MRR: {format_number(retrieval.mrr)}",
        f"- Requirements without labelled code, not counted: {retrieval.unlabelled_count}",
        "",
        "| k | Any part in the top k | All parts in the top k | Left out: PR of at most k chunks |",
        "|---|---|---|---|",
    ]
    for cutoff in RECALL_CUTOFFS:
        lines.append(
            f"| {cutoff} | {format_share(retrieval.recall_at[cutoff])} "
            f"| {format_share(retrieval.all_parts_at[cutoff])} "
            f"| {retrieval.small_pull_request_count_at[cutoff]} |"
        )
    return "\n".join(lines)


def build_group_section(results: Sequence[CaseResult]) -> str:
    """Return the main numbers of each group apart: easy cases must not hide a weak group."""
    lines = [
        "## Groups",
        "",
        "| Group | Level | Cases | Precision | Recall | F1 |",
        "|---|---|---|---|---|---|",
    ]
    for group in get_args(Group):
        group_results = [result for result in results if result.group == group]
        lines += [f"| {group} | {row}" for row in build_level_rows(group_results)]
    return "\n".join(lines)


def build_cost_section(results: Sequence[CaseResult]) -> str:
    """Return tokens, dollars and time by level; a cached case made no call and is left out."""
    lines = [
        "## Cost and latency",
        "",
        "| Level | Cases with calls | Tokens in / out | Total $ | Median $ | Median s | p95 s |",
        "|---|---|---|---|---|---|---|",
    ]
    for level in ("extraction", "drift"):
        costs = summarize_costs([result for result in results if result.level == level])
        if costs is None:
            continue
        lines.append(
            f"| {level} | {costs.case_count} | {costs.input_tokens} / {costs.output_tokens} "
            f"| {format_dollars(costs.total_usd)} | {format_dollars(costs.median_usd)} "
            f"| {format_seconds(costs.median_seconds)} | {format_seconds(costs.p95_seconds)} |"
        )
    return "\n".join(lines)


def build_case_section(results: Sequence[CaseResult]) -> str:
    """Return one row per case with everything that went wrong in it."""
    lines = [
        "## Cases",
        "",
        "| Case | Group | Kind | What went wrong | Cost |",
        "|---|---|---|---|---|",
    ]
    for result in results:
        problems = "; ".join(describe_problems(result)) or "-"
        lines.append(
            f"| {result.case_id} | {result.group} | {result.kind} | {problems} "
            f"| {format_case_cost(sum_case_cost(result))} |"
        )
    return "\n".join(lines)


def describe_problems(result: CaseResult) -> list[str]:
    """Return what is wrong in the answer of one case, as text for a table cell; empty: nothing."""
    if result.error is not None:
        # "ValidationError: ...": only the type, see the module docstring.
        error_type = result.error.partition(":")[0]
        name = "not run" if result.outcome == "error" else "unusable answer"
        return [f"{name}: {error_type}"]
    if result.extraction is not None:
        return describe_extraction_problems(result.extraction)
    if result.drift is not None:
        return describe_drift_problems(result.drift)
    if result.retrieval is not None:
        return describe_retrieval_problems(result.retrieval)
    return []


def describe_extraction_problems(extraction: ExtractionCaseResult) -> list[str]:
    """Return the missed requirements, the extra ones and the wrong "ambiguous" flags."""
    missed = [
        f"missed {format_quote(planted.quote)}"
        for planted in extraction.planted
        if planted.extracted_req_id is None
    ]
    extra = [f"extra {format_quote(quote)}" for quote in find_extra_quotes(extraction)]
    wrong_flags = [
        f"{'not flagged' if planted.is_ambiguous else 'wrongly flagged'} as ambiguous "
        + format_quote(planted.quote)
        for planted in find_wrong_flags(extraction)
    ]
    return missed + extra + wrong_flags


def describe_drift_problems(drift: DriftCaseResult) -> list[str]:
    """Return the wrong statuses and a wrong yes or no on undocumented behaviour."""
    problems = [
        f"{status.req_id} {status.status}, expected {' or '.join(status.accepted_statuses)}"
        for status in drift.statuses
        if not status.is_right
    ]
    if drift.is_undocumented_behaviour_right is False:
        if drift.expected_undocumented_behaviour:
            problems.append("undocumented behaviour not reported")
        else:
            reported = drift.reported_undocumented_behaviour[0]
            problems.append(f"reported as undocumented {format_quote(reported)}")
    return problems


def describe_retrieval_problems(retrieval: RetrievalCaseResult) -> list[str]:
    """Return the labelled code parts that the search did not return."""
    return [
        f"{requirement.req_id} did not find {make_table_cell(part.code_part.symbol_name)}"
        for requirement in retrieval.requirements
        for part in requirement.code_parts
        if part.place is None
    ]


def format_quote(quote: str) -> str:
    """Return a quote on one line, cut to MAX_QUOTE_CHARACTERS and safe inside a table cell."""
    one_line = " ".join(quote.split())
    if len(one_line) > MAX_QUOTE_CHARACTERS:
        one_line = one_line[:MAX_QUOTE_CHARACTERS].rstrip() + "..."
    return f'"{make_table_cell(one_line)}"'


def format_share(share: Share) -> str:
    """Return "7 of 9 = 0.78 (0.45-0.96)", or "n/a" when nothing was counted."""
    if share.value is None or share.interval is None:
        return "n/a"
    lower, upper = share.interval
    return f"{share.hit_count} of {share.total} = {share.value:.2f} ({lower:.2f}-{upper:.2f})"


def format_number(value: float | None) -> str:
    """Return a number with two digits, or "n/a" when it is undefined."""
    return "n/a" if value is None else f"{value:.2f}"


def format_dollars(value: float | None) -> str:
    """Return "$0.0012", or "n/a" for a provider without a price."""
    return "n/a" if value is None else f"${value:.4f}"


def format_seconds(value: float | None) -> str:
    """Return seconds with one digit, or "n/a" when no case could be run."""
    return "n/a" if value is None else f"{value:.1f}"


def format_precision_recall(scores: PrecisionRecall) -> str:
    """Return precision, recall and F1 as three table cells."""
    return (
        f"{format_share(scores.precision)} | {format_share(scores.recall)} "
        f"| {format_number(scores.f1)}"
    )


def format_case_cost(cost: LedgerTotals | None) -> str:
    """Return "1200 + 300 tokens, $0.0012, 3.4 s"; the price is "n/a" for a free provider."""
    if cost is None:
        return "no calls"
    seconds = cost.total_duration_ms / 1000
    return (
        f"{cost.input_tokens} + {cost.output_tokens} tokens, "
        f"{format_dollars(cost.cost_usd)}, {seconds:.1f} s"
    )
