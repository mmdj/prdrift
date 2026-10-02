"""Check a PR diff against requirements with an LLM: one status per requirement (PRD F-08).

Usage: uv run python -m prdrift.application.check_pr cases/criteria.md cases/case3.diff
"""

import sys
from pathlib import Path

from prdrift import config
from prdrift.adapters.llm.ollama_client import ask_model_for_json
from prdrift.application.extract_requirements import extract_requirements
from prdrift.application.prompt_loader import load_prompt
from prdrift.domain.models import CheckResult, Requirement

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
    model: str = config.LLM_MODEL,
    prompt_version: str = PROMPT_VERSION,
) -> CheckResult:
    """Ask the model for the status of every requirement in this diff and return it validated."""
    template = load_prompt("check_pr", prompt_version)
    # str.replace, not str.format: the template contains JSON braces.
    prompt = template.replace("{requirements}", format_requirements_for_prompt(requirements))
    prompt = prompt.replace("{diff}", diff)
    json_schema = CheckResult.model_json_schema()
    raw_json = ask_model_for_json(prompt, json_schema, model)
    # Raises pydantic.ValidationError if the answer does not match the schema.
    return CheckResult.model_validate_json(raw_json)


def main() -> None:
    """Command-line entry: extract requirements from the PRD, check the diff, print the statuses."""
    if len(sys.argv) != 3:
        print(
            "Usage: python -m prdrift.application.check_pr <prd.md> <change.diff>",
            file=sys.stderr,
        )
        sys.exit(2)
    config.configure_logging()

    prd_markdown = Path(sys.argv[1]).read_text(encoding="utf-8")
    diff = Path(sys.argv[2]).read_text(encoding="utf-8")
    requirements = extract_requirements(prd_markdown)
    check_result = check_pr(requirements, diff)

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
