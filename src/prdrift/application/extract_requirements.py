"""Extract requirements from a Markdown PRD with an LLM.

Usage: prdrift ingest cases/prd_discount.md (extraction runs inside ingest)
"""

from pathlib import Path

from prdrift.application.accounting import ask_with_accounting, new_run_id
from prdrift.application.llm_client import LLMClient
from prdrift.application.prompt_loader import load_prompt
from prdrift.domain.models import ExtractionResult, Requirement

PROMPT_NAME = "extract_requirements"
# Prompt version used by default; change it only after an eval comparison.
# v3 since 2026-10-22: on gemma4 (3 repeats) precision 1.00 vs 0.88 for v1, ambiguity flags 6/7 for
# both (week04/notes.md, day 7).
PROMPT_VERSION = "v3"


def extract_requirements(
    prd_markdown: str,
    llm_client: LLMClient,
    prompt_version: str = PROMPT_VERSION,
    run_id: str | None = None,
    ledger_path: Path | None = None,
) -> list[Requirement]:
    """Ask the model for the requirements in the PRD and return them validated."""
    template = load_prompt(PROMPT_NAME, prompt_version)
    # str.replace, not str.format: the template contains JSON braces.
    prompt = template.replace("{document}", prd_markdown)
    if run_id is None:
        run_id = new_run_id()
    # Raises pydantic.ValidationError if the answer does not match the schema; the ledger
    # records that call as failed first.
    extraction = ask_with_accounting(
        llm_client, prompt, ExtractionResult, PROMPT_NAME, prompt_version, run_id, ledger_path
    )
    return extraction.requirements
