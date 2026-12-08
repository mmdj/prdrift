"""call_kind, text_count and token_count_note of ledger rows (embeddings in the ledger)

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-07 12:00:00.000000

A run that embeds texts writes one ledger row for its embeddings (ADR-0023 point 8), next to its
LLM calls. call_kind tells the two apart; the rows written before this revision are LLM calls. As
in 0001, every value is written out here: a migration must not change with the code.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the three columns; every existing row becomes an LLM call."""
    # A server default, unlike 0006: an LLM call is the normal row, and the old code that writes
    # no call_kind writes LLM calls only.
    op.add_column(
        "llm_calls",
        sa.Column("call_kind", sa.Text(), server_default=sa.text("'llm'"), nullable=False),
    )
    op.add_column("llm_calls", sa.Column("text_count", sa.Integer(), nullable=True))
    op.add_column("llm_calls", sa.Column("token_count_note", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_llm_calls_call_kind_known"),
        "llm_calls",
        "call_kind IN ('llm', 'embedding')",
    )


def downgrade() -> None:
    """Drop the three columns; the embedding rows then look like LLM calls, so delete them first."""
    op.execute("DELETE FROM llm_calls WHERE call_kind = 'embedding'")
    op.drop_constraint(op.f("ck_llm_calls_call_kind_known"), "llm_calls")
    op.drop_column("llm_calls", "token_count_note")
    op.drop_column("llm_calls", "text_count")
    op.drop_column("llm_calls", "call_kind")
