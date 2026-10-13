"""Extract requirements from a Markdown PRD with an LLM.

Usage: uv run python -m prdrift.application.extract_requirements cases/prd_discount.md
"""

import sys
from pathlib import Path

from prdrift import config
from prdrift.application.ports import LLMClient
from prdrift.application.prompt_loader import load_prompt
from prdrift.domain.grounding import find_ungrounded_ids
from prdrift.domain.models import ExtractionResult, Requirement

# Prompt version used by default; change it only after an eval comparison.
PROMPT_VERSION = "v1"


def extract_requirements(
    prd_markdown: str,
    llm_client: LLMClient,
    prompt_version: str = PROMPT_VERSION,
) -> list[Requirement]:
    """Ask the model for the requirements in the PRD and return them validated."""
    template = load_prompt("extract_requirements", prompt_version)
    # str.replace, not str.format: the template contains JSON braces.
    prompt = template.replace("{document}", prd_markdown)
    json_schema = ExtractionResult.model_json_schema()
    answer = llm_client.ask_for_json(prompt, json_schema)
    # Raises pydantic.ValidationError if the answer does not match the schema.
    extraction = ExtractionResult.model_validate_json(answer.text)
    return extraction.requirements


def format_flags(requirement: Requirement) -> str:
    """Return the set flags as 'critical,ambiguous', or '-' when none is set."""
    flags = []
    if requirement.critical:
        flags.append("critical")
    if requirement.ambiguous:
        flags.append("ambiguous")
    return ",".join(flags) or "-"


def main() -> None:
    """Command-line entry: extract, print one line per requirement, then the grounding result."""
    if len(sys.argv) != 2:
        print("Usage: python -m prdrift.application.extract_requirements <prd.md>", file=sys.stderr)
        sys.exit(2)
    config.configure_logging()
    # Imported here, not at the top: the application layer must not depend on adapters.
    # main() is an entry point; it moves to entrypoints/cli.py on day 6.
    from prdrift.adapters.llm.factory import make_llm_client

    # Built before reading the file: a missing API key must stop the program first.
    llm_client = make_llm_client(config.LLM_PROVIDER)
    prd_markdown = Path(sys.argv[1]).read_text(encoding="utf-8")
    requirements = extract_requirements(prd_markdown, llm_client)
    for requirement in requirements:
        flags = format_flags(requirement)
        print(f"{requirement.req_id} | {requirement.category} | {flags} | {requirement.text}")

    # Grounding: every quote must exist word for word in the PRD.
    ungrounded_ids = find_ungrounded_ids(requirements, prd_markdown)
    if ungrounded_ids:
        print("UNGROUNDED: " + ", ".join(ungrounded_ids))
    else:
        print("All quotes grounded")


if __name__ == "__main__":
    main()
