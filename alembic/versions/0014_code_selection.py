"""code selection of a check on retrieved code

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-19 18:00:00.000000

A PR over the size cap is checked one requirement at a time on the code the search selected for it
(ADR-0025). The run history keeps that selection with each document check: by requirement id, the
chunks' hashes, paths, line ranges, changed marks and scores, never their code (NFR-7). NULL for a
check of the whole diff, which every older row is.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the nullable column code_selection to run_document_checks."""
    op.add_column(
        "run_document_checks",
        sa.Column("code_selection", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    """Drop code_selection; the selections it kept are lost."""
    op.drop_column("run_document_checks", "code_selection")
