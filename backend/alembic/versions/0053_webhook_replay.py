"""Plan 07 task 10 (carry-forward, plan 04A rounds 2/3; ruling P7-25): a member replays its own FAILED webhook deliveries.

``webhook_deliveries.replay_count`` (≥ 0): how often the member re-queued this delivery; the API allows
WEBHOOK_MAX_REPLAYS (3). DONT-DO #53: the count is budget-bearing, so a trigger keeps its legal changes — it only goes
up, by one, and only together with FAILED → PENDING; a FAILED delivery goes back to PENDING only that way.

Revision ID: 0053_webhook_replay
Revises: 0052_billing
"""
import sqlalchemy as sa

from alembic import op

revision = "0053_webhook_replay"
down_revision = "0052_billing"
branch_labels = None
depends_on = None

SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"


def upgrade() -> None:
    op.add_column("webhook_deliveries", sa.Column("replay_count", sa.SmallInteger(), nullable=False,
                                                  server_default=sa.text("0")))
    op.create_check_constraint("ck_webhook_deliveries_replay_count", "webhook_deliveries", "replay_count >= 0")
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.webhook_deliveries_replay_legal() RETURNS trigger LANGUAGE plpgsql
        {SEARCH_PATH} AS $$
        BEGIN
            IF NEW.replay_count < OLD.replay_count OR NEW.replay_count > OLD.replay_count + 1 THEN
                RAISE EXCEPTION 'a replay count only goes up by one' USING ERRCODE = 'check_violation';
            END IF;
            IF (NEW.replay_count = OLD.replay_count + 1)
                    IS DISTINCT FROM (OLD.status = 'FAILED' AND NEW.status = 'PENDING') THEN
                RAISE EXCEPTION 'a FAILED delivery goes back to PENDING only by a replay, and a replay only from FAILED'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER trg_webhook_deliveries_replay_legal BEFORE UPDATE ON webhook_deliveries "
               "FOR EACH ROW EXECUTE FUNCTION public.webhook_deliveries_replay_legal()")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute("DROP TRIGGER IF EXISTS trg_webhook_deliveries_replay_legal ON webhook_deliveries")
    op.execute("DROP FUNCTION IF EXISTS public.webhook_deliveries_replay_legal()")
    op.drop_constraint("ck_webhook_deliveries_replay_count", "webhook_deliveries")
    op.drop_column("webhook_deliveries", "replay_count")
