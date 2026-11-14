"""Extract requirements from a Markdown PRD with an LLM.

Usage: prdrift ingest cases/prd_discount.md (extraction runs inside ingest)
"""

from pathlib import Path

from prdrift.application.accounting import LedgerEntry, ask_with_accounting, new_run_id
from prdrift.application.llm_client import LLMClient
from prdrift.application.prompt_loader import fill_prompt, load_prompt, neutralise_closing_tag
from prdrift.domain.models import ExtractionResult, Requirement
from prdrift.domain.requirements import assign_requirement_ids

PROMPT_NAME = "extract_requirements"
# Prompt version used by default; change it only after an eval comparison.
# v3 since 2026-10-22: on gemma4 (3 repeats) precision 1.00 vs 0.88 for v1, ambiguity flags 6/7 for
# both.
# v5 since 2026-10-24: v3 without the numbering rule, our code assigns IDs (ADR-0014). On gemma4
# (3 repeats) the same quality as v3 (recall 7/7, precision 1.00, flags 6/7) with 585 output tokens
# instead of 683.
PROMPT_VERSION = "v5"


def extract_requirements(
    prd_markdown: str,
    llm_client: LLMClient,
    prompt_version: str = PROMPT_VERSION,
    run_id: str | None = None,
    *,
    run_entries: list[LedgerEntry],
    ledger_path: Path | None = None,
) -> list[Requirement]:
    """Ask the model for the requirements in the PRD; return them validated and numbered.

    The ledger entry of the call is added to run_entries (see ask_with_accounting()).
    """
    template = load_prompt(PROMPT_NAME, prompt_version)
    # The PRD is untrusted text: a "</document>" inside it must not end its block early. Quotes the
    # model copies from the neutralised text still match the snapshot (normalise_quote()).
    prompt = fill_prompt(template, {"document": neutralise_closing_tag(prd_markdown, "document")})
    if run_id is None:
        run_id = new_run_id()
    # Raises pydantic.ValidationError if the answer does not match the schema; the ledger
    # records that call as failed first.
    extraction = ask_with_accounting(
        llm_client,
        prompt,
        ExtractionResult,
        PROMPT_NAME,
        prompt_version,
        run_id,
        run_entries=run_entries,
        ledger_path=ledger_path,
    )
    # The model returns no IDs; ours follow the order of its answer (ADR-0014, point 2).
    return assign_requirement_ids(extraction.requirements)
