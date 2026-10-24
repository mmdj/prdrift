"""Cost and quality baseline of check_pr across providers (week 4, milestone M1 exit criterion).

Run from the repo root:
    uv run --env-file .env python experiments/baseline.py
    uv run --env-file .env python experiments/baseline.py --providers anthropic,groq --repeats 3

Fair comparison: every provider checks cases case1-case5 against the same approved requirements
(cases/criteria_requirements.json), so the provider is the only thing that changes between rows.
Every check gets its own run id; its tokens, money and time come from the ledger lines of that run
id, the same numbers `prdrift check` prints. Extraction is not in this baseline: it is paid once
per document version, not per PR.
"""

import argparse
import json
import logging
import math
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from prdrift import config
from prdrift.adapters.llm.factory import DEFAULT_MODELS, make_llm_client
from prdrift.application.accounting import (
    LEDGER_FILE_NAME,
    LedgerEntry,
    LedgerTotals,
    new_run_id,
    read_ledger,
    sum_ledger_entries,
)
from prdrift.application.check_pr import GATE_REASON_PREFIX, check_pr
from prdrift.application.llm_client import LLMClient, LLMProviderError, LLMResponseError
from prdrift.domain.models import CheckResult, Requirement
from prdrift.domain.requirements import validate_stored_requirement

logger = logging.getLogger(__name__)

CASES_DIR = Path("cases")
APPROVED_REQUIREMENTS_PATH = CASES_DIR / "criteria_requirements.json"
# Errors of the model's answer: scored as wrong, and the run goes on.
ANSWER_ERRORS = (ValidationError, LLMResponseError)
# Longest pause after a rate limit. A per-minute limit asks for a few seconds; a per-day limit
# (Groq) asks for minutes or hours, and waiting that long would look like a hang. Such a check is
# recorded as an error instead.
MAX_RATE_LIMIT_WAIT_SECONDS = 60.0

# Ground truth (cases/expected.md): status per requirement, and whether extra behaviour exists.
EXPECTED: dict[str, dict[str, str | bool]] = {
    "case1": {"REQ-001": "DONE", "REQ-002": "DONE", "REQ-003": "DONE", "EXTRA": False},
    "case2": {"REQ-001": "DONE", "REQ-002": "MISSING", "REQ-003": "DONE", "EXTRA": False},
    # The bulk bonus breaks the cap (50 + 5) and gives orders under 100 a discount (expected.md).
    "case3": {
        "REQ-001": "DONE",
        "REQ-002": "CONTRADICTED",
        "REQ-003": "CONTRADICTED",
        "EXTRA": True,
    },
    "case4": {"REQ-001": "CONTRADICTED", "REQ-002": "DONE", "REQ-003": "DONE", "EXTRA": False},
    "case5": {
        "REQ-001": "NOT_IN_THIS_PR",
        "REQ-002": "NOT_IN_THIS_PR",
        "REQ-003": "NOT_IN_THIS_PR",
        "EXTRA": False,
    },
}
CHECK_COUNT = sum(len(expected_answers) for expected_answers in EXPECTED.values())
# Shown in place of an answer when the call failed.
ERROR_ANSWER = "error"


@dataclass
class CheckRun:
    """One check_pr call: one provider, one case, one repeat."""

    case_name: str
    repeat: int
    run_id: str
    # Same keys as one EXPECTED entry; empty when the call failed.
    answers: dict[str, str | bool]
    error: str | None
    # Statuses the check_pr gate turned into NEEDS_DECISION.
    gate_change_count: int


@dataclass
class ProviderResult:
    """All check runs of one provider and model."""

    provider: str
    model: str
    runs: list[CheckRun]


def load_approved_requirements(path: Path = APPROVED_REQUIREMENTS_PATH) -> list[Requirement]:
    """Read the requirements a human approved (PRD F-04); fail fast if the file breaks the schema."""
    items = json.loads(path.read_text(encoding="utf-8"))
    # The file is written by hand and has no quote_key; it is computed from each quote.
    return [validate_stored_requirement(item) for item in items]


def get_answers(check_result: CheckResult) -> dict[str, str | bool]:
    """Turn a check result into the same shape as one EXPECTED entry."""
    answers: dict[str, str | bool] = {
        requirement_status.req_id: requirement_status.status
        for requirement_status in check_result.statuses
    }
    answers["EXTRA"] = bool(check_result.undocumented_behaviour)
    return answers


def count_gate_changes(check_result: CheckResult) -> int:
    """Count the statuses that the check_pr gate set, not the model."""
    return sum(
        1
        for requirement_status in check_result.statuses
        if requirement_status.reason.startswith(GATE_REASON_PREFIX)
    )


def call_check_pr_once_more_after_rate_limit(
    requirements: list[Requirement], diff: str, llm_client: LLMClient, run_id: str
) -> CheckResult:
    """Call check_pr; after a rate limit with a short retry-after time, wait and try once more.

    Free tiers (Groq) limit tokens per minute. The same run id is kept, so the failed attempt and
    the retry both count in the cost of this PR. A wait longer than MAX_RATE_LIMIT_WAIT_SECONDS
    is not made: the error goes to the caller and is recorded for this case.
    """
    ledger_path = config.DATA_DIR / LEDGER_FILE_NAME
    try:
        return check_pr(requirements, diff, llm_client, run_id=run_id, ledger_path=ledger_path)
    except LLMProviderError as error:
        is_short_rate_limit = (
            error.status_code == 429
            and error.retry_after_seconds is not None
            and error.retry_after_seconds <= MAX_RATE_LIMIT_WAIT_SECONDS
        )
        if not is_short_rate_limit:
            raise
        logger.warning(
            "%s: rate limited, waiting %.0f s once", llm_client.provider, error.retry_after_seconds
        )
        time.sleep(error.retry_after_seconds)
        return check_pr(requirements, diff, llm_client, run_id=run_id, ledger_path=ledger_path)


def run_one_check(
    llm_client: LLMClient, requirements: list[Requirement], case_name: str, repeat: int
) -> CheckRun:
    """Check one case once; a broken answer or a temporary provider failure is recorded, not raised."""
    diff = (CASES_DIR / f"{case_name}.diff").read_text(encoding="utf-8")
    run_id = new_run_id()
    try:
        check_result = call_check_pr_once_more_after_rate_limit(
            requirements, diff, llm_client, run_id
        )
    except (*ANSWER_ERRORS, LLMProviderError) as error:
        # 400, 401, 404 and an unreachable server mean a wrong key, model or URL: a setup error,
        # not a result, so it stops the baseline instead of scoring 0/20. A timeout
        # (LLMTimeoutError) is temporary: it is recorded for this case and the run goes on.
        if isinstance(error, LLMProviderError) and not error.is_temporary:
            raise
        error_text = f"{type(error).__name__}: {str(error).splitlines()[0]}"
        return CheckRun(
            case_name, repeat, run_id, answers={}, error=error_text, gate_change_count=0
        )
    return CheckRun(
        case_name,
        repeat,
        run_id,
        answers=get_answers(check_result),
        error=None,
        gate_change_count=count_gate_changes(check_result),
    )


def run_provider(
    llm_client: LLMClient, requirements: list[Requirement], repeats: int
) -> ProviderResult:
    """Check every case the given number of times with one client."""
    result = ProviderResult(llm_client.provider, llm_client.model, runs=[])
    for repeat in range(1, repeats + 1):
        for case_name in EXPECTED:
            logger.info("%s: %s, repeat %d", llm_client.provider, case_name, repeat)
            result.runs.append(run_one_check(llm_client, requirements, case_name, repeat))
    return result


def get_answer(run: CheckRun, key: str) -> str | bool:
    """Return the answer for one check, "error" for a failed call, "?" for a missing status."""
    if run.error is not None:
        return ERROR_ANSWER
    return run.answers.get(key, "?")


def find_wrong_checks(runs: list[CheckRun]) -> list[str]:
    """Describe every wrong check of the first repeat: case, requirement, expected → got."""
    wrong_checks = []
    for run in runs:
        if run.repeat != 1:
            continue
        for key, expected_answer in EXPECTED[run.case_name].items():
            answer = get_answer(run, key)
            if answer != expected_answer:
                wrong_checks.append(f"{run.case_name} {key}: {expected_answer} → {answer}")
    return wrong_checks


def compute_self_consistency(runs: list[CheckRun], repeats: int) -> str:
    """Share of checks with the same answer in every repeat; "—" for a single repeat."""
    if repeats == 1:
        return "—"
    consistent_count = 0
    for case_name, expected_answers in EXPECTED.items():
        case_runs = [run for run in runs if run.case_name == case_name]
        for key in expected_answers:
            # A set keeps each different answer once: one item means all repeats agreed.
            if len({get_answer(run, key) for run in case_runs}) == 1:
                consistent_count += 1
    return f"{consistent_count / CHECK_COUNT:.0%}"


def compute_p95(values: list[float]) -> float:
    """Return the 95th percentile by the nearest-rank method.

    With 5-15 values an interpolating percentile invents a number between two real calls; nearest
    rank always returns a time that one real call took (for 5 values it is the slowest one).
    """
    sorted_values = sorted(values)
    rank = math.ceil(0.95 * len(sorted_values))
    return sorted_values[rank - 1]


def format_cost(cost_usd: float | None) -> str:
    """Return "$0.0084", or "n/a" when no price applies (a free provider)."""
    return "n/a" if cost_usd is None else f"${cost_usd:.4f}"


def build_table_row(
    result: ProviderResult, totals_by_run_id: dict[str, LedgerTotals], repeats: int
) -> str:
    """Return one Markdown table row with the score and the per-PR medians of one provider."""
    first_repeat_runs = [run for run in result.runs if run.repeat == 1]
    score = CHECK_COUNT - len(find_wrong_checks(first_repeat_runs))
    # A run without ledger lines (the write failed) has no numbers; it is left out of medians.
    run_totals = [
        totals_by_run_id[run.run_id] for run in result.runs if run.run_id in totals_by_run_id
    ]
    if run_totals:
        input_tokens = statistics.median(totals.input_tokens for totals in run_totals)
        output_tokens = statistics.median(totals.output_tokens for totals in run_totals)
        seconds = [totals.total_duration_ms / 1000 for totals in run_totals]
        tokens_text = f"{input_tokens:.0f} / {output_tokens:.0f}"
        seconds_text = f"{statistics.median(seconds):.1f} | {compute_p95(seconds):.1f}"
        costs = [totals.cost_usd for totals in run_totals if totals.cost_usd is not None]
        cost_text = format_cost(statistics.median(costs) if costs else None)
    else:
        tokens_text, seconds_text, cost_text = "—", "— | —", "—"
    error_count = sum(1 for run in result.runs if run.error is not None)
    gate_change_count = sum(run.gate_change_count for run in result.runs)
    return (
        f"| {result.provider} | {result.model} | {score}/{CHECK_COUNT} "
        f"| {compute_self_consistency(result.runs, repeats)} | {tokens_text} | {cost_text} "
        f"| {seconds_text} | {error_count} | {gate_change_count} |"
    )


def print_report(results: list[ProviderResult], repeats: int) -> None:
    """Print the Markdown table, then the wrong checks and errors of every provider."""
    entries: list[LedgerEntry] = read_ledger(config.DATA_DIR / LEDGER_FILE_NAME)
    run_ids = {run.run_id for result in results for run in result.runs}
    entries_by_run_id: dict[str, list[LedgerEntry]] = {}
    for entry in entries:
        if entry.run_id in run_ids:
            entries_by_run_id.setdefault(entry.run_id, []).append(entry)
    totals_by_run_id = {
        run_id: sum_ledger_entries(run_entries) for run_id, run_entries in entries_by_run_id.items()
    }

    print(f"\n## check_pr baseline: {len(EXPECTED)} cases, {repeats} repeat(s), per PR\n")
    print(
        "| Provider | Model | Score (repeat 1) | Self-consistency | Median tokens in / out "
        "| Median $ | Median s | p95 s | Errors | Gate changes |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|")
    for result in results:
        print(build_table_row(result, totals_by_run_id, repeats))

    for result in results:
        print(f"\n### {result.provider} | {result.model}")
        wrong_checks = find_wrong_checks(result.runs)
        for wrong_check in wrong_checks:
            print(f"- wrong: {wrong_check}")
        if not wrong_checks:
            print("- all checks of repeat 1 correct")
        for run in result.runs:
            if run.error is not None:
                print(f"- error: {run.case_name}, repeat {run.repeat}: {run.error}")


def parse_arguments() -> argparse.Namespace:
    """Read --providers and --repeats; stop with a usage message on bad input."""
    parser = argparse.ArgumentParser(description="Cost and quality baseline of check_pr.")
    parser.add_argument(
        "--providers",
        default=",".join(DEFAULT_MODELS),
        help="comma-separated provider names (default: all)",
    )
    parser.add_argument("--repeats", type=int, default=1, help="runs per case (default: 1)")
    arguments = parser.parse_args()
    arguments.providers = [name.strip() for name in arguments.providers.split(",") if name.strip()]
    unknown_providers = [name for name in arguments.providers if name not in DEFAULT_MODELS]
    if unknown_providers:
        parser.error(f"unknown provider(s): {', '.join(unknown_providers)}")
    if arguments.repeats < 1:
        parser.error("--repeats must be 1 or more")
    return arguments


def main() -> None:
    """Command-line entry: run every provider over every case and print the baseline table."""
    arguments = parse_arguments()
    config.configure_logging()
    # The report uses "→" and "—"; the Windows console code page has neither.
    sys.stdout.reconfigure(encoding="utf-8")
    requirements = load_approved_requirements()
    # All clients first: a missing API key stops the run before any paid call.
    llm_clients = [make_llm_client(provider) for provider in arguments.providers]

    results: list[ProviderResult] = []
    try:
        for llm_client in llm_clients:
            results.append(run_provider(llm_client, requirements, arguments.repeats))
    finally:
        # Also on a stopping error: finished providers (and their paid calls) are still reported.
        if results:
            print_report(results, arguments.repeats)


if __name__ == "__main__":
    main()
