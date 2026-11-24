"""Audit trail, append-only by trigger AND by privilege.

Two mechanisms, because each alone is defeated by the other's gap:
  1. A BEFORE UPDATE OR DELETE trigger binds every role, including the owner.
     It RAISES rather than RETURN NULL, so an attempt can never look like success.
  2. network_app has UPDATE/DELETE revoked, so it also cannot remove a row by
     other means.
(Pattern from abha-identity-service migration 004.)

Revision ID: 0002_audit_events
Revises: 0001_baseline_grants
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0002_audit_events"
down_revision = "0001_baseline_grants"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "audit_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_key_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_user_id", sa.String(128), nullable=True),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("subject_type", sa.String(64), nullable=False),
        sa.Column("subject_id", sa.String(128), nullable=False),
        sa.Column("member_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("detail", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.create_index("ix_audit_subject", "audit_events", ["subject_type", "subject_id"])
    op.create_index("ix_audit_member_time", "audit_events", ["member_id", "occurred_at"])
    op.execute(
        """
        CREATE OR REPLACE FUNCTION append_only_guard()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only: % on row % was refused',
                TG_TABLE_NAME, TG_OP, COALESCE(OLD.id::text, '(unknown)')
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_audit_events_append_only BEFORE UPDATE OR DELETE ON audit_events "
        "FOR EACH ROW EXECUTE FUNCTION append_only_guard()"
    )
    op.execute("REVOKE UPDATE, DELETE ON audit_events FROM network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()  # dropping the audit trail: only ever on a throwaway database
    op.execute("DROP TRIGGER IF EXISTS trg_audit_events_append_only ON audit_events")
    op.drop_table("audit_events")
    op.execute("DROP FUNCTION IF EXISTS append_only_guard()")
