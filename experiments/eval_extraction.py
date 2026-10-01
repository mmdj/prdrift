"""Mini-eval: recall and precision of requirement extraction on one case with a known answer.

Run from the repo root: uv run python experiments/eval_extraction.py

Known limit: a requirement matches when an expected key phrase is inside its quote. Two requirements
that quote the same sentence both count as matches, so duplicates do not lower precision.
"""

import time
from pathlib import Path

from prdrift import config
from prdrift.application.extract_requirements import extract_requirements
from prdrift.domain.grounding import find_ungrounded_ids
from prdrift.domain.models import Requirement

AVAILABLE_MODELS = [
    "granite4.2:3b",
    "granite4.2:8b",
    "gemma4:cloud",
    "gpt-oss:20b-cloud",
]
CASE_PATH = Path("cases/prd_discount.md")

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


def choose_model() -> str | None:
    """Ask the user to pick a model by number; None means quit."""
    for number, model_name in enumerate(AVAILABLE_MODELS, start=1):
        print(f"  {number}. {model_name}")
    while True:
        choice = input(f"Choose 1-{len(AVAILABLE_MODELS)} (Enter = quit): ").strip()
        if choice == "":
            return None
        if choice.isdigit() and 1 <= int(choice) <= len(AVAILABLE_MODELS):
            return AVAILABLE_MODELS[int(choice) - 1]
        print("Type a number from the list.")


def phrase_in_quote(phrase: str, requirement: Requirement) -> bool:
    """True if the expected phrase is inside the requirement's quote (case-insensitive)."""
    return phrase.lower() in requirement.quote.lower()


def main() -> None:
    config.configure_logging()
    model = choose_model()
    if model is None:
        return
    prd_markdown = CASE_PATH.read_text(encoding="utf-8")

    start_time = time.perf_counter()
    requirements = extract_requirements(prd_markdown, model=model)
    elapsed_seconds = time.perf_counter() - start_time

    # Recall side: expected phrases that no requirement quotes.
    missed_phrases = [
        phrase
        for phrase in EXPECTED_KEY_PHRASES
        if not any(phrase_in_quote(phrase, requirement) for requirement in requirements)
    ]
    # Precision side: requirements that match no expected phrase.
    extra_requirements = [
        requirement
        for requirement in requirements
        if not any(phrase_in_quote(phrase, requirement) for phrase in EXPECTED_KEY_PHRASES)
    ]

    found_phrases = len(EXPECTED_KEY_PHRASES) - len(missed_phrases)
    matching_requirements = len(requirements) - len(extra_requirements)
    recall = found_phrases / len(EXPECTED_KEY_PHRASES)
    # Guard against division by zero when the model returns nothing.
    precision = matching_requirements / len(requirements) if requirements else 0.0
    ungrounded_ids = find_ungrounded_ids(requirements, prd_markdown)

    print(f"\n##### {model} #####")
    print(f"Found:      {len(requirements)}")
    print(f"Recall:     {found_phrases}/{len(EXPECTED_KEY_PHRASES)} = {recall:.2f}")
    print(f"Precision:  {matching_requirements}/{len(requirements)} = {precision:.2f}")
    print(f"Ungrounded: {', '.join(ungrounded_ids) or 'none'}")
    print("Missed expected phrases:")
    for phrase in missed_phrases:
        print(f"  - {phrase}")
    print("Requirements that match no expected phrase:")
    for requirement in extra_requirements:
        print(f"  - {requirement.req_id}: {requirement.quote}")
    print(f"Elapsed:    {elapsed_seconds:.1f} s")


if __name__ == "__main__":
    main()
