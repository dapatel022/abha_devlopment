"""Transactional outbox.

Revision ID: 0004_outbox
Revises: 0003_members_and_keys
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0004_outbox"
down_revision = "0003_members_and_keys"
branch_labels = None
depends_on = None

outbox_status = postgresql.ENUM("PENDING", "DONE", "FAILED", name="outbox_status", create_type=False)


def upgrade() -> None:
    outbox_status.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "outbox_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("member_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", outbox_status, nullable=False, server_default="PENDING"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_outbox_due", "outbox_events", ["status", "available_at"])


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_table("outbox_events")
    outbox_status.drop(op.get_bind(), checkfirst=True)
