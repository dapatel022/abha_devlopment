"""Plan 04B review round 1: the database ties every report's file, tests and alerts to that report's order (and lab);
column-level UPDATE grants with one-way triggers ("no silent change of a result" in the database, not only in code);
publish state off the append-only ABHA agreements; tests NOT PERFORMED (ruling O-1); critical escalation's own failure
counter and an "unreached" record; the result-stall clock; who asked for a download link (re-checked at download);
automatic vs clinic-requested patient links.

★ DOWNGRADE (ruling R4B-21): PostgreSQL cannot remove a value from an enum type without rebuilding the type and every
  column that uses it, and rows may already hold the new values; the downgrade is refused outside local/test by the
  migration guard anyway. So the new enum values stay; the downgrade drops what it added otherwise.

Revision ID: 0037_plan04b_round1
Revises: 0036_results
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0037_plan04b_round1"
down_revision = "0036_results"
branch_labels = None
depends_on = None

not_performed_reason = postgresql.ENUM("SAMPLE_UNSUITABLE", "RECOLLECTION_NOT_POSSIBLE", "PATIENT_DID_NOT_RETURN",
                                       "TEST_UNAVAILABLE", "OTHER", name="test_not_performed_reason",
                                       create_type=False)
NEW_VALUES = {
    "order_event_kind": ("TEST_NOT_PERFORMED", "CRITICAL_UNREACHED"),
    "order_attention": ("TEST_NOT_PERFORMED",),
}
#: What the service role may UPDATE — nothing else (security M-4 / data I-4).
UPDATABLE = {
    "order_reports": ("superseded_at", "superseded_by_report_id"),
    "order_report_tests": ("current",),
    "report_files": ("data_key_encrypted", "hmac_key_fp", "enc_key_fp"),      # key rotation re-wraps the data key
    "critical_alerts": ("escalated_at", "admins_texted", "clinic_contact_texted", "escalated_to", "unreached_at",
                        "escalation_failures", "escalation_failed_at", "acknowledged_at",
                        "acknowledged_by_actor_type", "acknowledged_by", "acknowledged_role"),
    "file_links": ("uses", "last_used_at"),
}


def upgrade() -> None:
    bind = op.get_bind()
    not_performed_reason.create(bind, checkfirst=True)
    for type_name, values in NEW_VALUES.items():
        for value in values:
            op.execute(f"ALTER TYPE {type_name} ADD VALUE IF NOT EXISTS '{value}'")

    # ---- a report's file belongs to the report's order and lab; its tests and alerts to its order (data I-1, m-8)
    op.create_unique_constraint("uq_report_files_id_order_lab", "report_files", ["id", "order_id", "lab_member_id"])
    op.create_foreign_key("fk_order_reports_file_order_lab", "order_reports", "report_files",
                          ["file_id", "order_id", "lab_member_id"], ["id", "order_id", "lab_member_id"],
                          ondelete="RESTRICT")
    op.create_unique_constraint("uq_order_reports_id_order", "order_reports", ["id", "order_id"])
    op.create_foreign_key("fk_order_report_tests_report_order", "order_report_tests", "order_reports",
                          ["report_id", "order_id"], ["id", "order_id"], ondelete="RESTRICT")
    op.create_foreign_key("fk_critical_alerts_report_order", "critical_alerts", "order_reports",
                          ["report_id", "order_id"], ["id", "order_id"], ondelete="RESTRICT")

    # ---- ABHA: the decision is the latest row; publish state is never stored on the append-only rows (security I-1)
    # IF EXISTS (round 2, data N-3): a database that went down and up again must re-apply cleanly.
    op.execute("ALTER TABLE abha_agreements DROP CONSTRAINT IF EXISTS ck_abha_agreements_status")
    op.drop_column("abha_agreements", "publish_status")
    op.execute("DROP TYPE IF EXISTS abha_publish_status")

    # ---- O-1: a test the lab could not perform
    op.create_table(
        "order_tests_not_performed",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("order_id", UUID(as_uuid=True), nullable=False),
        sa.Column("test_id", UUID(as_uuid=True), nullable=False),
        sa.Column("send_id", UUID(as_uuid=True), sa.ForeignKey("order_sends.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("lab_member_id", UUID(as_uuid=True), sa.ForeignKey("members.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("reason", not_performed_reason, nullable=False),
        sa.Column("note", sa.String(500), nullable=True),
        sa.Column("recorded_by_actor_type", sa.String(16), nullable=False),
        sa.Column("recorded_by", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["order_id", "test_id"], ["order_items.order_id", "order_items.test_id"],
                                name="fk_order_tests_not_performed_item", ondelete="RESTRICT"),
        sa.UniqueConstraint("order_id", "test_id", name="uq_order_tests_not_performed"),
    )
    op.execute("CREATE TRIGGER trg_order_tests_not_performed_append_only BEFORE UPDATE OR DELETE ON "
               "order_tests_not_performed FOR EACH ROW EXECUTE FUNCTION append_only_guard()")
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON order_tests_not_performed FROM network_app")

    # ---- escalation: its own failure counter; "reached nobody" recorded, never counted as done (spec I-4, data I-3)
    for column in (sa.Column("clinic_contact_texted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
                   sa.Column("escalated_to", sa.SmallInteger(), nullable=False, server_default=sa.text("0")),
                   sa.Column("unreached_at", sa.DateTime(timezone=True), nullable=True),
                   sa.Column("escalation_failures", sa.SmallInteger(), nullable=False, server_default=sa.text("0")),
                   sa.Column("escalation_failed_at", sa.DateTime(timezone=True), nullable=True)):
        op.add_column("critical_alerts", column)
    # ---- the result-stall clock restarts on every report / recollection (data I-2)
    op.add_column("orders", sa.Column("result_progress_at", sa.DateTime(timezone=True), nullable=True))
    # ---- who asked for a download link, re-checked at download (security I-2)
    op.add_column("file_links", sa.Column("issued_membership_id", UUID(as_uuid=True),
                                          sa.ForeignKey("memberships.id", ondelete="RESTRICT"), nullable=True))
    # ---- automatic RESULT links never use up the clinic's resend allowance (security M-5)
    op.add_column("patient_links", sa.Column("requested_by_clinic", sa.Boolean(), nullable=False,
                                             server_default=sa.text("false")))

    # ---- column-level UPDATE grants + one-way triggers (security M-4, data I-4)
    for table, columns in UPDATABLE.items():
        op.execute(f"REVOKE UPDATE ON {table} FROM network_app")
        op.execute(f"GRANT UPDATE ({', '.join(columns)}) ON {table} TO network_app")
    op.execute("""
        CREATE FUNCTION results_one_way_guard() RETURNS trigger LANGUAGE plpgsql AS $$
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
        END $$""")
    for table in ("order_report_tests", "order_reports", "critical_alerts"):
        op.execute(f"CREATE TRIGGER trg_{table}_one_way BEFORE UPDATE ON {table} FOR EACH ROW "
                   "EXECUTE FUNCTION results_one_way_guard()")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    for table in ("order_report_tests", "order_reports", "critical_alerts"):
        op.execute(f"DROP TRIGGER trg_{table}_one_way ON {table}")
    op.execute("DROP FUNCTION results_one_way_guard()")
    for table in UPDATABLE:
        op.execute(f"GRANT UPDATE ON {table} TO network_app")
    op.drop_column("patient_links", "requested_by_clinic")
    op.drop_column("file_links", "issued_membership_id")
    op.drop_column("orders", "result_progress_at")
    for column in ("clinic_contact_texted", "escalated_to", "unreached_at", "escalation_failures",
                   "escalation_failed_at"):
        op.drop_column("critical_alerts", column)
    op.drop_table("order_tests_not_performed")
    not_performed_reason.drop(op.get_bind(), checkfirst=True)
    op.execute("CREATE TYPE abha_publish_status AS ENUM ('WAITING_FOR_ABDM', 'NOT_REQUESTED')")
    op.add_column("abha_agreements", sa.Column("publish_status", postgresql.ENUM(name="abha_publish_status",
                                                                                 create_type=False), nullable=True))
    # Round 2 (data N-3): back to 0036's shape exactly — filled from the decision, NOT NULL, with its CHECK. The
    # append-only trigger forbids UPDATE, so it is paused for this one backfill (owner role, local/test only).
    op.execute("ALTER TABLE abha_agreements DISABLE TRIGGER USER")
    op.execute("UPDATE abha_agreements SET publish_status = CASE decision WHEN 'AGREED' THEN 'WAITING_FOR_ABDM' "
               "ELSE 'NOT_REQUESTED' END::abha_publish_status")
    op.execute("ALTER TABLE abha_agreements ENABLE TRIGGER USER")
    op.alter_column("abha_agreements", "publish_status", nullable=False)
    op.create_check_constraint("ck_abha_agreements_status", "abha_agreements",
                               "(decision = 'AGREED') = (publish_status = 'WAITING_FOR_ABDM')")
    for name, table in (("fk_critical_alerts_report_order", "critical_alerts"),
                        ("fk_order_report_tests_report_order", "order_report_tests"),
                        ("fk_order_reports_file_order_lab", "order_reports")):
        op.drop_constraint(name, table)
    op.drop_constraint("uq_order_reports_id_order", "order_reports")
    op.drop_constraint("uq_report_files_id_order_lab", "report_files")
