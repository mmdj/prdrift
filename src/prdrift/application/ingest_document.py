"""Flow A, v0: turn a document into a snapshot and requirements, each made only once per version.

Usage: prdrift ingest cases/prd_discount.docx
"""

import logging
from collections.abc import Callable, Mapping
from pathlib import Path

from pydantic import BaseModel

from prdrift.application.accounting import LEDGER_FILE_NAME, LedgerEntry, new_run_id
from prdrift.application.extract_requirements import PROMPT_VERSION, extract_requirements
from prdrift.application.llm_client import LLMClient
from prdrift.application.snapshot_store import ExtractionKey, RequirementSet, SnapshotStore
from prdrift.domain.grounding import find_ungrounded_ids
from prdrift.domain.models import Requirement, Snapshot
from prdrift.domain.snapshot import compute_sha256, find_anchor_for_quote

logger = logging.getLogger(__name__)

# Reads one file into a snapshot. The readers live in adapters/documents/; the entry points pass
# one per file suffix (adapters/documents/snapshot_readers.py), so this module imports no adapter.
SnapshotReader = Callable[[Path], Snapshot]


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
    data_dir: Path,
    prompt_version: str = PROMPT_VERSION,
    run_id: str | None = None,
    *,
    snapshot_store: SnapshotStore,
    snapshot_readers: Mapping[str, SnapshotReader],
    tenant_id: str,
    run_entries: list[LedgerEntry],
) -> IngestResult:
    """Read the document into a snapshot and extract its requirements, reusing stored results.

    data_dir has no default: a default would be fixed when this module is imported, so a test that
    forgot it would write into the real data/ folder (tests/conftest.py cannot replace it). It
    holds the LLM ledger; snapshots and requirements go to snapshot_store.
    run_id and run_entries group a new extraction with the rest of a run, so the run's cost
    includes it; reused requirements add nothing to run_entries.
    """
    # Fail fast, before any work, on a format we cannot read.
    read_snapshot = snapshot_readers.get(path.suffix.lower())
    if read_snapshot is None:
        allowed_suffixes = ", ".join(snapshot_readers)
        raise ValueError(f"Unsupported file type {path.suffix!r}; allowed: {allowed_suffixes}")

    # Step 1: the snapshot. Same file bytes → same snapshot, no need to convert again.
    source_hash = compute_sha256(path.read_bytes())
    snapshot = snapshot_store.find_snapshot_by_source_hash(tenant_id, source_hash)
    reused_snapshot = snapshot is not None
    if snapshot is None:
        snapshot = read_snapshot(path)
        logger.info("snapshot built: %s", snapshot.content_hash[:12])
    else:
        logger.info("snapshot reused: %s", snapshot.content_hash[:12])

    # Step 2: the requirements. The cache key is (snapshot text, prompt version, provider, model):
    # a new prompt, provider or model must give a new extraction, not the old answer (PRD F-15).
    extraction_key = ExtractionKey(
        content_hash=snapshot.content_hash,
        prompt_version=prompt_version,
        provider=llm_client.provider,
        model=llm_client.model,
    )
    requirements = snapshot_store.load_requirements(tenant_id, extraction_key)
    reused_requirements = requirements is not None
    if requirements is None:
        # The id is made here, not inside the extraction: the stored requirement set keeps it, so
        # the cost of the extraction can be found in the ledger later.
        if run_id is None:
            run_id = new_run_id()
        # The ledger lives in the same data folder, so a test's tmp_path gets its ledger too.
        requirements = extract_requirements(
            snapshot.markdown,
            llm_client,
            prompt_version,
            run_id=run_id,
            run_entries=run_entries,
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

    # Step 3: store what is new, in one call at the end. The snapshot waits for the extraction:
    # when the LLM call fails, nothing is stored, and the next ingest only converts the file
    # again, which costs no LLM call.
    new_requirement_set = None
    if not reused_requirements:
        new_requirement_set = RequirementSet(
            key=extraction_key, requirements=requirements, extraction_run_id=run_id
        )
    if not reused_snapshot or new_requirement_set is not None:
        stored_requirements = snapshot_store.save_ingest_result(
            tenant_id, snapshot, new_requirement_set
        )
        # The store may give new requirements the ids of the document's earlier version
        # (ADR-0014): everything after this line, the PR comment included, uses the stored ids.
        if stored_requirements is not None:
            requirements = stored_requirements

    # After the save, so the ungrounded ids are the stored ones.
    ungrounded_ids = find_ungrounded_ids(requirements, snapshot.markdown)

    return IngestResult(
        snapshot=snapshot,
        requirements=requirements,
        reused_snapshot=reused_snapshot,
        reused_requirements=reused_requirements,
        ungrounded_ids=ungrounded_ids,
    )
