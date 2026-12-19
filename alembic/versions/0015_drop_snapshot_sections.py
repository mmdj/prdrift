"""drop snapshot_sections: the embedded PRD sections had no reader

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-19 20:00:00.000000

Every new PRD version was cut into sections and embedded, but no check ever searched them: the PR
check gives each requirement its verbatim PRD quote and the code the search found (ADR-0025). The
table and the code that filled it are removed; git keeps them, should a measured need bring the
sections back. The pgvector extension stays: dropping it could break a database that uses it for
something else. As in 0001, every value is written out here: a migration must not change with the
code.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

# revision identifiers, used by Alembic.
revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Drop snapshot_sections with its rows; they are made from the snapshots, which stay."""
    op.drop_table("snapshot_sections")


def downgrade() -> None:
    """Create snapshot_sections again as 0012 left it, empty."""
    op.create_table(
        "snapshot_sections",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("snapshot_id", sa.BigInteger(), nullable=False),
        sa.Column("anchor_id", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("model_name", sa.Text(), nullable=False),
        sa.Column("model_revision", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cutter_version", sa.Integer(), nullable=False),
        sa.Column("part_number", sa.Integer(), nullable=False),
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
            "cutter_version",
            "anchor_id",
            "part_number",
            name=op.f("uq_snapshot_sections_embedded_section"),
        ),
    )
