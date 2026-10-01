"""Extract requirements from a Markdown PRD with an LLM."""

import sys
from pathlib import Path

from prdrift import config
from prdrift.adapters.llm.ollama_client import chat_json
from prdrift.domain.gate import ungrounded
from prdrift.domain.models import ExtractionResult, Requirement

# Repo root: this file is src/prdrift/application/, so go up 3 folders more.
REPO_ROOT = Path(__file__).parents[3]
PROMPTS_DIR = REPO_ROOT / "prompts"
# Prompt version used by default; bump deliberately after an eval comparison.
PROMPT_VERSION = "v1"


def load_prompt(name: str, version: str) -> str:
    """Read the prompt template prompts/<name>/<version>.md."""
    path = PROMPTS_DIR / name / f"{version}.md"
    return path.read_text(encoding="utf-8")


def extract_requirements(
    markdown: str, model: str = config.MODEL, prompt_version: str = PROMPT_VERSION
) -> list[Requirement]:
    """Ask the model for requirements and return them as validated objects."""
    template = load_prompt("extract_requirements", prompt_version)
    # str.replace, not str.format: the template contains JSON braces.
    prompt = template.replace("{document}", markdown)
    # JSON schema built from the Pydantic model.
    schema = ExtractionResult.model_json_schema()
    answer = chat_json(prompt, schema, model)
    # Raises ValidationError if the answer breaks the schema.
    result = ExtractionResult.model_validate_json(answer)
    return result.requirements


if __name__ == "__main__":
    # Usage: py -m prdrift.application.extract_requirements cases/prd_discount.md
    markdown_path = Path(sys.argv[1])
    markdown = markdown_path.read_text(encoding="utf-8")
    requirements = extract_requirements(markdown)
    for req in requirements:
        # Collect the flags that are set; "-" when none.
        flags = []
        if req.critical:
            flags.append("critical")
        if req.ambiguous:
            flags.append("ambiguous")
        flags_text = ",".join(flags) if flags else "-"
        print(f"{req.req_id} | {req.category} | {flags_text} | {req.text}")
    # Gate: every quote must exist verbatim in the source document.
    bad_ids = ungrounded(requirements, markdown)
    if bad_ids:
        print("UNGROUNDED: " + ", ".join(bad_ids))
    else:
        print("All quotes grounded")
