"""cutter version and part number of PRD sections, vectors of any size

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-15 12:00:00.000000

The version of the code that cut the sections joins the key, so a change of the cutter never mixes
old and new sections; the part number tells apart the pieces of one very long line. The vector
column loses its fixed size: the fallback model of ADR-0022 makes 384 numbers, bge-m3 makes 1024.
As in 0001, every value is written out here: a migration must not change with the code.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

# revision identifiers, used by Alembic.
revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KEY_NAME = "uq_snapshot_sections_embedded_section"
OLD_KEY_COLUMNS = ["tenant_id", "snapshot_id", "model_name", "model_revision", "anchor_id"]
NEW_KEY_COLUMNS = [
    "tenant_id",
    "snapshot_id",
    "model_name",
    "model_revision",
    "cutter_version",
    "anchor_id",
    "part_number",
]


def upgrade() -> None:
    """Add the two key columns and let the vector column take any size."""
    # Sections are made again from their snapshot at the next ingest, and nobody knows which
    # cutter made a row that is here already.
    op.execute("DELETE FROM snapshot_sections")
    op.add_column("snapshot_sections", sa.Column("cutter_version", sa.Integer(), nullable=False))
    op.add_column("snapshot_sections", sa.Column("part_number", sa.Integer(), nullable=False))
    op.alter_column("snapshot_sections", "embedding", type_=Vector(), existing_nullable=False)
    op.drop_constraint(op.f(KEY_NAME), "snapshot_sections", type_="unique")
    op.create_unique_constraint(op.f(KEY_NAME), "snapshot_sections", NEW_KEY_COLUMNS)


def downgrade() -> None:
    """Go back to the older key and to vectors of 1024 numbers; the sections are deleted."""
    op.execute("DELETE FROM snapshot_sections")
    op.drop_constraint(op.f(KEY_NAME), "snapshot_sections", type_="unique")
    op.create_unique_constraint(op.f(KEY_NAME), "snapshot_sections", OLD_KEY_COLUMNS)
    op.alter_column("snapshot_sections", "embedding", type_=Vector(1024), existing_nullable=False)
    op.drop_column("snapshot_sections", "part_number")
    op.drop_column("snapshot_sections", "cutter_version")
