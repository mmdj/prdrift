"""Embed the sections of a new snapshot version once and keep them for the search (PRD F-10).

The last step of an ingest: the snapshot and its requirements are stored already. No check reads the
sections yet, so an embedder that fails costs a warning, not the run (ADR-0023, amendment), and the
next ingest of the same document makes the missing vectors.
"""

import logging
from dataclasses import dataclass

from prdrift.application.accounting import AccountedEmbedder, Ledger, LedgerEntry
from prdrift.application.embedder import (
    Embedder,
    EmbeddingServiceError,
    EmbeddingsNotInstalledError,
)
from prdrift.application.section_index import (
    DocumentVersion,
    EmbeddedSection,
    EmbeddingModelKey,
    SectionIndex,
)
from prdrift.domain.models import Snapshot
from prdrift.domain.snapshot import cut_into_sections

logger = logging.getLogger(__name__)

# What an embedder raises when it gives no usable vectors: the optional packages are missing, the
# service is down, the model has no known revision or gave a bad vector (ValueError), its files
# cannot be read or downloaded (OSError). A database error is not here: it fails the run.
EMBEDDER_ERRORS = (EmbeddingsNotInstalledError, EmbeddingServiceError, ValueError, OSError)


@dataclass(frozen=True)
class SectionStorage:
    """Where the sections of a document go and the embedder that makes their vectors."""

    section_index: SectionIndex
    embedder: Embedder


def embed_new_sections(
    snapshot: Snapshot,
    version: DocumentVersion,
    section_storage: SectionStorage,
    *,
    run_id: str,
    run_entries: list[LedgerEntry],
    ledger: Ledger,
    tenant_id: str,
) -> None:
    """Cut this version into sections, embed them and store them, unless it is done already.

    A version is embedded once per model, model revision and cutter version. When the embedder
    fails (EMBEDDER_ERRORS), nothing is stored and a warning is logged. The caller holds the
    document's lock, so two runs never embed the same version together.
    """
    sections = cut_into_sections(snapshot)
    if not sections:
        logger.info("%s v%d: no text to embed", version.document.name, version.version_number)
        return
    embedder = AccountedEmbedder(section_storage.embedder, run_id)
    try:
        model = EmbeddingModelKey.from_embedder(embedder)
        if section_storage.section_index.has_sections(tenant_id, version, model):
            logger.info("sections reused: 0 embedded")
            return
        vectors = embedder.embed([section.text for section in sections])
        # The key is read again: the revision asked before the model was loaded can be older than
        # the weights that made these vectors.
        model = EmbeddingModelKey.from_embedder(embedder)
        embedded_sections = [
            EmbeddedSection(**section.model_dump(), vector=vector)
            for section, vector in zip(sections, vectors, strict=True)
        ]
        section_storage.section_index.save_sections(tenant_id, version, model, embedded_sections)
    except EMBEDDER_ERRORS as error:
        logger.warning(
            "%s v%d: its sections are not embedded, the next ingest tries again: %s: %s",
            version.document.name,
            version.version_number,
            type(error).__name__,
            error,
        )
        return
    finally:
        # Also after a failure: the requests before it may have cost money.
        embedder.write_ledger_entry(run_entries=run_entries, ledger=ledger)
    logger.info("sections embedded: %d with %s", len(embedded_sections), model.name)
