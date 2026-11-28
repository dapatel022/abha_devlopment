"""Plan 06 security review C-6: an ABHA verification attempt is CLAIMED atomically before its code goes to ABDM
(``otp_submitted_at``, set once, only while the attempt is open; the txnId can no longer be set after a claim), so two
concurrent submissions never both reach ABDM.

Revision ID: 0059_abha_attempt_claim
Revises: 0058_abdm_callback_tokens
"""
import importlib.util
import pathlib

import sqlalchemy as sa

from alembic import op

revision = "0059_abha_attempt_claim"
down_revision = "0058_abdm_callback_tokens"
branch_labels = None
depends_on = None


def _v57():
    spec = importlib.util.spec_from_file_location("migration_0057", pathlib.Path(__file__).with_name("0057_abdm.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


V57 = _v57()
ATTEMPT_TXN = ("(OLD.txn_encrypted IS NULL AND OLD.closed_at IS NULL AND NEW.closed_at IS NULL "
               "AND OLD.otp_submitted_at IS NULL) OR (NEW.txn_encrypted IS NULL AND NEW.closed_at IS NOT NULL)")
ATTEMPTS_LEGAL = V57.function("abha_verification_attempts_legal", V57.frozen_except(
    ("txn_encrypted", "abha_address_digest", "abha_address_encrypted", "hmac_key_fp", "enc_key_fp", "closed_at",
     "close_reason", "otp_requested_at", "otp_submitted_at"),
    "a verification attempt keeps its order, method and expiry") + f"""
        IF OLD.closed_at IS NOT NULL AND (NEW.closed_at IS DISTINCT FROM OLD.closed_at
                OR NEW.close_reason IS DISTINCT FROM OLD.close_reason) THEN
            {V57._raise("an attempt is closed once")}
        END IF;
        IF (NEW.closed_at IS NULL) <> (NEW.close_reason IS NULL) THEN
            {V57._raise("an attempt is closed with its reason")}
        END IF;
        IF OLD.otp_requested_at IS NOT NULL AND NEW.otp_requested_at IS DISTINCT FROM OLD.otp_requested_at THEN
            {V57._raise("a code request is recorded once")}
        END IF;
        IF NEW.otp_submitted_at IS DISTINCT FROM OLD.otp_submitted_at
                AND (OLD.otp_submitted_at IS NOT NULL OR OLD.closed_at IS NOT NULL) THEN
            {V57._raise("an attempt's code is submitted once, while the attempt is open")}
        END IF;""" + V57.rotation_rules(V57.ADDRESS, ("txn_encrypted",), allow={"txn_encrypted": ATTEMPT_TXN}).replace(
        "IF NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND NOT",
        "IF OLD.hmac_key_fp IS NOT NULL AND NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND NOT").replace(
        "IF NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp AND NOT",
        "IF OLD.enc_key_fp IS NOT NULL AND NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp AND NOT"))


def upgrade() -> None:
    op.add_column("abha_verification_attempts", sa.Column("otp_submitted_at", sa.DateTime(timezone=True),
                                                          nullable=True))
    op.execute(ATTEMPTS_LEGAL)
    op.execute("GRANT UPDATE (otp_submitted_at) ON abha_verification_attempts TO network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute(V57.ATTEMPTS_LEGAL)
    op.drop_column("abha_verification_attempts", "otp_submitted_at")
