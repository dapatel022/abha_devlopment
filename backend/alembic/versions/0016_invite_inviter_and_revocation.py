"""Staff invites remember the credential that issued them, and can be withdrawn
(security review finding 7, 2026-11-24).

Revision ID: 0016_invite_inviter_revocation
Revises: 0015_app_authorisations
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0016_invite_inviter_revocation"
down_revision = "0015_app_authorisations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("member_invites", sa.Column("invited_by_key_id", postgresql.UUID(as_uuid=True),
                                              sa.ForeignKey("api_keys.id", ondelete="RESTRICT"), nullable=True))
    op.add_column("member_invites", sa.Column("invited_by_membership_id", postgresql.UUID(as_uuid=True),
                                              sa.ForeignKey("memberships.id", ondelete="RESTRICT"), nullable=True))
    op.add_column("member_invites", sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_member_invites_inviter_membership", "member_invites", ["invited_by_membership_id"])


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_index("ix_member_invites_inviter_membership", table_name="member_invites")
    for column in ("revoked_at", "invited_by_membership_id", "invited_by_key_id"):
        op.drop_column("member_invites", column)
