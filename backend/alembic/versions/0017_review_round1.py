"""Plan 02 review round 1: schema for all fixes.

- users: email_confirmed_at; email unique only among CONFIRMED emails (S-C1, S-I1, D-I1).
- memberships: activated_at (NULL = awaiting acceptance by phone OTP) — existing rows are active (S-C1).
- members: reverification marker, pending webhook/ABDM client id, profile_version, nabl_verified_at (V-C1, D-I4).
- otp_challenges: purpose (SIGN_IN, EMAIL_CONFIRM).
- invite purposes API_KEY_CLAIM, CONTACT_CHANGE (V-I3, V-I4); two indexes on member_invites.
- idempotency_keys: no DELETE for the service role.

Revision ID: 0017_review_round1
Revises: 0016_invite_inviter_revocation
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0017_review_round1"
down_revision = "0016_invite_inviter_revocation"
branch_labels = None
depends_on = None

otp_purpose = postgresql.ENUM("SIGN_IN", "EMAIL_CONFIRM", name="otp_purpose", create_type=False)
OLD_LAB = ("kind = 'LAB' OR (ce_registration_number IS NULL AND ce_registration_state IS NULL AND latitude IS NULL "
           "AND longitude IS NULL AND opening_hours IS NULL AND nabl_number IS NULL AND accepting_orders = false)")
NEW_LAB = OLD_LAB[:-1] + " AND nabl_verified_at IS NULL)"
OLD_APP = "kind = 'APP' OR (app_kind IS NULL AND webhook_url IS NULL AND abdm_client_id IS NULL)"
NEW_APP = OLD_APP[:-1] + " AND pending_webhook_url IS NULL AND pending_abdm_client_id IS NULL)"


def upgrade() -> None:
    op.add_column("users", sa.Column("email_confirmed_at", sa.DateTime(timezone=True), nullable=True))
    op.drop_constraint("users_email_digest_key", "users", type_="unique")
    op.create_index("uq_users_email_confirmed", "users", ["email_digest"], unique=True,
                    postgresql_where=sa.text("email_confirmed_at IS NOT NULL"))

    op.add_column("memberships", sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE memberships SET activated_at = created_at")

    for column in (sa.Column("reverification_required_at", sa.DateTime(timezone=True), nullable=True),
                   sa.Column("reverification_fields", postgresql.JSONB(), nullable=True),
                   sa.Column("profile_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
                   sa.Column("nabl_verified_at", sa.DateTime(timezone=True), nullable=True),
                   sa.Column("pending_webhook_url", sa.String(500), nullable=True),
                   sa.Column("pending_abdm_client_id", sa.String(100), nullable=True)):
        op.add_column("members", column)
    op.drop_constraint("ck_members_lab_fields", "members", type_="check")
    op.create_check_constraint("ck_members_lab_fields", "members", NEW_LAB)
    op.drop_constraint("ck_members_app_fields", "members", type_="check")
    op.create_check_constraint("ck_members_app_fields", "members", NEW_APP)

    otp_purpose.create(op.get_bind(), checkfirst=True)
    op.add_column("otp_challenges", sa.Column("purpose", otp_purpose, nullable=False, server_default="SIGN_IN"))

    op.execute("ALTER TYPE invite_purpose ADD VALUE IF NOT EXISTS 'API_KEY_CLAIM'")
    op.execute("ALTER TYPE invite_purpose ADD VALUE IF NOT EXISTS 'CONTACT_CHANGE'")
    op.create_index("ix_member_invites_inviter_key", "member_invites", ["invited_by_key_id"])
    op.create_index("ix_member_invites_purpose_actor_time", "member_invites",
                    ["purpose", "invited_by_actor_type", "created_at"])

    op.execute("REVOKE DELETE ON idempotency_keys FROM network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute("GRANT DELETE ON idempotency_keys TO network_app")
    op.drop_index("ix_member_invites_purpose_actor_time", table_name="member_invites")
    op.drop_index("ix_member_invites_inviter_key", table_name="member_invites")
    op.drop_column("otp_challenges", "purpose")
    otp_purpose.drop(op.get_bind(), checkfirst=True)
    op.drop_constraint("ck_members_app_fields", "members", type_="check")
    op.create_check_constraint("ck_members_app_fields", "members", OLD_APP)
    op.drop_constraint("ck_members_lab_fields", "members", type_="check")
    op.create_check_constraint("ck_members_lab_fields", "members", OLD_LAB)
    for column in ("pending_abdm_client_id", "pending_webhook_url", "nabl_verified_at", "profile_version",
                   "reverification_fields", "reverification_required_at"):
        op.drop_column("members", column)
    op.drop_column("memberships", "activated_at")
    op.drop_index("uq_users_email_confirmed", table_name="users")
    op.create_unique_constraint("users_email_digest_key", "users", ["email_digest"])
    op.drop_column("users", "email_confirmed_at")
