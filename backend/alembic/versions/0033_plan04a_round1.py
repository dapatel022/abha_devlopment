"""Plan 04A review round 1.

- C1: each order keeps a SNAPSHOT of the patient (name, birth date/age, sex, ABHA mask/digest/ciphertext) taken at
  creation; patients of an app are kept per (app, clinic, reference).
- I3: new moves ACCEPTED → AWAITING_PATIENT_CHOICE (lab releases) and SAMPLE_COLLECTED/IN_TESTING → ACCEPTED
  (recollection); a stall alert.
- I4: ``orders.order_kind`` ('LAB'); the transition trigger is keyed by kind and also checks the state an order STARTS
  in.
- I7: per-order timer failure count (poison rows are skipped after TIMER_MAX_FAILURES).
- Minor: structured clinical details (fasting, pregnancy, LMP); foreign keys for ``orders.current_send_id`` and
  ``order_events.send_id``; an index for the lab inbox; ``members.pending_changes`` (HFR id, NABL number, address line 2
  held for the operator without blocking business — I1).

Revision ID: 0033_plan04a_round1
Revises: 0032_code_attempt_windows
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0033_plan04a_round1"
down_revision = "0032_code_attempt_windows"
branch_labels = None
depends_on = None

order_kind = postgresql.ENUM("LAB", name="order_kind", create_type=False)
tri_state = postgresql.ENUM("YES", "NO", "UNKNOWN", name="order_tri_state", create_type=False)
pregnancy = postgresql.ENUM("YES", "NO", "UNKNOWN", "NOT_APPLICABLE", name="order_pregnancy", create_type=False)
patient_sex = postgresql.ENUM(name="patient_sex", create_type=False)
release_reason = postgresql.ENUM("CANNOT_COLLECT_SAMPLE", "TEST_NOT_AVAILABLE", "NO_CAPACITY", "PATIENT_DID_NOT_ATTEND",
                                 "OTHER", name="order_release_reason", create_type=False)
recollection_reason = postgresql.ENUM("SAMPLE_INSUFFICIENT", "SAMPLE_HAEMOLYSED", "SAMPLE_CLOTTED", "SAMPLE_DAMAGED",
                                      "WRONG_CONTAINER", "OTHER", name="order_recollection_reason", create_type=False)

LAB_CASE = (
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

NEW_VALUES = {
    "order_event_reason": ("LAB_RELEASED", "RECOLLECTION_NEEDED", "LAB_DID_NOT_RESPOND"),
    "order_attention": ("LAB_RELEASED", "RECOLLECTION_NEEDED", "ACCEPTED_NO_PROGRESS", "LAB_DID_NOT_RESPOND"),
    "order_send_end": ("RELEASED", "LAB_DID_NOT_RESPOND"),
    "order_event_kind": ("STALL_ALERT",),
    "message_template": ("ORDER_RECOLLECTION", "ORDER_STALLED"),
}


def upgrade() -> None:
    bind = op.get_bind()
    for enum in (order_kind, tri_state, pregnancy, release_reason, recollection_reason):
        enum.create(bind, checkfirst=True)
    for type_name, values in NEW_VALUES.items():
        for value in values:
            op.execute(f"ALTER TYPE {type_name} ADD VALUE IF NOT EXISTS '{value}'")

    # ---- I4 + C1 + minors on orders
    op.add_column("orders", sa.Column("order_kind", order_kind, nullable=False, server_default="LAB"))
    for column in (sa.Column("patient_name", sa.String(120), nullable=True),
                   sa.Column("patient_birth_date", sa.Date(), nullable=True),
                   sa.Column("patient_age_years", sa.SmallInteger(), nullable=True),
                   sa.Column("patient_age_recorded_at", sa.DateTime(timezone=True), nullable=True),
                   sa.Column("patient_sex", patient_sex, nullable=True),
                   sa.Column("abha_digest", sa.String(64), nullable=True),
                   sa.Column("abha_encrypted", sa.Text(), nullable=True),
                   sa.Column("abha_mask", sa.String(20), nullable=True),
                   sa.Column("abha_checksum_valid", sa.Boolean(), nullable=True),
                   sa.Column("fasting", tri_state, nullable=True),
                   sa.Column("pregnancy", pregnancy, nullable=True),
                   sa.Column("lmp_date", sa.Date(), nullable=True),
                   sa.Column("stall_alerted_at", sa.DateTime(timezone=True), nullable=True),
                   sa.Column("timer_failures", sa.SmallInteger(), nullable=False, server_default=sa.text("0"))):
        op.add_column("orders", column)
    # Existing orders (dev data) take the details their patient record has now: the best that can be known.
    op.execute("UPDATE orders o SET patient_name = p.full_name, patient_birth_date = p.birth_date, "
               "patient_age_years = p.age_years, patient_age_recorded_at = p.age_recorded_at, patient_sex = p.sex "
               "FROM patients p WHERE p.id = o.patient_id")
    op.alter_column("orders", "patient_name", nullable=False)
    op.alter_column("orders", "patient_sex", nullable=False)
    op.create_check_constraint("ck_orders_patient_age", "orders",
                               "(patient_birth_date IS NULL) <> (patient_age_years IS NULL)")
    op.create_check_constraint("ck_orders_abha_complete", "orders",
                               "(abha_digest IS NULL) = (abha_encrypted IS NULL) AND (abha_digest IS NULL) = "
                               "(abha_mask IS NULL) AND (abha_digest IS NULL) = (abha_checksum_valid IS NULL)")
    op.create_foreign_key("fk_orders_current_send", "orders", "order_sends", ["current_send_id"], ["id"],
                          ondelete="RESTRICT")
    op.create_foreign_key("fk_order_events_send", "order_events", "order_sends", ["send_id"], ["id"],
                          ondelete="RESTRICT")
    op.create_index("ix_orders_lab_changed", "orders", ["lab_member_id", "status_changed_at"])

    # ---- I3: why a lab released an order / needs a new sample (the lab's own note: decline_note / recollection_note)
    op.add_column("order_sends", sa.Column("release_reason", release_reason, nullable=True))
    op.add_column("order_sends", sa.Column("recollection_reason", recollection_reason, nullable=True))
    op.add_column("order_sends", sa.Column("recollection_note", sa.String(500), nullable=True))
    # ::text — a value added by ALTER TYPE cannot be used (cast) in the same transaction.
    op.create_check_constraint("ck_order_sends_release", "order_sends",
                               "release_reason IS NULL OR end_reason::text = 'RELEASED'")

    # ---- C1: an app's patients are kept per clinic
    op.add_column("patients", sa.Column("clinic_member_id", UUID(as_uuid=True),
                                        sa.ForeignKey("members.id", ondelete="RESTRICT"), nullable=True))
    op.execute("UPDATE patients p SET clinic_member_id = p.owner_member_id FROM members m "
               "WHERE m.id = p.owner_member_id AND m.kind = 'CLINIC'")
    op.execute("UPDATE patients p SET clinic_member_id = o.clinic_member_id FROM (SELECT DISTINCT ON (patient_id) "
               "patient_id, clinic_member_id FROM orders ORDER BY patient_id, created_at) o "
               "WHERE o.patient_id = p.id AND p.clinic_member_id IS NULL")
    op.drop_index("uq_patients_owner_ref", "patients")
    op.create_index("uq_patients_owner_clinic_ref", "patients", ["owner_member_id", "clinic_member_id", "sender_ref"],
                    unique=True, postgresql_where=sa.text("sender_ref IS NOT NULL"),
                    postgresql_nulls_not_distinct=True)

    # ---- I1: held profile changes (HFR id, NABL number, address line 2)
    op.add_column("members", sa.Column("pending_changes", postgresql.JSONB(), nullable=True))

    # ---- I4: the transition guard keyed by kind, and the state an order may start in
    op.execute(f"""
        CREATE OR REPLACE FUNCTION orders_status_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.order_kind IS DISTINCT FROM OLD.order_kind THEN
                RAISE EXCEPTION 'an order never changes kind' USING ERRCODE = 'check_violation';
            END IF;
            IF NOT COALESCE(CASE NEW.order_kind::text WHEN 'LAB' THEN {LAB_CASE} ELSE false END, false) THEN
                RAISE EXCEPTION 'order status % cannot become %', OLD.status, NEW.status
                    USING ERRCODE = 'check_violation';
            END IF;
            NEW.status_changed_at := now();
            RETURN NEW;
        END $$""")
    op.execute("""
        CREATE FUNCTION orders_initial_state() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT (NEW.order_kind::text = 'LAB' AND NEW.status::text IN
                    ('AWAITING_PATIENT_CHOICE', 'AWAITING_PATIENT_CONFIRMATION', 'SENT')) THEN
                RAISE EXCEPTION 'orders_initial_state: an order cannot start as %', NEW.status
                    USING ERRCODE = 'check_violation';
            END IF;
            NEW.status_changed_at := now();
            RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER trg_orders_initial_state BEFORE INSERT ON orders FOR EACH ROW "
               "EXECUTE FUNCTION orders_initial_state()")
    op.execute("DROP TRIGGER trg_orders_status_guard ON orders")
    op.execute("CREATE TRIGGER trg_orders_status_guard BEFORE UPDATE OF status, order_kind ON orders FOR EACH ROW "
               "WHEN (OLD.status IS DISTINCT FROM NEW.status OR OLD.order_kind IS DISTINCT FROM NEW.order_kind) "
               "EXECUTE FUNCTION orders_status_guard()")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
