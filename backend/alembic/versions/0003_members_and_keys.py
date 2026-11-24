"""Members and API keys.

Revision ID: 0003_members_and_keys
Revises: 0002_audit_events
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0003_members_and_keys"
down_revision = "0002_audit_events"
branch_labels = None
depends_on = None

member_kind = postgresql.ENUM("CLINIC", "LAB", "APP", name="member_kind", create_type=False)
member_status = postgresql.ENUM("PENDING", "APPROVED", "SUSPENDED", "REJECTED", name="member_status",
                                create_type=False)
key_role = postgresql.ENUM("MEMBER", "OPERATOR", name="key_role", create_type=False)


def upgrade() -> None:
    bind = op.get_bind()
    member_kind.create(bind, checkfirst=True)
    member_status.create(bind, checkfirst=True)
    key_role.create(bind, checkfirst=True)

    op.create_table(
        "members",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("kind", member_kind, nullable=False),
        sa.Column("legal_name", sa.String(255), nullable=False),
        sa.Column("status", member_status, nullable=False, server_default="PENDING"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_members_created", "members", ["created_at", "id"])

    op.create_table(
        "api_keys",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("member_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("members.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("role", key_role, nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("key_prefix", sa.String(12), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("(role = 'OPERATOR') = (member_id IS NULL)", name="ck_api_keys_role_member"),
    )
    op.create_index("ix_api_keys_member", "api_keys", ["member_id"])


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_table("api_keys")
    op.drop_table("members")
    bind = op.get_bind()
    key_role.drop(bind, checkfirst=True)
    member_status.drop(bind, checkfirst=True)
    member_kind.drop(bind, checkfirst=True)
