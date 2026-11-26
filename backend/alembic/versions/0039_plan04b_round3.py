"""Plan 04B review round 3: transitions keyed by action, the withdrawal chain, read-time marks, merged texts, the
remaining legal-change triggers.

- data C-2: the backward moves (results → testing) are refused by the status trigger unless the transaction-local
  setting ``order_network.transition_via`` is 'WITHDRAWAL' (set by ``orders.service.transition(via=...)``).
- data m-5: ``ck_orders_sent_has_lab`` covers every at-lab state (incl. CLOSED_NOT_PERFORMED).
- E-3: a superseded report may be withdrawn (the whole chain, WRONG_PATIENT / WRONG_ORDER); a superseded report becomes
  current again only when the correction that superseded it is withdrawn (WRONG_FILE / DUPLICATE), and its tests become
  current again only then.
- E-6 attention LATE_RESULT; E-5 message RESULT_UPDATED and the order's merged-text columns.
- E-8 a "not performed" mark belongs to the lab's send: one open mark per (order, send, test).
- security M-2: unreached/failure facts only move forward while the alert is open; the withdrawal columns only in the
  same update that withdraws; who withdrew is required; a mark is cleared only by a report of the same order.
- security M-3: the ABHA answer's ``seq`` and ``recorded_at`` are assigned by a trigger, whatever the caller sent.

Revision ID: 0039_plan04b_round3
Revises: 0038_plan04b_round2
"""
import sqlalchemy as sa
import sqlalchemy.dialects.postgresql

from alembic import op

revision = "0039_plan04b_round3"
down_revision = "0038_plan04b_round2"
branch_labels = None
depends_on = None

NEW_VALUES = {"order_attention": ("LATE_RESULT",), "message_template": ("RESULT_UPDATED",)}

#: FROZEN copy of 0038's LAB_CASE (the from/to table is unchanged; the backward pairs gain the "via" check below).
LAB_CASE = (
    "CASE OLD.status::text "
    "WHEN 'AWAITING_PATIENT_CHOICE' THEN NEW.status::text IN ('CANCELLED', 'EXPIRED', 'SENT') "
    "WHEN 'AWAITING_PATIENT_CONFIRMATION' THEN NEW.status::text IN ('AWAITING_PATIENT_CHOICE', 'CANCELLED', "
    "'EXPIRED', 'SENT') "
    "WHEN 'SENT' THEN NEW.status::text IN ('ACCEPTED', 'AWAITING_PATIENT_CHOICE', 'CANCELLED', 'DECLINED') "
    "WHEN 'ACCEPTED' THEN NEW.status::text IN ('AWAITING_PATIENT_CHOICE', 'CANCELLED', 'SAMPLE_COLLECTED') "
    "WHEN 'DECLINED' THEN NEW.status::text IN ('AWAITING_PATIENT_CHOICE') "
    "WHEN 'SAMPLE_COLLECTED' THEN NEW.status::text IN ('ACCEPTED', 'CLOSED_NOT_PERFORMED', 'IN_TESTING', "
    "'REPORT_READY') "
    "WHEN 'IN_TESTING' THEN NEW.status::text IN ('ACCEPTED', 'CLOSED_NOT_PERFORMED', 'REPORT_READY') "
    "WHEN 'REPORT_READY' THEN NEW.status::text IN ('COMPLETED', 'IN_TESTING') "
    "WHEN 'COMPLETED' THEN NEW.status::text IN ('IN_TESTING', 'REPORT_READY') "
    "WHEN 'CANCELLED' THEN false WHEN 'EXPIRED' THEN false WHEN 'CLOSED_NOT_PERFORMED' THEN false ELSE false END"
)
BACKWARD = ("(OLD.status::text, NEW.status::text) IN (('REPORT_READY', 'IN_TESTING'), ('COMPLETED', 'IN_TESTING'), "
            "('COMPLETED', 'REPORT_READY'))")
AT_LAB = ("'SENT', 'ACCEPTED', 'SAMPLE_COLLECTED', 'IN_TESTING', 'REPORT_READY', 'COMPLETED', "
          "'CLOSED_NOT_PERFORMED'")
OLD_AT_LAB = "'SENT', 'ACCEPTED', 'SAMPLE_COLLECTED', 'IN_TESTING', 'REPORT_READY', 'COMPLETED'"


def _status_guard(with_via: bool) -> str:
    via = (f"""
            IF {BACKWARD} AND COALESCE(current_setting('order_network.transition_via', true), '') <> 'WITHDRAWAL' THEN
                RAISE EXCEPTION 'order status % may become % only through a withdrawal', OLD.status, NEW.status
                    USING ERRCODE = 'check_violation';
            END IF;""" if with_via else "")
    return f"""
        CREATE OR REPLACE FUNCTION orders_status_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.order_kind IS DISTINCT FROM OLD.order_kind THEN
                RAISE EXCEPTION 'an order never changes kind' USING ERRCODE = 'check_violation';
            END IF;
            IF NOT COALESCE(CASE NEW.order_kind::text WHEN 'LAB' THEN {LAB_CASE} ELSE false END, false) THEN
                RAISE EXCEPTION 'order status % cannot become %', OLD.status, NEW.status
                    USING ERRCODE = 'check_violation';
            END IF;{via}
            NEW.status_changed_at := now();
            RETURN NEW;
        END $$"""


ONE_WAY = """
    CREATE OR REPLACE FUNCTION results_one_way_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE ok boolean;
    BEGIN
        IF TG_TABLE_NAME = 'order_report_tests' THEN
            IF NEW.current AND NOT OLD.current THEN
                -- Round 3 (E-3): only when its report is current again (the correction above it was withdrawn).
                SELECT (r.superseded_at IS NULL AND r.withdrawn_at IS NULL) INTO ok FROM order_reports r
                 WHERE r.id = OLD.report_id;
                IF NOT COALESCE(ok, false) THEN
                    RAISE EXCEPTION 'a report test may change only from true to false'
                        USING ERRCODE = 'check_violation';
                END IF;
            END IF;
            IF OLD.current AND NOT NEW.current THEN
                SELECT (r.withdrawn_at IS NOT NULL OR (r.superseded_by_report_id IS NOT NULL AND EXISTS (
                            SELECT 1 FROM order_reports c WHERE c.id = r.superseded_by_report_id
                              AND c.order_id = r.order_id AND c.corrects_report_id = r.id AND c.id <> r.id)))
                  INTO ok FROM order_reports r WHERE r.id = OLD.report_id;
                IF NOT COALESCE(ok, false) THEN
                    RAISE EXCEPTION 'a report test stops being current only when its report is superseded or withdrawn'
                        USING ERRCODE = 'check_violation';
                END IF;
            END IF;
        ELSIF TG_TABLE_NAME = 'order_reports' THEN
            IF OLD.superseded_at IS NOT NULL AND (NEW.superseded_at IS DISTINCT FROM OLD.superseded_at
                    OR NEW.superseded_by_report_id IS DISTINCT FROM OLD.superseded_by_report_id) THEN
                -- Round 3 (E-3): back to current only when the correction that superseded it is withdrawn.
                IF NOT (NEW.superseded_at IS NULL AND NEW.superseded_by_report_id IS NULL AND EXISTS (
                        SELECT 1 FROM order_reports c WHERE c.id = OLD.superseded_by_report_id
                          AND c.withdrawn_at IS NOT NULL)) THEN
                    RAISE EXCEPTION 'a superseded report cannot be undone' USING ERRCODE = 'check_violation';
                END IF;
            END IF;
            IF OLD.withdrawn_at IS NOT NULL AND (NEW.withdrawn_at IS DISTINCT FROM OLD.withdrawn_at
                    OR NEW.withdrawal_reason IS DISTINCT FROM OLD.withdrawal_reason
                    OR NEW.withdrawal_note IS DISTINCT FROM OLD.withdrawal_note
                    OR NEW.withdrawn_by IS DISTINCT FROM OLD.withdrawn_by
                    OR NEW.withdrawn_by_actor_type IS DISTINCT FROM OLD.withdrawn_by_actor_type) THEN
                RAISE EXCEPTION 'a withdrawal cannot be undone or rewritten' USING ERRCODE = 'check_violation';
            END IF;
            IF OLD.withdrawn_at IS NULL AND NEW.withdrawn_at IS NULL AND (
                    NEW.withdrawal_reason IS NOT NULL OR NEW.withdrawal_note IS NOT NULL OR NEW.withdrawn_by IS NOT NULL
                    OR NEW.withdrawn_by_actor_type IS NOT NULL) THEN
                RAISE EXCEPTION 'withdrawal details are written only by the withdrawal itself'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF NEW.superseded_by_report_id IS DISTINCT FROM OLD.superseded_by_report_id
                    AND NEW.superseded_by_report_id IS NOT NULL AND NOT EXISTS (
                        SELECT 1 FROM order_reports c WHERE c.id = NEW.superseded_by_report_id
                          AND c.order_id = OLD.order_id AND c.corrects_report_id = OLD.id AND c.id <> OLD.id) THEN
                RAISE EXCEPTION 'a report is superseded only by its own correction' USING ERRCODE = 'check_violation';
            END IF;
        ELSIF TG_TABLE_NAME = 'critical_alerts' THEN
            IF (OLD.acknowledged_at IS NOT NULL AND NEW.acknowledged_at IS DISTINCT FROM OLD.acknowledged_at)
                    OR (OLD.escalated_at IS NOT NULL AND NEW.escalated_at IS DISTINCT FROM OLD.escalated_at) THEN
                RAISE EXCEPTION 'an acknowledgement or escalation cannot be undone' USING ERRCODE = 'check_violation';
            END IF;
            IF (NEW.acknowledged_by IS DISTINCT FROM OLD.acknowledged_by
                    OR NEW.acknowledged_role IS DISTINCT FROM OLD.acknowledged_role
                    OR NEW.acknowledged_by_actor_type IS DISTINCT FROM OLD.acknowledged_by_actor_type)
                    AND NOT (OLD.acknowledged_at IS NULL AND NEW.acknowledged_at IS NOT NULL) THEN
                RAISE EXCEPTION 'who acknowledged a critical result cannot be rewritten'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF (NEW.admins_texted IS DISTINCT FROM OLD.admins_texted
                    OR NEW.escalated_to IS DISTINCT FROM OLD.escalated_to
                    OR NEW.clinic_contact_texted IS DISTINCT FROM OLD.clinic_contact_texted)
                    AND NOT (OLD.escalated_at IS NULL AND NEW.escalated_at IS NOT NULL) THEN
                RAISE EXCEPTION 'whom an escalation reached cannot be rewritten' USING ERRCODE = 'check_violation';
            END IF;
            -- Round 3 (security M-2): "reached nobody" and the failure counter only move forward, while open.
            IF NEW.unreached_at IS DISTINCT FROM OLD.unreached_at AND (NEW.unreached_at IS NULL
                    OR (OLD.unreached_at IS NOT NULL AND NEW.unreached_at < OLD.unreached_at)
                    OR OLD.acknowledged_at IS NOT NULL OR OLD.escalated_at IS NOT NULL) THEN
                RAISE EXCEPTION 'unreached_at only moves forward while the alert is open'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF (NEW.escalation_failures < OLD.escalation_failures
                    OR (NEW.escalation_failed_at IS DISTINCT FROM OLD.escalation_failed_at
                        AND (NEW.escalation_failed_at IS NULL
                             OR (OLD.escalation_failed_at IS NOT NULL
                                 AND NEW.escalation_failed_at < OLD.escalation_failed_at)))) THEN
                RAISE EXCEPTION 'the escalation failure count only grows' USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        RETURN NEW;
    END $$"""

NOT_BOTH = """
    CREATE OR REPLACE FUNCTION results_reported_or_not_performed() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_TABLE_NAME = 'order_tests_not_performed' THEN
            IF TG_OP = 'UPDATE' THEN
                IF NEW.order_id IS DISTINCT FROM OLD.order_id OR NEW.test_id IS DISTINCT FROM OLD.test_id
                        OR NEW.send_id IS DISTINCT FROM OLD.send_id OR NEW.lab_member_id IS DISTINCT FROM OLD.lab_member_id
                        OR NEW.reason IS DISTINCT FROM OLD.reason OR NEW.note IS DISTINCT FROM OLD.note
                        OR NEW.recorded_by IS DISTINCT FROM OLD.recorded_by
                        OR NEW.recorded_by_actor_type IS DISTINCT FROM OLD.recorded_by_actor_type
                        OR NEW.created_at IS DISTINCT FROM OLD.created_at
                        OR OLD.cleared_at IS NOT NULL
                        OR NEW.cleared_at IS NULL OR NEW.cleared_by_report_id IS NULL THEN
                    RAISE EXCEPTION 'a not-performed mark can only be cleared, once, by a report of that test'
                        USING ERRCODE = 'check_violation';
                END IF;
                IF NOT EXISTS (SELECT 1 FROM order_reports r WHERE r.id = NEW.cleared_by_report_id
                               AND r.order_id = NEW.order_id AND r.withdrawn_at IS NULL) THEN
                    RAISE EXCEPTION 'a not-performed mark is cleared only by a report of the same order'
                        USING ERRCODE = 'check_violation';
                END IF;
                RETURN NEW;
            END IF;
            IF EXISTS (SELECT 1 FROM order_report_tests t WHERE t.order_id = NEW.order_id AND t.test_id = NEW.test_id
                       AND t.current) THEN
                RAISE EXCEPTION 'a test cannot be both reported and not performed' USING ERRCODE = 'check_violation';
            END IF;
        ELSIF NEW.current AND EXISTS (
                SELECT 1 FROM order_tests_not_performed n JOIN order_reports r ON r.id = NEW.report_id
                 WHERE n.order_id = NEW.order_id AND n.test_id = NEW.test_id AND n.cleared_at IS NULL
                   AND n.send_id = r.send_id) THEN
            RAISE EXCEPTION 'a test cannot be both reported and not performed (clear the mark first)'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""

ABHA_SEQ = """
    CREATE FUNCTION abha_agreements_assign() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = public, pg_temp AS $$
    BEGIN
        NEW.seq := nextval(pg_get_serial_sequence('abha_agreements', 'seq'));
        NEW.recorded_at := clock_timestamp();
        RETURN NEW;
    END $$"""


def upgrade() -> None:
    for type_name, values in NEW_VALUES.items():
        for value in values:
            op.execute(f"ALTER TYPE {type_name} ADD VALUE IF NOT EXISTS '{value}'")
    op.execute(_status_guard(with_via=True))
    op.drop_constraint("ck_orders_sent_has_lab", "orders")
    op.create_check_constraint("ck_orders_sent_has_lab", "orders",
                               f"status NOT IN ({AT_LAB}) OR (lab_member_id IS NOT NULL AND chosen_by IS NOT NULL "
                               "AND current_send_id IS NOT NULL)")
    # E-3: a superseded report may be withdrawn with its chain; who withdrew (both columns) is required.
    op.drop_constraint("ck_order_reports_withdrawal", "order_reports")
    op.create_check_constraint("ck_order_reports_withdrawal", "order_reports",
                               "(withdrawn_at IS NULL) = (withdrawal_reason IS NULL) AND (withdrawn_at IS NULL) = "
                               "(withdrawn_by IS NULL) AND (withdrawn_at IS NULL) = (withdrawn_by_actor_type IS NULL)")
    op.execute(ONE_WAY)
    # E-8: one open mark per (order, SEND, test).
    op.drop_index("uq_order_tests_not_performed_active", "order_tests_not_performed")
    op.create_index("uq_order_tests_not_performed_active", "order_tests_not_performed",
                    ["order_id", "send_id", "test_id"], unique=True, postgresql_where=sa.text("cleared_at IS NULL"))
    op.execute(NOT_BOTH)
    # E-4: which report a repeated test was checked against (the read-time mark compares it with the current holder).
    op.add_column("order_report_repeats", sa.Column(
        "matched_report_id", sa.dialects.postgresql.UUID(as_uuid=True),
        sa.ForeignKey("order_reports.id", ondelete="RESTRICT", name="fk_order_report_repeats_matched"),
        nullable=True))
    # E-5: merged result texts.
    op.add_column("orders", sa.Column("result_texted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("orders", sa.Column("result_text_due_at", sa.DateTime(timezone=True), nullable=True))
    # security M-3
    op.execute(ABHA_SEQ)
    op.execute("CREATE TRIGGER trg_abha_agreements_assign BEFORE INSERT ON abha_agreements FOR EACH ROW "
               "EXECUTE FUNCTION abha_agreements_assign()")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute("DROP TRIGGER trg_abha_agreements_assign ON abha_agreements")
    op.execute("DROP FUNCTION abha_agreements_assign()")
    op.drop_column("order_report_repeats", "matched_report_id")
    op.drop_column("orders", "result_text_due_at")
    op.drop_column("orders", "result_texted_at")
    op.drop_index("uq_order_tests_not_performed_active", "order_tests_not_performed")
    op.execute("ALTER TABLE order_tests_not_performed DISABLE TRIGGER USER")
    op.execute("DELETE FROM order_tests_not_performed n WHERE n.cleared_at IS NULL AND EXISTS (SELECT 1 FROM "
               "order_tests_not_performed m WHERE m.order_id = n.order_id AND m.test_id = n.test_id AND "
               "m.cleared_at IS NULL AND m.created_at > n.created_at)")
    op.execute("ALTER TABLE order_tests_not_performed ENABLE TRIGGER USER")
    op.create_index("uq_order_tests_not_performed_active", "order_tests_not_performed", ["order_id", "test_id"],
                    unique=True, postgresql_where=sa.text("cleared_at IS NULL"))
    # 0038's functions are restored by re-running its definitions.
    import importlib.util
    import pathlib
    spec = importlib.util.spec_from_file_location(
        "m0038", pathlib.Path(__file__).with_name("0038_plan04b_round2.py"))
    m0038 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m0038)
    op.execute(m0038.NOT_BOTH.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"))
    op.execute(m0038.ONE_WAY)
    op.execute("ALTER TABLE order_reports DISABLE TRIGGER USER")
    op.execute("UPDATE order_reports SET withdrawn_at = NULL, withdrawal_reason = NULL, withdrawal_note = NULL, "
               "withdrawn_by = NULL, withdrawn_by_actor_type = NULL WHERE withdrawn_at IS NOT NULL "
               "AND superseded_at IS NOT NULL")
    op.execute("ALTER TABLE order_reports ENABLE TRIGGER USER")
    op.drop_constraint("ck_order_reports_withdrawal", "order_reports")
    op.create_check_constraint("ck_order_reports_withdrawal", "order_reports",
                               "(withdrawn_at IS NULL) = (withdrawal_reason IS NULL) AND (withdrawn_at IS NULL) = "
                               "(withdrawn_by IS NULL) AND (withdrawn_at IS NULL OR superseded_at IS NULL)")
    op.drop_constraint("ck_orders_sent_has_lab", "orders")
    op.create_check_constraint("ck_orders_sent_has_lab", "orders",
                               f"status NOT IN ({OLD_AT_LAB}) OR (lab_member_id IS NOT NULL AND chosen_by IS NOT NULL "
                               "AND current_send_id IS NOT NULL)")
    op.execute(_status_guard(with_via=False))
