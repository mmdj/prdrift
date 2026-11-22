"""PR drift prototype v1: structured output instead of parsing "1 | DONE | reason" text lines.

Run from the repo root:
    uv run python experiments/drift_v1.py --provider ollama
    uv run --env-file .env python experiments/drift_v1.py --provider groq

Extracts requirements from cases/criteria.md once, then checks case1-case3 with check_pr and scores
the answers against EXPECTED (4 checks per case, 12 in total).
Per-call time and tokens come from the DEBUG log lines of the LLM adapter (development mode).
"""

import argparse
import time
from pathlib import Path

from pydantic import ValidationError

from prdrift import config
from prdrift.adapters.llm.factory import DEFAULT_MODELS, make_llm_client
from prdrift.application.accounting import (
    LEDGER_FILE_NAME,
    JsonLinesLedger,
    LedgerEntry,
    new_run_id,
)
from prdrift.application.check_pr import check_pr
from prdrift.application.extract_requirements import extract_requirements
from prdrift.application.llm_client import LLMClient, LLMProviderError, LLMResponseError
from prdrift.domain.models import CheckResult

# Errors that may end in a rejected answer: JSON that does not match the schema, an answer cut off
# at the token limit, or a provider failure. is_rejected_answer() decides which ones are scored.
ANSWER_ERRORS = (ValidationError, LLMResponseError, LLMProviderError)
CASES_DIR = Path("cases")

# Ground truth (cases/expected.md): status per requirement, and whether extra behaviour exists.
EXPECTED = {
    "case1": {"REQ-001": "DONE", "REQ-002": "DONE", "REQ-003": "DONE", "EXTRA": False},
    "case2": {"REQ-001": "DONE", "REQ-002": "MISSING", "REQ-003": "DONE", "EXTRA": False},
    # The bulk bonus breaks the cap (50 + 5) and gives orders under 100 a discount (expected.md).
    "case3": {
        "REQ-001": "DONE",
        "REQ-002": "CONTRADICTED",
        "REQ-003": "CONTRADICTED",
        "EXTRA": True,
    },
}


def is_rejected_answer(error: Exception) -> bool:
    """True if the error is scored as a wrong answer; False for a setup error that must stop the run.

    400, 401, 404 and an unreachable server mean a wrong key, model or URL: scoring them as 0/12
    would hide the real problem. 429 and 5xx are temporary and count as a failed answer.
    """
    if isinstance(error, LLMProviderError):
        return error.is_temporary
    return True


def actual_answers(check_result: CheckResult) -> dict[str, str | bool]:
    """Turn the model's answer into the same shape as one EXPECTED entry."""
    answers: dict[str, str | bool] = {
        requirement_status.req_id: requirement_status.status
        for requirement_status in check_result.statuses
    }
    # Any listed behaviour means the model found something extra.
    answers["EXTRA"] = len(check_result.undocumented_behaviour) > 0
    return answers


def run_eval(llm_client: LLMClient, criteria_markdown: str) -> None:
    """Extract requirements once, check every case with one client, and print the score."""
    title = f"{llm_client.provider} | {llm_client.model}"
    print(f"\n##### {title} #####\n")
    start_time = time.perf_counter()
    # One run id for all calls of this eval, so the ledger shows what the whole run cost.
    run_id = new_run_id()
    # This spike prints no cost; the whole run is in the ledger under run_id.
    run_entries: list[LedgerEntry] = []
    # Always the file, like the other experiments.
    ledger = JsonLinesLedger(config.DATA_DIR / LEDGER_FILE_NAME)
    try:
        requirements = extract_requirements(
            criteria_markdown, llm_client, run_id=run_id, run_entries=run_entries, ledger=ledger
        )
    except ANSWER_ERRORS as error:
        if not is_rejected_answer(error):
            raise
        print(f"Extraction failed, nothing to check: {error}\n")
        return
    print("Requirements:")
    for requirement in requirements:
        print(f"  {requirement.req_id}: {requirement.text}")
    print()

    correct_count = 0
    total_count = 0
    for case_name, expected_answers in EXPECTED.items():
        diff = (CASES_DIR / f"{case_name}.diff").read_text(encoding="utf-8")
        print(f"=== {case_name} ===")
        try:
            check_result = check_pr(
                requirements,
                diff,
                llm_client,
                run_id=run_id,
                run_entries=run_entries,
                ledger=ledger,
            )
            answers = actual_answers(check_result)
        except ANSWER_ERRORS as error:
            if not is_rejected_answer(error):
                raise
            # A broken answer scores 0 for this case; the other cases still run.
            print(f"  Model answer rejected: {error}")
            answers = {}
        else:
            for behaviour in check_result.undocumented_behaviour:
                print(f"  extra: {behaviour}")

        for key, expected_value in expected_answers.items():
            actual_value = answers.get(key, "?")
            is_correct = actual_value == expected_value
            correct_count += is_correct  # True counts as 1, False as 0
            total_count += 1
            verdict = "OK" if is_correct else "WRONG"
            print(f"  {key}: expected {expected_value}, got {actual_value} -> {verdict}")
        print()

    elapsed_seconds = time.perf_counter() - start_time
    print(f"Score: {correct_count}/{total_count} | {title} | {elapsed_seconds:.0f} s\n")


def main() -> None:
    """Command-line entry: build the client from --provider and --model, then run the eval once."""
    parser = argparse.ArgumentParser(description="Score check_pr on cases 1-3.")
    # argparse does not check the default against choices; make_llm_client() then rejects a bad
    # PRDRIFT_LLM_PROVIDER before any LLM call.
    parser.add_argument("--provider", choices=list(DEFAULT_MODELS), default=config.LLM_PROVIDER)
    parser.add_argument("--model", help="model name; default: the provider's default model")
    arguments = parser.parse_args()
    config.configure_logging()
    llm_client = make_llm_client(arguments.provider, arguments.model)
    criteria_markdown = (CASES_DIR / "criteria.md").read_text(encoding="utf-8")
    run_eval(llm_client, criteria_markdown)


if __name__ == "__main__":
    main()
