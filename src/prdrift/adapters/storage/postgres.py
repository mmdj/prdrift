"""PostgreSQL storage of PRDrift: the tables as SQLAlchemy 2.0 classes and the SnapshotStore.

The tables follow docs/db_schema_draft.md §1, §2.1-§2.12, §2.14, §2.16 and the decisions
of ADR-0018 and ADR-0020. PostgresSnapshotStore at the end of the file implements the
SnapshotStore port (application/snapshot_store.py) and is the only code that reads and writes the
document rows; the ledger, the webhook deliveries, the check cache, our PR comments, the runs and
the merges are read and written in postgres_records.py.
The pydantic models in domain/ stay separate from these classes (AP-2), and every class name ends
with "Row" so the two are never mixed up. There are no relationship() attributes: the store loads
related rows with its own queries, so nothing can load them unnoticed.

Alembic builds its migrations from Base.metadata (alembic/env.py). A change here needs a new
revision in alembic/versions/; the migration test against a real database fails while they differ.

Rules of the draft (§1) that shape every table:
- every table has tenant_id, the first column of every key and index the code queries by (AP-6);
- a child points to its parent by (tenant_id, id), so a row of one tenant can never point to a row
  of another tenant: each parent has UNIQUE (tenant_id, id) as the target of that key;
- closed lists are text with a CHECK, not a Postgres ENUM, because adding a value to an ENUM is a
  harder migration.
"""

import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, ClassVar, get_args

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ColumnElement,
    Connection,
    DateTime,
    Engine,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    MetaData,
    Numeric,
    Select,
    Text,
    UniqueConstraint,
    func,
    select,
)

# Renamed on import: "text" is also a column of the requirements table.
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from prdrift.adapters.storage.delivery_status import DeliveryStatus
from prdrift.application.accounting import CallKind
from prdrift.application.run_history import RunOutcome, RunTrigger
from prdrift.application.snapshot_store import (
    DecisionSource,
    DocumentKey,
    DocumentReviewState,
    ExtractionKey,
    RepositoryKey,
    RequirementSet,
    StoredRequirementSet,
)
from prdrift.domain.models import (
    Category,
    Decision,
    Requirement,
    RequirementDecision,
    Snapshot,
    SourceKind,
    Status,
)
from prdrift.domain.requirement_review import find_latest_decisions
from prdrift.domain.requirements import (
    carry_over_requirement_ids,
    choose_previous_requirements,
    make_content_hash,
    read_requirement_number,
    validate_stored_requirement,
)

logger = logging.getLogger(__name__)

# Names for keys, checks and indexes that are not named by hand. Without them Postgres invents
# names, and a later migration that drops a constraint would not know its name. Keys over many
# columns get a short name by hand below, because Postgres cuts names after 63 characters.
NAMING_CONVENTION = {
    "pk": "pk_%(table_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
}

REPOSITORY_HOSTS = ("github",)
DECISIONS: tuple[str, ...] = get_args(Decision)
DECISION_SOURCES: tuple[str, ...] = get_args(DecisionSource)
# get_args() turns Literal["docx", "markdown"] into ("docx", "markdown"), so the CHECK lists
# below always match the domain models. The migration keeps its own copy (it must never change).
SOURCE_KINDS: tuple[str, ...] = get_args(SourceKind)
CATEGORIES: tuple[str, ...] = get_args(Category)
# An LLM call or the embeddings of one run (ADR-0023 point 8).
LEDGER_CALL_KINDS: tuple[str, ...] = get_args(CallKind)
STATUSES: tuple[str, ...] = get_args(Status)
RUN_TRIGGERS: tuple[str, ...] = get_args(RunTrigger)
RUN_OUTCOMES: tuple[str, ...] = get_args(RunOutcome)
DELIVERY_STATUSES: tuple[str, ...] = get_args(DeliveryStatus)
# Display ids carry three or more digits: the counter never reuses a number, so a long-lived
# document goes past REQ-999 (ADR-0014). [0-9], not \d: \d may match more than ASCII digits.
REQ_ID_SQL_PATTERN = "^REQ-[0-9]{3,}$"


def make_allowed_values_check(column_name: str, allowed_values: tuple[str, ...]) -> str:
    """Return the SQL of a CHECK like "kind IN ('docx', 'markdown')".

    The values are our own constants, never user input, so building SQL text from them is safe.
    """
    quoted_values = ", ".join(f"'{value}'" for value in allowed_values)
    return f"{column_name} IN ({quoted_values})"


def make_sha256_check(column_name: str) -> str:
    """Return the SQL of a CHECK that the column holds a sha256 hex digest (64 of 0-9, a-f)."""
    return f"{column_name} ~ '^[0-9a-f]{{64}}$'"


def make_git_sha_check(column_name: str) -> str:
    """Return the SQL of a CHECK that the column holds a git commit id: SHA-1 or SHA-256."""
    return f"{column_name} ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'"


class Base(DeclarativeBase):
    """Parent of every table class; Base.metadata is the whole schema."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    # Python type in Mapped[...] → database type. Without this map str becomes VARCHAR and
    # datetime a time without a time zone; the draft wants text and timestamptz (UTC).
    # ClassVar: a setting of the class itself, not a column.
    type_annotation_map: ClassVar[dict[Any, Any]] = {
        str: Text,
        datetime: DateTime(timezone=True),
    }


class TenantRow(Base):
    """One customer; every other row belongs to exactly one tenant (§2.1, mutable)."""

    __tablename__ = "tenants"

    # A short slug that never changes. The first row is "local", the value the ledger and the
    # cache keys already use, so old ledger lines and cache keys stay valid.
    tenant_id: Mapped[str] = mapped_column(primary_key=True)
    display_name: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class RepositoryRow(Base):
    """One code repository on a git host (§2.2, mutable)."""

    __tablename__ = "repositories"
    __table_args__ = (
        # Target of the composite keys (tenant_id, repository_id) of the child tables.
        UniqueConstraint("tenant_id", "id"),
        # Query: webhook delivery → which repository and tenant. One repository belongs to one
        # tenant, so this key has no tenant_id.
        UniqueConstraint("host", "external_id"),
        # A second host waits for PRD OQ-10.
        CheckConstraint(make_allowed_values_check("host", REPOSITORY_HOSTS), name="host_known"),
    )

    # Identity(always=True) is GENERATED ALWAYS AS IDENTITY: Postgres numbers the rows itself and
    # refuses an id sent by the code.
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.tenant_id"))
    host: Mapped[str]
    # GitHub repository.id from the payload: it stays the same when the repository is renamed.
    external_id: Mapped[int] = mapped_column(BigInteger)
    # "owner/name"; updated when GitHub reports a rename.
    full_name: Mapped[str]
    created_at: Mapped[datetime]


class SourceDocumentRow(Base):
    """One registered PRD, the same document across all its versions (§2.3, mutable)."""

    __tablename__ = "source_documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        # MATCH SIMPLE (the default): when repository_id is NULL the key is not checked, so a
        # document registered by name needs no repository.
        ForeignKeyConstraint(
            ["tenant_id", "repository_id"], ["repositories.tenant_id", "repositories.id"]
        ),
        CheckConstraint(make_allowed_values_check("kind", SOURCE_KINDS), name="kind_known"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    # Its own key to tenants: the key through repositories is not checked when repository_id is
    # NULL.
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.tenant_id"))
    # The registered name (ADR-0017); for a prd: file, its path in the repository.
    name: Mapped[str]
    kind: Mapped[str]
    # Set only for a prd: file in a repository.
    repository_id: Mapped[int | None] = mapped_column(BigInteger)
    # Next number for REQ-NNN (ADR-0014: never reused). Read and raised in one transaction with
    # SELECT ... FOR UPDATE, so two parallel ingests cannot take the same number.
    next_requirement_number: Mapped[int] = mapped_column(server_default=sql_text("1"))
    created_at: Mapped[datetime]


# Partial unique indexes: each holds only the rows that match its WHERE. A name is unique per
# tenant among documents outside a repository, and per repository among prd: files.
# Query: a PR check loads the approved list by name inside the tenant (ADR-0017), and
# "prdrift ingest --name".
Index(
    "uq_source_documents_tenant_id_name",
    SourceDocumentRow.tenant_id,
    SourceDocumentRow.name,
    unique=True,
    postgresql_where=SourceDocumentRow.repository_id.is_(None),
)
# Query: a prd: entry of .prdrift.yml → its document.
Index(
    "uq_source_documents_tenant_id_repository_id_name",
    SourceDocumentRow.tenant_id,
    SourceDocumentRow.repository_id,
    SourceDocumentRow.name,
    unique=True,
    postgresql_where=SourceDocumentRow.repository_id.is_not(None),
)


class SnapshotRow(Base):
    """One version of a document as Markdown (§2.4, INSERT only)."""

    __tablename__ = "snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "source_document_id"],
            ["source_documents.tenant_id", "source_documents.id"],
        ),
        UniqueConstraint("tenant_id", "id"),
        # Target of the pinned key from requirement_sets: a set's copied document id must be its
        # snapshot's document (§1).
        UniqueConstraint("tenant_id", "source_document_id", "id"),
        # Query: the latest snapshot of a document (ORDER BY version_number DESC LIMIT 1).
        UniqueConstraint("tenant_id", "source_document_id", "version_number"),
        # Query: the same file bytes again → reuse the snapshot.
        Index("ix_snapshots_tenant_id_source_hash", "tenant_id", "source_hash"),
        CheckConstraint(
            make_allowed_values_check("source_kind", SOURCE_KINDS), name="source_kind_known"
        ),
        CheckConstraint(make_sha256_check("source_hash"), name="source_hash_sha256"),
        CheckConstraint(make_sha256_check("content_hash"), name="content_hash_sha256"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    tenant_id: Mapped[str]
    source_document_id: Mapped[int] = mapped_column(BigInteger)
    # 1, 2, 3 ... per document, in ingest order.
    version_number: Mapped[int]
    # A copy of the document kind at that moment.
    source_kind: Mapped[str]
    # The file name, for people.
    source_name: Mapped[str]
    # Hash of the original bytes: "convert again?" (F-02).
    source_hash: Mapped[str]
    # Hash of the Markdown: "extract again?" (F-02).
    content_hash: Mapped[str]
    # Revision id from Google Docs and similar sources (M6); NULL for files.
    source_revision: Mapped[str | None]
    markdown: Mapped[str]
    # Lists of Anchor and DocComment (domain/models.py) as JSON.
    anchors: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    comments: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    created_at: Mapped[datetime]


class SnapshotSectionRow(Base):
    """One PRD section of a snapshot with its embedding, for the search by meaning (INSERT only).

    Only PRD text is here. Code of a client, its text and its vectors, is never stored (PRD OQ-11).
    """

    __tablename__ = "snapshot_sections"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "snapshot_id"], ["snapshots.tenant_id", "snapshots.id"]),
        # Query: the sections of one snapshot for one cutter version, model and revision. The same
        # section saved twice keeps one row; a new revision or a new cutter adds its own rows.
        # There is no vector index (HNSW) on purpose. A search reads one snapshot, usually tens of
        # sections, so comparing all of them is fast and exact. HNSW is approximate, and it looks
        # through the sections of every tenant first, so it can miss the ones we search in.
        UniqueConstraint(
            "tenant_id",
            "snapshot_id",
            "model_name",
            "model_revision",
            "cutter_version",
            "anchor_id",
            "part_number",
            name="uq_snapshot_sections_embedded_section",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    tenant_id: Mapped[str]
    snapshot_id: Mapped[int] = mapped_column(BigInteger)
    # SECTION_CUTTER_VERSION (domain/snapshot.py) of the code that cut the sections.
    cutter_version: Mapped[int]
    # The anchor of the section's first line in the snapshot.
    anchor_id: Mapped[str]
    # 1, or 2, 3 ... for the next pieces of one very long line.
    part_number: Mapped[int]
    text: Mapped[str]
    # Vectors of two models, or of two revisions of one model, are never compared (ADR-0022).
    model_name: Mapped[str]
    model_revision: Mapped[str]
    # No fixed size: bge-m3 makes 1024 numbers, the fallback model 384 (ADR-0022), and a search
    # compares only vectors of one model. A fixed size would be needed only for a vector index.
    embedding: Mapped[list[float]] = mapped_column(Vector())
    created_at: Mapped[datetime]


class RequirementSetRow(Base):
    """One extraction result: snapshot × prompt version × provider × model (§2.5, INSERT only).

    It has no approval columns: a person decides on each requirement (RequirementDecisionRow).
    """

    __tablename__ = "requirement_sets"
    __table_args__ = (
        # One key for both columns, so the copied document id is always the snapshot's document.
        ForeignKeyConstraint(
            ["tenant_id", "source_document_id", "snapshot_id"],
            ["snapshots.tenant_id", "snapshots.source_document_id", "snapshots.id"],
            name="fk_requirement_sets_snapshot",
        ),
        UniqueConstraint("tenant_id", "id"),
        # Query: requirements already extracted for this key → 0 LLM calls.
        UniqueConstraint(
            "tenant_id",
            "snapshot_id",
            "extraction_prompt_version",
            "provider",
            "model",
            name="uq_requirement_sets_extraction_key",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    tenant_id: Mapped[str]
    snapshot_id: Mapped[int] = mapped_column(BigInteger)
    # A copy from the snapshot, so "approved set of a document" needs no join.
    source_document_id: Mapped[int] = mapped_column(BigInteger)
    extraction_prompt_version: Mapped[str]
    provider: Mapped[str]
    model: Mapped[str]
    # Ledger run_id of the extraction call, to find its cost.
    extraction_run_id: Mapped[uuid.UUID | None]
    created_at: Mapped[datetime]


class RequirementRow(Base):
    """One atomic requirement of a requirement set (§2.6, INSERT only)."""

    __tablename__ = "requirements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "requirement_set_id"],
            ["requirement_sets.tenant_id", "requirement_sets.id"],
        ),
        UniqueConstraint("tenant_id", "id"),
        # Target of the pinned key from requirement_statuses (§1, built later).
        UniqueConstraint("tenant_id", "requirement_set_id", "id"),
        # One display id once per set. No unique on quote_key: one sentence can hold two
        # atomic requirements.
        UniqueConstraint("requirement_set_id", "req_id"),
        # Query: load a set in document order, for a check or the CLI.
        Index(
            "ix_requirements_tenant_id_requirement_set_id_position",
            "tenant_id",
            "requirement_set_id",
            "position",
        ),
        CheckConstraint(f"req_id ~ '{REQ_ID_SQL_PATTERN}'", name="req_id_format"),
        CheckConstraint(make_sha256_check("quote_key"), name="quote_key_sha256"),
        CheckConstraint(make_allowed_values_check("category", CATEGORIES), name="category_known"),
        CheckConstraint("phase >= 1", name="phase_positive"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    tenant_id: Mapped[str]
    requirement_set_id: Mapped[int] = mapped_column(BigInteger)
    # Display id, carried over between versions by quote_key (ADR-0014).
    req_id: Mapped[str]
    # Identity of a requirement across versions.
    quote_key: Mapped[str]
    # Order in the document; the display number does not give the order.
    position: Mapped[int]
    text: Mapped[str]
    quote: Mapped[str]
    anchor_id: Mapped[str | None]
    category: Mapped[str]
    critical: Mapped[bool]
    ambiguous: Mapped[bool]
    ambiguity_reason: Mapped[str | None]
    phase: Mapped[int] = mapped_column(server_default=sql_text("1"))


class RequirementDecisionRow(Base):
    """A decision of a person on one requirement content (ADR-0018, INSERT only).

    The latest row per (document, quote_key, content_hash) counts, so a person can change their
    mind and the earlier rows stay for the audit.
    """

    __tablename__ = "requirement_decisions"
    __table_args__ = (
        # Named by hand: the generated names are longer than the 63 characters Postgres keeps.
        ForeignKeyConstraint(
            ["tenant_id", "source_document_id"],
            ["source_documents.tenant_id", "source_documents.id"],
            name="fk_requirement_decisions_document",
        ),
        # The set the person saw: which version they decided on.
        ForeignKeyConstraint(
            ["tenant_id", "requirement_set_id"],
            ["requirement_sets.tenant_id", "requirement_sets.id"],
            name="fk_requirement_decisions_set",
        ),
        UniqueConstraint("tenant_id", "id"),
        # Query: every decision of a document, oldest first (load_document_review()).
        Index(
            "ix_requirement_decisions_document",
            "tenant_id",
            "source_document_id",
            "id",
        ),
        CheckConstraint(make_allowed_values_check("decision", DECISIONS), name="decision_known"),
        CheckConstraint(
            make_allowed_values_check("decision_source", DECISION_SOURCES),
            name="decision_source_known",
        ),
        CheckConstraint(make_sha256_check("quote_key"), name="quote_key_sha256"),
        CheckConstraint(make_sha256_check("content_hash"), name="content_hash_sha256"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    tenant_id: Mapped[str]
    source_document_id: Mapped[int] = mapped_column(BigInteger)
    requirement_set_id: Mapped[int] = mapped_column(BigInteger)
    quote_key: Mapped[str]
    # sha256 of what a check is sent of the requirement (make_content_hash()), for the audit and
    # for queries by hand. The code computes it again from the stored requirement on every load,
    # like quote_key, so a later change of the hash rule needs no migration of this column.
    content_hash: Mapped[str]
    # "accepted" or "not_a_requirement" (the decision_known check). Text is named on purpose: a
    # Literal type alone would make SQLAlchemy create a database enum instead of a text column.
    decision: Mapped[Decision] = mapped_column(Text)
    # The requirement exactly as the person saw it, so the audit can show what was decided.
    # none_as_null: Python None becomes SQL NULL, which NOT NULL refuses; without it None would be
    # stored as the JSON value null, and a decision without content would pass.
    requirement: Mapped[dict[str, Any]] = mapped_column(JSONB(none_as_null=True))
    # A GitHub login (/drift approve, /drift reject) or the user of the computer (prdrift approve).
    decided_by: Mapped[str]
    decided_at: Mapped[datetime]
    # "pr_command" or "cli".
    decision_source: Mapped[str]
    # Why it is not a requirement, when the person said it.
    reason: Mapped[str | None]


class LlmCallRow(Base):
    """One LLM call with its tokens, time and money: the ledger (§2.10, INSERT only).

    The same fields as LedgerEntry (application/accounting.py), so data/ledger.jsonl can be loaded
    into it once ("prdrift import-ledger").
    """

    __tablename__ = "llm_calls"
    __table_args__ = (
        # Query: the calls of one run (support, audit). The PR comment footer does not read it:
        # it sums the run's entries in memory.
        Index("ix_llm_calls_tenant_id_run_id", "tenant_id", "run_id"),
        # Query: totals per provider and model over a period ("prdrift ledger"; later the budget
        # per tenant and month, NFR-13).
        Index("ix_llm_calls_tenant_id_called_at", "tenant_id", "called_at"),
        CheckConstraint(make_sha256_check("input_hash"), name="input_hash_sha256"),
        CheckConstraint(
            make_allowed_values_check("call_kind", LEDGER_CALL_KINDS), name="call_kind_known"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    tenant_id: Mapped[str]
    # No key to a runs table (draft D-6): calls are written during the run, and "prdrift ingest"
    # makes calls that belong to no PR run at all.
    run_id: Mapped[uuid.UUID]
    # When the call ended (the "timestamp" of a ledger line).
    called_at: Mapped[datetime]
    provider: Mapped[str]
    model: Mapped[str]
    prompt_name: Mapped[str]
    prompt_version: Mapped[str]
    model_version: Mapped[str | None]
    stop_reason: Mapped[str | None]
    error_type: Mapped[str | None]
    # sha256 of the prompt: shows that two calls had the same input without storing it.
    input_hash: Mapped[str]
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    cache_read_input_tokens: Mapped[int | None]
    cache_write_input_tokens: Mapped[int | None]
    duration_ms: Mapped[int]
    # numeric, not a float: a float loses cents when many small costs are summed.
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    ok: Mapped[bool]
    # "llm" or "embedding"; the rows written before revision 0009 are LLM calls.
    call_kind: Mapped[str] = mapped_column(server_default=sql_text("'llm'"))
    # How many texts an embedding row sent; NULL for an LLM call.
    text_count: Mapped[int | None]
    # Set when input_tokens is an estimate, and says how it was made.
    token_count_note: Mapped[str | None]


class WebhookDeliveryRow(Base):
    """One GitHub delivery seen and the state of its run, for the dedupe (§2.11, deleted by age)."""

    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "repository_id"], ["repositories.tenant_id", "repositories.id"]
        ),
        CheckConstraint(
            make_allowed_values_check("status", DELIVERY_STATUSES), name="status_known"
        ),
        # Query: delete the deliveries older than 30 days.
        Index("ix_webhook_deliveries_received_at", "received_at"),
    )

    # X-GitHub-Delivery, a GUID unique across GitHub. The key is not tenant-first on purpose: the
    # dedupe must work before anything else in the delivery is trusted.
    delivery_id: Mapped[str] = mapped_column(primary_key=True)
    tenant_id: Mapped[str]
    # NULL for now: the repository row is written later in the run, by the snapshot store.
    repository_id: Mapped[int | None] = mapped_column(BigInteger)
    event: Mapped[str]
    action: Mapped[str | None]
    received_at: Mapped[datetime]
    # "received" while the run works, then "done" or "failed" (delivery_status.py).
    status: Mapped[str]
    # When the status last changed: a "received" row older than the stale limit lost its run.
    updated_at: Mapped[datetime]


class CheckCacheRow(Base):
    """One finished check under its exact-cache key (§2.12, mutable: upsert)."""

    __tablename__ = "check_cache"
    __table_args__ = (
        # Query: delete the entries unused for 90 days.
        Index("ix_check_cache_last_used_at", "last_used_at"),
        CheckConstraint(make_sha256_check("cache_key"), name="cache_key_sha256"),
        CheckConstraint(make_sha256_check("content_hash"), name="content_hash_sha256"),
        CheckConstraint(make_sha256_check("diff_hash"), name="diff_hash_sha256"),
    )

    # Primary key (tenant_id, cache_key) — query: an exact cache hit.
    tenant_id: Mapped[str] = mapped_column(primary_key=True)
    # make_check_cache_key(); the tenant is inside the key too.
    cache_key: Mapped[str] = mapped_column(primary_key=True)
    # The parts of the key as columns: "drop every entry of check prompt v5" is one DELETE.
    content_hash: Mapped[str]
    diff_hash: Mapped[str]
    extraction_prompt_version: Mapped[str]
    check_prompt_version: Mapped[str]
    provider: Mapped[str]
    model: Mapped[str]
    # The CheckResult as JSON. none_as_null: Python None becomes SQL NULL, which NOT NULL refuses.
    check_result: Mapped[dict[str, Any]] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime]
    # Moved forward on every hit, so the age rule deletes only entries nobody uses.
    last_used_at: Mapped[datetime]


class SearchQueryRow(Base):
    """The search query of one requirement text under its cache key (ADR-0025, upsert)."""

    __tablename__ = "search_queries"
    __table_args__ = (CheckConstraint(make_sha256_check("query_key"), name="query_key_sha256"),)

    # Primary key (tenant_id, query_key) - query: a cache hit.
    tenant_id: Mapped[str] = mapped_column(primary_key=True)
    # make_search_query_key(): sha256 of the requirement text, prompt version, provider and model.
    query_key: Mapped[str] = mapped_column(primary_key=True)
    # The parts of the key as columns: "drop every entry of rewrite prompt v1" is one DELETE.
    prompt_version: Mapped[str]
    provider: Mapped[str]
    model: Mapped[str]
    english_text: Mapped[str]
    # The LLM's code keywords as a JSON list of strings.
    keywords: Mapped[list[str]] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime]


class PullRequestCommentRow(Base):
    """Our visible comment on one pull request (§2.14, mutable: upsert, ADR-0020).

    The next run updates or minimizes the comment by its id, without reading the PR conversation.
    """

    __tablename__ = "pull_request_comments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "repository_id"], ["repositories.tenant_id", "repositories.id"]
        ),
        CheckConstraint(make_sha256_check("result_fingerprint"), name="result_fingerprint_sha256"),
    )

    # Primary key (tenant_id, repository_id, pull_request_number) — query: our comment on this PR.
    tenant_id: Mapped[str] = mapped_column(primary_key=True)
    repository_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    pull_request_number: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    # GitHub's REST id of the comment: PATCH /issues/comments/{comment_id}.
    comment_id: Mapped[int] = mapped_column(BigInteger)
    # GitHub's GraphQL id of the comment: minimizeComment needs it.
    node_id: Mapped[str]
    # sha256 of the body without run id and cost: the same value means the same result.
    result_fingerprint: Mapped[str]
    updated_at: Mapped[datetime]


class AnalysisRunRow(Base):
    """One finished run of a PR check (§2.7, INSERT only).

    Written once, when the run ends, so the row never needs an UPDATE. The start is in the log.
    """

    __tablename__ = "analysis_runs"
    __table_args__ = (
        # MATCH SIMPLE: a run with no repository (a CLI check, later) is not checked by this key.
        ForeignKeyConstraint(
            ["tenant_id", "repository_id"], ["repositories.tenant_id", "repositories.id"]
        ),
        # Target of the composite key from run_document_checks.
        UniqueConstraint("tenant_id", "run_id"),
        # Query: the runs of one PR, newest first (support, and "changed since the last check",
        # PRD OQ-16). Postgres reads an index backwards just as fast, so no DESC is needed.
        Index(
            "ix_analysis_runs_pull_request",
            "tenant_id",
            "repository_id",
            "pull_request_number",
            "finished_at",
        ),
        CheckConstraint(make_allowed_values_check("trigger", RUN_TRIGGERS), name="trigger_known"),
        CheckConstraint(make_allowed_values_check("outcome", RUN_OUTCOMES), name="outcome_known"),
        # A failed run always says why, and only a failed run has an error.
        CheckConstraint(
            "(outcome = 'failed') = (error_type IS NOT NULL)", name="error_type_when_failed"
        ),
        CheckConstraint(make_git_sha_check("base_sha"), name="base_sha_git_sha"),
        CheckConstraint(make_git_sha_check("head_sha"), name="head_sha_git_sha"),
        CheckConstraint(make_sha256_check("diff_hash"), name="diff_hash_sha256"),
        CheckConstraint("diff_characters >= 0", name="diff_characters_not_negative"),
    )

    # The same id as in the logs and the ledger (new_run_id()).
    run_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    # Its own key to tenants: the key through repositories is not checked when repository_id is
    # NULL.
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.tenant_id"))
    repository_id: Mapped[int | None] = mapped_column(BigInteger)
    pull_request_number: Mapped[int | None]
    trigger: Mapped[str]
    # The webhook delivery that started the run.
    delivery_id: Mapped[str | None]
    base_sha: Mapped[str | None]
    head_sha: Mapped[str | None]
    # Hash and size of the diff; the diff itself is never stored (NFR-7).
    diff_hash: Mapped[str | None]
    diff_characters: Mapped[int | None]
    # Secret values masked in the diff per kind, such as {"aws_access_key_id": 1}; never a value.
    masked_secret_counts: Mapped[dict[str, int]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb")
    )
    check_prompt_version: Mapped[str]
    provider: Mapped[str]
    model: Mapped[str]
    outcome: Mapped[str]
    # The exception class name of a failed run.
    error_type: Mapped[str | None]
    made_llm_call: Mapped[bool]
    # The sum of the run's ledger entries kept in memory, so a lost llm_calls row does not lower
    # it. NULL: a free provider, or a paid call without token counts.
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime]


class RunDocumentCheckRow(Base):
    """One linked document checked by a run: the stored set it used (§2.8, INSERT only)."""

    __tablename__ = "run_document_checks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "run_id"], ["analysis_runs.tenant_id", "analysis_runs.run_id"]
        ),
        # Named by hand: the generated name is longer than the 63 characters Postgres keeps.
        ForeignKeyConstraint(
            ["tenant_id", "requirement_set_id"],
            ["requirement_sets.tenant_id", "requirement_sets.id"],
            name="fk_run_document_checks_set",
        ),
        # One check per document set in a run.
        UniqueConstraint("tenant_id", "run_id", "requirement_set_id"),
        # Target of the pinned key from requirement_statuses (§1).
        UniqueConstraint("tenant_id", "requirement_set_id", "id"),
        CheckConstraint(make_sha256_check("cache_key"), name="cache_key_sha256"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    tenant_id: Mapped[str]
    run_id: Mapped[uuid.UUID]
    requirement_set_id: Mapped[int] = mapped_column(BigInteger)
    # The exact-cache key the check used.
    cache_key: Mapped[str]
    # True when the check came from the exact cache: no LLM call for this document.
    from_cache: Mapped[bool]
    # A list of strings; it becomes rows of a findings table when findings get evidence (M3).
    undocumented_behaviour: Mapped[list[str]] = mapped_column(JSONB(none_as_null=True))


class RequirementStatusRow(Base):
    """The status of one requirement in one document check, with its evidence (§2.9, INSERT only)."""

    __tablename__ = "requirement_statuses"
    __table_args__ = (
        # Both keys share requirement_set_id, so a status can only name a requirement of the very
        # set its run checked against (§1): a report never mixes two sets.
        ForeignKeyConstraint(
            ["tenant_id", "requirement_set_id", "run_document_check_id"],
            [
                "run_document_checks.tenant_id",
                "run_document_checks.requirement_set_id",
                "run_document_checks.id",
            ],
            name="fk_requirement_statuses_check",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "requirement_set_id", "requirement_id"],
            ["requirements.tenant_id", "requirements.requirement_set_id", "requirements.id"],
            name="fk_requirement_statuses_requirement",
        ),
        # One status per requirement per check. It also serves the query: the statuses of one
        # check, to render or audit it.
        UniqueConstraint(
            "tenant_id",
            "run_document_check_id",
            "requirement_id",
            name="uq_requirement_statuses_check_requirement",
        ),
        # Query: the history of one requirement across PRs (ADR-0016 feature state).
        Index("ix_requirement_statuses_tenant_id_requirement_id", "tenant_id", "requirement_id"),
        CheckConstraint(make_allowed_values_check("status", STATUSES), name="status_known"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    tenant_id: Mapped[str]
    run_document_check_id: Mapped[int] = mapped_column(BigInteger)
    # A copy of the check's set; the two keys above make it equal to the requirement's set.
    requirement_set_id: Mapped[int] = mapped_column(BigInteger)
    requirement_id: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str]
    # The model's words: untrusted text, shown to people only.
    reason: Mapped[str]
    # The verbatim diff lines the model quoted as evidence (ADR-0016); never the whole diff.
    diff_quote: Mapped[str | None]


class PullRequestMergeRow(Base):
    """A PR merged into its base branch (ARCHITECTURE §10, ADR-0016; INSERT only)."""

    __tablename__ = "pull_request_merges"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "repository_id"], ["repositories.tenant_id", "repositories.id"]
        ),
        CheckConstraint(make_git_sha_check("merge_commit_sha"), name="merge_commit_sha_git_sha"),
    )

    # Primary key (tenant_id, repository_id, pull_request_number): a PR is merged at most once,
    # so a repeated delivery adds nothing (AP-7).
    tenant_id: Mapped[str] = mapped_column(primary_key=True)
    repository_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    pull_request_number: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    merged_at: Mapped[datetime]
    merge_commit_sha: Mapped[str]


def convert_snapshot_row(snapshot_row: SnapshotRow) -> Snapshot:
    """Turn a snapshots row back into the domain Snapshot."""
    return Snapshot.model_validate(
        {
            "source_kind": snapshot_row.source_kind,
            "source_name": snapshot_row.source_name,
            "source_hash": snapshot_row.source_hash,
            "content_hash": snapshot_row.content_hash,
            "markdown": snapshot_row.markdown,
            "anchors": snapshot_row.anchors,
            "comments": snapshot_row.comments,
        }
    )


def convert_requirement_row(requirement_row: RequirementRow) -> Requirement:
    """Turn a requirements row back into the domain Requirement, with its quote_key computed again."""
    # The same rule as the files: the key comes from the quote again, so a row saved before the
    # quote normalisation changed still matches the requirements of a new extraction.
    return validate_stored_requirement(
        {
            "req_id": requirement_row.req_id,
            "text": requirement_row.text,
            "quote": requirement_row.quote,
            "anchor_id": requirement_row.anchor_id,
            "category": requirement_row.category,
            "critical": requirement_row.critical,
            "ambiguous": requirement_row.ambiguous,
            "ambiguity_reason": requirement_row.ambiguity_reason,
            "phase": requirement_row.phase,
        }
    )


def parse_run_id(run_id: str | None) -> uuid.UUID | None:
    """Return the ledger run id as a UUID for the uuid column, or None when it is not one."""
    if run_id is None:
        return None
    try:
        return uuid.UUID(run_id)
    except ValueError:
        # The extraction is already paid: an odd run id must not lose its requirements. Only the
        # link to the ledger is lost, and the log says so.
        logger.warning("run id %r is not a UUID: the requirement set is saved without it", run_id)
        return None


def save_repository_row(session: Session, tenant_id: str, repository: RepositoryKey) -> int:
    """Return the id of the tenant's row of this repository, created if new, name kept current."""
    # ON CONFLICT DO UPDATE: the repository is known by its host id, and a renamed repository
    # gets its new name. The WHERE keeps the update inside this tenant: the row of another
    # tenant stays as it is, and the query below then finds nothing.
    statement = insert(RepositoryRow).values(
        tenant_id=tenant_id,
        host=repository.host,
        external_id=repository.external_id,
        full_name=repository.full_name,
        created_at=datetime.now(UTC),
    )
    statement = statement.on_conflict_do_update(
        index_elements=["host", "external_id"],
        set_={"full_name": statement.excluded.full_name},
        where=RepositoryRow.tenant_id == tenant_id,
    )
    session.execute(statement)
    repository_query = select(RepositoryRow.id).where(
        RepositoryRow.tenant_id == tenant_id,
        RepositoryRow.host == repository.host,
        RepositoryRow.external_id == repository.external_id,
    )
    repository_id = session.scalar(repository_query)
    if repository_id is None:
        # One repository belongs to one tenant (draft section 2.2). Its documents and comments
        # must never be stored under a second tenant.
        raise ValueError(f"repository {repository.full_name} belongs to another tenant")
    return repository_id


# The unique constraints a parallel save of the same ingest can meet: the second transaction finds
# the first one's rows on a retry. Any other refusal (a CHECK, a foreign key) is a bug that a retry
# cannot fix, so it is raised at once.
PARALLEL_SAVE_CONSTRAINTS = frozenset(
    {
        "uq_requirement_sets_extraction_key",
        "uq_snapshots_tenant_id_source_document_id_version_number",
    }
)


def find_constraint_name(error: IntegrityError) -> str:
    """Return the name of the constraint that refused the row, or "unknown constraint"."""
    # psycopg puts the server's error details on the original exception; another driver may not.
    diagnostic = getattr(error.orig, "diag", None)
    constraint_name = getattr(diagnostic, "constraint_name", None)
    if not isinstance(constraint_name, str):
        return "unknown constraint"
    else:
        return constraint_name


def make_document_id_query(tenant_id: str, document: DocumentKey) -> Select[int]:
    """Return the query of the id of the document's row; the run history uses it as a subquery."""
    query = select(SourceDocumentRow.id).where(
        SourceDocumentRow.tenant_id == tenant_id, SourceDocumentRow.name == document.name
    )
    if document.repository is None:
        # Only documents registered by name: a prd: file of some repository may have the same
        # name, and a config must not reach it this way.
        return query.where(SourceDocumentRow.repository_id.is_(None))
    return query.join(
        RepositoryRow,
        (RepositoryRow.tenant_id == SourceDocumentRow.tenant_id)
        & (RepositoryRow.id == SourceDocumentRow.repository_id),
    ).where(
        RepositoryRow.host == document.repository.host,
        RepositoryRow.external_id == document.repository.external_id,
    )


class PostgresSnapshotStore:
    """Snapshots and requirement sets in PostgreSQL (the SnapshotStore port).

    Every query filters by tenant_id (AP-6). A snapshot belongs to the document its DocumentKey
    names (ADR-0017): a registered name outside any repository, or a prd: path inside one
    repository. The document is created on its first ingest.
    """

    # Decisions on requirements live in requirement_decisions (ADR-0018).
    keeps_approvals = True

    def __init__(self, bind: Engine | Connection) -> None:
        # An Engine in the program. Tests pass a Connection inside a transaction that they roll
        # back, so no test leaves rows behind.
        self.bind = bind

    def open_session(self) -> Session:
        """Return a new Session; inside a test's transaction it works in a SAVEPOINT."""
        # create_savepoint matters only for a Connection that is already in a transaction: a
        # failed save then rolls back its own SAVEPOINT and leaves the test's transaction usable.
        return Session(self.bind, join_transaction_mode="create_savepoint")

    def find_snapshot_by_source_hash(self, tenant_id: str, source_hash: str) -> Snapshot | None:
        """Return the newest snapshot made from a file with these bytes, or None."""
        query = (
            select(SnapshotRow)
            .where(SnapshotRow.tenant_id == tenant_id, SnapshotRow.source_hash == source_hash)
            .order_by(SnapshotRow.id.desc())
            .limit(1)
        )
        with self.open_session() as session:
            snapshot_row = session.scalars(query).first()
            if snapshot_row is None:
                return None
            return convert_snapshot_row(snapshot_row)

    def load_requirements(self, tenant_id: str, key: ExtractionKey) -> list[Requirement] | None:
        """Return the requirements stored for this key, or None if they were never extracted."""
        # A key names a snapshot text, not a snapshot row: the same Markdown from another file
        # (a re-saved .docx) reuses the requirements, as with the files.
        set_query = (
            select(RequirementSetRow.id)
            .join(
                SnapshotRow,
                (SnapshotRow.tenant_id == RequirementSetRow.tenant_id)
                & (SnapshotRow.id == RequirementSetRow.snapshot_id),
            )
            .where(
                RequirementSetRow.tenant_id == tenant_id,
                SnapshotRow.content_hash == key.content_hash,
                RequirementSetRow.extraction_prompt_version == key.prompt_version,
                RequirementSetRow.provider == key.provider,
                RequirementSetRow.model == key.model,
            )
            .order_by(RequirementSetRow.id.desc())
            .limit(1)
        )
        with self.open_session() as session:
            requirement_set_id = session.scalars(set_query).first()
            if requirement_set_id is None:
                return None
            return self.load_requirement_rows(session, tenant_id, requirement_set_id)

    def load_document_review(
        self, tenant_id: str, document: DocumentKey
    ) -> DocumentReviewState | None:
        """Return the newest set of the document and every decision on it, or None."""
        with self.open_session() as session:
            document_id = self.find_document_id(session, tenant_id, document)
            if document_id is None:
                return None
            newest_row = self.find_newest_set_row(session, tenant_id, document_id)
            if newest_row is None:
                return None
            return DocumentReviewState(
                newest=self.convert_set_row(session, tenant_id, newest_row),
                decisions=self.load_decisions(session, tenant_id, document_id),
            )

    def load_document_version(
        self, tenant_id: str, document: DocumentKey, version_number: int
    ) -> DocumentReviewState | None:
        """Return the last set of one version and the decisions up to that version, or None."""
        with self.open_session() as session:
            document_id = self.find_document_id(session, tenant_id, document)
            if document_id is None:
                return None
            set_query = (
                select(RequirementSetRow)
                .join(
                    SnapshotRow,
                    (SnapshotRow.tenant_id == RequirementSetRow.tenant_id)
                    & (SnapshotRow.id == RequirementSetRow.snapshot_id),
                )
                .where(
                    RequirementSetRow.tenant_id == tenant_id,
                    RequirementSetRow.source_document_id == document_id,
                    SnapshotRow.version_number == version_number,
                )
                .order_by(RequirementSetRow.id.desc())
                .limit(1)
            )
            set_row = session.scalars(set_query).first()
            if set_row is None:
                return None
            return DocumentReviewState(
                newest=self.convert_set_row(session, tenant_id, set_row),
                decisions=self.load_decisions(
                    session, tenant_id, document_id, up_to_version=version_number
                ),
            )

    def find_latest_version_number(self, tenant_id: str, document: DocumentKey) -> int | None:
        """Return the number of the document's latest version, or None for an unknown document."""
        document_id = make_document_id_query(tenant_id, document).scalar_subquery()
        with self.open_session() as session:
            return session.scalar(
                select(func.max(SnapshotRow.version_number)).where(
                    SnapshotRow.tenant_id == tenant_id,
                    SnapshotRow.source_document_id == document_id,
                )
            )

    def save_requirement_decisions(
        self,
        tenant_id: str,
        set_id: int,
        decisions: list[RequirementDecision],
        decided_by: str,
        source: DecisionSource,
    ) -> None:
        """Store the decisions under the document of the set, in one transaction."""
        decided_at = datetime.now(UTC)
        with self.open_session() as session, session.begin():
            set_query = select(RequirementSetRow).where(
                RequirementSetRow.tenant_id == tenant_id, RequirementSetRow.id == set_id
            )
            # one(): a set of another tenant, or no set, is a bug in the caller, not a decision.
            set_row = session.scalars(set_query).one()
            for decision in decisions:
                requirement = decision.requirement
                session.add(
                    RequirementDecisionRow(
                        tenant_id=tenant_id,
                        source_document_id=set_row.source_document_id,
                        requirement_set_id=set_row.id,
                        quote_key=requirement.quote_key,
                        content_hash=make_content_hash(requirement),
                        decision=decision.decision,
                        requirement=requirement.model_dump(mode="json"),
                        decided_by=decided_by,
                        decided_at=decided_at,
                        decision_source=source,
                        reason=decision.reason,
                    )
                )
            # Sent before the commit, so a refused row fails inside this transaction.
            session.flush()

    def load_decisions(
        self,
        session: Session,
        tenant_id: str,
        document_id: int,
        up_to_version: int | None = None,
    ) -> list[RequirementDecision]:
        """Return the decisions on the document, oldest first: all, or those up to a version."""
        query = (
            select(RequirementDecisionRow)
            .where(
                RequirementDecisionRow.tenant_id == tenant_id,
                RequirementDecisionRow.source_document_id == document_id,
            )
            .order_by(RequirementDecisionRow.id)
        )
        if up_to_version is not None:
            # A decision names the set the person saw; its snapshot gives the version.
            query = (
                query.join(
                    RequirementSetRow,
                    (RequirementSetRow.tenant_id == RequirementDecisionRow.tenant_id)
                    & (RequirementSetRow.id == RequirementDecisionRow.requirement_set_id),
                )
                .join(
                    SnapshotRow,
                    (SnapshotRow.tenant_id == RequirementSetRow.tenant_id)
                    & (SnapshotRow.id == RequirementSetRow.snapshot_id),
                )
                .where(SnapshotRow.version_number <= up_to_version)
            )
        return [
            RequirementDecision(
                requirement=validate_stored_requirement(row.requirement),
                decision=row.decision,
                reason=row.reason,
            )
            for row in session.scalars(query)
        ]

    def find_document_id(
        self, session: Session, tenant_id: str, document: DocumentKey
    ) -> int | None:
        """Return the id of the row of the document, or None; never creates a row."""
        return session.scalar(make_document_id_query(tenant_id, document))

    def find_newest_set_row(
        self, session: Session, tenant_id: str, document_id: int
    ) -> RequirementSetRow | None:
        """Return the last stored set of the document, whatever its prompt or model, or None."""
        query = (
            select(RequirementSetRow)
            .where(
                RequirementSetRow.tenant_id == tenant_id,
                RequirementSetRow.source_document_id == document_id,
            )
            .order_by(RequirementSetRow.id.desc())
            .limit(1)
        )
        return session.scalars(query).first()

    def convert_set_row(
        self, session: Session, tenant_id: str, set_row: RequirementSetRow
    ) -> StoredRequirementSet:
        """Return a set row with its snapshot, version and requirements."""
        snapshot_query = select(SnapshotRow).where(
            SnapshotRow.tenant_id == tenant_id, SnapshotRow.id == set_row.snapshot_id
        )
        snapshot_row = session.scalars(snapshot_query).one()
        return StoredRequirementSet(
            set_id=set_row.id,
            version_number=snapshot_row.version_number,
            snapshot=convert_snapshot_row(snapshot_row),
            requirements=self.load_requirement_rows(session, tenant_id, set_row.id),
        )

    def save_ingest_result(
        self,
        tenant_id: str,
        document: DocumentKey,
        snapshot: Snapshot,
        requirement_set: RequirementSet,
    ) -> list[Requirement]:
        """Store the snapshot and the requirement set under the document, unless stored there.

        One transaction: when any insert fails, none of the rows stays. Returns the requirements
        with the ids of the document's previous version carried over (ADR-0014).

        The ingest of one document runs under a lock (DocumentLockKey), so a second save of the
        same rows should never come. If one still does (a writer that holds no lock, a bug), the
        unique constraint refuses it, and the save is tried once more: that transaction finds
        the stored rows and returns them, so the run goes on instead of failing. Only the two
        constraints of PARALLEL_SAVE_CONSTRAINTS are retried; any other refusal is raised.
        """
        try:
            return self.save_ingest_rows(tenant_id, document, snapshot, requirement_set)
        except IntegrityError as error:
            constraint_name = find_constraint_name(error)
            if constraint_name not in PARALLEL_SAVE_CONSTRAINTS:
                raise
            # The constraint name says which rows were already there, for the log.
            logger.warning(
                "%s: rows stored by a parallel save (%s); reading the stored ones",
                document.name,
                constraint_name,
            )
            return self.save_ingest_rows(tenant_id, document, snapshot, requirement_set)

    def save_ingest_rows(
        self,
        tenant_id: str,
        document: DocumentKey,
        snapshot: Snapshot,
        requirement_set: RequirementSet,
    ) -> list[Requirement]:
        """Store the snapshot and the set in one transaction, or return the rows already stored."""
        with self.open_session() as session, session.begin():
            # Locked first, for the whole transaction: every save of one document waits for the
            # one before it, so two parallel ingests can never take the same version number or
            # the same requirement number.
            document_row = self.lock_document_row(session, tenant_id, document, snapshot)
            snapshot_row = self.find_latest_snapshot_row(
                session, tenant_id, document_row.id, snapshot
            )
            if snapshot_row is None:
                snapshot_row = self.add_snapshot_row(session, tenant_id, document_row, snapshot)
            return self.add_requirement_set(
                session, tenant_id, document_row, snapshot_row, requirement_set
            )

    def find_latest_snapshot_row(
        self, session: Session, tenant_id: str, document_id: int, snapshot: Snapshot
    ) -> SnapshotRow | None:
        """Return the document's latest version if it is this snapshot (same bytes and Markdown)."""
        # Only the latest version counts. The bytes of an older version uploaded again (the PRD
        # was reverted) are a new version, so the document's current text is always the last
        # upload, and a PR check never reads the requirements of a text that was replaced.
        query = (
            select(SnapshotRow)
            .where(
                SnapshotRow.tenant_id == tenant_id,
                SnapshotRow.source_document_id == document_id,
            )
            .order_by(SnapshotRow.version_number.desc())
            .limit(1)
        )
        latest_row = session.scalars(query).first()
        if latest_row is None:
            return None
        is_same_snapshot = (
            latest_row.source_hash == snapshot.source_hash
            and latest_row.content_hash == snapshot.content_hash
        )
        if is_same_snapshot:
            return latest_row
        else:
            return None

    def lock_document_row(
        self, session: Session, tenant_id: str, document: DocumentKey, snapshot: Snapshot
    ) -> SourceDocumentRow:
        """Return the row of the document, created if new, locked until the transaction ends."""
        # Two kinds of documents, each with its own partial unique index (draft section 2.3): a
        # registered name outside any repository, and a prd: path inside one repository.
        # Typed here: "IS NULL" and "=" build different SQLAlchemy expression classes.
        same_repository: ColumnElement[bool]
        if document.repository is None:
            repository_id = None
            same_repository = SourceDocumentRow.repository_id.is_(None)
            conflict_columns = ["tenant_id", "name"]
            index_condition = SourceDocumentRow.repository_id.is_(None)
        else:
            repository_id = save_repository_row(session, tenant_id, document.repository)
            same_repository = SourceDocumentRow.repository_id == repository_id
            conflict_columns = ["tenant_id", "repository_id", "name"]
            index_condition = SourceDocumentRow.repository_id.is_not(None)

        # ON CONFLICT DO NOTHING: two parallel first ingests of one document both try to create
        # it, and the second one must not fail. index_where names the partial unique index.
        # The kind is the kind of the first version; every snapshot keeps its own kind too.
        create_statement = (
            insert(SourceDocumentRow)
            .values(
                tenant_id=tenant_id,
                name=document.name,
                kind=snapshot.source_kind,
                repository_id=repository_id,
                created_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing(index_elements=conflict_columns, index_where=index_condition)
        )
        session.execute(create_statement)
        # FOR UPDATE: a second save of the same document waits here until this transaction ends.
        lock_query = (
            select(SourceDocumentRow)
            .where(
                SourceDocumentRow.tenant_id == tenant_id,
                SourceDocumentRow.name == document.name,
                same_repository,
            )
            .with_for_update()
        )
        return session.scalars(lock_query).one()

    def add_snapshot_row(
        self,
        session: Session,
        tenant_id: str,
        document_row: SourceDocumentRow,
        snapshot: Snapshot,
    ) -> SnapshotRow:
        """Insert the snapshot as the next version of its document and return the new row."""
        last_version_query = select(func.max(SnapshotRow.version_number)).where(
            SnapshotRow.tenant_id == tenant_id,
            SnapshotRow.source_document_id == document_row.id,
        )
        # max() of no rows is NULL: the first version of a document.
        last_version_number = session.scalar(last_version_query) or 0
        snapshot_row = SnapshotRow(
            tenant_id=tenant_id,
            source_document_id=document_row.id,
            version_number=last_version_number + 1,
            source_kind=snapshot.source_kind,
            source_name=snapshot.source_name,
            source_hash=snapshot.source_hash,
            content_hash=snapshot.content_hash,
            markdown=snapshot.markdown,
            # mode="json": tuples become lists, the form JSONB stores.
            anchors=[anchor.model_dump(mode="json") for anchor in snapshot.anchors],
            comments=[comment.model_dump(mode="json") for comment in snapshot.comments],
            created_at=datetime.now(UTC),
        )
        session.add(snapshot_row)
        # flush() sends the INSERT now, so Postgres gives the row the id the set below needs.
        session.flush()
        return snapshot_row

    def load_requirement_rows(
        self, session: Session, tenant_id: str, requirement_set_id: int
    ) -> list[Requirement]:
        """Return the requirements of one set in document order."""
        query = (
            select(RequirementRow)
            .where(
                RequirementRow.tenant_id == tenant_id,
                RequirementRow.requirement_set_id == requirement_set_id,
            )
            .order_by(RequirementRow.position)
        )
        return [convert_requirement_row(row) for row in session.scalars(query)]

    def find_requirement_set_id(
        self, session: Session, tenant_id: str, snapshot_row: SnapshotRow, key: ExtractionKey
    ) -> int | None:
        """Return the id of the snapshot's set for this extraction key, or None."""
        query = select(RequirementSetRow.id).where(
            RequirementSetRow.tenant_id == tenant_id,
            RequirementSetRow.snapshot_id == snapshot_row.id,
            RequirementSetRow.extraction_prompt_version == key.prompt_version,
            RequirementSetRow.provider == key.provider,
            RequirementSetRow.model == key.model,
        )
        return session.scalar(query)

    def load_accepted_requirements(
        self, session: Session, tenant_id: str, document_id: int
    ) -> list[Requirement]:
        """Return the requirements whose latest decision is "accepted", oldest decision first."""
        latest_decisions = find_latest_decisions(
            self.load_decisions(session, tenant_id, document_id)
        )
        return [
            decision.requirement
            for decision in latest_decisions.values()
            if decision.decision == "accepted"
        ]

    def load_set_requirements(
        self, session: Session, tenant_id: str, set_row: RequirementSetRow | None
    ) -> list[Requirement]:
        """Return the requirements of a set row, or [] for no row."""
        if set_row is None:
            return []
        return self.load_requirement_rows(session, tenant_id, set_row.id)

    def find_next_free_number(
        self, session: Session, tenant_id: str, document_row: SourceDocumentRow
    ) -> int:
        """Return the next requirement number that no set of the document has ever used."""
        # Two sources, because each one alone can be wrong:
        # - the counter is raised with every new set, so it still remembers numbers whose rows are
        #   gone, for example when old sets are deleted after their retention period;
        # - the highest stored number covers sets saved before the counter was kept, which left it
        #   at 1 while they hold REQ-001 and up.
        query = (
            select(RequirementRow.req_id)
            .join(
                RequirementSetRow,
                (RequirementSetRow.tenant_id == RequirementRow.tenant_id)
                & (RequirementSetRow.id == RequirementRow.requirement_set_id),
            )
            .where(
                RequirementRow.tenant_id == tenant_id,
                RequirementSetRow.source_document_id == document_row.id,
            )
        )
        used_numbers = [read_requirement_number(req_id) for req_id in session.scalars(query)]
        highest_used_number = max(used_numbers, default=0)
        # The larger of the two is free by both rules.
        return max(document_row.next_requirement_number, highest_used_number + 1)

    def add_requirement_set(
        self,
        session: Session,
        tenant_id: str,
        document_row: SourceDocumentRow,
        snapshot_row: SnapshotRow,
        requirement_set: RequirementSet,
    ) -> list[Requirement]:
        """Insert one requirement set with carried-over ids, raise the counter, return the set."""
        key = requirement_set.key
        # The document already has this set: an ingest of the same file again, or a parallel
        # ingest that saved it while this one waited for the document lock. Its set and its ids
        # stay, and this one adds nothing.
        stored_set_id = self.find_requirement_set_id(session, tenant_id, snapshot_row, key)
        if stored_set_id is not None:
            logger.info("requirement set already stored for this document: kept the stored one")
            return self.load_requirement_rows(session, tenant_id, stored_set_id)
        # Otherwise the set is new for this document, even when the list was reused from another
        # document of the tenant (a copy under a new name): it gets its own rows and ids, so the
        # next version of this document has a previous set to carry the ids over from.

        accepted_requirements = self.load_accepted_requirements(session, tenant_id, document_row.id)
        last_stored_row = self.find_newest_set_row(session, tenant_id, document_row.id)
        last_stored_requirements = self.load_set_requirements(session, tenant_id, last_stored_row)
        # The accepted ids first, then those nobody has decided yet (ADR-0014, ADR-0018).
        previous_requirements = choose_previous_requirements(
            accepted_requirements, last_stored_requirements
        )
        next_free_number = self.find_next_free_number(session, tenant_id, document_row)
        requirements, next_free_number = carry_over_requirement_ids(
            previous_requirements, requirement_set.requirements, next_free_number
        )

        set_row = RequirementSetRow(
            tenant_id=tenant_id,
            snapshot_id=snapshot_row.id,
            source_document_id=snapshot_row.source_document_id,
            extraction_prompt_version=key.prompt_version,
            provider=key.provider,
            model=key.model,
            extraction_run_id=parse_run_id(requirement_set.extraction_run_id),
            created_at=datetime.now(UTC),
        )
        session.add(set_row)
        session.flush()
        for position, requirement in enumerate(requirements):
            session.add(
                RequirementRow(
                    tenant_id=tenant_id,
                    requirement_set_id=set_row.id,
                    req_id=requirement.req_id,
                    quote_key=requirement.quote_key,
                    position=position,
                    text=requirement.text,
                    quote=requirement.quote,
                    anchor_id=requirement.anchor_id,
                    category=requirement.category,
                    critical=requirement.critical,
                    ambiguous=requirement.ambiguous,
                    ambiguity_reason=requirement.ambiguity_reason,
                    phase=requirement.phase,
                )
            )
        # The document row is locked, so raising its counter here cannot race another ingest.
        document_row.next_requirement_number = next_free_number
        # Sent before the commit, so a refused row fails inside this transaction.
        session.flush()
        return requirements
