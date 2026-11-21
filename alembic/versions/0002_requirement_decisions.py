"""requirement decisions: one decision per requirement content, no set approval

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-21 12:00:00.000000

A person decides on each requirement, not on a whole requirement set (ADR-0018):
- the table requirement_decisions keeps every decision, INSERT only, keyed by document, quote_key
  and content hash (docs/db_schema_draft.md §2.15);
- the approval columns of requirement_sets (approved_by, approved_at, approval_source), their
  CHECK and the "last approved set" index go. No release ever used them, so no approval is moved.
As in 0001, every value is written out here: a migration must not change with the code.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SHA256_PATTERN = "'^[0-9a-f]{64}$'"


def upgrade() -> None:
    """Create requirement_decisions and drop the set approval of 0001."""
    # op.f("..."): the names are final, the naming convention must not add its prefix again.
    op.create_table(
        "requirement_decisions",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("source_document_id", sa.BigInteger(), nullable=False),
        sa.Column("requirement_set_id", sa.BigInteger(), nullable=False),
        sa.Column("quote_key", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.Column("decision", sa.Text(), nullable=False),
        sa.Column("requirement", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("decided_by", sa.Text(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decision_source", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_requirement_decisions")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "source_document_id"],
            ["source_documents.tenant_id", "source_documents.id"],
            name=op.f("fk_requirement_decisions_document"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "requirement_set_id"],
            ["requirement_sets.tenant_id", "requirement_sets.id"],
            name=op.f("fk_requirement_decisions_set"),
        ),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_requirement_decisions_tenant_id_id")),
        sa.CheckConstraint(
            "decision IN ('accepted', 'not_a_requirement')",
            name=op.f("ck_requirement_decisions_decision_known"),
        ),
        sa.CheckConstraint(
            "decision_source IN ('pr_command', 'cli')",
            name=op.f("ck_requirement_decisions_decision_source_known"),
        ),
        sa.CheckConstraint(
            f"quote_key ~ {SHA256_PATTERN}",
            name=op.f("ck_requirement_decisions_quote_key_sha256"),
        ),
        sa.CheckConstraint(
            f"content_hash ~ {SHA256_PATTERN}",
            name=op.f("ck_requirement_decisions_content_hash_sha256"),
        ),
    )
    op.create_index(
        "ix_requirement_decisions_document",
        "requirement_decisions",
        ["tenant_id", "source_document_id", "id"],
    )

    op.drop_index("ix_requirement_sets_last_approved", table_name="requirement_sets")
    op.drop_constraint(
        op.f("ck_requirement_sets_approval_source_known"), "requirement_sets", type_="check"
    )
    op.drop_column("requirement_sets", "approved_by")
    op.drop_column("requirement_sets", "approved_at")
    op.drop_column("requirement_sets", "approval_source")


def downgrade() -> None:
    """Bring back the set approval of 0001 (empty) and drop requirement_decisions with its rows."""
    op.add_column("requirement_sets", sa.Column("approved_by", sa.Text(), nullable=True))
    op.add_column(
        "requirement_sets", sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("requirement_sets", sa.Column("approval_source", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_requirement_sets_approval_source_known"),
        "requirement_sets",
        "approval_source IN ('pr_command', 'cli')",
    )
    op.create_index(
        "ix_requirement_sets_last_approved",
        "requirement_sets",
        ["tenant_id", "source_document_id", sa.text("approved_at DESC")],
        postgresql_where=sa.text("approved_at IS NOT NULL"),
    )
    op.drop_table("requirement_decisions")
