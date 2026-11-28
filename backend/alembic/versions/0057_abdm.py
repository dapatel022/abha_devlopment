"""Plan 06 Part A — the ABDM connector's schema (tested against the fake gateway only; NOT on the sandbox).

★ THE LEDGER (``abdm_requests``, P6-3) is ABDM's outbox: one row per outgoing call, its id IS the REQUEST-ID header;
  bodies encrypted; a NO_RETRY (OTP) op never carries a body; status moves only along the allowed transitions.
★ THE INBOX (``abdm_callbacks``, P6-4/P6-5): one row per callback REQUEST-ID (unique); a DROPPED row keeps metadata only
  (CHECK: dropped ⇔ a reason ⇔ no body).
★ APPEND-ONLY: link tokens, care-context events, consent artefacts (insert-only) and consent events, transfer items,
  verifications. Tables holding protected values may change ONLY those values, ONLY with a key rotation to the current
  key fingerprint (the 0050 rule, generalised: ``rotation_rules``), and every other column is frozen (``frozen_except``,
  compared as jsonb so a later column is frozen by default).
★ INSERT-shaped rules (plan-07 round-1 lesson): a care context names an order sent to that lab; an event's report is
  its care context's order's; an artefact's lab owns the facility id; a link token lives at most 181 days from now;
  the ABHA-holder agreement names a verification of the same order; the PHR-link agreement a LINK_CONFIRM callback.
★ ``ck_abha_agreements_evidence``: each channel carries ONLY its own evidence (the carry-forward tightening).
★ Every trigger function: ``SET search_path = pg_catalog, public, pg_temp``, tables schema-qualified (DONT-DO #76).

Revision ID: 0057_abdm
Revises: 0056_money_round3
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0057_abdm"
down_revision = "0056_money_round3"
branch_labels = None
depends_on = None

SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"

OPS = ("SESSION", "BRIDGE_SERVICES", "BRIDGE_URL", "GENERATE_LINK_TOKEN", "LINK_CARE_CONTEXT", "CONTEXT_NOTIFY",
       "SMS_NOTIFY", "ON_DISCOVER", "ON_LINK_INIT", "ON_LINK_CONFIRM", "CONSENT_ON_NOTIFY", "HI_ON_REQUEST", "HI_NOTIFY",
       "ABHA_CERT", "ABHA_LOGIN_OTP", "ABHA_LOGIN_VERIFY", "ABHA_VERIFY_USER", "ABHA_PROFILE", "PHR_CERT", "PHR_SEARCH",
       "PHR_LOGIN_OTP", "PHR_LOGIN_VERIFY")
NO_RETRY = ("ABHA_LOGIN_OTP", "ABHA_LOGIN_VERIFY", "ABHA_VERIFY_USER", "PHR_LOGIN_OTP", "PHR_LOGIN_VERIFY")
KINDS = ("ON_GENERATE_TOKEN", "ON_CARECONTEXT", "CONTEXT_ON_NOTIFY", "SMS_ON_NOTIFY", "DISCOVER", "LINK_INIT",
         "LINK_CONFIRM", "CONSENT_HIP_NOTIFY", "HI_REQUEST")
REQUEST_STATUS = ("QUEUED", "SENDING", "ACCEPTED", "ANSWERED", "DONE", "FAILED", "DROPPED_BY_GATE", "NO_ANSWER")
CALLBACK_STATUS = ("PENDING", "DONE", "DROPPED", "FAILED")
DROP_REASON = ("NO_BEARER", "FOREIGN_FACILITY", "UNKNOWN_REQUEST", "ALREADY_ANSWERED", "FACILITY_MISMATCH", "BAD_BODY",
               "TOO_LARGE", "LATE")
CC_STATE = ("PENDING_TOKEN", "PENDING_LINK", "LINKING", "LINKED", "LINK_FAILED")
CC_EVENT = ("LINK_REQUESTED", "LINKED", "LINK_FAILED", "NOTIFIED", "SERVING_STOPPED_WITHDRAWN",
            "SERVING_STOPPED_DECLINED")
CONSENT = ("GRANTED", "REVOKED", "EXPIRED")
TRANSFER = ("QUEUED", "REFUSED", "PUSHING", "TRANSFERRED", "FAILED")
ITEM_STATUS = ("DELIVERED", "ERRORED")
ITEM_REASON = ("NOT_OURS", "NO_CURRENT_REPORT", "DECLINED", "WITHDRAWN", "PUSH_FAILED")
METHOD = ("M1_ABHA_NUMBER_OTP", "M1_ABHA_ADDRESS_OTP", "DISCOVERY_LINK")

TABLES = ("abdm_requests", "abdm_callbacks", "abdm_host_pauses", "abdm_link_tokens", "abdm_patient_refs",
          "abdm_care_contexts", "abdm_care_context_events", "abdm_consent_artefacts", "abdm_consent_events",
          "abdm_hi_transfers", "abdm_hi_transfer_items", "abha_verifications", "abha_verification_attempts",
          "lab_abdm_profiles")

OLD_EVIDENCE = ("(channel = 'ORDER_PHONE_LINK') = (patient_link_id IS NOT NULL AND patient_session_id IS NOT NULL) "
                "AND (channel = 'FAMILY_APP') = (api_key_id IS NOT NULL AND declared_actor IS NOT NULL)")
NEW_EVIDENCE = (
    "CASE channel::text "
    "WHEN 'ORDER_PHONE_LINK' THEN num_nonnulls(patient_link_id, patient_session_id) = 2 "
    "AND num_nonnulls(api_key_id, declared_actor, abha_verification_id, callback_id) = 0 "
    "WHEN 'FAMILY_APP' THEN num_nonnulls(api_key_id, declared_actor) = 2 "
    "AND num_nonnulls(patient_link_id, patient_session_id, abha_verification_id, callback_id) = 0 "
    "WHEN 'ABHA_HOLDER_OTP' THEN abha_verification_id IS NOT NULL "
    "AND num_nonnulls(patient_link_id, patient_session_id, api_key_id, declared_actor, callback_id) = 0 "
    "WHEN 'ABDM_PHR_LINK' THEN callback_id IS NOT NULL "
    "AND num_nonnulls(patient_link_id, patient_session_id, api_key_id, declared_actor, abha_verification_id) = 0 "
    "ELSE false END")


def _raise(message: str) -> str:
    escaped = message.replace("'", "''")
    return f"RAISE EXCEPTION '{escaped}' USING ERRCODE = 'check_violation';"


def _enum(name: str, values: tuple[str, ...]) -> postgresql.ENUM:
    return postgresql.ENUM(*values, name=name, create_type=False)


def _id() -> sa.Column:
    return sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"))


def _fk(name: str, table: str, nullable: bool = True) -> sa.Column:
    return sa.Column(name, UUID(as_uuid=True), sa.ForeignKey(f"{table}.id", ondelete="RESTRICT"), nullable=nullable)


def _ts(name: str, nullable: bool = True, default: str | None = None) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable,
                     server_default=sa.text(default) if default else None)


def _fps(nullable: bool = True) -> list[sa.Column]:
    return [sa.Column("hmac_key_fp", sa.String(16), nullable=nullable),
            sa.Column("enc_key_fp", sa.String(16), nullable=nullable)]


def _seq() -> sa.Column:
    return sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False)


# --------------------------------------------------------------------------------------------- trigger building blocks
_CURRENT = ("EXISTS (SELECT 1 FROM public.key_fingerprints k WHERE k.fingerprint = NEW.{col} AND k.key_kind = '{kind}' "
            "AND k.is_current) AND NOT EXISTS (SELECT 1 FROM public.key_fingerprints k WHERE k.fingerprint = OLD.{col} "
            "AND k.key_kind = '{kind}' AND k.is_current)")
HMAC_MOVED = "NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp"
ANY_MOVED = "(NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp OR NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp)"


def rotation_rules(pairs: tuple[tuple[str, str], ...], enc_only: tuple[str, ...] = (),
                   allow: dict[str, str] | None = None) -> str:
    """0050's rule for every protected value: the fingerprints move only TO the current key, FROM one that is not; a
    digest changes only with the HMAC fingerprint; a ciphertext only with either fingerprint (or a column's own legal
    move in ``allow``)."""
    allow = allow or {}
    out = f"""
        IF NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND NOT ({_CURRENT.format(col="hmac_key_fp", kind="HMAC")}) THEN
            {_raise("a key rotation goes only to the current key fingerprint, from one that is not current (HMAC)")}
        END IF;
        IF NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp AND NOT ({_CURRENT.format(col="enc_key_fp", kind="ENCRYPTION")}) THEN
            {_raise("a key rotation goes only to the current key fingerprint, from one that is not current (encryption)")}
        END IF;"""
    for digest, encrypted in pairs:
        out += f"""
        IF NEW.{digest} IS DISTINCT FROM OLD.{digest} AND NOT ({HMAC_MOVED}) AND NOT ({allow.get(digest, 'false')}) THEN
            {_raise("a protected value changes only with a key rotation")}
        END IF;
        IF NEW.{encrypted} IS DISTINCT FROM OLD.{encrypted} AND NOT {ANY_MOVED} AND NOT ({allow.get(encrypted, 'false')}) THEN
            {_raise("a protected value changes only with a key rotation")}
        END IF;"""
    for encrypted in enc_only:
        out += f"""
        IF NEW.{encrypted} IS DISTINCT FROM OLD.{encrypted} AND NOT {ANY_MOVED} AND NOT ({allow.get(encrypted, 'false')}) THEN
            {_raise("a protected value changes only with a key rotation")}
        END IF;"""
    return out


def frozen_except(cols: tuple[str, ...], message: str) -> str:
    keep = ", ".join(f"'{c}'" for c in cols)
    return f"""
        IF (pg_catalog.to_jsonb(NEW) - ARRAY[{keep}]::text[]) IS DISTINCT FROM
           (pg_catalog.to_jsonb(OLD) - ARRAY[{keep}]::text[]) THEN
            {_raise(message)}
        END IF;"""


def transitions(column: str, moves: dict[str, tuple[str, ...]], message: str) -> str:
    cases = " ".join(
        f"WHEN '{src}' THEN NEW.{column}::text IN ({', '.join(repr(d) for d in dsts) if dsts else 'NULL'})"
        for src, dsts in moves.items())
    return f"""
        IF NEW.{column} IS DISTINCT FROM OLD.{column}
                AND NOT COALESCE(CASE OLD.{column}::text {cases} ELSE false END, false) THEN
            {_raise(message)}
        END IF;"""


def function(name: str, body: str, *, refuse_delete: bool = True) -> str:
    delete = f"""
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION '{name}: rows are never deleted' USING ERRCODE = 'insufficient_privilege';
        END IF;""" if refuse_delete else ""
    return f"""
    CREATE OR REPLACE FUNCTION public.{name}() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
    BEGIN{delete}{body}
        RETURN NEW;
    END $$"""


# ------------------------------------------------------------------------------------------------- the guard functions
REQUEST_MOVES = {"QUEUED": ("SENDING",), "SENDING": ("QUEUED", "ACCEPTED", "DONE", "FAILED", "DROPPED_BY_GATE"),
                 "ACCEPTED": ("ANSWERED", "NO_ANSWER", "FAILED")}
REQUEST_MUTABLE = ("status", "attempts", "available_at", "leased_until", "http_status", "error_code", "error_action",
                   "last_error", "answer_status", "sent_at", "answered_at", "answered_by_callback_id",
                   "body_encrypted", "hmac_key_fp", "enc_key_fp")
REQUESTS_LEGAL = function("abdm_requests_legal", frozen_except(
    REQUEST_MUTABLE, "an ABDM request keeps its operation, facility, links and body") +
    transitions("status", REQUEST_MOVES, "not an allowed ABDM request status change") + f"""
        IF NEW.attempts < OLD.attempts THEN
            {_raise("an ABDM request's attempts only grow")}
        END IF;
        IF OLD.answered_at IS NOT NULL AND (NEW.answered_at IS DISTINCT FROM OLD.answered_at
                OR NEW.answered_by_callback_id IS DISTINCT FROM OLD.answered_by_callback_id) THEN
            {_raise("an answer is recorded once")}
        END IF;""" + rotation_rules((), ("body_encrypted",)))

CALLBACK_MOVES = {"PENDING": ("DONE", "FAILED", "DROPPED")}
CALLBACK_MUTABLE = ("status", "drop_reason", "attempts", "available_at", "leased_until", "processed_at", "last_error",
                    "body_encrypted", "body_sha256", "hmac_key_fp", "enc_key_fp")
CALLBACKS_LEGAL = function("abdm_callbacks_legal", frozen_except(
    CALLBACK_MUTABLE, "an ABDM callback keeps its request id, kind, headers and time") +
    transitions("status", CALLBACK_MOVES, "not an allowed ABDM callback status change") + f"""
        IF NEW.body_sha256 IS DISTINCT FROM OLD.body_sha256
                AND NOT (NEW.body_sha256 IS NULL AND NEW.status = 'DROPPED' AND OLD.status = 'PENDING') THEN
            {_raise("a callback body is removed only when the callback is dropped")}
        END IF;
        IF NEW.attempts < OLD.attempts THEN
            {_raise("a callback's attempts only grow")}
        END IF;""" + rotation_rules((), ("body_encrypted",), allow={
        "body_encrypted": "NEW.body_encrypted IS NULL AND NEW.status = 'DROPPED' AND OLD.status = 'PENDING'"}))

PAUSES_LEGAL = function("abdm_host_pauses_legal", f"""
        IF NEW.host IS DISTINCT FROM OLD.host THEN
            {_raise("a host pause keeps its host")}
        END IF;""")

ADDRESS = (("abha_address_digest", "abha_address_encrypted"),)
LINK_TOKENS_LEGAL = function("abdm_link_tokens_legal", frozen_except(
    ("abha_address_digest", "abha_address_encrypted", "token_encrypted", "hmac_key_fp", "enc_key_fp"),
    "a link token is append-only") + rotation_rules(ADDRESS, ("token_encrypted",)))
LINK_TOKENS_INSERT = function("abdm_link_tokens_insert", f"""
        NEW.obtained_at := pg_catalog.now();
        IF NEW.expires_at <= pg_catalog.now() OR NEW.expires_at > pg_catalog.now() + interval '181 days' THEN
            {_raise("a link token expires within 181 days of its receipt")}
        END IF;""", refuse_delete=False)

PATIENT_REFS_LEGAL = function("abdm_patient_refs_legal", frozen_except(
    ("abha_address_digest", "abha_address_encrypted", "hmac_key_fp", "enc_key_fp"),
    "a patient reference never changes") + rotation_rules(ADDRESS))

CC_MOVES = {"PENDING_TOKEN": ("PENDING_LINK", "LINKING", "LINK_FAILED", "LINKED"),
            "PENDING_LINK": ("PENDING_TOKEN", "LINKING", "LINKED", "LINK_FAILED"),
            "LINKING": ("LINKED", "LINK_FAILED", "PENDING_TOKEN"),
            "LINK_FAILED": ("PENDING_TOKEN", "LINKING", "LINKED"), "LINKED": ()}
CC_SET_ONCE = "OLD.abha_address_digest IS NULL"
CARE_CONTEXTS_LEGAL = function("abdm_care_contexts_legal", frozen_except(
    ("state", "linked_at", "patient_ref_id", "abha_address_digest", "abha_address_encrypted", "hmac_key_fp",
     "enc_key_fp"), "a care context keeps its order, lab, reference and display") +
    transitions("state", CC_MOVES, "not an allowed care-context state change") + f"""
        IF (NEW.state = 'LINKED') IS DISTINCT FROM (NEW.linked_at IS NOT NULL)
                OR (OLD.linked_at IS NOT NULL AND NEW.linked_at IS DISTINCT FROM OLD.linked_at) THEN
            {_raise("a care context is linked once, with its time")}
        END IF;
        IF OLD.patient_ref_id IS NOT NULL AND NEW.patient_ref_id IS DISTINCT FROM OLD.patient_ref_id THEN
            {_raise("a care context keeps its patient reference")}
        END IF;
        IF OLD.abha_address_digest IS NULL AND NEW.abha_address_digest IS NOT NULL AND (NEW.hmac_key_fp IS NULL
                OR NEW.abha_address_encrypted IS NULL) THEN
            {_raise("a care context's ABHA address is set once, protected")}
        END IF;""" + rotation_rules(ADDRESS, allow={
        "abha_address_digest": CC_SET_ONCE, "abha_address_encrypted": CC_SET_ONCE}).replace(
        "IF NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND NOT",
        "IF OLD.hmac_key_fp IS NOT NULL AND NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND NOT").replace(
        "IF NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp AND NOT",
        "IF OLD.enc_key_fp IS NOT NULL AND NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp AND NOT"))
CARE_CONTEXTS_INSERT = function("abdm_care_contexts_insert", f"""
        IF NOT EXISTS (SELECT 1 FROM public.order_sends s WHERE s.order_id = NEW.order_id
                       AND s.lab_member_id = NEW.lab_member_id) THEN
            {_raise("a care context names an order that was sent to its lab")}
        END IF;
        IF NEW.state = 'LINKED' OR NEW.linked_at IS NOT NULL THEN
            {_raise("a care context starts unlinked")}
        END IF;""", refuse_delete=False)
CC_EVENTS_INSERT = function("abdm_care_context_events_insert", f"""
        NEW.recorded_at := pg_catalog.clock_timestamp();
        IF NEW.root_report_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM public.abdm_care_contexts c JOIN public.order_reports r ON r.order_id = c.order_id
                AND r.lab_member_id = c.lab_member_id WHERE c.id = NEW.care_context_id AND r.id = NEW.root_report_id) THEN
            {_raise("a care-context event names a report of its care context's order and lab")}
        END IF;""", refuse_delete=False)

ARTEFACTS_LEGAL = function("abdm_consent_artefacts_legal", frozen_except(
    ("patient_abha_address_digest", "patient_abha_address_encrypted", "raw_encrypted", "hmac_key_fp", "enc_key_fp"),
    "a consent artefact is stored as received, never changed") +
    rotation_rules((("patient_abha_address_digest", "patient_abha_address_encrypted"),), ("raw_encrypted",)))
ARTEFACTS_INSERT = function("abdm_consent_artefacts_insert", f"""
        IF NOT EXISTS (SELECT 1 FROM public.members m WHERE m.id = NEW.lab_member_id AND m.kind = 'LAB'
                       AND m.hfr_id = NEW.facility_id) THEN
            {_raise("a consent artefact belongs to the lab whose approved facility id it was sent to")}
        END IF;
        NEW.received_at := pg_catalog.now();""", refuse_delete=False)
CONSENT_EVENTS_INSERT = function("abdm_consent_events_insert", """
        NEW.recorded_at := pg_catalog.clock_timestamp();""", refuse_delete=False)

TRANSFER_MOVES = {"QUEUED": ("PUSHING", "FAILED"), "PUSHING": ("QUEUED", "TRANSFERRED", "FAILED")}
TRANSFERS_LEGAL = function("abdm_hi_transfers_legal", frozen_except(
    ("status", "pages_total", "pages_sent", "attempts", "leased_until", "started_at", "finished_at",
     "notify_request_id", "push_url_encrypted", "hiu_key_encrypted", "hmac_key_fp", "enc_key_fp"),
    "a transfer keeps its request, consent, lab, range and push host") +
    transitions("status", TRANSFER_MOVES, "not an allowed transfer status change") + f"""
        IF NEW.pages_sent < OLD.pages_sent OR NEW.attempts < OLD.attempts THEN
            {_raise("a transfer's pages and attempts only grow")}
        END IF;
        IF (OLD.notify_request_id IS NOT NULL AND NEW.notify_request_id IS DISTINCT FROM OLD.notify_request_id)
                OR (OLD.finished_at IS NOT NULL AND NEW.finished_at IS DISTINCT FROM OLD.finished_at)
                OR (OLD.pages_total IS NOT NULL AND NEW.pages_total IS DISTINCT FROM OLD.pages_total) THEN
            {_raise("a transfer's page count, finish and notify are set once")}
        END IF;""" + rotation_rules((), ("push_url_encrypted", "hiu_key_encrypted")))

VERIFICATIONS_LEGAL = function("abha_verifications_legal", frozen_except(
    ("abha_digest", "abha_encrypted", "abha_address_digest", "abha_address_encrypted", "hmac_key_fp", "enc_key_fp"),
    "an ABHA verification is append-only") + rotation_rules((("abha_digest", "abha_encrypted"), *ADDRESS)))
VERIFICATIONS_INSERT = function("abha_verifications_insert", f"""
        NEW.verified_at := pg_catalog.clock_timestamp();
        IF NEW.callback_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM public.abdm_callbacks c
                WHERE c.id = NEW.callback_id AND c.kind = 'LINK_CONFIRM' AND c.status <> 'DROPPED') THEN
            {_raise("a discovery verification names the LINK_CONFIRM callback that proved it")}
        END IF;""", refuse_delete=False)

ATTEMPT_TXN = ("(OLD.txn_encrypted IS NULL AND OLD.closed_at IS NULL AND NEW.closed_at IS NULL) "
               "OR (NEW.txn_encrypted IS NULL AND NEW.closed_at IS NOT NULL)")
ATTEMPTS_LEGAL = function("abha_verification_attempts_legal", frozen_except(
    ("txn_encrypted", "abha_address_digest", "abha_address_encrypted", "hmac_key_fp", "enc_key_fp", "closed_at",
     "close_reason", "otp_requested_at"), "a verification attempt keeps its order, method and expiry") + f"""
        IF OLD.closed_at IS NOT NULL AND (NEW.closed_at IS DISTINCT FROM OLD.closed_at
                OR NEW.close_reason IS DISTINCT FROM OLD.close_reason) THEN
            {_raise("an attempt is closed once")}
        END IF;
        IF (NEW.closed_at IS NULL) <> (NEW.close_reason IS NULL) THEN
            {_raise("an attempt is closed with its reason")}
        END IF;
        IF OLD.otp_requested_at IS NOT NULL AND NEW.otp_requested_at IS DISTINCT FROM OLD.otp_requested_at THEN
            {_raise("a code request is recorded once")}
        END IF;""" + rotation_rules(ADDRESS, ("txn_encrypted",), allow={"txn_encrypted": ATTEMPT_TXN}).replace(
        "IF NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND NOT",
        "IF OLD.hmac_key_fp IS NOT NULL AND NEW.hmac_key_fp IS DISTINCT FROM OLD.hmac_key_fp AND NOT").replace(
        "IF NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp AND NOT",
        "IF OLD.enc_key_fp IS NOT NULL AND NEW.enc_key_fp IS DISTINCT FROM OLD.enc_key_fp AND NOT"))

PROFILES_LEGAL = function("lab_abdm_profiles_legal", f"""
        IF TG_OP = 'UPDATE' AND NEW.lab_member_id IS DISTINCT FROM OLD.lab_member_id THEN
            {_raise("an ABDM profile keeps its lab")}
        END IF;
        IF NOT EXISTS (SELECT 1 FROM public.members m WHERE m.id = NEW.lab_member_id AND m.kind = 'LAB') THEN
            {_raise("an ABDM profile belongs to a LAB member")}
        END IF;""")

AGREEMENTS_ABDM = function("abha_agreements_abdm_evidence", f"""
        IF NEW.abha_verification_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM public.abha_verifications v
                WHERE v.id = NEW.abha_verification_id AND v.order_id = NEW.order_id) THEN
            {_raise("an ABHA-holder answer names a verification of the same order")}
        END IF;
        IF NEW.callback_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM public.abdm_callbacks c
                WHERE c.id = NEW.callback_id AND c.kind = 'LINK_CONFIRM' AND c.status <> 'DROPPED') THEN
            {_raise("a PHR-link answer names the LINK_CONFIRM callback that carried it")}
        END IF;""", refuse_delete=False)

#: (table, function, timing) — every trigger this migration creates.
TRIGGERS = (
    ("abdm_requests", "abdm_requests_legal", "BEFORE UPDATE OR DELETE"),
    ("abdm_callbacks", "abdm_callbacks_legal", "BEFORE UPDATE OR DELETE"),
    ("abdm_host_pauses", "abdm_host_pauses_legal", "BEFORE UPDATE OR DELETE"),
    ("abdm_link_tokens", "abdm_link_tokens_legal", "BEFORE UPDATE OR DELETE"),
    ("abdm_link_tokens", "abdm_link_tokens_insert", "BEFORE INSERT"),
    ("abdm_patient_refs", "abdm_patient_refs_legal", "BEFORE UPDATE OR DELETE"),
    ("abdm_care_contexts", "abdm_care_contexts_legal", "BEFORE UPDATE OR DELETE"),
    ("abdm_care_contexts", "abdm_care_contexts_insert", "BEFORE INSERT"),
    ("abdm_care_context_events", "abdm_care_context_events_insert", "BEFORE INSERT"),
    ("abdm_consent_artefacts", "abdm_consent_artefacts_legal", "BEFORE UPDATE OR DELETE"),
    ("abdm_consent_artefacts", "abdm_consent_artefacts_insert", "BEFORE INSERT"),
    ("abdm_consent_events", "abdm_consent_events_insert", "BEFORE INSERT"),
    ("abdm_hi_transfers", "abdm_hi_transfers_legal", "BEFORE UPDATE OR DELETE"),
    ("abha_verifications", "abha_verifications_legal", "BEFORE UPDATE OR DELETE"),
    ("abha_verifications", "abha_verifications_insert", "BEFORE INSERT"),
    ("abha_verification_attempts", "abha_verification_attempts_legal", "BEFORE UPDATE OR DELETE"),
    ("lab_abdm_profiles", "lab_abdm_profiles_legal", "BEFORE INSERT OR UPDATE OR DELETE"),
    ("abha_agreements", "abha_agreements_abdm_evidence", "BEFORE INSERT"),
)
FUNCTIONS = (REQUESTS_LEGAL, CALLBACKS_LEGAL, PAUSES_LEGAL, LINK_TOKENS_LEGAL, LINK_TOKENS_INSERT, PATIENT_REFS_LEGAL,
             CARE_CONTEXTS_LEGAL, CARE_CONTEXTS_INSERT, CC_EVENTS_INSERT, ARTEFACTS_LEGAL, ARTEFACTS_INSERT,
             CONSENT_EVENTS_INSERT, TRANSFERS_LEGAL, VERIFICATIONS_LEGAL, VERIFICATIONS_INSERT, ATTEMPTS_LEGAL,
             PROFILES_LEGAL, AGREEMENTS_ABDM)
#: Append-only with NO protected value: plan 01's shared guard.
PLAIN_APPEND_ONLY = ("abdm_care_context_events", "abdm_consent_events", "abdm_hi_transfer_items")
#: The columns the service role may UPDATE (each guarded by its table's trigger).
GRANTS = {
    "abdm_requests": REQUEST_MUTABLE,
    "abdm_callbacks": CALLBACK_MUTABLE,
    "abdm_host_pauses": ("paused_until", "reason_code", "consecutive_1022"),
    "abdm_link_tokens": ("abha_address_digest", "abha_address_encrypted", "token_encrypted", "hmac_key_fp",
                         "enc_key_fp"),
    "abdm_patient_refs": ("abha_address_digest", "abha_address_encrypted", "hmac_key_fp", "enc_key_fp"),
    "abdm_care_contexts": ("state", "linked_at", "patient_ref_id", "abha_address_digest", "abha_address_encrypted",
                           "hmac_key_fp", "enc_key_fp"),
    "abdm_consent_artefacts": ("patient_abha_address_digest", "patient_abha_address_encrypted", "raw_encrypted",
                               "hmac_key_fp", "enc_key_fp"),
    "abdm_hi_transfers": ("status", "pages_total", "pages_sent", "attempts", "leased_until", "started_at",
                          "finished_at", "notify_request_id", "push_url_encrypted", "hiu_key_encrypted", "hmac_key_fp",
                          "enc_key_fp"),
    "abha_verifications": ("abha_digest", "abha_encrypted", "abha_address_digest", "abha_address_encrypted",
                           "hmac_key_fp", "enc_key_fp"),
    "abha_verification_attempts": ("txn_encrypted", "abha_address_digest", "abha_address_encrypted", "hmac_key_fp",
                                   "enc_key_fp", "closed_at", "close_reason", "otp_requested_at"),
    "lab_abdm_profiles": ("hip_name", "bridge_is_hip", "bridge_checked_at", "dpa_signed_on", "dpa_reference",
                          "updated_at"),
}


def _create_tables() -> None:
    op.create_table(
        "abdm_host_pauses",
        sa.Column("host", sa.String(16), primary_key=True),
        _ts("paused_until"), sa.Column("reason_code", sa.String(32), nullable=True),
        sa.Column("consecutive_1022", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.CheckConstraint("host IN ('gateway', 'abha')", name="ck_abdm_host_pauses_host"),
        sa.CheckConstraint("consecutive_1022 >= 0", name="ck_abdm_host_pauses_count"))
    op.create_table(
        "lab_abdm_profiles",
        sa.Column("lab_member_id", UUID(as_uuid=True), sa.ForeignKey("members.id", ondelete="RESTRICT"),
                  primary_key=True),
        sa.Column("hip_name", sa.String(15), nullable=True),
        sa.Column("bridge_is_hip", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        _ts("bridge_checked_at"), sa.Column("dpa_signed_on", sa.Date(), nullable=True),
        sa.Column("dpa_reference", sa.String(64), nullable=True), _ts("updated_at", False, "now()"),
        sa.UniqueConstraint("hip_name", name="uq_lab_abdm_profiles_hip_name"),
        sa.CheckConstraint("hip_name IS NULL OR hip_name ~ '^[A-Za-z0-9 ]{1,15}$'", name="ck_lab_abdm_profiles_hip_name"),
        sa.CheckConstraint("(dpa_signed_on IS NULL) = (dpa_reference IS NULL)", name="ck_lab_abdm_profiles_dpa"))
    op.create_table(
        "abdm_callbacks", _id(),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("response_request_id", UUID(as_uuid=True), nullable=True),
        sa.Column("kind", _enum("abdm_callback_kind", KINDS), nullable=False),
        sa.Column("facility_header", sa.String(64), nullable=True),
        sa.Column("bearer_present", sa.Boolean(), nullable=False),
        sa.Column("body_encrypted", sa.Text(), nullable=True), sa.Column("body_sha256", sa.String(64), nullable=True),
        *_fps(), _ts("received_at", False, "now()"),
        sa.Column("status", _enum("abdm_callback_status", CALLBACK_STATUS), nullable=False, server_default="PENDING"),
        sa.Column("drop_reason", _enum("abdm_drop_reason", DROP_REASON), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        _ts("available_at", False, "now()"), _ts("leased_until"), _ts("processed_at"),
        sa.Column("last_error", sa.String(200), nullable=True),
        sa.UniqueConstraint("request_id", name="uq_abdm_callbacks_request_id"),
        sa.CheckConstraint("(status = 'DROPPED') = (drop_reason IS NOT NULL) AND (status = 'DROPPED') = "
                           "(body_encrypted IS NULL)", name="ck_abdm_callbacks_dropped"),
        sa.CheckConstraint("(body_encrypted IS NULL) = (body_sha256 IS NULL) AND (body_encrypted IS NULL OR "
                           "(hmac_key_fp IS NOT NULL AND enc_key_fp IS NOT NULL))", name="ck_abdm_callbacks_body"),
        sa.CheckConstraint("attempts >= 0", name="ck_abdm_callbacks_attempts"))
    op.create_index("ix_abdm_callbacks_due", "abdm_callbacks", ["status", "received_at"])
    op.create_index("ix_abdm_callbacks_response", "abdm_callbacks", ["response_request_id"])
    op.create_table(
        "abdm_patient_refs", _id(), _fk("lab_member_id", "members", False),
        sa.Column("abha_address_digest", sa.String(64), nullable=False),
        sa.Column("abha_address_encrypted", sa.Text(), nullable=False), *_fps(False),
        sa.Column("reference", sa.String(16), nullable=False), _ts("created_at", False, "now()"),
        sa.UniqueConstraint("lab_member_id", "abha_address_digest", name="uq_abdm_patient_refs_lab_address"),
        sa.UniqueConstraint("reference", name="uq_abdm_patient_refs_reference"),
        sa.CheckConstraint("reference ~ '^RHX[A-Z2-7]{10}$'", name="ck_abdm_patient_refs_reference"))
    op.create_table(
        "abdm_care_contexts", _id(), _fk("order_id", "orders", False), _fk("lab_member_id", "members", False),
        sa.Column("reference", sa.String(16), nullable=False), sa.Column("display", sa.String(80), nullable=False),
        sa.Column("hi_type", sa.String(32), nullable=False, server_default="DiagnosticReport"),
        _fk("patient_ref_id", "abdm_patient_refs"),
        sa.Column("abha_address_digest", sa.String(64), nullable=True),
        sa.Column("abha_address_encrypted", sa.Text(), nullable=True), *_fps(),
        sa.Column("state", _enum("abdm_care_context_state", CC_STATE), nullable=False), _ts("linked_at"),
        _ts("created_at", False, "now()"),
        sa.UniqueConstraint("reference", name="uq_abdm_care_contexts_reference"),
        sa.UniqueConstraint("order_id", "lab_member_id", name="uq_abdm_care_contexts_order_lab"),
        sa.CheckConstraint("reference ~ '^RHX[A-Z2-7]{10}$'", name="ck_abdm_care_contexts_reference"),
        sa.CheckConstraint("(abha_address_digest IS NULL) = (abha_address_encrypted IS NULL) AND "
                           "(abha_address_digest IS NULL OR (hmac_key_fp IS NOT NULL AND enc_key_fp IS NOT NULL))",
                           name="ck_abdm_care_contexts_address"),
        sa.CheckConstraint("state IN ('PENDING_LINK', 'LINK_FAILED') OR abha_address_digest IS NOT NULL",
                           name="ck_abdm_care_contexts_address_to_link"))
    op.create_index("ix_abdm_care_contexts_lab_address", "abdm_care_contexts", ["lab_member_id", "abha_address_digest"])
    op.create_table(
        "abdm_link_tokens", _id(), _fk("lab_member_id", "members", False),
        sa.Column("abha_address_digest", sa.String(64), nullable=False),
        sa.Column("abha_address_encrypted", sa.Text(), nullable=False),
        sa.Column("token_encrypted", sa.Text(), nullable=False), *_fps(False), _ts("obtained_at", False, "now()"),
        _ts("expires_at", False), sa.Column("request_id", UUID(as_uuid=True), nullable=True))
    op.create_index("ix_abdm_link_tokens_lab_address", "abdm_link_tokens",
                    ["lab_member_id", "abha_address_digest", "expires_at"])
    op.create_table(
        "abdm_consent_artefacts", _id(), sa.Column("consent_id", sa.String(64), nullable=False),
        _fk("lab_member_id", "members", False), sa.Column("facility_id", sa.String(20), nullable=False),
        sa.Column("hip_id", sa.String(64), nullable=True), sa.Column("schema_version", sa.String(16), nullable=True),
        sa.Column("purpose_code", sa.String(16), nullable=True), sa.Column("hiu_id", sa.String(64), nullable=True),
        sa.Column("hi_types", postgresql.ARRAY(sa.String(32)), nullable=False),
        sa.Column("access_mode", sa.String(16), nullable=True), _ts("date_from"), _ts("date_to"), _ts("data_erase_at"),
        sa.Column("frequency", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("patient_abha_address_digest", sa.String(64), nullable=True),
        sa.Column("patient_abha_address_encrypted", sa.Text(), nullable=True),
        sa.Column("care_contexts", postgresql.JSONB(), nullable=False),
        sa.Column("signature", sa.Text(), nullable=True), sa.Column("raw_encrypted", sa.Text(), nullable=False),
        *_fps(False), _ts("created_at_abdm"), _ts("received_at", False, "now()"), _fk("callback_id", "abdm_callbacks"),
        sa.Column("ack_request_id", UUID(as_uuid=True), nullable=True),
        sa.UniqueConstraint("consent_id", name="uq_abdm_consent_artefacts_consent"),
        sa.CheckConstraint("(patient_abha_address_digest IS NULL) = (patient_abha_address_encrypted IS NULL)",
                           name="ck_abdm_consent_artefacts_address"))
    op.create_table(
        "abdm_consent_events", _id(), _seq(), sa.Column("consent_id", sa.String(64), nullable=False),
        sa.Column("status", _enum("abdm_consent_status", CONSENT), nullable=False),
        _fk("callback_id", "abdm_callbacks"), _ts("recorded_at", False, "clock_timestamp()"),
        sa.UniqueConstraint("seq", name="uq_abdm_consent_events_seq"))
    op.create_index("ix_abdm_consent_events_consent", "abdm_consent_events", ["consent_id", "seq"])
    op.create_table(
        "abdm_hi_transfers", _id(), sa.Column("transaction_id", sa.String(64), nullable=False),
        sa.Column("consent_id", sa.String(64), nullable=False), _fk("consent_artefact_id", "abdm_consent_artefacts"),
        _fk("lab_member_id", "members", False), _fk("callback_id", "abdm_callbacks"), _ts("date_from"), _ts("date_to"),
        sa.Column("push_host", sa.String(255), nullable=True), sa.Column("push_url_encrypted", sa.Text(), nullable=True),
        sa.Column("hiu_key_encrypted", sa.Text(), nullable=True), sa.Column("hiu_nonce", sa.String(64), nullable=True),
        _ts("hiu_key_expiry"), *_fps(),
        sa.Column("status", _enum("abdm_transfer_status", TRANSFER), nullable=False),
        sa.Column("refuse_code", sa.String(32), nullable=True), sa.Column("pages_total", sa.Integer(), nullable=True),
        sa.Column("pages_sent", sa.Integer(), nullable=False, server_default=sa.text("0")),
        _ts("deadline_at", False), sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        _ts("leased_until"), _ts("started_at"), _ts("finished_at"),
        sa.Column("notify_request_id", UUID(as_uuid=True), nullable=True), _ts("created_at", False, "now()"),
        sa.UniqueConstraint("transaction_id", name="uq_abdm_hi_transfers_transaction"),
        sa.CheckConstraint("(push_url_encrypted IS NULL) = (push_host IS NULL) AND (push_url_encrypted IS NULL AND "
                           "hiu_key_encrypted IS NULL OR (hmac_key_fp IS NOT NULL AND enc_key_fp IS NOT NULL))",
                           name="ck_abdm_hi_transfers_protected"),
        sa.CheckConstraint("status <> 'REFUSED' OR refuse_code IS NOT NULL", name="ck_abdm_hi_transfers_refused"),
        sa.CheckConstraint("pages_sent >= 0 AND attempts >= 0 AND (pages_total IS NULL OR pages_sent <= pages_total)",
                           name="ck_abdm_hi_transfers_pages"))
    op.create_index("ix_abdm_hi_transfers_due", "abdm_hi_transfers", ["status", "created_at"])
    op.create_table(
        "abdm_hi_transfer_items", _id(), _fk("transfer_id", "abdm_hi_transfers", False),
        sa.Column("care_context_reference", sa.String(64), nullable=False),
        sa.Column("hi_status", _enum("abdm_hi_item_status", ITEM_STATUS), nullable=False),
        sa.Column("reason", _enum("abdm_hi_item_reason", ITEM_REASON), nullable=True),
        sa.Column("root_report_ids", postgresql.ARRAY(UUID(as_uuid=True)), nullable=False),
        _ts("recorded_at", False, "clock_timestamp()"),
        sa.CheckConstraint("(hi_status = 'ERRORED') = (reason IS NOT NULL)", name="ck_abdm_hi_transfer_items_reason"))
    op.create_index("ix_abdm_hi_transfer_items_transfer", "abdm_hi_transfer_items", ["transfer_id"])
    op.create_table(
        "abha_verifications", _id(), _seq(), _fk("order_id", "orders", False),
        sa.Column("method", _enum("abha_verification_method", METHOD), nullable=False),
        sa.Column("abha_digest", sa.String(64), nullable=True), sa.Column("abha_encrypted", sa.Text(), nullable=True),
        sa.Column("abha_mask", sa.String(20), nullable=True),
        sa.Column("abha_address_digest", sa.String(64), nullable=False),
        sa.Column("abha_address_encrypted", sa.Text(), nullable=False),
        sa.Column("abha_address_mask", sa.String(40), nullable=False),
        sa.Column("kyc_verified", sa.Boolean(), nullable=True), _fk("patient_session_id", "patient_sessions"),
        _fk("member_session_id", "user_sessions"), _fk("api_key_id", "api_keys"),
        sa.Column("declared_actor", sa.String(128), nullable=True), _fk("callback_id", "abdm_callbacks"),
        *_fps(False), _ts("verified_at", False, "clock_timestamp()"),
        sa.UniqueConstraint("seq", name="uq_abha_verifications_seq"),
        sa.CheckConstraint("(abha_digest IS NULL) = (abha_encrypted IS NULL) AND (abha_digest IS NULL) = "
                           "(abha_mask IS NULL)", name="ck_abha_verifications_number"),
        sa.CheckConstraint("CASE method::text WHEN 'DISCOVERY_LINK' THEN callback_id IS NOT NULL AND "
                           "num_nonnulls(patient_session_id, member_session_id, api_key_id, declared_actor) = 0 "
                           "ELSE callback_id IS NULL AND num_nonnulls(patient_session_id, member_session_id, "
                           "api_key_id) = 1 END", name="ck_abha_verifications_evidence"))
    op.create_index("ix_abha_verifications_order", "abha_verifications", ["order_id", "seq"])
    op.create_table(
        "abha_verification_attempts", _id(), _fk("order_id", "orders", False),
        sa.Column("method", _enum("abha_verification_method", METHOD), nullable=False),
        sa.Column("txn_encrypted", sa.Text(), nullable=True),
        sa.Column("abha_address_digest", sa.String(64), nullable=True),
        sa.Column("abha_address_encrypted", sa.Text(), nullable=True), *_fps(), _ts("expires_at", False),
        _ts("otp_requested_at"), _ts("created_at", False, "now()"), _ts("closed_at"),
        sa.Column("close_reason", sa.String(16), nullable=True),
        sa.CheckConstraint("method::text <> 'DISCOVERY_LINK'", name="ck_abha_verification_attempts_method"),
        sa.CheckConstraint("(txn_encrypted IS NULL AND abha_address_encrypted IS NULL) OR "
                           "(hmac_key_fp IS NOT NULL AND enc_key_fp IS NOT NULL)", name="ck_abha_verification_attempts_fp"),
        sa.CheckConstraint("(abha_address_digest IS NULL) = (abha_address_encrypted IS NULL)",
                           name="ck_abha_verification_attempts_address"))
    op.create_index("ix_abha_verification_attempts_order", "abha_verification_attempts", ["order_id", "created_at"])
    op.create_table(
        "abdm_requests", _id(), _seq(), sa.Column("op", _enum("abdm_op", OPS), nullable=False),
        sa.Column("facility_id", sa.String(20), nullable=True), _fk("order_id", "orders"),
        _fk("care_context_id", "abdm_care_contexts"), _fk("root_report_id", "order_reports"),
        _fk("consent_artefact_id", "abdm_consent_artefacts"), _fk("transfer_id", "abdm_hi_transfers"),
        _fk("link_token_id", "abdm_link_tokens"), _fk("retry_of_request_id", "abdm_requests"),
        sa.Column("body_encrypted", sa.Text(), nullable=True), sa.Column("body_sha256", sa.String(64), nullable=True),
        *_fps(), sa.Column("status", _enum("abdm_request_status", REQUEST_STATUS), nullable=False,
                           server_default="QUEUED"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        _ts("available_at", False, "now()"), _ts("leased_until"),
        sa.Column("http_status", sa.SmallInteger(), nullable=True), sa.Column("error_code", sa.String(32), nullable=True),
        sa.Column("error_action", sa.String(20), nullable=True), sa.Column("last_error", sa.String(200), nullable=True),
        sa.Column("answer_status", sa.String(32), nullable=True), _ts("created_at", False, "now()"), _ts("sent_at"),
        _ts("answered_at"), _fk("answered_by_callback_id", "abdm_callbacks"),
        sa.UniqueConstraint("seq", name="uq_abdm_requests_seq"),
        sa.CheckConstraint(f"op::text NOT IN ({', '.join(repr(o) for o in NO_RETRY)}) OR body_encrypted IS NULL",
                           name="ck_abdm_requests_no_retry_body"),
        sa.CheckConstraint("(body_encrypted IS NULL) = (body_sha256 IS NULL) AND (body_encrypted IS NULL OR "
                           "(hmac_key_fp IS NOT NULL AND enc_key_fp IS NOT NULL))", name="ck_abdm_requests_body"),
        sa.CheckConstraint("attempts >= 0", name="ck_abdm_requests_attempts"))
    op.create_index("ix_abdm_requests_due", "abdm_requests", ["status", "available_at"])
    op.create_index("ix_abdm_requests_order", "abdm_requests", ["order_id"])
    op.create_index("ix_abdm_requests_care_context", "abdm_requests", ["care_context_id"])
    # The link-token's request and the care-context events' request/callback (created after the ledger).
    op.create_foreign_key("abdm_link_tokens_request_id_fkey", "abdm_link_tokens", "abdm_requests", ["request_id"],
                          ["id"], ondelete="RESTRICT")
    op.create_table(
        "abdm_care_context_events", _id(), _seq(), _fk("care_context_id", "abdm_care_contexts", False),
        sa.Column("kind", _enum("abdm_care_context_event_kind", CC_EVENT), nullable=False),
        _fk("root_report_id", "order_reports"), _fk("request_id", "abdm_requests"), _fk("callback_id", "abdm_callbacks"),
        _ts("recorded_at", False, "clock_timestamp()"),
        sa.UniqueConstraint("seq", name="uq_abdm_care_context_events_seq"))
    op.create_index("ix_abdm_care_context_events_cc", "abdm_care_context_events", ["care_context_id", "seq"])


def upgrade() -> None:
    for name, values in (("abdm_op", OPS), ("abdm_callback_kind", KINDS), ("abdm_request_status", REQUEST_STATUS),
                         ("abdm_callback_status", CALLBACK_STATUS), ("abdm_drop_reason", DROP_REASON),
                         ("abdm_care_context_state", CC_STATE), ("abdm_care_context_event_kind", CC_EVENT),
                         ("abdm_consent_status", CONSENT), ("abdm_transfer_status", TRANSFER),
                         ("abdm_hi_item_status", ITEM_STATUS), ("abdm_hi_item_reason", ITEM_REASON),
                         ("abha_verification_method", METHOD)):
        postgresql.ENUM(*values, name=name).create(op.get_bind())
    # New enum values: used below only through ::text (a new value cannot be used in its own transaction).
    op.execute("ALTER TYPE abha_agreement_channel ADD VALUE IF NOT EXISTS 'ABHA_HOLDER_OTP'")
    op.execute("ALTER TYPE abha_agreement_channel ADD VALUE IF NOT EXISTS 'ABDM_PHR_LINK'")
    op.execute("ALTER TYPE otp_purpose ADD VALUE IF NOT EXISTS 'ABDM_LINK'")
    op.execute("ALTER TYPE message_template ADD VALUE IF NOT EXISTS 'ABDM_LINK_OTP'")
    _create_tables()

    # ---- existing tables
    for table in ("orders", "patients"):
        op.add_column(table, sa.Column("abha_address_digest", sa.String(64), nullable=True))
        op.add_column(table, sa.Column("abha_address_encrypted", sa.Text(), nullable=True))
        op.add_column(table, sa.Column("abha_address_mask", sa.String(40), nullable=True))
        op.create_check_constraint(f"ck_{table}_abha_address_complete", table,
                                   "(abha_address_digest IS NULL) = (abha_address_encrypted IS NULL) AND "
                                   "(abha_address_digest IS NULL) = (abha_address_mask IS NULL)")
    op.create_check_constraint("ck_patients_abha_address_keyed", "patients",
                               "abha_address_digest IS NULL OR (hmac_key_fp IS NOT NULL AND enc_key_fp IS NOT NULL)")
    op.add_column("order_reports", sa.Column("interpreter_name", sa.String(120), nullable=True))
    op.add_column("order_reports", sa.Column("interpreter_registration", sa.String(40), nullable=True))
    op.add_column("order_reports", sa.Column("interpreter_hpr_id", sa.String(14), nullable=True))
    op.add_column("order_reports", sa.Column("conclusion", sa.String(300), nullable=True))
    op.create_check_constraint("ck_order_reports_interpreter", "order_reports",
                               "(interpreter_name IS NULL) = (interpreter_registration IS NULL) AND "
                               "(interpreter_hpr_id IS NULL OR (interpreter_name IS NOT NULL AND "
                               "interpreter_hpr_id ~ '^[0-9]{14}$'))")
    op.add_column("abha_agreements", sa.Column("abha_verification_id", UUID(as_uuid=True),
                                               sa.ForeignKey("abha_verifications.id", ondelete="RESTRICT"),
                                               nullable=True))
    op.add_column("abha_agreements", sa.Column("callback_id", UUID(as_uuid=True),
                                               sa.ForeignKey("abdm_callbacks.id", ondelete="RESTRICT"), nullable=True))
    op.drop_constraint("ck_abha_agreements_evidence", "abha_agreements", type_="check")
    op.create_check_constraint("ck_abha_agreements_evidence", "abha_agreements", NEW_EVIDENCE)
    op.drop_constraint("ck_otp_challenges_order", "otp_challenges", type_="check")
    op.create_check_constraint("ck_otp_challenges_order", "otp_challenges",
                               "(purpose::text IN ('ORDER_ACCESS', 'ORDER_CODE_AT_LAB', 'ABDM_LINK')) = "
                               "(order_id IS NOT NULL)")

    # ---- guards
    for sql in FUNCTIONS:
        op.execute(sql)
    for table, fn, timing in TRIGGERS:
        op.execute(f"CREATE TRIGGER trg_{fn} {timing} ON {table} FOR EACH ROW EXECUTE FUNCTION public.{fn}()")
    for table in PLAIN_APPEND_ONLY:
        op.execute(f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION append_only_guard()")
    for table in TABLES:
        op.execute(f"REVOKE UPDATE, DELETE, TRUNCATE ON {table} FROM network_app")
    for table, cols in GRANTS.items():
        op.execute(f"GRANT UPDATE ({', '.join(cols)}) ON {table} TO network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    for table, fn, _timing in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS trg_{fn} ON {table}")
    op.drop_constraint("ck_otp_challenges_order", "otp_challenges", type_="check")
    op.create_check_constraint("ck_otp_challenges_order", "otp_challenges",
                               "(purpose::text IN ('ORDER_ACCESS', 'ORDER_CODE_AT_LAB')) = (order_id IS NOT NULL)")
    op.drop_constraint("ck_abha_agreements_evidence", "abha_agreements", type_="check")
    op.drop_column("abha_agreements", "callback_id")
    op.drop_column("abha_agreements", "abha_verification_id")
    op.create_check_constraint("ck_abha_agreements_evidence", "abha_agreements", OLD_EVIDENCE)
    op.drop_constraint("ck_order_reports_interpreter", "order_reports", type_="check")
    for column in ("conclusion", "interpreter_hpr_id", "interpreter_registration", "interpreter_name"):
        op.drop_column("order_reports", column)
    op.drop_constraint("ck_patients_abha_address_keyed", "patients", type_="check")
    for table in ("orders", "patients"):
        op.drop_constraint(f"ck_{table}_abha_address_complete", table, type_="check")
        for column in ("abha_address_mask", "abha_address_encrypted", "abha_address_digest"):
            op.drop_column(table, column)
    op.drop_constraint("abdm_link_tokens_request_id_fkey", "abdm_link_tokens", type_="foreignkey")
    for table in ("abdm_care_context_events", "abdm_requests", "abha_verification_attempts", "abha_verifications",
                  "abdm_hi_transfer_items", "abdm_hi_transfers", "abdm_consent_events", "abdm_consent_artefacts",
                  "abdm_link_tokens", "abdm_care_contexts", "abdm_patient_refs", "abdm_callbacks", "lab_abdm_profiles",
                  "abdm_host_pauses"):
        op.drop_table(table)
    for sql in FUNCTIONS:
        name = sql.split("FUNCTION public.", 1)[1].split("(", 1)[0]
        op.execute(f"DROP FUNCTION IF EXISTS public.{name}()")
    for name in ("abdm_op", "abdm_callback_kind", "abdm_request_status", "abdm_callback_status", "abdm_drop_reason",
                 "abdm_care_context_state", "abdm_care_context_event_kind", "abdm_consent_status",
                 "abdm_transfer_status", "abdm_hi_item_status", "abdm_hi_item_reason", "abha_verification_method"):
        op.execute(f"DROP TYPE IF EXISTS {name}")
    # The added enum values (ABHA_HOLDER_OTP, ABDM_PHR_LINK, ABDM_LINK, ABDM_LINK_OTP) stay: PostgreSQL cannot drop one;
    # rows using them block the downgrade (app/migration_guard.py).
