"""Plan 03 review round 2.

- pincode_centroids.approximate: a pincode known only by a placeholder point keeps it, flagged.
- catalogue_tests: once retired, retired_at / retired_by never change.
- catalogue_panel_items: an item may be added only to a PANEL, only a single test (never a panel), and only in the
  transaction that created the panel — a panel's contents are frozen at creation (ruling R2-P: changing what a panel
  contains means a new code). catalogue_tests.created_at is stamped by the database (now() = the transaction's start)
  so the trigger can tell.

Revision ID: 0027_plan03_round2
Revises: 0026_plan03_round1
"""
import sqlalchemy as sa

from alembic import op

revision = "0027_plan03_round2"
down_revision = "0026_plan03_round1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pincode_centroids", sa.Column("approximate", sa.Boolean(), nullable=False,
                                                 server_default=sa.text("false")))
    op.execute("""
        CREATE OR REPLACE FUNCTION catalogue_tests_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.code IS DISTINCT FROM OLD.code THEN
                RAISE EXCEPTION 'catalogue codes are never changed' USING ERRCODE = 'check_violation';
            END IF;
            IF NEW.is_panel IS DISTINCT FROM OLD.is_panel THEN
                RAISE EXCEPTION 'a test never becomes a panel or back' USING ERRCODE = 'check_violation';
            END IF;
            IF OLD.retired_at IS NOT NULL AND (NEW.retired_at IS DISTINCT FROM OLD.retired_at
                                               OR NEW.retired_by IS DISTINCT FROM OLD.retired_by) THEN
                RAISE EXCEPTION 'a retired catalogue entry stays retired, as recorded' USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("""
        CREATE FUNCTION catalogue_panel_items_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM catalogue_tests WHERE id = NEW.panel_id AND is_panel
                           AND created_at = now()) THEN
                RAISE EXCEPTION 'panel contents are set only when the panel is created' USING ERRCODE = 'check_violation';
            END IF;
            IF EXISTS (SELECT 1 FROM catalogue_tests WHERE id = NEW.test_id AND is_panel) THEN
                RAISE EXCEPTION 'a panel component is a single test' USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER trg_catalogue_panel_items_guard BEFORE INSERT ON catalogue_panel_items "
               "FOR EACH ROW EXECUTE FUNCTION catalogue_panel_items_guard()")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute("DROP TRIGGER IF EXISTS trg_catalogue_panel_items_guard ON catalogue_panel_items")
    op.execute("DROP FUNCTION IF EXISTS catalogue_panel_items_guard()")
    op.drop_column("pincode_centroids", "approximate")
    # catalogue_tests_guard keeps the round-2 body (stricter); 0026's downgrade drops it.
