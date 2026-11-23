"""analysis runs, their document checks and statuses, and merged pull requests

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-23 12:00:00.000000

Tables of docs/db_schema_draft.md §2.7-§2.9 and §2.16: one row per finished run, one per linked
document it checked, one status per requirement with the verbatim diff quote as evidence (no raw
diff, NFR-7), and one row per merged PR for the feature state of ADR-0016.
As in 0001, every value is written out here: a migration must not change with the code.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SHA256_PATTERN = "'^[0-9a-f]{64}$'"
GIT_SHA_PATTERN = "'^([0-9a-f]{40}|[0-9a-f]{64})$'"
TRIGGERS = (
    "'opened', 'reopened', 'synchronize', 'ready_for_review', 'comment_command', 'decision_command'"
)
OUTCOMES = "'published', 'problem_comment', 'failed', 'skipped'"
STATUSES = "'DONE', 'CONTRADICTED', 'MISSING', 'NOT_IN_THIS_PR', 'NEEDS_DECISION'"


def upgrade() -> None:
    """Create the run tables, parents first, and pull_request_merges."""
    # op.f("..."): the names are final, the naming convention must not add its prefix again.
    op.create_table(
        "analysis_runs",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("repository_id", sa.BigInteger(), nullable=True),
        sa.Column("pull_request_number", sa.Integer(), nullable=True),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("delivery_id", sa.Text(), nullable=True),
        sa.Column("base_sha", sa.Text(), nullable=True),
        sa.Column("head_sha", sa.Text(), nullable=True),
        sa.Column("diff_hash", sa.Text(), nullable=True),
        sa.Column("diff_characters", sa.Integer(), nullable=True),
        sa.Column("check_prompt_version", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("error_type", sa.Text(), nullable=True),
        sa.Column("made_llm_call", sa.Boolean(), nullable=False),
        sa.Column("cost_usd", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_analysis_runs")),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.tenant_id"],
            name=op.f("fk_analysis_runs_tenant_id_tenants"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "repository_id"],
            ["repositories.tenant_id", "repositories.id"],
            name=op.f("fk_analysis_runs_tenant_id_repository_id_repositories"),
        ),
        sa.UniqueConstraint("tenant_id", "run_id", name=op.f("uq_analysis_runs_tenant_id_run_id")),
        sa.CheckConstraint(f"trigger IN ({TRIGGERS})", name=op.f("ck_analysis_runs_trigger_known")),
        sa.CheckConstraint(f"outcome IN ({OUTCOMES})", name=op.f("ck_analysis_runs_outcome_known")),
        sa.CheckConstraint(
            "(outcome = 'failed') = (error_type IS NOT NULL)",
            name=op.f("ck_analysis_runs_error_type_when_failed"),
        ),
        sa.CheckConstraint(
            f"base_sha ~ {GIT_SHA_PATTERN}", name=op.f("ck_analysis_runs_base_sha_git_sha")
        ),
        sa.CheckConstraint(
            f"head_sha ~ {GIT_SHA_PATTERN}", name=op.f("ck_analysis_runs_head_sha_git_sha")
        ),
        sa.CheckConstraint(
            f"diff_hash ~ {SHA256_PATTERN}", name=op.f("ck_analysis_runs_diff_hash_sha256")
        ),
        sa.CheckConstraint(
            "diff_characters >= 0", name=op.f("ck_analysis_runs_diff_characters_not_negative")
        ),
    )
    op.create_index(
        "ix_analysis_runs_pull_request",
        "analysis_runs",
        ["tenant_id", "repository_id", "pull_request_number", "finished_at"],
    )

    op.create_table(
        "run_document_checks",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("requirement_set_id", sa.BigInteger(), nullable=False),
        sa.Column("cache_key", sa.Text(), nullable=False),
        sa.Column("from_cache", sa.Boolean(), nullable=False),
        sa.Column("undocumented_behaviour", postgresql.JSONB(none_as_null=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_run_document_checks")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["analysis_runs.tenant_id", "analysis_runs.run_id"],
            name=op.f("fk_run_document_checks_tenant_id_run_id_analysis_runs"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "requirement_set_id"],
            ["requirement_sets.tenant_id", "requirement_sets.id"],
            name="fk_run_document_checks_set",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "run_id",
            "requirement_set_id",
            name=op.f("uq_run_document_checks_tenant_id_run_id_requirement_set_id"),
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "requirement_set_id",
            "id",
            name=op.f("uq_run_document_checks_tenant_id_requirement_set_id_id"),
        ),
        sa.CheckConstraint(
            f"cache_key ~ {SHA256_PATTERN}", name=op.f("ck_run_document_checks_cache_key_sha256")
        ),
    )

    op.create_table(
        "requirement_statuses",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("run_document_check_id", sa.BigInteger(), nullable=False),
        sa.Column("requirement_set_id", sa.BigInteger(), nullable=False),
        sa.Column("requirement_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("diff_quote", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_requirement_statuses")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "requirement_set_id", "run_document_check_id"],
            [
                "run_document_checks.tenant_id",
                "run_document_checks.requirement_set_id",
                "run_document_checks.id",
            ],
            name="fk_requirement_statuses_check",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "requirement_set_id", "requirement_id"],
            ["requirements.tenant_id", "requirements.requirement_set_id", "requirements.id"],
            name="fk_requirement_statuses_requirement",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "run_document_check_id",
            "requirement_id",
            name="uq_requirement_statuses_check_requirement",
        ),
        sa.CheckConstraint(
            f"status IN ({STATUSES})", name=op.f("ck_requirement_statuses_status_known")
        ),
    )
    op.create_index(
        "ix_requirement_statuses_tenant_id_requirement_id",
        "requirement_statuses",
        ["tenant_id", "requirement_id"],
    )

    op.create_table(
        "pull_request_merges",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("repository_id", sa.BigInteger(), nullable=False),
        sa.Column("pull_request_number", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("merged_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("merge_commit_sha", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint(
            "tenant_id",
            "repository_id",
            "pull_request_number",
            name=op.f("pk_pull_request_merges"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "repository_id"],
            ["repositories.tenant_id", "repositories.id"],
            name=op.f("fk_pull_request_merges_tenant_id_repository_id_repositories"),
        ),
        sa.CheckConstraint(
            f"merge_commit_sha ~ {GIT_SHA_PATTERN}",
            name=op.f("ck_pull_request_merges_merge_commit_sha_git_sha"),
        ),
    )


def downgrade() -> None:
    """Drop the tables, children first."""
    op.drop_table("pull_request_merges")
    op.drop_index(
        "ix_requirement_statuses_tenant_id_requirement_id", table_name="requirement_statuses"
    )
    op.drop_table("requirement_statuses")
    op.drop_table("run_document_checks")
    op.drop_index("ix_analysis_runs_pull_request", table_name="analysis_runs")
    op.drop_table("analysis_runs")
