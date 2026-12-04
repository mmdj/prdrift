"""PRD sections of a snapshot with their embeddings (pgvector)

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-04 12:00:00.000000

One row per section, model and model revision (ADR-0022). Code of a client has no table: its text
and vectors live in memory for one run (PRD OQ-11). As in 0001, every value is written out here: a
migration must not change with the code.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

# revision identifiers, used by Alembic.
revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Switch pgvector on and create snapshot_sections."""
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "snapshot_sections",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("snapshot_id", sa.BigInteger(), nullable=False),
        sa.Column("anchor_id", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("model_name", sa.Text(), nullable=False),
        sa.Column("model_revision", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(1024), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_snapshot_sections")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "snapshot_id"],
            ["snapshots.tenant_id", "snapshots.id"],
            name=op.f("fk_snapshot_sections_tenant_id_snapshot_id_snapshots"),
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "snapshot_id",
            "model_name",
            "model_revision",
            "anchor_id",
            name=op.f("uq_snapshot_sections_embedded_section"),
        ),
    )


def downgrade() -> None:
    """Drop the table; the extension stays, because something else may use it."""
    op.drop_table("snapshot_sections")
