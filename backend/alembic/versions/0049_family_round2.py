"""Plan 05 review round 2 (rulings H-1, H-2, H-5; security M-1; data M-5, M-6).

- Security M-1: ``key_fingerprints`` — the PII key fingerprints the OWNER registered (``python -m app.cli
  register-key-fingerprints``, owner credentials). A held-text row or a sent text may change its key fingerprint only to
  a registered one, so a "rotation" with forged fingerprints can no longer redirect a row to another phone. The service
  role may read the table, never write it.
- H-1: ``outgoing_messages.clinic_member_id`` and ``phone_text_holds.clinic_member_id`` — the clinic an EHR app's order
  was placed for. Budgets and holds are per (sender, clinic, phone): two clinics behind one EHR never share one.
  A clinic's own texts carry its own id (older rows of clinic senders are filled in; older EHR texts stay NULL).
- H-5 (DONT-DO #53 repeat): the service role may UPDATE only what the code writes on ``outgoing_messages`` (delivery,
  redaction, key rotation); ``trg_outgoing_messages_legal`` keeps sender, clinic, template, channel, creation time and
  mask; the destination changes only with a registered key; the body only by redaction (stamp set once, with a new
  body) or a key rotation; a delivered text stays delivered. Rows written before 0047 (no sender) pass unchanged.
- H-2: ``patients.family_relationship`` — a family patient's relationship is fixed by its first order (filled in from
  it, then frozen by ``trg_patients_relationship_frozen``); an order carries its patient's relationship (foreign key
  on (patient_id, family_relationship)); one SELF patient per (app, account) (``uq_patients_one_self``).
- Data M-6: a held-text row is stamped unreadable only by the summary sweep's own failure path (a transaction-local mark
  naming the row); the trigger also checks registered fingerprints and keeps the clinic.
- Data M-5: ``ck_critical_alerts_role_kind`` is VALIDATED (it was NOT VALID); refused with a plain message if a row
  breaks it (reset the dev volume).

Revision ID: 0049_family_round2
Revises: 0048_new_texts_name_sender
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0049_family_round2"
down_revision = "0048_new_texts_name_sender"
branch_labels = None
depends_on = None

_KNOWN = "EXISTS (SELECT 1 FROM key_fingerprints k WHERE k.fingerprint = {fp} AND k.key_kind = '{kind}')"

OUTGOING_LEGAL = f"""
    CREATE FUNCTION outgoing_messages_legal() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.id IS DISTINCT FROM OLD.id OR NEW.template IS DISTINCT FROM OLD.template
                OR NEW.channel IS DISTINCT FROM OLD.channel OR NEW.created_at IS DISTINCT FROM OLD.created_at
                OR NEW.sender_member_id IS DISTINCT FROM OLD.sender_member_id
                OR NEW.clinic_member_id IS DISTINCT FROM OLD.clinic_member_id
                OR NEW.destination_mask IS DISTINCT FROM OLD.destination_mask THEN
            RAISE EXCEPTION 'a sent text keeps its sender, clinic, template, channel, time and destination'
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
        IF OLD.redacted_at IS NULL AND NEW.redacted_at IS NOT NULL
                AND NEW.body_encrypted IS NOT DISTINCT FROM OLD.body_encrypted THEN
            RAISE EXCEPTION 'a redaction replaces the body' USING ERRCODE = 'check_violation';
        END IF;
        -- Key rotation (security M-1): only to a fingerprint the owner registered.
        IF NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND NOT {_KNOWN.format(fp="NEW.hmac_key_fp", kind="HMAC")} THEN
            RAISE EXCEPTION 'not a registered HMAC key fingerprint' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp
                AND NOT {_KNOWN.format(fp="NEW.enc_key_fp", kind="ENCRYPTION")} THEN
            RAISE EXCEPTION 'not a registered encryption key fingerprint' USING ERRCODE = 'check_violation';
        END IF;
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
    CREATE OR REPLACE FUNCTION phone_text_holds_legal() RETURNS trigger LANGUAGE plpgsql AS $$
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
        IF OLD.unreadable_at IS NOT NULL AND NEW.unreadable_at IS DISTINCT FROM OLD.unreadable_at THEN
            RAISE EXCEPTION 'an unreadable stamp is set once' USING ERRCODE = 'check_violation';
        END IF;
        -- Data M-6: only the summary sweep's failure path stamps a row unreadable (its transaction-local mark names the
        -- row), and only a row whose summary has not gone out.
        IF OLD.unreadable_at IS NULL AND NEW.unreadable_at IS NOT NULL
                AND (OLD.summary_sent_at IS NOT NULL
                     OR coalesce(current_setting('app.unreadable_hold', true), '') <> OLD.id::text) THEN
            RAISE EXCEPTION 'only the summary sweep marks a held-text row unreadable' USING ERRCODE = 'check_violation';
        END IF;
        -- Security M-1: a key rotation, to a registered fingerprint only.
        IF NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND NOT {_KNOWN.format(fp="NEW.hmac_key_fp", kind="HMAC")} THEN
            RAISE EXCEPTION 'not a registered HMAC key fingerprint' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp
                AND NOT {_KNOWN.format(fp="NEW.enc_key_fp", kind="ENCRYPTION")} THEN
            RAISE EXCEPTION 'not a registered encryption key fingerprint' USING ERRCODE = 'check_violation';
        END IF;
        IF (NEW.phone_digest IS DISTINCT FROM OLD.phone_digest AND NEW.hmac_key_fp IS NOT DISTINCT FROM OLD.hmac_key_fp)
                OR (NEW.phone_encrypted IS DISTINCT FROM OLD.phone_encrypted
                    AND NEW.hmac_key_fp IS NOT DISTINCT FROM OLD.hmac_key_fp
                    AND NEW.enc_key_fp IS NOT DISTINCT FROM OLD.enc_key_fp) THEN
            RAISE EXCEPTION 'the protected phone changes only with a key rotation' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""

#: The 0047 text of the holds trigger (restored by the downgrade).
HOLDS_LEGAL_0047 = """
    CREATE OR REPLACE FUNCTION phone_text_holds_legal() RETURNS trigger LANGUAGE plpgsql AS $$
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
        IF (NEW.phone_digest IS DISTINCT FROM OLD.phone_digest AND NEW.hmac_key_fp IS NOT DISTINCT FROM OLD.hmac_key_fp)
                OR (NEW.phone_encrypted IS DISTINCT FROM OLD.phone_encrypted
                    AND NEW.hmac_key_fp IS NOT DISTINCT FROM OLD.hmac_key_fp
                    AND NEW.enc_key_fp IS NOT DISTINCT FROM OLD.enc_key_fp) THEN
            RAISE EXCEPTION 'the protected phone changes only with a key rotation' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""

RELATIONSHIP_FROZEN = """
    CREATE FUNCTION patients_relationship_frozen() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.family_relationship IS DISTINCT FROM OLD.family_relationship THEN
            RAISE EXCEPTION 'a family patient keeps the relationship of its first order' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""

#: H-5: exactly what the code writes — delivery (status, provider, delivered_at), redaction (body, redacted_at) and key
#: rotation (destination digest and ciphertext, body, both fingerprints).
OUTGOING_GRANT = ("status", "provider", "delivered_at", "body_encrypted", "redacted_at", "destination_digest",
                  "destination_encrypted", "hmac_key_fp", "enc_key_fp")
ROLE_KIND_BROKEN = ("SELECT count(*) FROM critical_alerts WHERE NOT ((acknowledged_role IS NULL OR acknowledged_role "
                    "NOT IN ('LAB', 'OPERATOR') OR kind = 'NO_DOCTOR') AND (kind <> 'NO_DOCTOR' OR acknowledged_role IS "
                    "NULL OR acknowledged_role IN ('LAB', 'OPERATOR')))")


def _refuse_if(bind, sql: str, what: str) -> None:
    n = bind.execute(sa.text(sql)).scalar_one()
    if n:
        raise RuntimeError(f"{n} {what}; reset the dev volume before going to 0049 (KNOWN-BUGS NB-024)")


def upgrade() -> None:
    bind = op.get_bind()
    # ---- security M-1: registered key fingerprints (owner-written)
    op.create_table(
        "key_fingerprints",
        sa.Column("fingerprint", sa.String(16), primary_key=True),
        sa.Column("key_kind", sa.String(16), nullable=False),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("key_kind IN ('HMAC', 'ENCRYPTION')", name="ck_key_fingerprints_kind"),
    )
    op.execute("REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON key_fingerprints FROM network_app")
    op.execute("GRANT SELECT ON key_fingerprints TO network_app")

    # ---- H-1 + H-5: sent texts
    op.add_column("outgoing_messages", sa.Column("clinic_member_id", postgresql.UUID(as_uuid=True),
                                                 sa.ForeignKey("members.id", ondelete="RESTRICT"), nullable=True))
    op.execute("UPDATE outgoing_messages m SET clinic_member_id = m.sender_member_id FROM members s "
               "WHERE s.id = m.sender_member_id AND s.kind = 'CLINIC'")
    op.execute(OUTGOING_LEGAL)
    op.execute("CREATE TRIGGER trg_outgoing_messages_legal BEFORE UPDATE ON outgoing_messages FOR EACH ROW "
               "EXECUTE FUNCTION outgoing_messages_legal()")
    op.execute("REVOKE UPDATE ON outgoing_messages FROM network_app")
    op.execute(f"GRANT UPDATE ({', '.join(OUTGOING_GRANT)}) ON outgoing_messages TO network_app")

    # ---- H-1 + M-1 + data M-6: held texts
    op.add_column("phone_text_holds", sa.Column("clinic_member_id", postgresql.UUID(as_uuid=True),
                                                sa.ForeignKey("members.id", ondelete="RESTRICT"), nullable=True))
    op.drop_constraint("uq_phone_text_holds_sender_phone_day", "phone_text_holds", type_="unique")
    op.create_unique_constraint("uq_phone_text_holds_sender_phone_day", "phone_text_holds",
                                ["sender_member_id", "clinic_member_id", "phone_digest", "held_on"],
                                postgresql_nulls_not_distinct=True)
    op.execute(HOLDS_LEGAL)

    # ---- H-2: one relationship per family patient, one SELF per account
    _refuse_if(bind, "SELECT count(*) FROM (SELECT patient_id FROM orders WHERE family_relationship IS NOT NULL "
                     "GROUP BY patient_id HAVING count(DISTINCT family_relationship) > 1) x",
               "family patients have orders with different relationships")
    _refuse_if(bind, "SELECT count(*) FROM (SELECT sender_member_id, family_account_ref FROM orders "
                     "WHERE family_relationship = 'SELF' GROUP BY 1, 2 HAVING count(DISTINCT patient_id) > 1) x",
               "family accounts have more than one SELF patient")
    _refuse_if(bind, "SELECT count(*) FROM patients p WHERE p.family_account_ref IS NOT NULL AND NOT EXISTS "
                     "(SELECT 1 FROM orders o WHERE o.patient_id = p.id)",
               "family patients have no order to take their relationship from")
    op.add_column("patients", sa.Column("family_relationship",
                                        postgresql.ENUM(name="order_family_relationship", create_type=False),
                                        nullable=True))
    op.execute("UPDATE patients p SET family_relationship = (SELECT o.family_relationship FROM orders o "
               "WHERE o.patient_id = p.id ORDER BY o.created_at, o.id LIMIT 1) WHERE p.family_account_ref IS NOT NULL")
    op.create_check_constraint("ck_patients_family_relationship", "patients",
                               "(family_account_ref IS NULL) = (family_relationship IS NULL)")
    op.create_unique_constraint("uq_patients_id_relationship", "patients", ["id", "family_relationship"])
    op.create_index("uq_patients_one_self", "patients", ["owner_member_id", "family_account_ref"], unique=True,
                    postgresql_where=sa.text("family_relationship = 'SELF'"))
    op.create_foreign_key("fk_orders_patient_relationship", "orders", "patients",
                          ["patient_id", "family_relationship"], ["id", "family_relationship"], ondelete="RESTRICT")
    op.execute(RELATIONSHIP_FROZEN)
    op.execute("CREATE TRIGGER trg_patients_relationship_frozen BEFORE UPDATE ON patients FOR EACH ROW "
               "EXECUTE FUNCTION patients_relationship_frozen()")

    # ---- data M-5
    _refuse_if(bind, ROLE_KIND_BROKEN, "critical alerts were closed by a role their kind does not allow")
    op.execute("ALTER TABLE critical_alerts VALIDATE CONSTRAINT ck_critical_alerts_role_kind")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    bind = op.get_bind()
    # A VALIDATED check cannot be marked NOT VALID again; dropping and re-adding it NOT VALID restores 0047's state.
    check = bind.execute(sa.text("SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                                 "WHERE conname = 'ck_critical_alerts_role_kind'")).scalar_one()
    op.execute("ALTER TABLE critical_alerts DROP CONSTRAINT ck_critical_alerts_role_kind")
    op.execute(f"ALTER TABLE critical_alerts ADD CONSTRAINT ck_critical_alerts_role_kind {check} NOT VALID")

    op.execute("DROP TRIGGER trg_patients_relationship_frozen ON patients")
    op.execute("DROP FUNCTION patients_relationship_frozen()")
    op.drop_constraint("fk_orders_patient_relationship", "orders", type_="foreignkey")
    op.drop_index("uq_patients_one_self", "patients")
    op.drop_constraint("uq_patients_id_relationship", "patients", type_="unique")
    op.drop_constraint("ck_patients_family_relationship", "patients", type_="check")
    op.drop_column("patients", "family_relationship")

    op.execute(HOLDS_LEGAL_0047)
    # Backstop: alembic/env.py refuses this BEFORE the first step (review round 3, J-7).
    clash = bind.execute(sa.text("SELECT count(*) FROM (SELECT 1 FROM phone_text_holds GROUP BY sender_member_id, "
                                 "phone_digest, held_on HAVING count(*) > 1) x")).scalar_one()
    if clash:
        raise RuntimeError(f"{clash} sender/phone/day groups have held texts for several clinics; reset the dev volume "
                           "to go below 0049")
    op.drop_constraint("uq_phone_text_holds_sender_phone_day", "phone_text_holds", type_="unique")
    op.create_unique_constraint("uq_phone_text_holds_sender_phone_day", "phone_text_holds",
                                ["sender_member_id", "phone_digest", "held_on"])
    op.drop_column("phone_text_holds", "clinic_member_id")

    op.execute("DROP TRIGGER trg_outgoing_messages_legal ON outgoing_messages")
    op.execute("DROP FUNCTION outgoing_messages_legal()")
    op.execute("GRANT UPDATE ON outgoing_messages TO network_app")
    op.drop_column("outgoing_messages", "clinic_member_id")

    op.drop_table("key_fingerprints")
