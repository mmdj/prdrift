"""masked_secret_counts of analysis_runs (the secret filter)

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-09 12:00:00.000000

A run records how many secret values of each kind the secret filter masked in the diff before it
was sent (PRD NFR-6), never the values. The runs stored before this revision masked nothing, so
they get an empty object. As in 0001, every value is written out here: a migration must not change
with the code.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the column; every existing run masked nothing."""
    op.add_column(
        "analysis_runs",
        sa.Column(
            "masked_secret_counts",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    """Drop the column and the counts in it."""
    op.drop_column("analysis_runs", "masked_secret_counts")
