"""Round-1 review hardening.

- audit_events: actor_type; occurred_at forced to the DATABASE clock on insert
  (the service cannot backdate audit rows); TRUNCATE refused by a statement
  trigger (row triggers do not fire on TRUNCATE).
- Server-side defaults for ids and timestamps, so raw SQL and seed data get the
  same values the ORM would, from the database clock.
- api_keys: a revoked key can never be active.
- outbox_events: the due-event index covers PENDING rows only.

Revision ID: 0005_round1_hardening
Revises: 0004_outbox
"""
import sqlalchemy as sa

from alembic import op

revision = "0005_round1_hardening"
down_revision = "0004_outbox"
branch_labels = None
depends_on = None

_ACTOR_TYPES = "('API_KEY', 'DASHBOARD_USER', 'CLI', 'SYSTEM')"


def upgrade() -> None:
    # ---- audit_events
    op.add_column("audit_events", sa.Column("actor_type", sa.String(16), nullable=False,
                                            server_default="API_KEY"))
    op.alter_column("audit_events", "actor_type", server_default=None)
    op.create_check_constraint("ck_audit_actor_type", "audit_events", f"actor_type IN {_ACTOR_TYPES}")
    op.alter_column("audit_events", "id", server_default=sa.text("gen_random_uuid()"))
    op.alter_column("audit_events", "occurred_at", server_default=sa.text("clock_timestamp()"))
    op.execute(
        """
        CREATE OR REPLACE FUNCTION audit_events_stamp_time()
        RETURNS TRIGGER AS $$
        BEGIN
            NEW.occurred_at := clock_timestamp();
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute("CREATE TRIGGER trg_audit_events_stamp_time BEFORE INSERT ON audit_events "
               "FOR EACH ROW EXECUTE FUNCTION audit_events_stamp_time()")
    op.execute(
        """
        CREATE OR REPLACE FUNCTION append_only_truncate_guard()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only: TRUNCATE was refused', TG_TABLE_NAME
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute("CREATE TRIGGER trg_audit_events_no_truncate BEFORE TRUNCATE ON audit_events "
               "FOR EACH STATEMENT EXECUTE FUNCTION append_only_truncate_guard()")

    # ---- server defaults
    for table in ("members", "api_keys", "outbox_events"):
        op.alter_column(table, "id", server_default=sa.text("gen_random_uuid()"))
        op.alter_column(table, "created_at", server_default=sa.text("now()"))
    op.alter_column("members", "updated_at", server_default=sa.text("now()"))
    op.alter_column("outbox_events", "available_at", server_default=sa.text("now()"))

    # ---- api_keys
    op.create_check_constraint("ck_api_keys_revoked_inactive", "api_keys",
                               "revoked_at IS NULL OR is_active = false")

    # ---- outbox_events
    op.drop_index("ix_outbox_due", table_name="outbox_events")
    op.create_index("ix_outbox_pending_due", "outbox_events", ["available_at"],
                    postgresql_where=sa.text("status = 'PENDING'"))


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_index("ix_outbox_pending_due", table_name="outbox_events")
    op.create_index("ix_outbox_due", "outbox_events", ["status", "available_at"])
    op.drop_constraint("ck_api_keys_revoked_inactive", "api_keys", type_="check")
    op.alter_column("outbox_events", "available_at", server_default=None)
    op.alter_column("members", "updated_at", server_default=None)
    for table in ("members", "api_keys", "outbox_events"):
        op.alter_column(table, "created_at", server_default=None)
        op.alter_column(table, "id", server_default=None)
    op.execute("DROP TRIGGER IF EXISTS trg_audit_events_no_truncate ON audit_events")
    op.execute("DROP FUNCTION IF EXISTS append_only_truncate_guard()")
    op.execute("DROP TRIGGER IF EXISTS trg_audit_events_stamp_time ON audit_events")
    op.execute("DROP FUNCTION IF EXISTS audit_events_stamp_time()")
    op.alter_column("audit_events", "occurred_at", server_default=None)
    op.alter_column("audit_events", "id", server_default=None)
    op.drop_constraint("ck_audit_actor_type", "audit_events", type_="check")
    op.drop_column("audit_events", "actor_type")
