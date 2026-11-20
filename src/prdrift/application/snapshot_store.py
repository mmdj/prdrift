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
    """One requirement list for a snapshot, ready to store under a document."""

    key: ExtractionKey
    requirements: list[Requirement]
    # Ledger run of the extraction call, to find its cost later. None when the list was reused
    # from storage (no new call) or the run has no id.
    extraction_run_id: str | None = None


class RepositoryKey(BaseModel, frozen=True):
    """A code repository on a git host, as the host names it."""

    host: str
    # The host's own id (GitHub repository.id): it stays the same when the repository is renamed.
    external_id: int
    # "owner/name", for people; it changes on a rename.
    full_name: str


class DocumentKey(BaseModel, frozen=True):
    """Which source document a snapshot is a version of (ADR-0017)."""

    # A registered name, unique in the tenant; for a prd: file, its path in the repository.
    name: str
    # The repository of a prd: file; None for a document registered by name.
    repository: RepositoryKey | None = None


class RegisteredDocument(BaseModel):
    """What a PR check needs from a registered document: its text version and requirements."""

    snapshot: Snapshot
    requirements: list[Requirement]


class SnapshotStore(Protocol):
    """Anything that can store snapshots and requirement sets and find them again."""

    @abstractmethod
    def find_snapshot_by_source_hash(self, tenant_id: str, source_hash: str) -> Snapshot | None:
        """Return a stored snapshot made from a source document with these bytes, or None.

        The search covers the whole tenant, not one document: it only saves the conversion.
        """
        ...

    @abstractmethod
    def load_requirements(self, tenant_id: str, key: ExtractionKey) -> list[Requirement] | None:
        """Return requirements stored for this key, or None if they were never extracted.

        The search covers the whole tenant, not one document: it only saves the LLM call.
        Raise ValueError when the stored copy cannot be read: a new extraction is a paid call,
        so the user decides, not the store.
        """
        ...

    @abstractmethod
    def save_ingest_result(
        self,
        tenant_id: str,
        document: DocumentKey,
        snapshot: Snapshot,
        requirement_set: RequirementSet,
    ) -> list[Requirement]:
        """Store the snapshot and the requirement set under the document, unless stored there.

        Every ingest calls this, also when both were found in storage: a copy of another
        document's file must become a version of its own document, or its next version would
        have no earlier requirements to carry the ids over from.
        Return the requirements as stored: a store that knows the document's earlier versions
        gives them the ids carried over by quote_key (ADR-0014), so the caller must use these and
        not the ones it passed in.

        The requirement set is never stored without its snapshot. A store may keep the snapshot
        when saving the set fails: the next ingest then reuses the snapshot and extracts the
        requirements again.
        """
        ...

    @abstractmethod
    def load_registered_document(self, tenant_id: str, name: str) -> RegisteredDocument | None:
        """Return the last stored requirements of the document registered under this name, or None.

        Only documents registered by name count, not prd: files of a repository (ADR-0017).
        """
        ...
