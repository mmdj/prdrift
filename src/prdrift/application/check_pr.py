"""Check a PR diff against requirements with an LLM: one status per requirement (PRD F-08).

Usage: uv run python -m prdrift.application.check_pr cases/criteria.md cases/case3.diff
"""

import sys
from pathlib import Path

from prdrift import config
from prdrift.application.accounting import ask_with_accounting, new_run_id
from prdrift.application.extract_requirements import extract_requirements
from prdrift.application.llm_client import LLMClient
from prdrift.application.prompt_loader import load_prompt
from prdrift.domain.models import CheckResult, Requirement

PROMPT_NAME = "check_pr"
# Prompt version used by default; change it only after an eval comparison.
PROMPT_VERSION = "v1"


def format_requirements_for_prompt(requirements: list[Requirement]) -> str:
    """Write one line per requirement, with the ambiguity reason when there is one."""
    lines = []
    for requirement in requirements:
        if requirement.ambiguous:
            label = f"{requirement.req_id} (ambiguous: {requirement.ambiguity_reason})"
        else:
            label = requirement.req_id
        lines.append(f"{label}: {requirement.text}")
    return "\n".join(lines)


def check_pr(
    requirements: list[Requirement],
    diff: str,
    llm_client: LLMClient,
    prompt_version: str = PROMPT_VERSION,
    run_id: str | None = None,
    ledger_path: Path | None = None,
) -> CheckResult:
    """Ask the model for the status of every requirement in this diff and return it validated."""
    template = load_prompt(PROMPT_NAME, prompt_version)
    # str.replace, not str.format: the template contains JSON braces.
    prompt = template.replace("{requirements}", format_requirements_for_prompt(requirements))
    prompt = prompt.replace("{diff}", diff)
    if run_id is None:
        run_id = new_run_id()
    # Raises pydantic.ValidationError if the answer does not match the schema; the ledger
    # records that call as failed first.
    return ask_with_accounting(
        llm_client, prompt, CheckResult, PROMPT_NAME, prompt_version, run_id, ledger_path
    )


def main() -> None:
    """Command-line entry: extract requirements from the PRD, check the diff, print the statuses."""
    if len(sys.argv) != 3:
        print(
            "Usage: python -m prdrift.application.check_pr <prd.md> <change.diff>",
            file=sys.stderr,
        )
        sys.exit(2)
    config.configure_logging()
    # Imported here, not at the top: the application layer must not depend on adapters.
    # main() is an entry point; it moves to entrypoints/cli.py on day 6.
    from prdrift.adapters.llm.factory import make_llm_client

    # Built before reading the files: an unknown provider or a missing API key must stop the
    # program first.
    llm_client = make_llm_client(config.LLM_PROVIDER)
    prd_markdown = Path(sys.argv[1]).read_text(encoding="utf-8")
    diff = Path(sys.argv[2]).read_text(encoding="utf-8")
    # One run id for both calls, so the ledger shows what checking this one PR cost in total.
    run_id = new_run_id()
    requirements = extract_requirements(prd_markdown, llm_client, run_id=run_id)
    check_result = check_pr(requirements, diff, llm_client, run_id=run_id)

    for requirement_status in check_result.statuses:
        print(
            f"{requirement_status.req_id} | {requirement_status.status} | "
            f"{requirement_status.reason} | {requirement_status.diff_quote}"
        )
    print("Undocumented behaviour:")
    for behaviour in check_result.undocumented_behaviour:
        print(f"  - {behaviour}")
    if not check_result.undocumented_behaviour:
        print("  none")


if __name__ == "__main__":
    main()
