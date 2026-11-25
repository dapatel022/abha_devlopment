"""Plan 04A: orders and lab choice — patients per sender, orders, tests, sends with price snapshots, the append-only
order history, patient links and sessions, "decide later" code attempts; OTP challenges for orders; patient message
templates and body redaction.

★ The transition guard below is the SAME table as ``app/orders/states.TRANSITIONS`` (written out here so this migration
  never changes); ``tests/test_order_states.py`` proves they agree on every pair.
★ The service role deletes nothing here; ``order_events`` is append-only (trigger + grants).

Revision ID: 0029_orders
Revises: 0028_plan03_round3
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0029_orders"
down_revision = "0028_plan03_round3"
branch_labels = None
depends_on = None


def _enum(name, *values):
    return postgresql.ENUM(*values, name=name, create_type=False)


patient_sex = _enum("patient_sex", "FEMALE", "MALE", "OTHER")
order_door = _enum("order_door", "API", "DASHBOARD", "PATIENT_LINK", "SYSTEM")
order_urgency = _enum("order_urgency", "ROUTINE", "URGENT")
order_status = _enum("order_status", "AWAITING_PATIENT_CHOICE", "AWAITING_PATIENT_CONFIRMATION", "SENT", "ACCEPTED",
                     "DECLINED", "SAMPLE_COLLECTED", "IN_TESTING", "REPORT_READY", "COMPLETED", "CANCELLED", "EXPIRED")
order_choice_mode = _enum("order_choice_mode", "PATIENT_CHOSE_IN_CLINIC", "DOCTOR_PRESELECTED", "ASK_PATIENT",
                          "PATIENT_CODE_AT_LAB")
order_chosen_by = _enum("order_chosen_by", "PATIENT", "DOCTOR_WITH_PATIENT_AGREEMENT", "PATIENT_AT_LAB_WITH_CODE")
order_choice_evidence = _enum("order_choice_evidence", "CLINIC_RECORDED_PATIENT_CHOICE",
                              "CLINIC_RECORDED_PATIENT_AGREEMENT", "PATIENT_LINK_OTP", "LAB_CODE_OTP")
order_attention = _enum("order_attention", "AWAITING_PATIENT_TOO_LONG", "NOT_ACCEPTED_IN_TIME", "LAB_DECLINED",
                        "LAB_UNAVAILABLE")
order_cancel_reason = _enum("order_cancel_reason", "PATIENT_REQUEST", "ORDERED_IN_ERROR", "DUPLICATE", "OTHER")
order_send_end = _enum("order_send_end", "DECLINED", "PATIENT_CHANGED_LAB", "LAB_UNAVAILABLE", "CANCELLED")
order_decline_reason = _enum("order_decline_reason", "TEST_NOT_AVAILABLE", "NO_CAPACITY", "CANNOT_COLLECT_SAMPLE",
                             "OTHER")
order_event_kind = _enum("order_event_kind", "STATUS_CHANGED", "REMINDER_SENT", "NOT_ACCEPTED_ALERT", "CODE_ISSUED")
order_event_reason = _enum("order_event_reason", "LAB_DECLINED", "PATIENT_CHANGED_LAB", "LAB_UNAVAILABLE",
                           "DECIDED_LATER", "CANCELLED_BY_SENDER", "CANCELLED_BY_PATIENT", "NO_CHOICE_IN_TIME",
                           "NOT_ACCEPTED_IN_TIME")
member_kind = _enum("member_kind")
NEW_ENUMS = (patient_sex, order_door, order_urgency, order_status, order_choice_mode, order_chosen_by,
             order_choice_evidence, order_attention, order_cancel_reason, order_send_end, order_decline_reason,
             order_event_kind, order_event_reason)

TRANSITION_CASE = (
    "CASE OLD.status::text "
    "WHEN 'AWAITING_PATIENT_CHOICE' THEN NEW.status::text IN ('CANCELLED', 'EXPIRED', 'SENT') "
    "WHEN 'AWAITING_PATIENT_CONFIRMATION' THEN NEW.status::text IN ('AWAITING_PATIENT_CHOICE', 'CANCELLED', "
    "'EXPIRED', 'SENT') "
    "WHEN 'SENT' THEN NEW.status::text IN ('ACCEPTED', 'AWAITING_PATIENT_CHOICE', 'CANCELLED', 'DECLINED') "
    "WHEN 'ACCEPTED' THEN NEW.status::text IN ('CANCELLED', 'SAMPLE_COLLECTED') "
    "WHEN 'DECLINED' THEN NEW.status::text IN ('AWAITING_PATIENT_CHOICE') "
    "WHEN 'SAMPLE_COLLECTED' THEN NEW.status::text IN ('IN_TESTING', 'REPORT_READY') "
    "WHEN 'IN_TESTING' THEN NEW.status::text IN ('REPORT_READY') "
    "WHEN 'REPORT_READY' THEN NEW.status::text IN ('COMPLETED') "
    "WHEN 'COMPLETED' THEN false WHEN 'CANCELLED' THEN false WHEN 'EXPIRED' THEN false ELSE false END"
)

CHOICE_CHECK = (
    "((choice_mode = 'ASK_PATIENT' AND chosen_by = 'PATIENT' AND evidence = 'PATIENT_LINK_OTP') "
    "OR (choice_mode = 'DOCTOR_PRESELECTED' AND chosen_by = 'DOCTOR_WITH_PATIENT_AGREEMENT' "
    "AND evidence = 'CLINIC_RECORDED_PATIENT_AGREEMENT') "
    "OR (choice_mode = 'DOCTOR_PRESELECTED' AND chosen_by = 'DOCTOR_WITH_PATIENT_AGREEMENT' "
    "AND evidence = 'PATIENT_LINK_OTP') "
    "OR (choice_mode = 'DOCTOR_PRESELECTED' AND chosen_by = 'PATIENT' AND evidence = 'PATIENT_LINK_OTP') "
    "OR (choice_mode = 'PATIENT_CHOSE_IN_CLINIC' AND chosen_by = 'PATIENT' "
    "AND evidence = 'CLINIC_RECORDED_PATIENT_CHOICE') "
    "OR (choice_mode = 'PATIENT_CODE_AT_LAB' AND chosen_by = 'PATIENT_AT_LAB_WITH_CODE' AND evidence = 'LAB_CODE_OTP')) "
    "AND ((evidence IN ('PATIENT_LINK_OTP', 'LAB_CODE_OTP')) = (evidence_ref IS NOT NULL))"
)

_ID = dict(primary_key=True, server_default=sa.text("gen_random_uuid()"))
TABLES = ("patients", "orders", "order_items", "order_sends", "order_send_prices", "order_events", "patient_links",
          "patient_sessions", "order_code_attempts")


def _now(name="created_at"):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()"))


def _fk(name, table, nullable=False):
    return sa.Column(name, UUID(as_uuid=True), sa.ForeignKey(f"{table}.id", ondelete="RESTRICT"), nullable=nullable)


def upgrade() -> None:
    bind = op.get_bind()
    for enum in NEW_ENUMS:
        enum.create(bind, checkfirst=True)
    for value in ("ORDER_ACCESS", "ORDER_CODE_AT_LAB"):
        op.execute(f"ALTER TYPE otp_purpose ADD VALUE IF NOT EXISTS '{value}'")
    for value in ("ORDER_LINK", "ORDER_SENT", "ORDER_REMINDER", "ORDER_CHOOSE_AGAIN", "ORDER_CODE", "ORDER_CANCELLED",
                  "ORDER_EXPIRED"):
        op.execute(f"ALTER TYPE message_template ADD VALUE IF NOT EXISTS '{value}'")

    op.create_table(
        "patients",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _fk("owner_member_id", "members"),
        sa.Column("sender_ref", sa.String(64), nullable=True),
        sa.Column("full_name", sa.String(120), nullable=False),
        sa.Column("birth_date", sa.Date(), nullable=True),
        sa.Column("age_years", sa.SmallInteger(), nullable=True),
        sa.Column("age_recorded_at", sa.DateTime(timezone=True), nullable=True, server_default=sa.text("now()")),
        sa.Column("sex", patient_sex, nullable=False),
        sa.Column("abha_digest", sa.String(64), nullable=True),
        sa.Column("abha_encrypted", sa.Text(), nullable=True),
        sa.Column("abha_mask", sa.String(20), nullable=True),
        sa.Column("abha_checksum_valid", sa.Boolean(), nullable=True),
        sa.Column("abha_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("hmac_key_fp", sa.String(16), nullable=True),
        sa.Column("enc_key_fp", sa.String(16), nullable=True),
        _now(), _now("updated_at"),
        sa.CheckConstraint("(birth_date IS NULL) <> (age_years IS NULL)", name="ck_patients_birth_date_or_age"),
        sa.CheckConstraint("age_years IS NULL OR age_years BETWEEN 0 AND 130", name="ck_patients_age_range"),
        sa.CheckConstraint("(abha_digest IS NULL) = (abha_encrypted IS NULL) AND (abha_digest IS NULL) = "
                           "(abha_mask IS NULL) AND (abha_digest IS NULL) = (abha_checksum_valid IS NULL)",
                           name="ck_patients_abha_complete"),
        sa.CheckConstraint("abha_digest IS NULL OR (hmac_key_fp IS NOT NULL AND enc_key_fp IS NOT NULL)",
                           name="ck_patients_protected_fp"),
    )
    op.create_index("uq_patients_owner_ref", "patients", ["owner_member_id", "sender_ref"], unique=True,
                    postgresql_where=sa.text("sender_ref IS NOT NULL"))
    op.create_index("ix_patients_owner", "patients", ["owner_member_id"])
    op.create_index("ix_patients_abha_digest", "patients", ["abha_digest"])

    op.create_table(
        "orders",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _fk("sender_member_id", "members"),
        sa.Column("sender_kind", member_kind, nullable=False),
        _fk("clinic_member_id", "members", nullable=True),
        _fk("doctor_id", "doctors", nullable=True),
        _fk("patient_id", "patients"),
        sa.Column("door", order_door, nullable=False),
        sa.Column("entered_by_actor_type", sa.String(16), nullable=False),
        sa.Column("entered_by", sa.String(128), nullable=False),
        _fk("entered_by_user_id", "users", nullable=True),
        _fk("entered_by_key_id", "api_keys", nullable=True),
        sa.Column("urgency", order_urgency, nullable=False),
        sa.Column("clinical_note", sa.Text(), nullable=True),
        sa.Column("phone_digest", sa.String(64), nullable=False),
        sa.Column("phone_encrypted", sa.Text(), nullable=False),
        sa.Column("phone_mask", sa.String(16), nullable=False),
        sa.Column("hmac_key_fp", sa.String(16), nullable=False),
        sa.Column("enc_key_fp", sa.String(16), nullable=False),
        sa.Column("status", order_status, nullable=False),
        _now("status_changed_at"),
        sa.Column("event_seq", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("choice_mode", order_choice_mode, nullable=False),
        sa.Column("chosen_by", order_chosen_by, nullable=True),
        sa.Column("chosen_at", sa.DateTime(timezone=True), nullable=True),
        _fk("suggested_lab_member_id", "members", nullable=True),
        _fk("lab_member_id", "members", nullable=True),
        sa.Column("current_send_id", UUID(as_uuid=True), nullable=True),
        sa.Column("attention", order_attention, nullable=True),
        sa.Column("reminded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("not_accepted_alerted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("code_digest", sa.String(64), nullable=True),
        sa.Column("code_issued_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_reason", order_cancel_reason, nullable=True),
        _now(), _now("updated_at"),
        sa.CheckConstraint("sender_kind IN ('CLINIC', 'APP')", name="ck_orders_sender_kind"),
        sa.CheckConstraint("sender_kind <> 'CLINIC' OR (clinic_member_id = sender_member_id "
                           "AND doctor_id IS NOT NULL)", name="ck_orders_clinic_has_doctor"),
        sa.CheckConstraint("sender_kind <> 'APP' OR ((clinic_member_id IS NULL) = (doctor_id IS NULL))",
                           name="ck_orders_app_clinic_and_doctor"),
        sa.CheckConstraint("choice_mode <> 'DOCTOR_PRESELECTED' OR (doctor_id IS NOT NULL "
                           "AND suggested_lab_member_id IS NOT NULL)", name="ck_orders_preselection"),
        sa.CheckConstraint("status NOT IN ('SENT', 'ACCEPTED', 'SAMPLE_COLLECTED', 'IN_TESTING', 'REPORT_READY', "
                           "'COMPLETED') OR (lab_member_id IS NOT NULL AND chosen_by IS NOT NULL "
                           "AND current_send_id IS NOT NULL)", name="ck_orders_sent_has_lab"),
        sa.CheckConstraint("code_digest IS NULL OR status = 'AWAITING_PATIENT_CHOICE'", name="ck_orders_code_live"),
        sa.CheckConstraint("char_length(clinical_note) <= 2000", name="ck_orders_note_length"),
        sa.CheckConstraint("event_seq >= 0", name="ck_orders_event_seq"),
    )
    op.create_index("uq_orders_code_digest", "orders", ["code_digest"], unique=True,
                    postgresql_where=sa.text("code_digest IS NOT NULL"))
    for name, cols in (("ix_orders_clinic_created", ["clinic_member_id", "created_at"]),
                       ("ix_orders_sender_created", ["sender_member_id", "created_at"]),
                       ("ix_orders_doctor_created", ["doctor_id", "created_at"]),
                       ("ix_orders_lab_status", ["lab_member_id", "status"]),
                       ("ix_orders_status_changed", ["status", "status_changed_at"]),
                       ("ix_orders_patient", ["patient_id"])):
        op.create_index(name, "orders", cols)

    op.create_table(
        "order_items",
        _fk("order_id", "orders"), _fk("test_id", "catalogue_tests"),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.PrimaryKeyConstraint("order_id", "test_id", name="pk_order_items"),
        sa.UniqueConstraint("order_id", "position", name="uq_order_items_position"),
    )
    op.create_table(
        "order_sends",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _fk("order_id", "orders"),
        sa.Column("seq_no", sa.SmallInteger(), nullable=False),
        _fk("lab_member_id", "members"),
        sa.Column("choice_mode", order_choice_mode, nullable=False),
        sa.Column("chosen_by", order_chosen_by, nullable=False),
        sa.Column("evidence", order_choice_evidence, nullable=False),
        sa.Column("evidence_actor_type", sa.String(16), nullable=False),
        sa.Column("evidence_actor", sa.String(128), nullable=False),
        sa.Column("evidence_ref", UUID(as_uuid=True), nullable=True),
        sa.Column("total_price_paise", sa.Integer(), nullable=False),
        _now("sent_at"),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_reason", order_send_end, nullable=True),
        sa.Column("decline_reason", order_decline_reason, nullable=True),
        sa.Column("decline_note", sa.String(500), nullable=True),
        sa.UniqueConstraint("order_id", "seq_no", name="uq_order_sends_seq"),
        sa.CheckConstraint("total_price_paise > 0", name="ck_order_sends_total"),
        sa.CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name="ck_order_sends_end"),
        sa.CheckConstraint("decline_reason IS NULL OR end_reason = 'DECLINED'", name="ck_order_sends_decline"),
        sa.CheckConstraint(CHOICE_CHECK, name="ck_order_sends_choice"),
    )
    op.create_index("ix_order_sends_lab", "order_sends", ["lab_member_id", "sent_at"])
    op.create_table(
        "order_send_prices",
        _fk("send_id", "order_sends"), _fk("test_id", "catalogue_tests"),
        sa.Column("price_paise", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("send_id", "test_id", name="pk_order_send_prices"),
        sa.CheckConstraint("price_paise > 0", name="ck_order_send_prices_positive"),
    )
    op.create_table(
        "order_events",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _fk("order_id", "orders"),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", order_event_kind, nullable=False),
        sa.Column("from_status", order_status, nullable=True),
        sa.Column("to_status", order_status, nullable=False),
        sa.Column("reason", order_event_reason, nullable=True),
        sa.Column("send_id", UUID(as_uuid=True), nullable=True),
        _fk("lab_member_id", "members", nullable=True),
        sa.Column("actor_type", sa.String(16), nullable=False),
        sa.Column("actor", sa.String(128), nullable=True),
        _fk("actor_member_id", "members", nullable=True),
        sa.Column("door", order_door, nullable=False),
        _now(),
        sa.UniqueConstraint("order_id", "seq", name="uq_order_events_seq"),
        sa.CheckConstraint("seq > 0", name="ck_order_events_seq"),
    )
    op.create_index("ix_order_events_created", "order_events", ["created_at"])
    op.create_table(
        "patient_links",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _fk("order_id", "orders"),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_opened_at", sa.DateTime(timezone=True), nullable=True),
        _now(),
    )
    op.create_index("ix_patient_links_order", "patient_links", ["order_id"])

    op.add_column("otp_challenges", _fk("order_id", "orders", nullable=True))
    op.add_column("otp_challenges", _fk("patient_link_id", "patient_links", nullable=True))
    op.add_column("otp_challenges", _fk("requested_by_member_id", "members", nullable=True))
    # ::text — a value added to an enum by ALTER TYPE cannot be used (cast) in the same transaction.
    op.create_check_constraint("ck_otp_challenges_order", "otp_challenges",
                               "(purpose::text IN ('ORDER_ACCESS', 'ORDER_CODE_AT_LAB')) = (order_id IS NOT NULL)")
    op.create_check_constraint("ck_otp_challenges_link", "otp_challenges",
                               "(purpose::text = 'ORDER_ACCESS') = (patient_link_id IS NOT NULL)")
    op.create_check_constraint("ck_otp_challenges_lab", "otp_challenges",
                               "(purpose::text = 'ORDER_CODE_AT_LAB') = (requested_by_member_id IS NOT NULL)")
    op.create_index("ix_otp_challenges_lab", "otp_challenges", ["requested_by_member_id", "created_at"])

    op.create_table(
        "patient_sessions",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _fk("link_id", "patient_links"), _fk("order_id", "orders"), _fk("challenge_id", "otp_challenges"),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        _now(),
    )
    op.create_index("ix_patient_sessions_order", "patient_sessions", ["order_id"])
    op.create_table(
        "order_code_attempts",
        sa.Column("id", UUID(as_uuid=True), **_ID),
        _fk("lab_member_id", "members"),
        sa.Column("found", sa.Boolean(), nullable=False),
        _now(),
    )
    op.create_index("ix_order_code_attempts_lab", "order_code_attempts", ["lab_member_id", "created_at"])
    op.add_column("outgoing_messages", sa.Column("redacted_at", sa.DateTime(timezone=True), nullable=True))

    # ---- guards
    op.execute(f"""
        CREATE FUNCTION orders_status_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT COALESCE({TRANSITION_CASE}, false) THEN
                RAISE EXCEPTION 'order status % cannot become %', OLD.status, NEW.status
                    USING ERRCODE = 'check_violation';
            END IF;
            NEW.status_changed_at := now();   -- the DATABASE clock: timers compare with now()
            RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER trg_orders_status_guard BEFORE UPDATE OF status ON orders FOR EACH ROW "
               "WHEN (OLD.status IS DISTINCT FROM NEW.status) EXECUTE FUNCTION orders_status_guard()")
    op.execute("""
        CREATE FUNCTION order_events_stamp() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.created_at := now();
            RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER trg_order_events_stamp BEFORE INSERT ON order_events FOR EACH ROW "
               "EXECUTE FUNCTION order_events_stamp()")
    op.execute("CREATE TRIGGER trg_order_events_append_only BEFORE UPDATE OR DELETE ON order_events "
               "FOR EACH ROW EXECUTE FUNCTION append_only_guard()")

    # ---- least privilege: nothing is deleted; history is never rewritten
    for table in TABLES:
        op.execute(f"REVOKE DELETE, TRUNCATE ON {table} FROM network_app")
    op.execute("REVOKE UPDATE ON order_events FROM network_app")
    for table in ("order_items", "order_send_prices", "order_code_attempts"):
        op.execute(f"REVOKE UPDATE ON {table} FROM network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_column("outgoing_messages", "redacted_at")
    for table in ("order_code_attempts", "patient_sessions"):
        op.drop_table(table)
    for name in ("ck_otp_challenges_order", "ck_otp_challenges_link", "ck_otp_challenges_lab"):
        op.drop_constraint(name, "otp_challenges")
    for column in ("order_id", "patient_link_id", "requested_by_member_id"):
        op.drop_column("otp_challenges", column)
    for table in ("patient_links", "order_events", "order_send_prices", "order_sends", "order_items", "orders",
                  "patients"):
        op.drop_table(table)
    for fn in ("orders_status_guard", "order_events_stamp"):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}()")
    for enum in NEW_ENUMS:
        enum.drop(op.get_bind(), checkfirst=True)
