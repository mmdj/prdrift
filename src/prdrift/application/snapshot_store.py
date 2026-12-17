"""Where the application keeps snapshots and extracted requirements: the SnapshotStore port.

The port says what the application needs, not how it is stored (ARCHITECTURE §4): the storage
adapters implement it, and the entry points choose one.

Every method takes tenant_id first, so no query can forget it (AP-6).
"""

from abc import abstractmethod
from typing import Literal, Protocol

from pydantic import BaseModel

from prdrift.domain.models import Requirement, RequirementDecision, Snapshot

# Where a decision was made: the PR comment command or the CLI command (ADR-0018).
DecisionSource = Literal["pr_command", "cli"]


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


class StoredRequirementSet(BaseModel):
    """One stored requirement set of a document, with the version it was extracted from."""

    set_id: int
    # 1, 2, 3 ... per document, in upload order.
    version_number: int
    snapshot: Snapshot
    requirements: list[Requirement]


class DocumentReviewState(BaseModel):
    """What approval and a PR check need from one document: its newest set and every decision."""

    newest: StoredRequirementSet
    # Every decision on the document, oldest first; a later one replaces an earlier one on the
    # same content (ADR-0018).
    decisions: list[RequirementDecision]


class SnapshotStore(Protocol):
    """Anything that can store snapshots and requirement sets and find them again."""

    # False for a store that cannot keep decisions (files): PR checks then use the newest list
    # and say in the comment that nobody approved it.
    keeps_approvals: bool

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
    def load_document_review(
        self, tenant_id: str, document: DocumentKey
    ) -> DocumentReviewState | None:
        """Return the newest set of a document and its decisions, or None if it has no set.

        A DocumentKey without a repository finds only a document registered by name, never a
        prd: file of some repository with the same name (ADR-0017).
        """
        ...

    @abstractmethod
    def load_document_version(
        self, tenant_id: str, document: DocumentKey, version_number: int
    ) -> DocumentReviewState | None:
        """Return the set of one version of a document and the decisions up to it, or None.

        "newest" is the last set stored for that version. The decisions are those made on sets of
        this version and older ones: a later version's decisions were not seen for this one. None
        when the document is unknown or has no such version.
        """
        ...

    @abstractmethod
    def find_latest_version_number(self, tenant_id: str, document: DocumentKey) -> int | None:
        """Return the number of the document's latest version, or None.

        None when the document is unknown, or when the store keeps no documents (files).
        """
        ...

    @abstractmethod
    def save_requirement_decisions(
        self,
        tenant_id: str,
        set_id: int,
        decisions: list[RequirementDecision],
        decided_by: str,
        source: DecisionSource,
    ) -> None:
        """Store decisions on requirements of one set, all or none, under the set's document."""
        ...
