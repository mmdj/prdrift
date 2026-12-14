"""status NOT_VERIFIED of requirement_statuses

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-14 12:00:00.000000

A requirement the check did not find, while files that may hold it were left out of the check,
gets NOT_VERIFIED instead of MISSING (ADR-0015), and the run history stores it like the other
statuses. As in 0001, every value is written out here: a migration must not change with the code.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_STATUSES = "('DONE', 'CONTRADICTED', 'MISSING', 'NOT_IN_THIS_PR', 'NEEDS_DECISION')"
NEW_STATUSES = (
    "('DONE', 'CONTRADICTED', 'MISSING', 'NOT_IN_THIS_PR', 'NOT_VERIFIED', 'NEEDS_DECISION')"
)


def replace_status_check(statuses: str) -> None:
    """Drop the CHECK of requirement statuses and create it again with the given list."""
    op.drop_constraint(op.f("ck_requirement_statuses_status_known"), "requirement_statuses")
    op.create_check_constraint(
        op.f("ck_requirement_statuses_status_known"),
        "requirement_statuses",
        f"status IN {statuses}",
    )


def upgrade() -> None:
    """Allow NOT_VERIFIED as a stored requirement status."""
    replace_status_check(NEW_STATUSES)


def downgrade() -> None:
    """Allow the five older statuses only; fails while a NOT_VERIFIED status is still stored."""
    replace_status_check(OLD_STATUSES)
