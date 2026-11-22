"""Mini-eval: recall and precision of requirement extraction on one case with a known answer.

Run from the repo root:
    uv run --env-file .env python experiments/eval_extraction.py --provider groq
    uv run python experiments/eval_extraction.py --provider ollama --prompt-version v2 --repeats 3

Prints one table row per repeat and writes the same rows as JSON to experiments/results/.
The key phrases and their "Ambiguous" labels are read from cases/prd_discount_expected.md, so the
truth lives in one file. "Flags N/7" counts the phrases whose requirement has the expected
`ambiguous` flag; a missed phrase counts as wrong.
The requirements cache is never read: every repeat is a real LLM call. Every repeat has its own run
id; its tokens and time come from the ledger lines of that run id, as in experiments/baseline.py,
so eval reports and the ledger count in one way.

Matching is by quote only, never by req_id: our code assigns the IDs for every prompt version (an
ID in an old prompt's answer is ignored, ADR-0014), so the report shows them only to point at a
requirement within one run.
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
from typing import Any, NamedTuple

from pydantic import ValidationError

from prdrift import config
from prdrift.adapters.llm.factory import DEFAULT_MODELS, make_llm_client
from prdrift.application.accounting import (
    LEDGER_FILE_NAME,
    JsonLinesLedger,
    LedgerEntry,
    new_run_id,
    sum_ledger_entries,
)
from prdrift.application.extract_requirements import PROMPT_VERSION, extract_requirements
from prdrift.application.llm_client import LLMClient, LLMProviderError, LLMResponseError
from prdrift.domain.grounding import find_ungrounded_ids
from prdrift.domain.models import Requirement
from prdrift.domain.requirements import normalise_quote

CASE_PATH = Path("cases/prd_discount.md")
EXPECTED_PATH = Path("cases/prd_discount_expected.md")
RESULTS_DIR = Path("experiments/results")


class ExpectedPhrase(NamedTuple):
    """One row of the expected table: a key phrase of a correct requirement and its label."""

    phrase: str
    is_ambiguous: bool


def read_expected_phrases(expected_path: Path = EXPECTED_PATH) -> list[ExpectedPhrase]:
    """Read the "Key phrase" and "Ambiguous" columns of the expected table; fail fast on a bad label."""
    expected_phrases = []
    for line in expected_path.read_text(encoding="utf-8").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        # Data rows start with a row number; the header ("#") and the "---" line do not.
        if len(cells) != 3 or not cells[0].isdigit():
            continue
        _, phrase, ambiguous_label = cells
        # The label is "no" or "yes: <why>", e.g. "yes: not testable".
        if ambiguous_label != "no" and not ambiguous_label.startswith("yes"):
            raise ValueError(
                f"{expected_path}: 'Ambiguous' must be 'no' or 'yes: ...', got {line!r}"
            )
        expected_phrases.append(ExpectedPhrase(phrase, ambiguous_label.startswith("yes")))
    if not expected_phrases:
        raise ValueError(f"{expected_path}: no rows found in the expected table")
    return expected_phrases


def phrase_in_quote(phrase: str, requirement: Requirement) -> bool:
    """True if the expected phrase is inside the requirement's quote, both normalised as in grounding."""
    return normalise_quote(phrase) in normalise_quote(requirement.quote)


def match_phrases(requirements: list[Requirement], key_phrases: list[str]) -> dict[str, int]:
    """Pair expected phrases with requirements one to one; return phrase -> requirement position."""
    matches: dict[str, int] = {}
    used_positions: set[int] = set()
    for phrase in key_phrases:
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


def score_ambiguity_flags(
    requirements: list[Requirement],
    matches: dict[str, int],
    expected_phrases: list[ExpectedPhrase],
) -> list[dict[str, Any]]:
    """Compare the ambiguous flag of each matched requirement with the expected label, per phrase.

    A missed phrase has no requirement and so no flag to compare: its values are None.
    """
    flag_results = []
    for expected in expected_phrases:
        position = matches.get(expected.phrase)
        if position is None:
            flag_results.append(
                {
                    "phrase": expected.phrase,
                    "req_id": None,
                    "expected_ambiguous": expected.is_ambiguous,
                    "found_ambiguous": None,
                    "ambiguity_reason": None,
                    "is_flag_correct": None,
                }
            )
            continue
        requirement = requirements[position]
        flag_results.append(
            {
                "phrase": expected.phrase,
                "req_id": requirement.req_id,
                "expected_ambiguous": expected.is_ambiguous,
                "found_ambiguous": requirement.ambiguous,
                # The model's own explanation: it shows why a flag is wrong, not only that it is.
                "ambiguity_reason": requirement.ambiguity_reason,
                "is_flag_correct": requirement.ambiguous == expected.is_ambiguous,
            }
        )
    return flag_results


def run_once(
    llm_client: LLMClient,
    prompt_version: str,
    prd_markdown: str,
    expected_phrases: list[ExpectedPhrase],
    run_number: int,
) -> dict[str, Any]:
    """Extract once and score the result; a rejected answer becomes a row with an error."""
    run_id = new_run_id()
    # Always the file: the report reads the ledger file back after the runs.
    ledger = JsonLinesLedger(config.DATA_DIR / LEDGER_FILE_NAME)
    requirements: list[Requirement] = []
    run_entries: list[LedgerEntry] = []
    error_text = None
    try:
        requirements = extract_requirements(
            prd_markdown,
            llm_client,
            prompt_version,
            run_id=run_id,
            run_entries=run_entries,
            ledger=ledger,
        )
    except (ValidationError, LLMResponseError, LLMProviderError) as error:
        # 400, 401, 404 and an unreachable server are setup errors, not results: stop the eval.
        if isinstance(error, LLMProviderError) and not error.is_temporary:
            raise
        # A broken answer or a temporary provider failure (429, 5xx) is a result too:
        # record it and let the other repeats run.
        error_text = str(error).splitlines()[0]
    # The call's entry is in memory even when the ledger write failed. Every error caught above
    # comes after the call, so the list is never empty here; the check stays as a guard in case
    # the except clause grows.
    totals = sum_ledger_entries(run_entries) if run_entries else None

    key_phrases = [expected.phrase for expected in expected_phrases]
    matches = match_phrases(requirements, key_phrases)
    matched_positions = set(matches.values())
    flag_results = score_ambiguity_flags(requirements, matches, expected_phrases)
    return {
        "run": run_number,
        "error": error_text,
        "found": len(requirements),
        "matched": len(matches),
        "recall": len(matches) / len(key_phrases),
        # Guard against division by zero when the model returns nothing.
        "precision": len(matches) / len(requirements) if requirements else 0.0,
        # "is True": a missed phrase has None there, and it counts as wrong.
        "correct_flags": sum(1 for result in flag_results if result["is_flag_correct"] is True),
        "ambiguity_flags": flag_results,
        "ungrounded_ids": find_ungrounded_ids(requirements, prd_markdown),
        "seconds": round(totals.total_duration_ms / 1000, 2) if totals else None,
        "input_tokens": totals.input_tokens if totals else None,
        "output_tokens": totals.output_tokens if totals else None,
        "missed_phrases": [phrase for phrase in key_phrases if phrase not in matches],
        "extra_quotes": [
            f"{requirement.req_id}: {requirement.quote}"
            for position, requirement in enumerate(requirements)
            if position not in matched_positions
        ],
    }


def print_report(rows: list[dict[str, Any]], title: str, expected_count: int) -> None:
    """Print one table line per run, then what each run missed, added or flagged wrongly."""
    print(f"\n##### {title} #####")
    print("Run | Found | Recall | Precision | Flags | Ungrounded | Time, s | Tokens in / out")
    for row in rows:
        if row["error"]:
            print(f"{row['run']:>3} | rejected: {row['error']}")
            continue
        # None only when the ledger line of this run was lost.
        seconds_text = "—" if row["seconds"] is None else f"{row['seconds']:.1f}"
        print(
            f"{row['run']:>3} | {row['found']:>5} | {row['matched']}/{expected_count}    "
            f"| {row['precision']:>9.2f} | {row['correct_flags']}/{expected_count}   "
            f"| {len(row['ungrounded_ids']):>10} | {seconds_text:>7} "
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
        for result in row["ambiguity_flags"]:
            # False only: a missed phrase (None) is already listed above as missed.
            if result["is_flag_correct"] is False:
                print(
                    f"  run {row['run']} flag:   {result['req_id']} ambiguous="
                    f"{result['found_ambiguous']}, expected {result['expected_ambiguous']}: "
                    f"{result['phrase']}"
                )
                if result["ambiguity_reason"]:
                    print(f"          reason: {result['ambiguity_reason']}")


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
        "expected": EXPECTED_PATH.as_posix(),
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
    parser.add_argument(
        "--prompt-version",
        default=PROMPT_VERSION,
        help=f"prompt file version, e.g. v2 (default: {PROMPT_VERSION}, the one the product uses)",
    )
    parser.add_argument("--repeats", type=int, default=1, help="how many times to run the eval")
    arguments = parser.parse_args()
    if arguments.repeats < 1:
        parser.error("--repeats must be 1 or more")
    return arguments


def main() -> None:
    """Command-line entry: run the eval the requested number of times and report the results."""
    arguments = parse_arguments()
    config.configure_logging()
    # Read before the client is built: a broken expected table stops the eval before any LLM call.
    expected_phrases = read_expected_phrases()
    llm_client = make_llm_client(arguments.provider, arguments.model)
    prd_markdown = CASE_PATH.read_text(encoding="utf-8")

    rows: list[dict[str, Any]] = []
    try:
        for run_number in range(1, arguments.repeats + 1):
            rows.append(
                run_once(
                    llm_client, arguments.prompt_version, prd_markdown, expected_phrases, run_number
                )
            )
    finally:
        # Runs on a stopping error too, so finished repeats (and their paid tokens) are not lost;
        # the error itself still shows its traceback after this block.
        if rows:
            title = (
                f"{llm_client.provider} | {llm_client.model} | prompt {arguments.prompt_version}"
            )
            print_report(rows, title, len(expected_phrases))
            report_path = save_report(rows, llm_client, arguments.prompt_version)
            print(f"Saved: {report_path.as_posix()}")


if __name__ == "__main__":
    main()
