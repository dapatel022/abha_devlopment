"""Plan 04B, verification after round 3.

- B-2: ``uq_order_reports_corrects`` becomes partial on LIVE corrections (``withdrawn_at IS NULL``): after a WRONG_FILE /
  DUPLICATE withdrawal restores a version (ruling E-3), that version can be corrected again (was a 500).
- data N-2: the status trigger no longer trusts the caller's word (the ``order_network.transition_via`` setting of
  0039). Instead a second trigger checks the DATA: an order goes back to IN_TESTING only while no report of it is
  current, and COMPLETED goes back to REPORT_READY only while an ordered test is really pending.
- security M-2 remainder: a not-performed mark is cleared only by a report that COVERS that test (the service writes the
  report's test rows before it clears the mark).

Revision ID: 0040_plan04b_verify
Revises: 0039_plan04b_round3
"""
import importlib.util
import pathlib

import sqlalchemy as sa

from alembic import op

revision = "0040_plan04b_verify"
down_revision = "0039_plan04b_round3"
branch_labels = None
depends_on = None


def _m0039():
    spec = importlib.util.spec_from_file_location("m0039", pathlib.Path(__file__).with_name("0039_plan04b_round3.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


STATE_GUARD = """
    CREATE FUNCTION orders_backward_state_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.status::text = 'IN_TESTING' AND OLD.status::text IN ('REPORT_READY', 'COMPLETED') AND EXISTS (
                SELECT 1 FROM order_report_tests t WHERE t.order_id = NEW.id AND t.current) THEN
            RAISE EXCEPTION 'an order with a current report cannot go back to testing'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.status::text = 'REPORT_READY' AND OLD.status::text = 'COMPLETED' AND NOT EXISTS (
                SELECT 1 FROM order_items i WHERE i.order_id = NEW.id
                   AND NOT EXISTS (SELECT 1 FROM order_report_tests t WHERE t.order_id = NEW.id
                                     AND t.test_id = i.test_id AND t.current)
                   AND NOT EXISTS (SELECT 1 FROM order_tests_not_performed n WHERE n.order_id = NEW.id
                                     AND n.test_id = i.test_id AND n.send_id = NEW.current_send_id
                                     AND n.cleared_at IS NULL)) THEN
            RAISE EXCEPTION 'a completed order goes back to report ready only while a test is pending'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""


def _not_both(m0039, *, covering: bool) -> str:
    old = ("                IF NOT EXISTS (SELECT 1 FROM order_reports r WHERE r.id = NEW.cleared_by_report_id\n"
           "                               AND r.order_id = NEW.order_id AND r.withdrawn_at IS NULL) THEN\n"
           "                    RAISE EXCEPTION 'a not-performed mark is cleared only by a report of the same order'\n"
           "                        USING ERRCODE = 'check_violation';\n"
           "                END IF;\n")
    assert old in m0039.NOT_BOTH
    if not covering:
        return m0039.NOT_BOTH
    new = old + ("                IF NOT EXISTS (SELECT 1 FROM order_report_tests t WHERE t.report_id = "
                 "NEW.cleared_by_report_id\n"
                 "                               AND t.test_id = NEW.test_id) THEN\n"
                 "                    RAISE EXCEPTION 'a not-performed mark is cleared only by a report of that test'\n"
                 "                        USING ERRCODE = 'check_violation';\n"
                 "                END IF;\n")
    return m0039.NOT_BOTH.replace(old, new)


def upgrade() -> None:
    m0039 = _m0039()
    op.drop_index("uq_order_reports_corrects", "order_reports")
    op.create_index("uq_order_reports_corrects", "order_reports", ["corrects_report_id"], unique=True,
                    postgresql_where=sa.text("corrects_report_id IS NOT NULL AND withdrawn_at IS NULL"))
    op.execute(m0039._status_guard(with_via=False))
    op.execute(STATE_GUARD)
    op.execute("CREATE TRIGGER trg_orders_backward_state BEFORE UPDATE OF status ON orders FOR EACH ROW "
               "EXECUTE FUNCTION orders_backward_state_guard()")
    op.execute(_not_both(m0039, covering=True))


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    m0039 = _m0039()
    op.execute(_not_both(m0039, covering=False))
    op.execute("DROP TRIGGER trg_orders_backward_state ON orders")
    op.execute("DROP FUNCTION orders_backward_state_guard()")
    op.execute(m0039._status_guard(with_via=True))
    op.drop_index("uq_order_reports_corrects", "order_reports")
    # Fails loudly if a report has two corrections (one withdrawn): 0039 allowed only one correction per report, ever.
    op.create_index("uq_order_reports_corrects", "order_reports", ["corrects_report_id"], unique=True,
                    postgresql_where=sa.text("corrects_report_id IS NOT NULL"))
