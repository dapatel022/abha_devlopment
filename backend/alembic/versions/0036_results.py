"""Plan 04B: results — report files (encrypted in object storage), reports and corrections, structured values, critical
alerts, the patient's ABHA agreement, download links; patient link purposes; result events, reasons, attention codes and
message templates.

★ ``uq_order_report_tests_current``: one CURRENT report per test — a result that was sent changes only by a correction
  (ruling R4B-5). ``fk_order_report_tests_item``: only a test that is on the order can be reported.
★ The service role deletes nothing here; ``result_values`` and ``abha_agreements`` are never rewritten (trigger + grants).

Revision ID: 0036_results
Revises: 0035_plan04a_round3
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0036_results"
down_revision = "0035_plan04a_round3"
branch_labels = None
depends_on = None


def _enum(name, *values):
    return postgresql.ENUM(*values, name=name, create_type=False)


report_kind = _enum("report_kind", "ORIGINAL", "CORRECTION")
correction_reason = _enum("report_correction_reason", "VALUE_ERROR", "TRANSCRIPTION_ERROR", "WRONG_REFERENCE_RANGE",
                          "RETESTED", "ADDED_INFORMATION", "OTHER")
result_flag = _enum("result_flag", "NORMAL", "LOW", "HIGH", "ABNORMAL", "CRITICAL", "CRITICAL_LOW", "CRITICAL_HIGH")
abha_decision = _enum("abha_decision", "AGREED", "DECLINED")
agreement_channel = _enum("abha_agreement_channel", "PATIENT_LINK", "FAMILY_APP")
publish_status = _enum("abha_publish_status", "WAITING_FOR_ABDM", "NOT_REQUESTED")
link_purpose = _enum("patient_link_purpose", "CHOICE", "RESULT")
order_door = _enum("order_door")
NEW_ENUMS = (report_kind, correction_reason, result_flag, abha_decision, agreement_channel, publish_status,
             link_purpose)
NEW_VALUES = {
    "order_event_kind": ("REPORT_ADDED", "REPORT_CORRECTED", "CRITICAL_RESULT", "CRITICAL_ACKNOWLEDGED",
                         "CRITICAL_ESCALATED", "RECOLLECTION_REQUESTED"),
    "order_event_reason": ("NO_REPORT_IN_TIME",),
    "order_attention": ("CRITICAL_RESULT", "REPORT_OVERDUE", "REPORT_CORRECTED"),
    "message_template": ("RESULT_READY", "RESULT_CORRECTED", "RESULT_OVERDUE", "CRITICAL_RESULT_DOCTOR",
                         "CRITICAL_RESULT_ESCALATION", "CRITICAL_RESULT_PATIENT"),
}
TABLES = ("report_files", "order_reports", "order_report_tests", "result_values", "critical_alerts",
          "abha_agreements", "file_links")

_ID = {"primary_key": True, "server_default": sa.text("gen_random_uuid()")}


def _fk(name, table, nullable=False):
    return sa.Column(name, UUID(as_uuid=True), sa.ForeignKey(f"{table}.id", ondelete="RESTRICT"), nullable=nullable)


def _now(name="created_at"):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()"))


def upgrade() -> None:
    bind = op.get_bind()
    for enum in NEW_ENUMS:
        enum.create(bind, checkfirst=True)
    for type_name, values in NEW_VALUES.items():
        for value in values:
            op.execute(f"ALTER TYPE {type_name} ADD VALUE IF NOT EXISTS '{value}'")

    op.create_table(
        "report_files",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _fk("order_id", "orders"),
        _fk("lab_member_id", "members"),
        sa.Column("object_key", sa.String(80), nullable=False, unique=True),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("data_key_encrypted", sa.Text(), nullable=False),
        sa.Column("hmac_key_fp", sa.String(16), nullable=False),
        sa.Column("enc_key_fp", sa.String(16), nullable=False),
        sa.Column("uploaded_by_actor_type", sa.String(16), nullable=False),
        sa.Column("uploaded_by", sa.String(128), nullable=False),
        _now(),
        sa.CheckConstraint("size_bytes > 0", name="ck_report_files_size"),
    )
    op.create_index("ix_report_files_order", "report_files", ["order_id"])

    op.create_table(
        "order_reports",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _fk("order_id", "orders"),
        _fk("send_id", "order_sends"),
        _fk("lab_member_id", "members"),
        sa.Column("version", sa.SmallInteger(), nullable=False),
        sa.Column("file_id", UUID(as_uuid=True), sa.ForeignKey("report_files.id", ondelete="RESTRICT"),
                  nullable=False, unique=True),
        sa.Column("kind", report_kind, nullable=False),
        _fk("corrects_report_id", "order_reports", nullable=True),
        sa.Column("correction_reason", correction_reason, nullable=True),
        sa.Column("correction_note", sa.String(500), nullable=True),
        sa.Column("critical_ticked", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("critical", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("completes_order", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("comment", sa.String(1000), nullable=True),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        _fk("superseded_by_report_id", "order_reports", nullable=True),
        sa.Column("created_by_actor_type", sa.String(16), nullable=False),
        sa.Column("created_by", sa.String(128), nullable=False),
        sa.Column("door", order_door, nullable=False),
        _now(),
        sa.UniqueConstraint("order_id", "version", name="uq_order_reports_version"),
        sa.CheckConstraint("version > 0", name="ck_order_reports_version"),
        sa.CheckConstraint("(kind = 'CORRECTION') = (corrects_report_id IS NOT NULL) AND "
                           "(kind = 'CORRECTION') = (correction_reason IS NOT NULL) AND "
                           "(correction_note IS NULL OR kind = 'CORRECTION')", name="ck_order_reports_correction"),
        sa.CheckConstraint("(superseded_at IS NULL) = (superseded_by_report_id IS NULL)",
                           name="ck_order_reports_superseded"),
        sa.CheckConstraint("critical OR NOT critical_ticked", name="ck_order_reports_critical"),
    )
    op.create_index("uq_order_reports_corrects", "order_reports", ["corrects_report_id"], unique=True,
                    postgresql_where=sa.text("corrects_report_id IS NOT NULL"))
    op.create_index("ix_order_reports_order", "order_reports", ["order_id", "version"])

    op.create_table(
        "order_report_tests",
        _fk("report_id", "order_reports"),
        sa.Column("order_id", UUID(as_uuid=True), nullable=False),
        sa.Column("test_id", UUID(as_uuid=True), nullable=False),
        sa.Column("current", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.PrimaryKeyConstraint("report_id", "test_id", name="pk_order_report_tests"),
        sa.ForeignKeyConstraint(["order_id", "test_id"], ["order_items.order_id", "order_items.test_id"],
                                name="fk_order_report_tests_item", ondelete="RESTRICT"),
    )
    op.create_index("uq_order_report_tests_current", "order_report_tests", ["order_id", "test_id"], unique=True,
                    postgresql_where=sa.text("current"))

    op.create_table(
        "result_values",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _fk("report_id", "order_reports"),
        sa.Column("covered_test_id", UUID(as_uuid=True), nullable=False),
        _fk("test_id", "catalogue_tests"),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("analyte", sa.String(80), nullable=True),
        sa.Column("loinc_code", sa.String(10), nullable=True),
        sa.Column("value_quantity", sa.Numeric(), nullable=True),
        sa.Column("comparator", sa.String(2), nullable=True),
        sa.Column("value_text", sa.String(200), nullable=True),
        sa.Column("unit", sa.String(30), nullable=True),
        sa.Column("reference_low", sa.Numeric(), nullable=True),
        sa.Column("reference_high", sa.Numeric(), nullable=True),
        sa.Column("reference_text", sa.String(120), nullable=True),
        sa.Column("flag", result_flag, nullable=True),
        sa.Column("comment", sa.String(500), nullable=True),
        sa.ForeignKeyConstraint(["report_id", "covered_test_id"],
                                ["order_report_tests.report_id", "order_report_tests.test_id"],
                                name="fk_result_values_covered", ondelete="RESTRICT"),
        sa.UniqueConstraint("report_id", "position", name="uq_result_values_position"),
        sa.CheckConstraint("(value_quantity IS NULL) <> (value_text IS NULL)", name="ck_result_values_one_value"),
        sa.CheckConstraint("comparator IS NULL OR (value_quantity IS NOT NULL AND comparator IN "
                           "('<', '<=', '>', '>='))", name="ck_result_values_comparator"),
        sa.CheckConstraint("reference_low IS NULL OR reference_high IS NULL OR reference_low <= reference_high",
                           name="ck_result_values_range"),
        sa.CheckConstraint("loinc_code IS NULL OR loinc_code ~ '^[0-9]{1,7}-[0-9]$'", name="ck_result_values_loinc"),
    )

    op.create_table(
        "critical_alerts",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _fk("order_id", "orders"),
        sa.Column("report_id", UUID(as_uuid=True), sa.ForeignKey("order_reports.id", ondelete="RESTRICT"),
                  nullable=False, unique=True),
        _fk("doctor_id", "doctors", nullable=True),
        _now("raised_at"),
        sa.Column("escalate_due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("doctor_texted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("escalated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("admins_texted", sa.SmallInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("acknowledged_by_actor_type", sa.String(16), nullable=True),
        sa.Column("acknowledged_by", sa.String(128), nullable=True),
        sa.Column("acknowledged_role", sa.String(16), nullable=True),
        sa.CheckConstraint("(acknowledged_at IS NULL) = (acknowledged_by IS NULL) AND "
                           "(acknowledged_at IS NULL) = (acknowledged_role IS NULL)", name="ck_critical_alerts_ack"),
        sa.CheckConstraint("acknowledged_role IS NULL OR acknowledged_role IN ('DOCTOR', 'CLINIC_ADMIN', 'API_KEY')",
                           name="ck_critical_alerts_role"),
    )
    op.create_index("ix_critical_alerts_order", "critical_alerts", ["order_id"])
    op.create_index("ix_critical_alerts_due", "critical_alerts", ["escalate_due_at"],
                    postgresql_where=sa.text("acknowledged_at IS NULL AND escalated_at IS NULL"))

    op.create_table(
        "abha_agreements",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _fk("order_id", "orders"),
        sa.Column("decision", abha_decision, nullable=False),
        sa.Column("channel", agreement_channel, nullable=False),
        _fk("patient_link_id", "patient_links", nullable=True),
        _fk("patient_session_id", "patient_sessions", nullable=True),
        sa.Column("publish_status", publish_status, nullable=False),
        _now("recorded_at"),
        sa.CheckConstraint("(decision = 'AGREED') = (publish_status = 'WAITING_FOR_ABDM')",
                           name="ck_abha_agreements_status"),
    )
    op.create_index("ix_abha_agreements_order", "abha_agreements", ["order_id", "recorded_at"])

    op.create_table(
        "file_links",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _fk("file_id", "report_files"),
        _fk("report_id", "order_reports"),
        _fk("order_id", "orders"),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("issued_to_actor_type", sa.String(16), nullable=False),
        sa.Column("issued_to", sa.String(128), nullable=False),
        sa.Column("issued_key_id", UUID(as_uuid=True), nullable=True),
        _fk("issued_member_id", "members", nullable=True),
        _fk("patient_session_id", "patient_sessions", nullable=True),
        sa.Column("uses", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        _now(),
    )
    op.create_index("ix_file_links_file", "file_links", ["file_id"])

    op.add_column("patient_links", sa.Column("purpose", link_purpose, nullable=False, server_default="CHOICE"))
    op.add_column("order_events", sa.Column("report_id", UUID(as_uuid=True), nullable=True))
    op.create_foreign_key("fk_order_events_report", "order_events", "order_reports", ["report_id"], ["id"],
                          ondelete="RESTRICT")

    # ---- never rewritten (even by the owner, by trigger) and never deleted by the service
    for table in ("result_values", "abha_agreements"):
        op.execute(f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION append_only_guard()")
        op.execute(f"REVOKE UPDATE ON {table} FROM network_app")
    for table in TABLES:
        op.execute(f"REVOKE DELETE, TRUNCATE ON {table} FROM network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_constraint("fk_order_events_report", "order_events")
    op.drop_column("order_events", "report_id")
    op.drop_column("patient_links", "purpose")
    for table in reversed(TABLES):
        op.drop_table(table)
    for enum in NEW_ENUMS:
        enum.drop(op.get_bind(), checkfirst=True)
