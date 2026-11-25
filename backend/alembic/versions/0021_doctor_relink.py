"""Plan 02 follow-up: re-linking a doctor that had a login (R3-3 as amended, 2026-11-25).

- doctors.previous_user_id: the person whose login was last removed from this doctor record. A re-link by the
  clinic's own admin or key goes only to that same person (same phone); any other person needs an invite issued by
  the network operator. Rows unlinked before this migration have no value and therefore need the operator.
- message_template DOCTOR_RELINK: the fixed notice to the previous login's phone when the record is linked to
  someone else.

Revision ID: 0021_doctor_relink
Revises: 0020_review_round3
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0021_doctor_relink"
down_revision = "0020_review_round3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("doctors", sa.Column("previous_user_id", UUID(as_uuid=True),
                                       sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True))
    op.execute("ALTER TYPE message_template ADD VALUE IF NOT EXISTS 'DOCTOR_RELINK'")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_column("doctors", "previous_user_id")
    # PostgreSQL cannot drop enum values; the extra value is harmless.
