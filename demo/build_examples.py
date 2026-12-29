"""Ask a model about the breakages of the demo shop and save its answers for the page.

Usage: uv run --env-file .env python -m demo.build_examples --provider anthropic

One call per breakage. A paid provider costs money, so its run needs the owner's yes. Without
--provider only the texts are written again and the saved answers stay.
"""

import argparse
import sys
from collections.abc import Sequence

from demo.breakages import (
    BREAKAGES,
    Breakage,
    load_shop,
    make_breakage_diff,
    number_shop_requirements,
)
from demo.live_check import make_model_answer
from demo.saved_examples import (
    ModelAnswer,
    SavedExample,
    SavedRequirement,
    get_example_path,
    load_example,
)
from evals.base_pair import BasePair
from prdrift import config
from prdrift.adapters.llm.factory import DEFAULT_MODELS, make_llm_client
from prdrift.application.accounting import (
    LEDGER_FILE_NAME,
    JsonLinesLedger,
    Ledger,
    LedgerEntry,
)
from prdrift.application.check_pr import check_pr
from prdrift.application.llm_client import LLMClient


def make_example(shop: BasePair, breakage: Breakage, answer: ModelAnswer) -> SavedExample:
    """Return the example of the breakage with the given answer."""
    requirements = tuple(
        SavedRequirement(
            req_id=requirement.req_id,
            text=requirement.text,
            expected_status=breakage.broken_statuses.get(requirement.req_id, "DONE"),
        )
        for requirement in number_shop_requirements(shop)
    )
    return SavedExample(
        name=breakage.name,
        title=breakage.title,
        explanation=breakage.explanation,
        diff=make_breakage_diff(shop, breakage),
        requirements=requirements,
        undocumented_behaviour=breakage.undocumented_behaviour,
        answer=answer,
    )


def ask_model(
    shop: BasePair, breakage: Breakage, llm_client: LLMClient, ledger: Ledger
) -> ModelAnswer:
    """Check the pull request of the breakage the way the product does and return the answer."""
    entries: list[LedgerEntry] = []
    check_result = check_pr(
        number_shop_requirements(shop),
        make_breakage_diff(shop, breakage),
        llm_client,
        run_entries=entries,
        ledger=ledger,
    )
    [entry] = entries
    return make_model_answer(check_result, entry)


def write_example(example: SavedExample) -> None:
    """Write the example file, with "\\n" line ends on every system."""
    text = example.model_dump_json(indent=2) + "\n"
    get_example_path(example.name).write_text(text, encoding="utf-8", newline="\n")


def parse_arguments(arguments: Sequence[str] | None = None) -> argparse.Namespace:
    """Read the command line."""
    parser = argparse.ArgumentParser(description="Build the saved examples of the demo page.")
    parser.add_argument("--provider", choices=sorted(DEFAULT_MODELS))
    parser.add_argument("--model", help="another model of the provider")
    parser.add_argument(
        "--breakage", choices=[breakage.name for breakage in BREAKAGES], help="only this one"
    )
    return parser.parse_args(arguments)


def main(arguments: Sequence[str] | None = None) -> int:
    """Command-line entry: write the example files, each one right after its answer."""
    options = parse_arguments(arguments)
    config.configure_logging()
    shop = load_shop()
    ledger = JsonLinesLedger(config.DATA_DIR / LEDGER_FILE_NAME)
    llm_client = make_llm_client(options.provider, options.model) if options.provider else None
    for breakage in BREAKAGES:
        if options.breakage not in (None, breakage.name):
            continue
        if llm_client is None:
            answer = load_example(breakage.name).answer
        else:
            answer = ask_model(shop, breakage, llm_client, ledger)
        write_example(make_example(shop, breakage, answer))
        print(f"written: {breakage.name}, answer of {answer.model}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
