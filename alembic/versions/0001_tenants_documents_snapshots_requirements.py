"""tenants, repositories, source documents, snapshots, requirement sets and requirements

Revision ID: 0001
Revises:
Create Date: 2026-11-15 12:13:19.805866

Tables of docs/db_schema_draft.md §2.1-§2.6, written from the model classes in
prdrift/adapters/storage/postgres.py; tests/integration/test_postgres_migrations.py checks that the
database after this revision matches them. A migration is frozen once applied, so
every name, list and pattern is written out here instead of being imported from the code: a later
change in the code must come as a new revision, not silently change this one.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SHA256_PATTERN = "'^[0-9a-f]{64}$'"
SOURCE_KINDS = "('docx', 'markdown')"


def make_identity_column() -> sa.Column:
    """Return the id column of a table: bigint GENERATED ALWAYS AS IDENTITY."""
    return sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False)


def upgrade() -> None:
    """Create the six tables, their keys, checks and indexes, and the tenant 'local'."""
    # op.f("...") marks a name as final. Alembic applies the naming convention of Base.metadata
    # to these operations too, and without op.f a check would be named "ck_requirements_
    # ck_requirements_...".
    tenants = op.create_table(
        "tenants",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("tenant_id", name=op.f("pk_tenants")),
    )

    op.create_table(
        "repositories",
        make_identity_column(),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("host", sa.Text(), nullable=False),
        sa.Column("external_id", sa.BigInteger(), nullable=False),
        sa.Column("full_name", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_repositories")),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.tenant_id"], name=op.f("fk_repositories_tenant_id_tenants")
        ),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_repositories_tenant_id_id")),
        sa.UniqueConstraint("host", "external_id", name=op.f("uq_repositories_host_external_id")),
        sa.CheckConstraint("host IN ('github')", name=op.f("ck_repositories_host_known")),
    )

    op.create_table(
        "source_documents",
        make_identity_column(),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("repository_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "next_requirement_number", sa.Integer(), server_default=sa.text("1"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_source_documents")),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.tenant_id"], name=op.f("fk_source_documents_tenant_id_tenants")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "repository_id"],
            ["repositories.tenant_id", "repositories.id"],
            name=op.f("fk_source_documents_tenant_id_repository_id_repositories"),
        ),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_source_documents_tenant_id_id")),
        sa.CheckConstraint(f"kind IN {SOURCE_KINDS}", name=op.f("ck_source_documents_kind_known")),
    )
    # Partial unique indexes: only rows that match the WHERE are in them (see the models).
    op.create_index(
        "uq_source_documents_tenant_id_name",
        "source_documents",
        ["tenant_id", "name"],
        unique=True,
        postgresql_where=sa.text("repository_id IS NULL"),
    )
    op.create_index(
        "uq_source_documents_tenant_id_repository_id_name",
        "source_documents",
        ["tenant_id", "repository_id", "name"],
        unique=True,
        postgresql_where=sa.text("repository_id IS NOT NULL"),
    )

    op.create_table(
        "snapshots",
        make_identity_column(),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("source_document_id", sa.BigInteger(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("source_kind", sa.Text(), nullable=False),
        sa.Column("source_name", sa.Text(), nullable=False),
        sa.Column("source_hash", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.Column("source_revision", sa.Text(), nullable=True),
        sa.Column("markdown", sa.Text(), nullable=False),
        sa.Column("anchors", postgresql.JSONB(), nullable=False),
        sa.Column("comments", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_snapshots")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "source_document_id"],
            ["source_documents.tenant_id", "source_documents.id"],
            name=op.f("fk_snapshots_tenant_id_source_document_id_source_documents"),
        ),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_snapshots_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "source_document_id",
            "id",
            name=op.f("uq_snapshots_tenant_id_source_document_id_id"),
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "source_document_id",
            "version_number",
            name=op.f("uq_snapshots_tenant_id_source_document_id_version_number"),
        ),
        sa.CheckConstraint(
            f"source_kind IN {SOURCE_KINDS}", name=op.f("ck_snapshots_source_kind_known")
        ),
        sa.CheckConstraint(
            f"source_hash ~ {SHA256_PATTERN}", name=op.f("ck_snapshots_source_hash_sha256")
        ),
        sa.CheckConstraint(
            f"content_hash ~ {SHA256_PATTERN}", name=op.f("ck_snapshots_content_hash_sha256")
        ),
    )
    op.create_index("ix_snapshots_tenant_id_source_hash", "snapshots", ["tenant_id", "source_hash"])

    op.create_table(
        "requirement_sets",
        make_identity_column(),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("snapshot_id", sa.BigInteger(), nullable=False),
        sa.Column("source_document_id", sa.BigInteger(), nullable=False),
        sa.Column("extraction_prompt_version", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("extraction_run_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_by", sa.Text(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approval_source", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_requirement_sets")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "source_document_id", "snapshot_id"],
            ["snapshots.tenant_id", "snapshots.source_document_id", "snapshots.id"],
            name=op.f("fk_requirement_sets_snapshot"),
        ),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_requirement_sets_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "snapshot_id",
            "extraction_prompt_version",
            "provider",
            "model",
            name=op.f("uq_requirement_sets_extraction_key"),
        ),
        sa.CheckConstraint(
            "approval_source IN ('pr_command', 'cli')",
            name=op.f("ck_requirement_sets_approval_source_known"),
        ),
    )
    op.create_index(
        "ix_requirement_sets_last_approved",
        "requirement_sets",
        ["tenant_id", "source_document_id", sa.text("approved_at DESC")],
        postgresql_where=sa.text("approved_at IS NOT NULL"),
    )

    op.create_table(
        "requirements",
        make_identity_column(),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("requirement_set_id", sa.BigInteger(), nullable=False),
        sa.Column("req_id", sa.Text(), nullable=False),
        sa.Column("quote_key", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("anchor_id", sa.Text(), nullable=True),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("critical", sa.Boolean(), nullable=False),
        sa.Column("ambiguous", sa.Boolean(), nullable=False),
        sa.Column("ambiguity_reason", sa.Text(), nullable=True),
        sa.Column("phase", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_requirements")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "requirement_set_id"],
            ["requirement_sets.tenant_id", "requirement_sets.id"],
            name=op.f("fk_requirements_tenant_id_requirement_set_id_requirement_sets"),
        ),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_requirements_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "requirement_set_id",
            "id",
            name=op.f("uq_requirements_tenant_id_requirement_set_id_id"),
        ),
        sa.UniqueConstraint(
            "requirement_set_id", "req_id", name=op.f("uq_requirements_requirement_set_id_req_id")
        ),
        sa.CheckConstraint(
            "req_id ~ '^REQ-[0-9]{3,}$'", name=op.f("ck_requirements_req_id_format")
        ),
        sa.CheckConstraint(
            f"quote_key ~ {SHA256_PATTERN}", name=op.f("ck_requirements_quote_key_sha256")
        ),
        sa.CheckConstraint(
            "category IN ('functional', 'limit', 'ui', 'data', 'security', 'other')",
            name=op.f("ck_requirements_category_known"),
        ),
        sa.CheckConstraint("phase >= 1", name=op.f("ck_requirements_phase_positive")),
    )
    op.create_index(
        "ix_requirements_tenant_id_requirement_set_id_position",
        "requirements",
        ["tenant_id", "requirement_set_id", "position"],
    )

    # The one tenant until M7. Its id is the LOCAL_TENANT_ID that ledger lines and cache keys
    # already carry; written out here because a migration must not change with the code.
    op.bulk_insert(tenants, [{"tenant_id": "local", "display_name": "Local"}])


def downgrade() -> None:
    """Drop everything upgrade() created, children before parents; the seed row goes with it."""
    # Dropping a table also drops its indexes and constraints.
    op.drop_table("requirements")
    op.drop_table("requirement_sets")
    op.drop_table("snapshots")
    op.drop_table("source_documents")
    op.drop_table("repositories")
    op.drop_table("tenants")
