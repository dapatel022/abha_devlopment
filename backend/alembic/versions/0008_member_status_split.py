"""Split member status: identity verification is separate from suspension.

Plan-01 carry-forward obligation: un-suspending must not lose "was approved". Ruling R-01:
suspension stops NEW business only, so it must be a separate fact, not a status value.

Data: PENDING/APPROVED/REJECTED map across; SUSPENDED becomes APPROVED + suspended_at = now()
with reason OPERATOR_REVIEW (ruling P-01: "suspended" meant "approved, then withdrawn").

Revision ID: 0008_member_status_split
Revises: 0007_key_integrity_db_timeouts
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0008_member_status_split"
down_revision = "0007_key_integrity_db_timeouts"
branch_labels = None
depends_on = None

verification_status = postgresql.ENUM("PENDING", "APPROVED", "REJECTED", name="verification_status",
                                      create_type=False)
suspension_reason = postgresql.ENUM("REGISTRATION_LAPSED", "COMPLAINT", "NON_PAYMENT", "OPERATOR_REVIEW", "OTHER",
                                    name="suspension_reason", create_type=False)
member_status = postgresql.ENUM("PENDING", "APPROVED", "SUSPENDED", "REJECTED", name="member_status",
                                create_type=False)


def upgrade() -> None:
    bind = op.get_bind()
    verification_status.create(bind, checkfirst=True)
    suspension_reason.create(bind, checkfirst=True)
    op.add_column("members", sa.Column("verification_status", verification_status, nullable=False,
                                       server_default="PENDING"))
    op.add_column("members", sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("members", sa.Column("verified_by", sa.String(128), nullable=True))
    op.add_column("members", sa.Column("verification_note", sa.String(500), nullable=True))
    op.add_column("members", sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("members", sa.Column("suspension_reason", suspension_reason, nullable=True))
    op.add_column("members", sa.Column("channel_confirmed_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("""
        UPDATE members SET
            verification_status = (CASE status::text WHEN 'SUSPENDED' THEN 'APPROVED' ELSE status::text END)
                                  ::verification_status,
            suspended_at = CASE WHEN status = 'SUSPENDED' THEN now() END,
            suspension_reason = CASE WHEN status = 'SUSPENDED' THEN 'OPERATOR_REVIEW'::suspension_reason END
    """)
    op.create_check_constraint("ck_members_suspension_has_reason", "members",
                               "(suspended_at IS NULL) = (suspension_reason IS NULL)")
    op.drop_column("members", "status")
    member_status.drop(bind, checkfirst=True)


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    bind = op.get_bind()
    member_status.create(bind, checkfirst=True)
    op.add_column("members", sa.Column("status", member_status, nullable=False, server_default="PENDING"))
    op.execute("""
        UPDATE members SET status = (CASE WHEN suspended_at IS NOT NULL THEN 'SUSPENDED'
                                     ELSE verification_status::text END)::member_status
    """)
    op.drop_constraint("ck_members_suspension_has_reason", "members", type_="check")
    for column in ("channel_confirmed_at", "suspension_reason", "suspended_at", "verification_note", "verified_by",
                   "verified_at", "verification_status"):
        op.drop_column("members", column)
    suspension_reason.drop(bind, checkfirst=True)
    verification_status.drop(bind, checkfirst=True)
