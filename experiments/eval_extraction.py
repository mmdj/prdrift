"""Mini-eval: recall and precision of requirement extraction on one case with a known answer.

Run from the repo root: uv run python experiments/eval_extraction.py
"""

import time
from pathlib import Path

from prdrift.application.extract_requirements import extract_requirements
from prdrift.domain.gate import ungrounded

MODELS = [
    "granite4.2:3b",
    "granite4.2:8b",
    "gemma4:cloud",
    "gpt-oss:20b-cloud",
]
CASE_PATH = Path("cases/prd_discount.md")

# Key phrases of the 7 correct requirements (cases/prd_discount_expected.md).
EXPECTED = [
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
    for number, name in enumerate(MODELS, start=1):
        print(f"  {number}. {name}")
    while True:
        choice = input(f"Choose 1-{len(MODELS)} (Enter = quit): ").strip()
        if choice == "":
            return None
        if choice.isdigit() and 1 <= int(choice) <= len(MODELS):
            return MODELS[int(choice) - 1]
        print("Type a number from the list.")


def matches(phrase: str, quote: str) -> bool:
    """A requirement matches an expected phrase when the phrase is inside its quote."""
    return phrase.lower() in quote.lower()


def main() -> None:
    model = choose_model()
    if model is None:
        return
    markdown = CASE_PATH.read_text(encoding="utf-8")

    start = time.perf_counter()
    requirements = extract_requirements(markdown, model=model)
    seconds = time.perf_counter() - start

    # Recall side: which expected phrases were found by at least one requirement.
    missed = []
    for phrase in EXPECTED:
        found = False
        for req in requirements:
            if matches(phrase, req.quote):
                found = True
        if not found:
            missed.append(phrase)
    matched_expected = len(EXPECTED) - len(missed)

    # Precision side: which requirements match at least one expected phrase.
    unmatched = []
    for req in requirements:
        found = False
        for phrase in EXPECTED:
            if matches(phrase, req.quote):
                found = True
        if not found:
            unmatched.append(req)
    matched_requirements = len(requirements) - len(unmatched)

    recall = matched_expected / len(EXPECTED)
    # Guard against division by zero when the model returns nothing.
    if requirements:
        precision = matched_requirements / len(requirements)
    else:
        precision = 0.0

    print(f"\n##### {model} #####")
    print(f"Found:      {len(requirements)}")
    print(f"Recall:     {matched_expected}/{len(EXPECTED)} = {recall:.2f}")
    print(f"Precision:  {matched_requirements}/{len(requirements)} = {precision:.2f}")
    bad_ids = ungrounded(requirements, markdown)
    print(f"Ungrounded: {', '.join(bad_ids) if bad_ids else 'none'}")
    print("Missed expected:")
    for phrase in missed:
        print(f"  - {phrase}")
    print("Requirements that matched nothing:")
    for req in unmatched:
        print(f"  - {req.req_id}: {req.quote}")
    print(f"Elapsed:    {seconds:.1f} s")


if __name__ == "__main__":
    main()
