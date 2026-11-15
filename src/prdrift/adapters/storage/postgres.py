"""PostgreSQL tables of PRDrift as SQLAlchemy 2.0 classes (docs/db_schema_draft.md §1, §2.1-§2.6).

Only the table definitions live here, no queries and no domain logic: the storage functions that
read and write these rows come later. The pydantic models in domain/ stay separate from these
classes (AP-2), and every class name ends with "Row" so the two are never mixed up. There are no
relationship() attributes: nothing loads related rows yet, so nothing can load them unnoticed.

Alembic builds its migrations from Base.metadata (alembic/env.py). A change here needs a new
revision in alembic/versions/; the migration test against a real database fails while they differ.

Rules of the draft (§1) that shape every table:
- every table has tenant_id, the first column of every key and index the code queries by (AP-6);
- a child points to its parent by (tenant_id, id), so a row of one tenant can never point to a row
  of another tenant: each parent has UNIQUE (tenant_id, id) as the target of that key;
- closed lists are text with a CHECK, not a Postgres ENUM, because adding a value to an ENUM is a
  harder migration.
"""

import uuid
from datetime import datetime
from typing import Any, ClassVar, get_args

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    MetaData,
    Text,
    UniqueConstraint,
    func,
)

# Renamed on import: "text" is also a column of the requirements table.
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from prdrift.domain.models import Category, SourceKind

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
APPROVAL_SOURCES = ("pr_command", "cli")
# get_args() turns Literal["docx", "markdown"] into ("docx", "markdown"), so the CHECK lists
# below always match the domain models. The migration keeps its own copy (it must never change).
SOURCE_KINDS: tuple[str, ...] = get_args(SourceKind)
CATEGORIES: tuple[str, ...] = get_args(Category)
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


class RequirementSetRow(Base):
    """One extraction result: snapshot × prompt version × provider × model (§2.5).

    INSERT only; the three approval columns are written once, from NULL to a value.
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
        CheckConstraint(
            make_allowed_values_check("approval_source", APPROVAL_SOURCES),
            name="approval_source_known",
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
    # GitHub login or CLI user (F-04).
    approved_by: Mapped[str | None]
    approved_at: Mapped[datetime | None]
    # "/drift approve" or "prdrift approve".
    approval_source: Mapped[str | None]


# Query: the last approved set of a document, which every PR check reads (F-04, ADR-0017).
# Partial: only approved sets are in the index; DESC: the newest approval comes first.
Index(
    "ix_requirement_sets_last_approved",
    RequirementSetRow.tenant_id,
    RequirementSetRow.source_document_id,
    RequirementSetRow.approved_at.desc(),
    postgresql_where=RequirementSetRow.approved_at.is_not(None),
)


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
