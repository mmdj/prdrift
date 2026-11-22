"""llm calls, webhook deliveries and the check cache: the last data/ files move to tables

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-22 08:30:00.000000

Tables of docs/db_schema_draft.md §2.10-§2.12:
- llm_calls, the ledger: INSERT only, the same fields as a line of data/ledger.jsonl;
- webhook_deliveries: the dedupe of GitHub deliveries in one INSERT ... ON CONFLICT DO NOTHING,
  deleted after 30 days;
- check_cache: the exact cache of PR checks, upsert, with the parts of the key as columns.
As in 0001, every value is written out here: a migration must not change with the code.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SHA256_PATTERN = "'^[0-9a-f]{64}$'"


def upgrade() -> None:
    """Create llm_calls, webhook_deliveries and check_cache with their keys and indexes."""
    # op.f("..."): the names are final, the naming convention must not add its prefix again.
    op.create_table(
        "llm_calls",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("called_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("prompt_name", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("model_version", sa.Text(), nullable=True),
        sa.Column("stop_reason", sa.Text(), nullable=True),
        sa.Column("error_type", sa.Text(), nullable=True),
        sa.Column("input_hash", sa.Text(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("cache_read_input_tokens", sa.Integer(), nullable=True),
        sa.Column("cache_write_input_tokens", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=True),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_calls")),
        sa.CheckConstraint(
            f"input_hash ~ {SHA256_PATTERN}", name=op.f("ck_llm_calls_input_hash_sha256")
        ),
    )
    op.create_index("ix_llm_calls_tenant_id_run_id", "llm_calls", ["tenant_id", "run_id"])
    op.create_index("ix_llm_calls_tenant_id_called_at", "llm_calls", ["tenant_id", "called_at"])

    op.create_table(
        "webhook_deliveries",
        sa.Column("delivery_id", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("repository_id", sa.BigInteger(), nullable=True),
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("delivery_id", name=op.f("pk_webhook_deliveries")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "repository_id"],
            ["repositories.tenant_id", "repositories.id"],
            name=op.f("fk_webhook_deliveries_tenant_id_repository_id_repositories"),
        ),
    )
    op.create_index("ix_webhook_deliveries_received_at", "webhook_deliveries", ["received_at"])

    op.create_table(
        "check_cache",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("cache_key", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.Column("diff_hash", sa.Text(), nullable=False),
        sa.Column("extraction_prompt_version", sa.Text(), nullable=False),
        sa.Column("check_prompt_version", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("check_result", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "cache_key", name=op.f("pk_check_cache")),
        sa.CheckConstraint(
            f"cache_key ~ {SHA256_PATTERN}", name=op.f("ck_check_cache_cache_key_sha256")
        ),
        sa.CheckConstraint(
            f"content_hash ~ {SHA256_PATTERN}", name=op.f("ck_check_cache_content_hash_sha256")
        ),
        sa.CheckConstraint(
            f"diff_hash ~ {SHA256_PATTERN}", name=op.f("ck_check_cache_diff_hash_sha256")
        ),
    )
    op.create_index("ix_check_cache_last_used_at", "check_cache", ["last_used_at"])


def downgrade() -> None:
    """Drop the three tables with their rows; the data/ files are not written back."""
    op.drop_table("check_cache")
    op.drop_table("webhook_deliveries")
    op.drop_table("llm_calls")
