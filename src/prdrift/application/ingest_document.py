"""Flow A, v0: turn a document into a snapshot and requirements, each made only once per version.

Usage: prdrift ingest cases/prd_discount.docx --name discounts
       prdrift ingest --jira DRIFT-41
"""

import logging
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path

from pydantic import BaseModel

from prdrift.application.accounting import Ledger, LedgerEntry, new_run_id
from prdrift.application.embed_sections import SectionStorage, embed_new_sections
from prdrift.application.extract_requirements import PROMPT_VERSION, extract_requirements
from prdrift.application.llm_client import LLMClient
from prdrift.application.pull_request_lock import DocumentLockKey, PullRequestLock, SourceLockKey
from prdrift.application.section_index import DocumentVersion
from prdrift.application.snapshot_store import (
    DocumentKey,
    ExtractionKey,
    RequirementSet,
    SnapshotStore,
)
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


def fill_anchor_ids(requirements: list[Requirement], snapshot: Snapshot) -> None:
    """Set every requirement's anchor_id to the paragraph its quote is in, or None."""
    for requirement in requirements:
        anchor = find_anchor_for_quote(snapshot, requirement.quote)
        requirement.anchor_id = anchor.anchor_id if anchor else None


def ingest_document(
    path: Path,
    llm_client: LLMClient,
    prompt_version: str = PROMPT_VERSION,
    run_id: str | None = None,
    *,
    ledger: Ledger,
    document: DocumentKey,
    snapshot_store: SnapshotStore,
    snapshot_readers: Mapping[str, SnapshotReader],
    tenant_id: str,
    run_entries: list[LedgerEntry],
    ingest_lock: PullRequestLock,
    section_storage: SectionStorage | None = None,
) -> IngestResult:
    """Read the file as the next version of the document and extract its requirements.

    Stored results are reused: the same bytes are not converted again, the same text is not
    extracted again, even when they were stored under another document of the tenant.

    ledger has no default: the caller picks the file or the table (PRDRIFT_STORAGE), as in
    ask_with_accounting(). It gets the entry of a new extraction; snapshots and requirements go
    to snapshot_store.
    run_id and run_entries group a new extraction with the rest of a run, so the run's cost
    includes it; reused requirements add nothing to run_entries.
    ingest_lock is the lock of PR runs, here keyed by the document and then by the source bytes:
    one ingest of a document, and of the same bytes, at a time, so two runs never both pay for one
    extraction.
    section_storage gets the embedded sections of a new version; None (file storage, which keeps no
    document versions) embeds nothing.
    """
    # Fail fast, before any work and before the wait, on a format we cannot read.
    read_snapshot = snapshot_readers.get(path.suffix.lower())
    if read_snapshot is None:
        allowed_suffixes = ", ".join(snapshot_readers)
        raise ValueError(f"Unsupported file type {path.suffix!r}; allowed: {allowed_suffixes}")

    # The whole ingest, from the stored-result lookups to the save, happens under the lock. A
    # second ingest of the same version waits here; then its lookups find what the first one
    # stored, and it makes 0 LLM calls and gets the same requirement ids.
    with ingest_lock.hold(DocumentLockKey(tenant_id=tenant_id, document=document)):
        # Read inside the lock: the file may change while this ingest waits.
        source_hash = compute_sha256(path.read_bytes())
        # The same bytes may be ingested under another document at this moment (a prd: file and
        # a registered name, one PRD in two repositories): this ingest then waits for it and
        # reuses its extraction. Always inside the document lock, never the other way round.
        with ingest_lock.hold(SourceLockKey(tenant_id=tenant_id, source_hash=source_hash)):
            return build_ingest_result(
                source_hash,
                path.name,
                partial(read_snapshot, path),
                llm_client,
                prompt_version,
                run_id,
                ledger=ledger,
                document=document,
                snapshot_store=snapshot_store,
                tenant_id=tenant_id,
                run_entries=run_entries,
                section_storage=section_storage,
            )


def ingest_snapshot(
    snapshot: Snapshot,
    llm_client: LLMClient,
    prompt_version: str = PROMPT_VERSION,
    run_id: str | None = None,
    *,
    ledger: Ledger,
    document: DocumentKey,
    snapshot_store: SnapshotStore,
    tenant_id: str,
    run_entries: list[LedgerEntry],
    ingest_lock: PullRequestLock,
    section_storage: SectionStorage | None = None,
) -> IngestResult:
    """Ingest a snapshot made without a file (a Jira card) as the next version of the document.

    The same steps, reuse and lock as ingest_document(); only the source is already read.
    """
    document_key = DocumentLockKey(tenant_id=tenant_id, document=document)
    source_key = SourceLockKey(tenant_id=tenant_id, source_hash=snapshot.source_hash)
    # The document first, then the source, as in ingest_document().
    with ingest_lock.hold(document_key), ingest_lock.hold(source_key):
        return build_ingest_result(
            snapshot.source_hash,
            snapshot.source_name,
            lambda: snapshot,
            llm_client,
            prompt_version,
            run_id,
            ledger=ledger,
            document=document,
            snapshot_store=snapshot_store,
            tenant_id=tenant_id,
            run_entries=run_entries,
            section_storage=section_storage,
        )


def build_ingest_result(
    source_hash: str,
    source_name: str,
    make_snapshot: Callable[[], Snapshot],
    llm_client: LLMClient,
    prompt_version: str,
    run_id: str | None,
    *,
    ledger: Ledger,
    document: DocumentKey,
    snapshot_store: SnapshotStore,
    tenant_id: str,
    run_entries: list[LedgerEntry],
    section_storage: SectionStorage | None,
) -> IngestResult:
    """Make or reuse the snapshot and the requirements, store them; the caller holds the locks.

    source_hash and source_name describe the source; make_snapshot is called only when no stored
    snapshot has that source_hash.
    """
    # Step 1: the snapshot. Same source bytes → same snapshot, no need to convert again.
    snapshot = snapshot_store.find_snapshot_by_source_hash(tenant_id, source_hash)
    reused_snapshot = snapshot is not None
    if snapshot is None:
        snapshot = make_snapshot()
        logger.info("snapshot built: %s", snapshot.content_hash[:12])
    else:
        logger.info("snapshot reused: %s", snapshot.content_hash[:12])
        # The stored snapshot may come from a copy of this file under another name: this
        # version keeps its own file name, for people.
        snapshot = snapshot.model_copy(update={"source_name": source_name})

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
        requirements = extract_requirements(
            snapshot.markdown,
            llm_client,
            prompt_version,
            run_id=run_id,
            run_entries=run_entries,
            ledger=ledger,
        )
        logger.info("requirements extracted: 1 LLM call")
    else:
        logger.info("requirements reused: 0 LLM calls")

    # Anchors and grounding are cheap and deterministic, so they run every time, also on reused
    # requirements: a fix in the matching rule then reaches old results without a new LLM call.
    # Here, so a new set is stored with its anchors.
    fill_anchor_ids(requirements, snapshot)

    # Step 3: store both under this document, in one call at the end. The snapshot waits for the
    # extraction: when the LLM call fails, nothing is stored, and the next ingest only converts
    # the file again, which costs no LLM call. Reused results are stored too: the store adds them
    # to this document only when it does not have them yet (a copy under a new name), and returns
    # the stored list either way.
    if reused_requirements:
        # No new call, so no run id: the cost belongs to the extraction that made the list.
        requirement_set = RequirementSet(key=extraction_key, requirements=requirements)
    else:
        requirement_set = RequirementSet(
            key=extraction_key, requirements=requirements, extraction_run_id=run_id
        )
    # The store may give the requirements the ids of the document's earlier version (ADR-0014):
    # everything after this line, the PR comment included, uses the stored ids.
    requirements = snapshot_store.save_ingest_result(tenant_id, document, snapshot, requirement_set)
    # Again on the stored list: a set the document already had comes back with the anchors of the
    # day it was saved.
    fill_anchor_ids(requirements, snapshot)

    # After the save, so the ungrounded ids are the stored ones.
    ungrounded_ids = find_ungrounded_ids(requirements, snapshot.markdown)

    # Step 4: the sections of this version with their vectors. The latest version is this one: it
    # was saved above, under the document's lock.
    if section_storage is not None:
        version_number = snapshot_store.find_latest_version_number(tenant_id, document)
        if version_number is not None:
            embed_new_sections(
                snapshot,
                DocumentVersion(document=document, version_number=version_number),
                section_storage,
                run_id=run_id or new_run_id(),
                run_entries=run_entries,
                ledger=ledger,
                tenant_id=tenant_id,
            )

    return IngestResult(
        snapshot=snapshot,
        requirements=requirements,
        reused_snapshot=reused_snapshot,
        reused_requirements=reused_requirements,
        ungrounded_ids=ungrounded_ids,
    )
