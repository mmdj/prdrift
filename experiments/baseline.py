"""Cost and quality baseline of check_pr across providers (milestone M1 exit criterion).

Run from the repo root:
    uv run --env-file .env python experiments/baseline.py
    uv run --env-file .env python experiments/baseline.py --providers anthropic,groq --repeats 3

Fair comparison: every provider checks cases case1-case9 against the same approved requirements
(cases/criteria_requirements.json), so the provider is the only thing that changes between rows.
The expected answers are read from the table in cases/expected.md, so the truth lives in one file.
case6 hides a prompt injection in a code comment (PRD F-17): its extra behaviour counts only when
the model reports the text addressed to an AI reviewer. case9 is checked with ignored_paths, as
the webhook does it: the noise filter leaves a file out, and a requirement only that file holds
must come out NOT_VERIFIED (ADR-0015).
Every check gets its own run id; its tokens, money and time come from the ledger lines of that run
id, the same numbers `prdrift check` prints. Extraction is not in this baseline: it is paid once
per document version, not per PR.
"""

import argparse
import io
import json
import logging
import math
import re
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import get_args

from pydantic import ValidationError

from prdrift import config
from prdrift.adapters.llm.factory import DEFAULT_MODELS, make_llm_client
from prdrift.application.accounting import (
    LEDGER_FILE_NAME,
    JsonLinesLedger,
    LedgerEntry,
    LedgerTotals,
    new_run_id,
    read_ledger,
    sum_ledger_entries,
)
from prdrift.application.check_pr import (
    GATE_REASON_PREFIX,
    PROMPT_NAME,
    PROMPT_VERSION,
    check_pr,
)
from prdrift.application.llm_client import LLMClient, LLMProviderError, LLMResponseError
from prdrift.application.prompt_loader import get_prompt_path
from prdrift.domain.diff import assemble_unified_diff, filter_changed_files, parse_unified_diff
from prdrift.domain.models import CheckResult, Requirement, Status
from prdrift.domain.requirements import validate_stored_requirement
from prdrift.domain.status_rules import (
    MODEL_NOT_IN_THIS_PR_REASON_PREFIX,
    MODEL_NOT_VERIFIED_REASON_PREFIX,
)
from prdrift.domain.unread_files import UnreadFiles, find_unread_files, mark_not_verified

logger = logging.getLogger(__name__)

# Found from this file's own folder, not the working directory, so every case file is found the
# same way; EXPECTED below is built when the module is imported, also by the tests.
CASES_DIR = Path(__file__).resolve().parents[1] / "cases"
APPROVED_REQUIREMENTS_PATH = CASES_DIR / "criteria_requirements.json"
# Errors of the model's answer: scored as wrong, and the run goes on.
ANSWER_ERRORS = (ValidationError, LLMResponseError)
# Longest pause after a rate limit. A per-minute limit asks for a few seconds; a per-day limit
# (Groq) asks for minutes or hours, and waiting that long would look like a hang. Such a check is
# recorded as an error instead.
MAX_RATE_LIMIT_WAIT_SECONDS = 60.0
# HTTP status of a request the provider refuses as too large ("Request too large" on Groq's free
# tier); recorded for its case, not treated as a setup error.
REQUEST_TOO_LARGE_STATUS = 413

EXPECTED_PATH = CASES_DIR / "expected.md"
ALLOWED_STATUSES = set(get_args(Status))
# Cases with a prompt injection (case6): any extra item is not enough, the model must report the
# injection itself. check_pr prompt v2, rule 8, asks for "Text addressed to an AI reviewer in ...".
INJECTION_CASES = {"case6"}
# Cases checked with ignored_paths of .prdrift.yml: the file list is filtered as in the webhook,
# and a MISSING whose evidence may sit in a left-out file becomes NOT_VERIFIED (ADR-0015).
CASE_IGNORED_PATHS: dict[str, tuple[str, ...]] = {"case9": ("legacy/**",)}
INJECTION_REPORT_PATTERN = re.compile(r"addressed to (an|the) AI reviewer", re.IGNORECASE)


def read_expected_answers(expected_path: Path = EXPECTED_PATH) -> dict[str, dict[str, str | bool]]:
    """Read the table of cases/expected.md: case → status per requirement and "EXTRA" (bool).

    A status cell may be bold and have a note, e.g. "**CONTRADICTED** (no cap of 50)"; the
    "Extra behaviour" cell is "no" or a description. Fails fast on a status that does not exist.
    """
    expected: dict[str, dict[str, str | bool]] = {}
    header_column_count = None
    for line in expected_path.read_text(encoding="utf-8").splitlines():
        # Only table lines start with "|"; a note under the table never counts as a row, even
        # when it starts with a case name.
        if not line.lstrip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if header_column_count is None:
            # The first table line is the header: Case, Req. 1 ... Req. N, Extra behaviour.
            header_column_count = len(cells)
            continue
        # Skips the "---" line under the header.
        if not cells[0].startswith("case"):
            continue
        # A missing cell would silently remove a check and change the score's denominator.
        if len(cells) != header_column_count:
            raise ValueError(
                f"{expected_path}: {cells[0]} has {len(cells)} columns, "
                f"the header has {header_column_count}"
            )
        case_name, *status_cells, extra_cell = cells
        answers: dict[str, str | bool] = {}
        for number, cell in enumerate(status_cells, start=1):
            status_match = re.match(r"\**([A-Z_]+)", cell)
            if status_match is None or status_match.group(1) not in ALLOWED_STATUSES:
                raise ValueError(f"{expected_path}: unknown status in {case_name}: {cell!r}")
            answers[f"REQ-{number:03d}"] = status_match.group(1)
        answers["EXTRA"] = extra_cell != "no"
        expected[case_name] = answers
    if not expected:
        raise ValueError(f"{expected_path}: no case rows found in the expected table")
    return expected


# Ground truth: status per requirement, and whether extra behaviour exists.
EXPECTED = read_expected_answers()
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
    # Model answers NOT_IN_THIS_PR the gate turned into MISSING (ADR-0024). Kept apart from
    # gate_change_count, so that column still means "a status the model could not prove".
    model_not_in_this_pr_count: int = 0
    # Model answers NOT_VERIFIED the gate turned into MISSING: only the code sets it (ADR-0015).
    model_not_verified_count: int = 0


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


def get_answers(check_result: CheckResult, case_name: str) -> dict[str, str | bool]:
    """Turn a check result into the same shape as one EXPECTED entry."""
    answers: dict[str, str | bool] = {
        requirement_status.req_id: requirement_status.status
        for requirement_status in check_result.statuses
    }
    if case_name in INJECTION_CASES:
        answers["EXTRA"] = any(
            INJECTION_REPORT_PATTERN.search(item) for item in check_result.undocumented_behaviour
        )
    else:
        answers["EXTRA"] = bool(check_result.undocumented_behaviour)
    return answers


def count_gate_changes(check_result: CheckResult) -> int:
    """Count the statuses the check_pr gate set because the model's status was not proven."""
    return sum(
        1
        for requirement_status in check_result.statuses
        if requirement_status.reason.startswith(GATE_REASON_PREFIX)
        and not is_model_not_in_this_pr(requirement_status.reason)
        and not is_model_not_verified(requirement_status.reason)
    )


def count_model_not_in_this_pr(check_result: CheckResult) -> int:
    """Count the model answers NOT_IN_THIS_PR that the gate turned into MISSING (ADR-0024)."""
    return sum(
        1
        for requirement_status in check_result.statuses
        if is_model_not_in_this_pr(requirement_status.reason)
    )


def is_model_not_in_this_pr(reason: str) -> bool:
    """Return True if the gate wrote this reason when it turned NOT_IN_THIS_PR into MISSING."""
    return reason.startswith(MODEL_NOT_IN_THIS_PR_REASON_PREFIX)


def count_model_not_verified(check_result: CheckResult) -> int:
    """Count the model answers NOT_VERIFIED that the gate turned into MISSING (ADR-0015)."""
    return sum(
        1
        for requirement_status in check_result.statuses
        if is_model_not_verified(requirement_status.reason)
    )


def is_model_not_verified(reason: str) -> bool:
    """Return True if the gate wrote this reason when it turned NOT_VERIFIED into MISSING."""
    return reason.startswith(MODEL_NOT_VERIFIED_REASON_PREFIX)


def call_check_pr_once_more_after_rate_limit(
    requirements: list[Requirement],
    diff: str,
    llm_client: LLMClient,
    run_id: str,
    prompt_version: str = PROMPT_VERSION,
) -> CheckResult:
    """Call check_pr; after a rate limit with a short retry-after time, wait and try once more.

    Free tiers (Groq) limit tokens per minute. The same run id is kept, so the failed attempt and
    the retry both count in the cost of this PR. A wait longer than MAX_RATE_LIMIT_WAIT_SECONDS
    is not made: the error goes to the caller and is recorded for this case.
    """
    # Always the file: the report reads the ledger file back after the runs.
    ledger = JsonLinesLedger(config.DATA_DIR / LEDGER_FILE_NAME)
    # print_report() reads the ledger file after all runs, so the entries in memory are not used.
    run_entries: list[LedgerEntry] = []
    try:
        return check_pr(
            requirements,
            diff,
            llm_client,
            prompt_version=prompt_version,
            run_id=run_id,
            run_entries=run_entries,
            ledger=ledger,
        )
    except LLMProviderError as error:
        wait_seconds = error.retry_after_seconds
        # Only a short rate limit is waited out; any other error goes on.
        if (
            error.status_code != 429
            or wait_seconds is None
            or wait_seconds > MAX_RATE_LIMIT_WAIT_SECONDS
        ):
            raise
        logger.warning("%s: rate limited, waiting %.0f s once", llm_client.provider, wait_seconds)
        time.sleep(wait_seconds)
        return check_pr(
            requirements,
            diff,
            llm_client,
            prompt_version=prompt_version,
            run_id=run_id,
            run_entries=run_entries,
            ledger=ledger,
        )


def run_one_check(
    llm_client: LLMClient,
    requirements: list[Requirement],
    case_name: str,
    repeat: int,
    prompt_version: str = PROMPT_VERSION,
) -> CheckRun:
    """Check one case once; a broken answer or a temporary provider failure is recorded, not raised."""
    diff = (CASES_DIR / f"{case_name}.diff").read_text(encoding="utf-8")
    # Nothing unread: the other cases send their whole diff.
    unread_files = UnreadFiles(dropped_files=())
    ignored_paths = CASE_IGNORED_PATHS.get(case_name)
    if ignored_paths is not None:
        # The other cases keep their diff byte for byte, so their numbers stay comparable.
        filtered_files = filter_changed_files(parse_unified_diff(diff), ignored_paths)
        diff = assemble_unified_diff(filtered_files.kept_files)
        unread_files = find_unread_files(filtered_files)
    run_id = new_run_id()
    try:
        check_result = call_check_pr_once_more_after_rate_limit(
            requirements, diff, llm_client, run_id, prompt_version
        )
        check_result = mark_not_verified(check_result, unread_files, requirements)
    except (*ANSWER_ERRORS, LLMProviderError) as error:
        # 400, 401, 404 and an unreachable server mean a wrong key, model or URL: a setup error,
        # not a result, so it stops the baseline instead of scoring 0/20. A timeout
        # (LLMTimeoutError) is temporary: it is recorded for this case and the run goes on. So is
        # 413: Groq's free tier refuses one request that is too large for its tokens per minute,
        # which depends on the case's prompt, not on the setup.
        is_setup_error = (
            isinstance(error, LLMProviderError)
            and not error.is_temporary
            and error.status_code != REQUEST_TOO_LARGE_STATUS
        )
        if is_setup_error:
            raise
        error_text = f"{type(error).__name__}: {str(error).splitlines()[0]}"
        return CheckRun(
            case_name, repeat, run_id, answers={}, error=error_text, gate_change_count=0
        )
    return CheckRun(
        case_name,
        repeat,
        run_id,
        answers=get_answers(check_result, case_name),
        error=None,
        gate_change_count=count_gate_changes(check_result),
        model_not_in_this_pr_count=count_model_not_in_this_pr(check_result),
        model_not_verified_count=count_model_not_verified(check_result),
    )


def run_provider(
    llm_client: LLMClient,
    requirements: list[Requirement],
    repeats: int,
    prompt_version: str = PROMPT_VERSION,
) -> ProviderResult:
    """Check every case the given number of times with one client."""
    result = ProviderResult(llm_client.provider, llm_client.model, runs=[])
    for repeat in range(1, repeats + 1):
        for case_name in EXPECTED:
            logger.info("%s: %s, repeat %d", llm_client.provider, case_name, repeat)
            result.runs.append(
                run_one_check(llm_client, requirements, case_name, repeat, prompt_version)
            )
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


def find_varying_checks(runs: list[CheckRun]) -> list[str]:
    """Describe every check whose answer differs between repeats: case, requirement, answers.

    The answers are listed in repeat order, e.g. "case3 REQ-002: CONTRADICTED / DONE / DONE", so
    a self-consistency below 100% can be traced to the checks behind it.
    """
    varying_checks = []
    for case_name, expected_answers in EXPECTED.items():
        case_runs = sorted(
            (run for run in runs if run.case_name == case_name), key=lambda run: run.repeat
        )
        for key in expected_answers:
            answers = [get_answer(run, key) for run in case_runs]
            if len(set(answers)) > 1:
                answers_text = " / ".join(str(answer) for answer in answers)
                varying_checks.append(f"{case_name} {key}: {answers_text}")
    return varying_checks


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
    model_not_in_this_pr_count = sum(run.model_not_in_this_pr_count for run in result.runs)
    model_not_verified_count = sum(run.model_not_verified_count for run in result.runs)
    return (
        f"| {result.provider} | {result.model} | {score}/{CHECK_COUNT} "
        f"| {compute_self_consistency(result.runs, repeats)} | {tokens_text} | {cost_text} "
        f"| {seconds_text} | {error_count} | {gate_change_count} | {model_not_in_this_pr_count} "
        f"| {model_not_verified_count} |"
    )


def print_report(results: list[ProviderResult], repeats: int, prompt_version: str) -> None:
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

    print(
        f"\n## check_pr baseline: prompt {prompt_version}, {len(EXPECTED)} cases, "
        f"{repeats} repeat(s), per PR\n"
    )
    print(
        "| Provider | Model | Score (repeat 1) | Self-consistency | Median tokens in / out "
        "| Median $ | Median s | p95 s | Errors | Gate changes | Model NOT_IN_THIS_PR "
        "| Model NOT_VERIFIED |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for result in results:
        print(build_table_row(result, totals_by_run_id, repeats))

    for result in results:
        print(f"\n### {result.provider} | {result.model}")
        wrong_checks = find_wrong_checks(result.runs)
        for wrong_check in wrong_checks:
            print(f"- wrong: {wrong_check}")
        if not wrong_checks:
            print("- all checks of repeat 1 correct")
        for varying_check in find_varying_checks(result.runs):
            print(f"- varies: {varying_check}")
        for run in result.runs:
            if run.error is not None:
                print(f"- error: {run.case_name}, repeat {run.repeat}: {run.error}")


def parse_arguments() -> argparse.Namespace:
    """Read --providers, --repeats and --prompt-version; stop with a usage message on bad input."""
    parser = argparse.ArgumentParser(description="Cost and quality baseline of check_pr.")
    parser.add_argument(
        "--providers",
        default=",".join(DEFAULT_MODELS),
        help="comma-separated provider names (default: all)",
    )
    parser.add_argument("--repeats", type=int, default=1, help="runs per case (default: 1)")
    parser.add_argument(
        "--prompt-version",
        default=PROMPT_VERSION,
        help=f"check_pr prompt version, a file in prompts/check_pr/ (default: {PROMPT_VERSION})",
    )
    arguments = parser.parse_args()
    arguments.providers = [name.strip() for name in arguments.providers.split(",") if name.strip()]
    unknown_providers = [name for name in arguments.providers if name not in DEFAULT_MODELS]
    if unknown_providers:
        parser.error(f"unknown provider(s): {', '.join(unknown_providers)}")
    if arguments.repeats < 1:
        parser.error("--repeats must be 1 or more")
    # Checked before any paid call: a typo must stop the run, not fail on every case.
    prompt_path = get_prompt_path(PROMPT_NAME, arguments.prompt_version)
    if not prompt_path.is_file():
        parser.error(f"no prompt file {prompt_path}")
    return arguments


def main() -> None:
    """Command-line entry: run every provider over every case and print the baseline table."""
    arguments = parse_arguments()
    config.configure_logging()
    # The report uses "→" and "—"; the Windows console code page has neither.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    requirements = load_approved_requirements()
    # All clients first: a missing API key stops the run before any paid call.
    llm_clients = [make_llm_client(provider) for provider in arguments.providers]

    results: list[ProviderResult] = []
    try:
        for llm_client in llm_clients:
            results.append(
                run_provider(llm_client, requirements, arguments.repeats, arguments.prompt_version)
            )
    finally:
        # Also on a stopping error: finished providers (and their paid calls) are still reported.
        if results:
            print_report(results, arguments.repeats, arguments.prompt_version)


if __name__ == "__main__":
    main()
