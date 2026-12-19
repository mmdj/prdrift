"""search queries of requirement texts

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-19 15:00:00.000000

The code search of a PR over the size cap finds each requirement's code with its English text and
code keywords from one LLM call (ADR-0025). The answer is kept under the hash of the requirement
text, the rewrite prompt version, the provider and the model, so a second run makes no LLM call.
As in 0001, every value is written out here: a migration must not change with the code.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create search_queries with its key and the sha256 check of the key."""
    # op.f("..."): the names are final, the naming convention must not add its prefix again.
    op.create_table(
        "search_queries",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("query_key", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("english_text", sa.Text(), nullable=False),
        sa.Column("keywords", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "query_key", name=op.f("pk_search_queries")),
        sa.CheckConstraint(
            "query_key ~ '^[0-9a-f]{64}$'", name=op.f("ck_search_queries_query_key_sha256")
        ),
    )


def downgrade() -> None:
    """Drop search_queries; the next run asks the LLM again."""
    op.drop_table("search_queries")
