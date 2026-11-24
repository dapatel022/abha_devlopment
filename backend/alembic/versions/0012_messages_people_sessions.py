"""Outgoing messages (local capture), people, memberships, OTP challenges, dashboard sessions.

Also widens audit actor types with LINK (holder of a single-use invite link) and PUBLIC
(anonymous public sign-up). The service role never deletes any of these rows.

Revision ID: 0012_messages_people_sessions
Revises: 0011_evidence_source
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0012_messages_people_sessions"
down_revision = "0011_evidence_source"
branch_labels = None
depends_on = None

message_template = postgresql.ENUM("MEMBER_INVITE", "STAFF_INVITE", "OTP", name="message_template", create_type=False)
message_status = postgresql.ENUM("QUEUED", "DELIVERED", name="message_status", create_type=False)
user_role = postgresql.ENUM("DOCTOR", "CLINIC_STAFF", "CLINIC_ADMIN", "LAB_STAFF", "LAB_ADMIN", "OPERATOR",
                            name="user_role", create_type=False)
contact_channel = postgresql.ENUM(name="contact_channel", create_type=False)

_ID = dict(primary_key=True, server_default=sa.text("gen_random_uuid()"))
_TABLES = ("outgoing_messages", "users", "memberships", "otp_challenges", "user_sessions")


def _created():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()"))


def upgrade() -> None:
    bind = op.get_bind()
    for enum in (message_template, message_status, user_role):
        enum.create(bind, checkfirst=True)

    op.create_table(
        "outgoing_messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), **_ID),
        sa.Column("template", message_template, nullable=False),
        sa.Column("channel", contact_channel, nullable=False),
        sa.Column("destination_digest", sa.String(64), nullable=False),
        sa.Column("destination_encrypted", sa.Text(), nullable=False),
        sa.Column("destination_mask", sa.String(260), nullable=False),
        sa.Column("body_encrypted", sa.Text(), nullable=False),
        sa.Column("hmac_key_fp", sa.String(16), nullable=False),
        sa.Column("enc_key_fp", sa.String(16), nullable=False),
        sa.Column("status", message_status, nullable=False, server_default="QUEUED"),
        sa.Column("provider", sa.String(40), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        _created(),
    )
    op.create_index("ix_outgoing_messages_destination", "outgoing_messages", ["destination_digest", "created_at"])

    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), **_ID),
        sa.Column("full_name", sa.String(120), nullable=False),
        sa.Column("phone_digest", sa.String(64), nullable=False, unique=True),
        sa.Column("phone_encrypted", sa.Text(), nullable=False),
        sa.Column("phone_mask", sa.String(16), nullable=False),
        sa.Column("email_digest", sa.String(64), nullable=True, unique=True),
        sa.Column("email_encrypted", sa.Text(), nullable=True),
        sa.Column("email_mask", sa.String(260), nullable=True),
        sa.Column("hmac_key_fp", sa.String(16), nullable=False),
        sa.Column("enc_key_fp", sa.String(16), nullable=False),
        sa.Column("phone_confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_sign_in_at", sa.DateTime(timezone=True), nullable=True),
        _created(),
    )

    op.create_table(
        "memberships",
        sa.Column("id", postgresql.UUID(as_uuid=True), **_ID),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("member_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("members.id", ondelete="RESTRICT"),
                  nullable=True),
        sa.Column("role", user_role, nullable=False),
        _created(),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("(role = 'OPERATOR') = (member_id IS NULL)", name="ck_memberships_operator_has_no_member"),
    )
    op.create_index("uq_memberships_active", "memberships", ["user_id", "member_id", "role"], unique=True,
                    postgresql_where=sa.text("revoked_at IS NULL AND member_id IS NOT NULL"))
    op.create_index("uq_memberships_active_operator", "memberships", ["user_id"], unique=True,
                    postgresql_where=sa.text("revoked_at IS NULL AND role = 'OPERATOR'"))
    op.create_index("ix_memberships_member", "memberships", ["member_id"])

    op.create_table(
        "otp_challenges",
        sa.Column("id", postgresql.UUID(as_uuid=True), **_ID),
        sa.Column("destination_digest", sa.String(64), nullable=False),
        sa.Column("hmac_key_fp", sa.String(16), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="RESTRICT"),
                  nullable=True),
        sa.Column("channel", contact_channel, nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        _created(),
    )
    op.create_index("ix_otp_challenges_destination", "otp_challenges", ["destination_digest", "created_at"])

    op.create_table(
        "user_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), **_ID),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        _created(),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_user_sessions_user", "user_sessions", ["user_id"])

    op.execute("REVOKE DELETE ON " + ", ".join(_TABLES) + " FROM network_app")

    op.drop_constraint("ck_audit_actor_type", "audit_events", type_="check")
    op.create_check_constraint("ck_audit_actor_type", "audit_events",
                               "actor_type IN ('API_KEY', 'DASHBOARD_USER', 'CLI', 'SYSTEM', 'LINK', 'PUBLIC')")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_constraint("ck_audit_actor_type", "audit_events", type_="check")
    op.create_check_constraint("ck_audit_actor_type", "audit_events",
                               "actor_type IN ('API_KEY', 'DASHBOARD_USER', 'CLI', 'SYSTEM')")
    for table in reversed(_TABLES):
        op.drop_table(table)
    bind = op.get_bind()
    for enum in (user_role, message_status, message_template):
        enum.drop(bind, checkfirst=True)
