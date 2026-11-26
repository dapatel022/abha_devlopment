"""Plan 04B review round 2: owner rulings D-1..D-7 and N-2, and the database rules for legal changes only.

- D-3 a report can be WITHDRAWN (entered in error): reason, note, who; its tests go back to pending.
- D-5 a new terminal outcome CLOSED_NOT_PERFORMED; withdrawal moves REPORT_READY/COMPLETED back (the transition table,
  re-created here from a frozen copy, as 0033 did).
- D-4 a not-performed mark can be CLEARED by a later report of that test (set once, by that report).
- N-2 the tests a cumulative report repeated are recorded (``order_report_repeats``).
- D-1 / data N-12 every text an escalation sent, or failed to send, is recorded per recipient
  (``critical_alert_contacts``); D-2 whether the sender's or clinic's software was told at raise (``webhook_notified``).
- D-7 when the clinic last reviewed the results (``orders.results_reviewed_seq``).
- Security N-4 ABHA answers ordered by when they were recorded under the order lock (``seq``, ``clock_timestamp()``).
- Security N-2 the dashboard session that asked for a download link (re-checked at download).
- Security N-5 / data N-5 triggers: acknowledgement and escalation facts written once; a report test stops being
  current only when its report is superseded by its own correction or withdrawn; no self- or cross-order supersede; a
  test is never both reported and not performed.

★ DOWNGRADE: enum values stay (ruling R4B-21); everything else added here is removed.

Revision ID: 0038_plan04b_round2
Revises: 0037_plan04b_round1
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0038_plan04b_round2"
down_revision = "0037_plan04b_round1"
branch_labels = None
depends_on = None

NEW_VALUES = {
    "order_status": ("CLOSED_NOT_PERFORMED",),
    "order_event_kind": ("REPORT_WITHDRAWN", "NOT_PERFORMED_CLEARED", "SAMPLE_RECOLLECTED"),
    "order_attention": ("REPORT_WITHDRAWN",),
    "message_template": ("RESULT_WITHDRAWN", "RESULT_NOT_PERFORMED", "CRITICAL_RESULT_DOCTOR_REMINDER",
                         "CRITICAL_UNREACHED_LAB"),
}
withdrawal_reason = postgresql.ENUM("WRONG_PATIENT", "WRONG_ORDER", "WRONG_FILE", "DUPLICATE", "OTHER",
                                    name="report_withdrawal_reason", create_type=False)
contact_kind = postgresql.ENUM("DOCTOR", "DOCTOR_REMINDER", "ADMIN", "CLINIC_CONTACT", "LAB",
                               name="critical_contact_kind", create_type=False)
contact_outcome = postgresql.ENUM("QUEUED", "FAILED", name="critical_contact_outcome", create_type=False)

#: FROZEN copy of ``app.orders.states.trigger_sql()`` at this revision (tests/test_order_states.py compares them).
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
#: 0033's version, restored by the downgrade.
OLD_LAB_CASE = (
    "CASE OLD.status::text "
    "WHEN 'AWAITING_PATIENT_CHOICE' THEN NEW.status::text IN ('CANCELLED', 'EXPIRED', 'SENT') "
    "WHEN 'AWAITING_PATIENT_CONFIRMATION' THEN NEW.status::text IN ('AWAITING_PATIENT_CHOICE', 'CANCELLED', "
    "'EXPIRED', 'SENT') "
    "WHEN 'SENT' THEN NEW.status::text IN ('ACCEPTED', 'AWAITING_PATIENT_CHOICE', 'CANCELLED', 'DECLINED') "
    "WHEN 'ACCEPTED' THEN NEW.status::text IN ('AWAITING_PATIENT_CHOICE', 'CANCELLED', 'SAMPLE_COLLECTED') "
    "WHEN 'DECLINED' THEN NEW.status::text IN ('AWAITING_PATIENT_CHOICE') "
    "WHEN 'SAMPLE_COLLECTED' THEN NEW.status::text IN ('ACCEPTED', 'IN_TESTING', 'REPORT_READY') "
    "WHEN 'IN_TESTING' THEN NEW.status::text IN ('ACCEPTED', 'REPORT_READY') "
    "WHEN 'REPORT_READY' THEN NEW.status::text IN ('COMPLETED') "
    "WHEN 'COMPLETED' THEN false WHEN 'CANCELLED' THEN false WHEN 'EXPIRED' THEN false ELSE false END"
)


def _status_guard(case: str) -> str:
    return f"""
        CREATE OR REPLACE FUNCTION orders_status_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.order_kind IS DISTINCT FROM OLD.order_kind THEN
                RAISE EXCEPTION 'an order never changes kind' USING ERRCODE = 'check_violation';
            END IF;
            IF NOT COALESCE(CASE NEW.order_kind::text WHEN 'LAB' THEN {case} ELSE false END, false) THEN
                RAISE EXCEPTION 'order status % cannot become %', OLD.status, NEW.status
                    USING ERRCODE = 'check_violation';
            END IF;
            NEW.status_changed_at := now();
            RETURN NEW;
        END $$"""


ONE_WAY = """
    CREATE OR REPLACE FUNCTION results_one_way_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE ok boolean;
    BEGIN
        IF TG_TABLE_NAME = 'order_report_tests' THEN
            IF NEW.current AND NOT OLD.current THEN
                RAISE EXCEPTION 'a report test may change only from true to false' USING ERRCODE = 'check_violation';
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
                RAISE EXCEPTION 'a superseded report cannot be undone' USING ERRCODE = 'check_violation';
            END IF;
            IF OLD.withdrawn_at IS NOT NULL AND (NEW.withdrawn_at IS DISTINCT FROM OLD.withdrawn_at
                    OR NEW.withdrawal_reason IS DISTINCT FROM OLD.withdrawal_reason
                    OR NEW.withdrawal_note IS DISTINCT FROM OLD.withdrawal_note
                    OR NEW.withdrawn_by IS DISTINCT FROM OLD.withdrawn_by
                    OR NEW.withdrawn_by_actor_type IS DISTINCT FROM OLD.withdrawn_by_actor_type) THEN
                RAISE EXCEPTION 'a withdrawal cannot be undone or rewritten' USING ERRCODE = 'check_violation';
            END IF;
            IF NEW.superseded_by_report_id IS DISTINCT FROM OLD.superseded_by_report_id
                    AND NEW.superseded_by_report_id IS NOT NULL AND NOT EXISTS (
                        SELECT 1 FROM order_reports c WHERE c.id = NEW.superseded_by_report_id
                          AND c.order_id = OLD.order_id AND c.corrects_report_id = OLD.id AND c.id <> OLD.id) THEN
                RAISE EXCEPTION 'a report is superseded only by its own correction' USING ERRCODE = 'check_violation';
            END IF;
            IF NEW.withdrawn_at IS NOT NULL AND NEW.superseded_at IS NOT NULL THEN
                RAISE EXCEPTION 'a report is either superseded or withdrawn, never both'
                    USING ERRCODE = 'check_violation';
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
        END IF;
        RETURN NEW;
    END $$"""

OLD_ONE_WAY = """
    CREATE OR REPLACE FUNCTION results_one_way_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_TABLE_NAME = 'order_report_tests' THEN
            IF NEW.current AND NOT OLD.current THEN
                RAISE EXCEPTION 'a report test may change only from true to false' USING ERRCODE = 'check_violation';
            END IF;
        ELSIF TG_TABLE_NAME = 'order_reports' THEN
            IF OLD.superseded_at IS NOT NULL AND (NEW.superseded_at IS DISTINCT FROM OLD.superseded_at
                    OR NEW.superseded_by_report_id IS DISTINCT FROM OLD.superseded_by_report_id) THEN
                RAISE EXCEPTION 'a superseded report cannot be undone' USING ERRCODE = 'check_violation';
            END IF;
        ELSIF TG_TABLE_NAME = 'critical_alerts' THEN
            IF (OLD.acknowledged_at IS NOT NULL AND NEW.acknowledged_at IS DISTINCT FROM OLD.acknowledged_at)
                    OR (OLD.escalated_at IS NOT NULL AND NEW.escalated_at IS DISTINCT FROM OLD.escalated_at) THEN
                RAISE EXCEPTION 'an acknowledgement or escalation cannot be undone'
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        RETURN NEW;
    END $$"""

NOT_BOTH = """
    CREATE FUNCTION results_reported_or_not_performed() RETURNS trigger LANGUAGE plpgsql AS $$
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
                RETURN NEW;
            END IF;
            IF EXISTS (SELECT 1 FROM order_report_tests t WHERE t.order_id = NEW.order_id AND t.test_id = NEW.test_id
                       AND t.current) THEN
                RAISE EXCEPTION 'a test cannot be both reported and not performed' USING ERRCODE = 'check_violation';
            END IF;
        ELSIF NEW.current AND EXISTS (SELECT 1 FROM order_tests_not_performed n WHERE n.order_id = NEW.order_id
                                      AND n.test_id = NEW.test_id AND n.cleared_at IS NULL) THEN
            RAISE EXCEPTION 'a test cannot be both reported and not performed (clear the mark first)'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""


def upgrade() -> None:
    bind = op.get_bind()
    for type_name, values in NEW_VALUES.items():
        for value in values:
            op.execute(f"ALTER TYPE {type_name} ADD VALUE IF NOT EXISTS '{value}'")
    for enum in (withdrawal_reason, contact_kind, contact_outcome):
        enum.create(bind, checkfirst=True)

    op.execute(_status_guard(LAB_CASE))

    # ---- D-3 withdrawal
    for column in (sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
                   sa.Column("withdrawal_reason", withdrawal_reason, nullable=True),
                   sa.Column("withdrawal_note", sa.String(500), nullable=True),
                   sa.Column("withdrawn_by_actor_type", sa.String(16), nullable=True),
                   sa.Column("withdrawn_by", sa.String(128), nullable=True)):
        op.add_column("order_reports", column)
    op.create_check_constraint("ck_order_reports_withdrawal", "order_reports",
                               "(withdrawn_at IS NULL) = (withdrawal_reason IS NULL) AND (withdrawn_at IS NULL) = "
                               "(withdrawn_by IS NULL) AND (withdrawn_at IS NULL OR superseded_at IS NULL)")
    op.execute("GRANT UPDATE (withdrawn_at, withdrawal_reason, withdrawal_note, withdrawn_by_actor_type, "
               "withdrawn_by) ON order_reports TO network_app")

    # ---- N-2 repeats of a cumulative report
    op.create_table(
        "order_report_repeats",
        sa.Column("report_id", UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", UUID(as_uuid=True), nullable=False),
        sa.Column("test_id", UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("report_id", "test_id", name="pk_order_report_repeats"),
        sa.ForeignKeyConstraint(["report_id", "order_id"], ["order_reports.id", "order_reports.order_id"],
                                name="fk_order_report_repeats_report_order", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["order_id", "test_id"], ["order_items.order_id", "order_items.test_id"],
                                name="fk_order_report_repeats_item", ondelete="RESTRICT"),
    )
    op.execute("CREATE TRIGGER trg_order_report_repeats_append_only BEFORE UPDATE OR DELETE ON order_report_repeats "
               "FOR EACH ROW EXECUTE FUNCTION append_only_guard()")
    op.execute("REVOKE ALL ON order_report_repeats FROM network_app")
    op.execute("GRANT SELECT, INSERT ON order_report_repeats TO network_app")

    # ---- D-4 a not-performed mark cleared by a later report
    op.add_column("order_tests_not_performed", sa.Column("cleared_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("order_tests_not_performed", sa.Column(
        "cleared_by_report_id", UUID(as_uuid=True), sa.ForeignKey("order_reports.id", ondelete="RESTRICT",
                                                                  name="fk_order_tests_not_performed_cleared_by"),
        nullable=True))
    op.drop_constraint("uq_order_tests_not_performed", "order_tests_not_performed")
    op.create_index("uq_order_tests_not_performed_active", "order_tests_not_performed", ["order_id", "test_id"],
                    unique=True, postgresql_where=sa.text("cleared_at IS NULL"))
    op.execute("DROP TRIGGER trg_order_tests_not_performed_append_only ON order_tests_not_performed")
    op.execute("CREATE TRIGGER trg_order_tests_not_performed_no_delete BEFORE DELETE ON order_tests_not_performed "
               "FOR EACH ROW EXECUTE FUNCTION append_only_guard()")
    op.execute("GRANT UPDATE (cleared_at, cleared_by_report_id) ON order_tests_not_performed TO network_app")
    op.execute(NOT_BOTH)
    op.execute("CREATE TRIGGER trg_order_tests_not_performed_guard BEFORE INSERT OR UPDATE ON "
               "order_tests_not_performed FOR EACH ROW EXECUTE FUNCTION results_reported_or_not_performed()")
    op.execute("CREATE TRIGGER trg_order_report_tests_not_both BEFORE INSERT OR UPDATE OF current ON "
               "order_report_tests FOR EACH ROW EXECUTE FUNCTION results_reported_or_not_performed()")

    # ---- D-1 / D-2 / data N-12 escalation contacts
    op.add_column("critical_alerts", sa.Column("webhook_notified", sa.Boolean(), nullable=False,
                                               server_default=sa.text("false")))
    op.create_table(
        "critical_alert_contacts",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("alert_id", UUID(as_uuid=True), sa.ForeignKey("critical_alerts.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("kind", contact_kind, nullable=False),
        sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("outcome", contact_outcome, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_critical_alert_contacts_alert", "critical_alert_contacts", ["alert_id"])
    op.execute("CREATE TRIGGER trg_critical_alert_contacts_append_only BEFORE UPDATE OR DELETE ON "
               "critical_alert_contacts FOR EACH ROW EXECUTE FUNCTION append_only_guard()")
    op.execute("REVOKE ALL ON critical_alert_contacts FROM network_app")
    op.execute("GRANT SELECT, INSERT ON critical_alert_contacts TO network_app")

    # ---- D-7 the clinic's review of the results
    op.add_column("orders", sa.Column("results_reviewed_seq", sa.Integer(), nullable=True))

    # ---- security N-4 ABHA answers in the order they were recorded under the order lock
    op.add_column("abha_agreements", sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False))
    op.alter_column("abha_agreements", "recorded_at", server_default=sa.text("clock_timestamp()"))
    op.create_index("ix_abha_agreements_order_seq", "abha_agreements", ["order_id", "seq"])

    # ---- security N-2 the session that asked for a download link
    op.add_column("file_links", sa.Column("issued_session_id", UUID(as_uuid=True),
                                          sa.ForeignKey("user_sessions.id", ondelete="RESTRICT"), nullable=True))

    # ---- security N-5 / data N-5 legal changes only
    op.execute(ONE_WAY)


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute(OLD_ONE_WAY)
    op.drop_column("file_links", "issued_session_id")
    op.drop_index("ix_abha_agreements_order_seq", "abha_agreements")
    op.alter_column("abha_agreements", "recorded_at", server_default=sa.text("now()"))
    op.drop_column("abha_agreements", "seq")
    op.drop_column("orders", "results_reviewed_seq")
    op.drop_table("critical_alert_contacts")
    op.drop_column("critical_alerts", "webhook_notified")
    op.execute("DROP TRIGGER trg_order_report_tests_not_both ON order_report_tests")
    op.execute("DROP TRIGGER trg_order_tests_not_performed_guard ON order_tests_not_performed")
    op.execute("DROP FUNCTION results_reported_or_not_performed()")
    op.execute("DROP TRIGGER trg_order_tests_not_performed_no_delete ON order_tests_not_performed")
    # Back to 0037's shape: cleared marks cannot be represented there; they are dropped (local/test only).
    op.execute("ALTER TABLE order_tests_not_performed DISABLE TRIGGER USER")
    op.execute("DELETE FROM order_tests_not_performed WHERE cleared_at IS NOT NULL")
    op.execute("ALTER TABLE order_tests_not_performed ENABLE TRIGGER USER")
    op.drop_index("uq_order_tests_not_performed_active", "order_tests_not_performed")
    op.create_unique_constraint("uq_order_tests_not_performed", "order_tests_not_performed", ["order_id", "test_id"])
    op.drop_column("order_tests_not_performed", "cleared_by_report_id")
    op.drop_column("order_tests_not_performed", "cleared_at")
    op.execute("CREATE TRIGGER trg_order_tests_not_performed_append_only BEFORE UPDATE OR DELETE ON "
               "order_tests_not_performed FOR EACH ROW EXECUTE FUNCTION append_only_guard()")
    op.execute("REVOKE UPDATE ON order_tests_not_performed FROM network_app")
    op.drop_table("order_report_repeats")
    op.drop_constraint("ck_order_reports_withdrawal", "order_reports")
    for column in ("withdrawn_by", "withdrawn_by_actor_type", "withdrawal_note", "withdrawal_reason", "withdrawn_at"):
        op.drop_column("order_reports", column)
    op.execute(_status_guard(OLD_LAB_CASE))
    for enum in (contact_outcome, contact_kind, withdrawal_reason):
        enum.drop(op.get_bind(), checkfirst=True)
