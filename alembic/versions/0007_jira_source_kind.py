"""source kind "jira" for documents and snapshots

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-28 12:00:00.000000

The "Done when" section of a Jira card can be registered as a document ("prdrift ingest --jira
DRIFT-41"), so both CHECK lists of source kinds get "jira". As in 0001, every value is written
out here: a migration must not change with the code.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_SOURCE_KINDS = "('docx', 'markdown')"
NEW_SOURCE_KINDS = "('docx', 'markdown', 'jira')"


def replace_source_kind_checks(source_kinds: str) -> None:
    """Drop the two CHECKs of source kinds and create them again with the given list."""
    op.drop_constraint(op.f("ck_source_documents_kind_known"), "source_documents")
    op.create_check_constraint(
        op.f("ck_source_documents_kind_known"), "source_documents", f"kind IN {source_kinds}"
    )
    op.drop_constraint(op.f("ck_snapshots_source_kind_known"), "snapshots")
    op.create_check_constraint(
        op.f("ck_snapshots_source_kind_known"), "snapshots", f"source_kind IN {source_kinds}"
    )


def upgrade() -> None:
    """Allow "jira" as the kind of a document and of a snapshot."""
    replace_source_kind_checks(NEW_SOURCE_KINDS)


def downgrade() -> None:
    """Allow only "docx" and "markdown" again; fails while a Jira document is still stored."""
    replace_source_kind_checks(OLD_SOURCE_KINDS)
