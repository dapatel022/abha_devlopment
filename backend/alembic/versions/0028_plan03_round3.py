"""Plan 03 review round 3.

catalogue_tests.created_at decides whether panel items may be added (0027). Round 3 found the service role could
re-stamp it (UPDATE … SET created_at = now()) and then grow an existing panel. Now the database sets created_at itself
on INSERT (any value sent is replaced by now()) and refuses changing it afterwards.

Revision ID: 0028_plan03_round3
Revises: 0027_plan03_round2
"""
from alembic import op

revision = "0028_plan03_round3"
down_revision = "0027_plan03_round2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION catalogue_tests_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.code IS DISTINCT FROM OLD.code THEN
                RAISE EXCEPTION 'catalogue codes are never changed' USING ERRCODE = 'check_violation';
            END IF;
            IF NEW.is_panel IS DISTINCT FROM OLD.is_panel THEN
                RAISE EXCEPTION 'a test never becomes a panel or back' USING ERRCODE = 'check_violation';
            END IF;
            IF NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'created_at is set once, by the database' USING ERRCODE = 'check_violation';
            END IF;
            IF OLD.retired_at IS NOT NULL AND (NEW.retired_at IS DISTINCT FROM OLD.retired_at
                                               OR NEW.retired_by IS DISTINCT FROM OLD.retired_by) THEN
                RAISE EXCEPTION 'a retired catalogue entry stays retired, as recorded' USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("""
        CREATE FUNCTION catalogue_tests_stamp() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.created_at := now();
            RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER trg_catalogue_tests_stamp BEFORE INSERT ON catalogue_tests "
               "FOR EACH ROW EXECUTE FUNCTION catalogue_tests_stamp()")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute("DROP TRIGGER IF EXISTS trg_catalogue_tests_stamp ON catalogue_tests")
    op.execute("DROP FUNCTION IF EXISTS catalogue_tests_stamp()")
