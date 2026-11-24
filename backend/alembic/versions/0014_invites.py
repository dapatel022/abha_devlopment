"""Single-use invite links (member join and staff join).

Revision ID: 0014_invites
Revises: 0013_otp_issued_by_worker
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0014_invites"
down_revision = "0013_otp_issued_by_worker"
branch_labels = None
depends_on = None

invite_purpose = postgresql.ENUM("MEMBER_JOIN", "STAFF_JOIN", name="invite_purpose", create_type=False)
contact_channel = postgresql.ENUM(name="contact_channel", create_type=False)
user_role = postgresql.ENUM(name="user_role", create_type=False)


def upgrade() -> None:
    invite_purpose.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "member_invites",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("purpose", invite_purpose, nullable=False),
        sa.Column("member_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("members.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("channel", contact_channel, nullable=False),
        sa.Column("destination_digest", sa.String(64), nullable=False),
        sa.Column("destination_encrypted", sa.Text(), nullable=False),
        sa.Column("destination_mask", sa.String(260), nullable=False),
        sa.Column("hmac_key_fp", sa.String(16), nullable=False),
        sa.Column("enc_key_fp", sa.String(16), nullable=False),
        sa.Column("role", user_role, nullable=True),
        sa.Column("invitee_name", sa.String(120), nullable=True),
        sa.Column("doctor_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("doctors.id", ondelete="RESTRICT"),
                  nullable=True),
        sa.Column("invited_by_actor_type", sa.String(16), nullable=False),
        sa.Column("invited_by", sa.String(128), nullable=True),
        sa.Column("nominated_by_member_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("members.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_member_invites_destination", "member_invites", ["destination_digest", "created_at"])
    op.create_index("ix_member_invites_member", "member_invites", ["member_id"])
    op.execute("REVOKE DELETE ON member_invites FROM network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_table("member_invites")
    invite_purpose.drop(op.get_bind(), checkfirst=True)
