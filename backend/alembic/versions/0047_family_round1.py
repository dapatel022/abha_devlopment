"""Plan 05 review round 1 (rulings G-1..G-12).

- G-1: ceilings per (SENDER, phone). ``outgoing_messages.sender_member_id`` — whose order caused a patient text (CHECK,
  NOT VALID for older rows: every patient order/result text names its sender). ``phone_text_holds.sender_member_id``
  and UNIQUE (sender, phone, India day). Older unsent hold rows (dev only: no sender is known) are stamped as summarised
  before the new rules start, so no summary ever goes out without a sender.
- G-7: ``trg_phone_text_holds_legal`` — the held count only grows; the summary stamp and the new ``unreadable_at`` stamp
  are set once from NULL; the protected phone changes only with a key fingerprint (rotation); phone mask, day, sender
  and creation time never change. The service role's UPDATE grant is exactly the columns the code writes.
- G-8: ``ix_orders_sender_phone_created`` for the order-ceiling and resend-link counts.
- G-9: ``phone_text_holds.unreadable_at`` — a row the summary sweep cannot read is stamped and skipped (operator CLI).
- G-6: ``critical_alerts.seen_in_app_at/_by`` (the family app's acknowledgement is "seen in the app": it closes nothing),
  set once and together (``trg_critical_alerts_seen_once``); role OPERATOR; ``ck_critical_alerts_role_kind`` (NOT VALID
  for older rows): only the LAB or the OPERATOR closes a NO_DOCTOR alert, and they close nothing else.
- G-4: catalogue rule SELF_ONLY. data M-1: order event REMINDER_HELD.
- G-3: the ABHA answer through the order's link is "the holder of the order's phone": channel PATIENT_LINK is RENAMED to
  ORDER_PHONE_LINK (PostgreSQL renames the label in place; stored rows and ``ck_abha_agreements_evidence`` follow).

Revision ID: 0047_family_round1
Revises: 0046_phone_ceilings
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0047_family_round1"
down_revision = "0046_phone_ceilings"
branch_labels = None
depends_on = None

#: FROZEN copy of messaging.ceiling.PATIENT_TEMPLATES at this migration (tests/test_plan05_round1.py compares).
PATIENT_TEMPLATES = ("CRITICAL_RESULT_PATIENT", "ORDER_CANCELLED", "ORDER_CHOOSE_AGAIN", "ORDER_CODE", "ORDER_EXPIRED",
                     "ORDER_LINK", "ORDER_PAUSED", "ORDER_RECOLLECTION", "ORDER_REMINDER", "ORDER_SENT",
                     "ORDER_STALLED", "PHONE_DAILY_SUMMARY", "RESULT_CORRECTED", "RESULT_NOT_PERFORMED",
                     "RESULT_OVERDUE", "RESULT_READY", "RESULT_UPDATED", "RESULT_WITHDRAWN")
SENDER_CHECK = ("sender_member_id IS NOT NULL OR template::text NOT IN ("
                + ", ".join(f"'{t}'" for t in PATIENT_TEMPLATES) + ")")

HOLDS_LEGAL = """
    CREATE FUNCTION phone_text_holds_legal() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.id IS DISTINCT FROM OLD.id OR NEW.held_on IS DISTINCT FROM OLD.held_on
                OR NEW.phone_mask IS DISTINCT FROM OLD.phone_mask
                OR NEW.sender_member_id IS DISTINCT FROM OLD.sender_member_id
                OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            RAISE EXCEPTION 'a held-text row keeps its phone, day and sender' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.held_count < OLD.held_count THEN
            RAISE EXCEPTION 'the held count only grows' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.summary_sent_at IS NOT NULL AND NEW.summary_sent_at IS DISTINCT FROM OLD.summary_sent_at THEN
            RAISE EXCEPTION 'a summary stamp is set once' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.unreadable_at IS NOT NULL AND NEW.unreadable_at IS DISTINCT FROM OLD.unreadable_at THEN
            RAISE EXCEPTION 'an unreadable stamp is set once' USING ERRCODE = 'check_violation';
        END IF;
        -- Key rotation re-encrypts (a new ciphertext) and recomputes the digest under the new keys: the protected phone
        -- changes only together with a key fingerprint, the digest only with the HMAC key's.
        IF (NEW.phone_digest IS DISTINCT FROM OLD.phone_digest AND NEW.hmac_key_fp IS NOT DISTINCT FROM OLD.hmac_key_fp)
                OR (NEW.phone_encrypted IS DISTINCT FROM OLD.phone_encrypted
                    AND NEW.hmac_key_fp IS NOT DISTINCT FROM OLD.hmac_key_fp
                    AND NEW.enc_key_fp IS NOT DISTINCT FROM OLD.enc_key_fp) THEN
            RAISE EXCEPTION 'the protected phone changes only with a key rotation' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""

SEEN_ONCE = """
    CREATE FUNCTION critical_alerts_seen_once() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF (NEW.seen_in_app_at IS DISTINCT FROM OLD.seen_in_app_at OR NEW.seen_in_app_by IS DISTINCT FROM OLD.seen_in_app_by)
                AND NOT (OLD.seen_in_app_at IS NULL AND OLD.seen_in_app_by IS NULL
                         AND NEW.seen_in_app_at IS NOT NULL AND NEW.seen_in_app_by IS NOT NULL) THEN
            RAISE EXCEPTION '"seen in the app" is recorded once' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""

ROLES_NEW = "acknowledged_role IS NULL OR acknowledged_role IN ('DOCTOR', 'CLINIC_ADMIN', 'API_KEY', 'LAB', 'APP_USER', 'OPERATOR')"
ROLES_OLD = "acknowledged_role IS NULL OR acknowledged_role IN ('DOCTOR', 'CLINIC_ADMIN', 'API_KEY', 'LAB', 'APP_USER')"
ROLE_KIND = ("(acknowledged_role IS NULL OR acknowledged_role NOT IN ('LAB', 'OPERATOR') OR kind = 'NO_DOCTOR') AND "
             "(kind <> 'NO_DOCTOR' OR acknowledged_role IS NULL OR acknowledged_role IN ('LAB', 'OPERATOR'))")

HOLD_GRANT = ("held_count", "summary_sent_at", "unreadable_at", "phone_digest", "phone_encrypted", "hmac_key_fp",
              "enc_key_fp")


def upgrade() -> None:
    op.execute("ALTER TYPE family_order_rule ADD VALUE IF NOT EXISTS 'SELF_ONLY' BEFORE 'NOT_ALLOWED'")
    op.execute("ALTER TYPE order_event_kind ADD VALUE IF NOT EXISTS 'REMINDER_HELD'")
    op.execute("ALTER TYPE abha_agreement_channel RENAME VALUE 'PATIENT_LINK' TO 'ORDER_PHONE_LINK'")

    # G-8
    op.create_index("ix_orders_sender_phone_created", "orders", ["sender_member_id", "phone_digest", "created_at"])

    # G-1: texts
    op.add_column("outgoing_messages", sa.Column("sender_member_id", postgresql.UUID(as_uuid=True),
                                                 sa.ForeignKey("members.id", ondelete="RESTRICT"), nullable=True))
    op.create_index("ix_outgoing_messages_dest_sender", "outgoing_messages",
                    ["destination_digest", "sender_member_id", "created_at"])
    op.execute(f"ALTER TABLE outgoing_messages ADD CONSTRAINT ck_outgoing_messages_patient_sender CHECK ({SENDER_CHECK}) "
               "NOT VALID")

    # G-1 / G-7 / G-9: holds
    op.execute("UPDATE phone_text_holds SET summary_sent_at = now() WHERE summary_sent_at IS NULL")
    op.add_column("phone_text_holds", sa.Column("sender_member_id", postgresql.UUID(as_uuid=True),
                                                sa.ForeignKey("members.id", ondelete="RESTRICT"), nullable=True))
    op.add_column("phone_text_holds", sa.Column("unreadable_at", sa.DateTime(timezone=True), nullable=True))
    op.drop_constraint("uq_phone_text_holds_phone_day", "phone_text_holds", type_="unique")
    op.create_unique_constraint("uq_phone_text_holds_sender_phone_day", "phone_text_holds",
                                ["sender_member_id", "phone_digest", "held_on"])
    op.execute(HOLDS_LEGAL)
    op.execute("CREATE TRIGGER trg_phone_text_holds_legal BEFORE UPDATE ON phone_text_holds FOR EACH ROW "
               "EXECUTE FUNCTION phone_text_holds_legal()")
    op.execute("REVOKE UPDATE ON phone_text_holds FROM network_app")
    op.execute(f"GRANT UPDATE ({', '.join(HOLD_GRANT)}) ON phone_text_holds TO network_app")

    # G-6: critical alerts
    op.add_column("critical_alerts", sa.Column("seen_in_app_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("critical_alerts", sa.Column("seen_in_app_by", sa.String(128), nullable=True))
    op.create_check_constraint("ck_critical_alerts_seen", "critical_alerts",
                               "(seen_in_app_at IS NULL) = (seen_in_app_by IS NULL)")
    op.execute(SEEN_ONCE)
    op.execute("CREATE TRIGGER trg_critical_alerts_seen_once BEFORE UPDATE ON critical_alerts FOR EACH ROW "
               "EXECUTE FUNCTION critical_alerts_seen_once()")
    op.execute("GRANT UPDATE (seen_in_app_at, seen_in_app_by) ON critical_alerts TO network_app")
    op.drop_constraint("ck_critical_alerts_role", "critical_alerts", type_="check")
    op.create_check_constraint("ck_critical_alerts_role", "critical_alerts", ROLES_NEW)
    op.execute(f"ALTER TABLE critical_alerts ADD CONSTRAINT ck_critical_alerts_role_kind CHECK ({ROLE_KIND}) NOT VALID")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    bind = op.get_bind()
    operator = bind.execute(sa.text("SELECT count(*) FROM critical_alerts WHERE acknowledged_role = 'OPERATOR'")
                            ).scalar_one()
    if operator:
        raise RuntimeError(f"{operator} critical alerts were closed by the operator (role OPERATOR, added in 0047); "
                           "reset the dev volume to go below 0047")
    op.drop_constraint("ck_critical_alerts_role_kind", "critical_alerts", type_="check")
    op.drop_constraint("ck_critical_alerts_role", "critical_alerts", type_="check")
    op.create_check_constraint("ck_critical_alerts_role", "critical_alerts", ROLES_OLD)
    op.execute("REVOKE UPDATE (seen_in_app_at, seen_in_app_by) ON critical_alerts FROM network_app")
    op.execute("DROP TRIGGER trg_critical_alerts_seen_once ON critical_alerts")
    op.execute("DROP FUNCTION critical_alerts_seen_once()")
    op.drop_constraint("ck_critical_alerts_seen", "critical_alerts", type_="check")
    op.drop_column("critical_alerts", "seen_in_app_by")
    op.drop_column("critical_alerts", "seen_in_app_at")

    op.execute("REVOKE UPDATE ON phone_text_holds FROM network_app")
    op.execute("GRANT UPDATE (held_count, summary_sent_at, phone_digest, phone_encrypted, hmac_key_fp, enc_key_fp) "
               "ON phone_text_holds TO network_app")
    op.execute("DROP TRIGGER trg_phone_text_holds_legal ON phone_text_holds")
    op.execute("DROP FUNCTION phone_text_holds_legal()")
    # Holds of several senders for one phone and day cannot keep the old (phone, day) key: the downgrade keeps the
    # rows (append-only history) only when that is possible.
    clash = bind.execute(sa.text("SELECT count(*) FROM (SELECT 1 FROM phone_text_holds GROUP BY phone_digest, held_on "
                                 "HAVING count(*) > 1) x")).scalar_one()
    if clash:
        raise RuntimeError(f"{clash} phone/day pairs have held texts from several senders; reset the dev volume to go "
                           "below 0047")
    op.drop_constraint("uq_phone_text_holds_sender_phone_day", "phone_text_holds", type_="unique")
    op.create_unique_constraint("uq_phone_text_holds_phone_day", "phone_text_holds", ["phone_digest", "held_on"])
    op.drop_column("phone_text_holds", "unreadable_at")
    op.drop_column("phone_text_holds", "sender_member_id")

    op.drop_constraint("ck_outgoing_messages_patient_sender", "outgoing_messages", type_="check")
    op.drop_index("ix_outgoing_messages_dest_sender", "outgoing_messages")
    op.drop_column("outgoing_messages", "sender_member_id")
    op.drop_index("ix_orders_sender_phone_created", "orders")
    op.execute("ALTER TYPE abha_agreement_channel RENAME VALUE 'ORDER_PHONE_LINK' TO 'PATIENT_LINK'")
    # The added enum values SELF_ONLY and REMINDER_HELD stay (PostgreSQL cannot drop one); a catalogue row on SELF_ONLY
    # would still load (the old code reads it as an unknown rule) — reset the dev volume after going below 0047.
