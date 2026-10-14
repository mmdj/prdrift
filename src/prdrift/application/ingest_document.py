"""Flow A, v0: turn a document into a snapshot and requirements, each made only once per version.

Usage: uv run python -m prdrift.application.ingest_document cases/prd_discount.docx
"""

import logging
import sys
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel

from prdrift import config
from prdrift.adapters.documents.docx_reader import read_docx_snapshot
from prdrift.adapters.documents.markdown_reader import read_markdown_snapshot
from prdrift.adapters.storage.local_files import (
    find_snapshot_by_source_hash,
    load_requirements,
    save_requirements,
    save_snapshot,
)
from prdrift.application.accounting import LEDGER_FILE_NAME
from prdrift.application.extract_requirements import PROMPT_VERSION, extract_requirements
from prdrift.application.llm_client import LLMClient
from prdrift.domain.grounding import find_ungrounded_ids
from prdrift.domain.models import Requirement, Snapshot
from prdrift.domain.snapshot import compute_sha256, find_anchor_for_quote

logger = logging.getLogger(__name__)

# One reader per supported file suffix. Other formats are out of scope for v0 (PRD NG-4).
SNAPSHOT_READERS: dict[str, Callable[[Path], Snapshot]] = {
    ".docx": read_docx_snapshot,
    ".md": read_markdown_snapshot,
}


class IngestResult(BaseModel):
    """What one ingest produced and which steps were taken from storage instead of done again."""

    snapshot: Snapshot
    requirements: list[Requirement]
    reused_snapshot: bool
    reused_requirements: bool
    # Requirements whose quote is not found in the snapshot (domain/grounding.py).
    ungrounded_ids: list[str]


def ingest_document(
    path: Path,
    llm_client: LLMClient,
    prompt_version: str = PROMPT_VERSION,
    data_dir: Path = config.DATA_DIR,
) -> IngestResult:
    """Read the document into a snapshot and extract its requirements, reusing stored results."""
    # Fail fast, before any work, on a format we cannot read.
    read_snapshot = SNAPSHOT_READERS.get(path.suffix.lower())
    if read_snapshot is None:
        allowed_suffixes = ", ".join(SNAPSHOT_READERS)
        raise ValueError(f"Unsupported file type {path.suffix!r}; allowed: {allowed_suffixes}")

    # Step 1: the snapshot. Same file bytes → same snapshot, no need to convert again.
    source_hash = compute_sha256(path.read_bytes())
    snapshot = find_snapshot_by_source_hash(source_hash, data_dir)
    reused_snapshot = snapshot is not None
    if snapshot is None:
        snapshot = read_snapshot(path)
        save_snapshot(snapshot, data_dir)
        logger.info("snapshot built: %s", snapshot.content_hash[:12])
    else:
        logger.info("snapshot reused: %s", snapshot.content_hash[:12])

    # Step 2: the requirements. The cache key is (snapshot text, prompt version, provider, model):
    # a new prompt, provider or model must give a new extraction, not the old answer (PRD F-15).
    # The provider is part of the key because the same model behind another API can answer
    # differently (another schema mode, another server build).
    provider = llm_client.provider
    model = llm_client.model
    requirements = load_requirements(
        snapshot.content_hash, prompt_version, provider, model, data_dir
    )
    reused_requirements = requirements is not None
    if requirements is None:
        # The ledger lives in the same data folder, so a test's tmp_path gets its ledger too.
        requirements = extract_requirements(
            snapshot.markdown,
            llm_client,
            prompt_version,
            ledger_path=data_dir / LEDGER_FILE_NAME,
        )
        logger.info("requirements extracted: 1 LLM call")
    else:
        logger.info("requirements reused: 0 LLM calls")

    # Anchors and grounding are cheap and deterministic, so they run every time, also on reused
    # requirements: a fix in the matching rule then reaches old results without a new LLM call.
    for requirement in requirements:
        anchor = find_anchor_for_quote(snapshot, requirement.quote)
        requirement.anchor_id = anchor.anchor_id if anchor else None
    ungrounded_ids = find_ungrounded_ids(requirements, snapshot.markdown)
    if not reused_requirements:
        save_requirements(
            snapshot.content_hash, prompt_version, provider, model, requirements, data_dir
        )

    return IngestResult(
        snapshot=snapshot,
        requirements=requirements,
        reused_snapshot=reused_snapshot,
        reused_requirements=reused_requirements,
        ungrounded_ids=ungrounded_ids,
    )


def describe_step(is_reused: bool) -> str:
    """Return "reused" or "new" for the summary line."""
    return "reused" if is_reused else "new"


def main() -> None:
    """Command-line entry: ingest one document, print its requirements and the reuse summary."""
    if len(sys.argv) != 2:
        print(
            "Usage: python -m prdrift.application.ingest_document <prd.docx|prd.md>",
            file=sys.stderr,
        )
        sys.exit(2)
    config.configure_logging()
    path = Path(sys.argv[1])
    if not path.is_file():
        sys.exit(f"File not found: {path}")

    # Imported here, not at the top: the application layer must not depend on adapters.
    # main() is an entry point; it moves to entrypoints/cli.py on day 6.
    from prdrift.adapters.llm.factory import make_llm_client

    llm_client = make_llm_client(config.LLM_PROVIDER)

    # Requirements may contain Cyrillic or Hebrew; the Windows console code page has neither.
    sys.stdout.reconfigure(encoding="utf-8")
    # No "except ValueError" here: pydantic's ValidationError is a ValueError too, and a bad model
    # answer must show its full traceback, not a one-line message.
    result = ingest_document(path, llm_client)

    for requirement in result.requirements:
        anchor_id = requirement.anchor_id or "-"
        print(f"{requirement.req_id} | {requirement.category} | {anchor_id} | {requirement.text}")

    ungrounded = ", ".join(result.ungrounded_ids) or "none"
    print(
        f"snapshot: {describe_step(result.reused_snapshot)}"
        f" | requirements: {describe_step(result.reused_requirements)}"
        f" | ungrounded: {ungrounded}"
    )


if __name__ == "__main__":
    main()
