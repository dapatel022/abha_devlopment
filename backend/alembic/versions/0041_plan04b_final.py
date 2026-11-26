"""Plan 04B, final check (NEW-E): a report's test rows are written only in the transaction that wrote the report.

The "covering" guard of 0040 (a not-performed mark is cleared only by a report of that test) trusts
``order_report_tests`` rows; without this, the service role could add a row to an OLD report and then clear a mark
with it. A report's ``created_at`` is ``now()`` — the start of the transaction that wrote it — so a row whose report has
another ``created_at`` comes from a later transaction and is refused — for the SERVICE role (the table owner is the
trusted maintenance role, as elsewhere).

Revision ID: 0041_plan04b_final
Revises: 0040_plan04b_verify
"""
from alembic import op

revision = "0041_plan04b_final"
down_revision = "0040_plan04b_verify"
branch_labels = None
depends_on = None

SAME_TX = """
    CREATE FUNCTION order_report_tests_same_transaction() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        -- The table owner (migrations, repairs, test setup) may; it can drop the trigger anyway. The service role may not.
        IF current_user = (SELECT tableowner FROM pg_tables WHERE schemaname = 'public'
                           AND tablename = 'order_report_tests') THEN
            RETURN NEW;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM order_reports r WHERE r.id = NEW.report_id AND r.created_at = now()) THEN
            RAISE EXCEPTION 'a report''s tests are written only in the same transaction as the report'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""


def upgrade() -> None:
    op.execute(SAME_TX)
    op.execute("CREATE TRIGGER trg_order_report_tests_same_transaction BEFORE INSERT ON order_report_tests "
               "FOR EACH ROW EXECUTE FUNCTION order_report_tests_same_transaction()")


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_order_report_tests_same_transaction ON order_report_tests")
    op.execute("DROP FUNCTION order_report_tests_same_transaction()")
