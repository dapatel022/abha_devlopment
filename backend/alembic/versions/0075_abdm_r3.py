"""Plan 06 review round 3 — the database's own lines for this round's fixes (fix list S-1, spec M-1; security M-2, M-3,
the second half of M-10; data M-2). Every write the code makes and every older row are allowed (DONT-DO #92).

- S-1: ``abdm_care_contexts`` may move to WRONG_PATIENT from any state (terminal; ``linked_at`` is kept) — the
  one-per-(order, lab) rule now holds among care contexts that are NOT wrong-patient (a partial unique index), so the
  right ABHA links to a NEW care context. ``abha_binding_releases`` (append-only): a binding verification set aside —
  by the sender's correction before anything was linked, or by the operator's wrong-ABHA route — with a reason code;
  a release names a BINDING verification of its own order.
- Spec M-1: a FAMILY_APP answer records the APP's question version (``FAMILY_APP_UNSPECIFIED`` or
  ``FAMILY_APP_ABHA_Q1``); a NEW FAMILY_APP row with our ABHA_Q1 is refused (older rows keep it, the CHECK allows them).
- Security M-2: an ABHA_HOLDER_OTP answer cites a verification made through the PATIENT's own route
  (``patient_session_id`` set).
- Security M-3: 0070's key-rotation exception requires the new HMAC fingerprint to be a REGISTERED current one.
- Security M-10 (second half): a replay-store row expiring more than 3 hours ahead is refused (the code's longest is
  60 s + 2 × the token's maximum lifetime (≤ 3600 s, a setting bounded at start) + leeway (≤ 300 s) + 300 s < 3 h).
- Data M-2: ``abha_verification_attempts.abha_encrypted`` — the patient-named ABHA number's ciphertext beside its keyed
  digest, so the key rotation re-keys the digest (the attempt guard lets both change only with a rotation).

Revision ID: 0075_abdm_r3
Revises: 0074_abdm_r3_values
"""
import importlib.util
import pathlib

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0075_abdm_r3"
down_revision = "0074_abdm_r3_values"
branch_labels = None
depends_on = None

SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, pathlib.Path(__file__).with_name(file))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


V57 = _load("migration_0057", "0057_abdm.py")
V59 = _load("migration_0059", "0059_abha_attempt_claim.py")
V68 = _load("migration_0068", "0068_abdm_r2_agreements.py")
V70 = _load("migration_0070", "0070_abdm_r2_correction.py")


def _raise(message: str) -> str:
    return V57._raise(message)


# ---------------------------------------------------------------------------------------------- care contexts (S-1)
CC_MOVES = {state: (*moves, "WRONG_PATIENT") for state, moves in V57.CC_MOVES.items()} | {"WRONG_PATIENT": ()}
_OLD_CC_MOVES = V57.transitions("state", V57.CC_MOVES, "not an allowed care-context state change")
_NEW_CC_MOVES = V57.transitions("state", CC_MOVES, "not an allowed care-context state change")
_OLD_LINKED = ("IF (NEW.state = 'LINKED') IS DISTINCT FROM (NEW.linked_at IS NOT NULL)\n"
               "                OR (OLD.linked_at IS NOT NULL AND NEW.linked_at IS DISTINCT FROM OLD.linked_at) THEN")
_NEW_LINKED = ("IF (NEW.state = 'LINKED' AND NEW.linked_at IS NULL)\n"
               "                OR (NEW.state::text NOT IN ('LINKED', 'WRONG_PATIENT') AND NEW.linked_at IS NOT NULL)\n"
               "                OR (OLD.linked_at IS NOT NULL AND NEW.linked_at IS DISTINCT FROM OLD.linked_at) THEN")
for _part in (_OLD_CC_MOVES, _OLD_LINKED):
    assert _part in V57.CARE_CONTEXTS_LEGAL, _part
CARE_CONTEXTS_LEGAL = V57.CARE_CONTEXTS_LEGAL.replace(_OLD_CC_MOVES, _NEW_CC_MOVES).replace(_OLD_LINKED, _NEW_LINKED)

RELEASES_INSERT = f"""
CREATE OR REPLACE FUNCTION public.abha_binding_releases_insert() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
BEGIN
    NEW.released_at := pg_catalog.clock_timestamp();
    IF NOT EXISTS (SELECT 1 FROM public.abha_verifications v WHERE v.id = NEW.verification_id
                   AND v.order_id = NEW.order_id
                   AND v.method::text IN ('M1_ABHA_NUMBER_OTP', 'M1_ABHA_ADDRESS_OTP', 'ABDM_LOGIN_DISCOVERY')) THEN
        {_raise("a release names a binding verification of its own order (plan 06 review round 3, S-1)")}
    END IF;
    RETURN NEW;
END $$"""

# ---------------------------------------------------------------------------------------------- agreements
FAMILY_VERSIONS = ("FAMILY_APP_UNSPECIFIED", "FAMILY_APP_ABHA_Q1")
QUESTION_CHECK = ("question_version IN ('ABHA_Q1', 'ABDM_PHR_LINK_1', 'FAMILY_APP_UNSPECIFIED', 'FAMILY_APP_ABHA_Q1') "
                  "AND (channel = 'ABDM_PHR_LINK') = (question_version = 'ABDM_PHR_LINK_1') "
                  "AND (question_version NOT LIKE 'FAMILY_APP%' OR channel = 'FAMILY_APP')")
AGREEMENTS_R3 = f"""
CREATE OR REPLACE FUNCTION public.abha_agreements_r3() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
BEGIN
    IF NEW.channel::text = 'FAMILY_APP' AND NEW.question_version NOT LIKE 'FAMILY_APP%' THEN
        {_raise("a family app's answer names the app's own question version (plan 06 review round 3, spec M-1)")}
    END IF;
    IF NEW.channel::text = 'ABHA_HOLDER_OTP' AND NEW.abha_verification_id IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM public.abha_verifications v
            WHERE v.id = NEW.abha_verification_id AND v.order_id = NEW.order_id
              AND v.patient_session_id IS NOT NULL) THEN
        {_raise("an ABHA holder's answer cites a verification made through the patient's own route (security M-2)")}
    END IF;
    RETURN NEW;
END $$"""

# ---------------------------------------------------------------------------------------------- orders (security M-3)
_OLD_ROTATION = "AND NEW.hmac_key_fp IS NOT DISTINCT FROM OLD.hmac_key_fp"
_NEW_ROTATION = ("AND NOT (NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND EXISTS (SELECT 1 FROM "
                 "public.key_fingerprints k WHERE k.fingerprint = NEW.hmac_key_fp AND k.key_kind = 'HMAC' "
                 "AND k.is_current))")
assert _OLD_ROTATION in V70.ORDERS_ABHA_LOCKED
ORDERS_ABHA_LOCKED = V70.ORDERS_ABHA_LOCKED.replace(_OLD_ROTATION, _NEW_ROTATION)

# ---------------------------------------------------------------------------------------------- replay store (M-10)
TOKENS_INSERT = f"""
CREATE OR REPLACE FUNCTION public.abdm_callback_tokens_seen_insert() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
AS $$
BEGIN
    IF NEW.expires_at > pg_catalog.now() + interval '3 hours' THEN
        {_raise("a remembered callback token expires within 3 hours (plan 06 review round 3, security M-10)")}
    END IF;
    RETURN NEW;
END $$"""

# ---------------------------------------------------------------------------------------------- attempts (data M-2)
ABHA_PAIR = (("abha_digest", "abha_encrypted"),)
_MUTABLE = ("txn_encrypted", "abha_address_digest", "abha_address_encrypted", "abha_digest", "abha_encrypted",
            "hmac_key_fp", "enc_key_fp", "closed_at", "close_reason", "otp_requested_at", "otp_submitted_at")
_OLD_FROZEN = V57.frozen_except(
    ("txn_encrypted", "abha_address_digest", "abha_address_encrypted", "hmac_key_fp", "enc_key_fp", "closed_at",
     "close_reason", "otp_requested_at", "otp_submitted_at"), "a verification attempt keeps its order, method and expiry")
_NEW_FROZEN = V57.frozen_except(_MUTABLE, "a verification attempt keeps its order, method and expiry")
_OLD_PAIRS = V57.rotation_rules(V57.ADDRESS, ("txn_encrypted",), allow={"txn_encrypted": V59.ATTEMPT_TXN})
_NEW_PAIRS = V57.rotation_rules((*V57.ADDRESS, *ABHA_PAIR), ("txn_encrypted",), allow={"txn_encrypted": V59.ATTEMPT_TXN})
_old_pairs_fixed = _OLD_PAIRS.replace(
    "IF NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND NOT",
    "IF OLD.hmac_key_fp IS NOT NULL AND NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND NOT").replace(
    "IF NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp AND NOT",
    "IF OLD.enc_key_fp IS NOT NULL AND NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp AND NOT")
_new_pairs_fixed = _NEW_PAIRS.replace(
    "IF NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND NOT",
    "IF OLD.hmac_key_fp IS NOT NULL AND NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND NOT").replace(
    "IF NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp AND NOT",
    "IF OLD.enc_key_fp IS NOT NULL AND NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp AND NOT")
for _part in (_OLD_FROZEN, _old_pairs_fixed):
    assert _part in V59.ATTEMPTS_LEGAL, _part[:80]
ATTEMPTS_LEGAL = V59.ATTEMPTS_LEGAL.replace(_OLD_FROZEN, _NEW_FROZEN).replace(_old_pairs_fixed, _new_pairs_fixed)


def upgrade() -> None:
    # ---- S-1: care contexts and released bindings
    op.execute(CARE_CONTEXTS_LEGAL)
    op.drop_constraint("uq_abdm_care_contexts_order_lab", "abdm_care_contexts", type_="unique")
    op.create_index("uq_abdm_care_contexts_order_lab_live", "abdm_care_contexts", ["order_id", "lab_member_id"],
                    unique=True, postgresql_where=sa.text("state <> 'WRONG_PATIENT'"))
    op.create_table(
        "abha_binding_releases",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("verification_id", UUID(as_uuid=True), sa.ForeignKey("abha_verifications.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("order_id", UUID(as_uuid=True), sa.ForeignKey("orders.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("reason_code", sa.String(32), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("verification_id", name="uq_abha_binding_releases_verification"),
        sa.CheckConstraint("reason_code IN ('SENDER_CORRECTION', 'ANOTHER_PERSONS_ABHA', 'PATIENT_REPORTED', "
                           "'SENDER_REPORTED', 'LAB_REPORTED')", name="ck_abha_binding_releases_reason"))
    op.create_index("ix_abha_binding_releases_order", "abha_binding_releases", ["order_id"])
    op.execute(RELEASES_INSERT)
    op.execute("CREATE TRIGGER trg_abha_binding_releases_insert BEFORE INSERT ON abha_binding_releases FOR EACH ROW "
               "EXECUTE FUNCTION public.abha_binding_releases_insert()")
    op.execute("CREATE TRIGGER trg_abha_binding_releases_append_only BEFORE UPDATE OR DELETE ON abha_binding_releases "
               "FOR EACH ROW EXECUTE FUNCTION append_only_guard()")
    op.execute("REVOKE ALL ON abha_binding_releases FROM network_app")
    op.execute("GRANT SELECT, INSERT ON abha_binding_releases TO network_app")
    # ---- spec M-1, security M-2: whose question, whose verification
    op.drop_constraint("ck_abha_agreements_question", "abha_agreements", type_="check")
    op.create_check_constraint("ck_abha_agreements_question", "abha_agreements", QUESTION_CHECK)
    op.execute(AGREEMENTS_R3)
    op.execute("CREATE TRIGGER trg_abha_agreements_r3 BEFORE INSERT ON abha_agreements FOR EACH ROW "
               "EXECUTE FUNCTION public.abha_agreements_r3()")
    # ---- security M-3
    op.execute(ORDERS_ABHA_LOCKED)
    # ---- security M-10
    op.execute(TOKENS_INSERT)
    op.execute("CREATE TRIGGER trg_abdm_callback_tokens_seen_insert BEFORE INSERT ON abdm_callback_tokens_seen "
               "FOR EACH ROW EXECUTE FUNCTION public.abdm_callback_tokens_seen_insert()")
    # ---- data M-2
    op.add_column("abha_verification_attempts", sa.Column("abha_encrypted", sa.Text(), nullable=True))
    op.create_check_constraint("ck_abha_verification_attempts_abha_pair", "abha_verification_attempts",
                               "abha_encrypted IS NULL OR abha_digest IS NOT NULL")
    op.execute(ATTEMPTS_LEGAL)
    op.execute("GRANT SELECT (abha_encrypted) ON abha_verification_attempts TO network_app")
    op.execute("GRANT UPDATE (abha_digest, abha_encrypted) ON abha_verification_attempts TO network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute("REVOKE UPDATE (abha_digest, abha_encrypted) ON abha_verification_attempts FROM network_app")
    op.execute(V59.ATTEMPTS_LEGAL)
    op.drop_constraint("ck_abha_verification_attempts_abha_pair", "abha_verification_attempts", type_="check")
    op.drop_column("abha_verification_attempts", "abha_encrypted")
    op.execute("DROP TRIGGER trg_abdm_callback_tokens_seen_insert ON abdm_callback_tokens_seen")
    op.execute("DROP FUNCTION public.abdm_callback_tokens_seen_insert()")
    op.execute(V70.ORDERS_ABHA_LOCKED)
    op.execute("DROP TRIGGER trg_abha_agreements_r3 ON abha_agreements")
    op.execute("DROP FUNCTION public.abha_agreements_r3()")
    op.drop_constraint("ck_abha_agreements_question", "abha_agreements", type_="check")
    op.create_check_constraint("ck_abha_agreements_question", "abha_agreements", V68.QUESTION_CHECK)
    op.drop_table("abha_binding_releases")
    op.execute("DROP FUNCTION public.abha_binding_releases_insert()")
    op.drop_index("uq_abdm_care_contexts_order_lab_live", table_name="abdm_care_contexts")
    op.create_unique_constraint("uq_abdm_care_contexts_order_lab", "abdm_care_contexts", ["order_id", "lab_member_id"])
    op.execute(V57.CARE_CONTEXTS_LEGAL)
