"""status and updated_at of webhook deliveries

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-25 12:00:00.000000

A delivery was a duplicate as soon as its id was stored, before its run started, so a server
crash in between lost the event: GitHub's redelivery was answered "duplicate". Now a row is
"received" while its run works and "done" or "failed" after it; a stale "received" row and a
"failed" one can be claimed again. The rows written before this revision count as "done": their
runs ended long ago. As in 0001, every value is written out here: a migration must not change
with the code.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add status and updated_at, fill them for the old rows, then make them required."""
    # Added as nullable and filled by an UPDATE, without a column default: a default "done" would
    # also hide a future INSERT that forgot the status.
    op.add_column("webhook_deliveries", sa.Column("status", sa.Text(), nullable=True))
    op.add_column(
        "webhook_deliveries",
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute("UPDATE webhook_deliveries SET status = 'done', updated_at = received_at")
    op.alter_column("webhook_deliveries", "status", nullable=False)
    op.alter_column("webhook_deliveries", "updated_at", nullable=False)
    op.create_check_constraint(
        op.f("ck_webhook_deliveries_status_known"),
        "webhook_deliveries",
        "status IN ('received', 'done', 'failed')",
    )


def downgrade() -> None:
    """Drop status and updated_at; every remaining id is a duplicate again, as before 0006."""
    op.drop_constraint(op.f("ck_webhook_deliveries_status_known"), "webhook_deliveries")
    op.drop_column("webhook_deliveries", "updated_at")
    op.drop_column("webhook_deliveries", "status")
