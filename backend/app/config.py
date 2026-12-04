"""Service settings (API and worker).

Read from the environment and, for local development, from ``backend/.env``.

★ WHAT THE SERVICE MUST NOT HOLD. The owner role's URL (migrations only) and the
  database container's passwords never belong to the API or worker: the owner can
  disable the audit triggers and drop tables. ``MIGRATION_DATABASE_URL`` is not a
  setting at all, and outside local/test the service refuses to start if any of
  those values is present in its environment. Migrations read their own file,
  ``backend/alembic/.env``. (Round-2 review: an earlier version read the repository
  .env, which held everything, so "the API has no owner credentials" was false.)

★ THE SERVICE REFUSES TO START without valid keys — and never prints a rejected
  value: ``hide_input_in_errors``. A key with a trailing newline is the commonest
  real mistake, and the crash message would otherwise put the key in the log.

★ ``ENVIRONMENT`` has no default. A deployment that forgets it must fail, not run
  as "local".
"""

from __future__ import annotations

import os
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from cryptography.fernet import Fernet
from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.india import IndianState

BACKEND_ROOT = Path(__file__).resolve().parents[1]
_DOCUMENT_PREFIX = re.compile(r"[A-Z]{1,4}")  # fullmatch (P7-14)
#: Plan 06 review round 2 (Q-14): Part B (task B8) sets this to True ONLY after confirming against ABDM's sandbox that
#: the callback-token verifier, the consent-artefact signature verifier and the replay store follow ABDM's real formats
#: and keys. Until then ABDM_ENABLED=true is refused outside local/test — a code change, never a setting.
ABDM_B8_FORMATS_CONFIRMED = False
_SUPPORT_PHONE = re.compile(r"\+?[0-9][0-9 -]{5,18}[0-9]")  # fullmatch (review round 2, spec M-7)
_SUPPORT_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_HEX_KEY = re.compile(r"[0-9a-f]{64,}")  # used with fullmatch: "$" would accept a trailing newline
#: Plan 04B: MinIO's root credentials are refused like the database owner's (the service uses a restricted user).
_FORBIDDEN_IN_SERVICE_ENV = ("MIGRATION_DATABASE_URL", "NETWORK_OWNER_PASSWORD", "POSTGRES_PASSWORD", "MINIO_ROOT_USER",
                             "MINIO_ROOT_PASSWORD")


#: The upload route's fixed body ceiling (bytes); REPORT_MAX_BYTES is the configured cap below it.
UPLOAD_BODY_CEILING = 25 * 1024 * 1024


def _env_file() -> Path | None:
    return None if os.environ.get("ORDER_NETWORK_NO_ENV_FILE") else BACKEND_ROOT / ".env"


class ForbiddenServiceSecretError(ValueError):
    """The service's env file holds a value only migrations or the database container may hold."""


def _refuse_owner_values_in_env_file(env_file: Any) -> None:
    if not env_file or not isinstance(env_file, (str, Path)) or not Path(env_file).exists():
        return
    keys = {line.split("=", 1)[0].strip() for line in Path(env_file).read_text().splitlines()
            if "=" in line and not line.lstrip().startswith("#")}
    present = sorted(keys & set(_FORBIDDEN_IN_SERVICE_ENV))
    if present:
        # Names only — never values.
        raise ForbiddenServiceSecretError(
            f"{env_file} must not contain {', '.join(present)}: those belong to backend/alembic/.env "
            "or the repository-root .env, never to the API or worker.")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_env_file(), env_file_encoding="utf-8", extra="ignore",
                                      hide_input_in_errors=True)

    ENVIRONMENT: Literal["local", "test", "staging", "production"]
    SERVICE_NAME: str = "order-network"

    #: The restricted role (network_app). The only database credential the service holds.
    DATABASE_URL: str

    #: Keyed digest for equality lookups of identifiers (ABHA, phone). 32+ random bytes, hex.
    PII_HMAC_KEY: str
    PII_HMAC_KEY_PREVIOUS: str | None = None
    #: Fernet key for reading identifiers back.
    PII_ENCRYPTION_KEY: str
    PII_ENCRYPTION_KEY_PREVIOUS: str | None = None
    #: Keyed references to people in the APPEND-ONLY audit trail (crypto.subject_ref).
    #: Rotating it: move the old key to AUDIT_REF_KEYS_RETIRED (kept while its audit rows
    #: must stay findable)...
    AUDIT_REF_KEY: str
    #: Every audit-reference key ever retired, comma-separated. Audit rows are append-only
    #: and can never be re-keyed, so a retired key is kept for as long as any row made with
    #: it must stay findable — not just the most recent one.
    AUDIT_REF_KEYS_RETIRED: Annotated[list[str], NoDecode] = []

    #: ABDM is a connector, not a foundation: the core works with it off.
    ABDM_ENABLED: bool = False

    # ---- plan 06: the ABDM connector (Part A — tested against the fake gateway only; NOT on the sandbox).
    #: Connection. The environment derives X-CM-ID, the gateway and ABHA hosts and the FHIR facility system.
    ABDM_ENVIRONMENT: Literal["sandbox", "production"] = "sandbox"
    #: Overrides for the local fake gateway — refused outside local/test.
    ABDM_GATEWAY_BASE_URL: str | None = None
    ABDM_ABHA_BASE_URL: str | None = None
    ABDM_CLIENT_ID: str | None = None
    ABDM_CLIENT_SECRET: SecretStr | None = None
    #: What ``PATCH bridge/url`` registers (our public base, ending with the mount below).
    ABDM_CALLBACK_PUBLIC_BASE_URL: str | None = None
    ABDM_CALLBACK_MOUNT: str = "/abdm"
    #: Policy — the owner's decisions OD6-1..OD6-8, built with the RECOMMENDED answers as defaults.
    ABDM_LINK_POLICY: Literal["PER_ORDER_AGREEMENT", "AUTO_UNLESS_DECLINED"] = "PER_ORDER_AGREEMENT"
    ABDM_SMS_NOTIFY_POLICY: Literal["OFF", "AFTER_AGREEMENT", "ALWAYS"] = "AFTER_AGREEMENT"
    ABDM_DISCOVERY_POLICY: Literal["OFF", "STRICT_AGREED_ONLY", "STRICT_UNLESS_DECLINED"] = "STRICT_AGREED_ONLY"
    ABDM_LINK_QUIET_MINUTES: int = 60
    ABDM_WITHDRAWN_SERVE: Literal["NOTHING", "ENTERED_IN_ERROR"] = "NOTHING"
    #: OD6-5: ABHA creation (Aadhaar OTP) is NOT built; true is refused.
    ABHA_CREATION_ENABLED: bool = False
    #: OD6-6: a lab is ready only with a recorded data-processing agreement; false only in local/test.
    ABDM_REQUIRE_LAB_DPA: bool = True
    ABDM_STRUCTURED_REPORTS: Literal["WHEN_AVAILABLE", "REQUIRED"] = "WHEN_AVAILABLE"
    #: Mechanics.
    #: Security review C-1: how a callback's bearer token is checked. PRESENCE (a non-empty token) is allowed only in
    #: local/test; outside them ABDM_ENABLED=true needs JWT — an RS256 token whose issuer, audience, expiry and signature
    #: (against ABDM_CALLBACK_TOKEN_PUBLIC_KEYS and/or ABDM_CALLBACK_JWKS_URL) are verified. Part B (B8) binds these to
    #: ABDM's REAL keys and claims (NHA has not published them: ticket Q3).
    ABDM_CALLBACK_TOKEN_VERIFY: Literal["PRESENCE", "JWT"] = "PRESENCE"
    ABDM_CALLBACK_TOKEN_ISSUER: str | None = None
    ABDM_CALLBACK_TOKEN_AUDIENCE: str | None = None
    #: Comma-separated base64 DER SubjectPublicKeyInfo RSA public keys.
    ABDM_CALLBACK_TOKEN_PUBLIC_KEYS: Annotated[list[str], NoDecode] = []
    ABDM_CALLBACK_JWKS_URL: str | None = None
    ABDM_CALLBACK_TOKEN_LEEWAY_SECONDS: int = 30
    ABDM_TOKEN_REFRESH_MARGIN_SECONDS: int = 60
    ABDM_HTTP_TIMEOUT_SECONDS: float = 10
    ABDM_MAX_ATTEMPTS: int = 8
    ABDM_CALLBACK_WAIT_MINUTES: int = 30
    ABDM_BACKOFF_1022_SECONDS: int = 60
    ABDM_BACKOFF_MAX_SECONDS: int = 900
    ABDM_BLOCK_1027_HOURS: int = 24
    ABDM_POLL_SECONDS: float = 0.2
    ABDM_DISCOVERY_BUDGET_SECONDS: float = 8
    ABDM_REORDER_WAIT_SECONDS: int = 30
    ABDM_TRANSFER_DEADLINE_MINUTES: int = 20
    ABDM_TRANSFER_MAX_PAGE_BYTES: int = 4_000_000
    #: Review round 1 (security minor, owner Q3): refuse a second record request inside the artefact's frequency window.
    #: Default false until B5 confirms what ABDM's ``frequency`` means; the frequency is recorded either way.
    ABDM_ENFORCE_CONSENT_FREQUENCY: bool = False
    #: Review round 1 (P-18): a lab missing from ABDM's bridge list stops being SERVED only after this many hours of
    #: confirmed absence (one missed check never cuts off a patient's linked records); visible to the operator.
    ABDM_BRIDGE_REMOVAL_GRACE_HOURS: int = 72
    #: Review round 1 (P-13): a callback token needs ``iat``; exp − iat at most this, iat at most 60 s in the future.
    ABDM_CALLBACK_TOKEN_MAX_LIFETIME_SECONDS: int = 600
    #: Review round 2 (Q-14 — B8 as a hard gate): the consent artefact's signature is VERIFIED (RS256 over the canonical
    #: consent detail, against these keys — our reading of ABDM's format, UNCONFIRMED until Part B, B5/B8); an
    #: artefact whose signature does not verify is stored but NEVER served. NONE (local/test only): nothing verifies,
    #: so nothing is served.
    ABDM_CONSENT_SIGNATURE_VERIFY: Literal["NONE", "RS256"] = "NONE"
    ABDM_CONSENT_SIGNATURE_PUBLIC_KEYS: Annotated[list[str], NoDecode] = []
    #: Review round 2 (Q-14): a verified callback token is remembered with its body's digest for its lifetime; the same
    #: token with ANOTHER body is dropped TOKEN_REPLAYED. OFF only in local/test.
    ABDM_TOKEN_REPLAY_STORE: Literal["OFF", "DATABASE"] = "DATABASE"
    #: Review round 1 (security minors / data M-10): failed callback posts allowed per source address a minute (then
    #: dropped RATE_LIMITED without a token check), and metadata rows kept per (minute, reason) — every drop is counted.
    ABDM_CALLBACK_FAILED_PER_IP_PER_MINUTE: int = 60
    #: Coordinator ruling C-12: the proxies (exact addresses) whose X-Forwarded-For names the real caller. Empty: the
    #: connecting address is the caller. The limit above never applies to a post with a valid token.
    ABDM_TRUSTED_PROXIES: Annotated[list[str], NoDecode] = []
    ABDM_DROPPED_ROWS_PER_MINUTE: int = 20
    ABDM_DROP_COUNTS_RETENTION_DAYS: int = 30
    #: Review round 1 (security minor M-4): processed DISCOVER / LINK_INIT bodies are purged after this many days.
    ABDM_DISCOVERY_RETENTION_DAYS: int = 7
    #: Review round 1 (P-1, P-14): a link init / confirm for an order not yet bound must name a care context a verified
    #: discovery offered to that address within this many minutes; at most this many DISCOVERs per ABHA address a minute.
    ABDM_DISCOVERY_LINK_WINDOW_MINUTES: int = 30
    ABDM_DISCOVER_PER_ADDRESS_PER_MINUTE: int = 10
    #: Review round 1 (P-19): one dispatcher pass sends at most this many rows; after this many timeouts in a row a host
    #: pauses ABDM_TIMEOUT_PAUSE_SECONDS, doubling to ABDM_BACKOFF_MAX_SECONDS; ABDM throttling (1022) never uses up a
    #: row's attempts but ends it EXPIRED_THROTTLED after ABDM_THROTTLE_CAP_MINUTES; a 1016 gets ONE replacement row,
    #: ABDM_1016_RETRY_DELAY_SECONDS later, then CLOCK_SKEW for the operator.
    ABDM_DISPATCH_ROWS_PER_PASS: int = 20
    ABDM_TIMEOUT_PAUSE_AFTER: int = 2
    ABDM_TIMEOUT_PAUSE_SECONDS: int = 5
    ABDM_THROTTLE_CAP_MINUTES: int = 120
    ABDM_1016_RETRY_DELAY_SECONDS: int = 5
    #: Review round 2 (data M-3): after this many ABDM-1016 answers in a row the whole host pauses this long, reason
    #: CLOCK_SKEW (the operator's alert) — fix the clock, then the pause runs out or a success clears it.
    ABDM_CLOCK_SKEW_AFTER: int = 3
    ABDM_CLOCK_SKEW_PAUSE_SECONDS: int = 900
    #: Review round 1 (security minor M-6): the ABDM client NEVER reads HTTP(S)_PROXY from the environment; a proxy is
    #: used only when set here.
    ABDM_HTTP_PROXY: str | None = None
    ABDM_LINK_TOKEN_TTL_DAYS: int = 180
    ABDM_CERT_CACHE_SECONDS: int = 3600
    ABHA_VERIFY_OTP_PER_ORDER_PER_DAY: int = 3
    #: Review C-7 (revised): an anti-spam backstop on SENDER-initiated ABHA codes to one ABHA a day, across all senders
    #: (each sender also has ABHA_VERIFY_OTP_PER_ORDER_PER_DAY per order and per ABHA). The patient's own route is
    #: never counted here.
    ABHA_VERIFY_SENDER_OTP_PER_ABHA_PER_DAY: int = 10
    #: Review C-7 (completed): PATIENT-initiated codes (through order links) to one ABHA a day across ALL orders, and per
    #: (order phone, ABHA) — a new order never resets them; senders never use them up.
    ABHA_VERIFY_PATIENT_OTP_PER_ABHA_PER_DAY: int = 5
    ABHA_VERIFY_PATIENT_OTP_PER_PHONE_PER_ABHA_PER_DAY: int = 3
    ABHA_VERIFY_ATTEMPT_MINUTES: int = 10

    #: Where people open links (invites). The web app (plan WEB) serves /join/<token>.
    PUBLIC_WEB_BASE_URL: str = "http://localhost:5173"
    #: Messaging provider. Release 1 ecosystem phase: "capture" keeps every message in the local
    #: outgoing_messages table; nothing leaves the machine (design §10).
    MESSAGING_PROVIDER: Literal["capture"] = "capture"
    INVITE_TTL_DAYS: int = 14
    SIGNUP_MAX_PER_DESTINATION_PER_DAY: int = 3
    SIGNUP_MAX_PER_HOUR: int = 100
    OTP_TTL_SECONDS: int = 300
    OTP_MAX_ATTEMPTS: int = 5
    OTP_MAX_PER_DESTINATION_15MIN: int = 3
    OTP_MAX_PER_DESTINATION_DAY: int = 10
    SESSION_TTL_HOURS: int = 12
    #: Plan WEB B4 (W-4, owner decision OD-W2): a dashboard session with no request for this many minutes is dead (the
    #: browser signs out after 15; its keep-alive is a normal request at most every 5 minutes of activity).
    SESSION_IDLE_MINUTES: int = 30
    #: An APP member's one-time link to collect an API key (review round 1, V-I3).
    KEY_CLAIM_TTL_HOURS: int = 48
    #: Staff invites + nominations one member may send per 24 hours (review round 1).
    MEMBER_INVITES_PER_DAY: int = 50
    #: Active API keys one member may hold (review round 2).
    MAX_ACTIVE_KEYS_PER_MEMBER: int = 10
    #: No new API key (claim link or self-service) this long after a contact change completes (review round 3).
    KEY_CLAIM_COOLDOWN_AFTER_CONTACT_CHANGE_HOURS: int = 72

    # ---- plan 04A: orders. Timers are configuration, not code (design §4.3).
    #: Remind the patient (and note it for the clinic) when no lab was chosen/confirmed after this long.
    ORDER_REMINDER_AFTER_HOURS: float = 24
    #: EXPIRED when the order has waited for the patient this long (7 days).
    ORDER_EXPIRE_AFTER_HOURS: float = 168
    #: A SENT order not accepted after this long alerts the clinic and the patient (who may choose another lab).
    ORDER_ACCEPT_ALERT_AFTER_HOURS: float = 24
    #: A patient link lives for the choice window plus a day; each opening still needs an OTP.
    PATIENT_LINK_TTL_HOURS: int = 192
    #: What one correct OTP on a link buys: this long on that ONE order.
    PATIENT_SESSION_MINUTES: int = 30
    #: "Decide later" codes a lab may look up per hour (found or not), and redemptions it may try per hour — separate
    #: allowances, sized for a busy collection centre (round 1, O-13).
    ORDER_CODE_LOOKUPS_PER_LAB_PER_HOUR: int = 120
    ORDER_CODE_REDEEMS_PER_LAB_PER_HOUR: int = 120
    #: Per code (security review, plan 04A — never one counter shared by all labs, or one lab could lock the patient
    #: out at the lab they walk into). A fresh code from the patient's link starts fresh windows.
    #: OTP messages sent to the patient for one code, whichever labs ask (anti-spray):
    ORDER_CODE_OTP_SENDS_PER_CODE_PER_HOUR: int = 5
    #: Redemption attempts by ONE lab on one code (another lab's failures never count here):
    ORDER_CODE_REDEEMS_PER_LAB_PER_CODE_PER_HOUR: int = 5
    #: Different labs that may try one code; labs already trying it continue:
    ORDER_CODE_LABS_PER_CODE_PER_HOUR: int = 3
    #: Webhooks: per-request timeout, parallel deliveries (at most one per member), attempt budget.
    WEBHOOK_TIMEOUT_SECONDS: float = 10
    WEBHOOK_CONCURRENCY: int = 8
    WEBHOOK_MAX_ATTEMPTS: int = 15
    #: Round 1: an ACCEPTED order with no progress this long → the clinic is flagged and the patient told (never a
    #: silent cancel); a SENT order the lab ignores this long goes back to the patient; no order waits forever.
    ORDER_ACCEPTED_STALL_AFTER_HOURS: float = 72
    ORDER_SENT_RETURN_AFTER_HOURS: float = 72
    ORDER_MAX_LIFETIME_HOURS: float = 720
    #: A timer action that keeps failing for one order is skipped after this many tries (round 1, I7).
    TIMER_MAX_FAILURES: int = 5
    #: Round 2: a poisoned order is not skipped for ever — it is tried again this long after its last failure.
    TIMER_RETRY_AFTER_MINUTES: float = 60
    #: Round 2: how many times a lab may ask for a new sample on one order (each one texts the patient).
    ORDER_MAX_RECOLLECTIONS: int = 3
    #: Round 2: patient links issued for one order per 24 hours, beyond which the clinic's "resend link" is refused.
    ORDER_LINKS_PER_ORDER_PER_DAY: int = 5
    #: Round 3: patient-link texts to one phone per 24 hours across ALL its orders (the resend route refuses past it).
    PATIENT_LINKS_PER_PHONE_PER_DAY: int = 10
    #: Plan 05 (P5-18, OD-4; review round 1, G-1): orders from ONE family app to one phone in a rolling 24 hours (429
    #: above it). Doctor orders are never refused by it.
    ORDERS_PER_PHONE_PER_DAY: int = 10
    #: Plan 05 (P5-19, OD-4, NB-017; G-1/H-1): once one sender (per clinic for an EHR) queued this many patient texts to
    #: a phone in a rolling 24 hours, its ROUTINE ones are held and summed up in one text the next morning. ESSENTIAL
    #: texts are always sent (and counted).
    PATIENT_TEXTS_PER_PHONE_PER_DAY: int = 10
    #: Review round 2 (H-4): texts a FAMILY APP's own actions cause to one phone in a rolling 24 hours (order link,
    #: code, "sent to", cancelled — never lab, timer or result texts). An action that would exceed it gets 429
    #: TOO_MANY_TEXTS_FOR_PHONE before anything is stored or sent.
    APP_TEXTS_PER_PHONE_PER_DAY: int = 20
    #: Plan 05: the hour (India time, 0–24) from which the morning summary of yesterday's held texts goes out.
    PHONE_SUMMARY_HOUR_IST: int = 9
    #: Round 2: a receiver answering 4xx (other than 408/429) is refused for good after this many attempts.
    WEBHOOK_MAX_ATTEMPTS_CLIENT_ERROR: int = 3
    #: On stop, the webhook dispatcher waits this long for deliveries in flight, then cancels them (round 1, C2).
    WEBHOOK_STOP_GRACE_SECONDS: float = 5
    #: OTP allowances per destination, PER PURPOSE (round 1, I5): a lab asking for codes at the counter can never use
    #: up the codes a patient needs to open their own link, nor a staff member's sign-in codes.
    PATIENT_OTP_MAX_PER_DESTINATION_15MIN: int = 3
    PATIENT_OTP_MAX_PER_DESTINATION_DAY: int = 10
    CODE_AT_LAB_OTP_MAX_PER_DESTINATION_15MIN: int = 3
    CODE_AT_LAB_OTP_MAX_PER_DESTINATION_DAY: int = 10
    #: How often the worker checks the order timers.
    TIMER_SWEEP_SECONDS: int = 60
    #: Captured message bodies that carried a live link, code or OTP are redacted after this long (capture only;
    #: a real provider's copy is redacted right after delivery).
    MESSAGE_SECRET_RETENTION_HOURS: int = 24

    # ---- plan 04B: results. Report files live in S3-compatible storage (MinIO locally), encrypted by the API before
    #: they arrive (ruling R4B-2), read only through the API (R4B-3). A restricted storage user, never MinIO's root.
    STORAGE_ENDPOINT_URL: str | None = None
    STORAGE_REGION: str = "us-east-1"
    STORAGE_BUCKET: str | None = None
    STORAGE_ACCESS_KEY: str | None = None
    STORAGE_SECRET_KEY: str | None = None
    STORAGE_TIMEOUT_SECONDS: float = 30
    #: The largest report PDF accepted (bytes). The upload route's own body ceiling is fixed at 25 MiB above it.
    REPORT_MAX_BYTES: int = 20 * 1024 * 1024
    #: How long a download link works after the API issued it (after authorisation).
    REPORT_LINK_TTL_SECONDS: int = 300
    #: An uploaded file must be attached to a report by the same lab within this long.
    REPORT_FILE_ATTACH_HOURS: float = 24
    #: Round 1 (security M-2): uploaded files not yet attached to a report, per lab and order, in 24 hours.
    REPORT_UNATTACHED_FILES_PER_ORDER_PER_DAY: int = 10
    #: Round 1 (security M-5): AUTOMATIC result texts (new report / correction) per order per 24 hours. Past it the
    #: report is stored and the doctor told as usual; the patient's link from the earlier text keeps working.
    RESULT_TEXTS_PER_ORDER_PER_DAY: int = 5
    #: Round 3 (E-5): a lab's corrections + withdrawals per order per 24 hours; the next one gets 429.
    REPORT_CHANGES_PER_ORDER_PER_DAY: int = 5
    #: Round 3 (E-5): completion / correction / withdrawal texts within this many minutes of the last one are merged
    #: into ONE later text that points to the current link.
    RESULT_TEXT_MERGE_MINUTES: float = 10
    #: A patient's RESULT link lives this long (each opening still needs an OTP); the clinic can resend it.
    RESULT_LINK_TTL_HOURS: int = 720
    #: Plan WEB task B1a (O-5, ruling W-3; owner decision OD-W3): links the PATIENT asks for themselves ("Text me a new
    #: link", always to the ORDER's own phone) — at most this many per ORDER per India day (database clock) …
    PATIENT_SELF_LINKS_PER_ORDER_PER_INDIA_DAY: int = 2
    #: … and none within this many minutes of the order's last self-requested link. Never one count per phone shared by
    #: senders (DONT-DO #62); never the clinic's resends, the lab's result texts or the routine-text ceiling.
    PATIENT_SELF_LINK_MIN_MINUTES: int = 10
    #: Web review round 2 (Z-13, SEC2-1): across ORDERS, at most this many self-requested links per (order's sender,
    #: clinic, phone) per India day — in that sender's own bucket (H-1), so one sender never blocks another (DONT-DO
    #: #62). Beyond it the routes answer the same 202 and nothing is sent …
    PATIENT_SELF_LINKS_PER_SENDER_PHONE_PER_INDIA_DAY: int = 4
    #: … and at most this many self-requested links per ORDER over its whole life (a 90-day results window cannot be
    #: farmed every day).
    PATIENT_SELF_LINKS_PER_ORDER_LIFETIME: int = 6
    #: A RESULT link is sent to a patient who asks only while the order's latest report is younger than this (W-14).
    PATIENT_SELF_LINK_RESULTS_WINDOW_DAYS: int = 90
    #: Plan WEB B1d: the morning summary adds "Lost your link? Open <web>/o/new …" to each order the patient's own
    #: ``find`` would serve. OFF until the owner answers OD-W3 and the wording is DLT-registered.
    PHONE_SUMMARY_NEW_LINK_LINE: bool = False
    #: Design §4.2a: an unacknowledged critical result goes to the clinic's admins after this long.
    CRITICAL_ESCALATE_AFTER_MINUTES: float = 30
    #: SAMPLE_COLLECTED / IN_TESTING / REPORT_READY unchanged this long → clinic flag, patient and lab told (R4B-12).
    ORDER_RESULT_STALL_AFTER_HOURS: float = 168

    # ---- plan 07: money (design §9). None of these is a secret. Nothing is charged in the ecosystem phase: price list
    #: v1 is ₹0 and the per-order fee needs BOTH this switch and a price list that enables it (P7-2; lawyer Q-L1).
    BILLING_PER_ORDER_FEE_ALLOWED: bool = False
    #: P7-19 (OD7-5): suspending a lab for NON_PAYMENT is refused (422) while this is false; when true, only for a lab
    #: past its grace period with money owed.
    BILLING_NON_PAYMENT_SUSPENSION_ALLOWED: bool = False
    #: P7-17 (OD7-6): an invoice is due this many days after issue; then this many days of grace.
    BILLING_PAYMENT_TERMS_DAYS: int = 15
    BILLING_GRACE_DAYS: int = 30
    #: P7-8: how often the worker turns order history into usage-ledger rows, and the rows per batch.
    BILLING_SWEEP_SECONDS: int = 300
    BILLING_SWEEP_BATCH: int = 5000
    #: P7-14: document-number prefixes (NW/2627/00001, NWC/2627/00001); 1-4 capital letters.
    BILLING_INVOICE_PREFIX: str = "NW"
    BILLING_CREDIT_NOTE_PREFIX: str = "NWC"
    #: P7-26: the supplier on every invoice. An empty NETWORK_GSTIN = not GST-registered (INVOICE, no GST; OD7-7). A
    #: non-zero document is refused while the name, state or address is missing (the network's name is OPEN, §14.4).
    NETWORK_LEGAL_NAME: str | None = None
    NETWORK_GSTIN: str | None = None
    NETWORK_STATE: IndianState | None = None
    NETWORK_ADDRESS: str | None = None
    #: Review round 2 (spec M-7): how a lab reaches the network about money — named in the billing texts. Unset = the
    #: texts promise no contact details (they point at the lab API only).
    NETWORK_SUPPORT_PHONE: str | None = None
    NETWORK_SUPPORT_EMAIL: str | None = None
    #: Review round 2 (L-3): a lab whose unpaid total (after any TDS awaiting its certificate) is below this is never
    #: OVERDUE or PAST_GRACE, never texted about it and never eligible for a NON_PAYMENT suspension.
    BILLING_MIN_DUE_PAISE: int = 100
    #: Review round 2 (data M-7): no credit note below this is issued on its own; a remainder below it is folded into the
    #: round-off of the note that would leave it (so no paisa stays owed or comes back as a paise-sized note). 1-100.
    BILLING_MIN_CREDIT_NOTE_PAISE: int = 100
    #: Review round 2 (spec M-5): TDS a lab deducted, recorded as "certificate awaited", stops ageing until the quarter's
    #: TDS return is due (Income-tax Rule 31A: 31 Jul, 31 Oct, 31 Jan, 31 May) plus this many days.
    BILLING_TDS_CERTIFICATE_GRACE_DAYS: int = 30
    #: P7-16: "manual" = the operator records bank transfers, UPI and cheques; "fake" (signed test notices) only in
    #: local/test. No online collection in release 1 (OD7-8).
    PAYMENT_PROVIDER: Literal["manual", "fake"] = "manual"
    #: P7-25: times a member may re-queue one FAILED webhook delivery.
    WEBHOOK_MAX_REPLAYS: int = 3
    #: P7-23 (design §9.4, OD7-9): the DHIS incentive rules and rates are configuration, never code. Defaults from NHA
    #: Corrigendum 7 to DHIS (9 Apr 2026 — the latest notice found on 2026-11-28; review round 1, K-5): more than 100
    #: eligible transactions a month, the first 100 deducted; 1 per ABHA per day and 5 per month; for a diagnostic
    #: report ₹10 to the facility (lab) and ₹5 to the digital solution company (this network), which also needs 10
    #: facilities linking records in the month; payable April – September 2026. The window has ENDED: a later notice
    #: (a Corrigendum 8) = new settings, not new code.
    DHIS_MIN_RECORDS_PER_MONTH: int = 100
    DHIS_MAX_PER_ABHA_PER_DAY: int = 1
    DHIS_MAX_PER_ABHA_PER_MONTH: int = 5
    DHIS_NETWORK_RATE_PAISE: int = 500
    DHIS_LAB_RATE_PAISE: int = 1000
    DHIS_NETWORK_MIN_FACILITIES: int = 10
    DHIS_SCHEME_FROM: date = date(2026, 4, 1)
    DHIS_SCHEME_UNTIL: date = date(2026, 9, 30)
    #: Review round 2 (spec M-6): Corrigendum 7 ¶6(xiv)(a) — April–June 2026 pay the Category 2 rate (₹5 to the lab, ₹2.50
    #: to the network) while the network is not ABDM v3 compliant; ¶5 — claims reach back at most this many months
    #: (older months are marked "past the claim window").
    DHIS_CATEGORY2_UNTIL: date = date(2026, 6, 30)
    DHIS_CATEGORY2_LAB_RATE_PAISE: int = 500
    DHIS_CATEGORY2_NETWORK_RATE_PAISE: int = 250
    #: Review round 3 (spec M-3) — replaces the yes/no DHIS_NETWORK_ABDM_V3_COMPLIANT: the FIRST month (YYYY-MM) at the
    #: full Category 1 rate, i.e. the month after the network completed ABDM v3 compliance (Corrigendum 7's table and
    #: illustration 8: compliant on 25 April → April still Category 2, May Category 1). Empty = not compliant: months
    #: up to DHIS_CATEGORY2_UNTIL pay Category 2, later months pay NOTHING ("no incentives to DSC and Facility till the
    #: DSC gets compliant"). An owner-side fact; the report is advisory (NHA's count pays).
    DHIS_NETWORK_V3_COMPLIANT_FROM: str | None = None
    DHIS_CLAIM_WINDOW_MONTHS: int = 3

    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 5
    DB_POOL_TIMEOUT_SECONDS: int = 5
    DB_STATEMENT_TIMEOUT_MS: int = 10000

    def __init__(self, **values: Any) -> None:
        _refuse_owner_values_in_env_file(values.get("_env_file", self.model_config.get("env_file")))
        super().__init__(**values)

    @field_validator("DHIS_NETWORK_V3_COMPLIANT_FROM", mode="before")
    @classmethod
    def _compliance_month(cls, v: object) -> object:
        if isinstance(v, str) and not v.strip():
            return None
        if v is not None and not (isinstance(v, str) and re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", v.strip())):
            raise ValueError("DHIS_NETWORK_V3_COMPLIANT_FROM is a month written YYYY-MM, or empty")
        return v.strip() if isinstance(v, str) else v

    @field_validator("NETWORK_LEGAL_NAME", "NETWORK_GSTIN", "NETWORK_STATE", "NETWORK_ADDRESS", "NETWORK_SUPPORT_PHONE",
                     "NETWORK_SUPPORT_EMAIL", mode="before")
    @classmethod
    def _blank_network_detail_is_none(cls, v: object) -> object:
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("BILLING_INVOICE_PREFIX", "BILLING_CREDIT_NOTE_PREFIX")
    @classmethod
    def _document_prefix(cls, v: str) -> str:
        if not _DOCUMENT_PREFIX.fullmatch(v):
            raise ValueError("a document prefix is 1-4 capital letters A-Z")
        return v

    @field_validator("ABDM_TRUSTED_PROXIES", mode="before")
    @classmethod
    def _proxies(cls, value):
        if isinstance(value, str):
            return [v.strip() for v in value.split(",") if v.strip()]
        return value

    @field_validator("ABDM_TRUSTED_PROXIES")
    @classmethod
    def _proxies_are_addresses(cls, value: list[str]) -> list[str]:
        """Review round 2 (security M-10): exact addresses only — a range or a name never matches the connecting
        address, so it would be silently ignored; it is refused at start instead."""
        import ipaddress
        for v in value:
            try:
                ipaddress.ip_address(v)
            except ValueError:
                raise ValueError("ABDM_TRUSTED_PROXIES holds exact IP addresses only (no ranges, no names)") from None
        return value

    @field_validator("ABDM_CALLBACK_TOKEN_PUBLIC_KEYS", "ABDM_CONSENT_SIGNATURE_PUBLIC_KEYS", mode="before")
    @classmethod
    def _split_token_keys(cls, v: object) -> object:
        if isinstance(v, str):
            return [part.strip() for part in v.split(",") if part.strip()]
        return v

    @field_validator("AUDIT_REF_KEYS_RETIRED", mode="before")
    @classmethod
    def _split_retired(cls, v: object) -> object:
        if isinstance(v, str):
            return [part.strip() for part in v.split(",") if part.strip()]
        return v

    @field_validator("AUDIT_REF_KEYS_RETIRED")
    @classmethod
    def _retired_keys_are_strong(cls, v: list[str]) -> list[str]:
        for key in v:
            cls._hmac_key_is_strong(key)
        return v

    @field_validator("PII_HMAC_KEY_PREVIOUS", "PII_ENCRYPTION_KEY_PREVIOUS", mode="before")
    @classmethod
    def _empty_is_none(cls, v: object) -> object:
        return None if v == "" else v

    @field_validator("PII_HMAC_KEY", "PII_HMAC_KEY_PREVIOUS", "AUDIT_REF_KEY")
    @classmethod
    def _hmac_key_is_strong(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if not _HEX_KEY.fullmatch(v):
            raise ValueError("must be at least 32 random bytes written as lowercase hex (64+ characters), "
                             "e.g. python3 -c \"import secrets;print(secrets.token_hex(32))\"")
        return v

    @field_validator("PII_ENCRYPTION_KEY", "PII_ENCRYPTION_KEY_PREVIOUS")
    @classmethod
    def _encryption_key_is_fernet(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if v != v.strip():
            raise ValueError("key must not have surrounding whitespace")
        try:
            Fernet(v.encode("utf-8"))
        except Exception as exc:
            raise ValueError("not a valid Fernet key") from exc
        return v

    @model_validator(mode="after")
    def _keys_are_distinct_and_service_env_is_clean(self) -> Settings:
        pairs = [("PII_HMAC_KEY_PREVIOUS", self.PII_HMAC_KEY_PREVIOUS, self.PII_HMAC_KEY),
                 ("PII_ENCRYPTION_KEY_PREVIOUS", self.PII_ENCRYPTION_KEY_PREVIOUS, self.PII_ENCRYPTION_KEY)]
        for name, previous, current in pairs:
            if previous is not None and previous == current:
                raise ValueError(f"{name} must differ from the current key")
        if self.AUDIT_REF_KEY in {self.PII_HMAC_KEY, self.PII_HMAC_KEY_PREVIOUS}:
            raise ValueError("AUDIT_REF_KEY must differ from the PII_HMAC keys")
        if self.AUDIT_REF_KEY in self.AUDIT_REF_KEYS_RETIRED:
            raise ValueError("AUDIT_REF_KEY must not also be listed as retired")
        if self.REPORT_MAX_BYTES > UPLOAD_BODY_CEILING:
            raise ValueError("REPORT_MAX_BYTES must not exceed the upload route's ceiling (25 MiB)")
        self._billing_settings_are_coherent()
        self._abdm_settings_are_coherent()
        if self.ENVIRONMENT in ("staging", "production"):
            missing = [n for n in ("STORAGE_ENDPOINT_URL", "STORAGE_BUCKET", "STORAGE_ACCESS_KEY",
                                   "STORAGE_SECRET_KEY") if not getattr(self, n)]
            if missing:
                raise ValueError(f"report storage is not configured: {', '.join(missing)}")
            present = [n for n in _FORBIDDEN_IN_SERVICE_ENV if os.environ.get(n)]
            if present:
                raise ValueError(f"the service must not run with {', '.join(present)} in its environment")
        return self

    def _billing_settings_are_coherent(self) -> None:
        """Plan 07: the fake payment provider never runs outside local/test; the network's GSTIN passes the GSTN
        checksum and belongs to NETWORK_STATE (never echoes the value)."""
        if self.PAYMENT_PROVIDER == "fake" and self.ENVIRONMENT in ("staging", "production"):
            raise ValueError("PAYMENT_PROVIDER=fake is for local and test only")
        if self.NETWORK_GSTIN is not None:
            from app.billing.gst import gstin_state, gstin_valid
            if not gstin_valid(self.NETWORK_GSTIN):
                raise ValueError("NETWORK_GSTIN is not a valid GSTIN (shape, state code or check character)")
            if self.NETWORK_STATE is None or gstin_state(self.NETWORK_GSTIN) != self.NETWORK_STATE:
                raise ValueError("NETWORK_GSTIN must belong to NETWORK_STATE")
        for name in ("BILLING_PAYMENT_TERMS_DAYS", "BILLING_GRACE_DAYS", "BILLING_SWEEP_SECONDS", "BILLING_SWEEP_BATCH",
                     "DHIS_MIN_RECORDS_PER_MONTH", "DHIS_MAX_PER_ABHA_PER_DAY", "DHIS_MAX_PER_ABHA_PER_MONTH",
                     "DHIS_NETWORK_MIN_FACILITIES"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        if self.WEBHOOK_MAX_REPLAYS < 0 or self.DHIS_NETWORK_RATE_PAISE < 0 or self.DHIS_LAB_RATE_PAISE < 0:
            raise ValueError("replay counts and DHIS rates must not be negative")
        if self.DHIS_SCHEME_UNTIL < self.DHIS_SCHEME_FROM:
            raise ValueError("DHIS_SCHEME_UNTIL must not be before DHIS_SCHEME_FROM")
        if not 1 <= self.BILLING_MIN_CREDIT_NOTE_PAISE <= 100:
            raise ValueError("BILLING_MIN_CREDIT_NOTE_PAISE must be 1-100 (the round-off line holds at most 99 paise)")
        if self.BILLING_MIN_DUE_PAISE < 0 or self.BILLING_TDS_CERTIFICATE_GRACE_DAYS < 0 \
                or self.DHIS_CATEGORY2_LAB_RATE_PAISE < 0 or self.DHIS_CATEGORY2_NETWORK_RATE_PAISE < 0:
            raise ValueError("billing minimums, the TDS grace and DHIS rates must not be negative")
        if self.DHIS_CLAIM_WINDOW_MONTHS < 1:
            raise ValueError("DHIS_CLAIM_WINDOW_MONTHS must be at least 1")
        if self.NETWORK_SUPPORT_PHONE is not None and not _SUPPORT_PHONE.fullmatch(self.NETWORK_SUPPORT_PHONE):
            raise ValueError("NETWORK_SUPPORT_PHONE is digits with spaces or dashes, optionally starting with +")
        if self.NETWORK_SUPPORT_EMAIL is not None and not _SUPPORT_EMAIL.fullmatch(self.NETWORK_SUPPORT_EMAIL):
            raise ValueError("NETWORK_SUPPORT_EMAIL is not an email address")

    def _abdm_settings_are_coherent(self) -> None:
        """Plan 06 (Global Constraints): the switch needs its credentials; the fake gateway's overrides and a plain-HTTP
        callback base only in local/test; ABHA creation is not built; the DPA requirement stays on outside local/test;
        every number is positive (the fidelius-cli backend was removed: review C-3). Never echoes a value."""
        local = self.ENVIRONMENT in ("local", "test")
        if self.ABDM_ENABLED:
            missing = [n for n in ("ABDM_CLIENT_ID", "ABDM_CLIENT_SECRET", "ABDM_CALLBACK_PUBLIC_BASE_URL")
                       if not getattr(self, n)]
            if missing:
                raise ValueError(f"ABDM_ENABLED=true needs {', '.join(missing)}")
        for name in ("ABDM_GATEWAY_BASE_URL", "ABDM_ABHA_BASE_URL"):
            if getattr(self, name) and not local:
                raise ValueError(f"{name} is an override for the local fake gateway: local/test only")
        base = self.ABDM_CALLBACK_PUBLIC_BASE_URL
        if base and not local and not base.startswith("https://"):
            raise ValueError("ABDM_CALLBACK_PUBLIC_BASE_URL must be https outside local/test")
        if not self.ABDM_CALLBACK_MOUNT.startswith("/") or self.ABDM_CALLBACK_MOUNT.endswith("/"):
            raise ValueError("ABDM_CALLBACK_MOUNT starts with / and does not end with /")
        self._callback_token_verifier_is_working(local)
        self._b8_is_in_force(local)
        if self.ABHA_CREATION_ENABLED:
            raise ValueError("ABHA_CREATION_ENABLED=true is refused: ABHA creation is not built (OD6-5)")
        if self.ABDM_LINK_POLICY == "AUTO_UNLESS_DECLINED" and not local:
            # Review round 1 (P-20, product rule 8): linking unless the patient declined is opt-out, not consent.
            raise ValueError("ABDM_LINK_POLICY=AUTO_UNLESS_DECLINED is allowed only in local/test until the owner and a "
                             "lawyer decide (product rule 8: consent decides what flows into ABHA)")
        if not self.ABDM_REQUIRE_LAB_DPA and not local:
            raise ValueError("ABDM_REQUIRE_LAB_DPA=false is allowed only in local/test (OD6-6)")
        for name in ("ABDM_TOKEN_REFRESH_MARGIN_SECONDS", "ABDM_HTTP_TIMEOUT_SECONDS", "ABDM_MAX_ATTEMPTS",
                     "ABDM_CALLBACK_WAIT_MINUTES", "ABDM_BACKOFF_1022_SECONDS", "ABDM_BACKOFF_MAX_SECONDS",
                     "ABDM_BLOCK_1027_HOURS", "ABDM_POLL_SECONDS", "ABDM_DISCOVERY_BUDGET_SECONDS",
                     "ABDM_REORDER_WAIT_SECONDS", "ABDM_TRANSFER_DEADLINE_MINUTES", "ABDM_TRANSFER_MAX_PAGE_BYTES",
                     "ABDM_LINK_TOKEN_TTL_DAYS", "ABDM_CERT_CACHE_SECONDS", "ABHA_VERIFY_OTP_PER_ORDER_PER_DAY",
                     "ABDM_CALLBACK_TOKEN_MAX_LIFETIME_SECONDS", "ABDM_CALLBACK_FAILED_PER_IP_PER_MINUTE",
                     "ABDM_DROPPED_ROWS_PER_MINUTE", "ABDM_DROP_COUNTS_RETENTION_DAYS",
                     "ABDM_DISCOVERY_RETENTION_DAYS", "ABDM_DISPATCH_ROWS_PER_PASS",
                     "ABDM_DISCOVERY_LINK_WINDOW_MINUTES", "ABDM_DISCOVER_PER_ADDRESS_PER_MINUTE",
                     "ABDM_TIMEOUT_PAUSE_AFTER", "ABDM_TIMEOUT_PAUSE_SECONDS", "ABDM_THROTTLE_CAP_MINUTES",
                     "ABDM_1016_RETRY_DELAY_SECONDS", "ABDM_BRIDGE_REMOVAL_GRACE_HOURS", "ABDM_CLOCK_SKEW_AFTER",
                     "ABDM_CLOCK_SKEW_PAUSE_SECONDS",
                     "ABHA_VERIFY_ATTEMPT_MINUTES", "ABHA_VERIFY_SENDER_OTP_PER_ABHA_PER_DAY",
                     "ABHA_VERIFY_PATIENT_OTP_PER_ABHA_PER_DAY", "ABHA_VERIFY_PATIENT_OTP_PER_PHONE_PER_ABHA_PER_DAY"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if self.ABDM_LINK_QUIET_MINUTES < 0:
            raise ValueError("ABDM_LINK_QUIET_MINUTES must not be negative (0 = link at once)")
        # Plan 06 review round 3 (data M-4): the database (0069) accepts a binding through discovery only for a DISCOVER
        # of the last day — a longer window would make every later link fail in the database.
        if self.ABDM_DISCOVERY_LINK_WINDOW_MINUTES > 1440:
            raise ValueError("ABDM_DISCOVERY_LINK_WINDOW_MINUTES is at most 1440 (the database's one-day rule, 0069)")
        # Review round 3 (T-3, security M-10): the replay store keeps a token for up to 2 × this + leeway + 6 minutes,
        # and the database refuses a row kept longer than 3 hours (0075).
        if self.ABDM_CALLBACK_TOKEN_MAX_LIFETIME_SECONDS > 3600:
            raise ValueError("ABDM_CALLBACK_TOKEN_MAX_LIFETIME_SECONDS is at most 3600")
        # Review round 3 (security M-6): ABDM's production only from a production service — a local or test process
        # may run presence-only tokens and no replay store.
        if self.ABDM_ENVIRONMENT == "production" and self.ENVIRONMENT != "production":
            raise ValueError("ABDM_ENVIRONMENT=production is allowed only with ENVIRONMENT=production")

    def _b8_is_in_force(self, local: bool) -> None:
        """Review round 2 (Q-14, security I-2 — B8 is a hard gate in code, not a promise in a note): outside local/test
        ABDM_ENABLED=true needs ALL of: the callback-token verifier (JWT, checked above), the consent-artefact signature
        verifier with keys, the token replay store — AND Part B's confirmation (``ABDM_B8_FORMATS_CONFIRMED``) that these
        follow ABDM's real formats and keys. Until Part B sets it, ABDM cannot start in staging or production at all."""
        if self.ABDM_CONSENT_SIGNATURE_VERIFY == "RS256":
            if not self.ABDM_CONSENT_SIGNATURE_PUBLIC_KEYS:
                raise ValueError("ABDM_CONSENT_SIGNATURE_VERIFY=RS256 needs ABDM_CONSENT_SIGNATURE_PUBLIC_KEYS")
            from app.security.rsa_keys import load_public_key
            for key in self.ABDM_CONSENT_SIGNATURE_PUBLIC_KEYS:
                try:
                    load_public_key(key)
                except ValueError:
                    raise ValueError("ABDM_CONSENT_SIGNATURE_PUBLIC_KEYS holds a value that is not an RSA public key "
                                     "(base64 DER SubjectPublicKeyInfo)") from None
        if not self.ABDM_ENABLED or local:
            return
        if self.ABDM_CONSENT_SIGNATURE_VERIFY != "RS256":
            raise ValueError("ABDM_ENABLED=true outside local/test needs ABDM_CONSENT_SIGNATURE_VERIFY=RS256 (B8: an "
                             "unverified consent artefact must never be served)")
        if self.ABDM_TOKEN_REPLAY_STORE != "DATABASE":
            raise ValueError("ABDM_ENABLED=true outside local/test needs ABDM_TOKEN_REPLAY_STORE=DATABASE (B8: a "
                             "replayed token must never carry a forged body)")
        if not ABDM_B8_FORMATS_CONFIRMED:
            raise ValueError("ABDM_ENABLED=true is refused outside local/test until Part B (B8) confirms ABDM's token, "
                             "consent-signature and replay formats against the sandbox and sets "
                             "ABDM_B8_FORMATS_CONFIRMED in app/config.py")

    def _callback_token_verifier_is_working(self, local: bool) -> None:
        """Security review C-1: outside local/test, ABDM on means callbacks are VERIFIED (never presence only)."""
        if self.ABDM_ENABLED and not local and self.ABDM_CALLBACK_TOKEN_VERIFY != "JWT":
            raise ValueError("ABDM_ENABLED=true outside local/test needs ABDM_CALLBACK_TOKEN_VERIFY=JWT (a working "
                             "callback-token verifier); presence-only checking is for local/test")
        if self.ABDM_CALLBACK_TOKEN_VERIFY != "JWT":
            return
        if not self.ABDM_CALLBACK_TOKEN_ISSUER or not self.ABDM_CALLBACK_TOKEN_AUDIENCE:
            raise ValueError("ABDM_CALLBACK_TOKEN_VERIFY=JWT needs ABDM_CALLBACK_TOKEN_ISSUER and "
                             "ABDM_CALLBACK_TOKEN_AUDIENCE")
        if not self.ABDM_CALLBACK_TOKEN_PUBLIC_KEYS and not self.ABDM_CALLBACK_JWKS_URL:
            raise ValueError("ABDM_CALLBACK_TOKEN_VERIFY=JWT needs ABDM_CALLBACK_TOKEN_PUBLIC_KEYS or "
                             "ABDM_CALLBACK_JWKS_URL")
        from app.security.rsa_keys import load_public_key
        for key in self.ABDM_CALLBACK_TOKEN_PUBLIC_KEYS:
            try:
                load_public_key(key)
            except ValueError:
                raise ValueError("ABDM_CALLBACK_TOKEN_PUBLIC_KEYS holds a value that is not an RSA public key "
                                 "(base64 DER SubjectPublicKeyInfo)") from None
        if self.ABDM_CALLBACK_JWKS_URL and not local and not self.ABDM_CALLBACK_JWKS_URL.startswith("https://"):
            raise ValueError("ABDM_CALLBACK_JWKS_URL must be https outside local/test")
        if self.ABDM_CALLBACK_TOKEN_LEEWAY_SECONDS < 0 or self.ABDM_CALLBACK_TOKEN_LEEWAY_SECONDS > 300:
            raise ValueError("ABDM_CALLBACK_TOKEN_LEEWAY_SECONDS is 0-300")

    @property
    def abdm_cm_id(self) -> str:
        """The X-CM-ID header (research §2.2)."""
        return "sbx" if self.ABDM_ENVIRONMENT == "sandbox" else "abdm"

    @property
    def abdm_gateway_url(self) -> str:
        if self.ABDM_GATEWAY_BASE_URL:
            return self.ABDM_GATEWAY_BASE_URL.rstrip("/")
        return "https://dev.abdm.gov.in" if self.ABDM_ENVIRONMENT == "sandbox" else "https://apis.abdm.gov.in"

    @property
    def abdm_abha_url(self) -> str:
        """The ABHA service host (research §2.2: sandbox abhasbx.abdm.gov.in; production NOT confirmed — Part B)."""
        if self.ABDM_ABHA_BASE_URL:
            return self.ABDM_ABHA_BASE_URL.rstrip("/")
        return "https://abhasbx.abdm.gov.in" if self.ABDM_ENVIRONMENT == "sandbox" else "https://abha.abdm.gov.in"

    def __repr_args__(self):
        """Plan 05 review round 1 (security M-3, NB-021, DONT-DO #59): ``repr``/``str`` of the settings — what pytest, a
        debugger, an f-string or an error tracker prints — never shows a secret: keys are masked and a password in a
        URL is replaced. The values themselves are unchanged."""
        for name, value in super().__repr_args__():
            if name in SECRET_SETTINGS and value:
                yield name, "**********"
            elif isinstance(value, str) and "://" in value:
                yield name, _mask_url_secret(value)
            else:
                yield name, value


#: Settings whose values are secrets (masked in every repr). tests/test_plan05_round1.py checks the real values.
SECRET_SETTINGS = frozenset({"PII_HMAC_KEY", "PII_HMAC_KEY_PREVIOUS", "PII_ENCRYPTION_KEY", "PII_ENCRYPTION_KEY_PREVIOUS",
                             "AUDIT_REF_KEY", "AUDIT_REF_KEYS_RETIRED", "STORAGE_ACCESS_KEY", "STORAGE_SECRET_KEY",
                             "ABDM_CLIENT_SECRET"})


def _mask_url_secret(value: str) -> str:
    """Mask whatever sits between the user name and the host of a URL. Push security review: a regex that stopped at the
    first '@' showed the rest of a password containing '@' (or ':' or '/'), and missed an empty user name. The host is
    taken to start after the LAST '@', so a password can hold any character; over-masking an odd URL is acceptable here
    (this is only what gets printed). With no ':' in the user part, the whole user part is masked (it may be a token)."""
    start = value.find("://")
    at = value.rfind("@")
    if start < 0 or at < start:
        return value
    userinfo = value[start + 3:at]
    colon = userinfo.find(":")
    kept = userinfo[:colon + 1] if colon >= 0 else ""
    return f"{value[:start + 3]}{kept}**********{value[at:]}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
