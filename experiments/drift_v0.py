"""PR drift spike v0 (week 2): the model answers in text lines "1 | DONE | reason", parsed by hand.

Kept to show why drift_v1.py moved to structured output: splitting free text on "|" is fragile, a
JSON schema validated by Pydantic is not.

Run from the repo root: uv run python experiments/drift_v0.py
"""

import sys
import time
from pathlib import Path

from ollama import ResponseError, chat

# Models like emoji; Windows cp1252 output can't print them
sys.stdout.reconfigure(encoding="utf-8")

# Local models run on this CPU; ":cloud" / "-cloud" run on Ollama servers
MODELS = [
    "granite4.2:3b",
    "granite4.2:8b",
    "gemma4:cloud",
    "gpt-oss:20b-cloud",
]
CASES_DIR = Path("cases")

# USD per 1M tokens (input, output), ollama.com/pricing on 25.09.2026; local models are free
PRICES = {
    "gemma4:cloud": (0.14, 0.40),
    "gpt-oss:20b-cloud": (0.07, 0.30),
}

# Ground truth: what a perfect reviewer should answer for each case
EXPECTED = {
    "case1": {"1": "DONE", "2": "DONE", "3": "DONE", "EXTRA": False},
    "case2": {"1": "DONE", "2": "MISSING", "3": "DONE", "EXTRA": False},
    "case3": {"1": "DONE", "2": "DONE", "3": "DONE", "EXTRA": True},
}


def build_prompt(criteria: str, diff: str) -> str:
    """Prompt 3 from prompt_lab.py plus one EXTRA line."""
    return f"""You are a senior code reviewer.
Check whether the code change in <diff> implements every acceptance criterion in <criteria>.
Then name any behaviour in the diff that is NOT described by the criteria.

<criteria>
{criteria}</criteria>

<diff>
{diff}</diff>

Answer with one line per criterion, then one EXTRA line, nothing else, in this format:
number | DONE/MISSING/UNSURE | reason
EXTRA | behaviour not in the criteria, or none

Example answer:
1 | DONE | the function checks the user role before saving
EXTRA | none
"""


def parse_answer(text: str) -> dict[str, str]:
    """Turn lines like '2 | MISSING | reason' into {'2': 'MISSING'}."""
    verdicts = {}
    for line in text.splitlines():
        if "|" not in line:
            continue
        parts = [p.strip() for p in line.split("|")]
        verdicts[parts[0].upper()] = parts[1]
    return verdicts


def choose_model() -> str | None:
    """Show the model menu; return the chosen name, or None to quit."""
    print("Models:")
    for number, name in enumerate(MODELS, start=1):
        print(f"  {number}. {name}")
    while True:
        choice = input(f"Choose 1-{len(MODELS)} (Enter = quit): ").strip()
        if choice == "":
            return None
        if choice.isdigit() and 1 <= int(choice) <= len(MODELS):
            return MODELS[int(choice) - 1]
        print("Type a number from the list.")


def cost_usd(model: str, tokens_in: int, tokens_out: int) -> float:
    """Price of one call; 0 for local models."""
    price_in, price_out = PRICES.get(model, (0.0, 0.0))
    return (tokens_in * price_in + tokens_out * price_out) / 1_000_000


def run_eval(model: str, criteria: str) -> None:
    """Run all cases with one model and print the score."""
    print(f"\n##### {model} #####\n")
    correct = 0
    total = 0
    sum_in = 0
    sum_out = 0
    start = time.perf_counter()

    for case, expected in EXPECTED.items():
        diff = (CASES_DIR / f"{case}.diff").read_text(encoding="utf-8")
        call_start = time.perf_counter()
        try:
            response = chat(
                model=model,
                messages=[{"role": "user", "content": build_prompt(criteria, diff)}],
                options={"temperature": 0},
            )
        except ResponseError as error:
            # e.g. cloud credits are over: report and go back to the menu
            print(f"Model error: {error}\n")
            return
        call_seconds = time.perf_counter() - call_start

        # Token counts come back with the response; output includes hidden "thinking" tokens
        tokens_in = response.prompt_eval_count or 0
        tokens_out = response.eval_count or 0
        sum_in += tokens_in
        sum_out += tokens_out
        thinking = response.message.thinking or ""

        answer = response.message.content or ""
        print(f"=== {case} ===\n{answer}\n")
        print(
            f"  time {call_seconds:.1f} s | tokens in {tokens_in}, out {tokens_out}"
            f" | thinking {len(thinking)} chars | ${cost_usd(model, tokens_in, tokens_out):.6f}"
        )

        got = parse_answer(answer)
        for key, want in expected.items():
            if key == "EXTRA":
                # Any text other than "none" means the model found extra behaviour
                have = got.get("EXTRA", "none").lower() not in ("none", "")
            else:
                have = got.get(key, "?").upper()
            ok = have == want
            correct += ok  # True counts as 1, False as 0
            total += 1
            print(f"  {key}: expected {want}, got {have} -> {'OK' if ok else 'WRONG'}")
        print()

    seconds = time.perf_counter() - start
    print(f"Score: {correct}/{total} | {model} | {seconds:.0f} s")
    print(f"Tokens: in {sum_in}, out {sum_out} | cost ${cost_usd(model, sum_in, sum_out):.6f}\n")


def main() -> None:
    criteria = (CASES_DIR / "criteria.md").read_text(encoding="utf-8")
    # Keep asking until the user presses Enter, so models can be switched without editing code
    while True:
        model = choose_model()
        if model is None:
            break
        run_eval(model, criteria)


if __name__ == "__main__":
    main()
