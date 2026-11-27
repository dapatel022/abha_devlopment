"""Plan 05 review round 3 (rulings J-1, J-2, J-3, J-8; security M-1, M-2).

- J-2: ``outgoing_messages.app_action`` — the text was caused by a FAMILY APP's own action (create, resend, lab choice,
  cancel). The app's daily text budget counts only these (a code the phone holder asks for never counts). Frozen: the
  service role has no UPDATE on it and the trigger keeps it.
- J-1: order event ``TEXT_SUPPRESSED`` with reason ``APP_TEXT_BUDGET`` — the app's cancel went through at its budget,
  without its "cancelled" text.
- Security M-1: a redaction BLANKS the body (NULL = the fixed marker, never a new text), and only of a text that held a
  link, code or OTP and has been delivered (or is delivered in the same update: the provider path). A blank body is never
  filled again. ``ck_outgoing_messages_body_or_redacted``: a body is NULL only when redacted.
- J-3: ``phone_text_hold_orders`` — which orders a held routine text was about, so the morning summary gives each order
  an instruction that works in its state at summary time (append-only for the service role).
- J-8: ``phone_text_holds.summary_attempts`` — failed summary attempts of a group (it is retried; stamped unreadable only
  after 5). The count only grows for the service role; only the OWNER clears an unreadable stamp (and resets the count).
- Security M-2: every trigger function of 0043-0051 runs with a FIXED ``search_path`` (``pg_catalog, public, pg_temp`` —
  pg_temp last, so a temporary table can never shadow ``key_fingerprints``), and the rewritten functions name their
  tables with the schema.

Revision ID: 0051_family_round3
Revises: 0050_current_key_fingerprint
"""
import importlib.util
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0051_family_round3"
down_revision = "0050_current_key_fingerprint"
branch_labels = None
depends_on = None

#: The templates whose bodies held a live link, code or OTP (app.messaging.templates.SECRET_TEMPLATES on 2026-11-28).
#: tests/test_plan05_round3.py tries EVERY template against the database (DONT-DO #56): the two lists cannot drift apart
#: unnoticed.
SECRET = ("CONTACT_CHANGE", "CRITICAL_RESULT_PATIENT", "KEY_CLAIM", "MEMBER_INVITE", "ORDER_CHOOSE_AGAIN", "ORDER_CODE",
          "ORDER_LINK", "ORDER_REMINDER", "ORDER_SENT", "OTP", "RESULT_CORRECTED", "RESULT_READY", "STAFF_INVITE")
_SECRET = ", ".join(f"'{t}'" for t in SECRET)
SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"
#: Trigger functions given the fixed search_path without being rewritten here (security M-2).
OTHER_FUNCTIONS = ("orders_family_facts_frozen()", "critical_alerts_seen_once()", "outgoing_messages_patient_sender()",
                   "patients_relationship_frozen()")

_CURRENT = ("EXISTS (SELECT 1 FROM public.key_fingerprints k WHERE k.fingerprint = NEW.{col} AND k.key_kind = '{kind}' "
            "AND k.is_current) AND NOT EXISTS (SELECT 1 FROM public.key_fingerprints k WHERE k.fingerprint = OLD.{col} "
            "AND k.key_kind = '{kind}' AND k.is_current)")
_NOW = "a key rotation goes only to the current key fingerprint, from one that is not current"


def _fp_rules() -> str:
    return f"""
        IF NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND NOT ({_CURRENT.format(col="hmac_key_fp", kind="HMAC")}) THEN
            RAISE EXCEPTION '{_NOW} (HMAC)' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp
                AND NOT ({_CURRENT.format(col="enc_key_fp", kind="ENCRYPTION")}) THEN
            RAISE EXCEPTION '{_NOW} (encryption)' USING ERRCODE = 'check_violation';
        END IF;"""


OUTGOING_LEGAL = f"""
    CREATE OR REPLACE FUNCTION public.outgoing_messages_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
    BEGIN
        IF NEW.id IS DISTINCT FROM OLD.id OR NEW.template IS DISTINCT FROM OLD.template
                OR NEW.channel IS DISTINCT FROM OLD.channel OR NEW.created_at IS DISTINCT FROM OLD.created_at
                OR NEW.sender_member_id IS DISTINCT FROM OLD.sender_member_id
                OR NEW.clinic_member_id IS DISTINCT FROM OLD.clinic_member_id
                OR NEW.app_action IS DISTINCT FROM OLD.app_action
                OR NEW.destination_mask IS DISTINCT FROM OLD.destination_mask THEN
            RAISE EXCEPTION 'a sent text keeps its sender, clinic, cause, template, channel, time and destination'
                USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.status = 'DELIVERED' AND NEW.status IS DISTINCT FROM OLD.status THEN
            RAISE EXCEPTION 'a delivered text stays delivered' USING ERRCODE = 'check_violation';
        END IF;
        IF (OLD.delivered_at IS NOT NULL AND NEW.delivered_at IS DISTINCT FROM OLD.delivered_at)
                OR (OLD.provider IS NOT NULL AND NEW.provider IS DISTINCT FROM OLD.provider) THEN
            RAISE EXCEPTION 'delivery is recorded once' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.redacted_at IS NOT NULL AND NEW.redacted_at IS DISTINCT FROM OLD.redacted_at THEN
            RAISE EXCEPTION 'a redaction stamp is set once' USING ERRCODE = 'check_violation';
        END IF;
        -- Security M-1: a redaction blanks the body of a delivered text that held a link, code or OTP — nothing else.
        IF OLD.redacted_at IS NULL AND NEW.redacted_at IS NOT NULL THEN
            IF NEW.body_encrypted IS NOT NULL THEN
                RAISE EXCEPTION 'a redaction blanks the body; it never writes a new one' USING ERRCODE = 'check_violation';
            END IF;
            IF NEW.status IS DISTINCT FROM 'DELIVERED' THEN
                RAISE EXCEPTION 'only a delivered text is redacted' USING ERRCODE = 'check_violation';
            END IF;
            IF OLD.template::text NOT IN ({_SECRET}) THEN
                RAISE EXCEPTION 'only a text that held a link, code or OTP is redacted' USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        IF OLD.body_encrypted IS NULL AND NEW.body_encrypted IS NOT NULL THEN
            RAISE EXCEPTION 'a blanked body stays blank' USING ERRCODE = 'check_violation';
        END IF;{_fp_rules()}
        IF (NEW.destination_digest IS DISTINCT FROM OLD.destination_digest
                AND NEW.hmac_key_fp IS NOT DISTINCT FROM OLD.hmac_key_fp)
                OR (NEW.destination_encrypted IS DISTINCT FROM OLD.destination_encrypted
                    AND NEW.hmac_key_fp IS NOT DISTINCT FROM OLD.hmac_key_fp
                    AND NEW.enc_key_fp IS NOT DISTINCT FROM OLD.enc_key_fp) THEN
            RAISE EXCEPTION 'the destination changes only with a key rotation' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.body_encrypted IS DISTINCT FROM OLD.body_encrypted
                AND NOT (OLD.redacted_at IS NULL AND NEW.redacted_at IS NOT NULL)
                AND NEW.hmac_key_fp IS NOT DISTINCT FROM OLD.hmac_key_fp
                AND NEW.enc_key_fp IS NOT DISTINCT FROM OLD.enc_key_fp THEN
            RAISE EXCEPTION 'the body changes only by redaction or a key rotation' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""

HOLDS_LEGAL = f"""
    CREATE OR REPLACE FUNCTION public.phone_text_holds_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
    DECLARE
        by_owner boolean := current_user = (SELECT t.tableowner FROM pg_catalog.pg_tables t
                                            WHERE t.schemaname = 'public' AND t.tablename = 'phone_text_holds');
    BEGIN
        IF NEW.id IS DISTINCT FROM OLD.id OR NEW.held_on IS DISTINCT FROM OLD.held_on
                OR NEW.phone_mask IS DISTINCT FROM OLD.phone_mask
                OR NEW.sender_member_id IS DISTINCT FROM OLD.sender_member_id
                OR NEW.clinic_member_id IS DISTINCT FROM OLD.clinic_member_id
                OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            RAISE EXCEPTION 'a held-text row keeps its phone, day, sender and clinic' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.held_count < OLD.held_count THEN
            RAISE EXCEPTION 'the held count only grows' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.summary_sent_at IS NOT NULL AND NEW.summary_sent_at IS DISTINCT FROM OLD.summary_sent_at THEN
            RAISE EXCEPTION 'a summary stamp is set once' USING ERRCODE = 'check_violation';
        END IF;
        -- J-8: failed attempts only grow; the OWNER's clear resets them to 0.
        IF NEW.summary_attempts < OLD.summary_attempts AND NOT (by_owner AND NEW.summary_attempts = 0) THEN
            RAISE EXCEPTION 'the failed summary attempts only grow' USING ERRCODE = 'check_violation';
        END IF;
        -- J-8: an unreadable stamp is set once; only the OWNER clears it (python -m app.cli clear-unreadable-holds).
        IF OLD.unreadable_at IS NOT NULL AND NEW.unreadable_at IS DISTINCT FROM OLD.unreadable_at
                AND NOT (by_owner AND NEW.unreadable_at IS NULL) THEN
            RAISE EXCEPTION 'an unreadable stamp is set once; only the owner clears it' USING ERRCODE = 'check_violation';
        END IF;
        -- Data M-6: only the summary sweep's failure path stamps a row unreadable (its transaction-local mark names the
        -- row), and never a row whose summary went out.
        IF OLD.unreadable_at IS NULL AND NEW.unreadable_at IS NOT NULL
                AND (OLD.summary_sent_at IS NOT NULL
                     OR coalesce(current_setting('app.unreadable_hold', true), '') <> OLD.id::text) THEN
            RAISE EXCEPTION 'only the summary sweep marks a held-text row unreadable' USING ERRCODE = 'check_violation';
        END IF;{_fp_rules()}
        IF (NEW.phone_digest IS DISTINCT FROM OLD.phone_digest AND NEW.hmac_key_fp IS NOT DISTINCT FROM OLD.hmac_key_fp)
                OR (NEW.phone_encrypted IS DISTINCT FROM OLD.phone_encrypted
                    AND NEW.hmac_key_fp IS NOT DISTINCT FROM OLD.hmac_key_fp
                    AND NEW.enc_key_fp IS NOT DISTINCT FROM OLD.enc_key_fp) THEN
            RAISE EXCEPTION 'the protected phone changes only with a key rotation' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""


def _migration_0050():
    """The 0050 module (its trigger texts are restored by the downgrade)."""
    path = Path(__file__).with_name("0050_current_key_fingerprint.py")
    spec = importlib.util.spec_from_file_location("migration_0050", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def upgrade() -> None:
    # ---- J-1: the suppressed "cancelled" text is an order event
    op.execute("ALTER TYPE order_event_kind ADD VALUE IF NOT EXISTS 'TEXT_SUPPRESSED'")
    op.execute("ALTER TYPE order_event_reason ADD VALUE IF NOT EXISTS 'APP_TEXT_BUDGET'")

    # ---- J-2 + security M-1: sent texts
    op.add_column("outgoing_messages", sa.Column("app_action", sa.Boolean(), nullable=False,
                                                 server_default=sa.text("false")))
    op.alter_column("outgoing_messages", "body_encrypted", nullable=True)
    op.create_check_constraint("ck_outgoing_messages_body_or_redacted", "outgoing_messages",
                               "body_encrypted IS NOT NULL OR redacted_at IS NOT NULL")
    op.execute(OUTGOING_LEGAL)

    # ---- J-8: failed summary attempts (the service role may raise the count)
    op.add_column("phone_text_holds", sa.Column("summary_attempts", sa.Integer(), nullable=False,
                                                server_default=sa.text("0")))
    op.create_check_constraint("ck_phone_text_holds_attempts", "phone_text_holds", "summary_attempts >= 0")
    op.execute("GRANT UPDATE (summary_attempts) ON phone_text_holds TO network_app")
    op.execute(HOLDS_LEGAL)

    # ---- J-3: which orders a held text was about (append-only for the service role)
    op.create_table(
        "phone_text_hold_orders",
        sa.Column("hold_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("phone_text_holds.id", ondelete="RESTRICT"),
                  primary_key=True),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("orders.id", ondelete="RESTRICT"),
                  primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON phone_text_hold_orders FROM network_app")

    # ---- security M-2: a fixed search_path for every other plan-05 trigger function
    for function in OTHER_FUNCTIONS:
        op.execute(f"ALTER FUNCTION public.{function} {SEARCH_PATH}")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    bind = op.get_bind()
    # Backstop (the data check runs in alembic/env.py BEFORE the first step, J-7).
    blank = bind.execute(sa.text("SELECT count(*) FROM outgoing_messages WHERE body_encrypted IS NULL")).scalar_one()
    if blank:
        raise RuntimeError(f"{blank} redacted texts have a blank body; reset the dev volume to go below 0051")
    for function in OTHER_FUNCTIONS:
        op.execute(f"ALTER FUNCTION public.{function} RESET search_path")
    op.drop_table("phone_text_hold_orders")
    m0050 = _migration_0050()
    op.execute(m0050.holds_legal(m0050._CURRENT, m0050._NOW))
    op.execute("ALTER FUNCTION public.phone_text_holds_legal() RESET search_path")
    op.drop_constraint("ck_phone_text_holds_attempts", "phone_text_holds", type_="check")
    op.drop_column("phone_text_holds", "summary_attempts")
    op.execute(m0050.outgoing_legal(m0050._CURRENT, m0050._NOW))
    op.execute("ALTER FUNCTION public.outgoing_messages_legal() RESET search_path")
    op.drop_constraint("ck_outgoing_messages_body_or_redacted", "outgoing_messages", type_="check")
    op.alter_column("outgoing_messages", "body_encrypted", nullable=False)
    op.drop_column("outgoing_messages", "app_action")
    # The added enum values TEXT_SUPPRESSED and APP_TEXT_BUDGET stay (PostgreSQL cannot drop one); no row uses them
    # once the guard has refused a downgrade over such rows.
