"""Where the application keeps snapshots and extracted requirements: the SnapshotStore port.

The port says what the application needs, not how it is stored (ARCHITECTURE §4): the storage
adapters implement it, and the entry points choose one.

Every method takes tenant_id first, so no query can forget it (AP-6).
"""

from abc import abstractmethod
from typing import Protocol

from pydantic import BaseModel

from prdrift.domain.models import Requirement, Snapshot


class ExtractionKey(BaseModel, frozen=True):
    """What one extraction depends on: same key, same requirements, no new LLM call (PRD F-15)."""

    # Hash of the snapshot's Markdown, not of the source document's bytes: a re-saved document
    # with the same text reuses the requirements.
    content_hash: str
    prompt_version: str
    # The provider is in the key because the same model behind another API can answer differently.
    provider: str
    model: str


class RequirementSet(BaseModel):
    """One new extraction result, ready to store."""

    key: ExtractionKey
    requirements: list[Requirement]
    # Ledger run of the extraction call, to find its cost later; None when the run has no id.
    extraction_run_id: str | None = None


class SnapshotStore(Protocol):
    """Anything that can store snapshots and requirement sets and find them again."""

    @abstractmethod
    def find_snapshot_by_source_hash(self, tenant_id: str, source_hash: str) -> Snapshot | None:
        """Return the stored snapshot made from a source document with these bytes, or None."""
        ...

    @abstractmethod
    def load_requirements(self, tenant_id: str, key: ExtractionKey) -> list[Requirement] | None:
        """Return the requirements stored for this key, or None if they were never extracted.

        Raise ValueError when the stored copy cannot be read: a new extraction is a paid call,
        so the user decides, not the store.
        """
        ...

    @abstractmethod
    def save_ingest_result(
        self, tenant_id: str, snapshot: Snapshot, requirement_set: RequirementSet | None
    ) -> list[Requirement] | None:
        """Store the snapshot unless it is stored already, and the new requirement set with it.

        Return the requirements as stored: a store that knows the document's earlier versions
        gives them the ids carried over by quote_key (ADR-0014), so the caller must use these and
        not the ones it passed in. Return None when requirement_set is None (reused requirements).

        The requirement set is never stored without its snapshot. A store may keep the snapshot
        when saving the set fails: the next ingest then reuses the snapshot and extracts the
        requirements again.
        """
        ...
