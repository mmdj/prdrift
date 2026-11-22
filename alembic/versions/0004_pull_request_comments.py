"""pull request comments: our visible comment of each PR, by id

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-22 18:00:00.000000

Table of docs/db_schema_draft.md §2.14 (ADR-0020): one row per PR with the REST id and the
GraphQL id of our visible comment and the fingerprint of the result it shows. The next run updates
the comment by id, or minimizes it and adds a new one, without reading the PR conversation.
As in 0001, every value is written out here: a migration must not change with the code.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SHA256_PATTERN = "'^[0-9a-f]{64}$'"


def upgrade() -> None:
    """Create pull_request_comments with its key to repositories."""
    # op.f("..."): the names are final, the naming convention must not add its prefix again.
    op.create_table(
        "pull_request_comments",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("repository_id", sa.BigInteger(), nullable=False),
        sa.Column("pull_request_number", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("comment_id", sa.BigInteger(), nullable=False),
        sa.Column("node_id", sa.Text(), nullable=False),
        sa.Column("result_fingerprint", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint(
            "tenant_id",
            "repository_id",
            "pull_request_number",
            name=op.f("pk_pull_request_comments"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "repository_id"],
            ["repositories.tenant_id", "repositories.id"],
            name=op.f("fk_pull_request_comments_tenant_id_repository_id_repositories"),
        ),
        sa.CheckConstraint(
            f"result_fingerprint ~ {SHA256_PATTERN}",
            name=op.f("ck_pull_request_comments_result_fingerprint_sha256"),
        ),
    )


def downgrade() -> None:
    """Drop the table; the next run then finds our comment by search, as before."""
    op.drop_table("pull_request_comments")
