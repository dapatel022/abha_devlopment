"""Plan 05 review round 2, automated security review S-2: a rotation goes only TO the current key, FROM a key that is not.

0049 let a held-text row or a sent text change its key fingerprint to ANY registered one — retired ones included — so a
compromised service role could bounce a row between an old key and the current key and, at every move, swap in another
row's encrypted phone and digest (a text redirected). Now:
- ``key_fingerprints.is_current``: ONE current fingerprint per key kind (unique partial index); the owner's
  ``register-key-fingerprints`` sets it.
- The triggers allow a fingerprint change only TO the current fingerprint of its kind and only FROM one that is not
  current. A row on the current key keeps its digest, ciphertext and fingerprints until the next rotation.
- Remaining gap (KNOWN-BUGS NB-025, carry-forward): a row still on the OLD key during a rotation window can be moved once
  to the current key with another row's ciphertext. The full fix binds the ciphertext to the row id (AEAD associated
  data).

Revision ID: 0050_current_key_fingerprint
Revises: 0049_family_round2
"""
import sqlalchemy as sa

from alembic import op

revision = "0050_current_key_fingerprint"
down_revision = "0049_family_round2"
branch_labels = None
depends_on = None

#: 0049's rule: any registered fingerprint.
_REGISTERED = "EXISTS (SELECT 1 FROM key_fingerprints k WHERE k.fingerprint = NEW.{col} AND k.key_kind = '{kind}')"
#: S-2: to the CURRENT fingerprint of the kind, from one that is not current.
_CURRENT = ("EXISTS (SELECT 1 FROM key_fingerprints k WHERE k.fingerprint = NEW.{col} AND k.key_kind = '{kind}' "
            "AND k.is_current) AND NOT EXISTS (SELECT 1 FROM key_fingerprints k WHERE k.fingerprint = OLD.{col} "
            "AND k.key_kind = '{kind}' AND k.is_current)")


def _fp_rules(rule: str, message: str) -> str:
    return f"""
        IF NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND NOT ({rule.format(col="hmac_key_fp", kind="HMAC")}) THEN
            RAISE EXCEPTION '{message} (HMAC)' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp
                AND NOT ({rule.format(col="enc_key_fp", kind="ENCRYPTION")}) THEN
            RAISE EXCEPTION '{message} (encryption)' USING ERRCODE = 'check_violation';
        END IF;"""


def outgoing_legal(rule: str, message: str) -> str:
    return f"""
    CREATE OR REPLACE FUNCTION outgoing_messages_legal() RETURNS trigger LANGUAGE plpgsql AS $$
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
        END IF;{_fp_rules(rule, message)}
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


def holds_legal(rule: str, message: str) -> str:
    return f"""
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
        IF OLD.unreadable_at IS NULL AND NEW.unreadable_at IS NOT NULL
                AND (OLD.summary_sent_at IS NOT NULL
                     OR coalesce(current_setting('app.unreadable_hold', true), '') <> OLD.id::text) THEN
            RAISE EXCEPTION 'only the summary sweep marks a held-text row unreadable' USING ERRCODE = 'check_violation';
        END IF;{_fp_rules(rule, message)}
        IF (NEW.phone_digest IS DISTINCT FROM OLD.phone_digest AND NEW.hmac_key_fp IS NOT DISTINCT FROM OLD.hmac_key_fp)
                OR (NEW.phone_encrypted IS DISTINCT FROM OLD.phone_encrypted
                    AND NEW.hmac_key_fp IS NOT DISTINCT FROM OLD.hmac_key_fp
                    AND NEW.enc_key_fp IS NOT DISTINCT FROM OLD.enc_key_fp) THEN
            RAISE EXCEPTION 'the protected phone changes only with a key rotation' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""


_NOW = "a key rotation goes only to the current key fingerprint, from one that is not current"
_THEN = "not a registered key fingerprint"


def upgrade() -> None:
    op.add_column("key_fingerprints", sa.Column("is_current", sa.Boolean(), nullable=False,
                                                server_default=sa.text("false")))
    op.create_index("uq_key_fingerprints_current", "key_fingerprints", ["key_kind"], unique=True,
                    postgresql_where=sa.text("is_current"))
    op.execute(outgoing_legal(_CURRENT, _NOW))
    op.execute(holds_legal(_CURRENT, _NOW))


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute(outgoing_legal(_REGISTERED, _THEN))
    op.execute(holds_legal(_REGISTERED, _THEN))
    op.drop_index("uq_key_fingerprints_current", "key_fingerprints")
    op.drop_column("key_fingerprints", "is_current")
