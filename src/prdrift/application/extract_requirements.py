"""Extract requirements from a Markdown PRD with an LLM.

Usage: uv run python -m prdrift.application.extract_requirements cases/prd_discount.md
"""

import sys
from pathlib import Path

from prdrift import config
from prdrift.adapters.llm.ollama_client import ask_model_for_json
from prdrift.domain.grounding import find_ungrounded_ids
from prdrift.domain.models import ExtractionResult, Requirement

# Repo root: this file is src/prdrift/application/, so go up 3 more folders.
REPO_ROOT = Path(__file__).parents[3]
PROMPTS_DIR = REPO_ROOT / "prompts"
# Prompt version used by default; change it only after an eval comparison.
PROMPT_VERSION = "v1"


def load_prompt(name: str, version: str) -> str:
    """Read the prompt template prompts/<name>/<version>.md."""
    prompt_path = PROMPTS_DIR / name / f"{version}.md"
    return prompt_path.read_text(encoding="utf-8")


def extract_requirements(
    prd_markdown: str,
    model: str = config.LLM_MODEL,
    prompt_version: str = PROMPT_VERSION,
) -> list[Requirement]:
    """Ask the model for the requirements in the PRD and return them validated."""
    template = load_prompt("extract_requirements", prompt_version)
    # str.replace, not str.format: the template contains JSON braces.
    prompt = template.replace("{document}", prd_markdown)
    json_schema = ExtractionResult.model_json_schema()
    raw_json = ask_model_for_json(prompt, json_schema, model)
    # Raises pydantic.ValidationError if the answer does not match the schema.
    extraction = ExtractionResult.model_validate_json(raw_json)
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

    prd_markdown = Path(sys.argv[1]).read_text(encoding="utf-8")
    requirements = extract_requirements(prd_markdown)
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
