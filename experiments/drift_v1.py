"""PR drift prototype v1: structured output instead of parsing "1 | DONE | reason" text lines.

Run from the repo root: uv run python experiments/drift_v1.py

Extracts requirements from cases/criteria.md once per model, then checks case1-case3 with check_pr
and scores the answers against EXPECTED (4 checks per case, 12 in total).
Per-call time and tokens come from the DEBUG log lines of the Ollama adapter (development mode).
"""

import time
from pathlib import Path

from ollama import ResponseError
from pydantic import ValidationError

from prdrift import config
from prdrift.application.check_pr import check_pr
from prdrift.application.extract_requirements import extract_requirements
from prdrift.domain.models import CheckResult

AVAILABLE_MODELS = [
    "granite4.2:3b",
    "granite4.2:8b",
    "gemma4:cloud",
    "gpt-oss:20b-cloud",
]
CASES_DIR = Path("cases")

# Ground truth (cases/expected.md): status per requirement, and whether extra behaviour exists.
EXPECTED = {
    "case1": {"REQ-001": "DONE", "REQ-002": "DONE", "REQ-003": "DONE", "EXTRA": False},
    "case2": {"REQ-001": "DONE", "REQ-002": "MISSING", "REQ-003": "DONE", "EXTRA": False},
    "case3": {"REQ-001": "DONE", "REQ-002": "DONE", "REQ-003": "DONE", "EXTRA": True},
}


def choose_model() -> str | None:
    """Show the model menu; return the chosen name, or None to quit."""
    print("Models:")
    for number, model_name in enumerate(AVAILABLE_MODELS, start=1):
        print(f"  {number}. {model_name}")
    while True:
        choice = input(f"Choose 1-{len(AVAILABLE_MODELS)} (Enter = quit): ").strip()
        if choice == "":
            return None
        if choice.isdigit() and 1 <= int(choice) <= len(AVAILABLE_MODELS):
            return AVAILABLE_MODELS[int(choice) - 1]
        print("Type a number from the list.")


def actual_answers(check_result: CheckResult) -> dict[str, str | bool]:
    """Turn the model's answer into the same shape as one EXPECTED entry."""
    answers: dict[str, str | bool] = {
        requirement_status.req_id: requirement_status.status
        for requirement_status in check_result.statuses
    }
    # Any listed behaviour means the model found something extra.
    answers["EXTRA"] = len(check_result.undocumented_behaviour) > 0
    return answers


def run_eval(model: str, criteria_markdown: str) -> None:
    """Extract requirements once, check every case with one model, and print the score."""
    print(f"\n##### {model} #####\n")
    start_time = time.perf_counter()
    try:
        requirements = extract_requirements(criteria_markdown, model=model)
    except (ResponseError, ValidationError) as error:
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
            check_result = check_pr(requirements, diff, model=model)
            answers = actual_answers(check_result)
        except (ResponseError, ValidationError) as error:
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
    print(f"Score: {correct_count}/{total_count} | {model} | {elapsed_seconds:.0f} s\n")


def main() -> None:
    config.configure_logging()
    criteria_markdown = (CASES_DIR / "criteria.md").read_text(encoding="utf-8")
    # Keep asking until the user presses Enter, so models can be switched without editing code.
    while True:
        model = choose_model()
        if model is None:
            break
        run_eval(model, criteria_markdown)


if __name__ == "__main__":
    main()
