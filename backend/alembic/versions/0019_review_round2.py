"""Plan 02 review round 2.

- memberships.pending_doctor_id: a join form's "I am this doctor" waits until the person ACCEPTS (R2-I3).
- One person is at most one doctor per clinic: partial unique index on doctors (member_id, user_id).
- Index on member_invites.nominated_by_member_id (daily cap and nominator lookups).

Revision ID: 0019_review_round2
Revises: 0018_message_templates
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0019_review_round2"
down_revision = "0018_message_templates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("memberships", sa.Column("pending_doctor_id", postgresql.UUID(as_uuid=True),
                                           sa.ForeignKey("doctors.id", ondelete="RESTRICT"), nullable=True))
    op.create_index("uq_doctors_member_user", "doctors", ["member_id", "user_id"], unique=True,
                    postgresql_where=sa.text("user_id IS NOT NULL"))
    op.create_index("ix_member_invites_nominated_by", "member_invites", ["nominated_by_member_id"])


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_index("ix_member_invites_nominated_by", table_name="member_invites")
    op.drop_index("uq_doctors_member_user", table_name="doctors")
    op.drop_column("memberships", "pending_doctor_id")
