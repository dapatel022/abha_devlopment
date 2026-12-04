"""Shared guard for migrations. Imports nothing from the service (no settings, no keys).

``migration_environment()`` reads ENVIRONMENT exactly as alembic/env.py does — the process
environment first, then ``backend/alembic/.env`` — so every migration sees the same answer.
(Round-3 review: env.py read the file while migration 0002 read only the environment, and a
local ``downgrade base`` committed four steps before stopping half-way with a false message.)
"""

from __future__ import annotations

import os
from pathlib import Path

_ENV_FILE = Path(__file__).resolve().parents[1] / "alembic" / ".env"


def migration_setting(name: str) -> str | None:
    if os.environ.get(name):
        return os.environ[name]
    if os.environ.get("ORDER_NETWORK_NO_ENV_FILE") or not _ENV_FILE.exists():
        return None
    for line in _ENV_FILE.read_text().splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key.strip() == name:
            return value.strip() or None
    return None


def migration_environment() -> str | None:
    return migration_setting("ENVIRONMENT")


def refuse_destructive_downgrade() -> None:
    """Call first in every downgrade() that drops a table or column."""
    if migration_environment() not in ("local", "test"):
        raise RuntimeError("Refusing to downgrade outside ENVIRONMENT=local/test: downgrades drop tables, "
                           "including the append-only audit trail.")


#: Review round 2 (data M-3): the first migration whose downgrade cannot keep family rows (plan 05).
FAMILY_REVISION = "0043_family_orders"
FAMILY_ROWS_SQL = ("SELECT (SELECT count(*) FROM orders WHERE clinic_member_id IS NULL) + (SELECT count(*) FROM "
                   "order_sends WHERE evidence = 'APP_RECORDED_PATIENT_CHOICE') + (SELECT count(*) FROM patients WHERE "
                   "clinic_member_id IS NULL)")
FAMILY_REFUSAL = ("{n} family orders, family patients or sends chosen in a family app exist; the schema below 0043 "
                  "cannot hold them. Reset the dev volume to go below 0043.")
CLINIC_CLASH_SQL = ("SELECT count(*) FROM (SELECT 1 FROM phone_text_holds GROUP BY sender_member_id, phone_digest, "
                    "held_on HAVING count(*) > 1) x")

#: Review round 3 (J-7, data I-1 / M-3; DONT-DO #72): EVERY data-dependent downgrade refusal, keyed by the revision
#: whose downgrade would lose the data. The whole path is checked BEFORE its first step (alembic/env.py), so nothing is
#: undone and committed before a refusal. The steps keep their own checks as backstops.
DOWNGRADE_REFUSALS: dict[str, tuple[tuple[str, str], ...]] = {
    # Web review round 3 (AA-8): 0078 loses nothing that matters (below it a renewed link counts in the sender's day
    # bucket again — stricter — and the operator's per-door counts are gone).
    # Plan WEB task B4: 0077 loses nothing (``user_sessions.last_seen_at`` is derived bookkeeping).
    # Plan WEB task B1a (O-5, W-3): below 0076 a self-requested link would count against the clinic's resends and
    # the lab's result texts, and a PATIENT_NEW_LINK text could never be redacted.
    "0076_patient_self_links": (
        ("SELECT count(*) FROM patient_links WHERE requested_by_patient",
         "patients asked for new links themselves (self-requested links)"),
        ("SELECT count(*) FROM outgoing_messages WHERE template::text = 'PATIENT_NEW_LINK'",
         "PATIENT_NEW_LINK texts were sent"),
    ),
    # Plan 06 review round 3 (data M-1; DONT-DO #72 — every migration has its entry or a stated "loses nothing").
    "0075_abdm_r3": (
        ("SELECT count(*) FROM abha_binding_releases", "ABHA bindings were released (a sender's correction or the "
         "operator's wrong-ABHA mark)"),
        ("SELECT count(*) FROM abha_agreements WHERE question_version LIKE 'FAMILY_APP%'",
         "family-app answers name the app's own question version"),
        ("SELECT count(*) FROM abha_verification_attempts WHERE abha_encrypted IS NOT NULL",
         "ABHA code requests keep the patient-named number's ciphertext (the key rotation re-keys its digest)"),
    ),
    "0074_abdm_r3_values": (
        ("SELECT (SELECT count(*) FROM abdm_care_contexts WHERE state::text = 'WRONG_PATIENT') + (SELECT count(*) FROM "
         "abdm_care_context_events WHERE kind::text = 'WRONG_PATIENT')",
         "care contexts are marked WRONG_PATIENT (never served again)"),
    ),
    "0073_abdm_r2_security": (
        ("SELECT count(*) FROM abdm_consent_artefacts WHERE signed_detail_sha256 IS NOT NULL",
         "verified consent artefacts carry their signed consent detail's digest"),
        ("SELECT count(*) FROM abdm_callback_tokens_seen", "seen callback tokens are stored with their binding"),
    ),
    # 0072 loses nothing (its guards are rebuilt from 0064's pieces; ``consecutive_1016`` is a counter that restarts).
    # Plan 06 review round 2 (Q-8; DONT-DO #72 repeated): this round's rows, and the round-1 steps 0065/0066 the round-1
    # guard forgot.
    "0071_abdm_r2_consent": (
        ("SELECT count(*) FROM abdm_callback_tokens_seen", "seen callback tokens are stored (the replay defence)"),
        ("SELECT count(*) FROM abdm_consent_artefacts WHERE signature_verified",
         "consent artefacts carry a verified signature"),
        ("SELECT count(*) FROM abdm_callbacks WHERE drop_reason::text = 'TOKEN_REPLAYED'",
         "callbacks were dropped as replayed tokens"),
        ("SELECT count(*) FROM abdm_hi_transfer_items WHERE reason::text = 'REPORT_NOT_CURRENT'",
         "transfer items name a report that stopped being current"),
    ),
    "0070_abdm_r2_correction": (
        ("SELECT count(*) FROM abha_verification_attempts WHERE abha_digest IS NOT NULL",
         "ABHA code requests name the patient's own ABHA number"),
    ),
    "0066_abdm_r1_discovery": (
        ("SELECT count(*) FROM abdm_discovery_matches", "discovery matches (what a verified discovery offered) exist"),
        ("SELECT count(*) FROM abha_verifications WHERE method::text = 'ABDM_LOGIN_DISCOVERY'",
         "orders are bound by ABDM's login through discovery (ABDM_LOGIN_DISCOVERY)"),
    ),
    "0065_abdm_r1_publish": (
        ("SELECT count(*) FROM abha_agreements WHERE channel::text = 'CLINIC'",
         "CLINIC answers (round 1's sender statements) are stored"),
    ),
    # Plan 06 review round 1 (P-12, P-16, P-19): below 0064 dropped callbacks share request ids with accepted ones, an
    # answer during a retry wait or an EXPIRED_THROTTLED row cannot be stored, and the drop counts are lost.
    "0064_abdm_r1_callbacks": (
        ("SELECT count(*) FROM (SELECT 1 FROM abdm_callbacks GROUP BY request_id HAVING count(*) > 1) x",
         "callback request ids were received more than once (a dropped one and an accepted one)"),
        ("SELECT count(*) FROM abdm_callback_drop_counts", "dropped callbacks are counted"),
        ("SELECT count(*) FROM abdm_requests WHERE throttles > 0 OR answers_callback_id IS NOT NULL",
         "ABDM requests carry throttle counts or name the discovery they answer"),
        ("SELECT count(*) FROM abdm_callbacks WHERE drop_reason::text = 'RATE_LIMITED' OR body_purged_at IS NOT NULL",
         "callbacks were dropped as rate-limited or had their bodies purged"),
    ),
    # Plan 06 review round 1 (P-18): below 0063 a lab's confirmed absence from ABDM's bridge list is forgotten.
    "0063_abdm_r1_transfer": (
        ("SELECT count(*) FROM lab_abdm_profiles WHERE bridge_missing_since IS NOT NULL",
         "labs are recorded as missing from ABDM's bridge list"),
    ),
    # Plan 06 review round 1: code below 0062 cannot load the round-1 reasons, statuses, methods and channels.
    "0062_abdm_r1_values": (
        ("SELECT (SELECT count(*) FROM abdm_hi_transfer_items WHERE reason::text IN ('CONSENT_REVOKED', "
         "'CONSENT_EXPIRED', 'DEADLINE_PASSED', 'NOT_YET_AVAILABLE', 'LAB_NOT_SERVED', 'NOT_AGREED', 'CONTENT_CHANGED'))"
         " + (SELECT count(*) FROM abdm_callbacks WHERE drop_reason::text IN ('KIND_MISMATCH', 'TOKEN_LIFETIME')) + "
         "(SELECT count(*) FROM abdm_requests WHERE status::text = 'EXPIRED_THROTTLED') + (SELECT count(*) FROM "
         "abha_verifications WHERE method::text = 'ABDM_LOGIN_DISCOVERY') + (SELECT count(*) FROM abha_agreements "
         "WHERE channel::text = 'CLINIC')",
         "transfer items, callbacks, requests, verifications or ABHA answers use the round-1 values"),
    ),
    # Plan 06 review round 1 (data M-9, DONT-DO #56/#72): below 0061 a delivered ABDM link code could never be redacted.
    "0061_abdm_link_otp_secret": (
        ("SELECT count(*) FROM outgoing_messages WHERE template::text = 'ABDM_LINK_OTP'",
         "ABDM link codes were texted (live one-time codes)"),
    ),
    # Plan 06 security review C-7: below 0060 the ABHA-code budgets cannot tell patients' codes from senders'.
    "0060_abha_attempt_initiator": (
        ("SELECT count(*) FROM abha_verification_attempts", "ABHA verification attempts are recorded"),
    ),
    # Plan 06 security review C-6: below 0059 a claimed (submitted) ABHA code could be submitted again.
    "0059_abha_attempt_claim": (
        ("SELECT count(*) FROM abha_verification_attempts WHERE otp_submitted_at IS NOT NULL",
         "ABHA codes were submitted"),
    ),
    # Plan 06 security review C-1: code below 0058 cannot load a callback dropped for its token.
    "0058_abdm_callback_tokens": (
        ("SELECT count(*) FROM abdm_callbacks WHERE drop_reason::text IN ('BAD_TOKEN', 'TOKEN_EXPIRED', "
         "'TOKEN_WRONG_AUDIENCE', 'TOKEN_WRONG_ISSUER')", "callbacks were dropped for their token"),
    ),
    # Plan 06: below 0057 the ABDM ledger, inbox, verifications, care contexts, consent artefacts and transfers (the HRP's
    # audit trail, P6-36), the ABHA addresses on orders and the pathologist/conclusion of reports are lost.
    "0057_abdm": (
        ("SELECT (SELECT count(*) FROM abdm_requests) + (SELECT count(*) FROM abdm_callbacks) + (SELECT count(*) FROM "
         "abha_verifications) + (SELECT count(*) FROM abdm_care_contexts) + (SELECT count(*) FROM "
         "abdm_consent_artefacts) + (SELECT count(*) FROM abdm_hi_transfers) + (SELECT count(*) FROM "
         "lab_abdm_profiles)", "ABDM requests, callbacks, verifications, care contexts, consent artefacts, transfers "
         "or lab ABDM profiles are recorded"),
        ("SELECT (SELECT count(*) FROM orders WHERE abha_address_digest IS NOT NULL) + (SELECT count(*) FROM patients "
         "WHERE abha_address_digest IS NOT NULL) + (SELECT count(*) FROM order_reports WHERE interpreter_name IS NOT "
         "NULL OR conclusion IS NOT NULL) + (SELECT count(*) FROM abha_agreements WHERE channel::text IN "
         "('ABHA_HOLDER_OTP', 'ABDM_PHR_LINK'))", "ABHA addresses, report pathologists/conclusions or ABDM-channel "
         "answers are recorded"),
    ),
    # Plan 07 review round 3: below 0056 a cancel row would read as a NEW hold, and a certificate's quarter is lost.
    "0056_money_round3": (
        ("SELECT count(*) FROM tds_awaited WHERE cancels_id IS NOT NULL", "TDS holds were cancelled (cancel rows)"),
        ("SELECT count(*) FROM payments WHERE tds_financial_year IS NOT NULL",
         "TDS certificates name their financial year and quarter"),
    ),
    "0055_money_round2": (
        ("SELECT count(*) FROM credit_notes WHERE round_off_paise > 0", "credit notes carry a round-off line"),
        ("SELECT count(*) FROM tds_awaited", "TDS deductions are recorded as awaiting their certificate"),
        ("SELECT count(*) FROM (SELECT 1 FROM payments WHERE kind = 'PAYMENT' GROUP BY provider, provider_ref, "
         "occurrence HAVING count(*) > 1) x",
         "payment references are shared by different labs or methods"),
    ),
    "0054_money_round1": (
        ("SELECT count(*) FROM abha_publications", "ABHA publications are recorded"),
        ("SELECT count(*) FROM payments WHERE occurrence > 1",
         "payments re-use a reference whose earlier payment was reversed"),
        # Review round 2 (data M-1): code below 0054 cannot load a TDS_DEDUCTED payment (no such method there).
        ("SELECT count(*) FROM payments WHERE method::text = 'TDS_DEDUCTED'", "TDS_DEDUCTED payments are recorded"),
    ),
    "0053_webhook_replay": (
        ("SELECT count(*) FROM webhook_deliveries WHERE replay_count > 0", "webhook deliveries were replayed"),
    ),
    "0052_billing": (
        ("SELECT (SELECT count(*) FROM statements) + (SELECT count(*) FROM payments) + (SELECT count(*) FROM "
         "credit_notes) + (SELECT count(*) FROM usage_events) + (SELECT count(*) FROM lab_plan_assignments) + "
         "(SELECT count(*) FROM billing_price_lists WHERE version > 1)",
         "billing records exist (statements, payments, credit notes, usage rows, plan assignments or price lists "
         "after v1)"),
        # Review round 1 (data M-5): a lab's own GSTIN is a record too — a downgrade would drop it silently.
        ("SELECT count(*) FROM lab_billing_accounts WHERE gstin IS NOT NULL", "labs have entered their GSTIN"),
    ),
    "0051_family_round3": (
        ("SELECT count(*) FROM outgoing_messages WHERE app_action OR body_encrypted IS NULL",
         "texts are marked as caused by a family app's own action, or were redacted to a blank body"),
        ("SELECT (SELECT count(*) FROM phone_text_hold_orders) + (SELECT count(*) FROM phone_text_holds "
         "WHERE summary_attempts > 0)", "held texts name their orders or carry failed summary attempts"),
    ),
    "0050_current_key_fingerprint": (
        ("SELECT count(*) FROM key_fingerprints WHERE is_current", "key fingerprints are marked current"),
    ),
    "0049_family_round2": (
        ("SELECT count(*) FROM key_fingerprints", "key fingerprints are registered"),
        ("SELECT (SELECT count(*) FROM outgoing_messages WHERE clinic_member_id IS NOT NULL) + (SELECT count(*) FROM "
         "phone_text_holds WHERE clinic_member_id IS NOT NULL)", "texts or held texts name their clinic"),
        (CLINIC_CLASH_SQL, "sender/phone/day groups have held texts for several clinics"),
    ),
    "0047_family_round1": (
        ("SELECT (SELECT count(*) FROM outgoing_messages WHERE sender_member_id IS NOT NULL) + (SELECT count(*) FROM "
         "phone_text_holds)", "texts name the sender whose order caused them, or held texts exist"),
    ),
    FAMILY_REVISION: ((FAMILY_ROWS_SQL, "family orders, family patients or sends chosen in a family app exist"),),
}


def downgrade_path(script, current: str | None, destination: str | None) -> list[str]:
    """The revisions a downgrade from ``current`` to ``destination`` would undo, newest first. ``destination`` as the
    command line takes it: a revision (or a unique prefix), ``base``, or ``-N``. Review round 3 (J-7): alembic hands
    env.py ``None`` for ``base`` — that is "undo everything", never "nothing"."""
    if current is None:
        return []
    steps = None
    if destination is None or destination == "base":
        target = None
    elif destination.startswith("-") and destination[1:].isdigit():
        target, steps = None, int(destination[1:])
    else:
        target = script.get_revision(destination).revision
    path: list[str] = []
    rev = current
    while rev is not None and rev != target and (steps is None or len(path) < steps):
        path.append(rev)
        down = script.get_revision(rev).down_revision
        rev = down if not isinstance(down, tuple) else down[0]
    return path


def refusals(connection, path: list[str]) -> list[str]:
    """What the downgrade over ``path`` would lose, as plain sentences (empty: nothing)."""
    found = []
    for revision in path:
        for sql, what in DOWNGRADE_REFUSALS.get(revision, ()):
            n = connection.exec_driver_sql(sql).scalar()
            if n:
                short = revision.split("_", 1)[0]
                found.append(FAMILY_REFUSAL.format(n=n) if revision == FAMILY_REVISION else
                             f"{n} {what}; the schema below {short} cannot keep them. Reset the dev volume to go "
                             f"below {short}.")
    return found


def refuse_downgrade_losing_data(connection, script, destination: str | None) -> None:
    """Review round 2 (data M-3) / round 3 (J-7): a downgrade that would lose rows is refused BEFORE its first step,
    whatever its target (a revision, a prefix, ``-N`` or ``base``) — with ``transaction_per_migration`` a refusal inside a
    step came only after the later steps had been undone and committed."""
    current = connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
    found = refusals(connection, downgrade_path(script, current, destination))
    if found:
        raise RuntimeError(" ".join(found) + " Nothing was downgraded.")


#: The round-2 name (kept for callers and tests written then).
refuse_downgrade_losing_family_rows = refuse_downgrade_losing_data
