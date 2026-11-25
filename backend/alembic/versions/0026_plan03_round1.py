"""Plan 03 review round 1.

- pincode_centroids.withdrawn_at: a pincode missing from the latest loaded file is withdrawn (never deleted).
- catalogue_tests: the database refuses changing an entry's code or kind (test ↔ panel) and un-retiring it — the
  rule "codes are never re-coded, retired is permanent" must not rest on every writer remembering it (DONT-DO #28).

Revision ID: 0026_plan03_round1
Revises: 0025_doctor_shortlist
"""
import sqlalchemy as sa

from alembic import op

revision = "0026_plan03_round1"
down_revision = "0025_doctor_shortlist"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pincode_centroids", sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("""
        CREATE FUNCTION catalogue_tests_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.code IS DISTINCT FROM OLD.code THEN
                RAISE EXCEPTION 'catalogue codes are never changed' USING ERRCODE = 'check_violation';
            END IF;
            IF NEW.is_panel IS DISTINCT FROM OLD.is_panel THEN
                RAISE EXCEPTION 'a test never becomes a panel or back' USING ERRCODE = 'check_violation';
            END IF;
            IF OLD.retired_at IS NOT NULL AND NEW.retired_at IS NULL THEN
                RAISE EXCEPTION 'a retired catalogue entry stays retired' USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER trg_catalogue_tests_guard BEFORE UPDATE ON catalogue_tests "
               "FOR EACH ROW EXECUTE FUNCTION catalogue_tests_guard()")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute("DROP TRIGGER IF EXISTS trg_catalogue_tests_guard ON catalogue_tests")
    op.execute("DROP FUNCTION IF EXISTS catalogue_tests_guard()")
    op.drop_column("pincode_centroids", "withdrawn_at")
