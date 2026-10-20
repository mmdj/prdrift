"""Mini-eval: recall and precision of requirement extraction on one case with a known answer.

Run from the repo root:
    uv run --env-file .env python experiments/eval_extraction.py --provider groq
    uv run python experiments/eval_extraction.py --provider ollama --prompt-version v2 --repeats 3

Prints one table row per repeat and writes the same rows as JSON to experiments/results/.
The requirements cache is never read: every repeat is a real LLM call. Every repeat has its own run
id; its tokens and time come from the ledger lines of that run id, as in experiments/baseline.py,
so eval reports and the ledger count in one way.

Matching is one to one: an expected phrase is matched by at most one requirement, and a requirement
counts for at most one phrase. So duplicates lower precision, and one huge quote cannot match
everything. Known limit: the pairing is greedy (phrases in list order, the shortest matching quote
wins), not the best possible pairing; with 7 short phrases the difference is rare.
"""

import argparse
import json
import statistics
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from prdrift import config
from prdrift.adapters.llm.factory import DEFAULT_MODELS, make_llm_client
from prdrift.application.accounting import (
    LEDGER_FILE_NAME,
    new_run_id,
    read_ledger,
    sum_ledger_entries,
)
from prdrift.application.extract_requirements import extract_requirements
from prdrift.application.llm_client import LLMClient, LLMProviderError, LLMResponseError
from prdrift.domain.grounding import find_ungrounded_ids
from prdrift.domain.models import Requirement

CASE_PATH = Path("cases/prd_discount.md")
RESULTS_DIR = Path("experiments/results")

# Key phrases of the 7 correct requirements (cases/prd_discount_expected.md).
EXPECTED_KEY_PHRASES = [
    "total of 100 or more get a 10% discount",
    "never more than 50",
    "under 100 get no discount",
    "separate line on the receipt",
    "Staff accounts never get the discount",
    "checkout should feel fast",
    "only to customers in Israel and Cyprus",
]


def phrase_in_quote(phrase: str, requirement: Requirement) -> bool:
    """True if the expected phrase is inside the requirement's quote (case-insensitive)."""
    return phrase.lower() in requirement.quote.lower()


def match_phrases(requirements: list[Requirement]) -> dict[str, int]:
    """Pair expected phrases with requirements one to one; return phrase -> requirement position."""
    matches: dict[str, int] = {}
    used_positions: set[int] = set()
    for phrase in EXPECTED_KEY_PHRASES:
        candidate_positions = [
            position
            for position, requirement in enumerate(requirements)
            if position not in used_positions and phrase_in_quote(phrase, requirement)
        ]
        if not candidate_positions:
            continue
        # The shortest quote is the most specific match, so a long quote stays free for other phrases.
        best_position = min(
            candidate_positions, key=lambda position: len(requirements[position].quote)
        )
        matches[phrase] = best_position
        used_positions.add(best_position)
    return matches


def run_once(
    llm_client: LLMClient, prompt_version: str, prd_markdown: str, run_number: int
) -> dict[str, Any]:
    """Extract once and score the result; a rejected answer becomes a row with an error."""
    run_id = new_run_id()
    ledger_path = config.DATA_DIR / LEDGER_FILE_NAME
    requirements: list[Requirement] = []
    error_text = None
    try:
        requirements = extract_requirements(
            prd_markdown, llm_client, prompt_version, run_id=run_id, ledger_path=ledger_path
        )
    except (ValidationError, LLMResponseError, LLMProviderError) as error:
        # 400, 401, 404 and an unreachable server are setup errors, not results: stop the eval.
        if isinstance(error, LLMProviderError) and not error.is_temporary:
            raise
        # A broken answer or a temporary provider failure (429, 5xx) is a result too:
        # record it and let the other repeats run.
        error_text = str(error).splitlines()[0]
    run_entries = [entry for entry in read_ledger(ledger_path) if entry.run_id == run_id]
    # No entries only when the ledger write failed (accounting.py logged the lost line).
    totals = sum_ledger_entries(run_entries) if run_entries else None

    matches = match_phrases(requirements)
    matched_positions = set(matches.values())
    return {
        "run": run_number,
        "error": error_text,
        "found": len(requirements),
        "matched": len(matches),
        "recall": len(matches) / len(EXPECTED_KEY_PHRASES),
        # Guard against division by zero when the model returns nothing.
        "precision": len(matches) / len(requirements) if requirements else 0.0,
        "ungrounded_ids": find_ungrounded_ids(requirements, prd_markdown),
        "seconds": round(totals.total_duration_ms / 1000, 2) if totals else None,
        "input_tokens": totals.input_tokens if totals else None,
        "output_tokens": totals.output_tokens if totals else None,
        "missed_phrases": [phrase for phrase in EXPECTED_KEY_PHRASES if phrase not in matches],
        "extra_quotes": [
            f"{requirement.req_id}: {requirement.quote}"
            for position, requirement in enumerate(requirements)
            if position not in matched_positions
        ],
    }


def print_report(rows: list[dict[str, Any]], title: str) -> None:
    """Print one table line per run, then what each run missed or added."""
    print(f"\n##### {title} #####")
    print("Run | Found | Recall | Precision | Ungrounded | Time, s | Tokens in / out")
    for row in rows:
        if row["error"]:
            print(f"{row['run']:>3} | rejected: {row['error']}")
            continue
        # None only when the ledger line of this run was lost.
        seconds_text = "—" if row["seconds"] is None else f"{row['seconds']:.1f}"
        print(
            f"{row['run']:>3} | {row['found']:>5} | {row['matched']}/{len(EXPECTED_KEY_PHRASES)}    "
            f"| {row['precision']:>9.2f} | {len(row['ungrounded_ids']):>10} | {seconds_text:>7} "
            f"| {row['input_tokens']} / {row['output_tokens']}"
        )
    # Rejected runs have no real recall or time, so the summary and the details skip them.
    scored_rows = [row for row in rows if not row["error"]]
    timed_rows = [row for row in scored_rows if row["seconds"] is not None]
    if len(timed_rows) > 1:
        # Median, not mean: one slow call (a cold model, a busy server) does not move it.
        median_seconds = statistics.median(row["seconds"] for row in timed_rows)
        print(f"Median time of {len(timed_rows)} scored runs: {median_seconds:.1f} s")
    for row in scored_rows:
        for phrase in row["missed_phrases"]:
            print(f"  run {row['run']} missed: {phrase}")
        for quote in row["extra_quotes"]:
            print(f"  run {row['run']} extra:  {quote}")


def save_report(rows: list[dict[str, Any]], llm_client: LLMClient, prompt_version: str) -> Path:
    """Write the rows with their settings to experiments/results/ and return the file path."""
    created_at = datetime.now(UTC)
    # Colons are not allowed in Windows file names, so the time is written as 20261010T183000Z.
    file_name = (
        f"eval_{llm_client.provider}_{prompt_version}_{created_at.strftime('%Y%m%dT%H%M%SZ')}.json"
    )
    report = {
        "provider": llm_client.provider,
        "model": llm_client.model,
        "prompt_version": prompt_version,
        "case": CASE_PATH.as_posix(),
        "created_at": created_at.isoformat(),
        "runs": rows,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = RESULTS_DIR / file_name
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report_path


def parse_arguments() -> argparse.Namespace:
    """Read --provider, --model, --prompt-version and --repeats; stop with a message on bad input."""
    parser = argparse.ArgumentParser(description=f"Extraction eval on {CASE_PATH.as_posix()}.")
    # argparse does not check the default against choices; make_llm_client() then rejects a bad
    # PRDRIFT_LLM_PROVIDER before any LLM call.
    parser.add_argument("--provider", choices=list(DEFAULT_MODELS), default=config.LLM_PROVIDER)
    parser.add_argument("--model", help="model name; default: the provider's default model")
    parser.add_argument("--prompt-version", default="v1", help="prompt file version, e.g. v2")
    parser.add_argument("--repeats", type=int, default=1, help="how many times to run the eval")
    arguments = parser.parse_args()
    if arguments.repeats < 1:
        parser.error("--repeats must be 1 or more")
    return arguments


def main() -> None:
    """Command-line entry: run the eval the requested number of times and report the results."""
    arguments = parse_arguments()
    config.configure_logging()
    llm_client = make_llm_client(arguments.provider, arguments.model)
    prd_markdown = CASE_PATH.read_text(encoding="utf-8")

    rows: list[dict[str, Any]] = []
    try:
        for run_number in range(1, arguments.repeats + 1):
            rows.append(run_once(llm_client, arguments.prompt_version, prd_markdown, run_number))
    finally:
        # Runs on a stopping error too, so finished repeats (and their paid tokens) are not lost;
        # the error itself still shows its traceback after this block.
        if rows:
            title = (
                f"{llm_client.provider} | {llm_client.model} | prompt {arguments.prompt_version}"
            )
            print_report(rows, title)
            report_path = save_report(rows, llm_client, arguments.prompt_version)
            print(f"Saved: {report_path.as_posix()}")


if __name__ == "__main__":
    main()
