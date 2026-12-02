"""Every ABDM table (plan 06, migration 0057). The migration is the authority for grants and triggers; these classes map
the columns.

★ ENCRYPTED AT REST: request and callback bodies, link tokens, transfer push URLs and HIU keys, consent artefacts' raw
  JSON, every ABHA number and address (keyed digest + encrypted value + mask). Each such row carries ``hmac_key_fp`` /
  ``enc_key_fp`` and ``rotate-pii-keys`` converts it (P6-34). A protected value changes ONLY with a key rotation, to the
  current fingerprint (the 0050 rule, generalised by 0057).
★ APPEND-ONLY: link tokens, care-context events, consent artefacts (insert-only) and events, transfer items,
  verifications. Granted UPDATE columns of the other tables are guarded by transition triggers (DONT-DO #53).
★ NEVER in these rows: an OTP, a session token, a body in plain text, a ``dataPushUrl`` path (only its host).
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.abdm.operations import CallbackKind, Op
from app.db import Base


class AbdmRequestStatus(enum.StrEnum):
    QUEUED = "QUEUED"
    SENDING = "SENDING"
    ACCEPTED = "ACCEPTED"          # 202: the answer comes as a callback
    ANSWERED = "ANSWERED"          # the callback came
    DONE = "DONE"                  # a sync call answered 2xx
    FAILED = "FAILED"
    DROPPED_BY_GATE = "DROPPED_BY_GATE"   # the pre-send gate refused: never sent
    NO_ANSWER = "NO_ANSWER"        # ACCEPTED, but no callback within ABDM_CALLBACK_WAIT_MINUTES
    #: Review round 1 (P-19, migration 0062): ABDM kept throttling (1022) past ABDM_THROTTLE_CAP_MINUTES — never sent.
    EXPIRED_THROTTLED = "EXPIRED_THROTTLED"


class AbdmCallbackStatus(enum.StrEnum):
    PENDING = "PENDING"
    DONE = "DONE"
    DROPPED = "DROPPED"
    FAILED = "FAILED"


class AbdmDropReason(enum.StrEnum):
    NO_BEARER = "NO_BEARER"
    FOREIGN_FACILITY = "FOREIGN_FACILITY"
    UNKNOWN_REQUEST = "UNKNOWN_REQUEST"
    ALREADY_ANSWERED = "ALREADY_ANSWERED"
    FACILITY_MISMATCH = "FACILITY_MISMATCH"
    BAD_BODY = "BAD_BODY"
    TOO_LARGE = "TOO_LARGE"
    LATE = "LATE"
    #: Security review C-1 (migration 0058): the bearer token did not verify.
    BAD_TOKEN = "BAD_TOKEN"
    TOKEN_EXPIRED = "TOKEN_EXPIRED"
    TOKEN_WRONG_AUDIENCE = "TOKEN_WRONG_AUDIENCE"
    TOKEN_WRONG_ISSUER = "TOKEN_WRONG_ISSUER"
    #: Review round 1 (migration 0062): the kind is not the answer kind of the request it names (P-16); a token without
    #: ``iat``, issued in the future, or living longer than ABDM_CALLBACK_TOKEN_MAX_LIFETIME_SECONDS (P-13).
    KIND_MISMATCH = "KIND_MISMATCH"
    TOKEN_LIFETIME = "TOKEN_LIFETIME"
    #: Review round 1 (migration 0064): the source address passed its failed-post limit (the token was not checked).
    RATE_LIMITED = "RATE_LIMITED"
    #: Review round 2 (Q-14, migration 0071): a verified token seen before with ANOTHER body (a replay).
    TOKEN_REPLAYED = "TOKEN_REPLAYED"


class CareContextState(enum.StrEnum):
    PENDING_TOKEN = "PENDING_TOKEN"
    PENDING_LINK = "PENDING_LINK"
    LINKING = "LINKING"
    LINKED = "LINKED"
    LINK_FAILED = "LINK_FAILED"
    #: Review round 3 (S-1, migrations 0074/0075): bound to an ABHA that is not the order's patient's — terminal; never
    #: served, notified or linked again; the order's right ABHA links to a NEW care context.
    WRONG_PATIENT = "WRONG_PATIENT"


class CareContextEventKind(enum.StrEnum):
    LINK_REQUESTED = "LINK_REQUESTED"
    LINKED = "LINKED"
    LINK_FAILED = "LINK_FAILED"
    NOTIFIED = "NOTIFIED"
    SERVING_STOPPED_WITHDRAWN = "SERVING_STOPPED_WITHDRAWN"
    SERVING_STOPPED_DECLINED = "SERVING_STOPPED_DECLINED"
    #: Review round 3 (S-1): the operator (or the sender's correction before linking) marked it WRONG_PATIENT.
    WRONG_PATIENT = "WRONG_PATIENT"


class ConsentStatus(enum.StrEnum):
    GRANTED = "GRANTED"
    REVOKED = "REVOKED"
    EXPIRED = "EXPIRED"


class TransferStatus(enum.StrEnum):
    QUEUED = "QUEUED"
    REFUSED = "REFUSED"
    PUSHING = "PUSHING"
    TRANSFERRED = "TRANSFERRED"
    FAILED = "FAILED"


class HiItemStatus(enum.StrEnum):
    DELIVERED = "DELIVERED"
    ERRORED = "ERRORED"


class HiItemReason(enum.StrEnum):
    NOT_OURS = "NOT_OURS"
    NO_CURRENT_REPORT = "NO_CURRENT_REPORT"
    DECLINED = "DECLINED"
    WITHDRAWN = "WITHDRAWN"
    PUSH_FAILED = "PUSH_FAILED"
    #: Review round 1 (migration 0062) — each reason told as it is (P-9, P-4, P-18, data M-8); DECLINED is said only
    #: when the patient's latest answer IS a "no".
    CONSENT_REVOKED = "CONSENT_REVOKED"
    CONSENT_EXPIRED = "CONSENT_EXPIRED"
    DEADLINE_PASSED = "DEADLINE_PASSED"
    NOT_YET_AVAILABLE = "NOT_YET_AVAILABLE"
    LAB_NOT_SERVED = "LAB_NOT_SERVED"
    NOT_AGREED = "NOT_AGREED"
    CONTENT_CHANGED = "CONTENT_CHANGED"
    #: Review round 2 (Q-13, migration 0071): a page's report was withdrawn or corrected while the transfer ran — that
    #: page was never pushed.
    REPORT_NOT_CURRENT = "REPORT_NOT_CURRENT"


class VerificationMethod(enum.StrEnum):
    M1_ABHA_NUMBER_OTP = "M1_ABHA_NUMBER_OTP"
    M1_ABHA_ADDRESS_OTP = "M1_ABHA_ADDRESS_OTP"
    #: A phone OTP through discovery — NEVER binds an order to an ABHA (C-11). Rows from before review round 1.
    DISCOVERY_LINK = "DISCOVERY_LINK"
    #: Review round 1 (P-1, migration 0062): ABDM's own login of THIS ABHA address (a verified discovery callback), the
    #: strict demographic match with the order's patient and phone, and the order phone's code — binds like M1.
    ABDM_LOGIN_DISCOVERY = "ABDM_LOGIN_DISCOVERY"


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                         server_default=text("gen_random_uuid()"))


def _fk(table: str, nullable: bool = True) -> Mapped:
    return mapped_column(UUID(as_uuid=True), ForeignKey(f"{table}.id", ondelete="RESTRICT"), nullable=nullable)


def _ts(nullable: bool = True, default: str | None = None) -> Mapped:
    return mapped_column(DateTime(timezone=True), nullable=nullable,
                         server_default=text(default) if default else None)


def _fps(nullable: bool = True) -> tuple[Mapped, Mapped]:
    return (mapped_column(String(16), nullable=nullable), mapped_column(String(16), nullable=nullable))


def _enum(cls: type[enum.Enum], name: str, **kw) -> Mapped:
    return mapped_column(SAEnum(cls, name=name), nullable=False, **kw)


class AbdmRequest(Base):
    """The request ledger = ABDM's outbox (P6-3). ``id`` IS the ``REQUEST-ID`` header."""
    __tablename__ = "abdm_requests"

    id: Mapped[uuid.UUID] = _id()
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    op: Mapped[Op] = _enum(Op, "abdm_op")
    facility_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    order_id: Mapped[uuid.UUID | None] = _fk("orders")
    care_context_id: Mapped[uuid.UUID | None] = _fk("abdm_care_contexts")
    root_report_id: Mapped[uuid.UUID | None] = _fk("order_reports")
    consent_artefact_id: Mapped[uuid.UUID | None] = _fk("abdm_consent_artefacts")
    transfer_id: Mapped[uuid.UUID | None] = _fk("abdm_hi_transfers")
    link_token_id: Mapped[uuid.UUID | None] = _fk("abdm_link_tokens")
    retry_of_request_id: Mapped[uuid.UUID | None] = _fk("abdm_requests")
    #: NULL for a NO_RETRY (OTP) op: an OTP is never stored anywhere (P6-7).
    body_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    body_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hmac_key_fp, enc_key_fp = _fps()
    status: Mapped[AbdmRequestStatus] = _enum(AbdmRequestStatus, "abdm_request_status", default=AbdmRequestStatus.QUEUED,
                                              server_default="QUEUED")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    available_at: Mapped[datetime] = _ts(False, "now()")
    leased_until: Mapped[datetime | None] = _ts()
    http_status: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error_action: Mapped[str | None] = mapped_column(String(20), nullable=True)
    #: The class of a local error only (never a message: messages carry values).
    last_error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    #: What the callback said, as a code (e.g. SUCCESS / ERRORED for the SMS notify; the error code otherwise).
    answer_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = _ts(False, "now()")
    sent_at: Mapped[datetime | None] = _ts()
    answered_at: Mapped[datetime | None] = _ts()
    answered_by_callback_id: Mapped[uuid.UUID | None] = _fk("abdm_callbacks")
    #: Review round 1 (P-19, migration 0064): how many claims ABDM throttled (1022/1027) — they never use up attempts —
    #: and since when (the overall cap ABDM_THROTTLE_CAP_MINUTES → EXPIRED_THROTTLED).
    throttles: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    throttled_since: Mapped[datetime | None] = _ts()
    #: Review round 1 (P-17): an ON_DISCOVER reply names the DISCOVER it answers (its budget counts from that receipt).
    answers_callback_id: Mapped[uuid.UUID | None] = _fk("abdm_callbacks")

    __table_args__ = (UniqueConstraint("seq", name="uq_abdm_requests_seq"),
                      Index("uq_abdm_requests_retry_of", "retry_of_request_id", unique=True,
                            postgresql_where=text("retry_of_request_id IS NOT NULL")),
                      Index("ix_abdm_requests_due", "status", "available_at"),
                      Index("ix_abdm_requests_order", "order_id"),
                      Index("ix_abdm_requests_care_context", "care_context_id"))


class AbdmCallback(Base):
    """The inbox (P6-4): a checked callback, body encrypted, answered 202 at once, processed by the ABDM loop."""
    __tablename__ = "abdm_callbacks"

    id: Mapped[uuid.UUID] = _id()
    #: The callback's own REQUEST-ID header (deduplication, P6-4).
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    response_request_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    kind: Mapped[CallbackKind] = _enum(CallbackKind, "abdm_callback_kind")
    facility_header: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bearer_present: Mapped[bool] = mapped_column(Boolean, nullable=False)
    body_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    body_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hmac_key_fp, enc_key_fp = _fps()
    received_at: Mapped[datetime] = _ts(False, "now()")
    status: Mapped[AbdmCallbackStatus] = _enum(AbdmCallbackStatus, "abdm_callback_status",
                                               default=AbdmCallbackStatus.PENDING, server_default="PENDING")
    drop_reason: Mapped[AbdmDropReason | None] = mapped_column(SAEnum(AbdmDropReason, name="abdm_drop_reason"),
                                                               nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    available_at: Mapped[datetime] = _ts(False, "now()")
    leased_until: Mapped[datetime | None] = _ts()
    processed_at: Mapped[datetime | None] = _ts()
    last_error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    #: Review round 1 (security minor M-4, migration 0064): a processed DISCOVER / LINK_INIT body was purged.
    body_purged_at: Mapped[datetime | None] = _ts()

    #: Review round 1 (P-12, migration 0064): unique only among callbacks NOT dropped — a drop never uses up its id.
    __table_args__ = (Index("uq_abdm_callbacks_request_id_live", "request_id", unique=True,
                            postgresql_where=text("status <> 'DROPPED'")),
                      Index("ix_abdm_callbacks_request_id", "request_id"),
                      Index("ix_abdm_callbacks_due", "status", "received_at"),
                      Index("ix_abdm_callbacks_response", "response_request_id"))


class AbdmHostPause(Base):
    """A host paused after ABDM-1022 / ABDM-1027 (P6-8) — shared by the API and the worker."""
    __tablename__ = "abdm_host_pauses"

    host: Mapped[str] = mapped_column(String(16), primary_key=True)
    paused_until: Mapped[datetime | None] = _ts()
    reason_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    consecutive_1022: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    #: Review round 1 (P-19, migration 0064): answers that never came, in a row (a hung host is paused with back-off).
    consecutive_timeouts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    #: Review round 2 (data M-3, migration 0072): ABDM-1016 answers in a row (→ the CLOCK_SKEW pause).
    consecutive_1016: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))


class AbdmCallbackDropCount(Base):
    """Review round 1 (security minor / data M-10, migration 0064): every dropped callback counted per minute, kind and
    reason — only the first ABDM_DROPPED_ROWS_PER_MINUTE of a (minute, reason) also keep a metadata row."""
    __tablename__ = "abdm_callback_drop_counts"

    minute: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    kind: Mapped[CallbackKind] = mapped_column(SAEnum(CallbackKind, name="abdm_callback_kind"), primary_key=True)
    reason: Mapped[str] = mapped_column(String(32), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))


class AbdmLinkToken(Base):
    """One link token per (lab, verified ABHA address), valid ABDM_LINK_TOKEN_TTL_DAYS (P6-17). Append-only."""
    __tablename__ = "abdm_link_tokens"

    id: Mapped[uuid.UUID] = _id()
    lab_member_id: Mapped[uuid.UUID] = _fk("members", nullable=False)
    abha_address_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    abha_address_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    token_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    hmac_key_fp, enc_key_fp = _fps(False)
    obtained_at: Mapped[datetime] = _ts(False, "now()")
    expires_at: Mapped[datetime] = _ts(False)
    request_id: Mapped[uuid.UUID | None] = _fk("abdm_requests")

    __table_args__ = (Index("ix_abdm_link_tokens_lab_address", "lab_member_id", "abha_address_digest", "expires_at"),)


class AbdmPatientRef(Base):
    """The opaque patient reference at one HIP (P6-11): one per (lab, verified ABHA address)."""
    __tablename__ = "abdm_patient_refs"

    id: Mapped[uuid.UUID] = _id()
    lab_member_id: Mapped[uuid.UUID] = _fk("members", nullable=False)
    abha_address_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    abha_address_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    hmac_key_fp, enc_key_fp = _fps(False)
    reference: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = _ts(False, "now()")

    __table_args__ = (UniqueConstraint("lab_member_id", "abha_address_digest", name="uq_abdm_patient_refs_lab_address"),
                      UniqueConstraint("reference", name="uq_abdm_patient_refs_reference"))


class AbdmCareContext(Base):
    """One care context per (order, lab) (P6-11). ``reference`` is opaque; ``display`` never names a test."""
    __tablename__ = "abdm_care_contexts"

    id: Mapped[uuid.UUID] = _id()
    order_id: Mapped[uuid.UUID] = _fk("orders", nullable=False)
    lab_member_id: Mapped[uuid.UUID] = _fk("members", nullable=False)
    reference: Mapped[str] = mapped_column(String(16), nullable=False)
    display: Mapped[str] = mapped_column(String(80), nullable=False)
    hi_type: Mapped[str] = mapped_column(String(32), nullable=False, default="DiagnosticReport",
                                         server_default="DiagnosticReport")
    patient_ref_id: Mapped[uuid.UUID | None] = _fk("abdm_patient_refs")
    abha_address_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    abha_address_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    hmac_key_fp, enc_key_fp = _fps()
    state: Mapped[CareContextState] = _enum(CareContextState, "abdm_care_context_state")
    linked_at: Mapped[datetime | None] = _ts()
    created_at: Mapped[datetime] = _ts(False, "now()")

    __table_args__ = (UniqueConstraint("reference", name="uq_abdm_care_contexts_reference"),
                      # Review round 3 (S-1, 0075): one LIVE care context per (order, lab) — a WRONG_PATIENT one stays.
                      Index("uq_abdm_care_contexts_order_lab_live", "order_id", "lab_member_id", unique=True,
                            postgresql_where=text("state <> 'WRONG_PATIENT'")),
                      Index("ix_abdm_care_contexts_lab_address", "lab_member_id", "abha_address_digest"))


class AbdmCareContextEvent(Base):
    __tablename__ = "abdm_care_context_events"

    id: Mapped[uuid.UUID] = _id()
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    care_context_id: Mapped[uuid.UUID] = _fk("abdm_care_contexts", nullable=False)
    kind: Mapped[CareContextEventKind] = _enum(CareContextEventKind, "abdm_care_context_event_kind")
    root_report_id: Mapped[uuid.UUID | None] = _fk("order_reports")
    request_id: Mapped[uuid.UUID | None] = _fk("abdm_requests")
    callback_id: Mapped[uuid.UUID | None] = _fk("abdm_callbacks")
    recorded_at: Mapped[datetime] = _ts(False, "clock_timestamp()")

    __table_args__ = (UniqueConstraint("seq", name="uq_abdm_care_context_events_seq"),
                      Index("ix_abdm_care_context_events_cc", "care_context_id", "seq"))


class AbdmConsentArtefact(Base):
    """A consent artefact as ABDM sent it on GRANTED (research §2.5; P6-18). Insert-only; the signature is stored
    UNVERIFIED until Part B (B8)."""
    __tablename__ = "abdm_consent_artefacts"

    id: Mapped[uuid.UUID] = _id()
    consent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    lab_member_id: Mapped[uuid.UUID] = _fk("members", nullable=False)
    facility_id: Mapped[str] = mapped_column(String(20), nullable=False)
    #: The artefact's own ``hip.id`` (may differ from the header: then nothing in it is usable).
    hip_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    schema_version: Mapped[str | None] = mapped_column(String(16), nullable=True)
    purpose_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    hiu_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hi_types: Mapped[list[str]] = mapped_column(ARRAY(String(32)), nullable=False)
    access_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    date_from: Mapped[datetime | None] = _ts()
    date_to: Mapped[datetime | None] = _ts()
    data_erase_at: Mapped[datetime | None] = _ts()
    frequency: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    patient_abha_address_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    patient_abha_address_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: [{patient_reference, care_context_reference}] — references only.
    care_contexts: Mapped[list] = mapped_column(JSONB, nullable=False)
    signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Review round 2 (Q-14, migration 0071): the signature VERIFIED at receipt (``artefact_signature``) — an artefact
    #: whose signature did not verify is stored and NEVER served.
    signature_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    #: Review round 2 (Q-18): the digest of the canonical SIGNED consent detail; one verified artefact per signed detail.
    signed_detail_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    raw_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    hmac_key_fp, enc_key_fp = _fps(False)
    created_at_abdm: Mapped[datetime | None] = _ts()
    received_at: Mapped[datetime] = _ts(False, "now()")
    callback_id: Mapped[uuid.UUID | None] = _fk("abdm_callbacks")
    ack_request_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)

    __table_args__ = (UniqueConstraint("consent_id", name="uq_abdm_consent_artefacts_consent"),
                      Index("uq_abdm_consent_artefacts_signed_detail", "signed_detail_sha256", unique=True,
                            postgresql_where=text("signature_verified")))


class AbdmConsentEvent(Base):
    """GRANTED / REVOKED / EXPIRED, append-only. ``consent_id`` is not a foreign key: a REVOKED notice may arrive before
    its GRANTED (P6-21). A terminal event wins whatever the order of arrival (P6-18)."""
    __tablename__ = "abdm_consent_events"

    id: Mapped[uuid.UUID] = _id()
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    consent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[ConsentStatus] = _enum(ConsentStatus, "abdm_consent_status")
    callback_id: Mapped[uuid.UUID | None] = _fk("abdm_callbacks")
    recorded_at: Mapped[datetime] = _ts(False, "clock_timestamp()")

    __table_args__ = (UniqueConstraint("seq", name="uq_abdm_consent_events_seq"),
                      Index("ix_abdm_consent_events_consent", "consent_id", "seq"))


class AbdmHiTransfer(Base):
    """One health-information request and its transfer (P6-19, P6-20). ``dataPushUrl`` encrypted; only its host here."""
    __tablename__ = "abdm_hi_transfers"

    id: Mapped[uuid.UUID] = _id()
    transaction_id: Mapped[str] = mapped_column(String(64), nullable=False)
    consent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    consent_artefact_id: Mapped[uuid.UUID | None] = _fk("abdm_consent_artefacts")
    lab_member_id: Mapped[uuid.UUID] = _fk("members", nullable=False)
    callback_id: Mapped[uuid.UUID | None] = _fk("abdm_callbacks")
    date_from: Mapped[datetime | None] = _ts()
    date_to: Mapped[datetime | None] = _ts()
    push_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    push_url_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    hiu_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    hiu_nonce: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hiu_key_expiry: Mapped[datetime | None] = _ts()
    hmac_key_fp, enc_key_fp = _fps()
    status: Mapped[TransferStatus] = _enum(TransferStatus, "abdm_transfer_status")
    refuse_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pages_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pages_sent: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    deadline_at: Mapped[datetime] = _ts(False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    leased_until: Mapped[datetime | None] = _ts()
    started_at: Mapped[datetime | None] = _ts()
    finished_at: Mapped[datetime | None] = _ts()
    notify_request_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = _ts(False, "now()")

    __table_args__ = (UniqueConstraint("transaction_id", name="uq_abdm_hi_transfers_transaction"),
                      Index("ix_abdm_hi_transfers_due", "status", "created_at"))


class AbdmHiTransferItem(Base):
    __tablename__ = "abdm_hi_transfer_items"

    id: Mapped[uuid.UUID] = _id()
    transfer_id: Mapped[uuid.UUID] = _fk("abdm_hi_transfers", nullable=False)
    care_context_reference: Mapped[str] = mapped_column(String(64), nullable=False)
    hi_status: Mapped[HiItemStatus] = _enum(HiItemStatus, "abdm_hi_item_status")
    reason: Mapped[HiItemReason | None] = mapped_column(SAEnum(HiItemReason, name="abdm_hi_item_reason"),
                                                        nullable=True)
    root_report_ids: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(UUID(as_uuid=True)), nullable=False)
    recorded_at: Mapped[datetime] = _ts(False, "clock_timestamp()")

    __table_args__ = (Index("ix_abdm_hi_transfer_items_transfer", "transfer_id"),)


class AbhaVerification(Base):
    """Proof that the ABHA holder controls the ABHA for one order (P6-14). Append-only; the latest row (``seq``) wins."""
    __tablename__ = "abha_verifications"

    id: Mapped[uuid.UUID] = _id()
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    order_id: Mapped[uuid.UUID] = _fk("orders", nullable=False)
    method: Mapped[VerificationMethod] = _enum(VerificationMethod, "abha_verification_method")
    abha_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    abha_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    abha_mask: Mapped[str | None] = mapped_column(String(20), nullable=True)
    abha_address_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    abha_address_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    abha_address_mask: Mapped[str] = mapped_column(String(40), nullable=False)
    #: ABDM's ``kycVerified`` (DHIS Corrigendum 7 counts KYC-verified ABHAs only).
    kyc_verified: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    patient_session_id: Mapped[uuid.UUID | None] = _fk("patient_sessions")
    member_session_id: Mapped[uuid.UUID | None] = _fk("user_sessions")
    api_key_id: Mapped[uuid.UUID | None] = _fk("api_keys")
    declared_actor: Mapped[str | None] = mapped_column(String(128), nullable=True)
    callback_id: Mapped[uuid.UUID | None] = _fk("abdm_callbacks")
    hmac_key_fp, enc_key_fp = _fps(False)
    verified_at: Mapped[datetime] = _ts(False, "clock_timestamp()")

    __table_args__ = (UniqueConstraint("seq", name="uq_abha_verifications_seq"),
                      Index("ix_abha_verifications_order", "order_id", "seq"),
                      Index("ix_abha_verifications_address", "abha_address_digest"))


class AbhaVerificationAttempt(Base):
    """One "send me a code" for one order (P6-7): the ABDM ``txnId`` only, encrypted. The T-token and X-token of the
    confirm step are held in memory for that request and never stored (ledger Ruling A2-2)."""
    __tablename__ = "abha_verification_attempts"

    id: Mapped[uuid.UUID] = _id()
    order_id: Mapped[uuid.UUID] = _fk("orders", nullable=False)
    method: Mapped[VerificationMethod] = _enum(VerificationMethod, "abha_verification_method")
    txn_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: The address route's address (given at start or on the order).
    abha_address_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    abha_address_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    hmac_key_fp, enc_key_fp = _fps()
    expires_at: Mapped[datetime] = _ts(False)
    otp_requested_at: Mapped[datetime | None] = _ts()
    #: Review C-7 (migration 0060): PATIENT (the order's link) or SENDER (+ which member) — budgets are kept apart.
    initiated_by: Mapped[str] = mapped_column(String(8), nullable=False)
    sender_member_id: Mapped[uuid.UUID | None] = _fk("members")
    #: Review C-6 (migration 0059): the code was submitted — the attempt is CLAIMED before ABDM is called.
    otp_submitted_at: Mapped[datetime | None] = _ts()
    created_at: Mapped[datetime] = _ts(False, "now()")
    closed_at: Mapped[datetime | None] = _ts()
    close_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: Review round 2 (Q-5, migration 0070): the ABHA NUMBER the patient named on an order sent with no ABHA — its
    #: keyed digest only (the number itself lives in the request's memory).
    abha_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: Review round 3 (data M-2, migration 0075): its ciphertext, so the key rotation re-keys the digest.
    abha_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("ix_abha_verification_attempts_order", "order_id", "created_at"),
                      Index("ix_abha_verification_attempts_sender", "sender_member_id", "created_at"))


class AbdmCallbackTokenSeen(Base):
    """Review round 2 (Q-14, migration 0071): the token replay store — each VERIFIED callback token's digest with the
    digest of the body it came with, kept for the token's lifetime. The same token with another body is a replay."""
    __tablename__ = "abdm_callback_tokens_seen"

    token_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    #: Review round 2 (Q-16): the digest of (kind, facility headers, request id, body) the token was first used for.
    binding_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = _ts(False)
    first_seen_at: Mapped[datetime] = _ts(False, "now()")

    __table_args__ = (Index("ix_abdm_callback_tokens_seen_expires", "expires_at"),)


class AbdmDiscoveryMatch(Base):
    """Review round 1 (P-1, migration 0066): what a VERIFIED discovery offered — the care context, how it matched and
    the DISCOVER callback (whose encrypted body names the ABHA address: nothing protected is stored here). Insert-only."""
    __tablename__ = "abdm_discovery_matches"

    id: Mapped[uuid.UUID] = _id()
    callback_id: Mapped[uuid.UUID] = _fk("abdm_callbacks", nullable=False)
    care_context_id: Mapped[uuid.UUID] = _fk("abdm_care_contexts", nullable=False)
    matched_by: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = _ts(False, "now()")

    __table_args__ = (Index("ix_abdm_discovery_matches_cc", "care_context_id", "created_at"),)


class LabAbdmProfile(Base):
    """The operator's readiness INPUTS for one lab (P6-29). Readiness itself is computed fresh, never stored."""
    __tablename__ = "lab_abdm_profiles"

    lab_member_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"),
                                                     primary_key=True)
    hip_name: Mapped[str | None] = mapped_column(String(15), nullable=True)
    bridge_is_hip: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    bridge_checked_at: Mapped[datetime | None] = _ts()
    #: Review round 1 (P-18, migration 0063): the first bridge check that did NOT list the lab (cleared when listed).
    bridge_missing_since: Mapped[datetime | None] = _ts()
    dpa_signed_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    dpa_reference: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = _ts(False, "now()")

    __table_args__ = (UniqueConstraint("hip_name", name="uq_lab_abdm_profiles_hip_name"),)


# Plan 06 (migrations 0057-0060).
# The CHECK constraints the migrations create on these tables, declared here so the model metadata names them all
# (tests/test_review_round3.py compares names); the text is the database's own definition (pg_get_constraintdef).
def _declare_checks() -> None:
    from sqlalchemy import CheckConstraint
    for model, name, sql in (
    (AbdmCallback, "ck_abdm_callbacks_attempts",
     '(attempts >= 0)'),
    (AbdmCallback, "ck_abdm_callbacks_body",
     '(((body_encrypted IS NULL) = (body_sha256 IS NULL)) AND ((body_encrypted IS NULL) OR ((hmac_key_fp IS NOT NULL) AND (enc_key_fp IS NOT NULL))))'),
    (AbdmCallback, "ck_abdm_callbacks_dropped",
     "(((status = 'DROPPED'::abdm_callback_status) = (drop_reason IS NOT NULL)) AND (((status = 'DROPPED'::abdm_callback_status) OR (body_purged_at IS NOT NULL)) = (body_encrypted IS NULL)) AND ((body_purged_at IS NULL) OR (status = ANY (ARRAY['DONE'::abdm_callback_status, 'FAILED'::abdm_callback_status]))))"),
    (AbdmCareContext, "ck_abdm_care_contexts_address",
     '(((abha_address_digest IS NULL) = (abha_address_encrypted IS NULL)) AND ((abha_address_digest IS NULL) OR ((hmac_key_fp IS NOT NULL) AND (enc_key_fp IS NOT NULL))))'),
    (AbdmCareContext, "ck_abdm_care_contexts_address_to_link",
     "((state = ANY (ARRAY['PENDING_LINK'::abdm_care_context_state, 'LINK_FAILED'::abdm_care_context_state])) OR (abha_address_digest IS NOT NULL))"),
    (AbdmCareContext, "ck_abdm_care_contexts_reference",
     "((reference)::text ~ '^RHX[A-Z2-7]{10}$'::text)"),
    (AbdmConsentArtefact, "ck_abdm_consent_artefacts_address",
     '((patient_abha_address_digest IS NULL) = (patient_abha_address_encrypted IS NULL))'),
    (AbdmHiTransferItem, "ck_abdm_hi_transfer_items_reason",
     "((hi_status = 'ERRORED'::abdm_hi_item_status) = (reason IS NOT NULL))"),
    (AbdmHiTransfer, "ck_abdm_hi_transfers_pages",
     '((pages_sent >= 0) AND (attempts >= 0) AND ((pages_total IS NULL) OR (pages_sent <= pages_total)))'),
    (AbdmHiTransfer, "ck_abdm_hi_transfers_protected",
     '(((push_url_encrypted IS NULL) = (push_host IS NULL)) AND (((push_url_encrypted IS NULL) AND (hiu_key_encrypted IS NULL)) OR ((hmac_key_fp IS NOT NULL) AND (enc_key_fp IS NOT NULL))))'),
    (AbdmHiTransfer, "ck_abdm_hi_transfers_artefact",
     "((status = 'REFUSED'::abdm_transfer_status) OR (consent_artefact_id IS NOT NULL))"),
    (AbdmHiTransfer, "ck_abdm_hi_transfers_refused",
     "((status <> 'REFUSED'::abdm_transfer_status) OR (refuse_code IS NOT NULL))"),
    (AbdmHostPause, "ck_abdm_host_pauses_count",
     '(consecutive_1022 >= 0)'),
    (AbdmHostPause, "ck_abdm_host_pauses_timeouts",
     '(consecutive_timeouts >= 0)'),
    (AbdmHostPause, "ck_abdm_host_pauses_1016",
     '(consecutive_1016 >= 0)'),
    (AbdmCallbackDropCount, "ck_abdm_callback_drop_counts_count",
     '(count >= 1)'),
    (AbdmRequest, "ck_abdm_requests_throttles",
     '((throttles >= 0) AND (throttles <= attempts))'),
    (AbdmHostPause, "ck_abdm_host_pauses_host",
     "((host)::text = ANY ((ARRAY['gateway'::character varying, 'abha'::character varying])::text[]))"),
    (AbdmPatientRef, "ck_abdm_patient_refs_reference",
     "((reference)::text ~ '^RHX[A-Z2-7]{10}$'::text)"),
    (AbdmRequest, "ck_abdm_requests_attempts",
     '(attempts >= 0)'),
    (AbdmRequest, "ck_abdm_requests_body",
     '(((body_encrypted IS NULL) = (body_sha256 IS NULL)) AND ((body_encrypted IS NULL) OR ((hmac_key_fp IS NOT NULL) AND (enc_key_fp IS NOT NULL))))'),
    (AbdmRequest, "ck_abdm_requests_no_retry_body",
     "(((op)::text <> ALL (ARRAY['ABHA_LOGIN_OTP'::text, 'ABHA_LOGIN_VERIFY'::text, 'ABHA_VERIFY_USER'::text, 'PHR_LOGIN_OTP'::text, 'PHR_LOGIN_VERIFY'::text])) OR (body_encrypted IS NULL))"),
    (AbhaVerificationAttempt, "ck_abha_verification_attempts_address",
     '((abha_address_digest IS NULL) = (abha_address_encrypted IS NULL))'),
    (AbhaVerificationAttempt, "ck_abha_verification_attempts_fp",
     '(((txn_encrypted IS NULL) AND (abha_address_encrypted IS NULL)) OR ((hmac_key_fp IS NOT NULL) AND (enc_key_fp IS NOT NULL)))'),
    (AbhaVerificationAttempt, "ck_abha_verification_attempts_initiator",
     "(((initiated_by)::text = ANY ((ARRAY['PATIENT'::character varying, 'SENDER'::character varying])::text[])) AND (((initiated_by)::text = 'SENDER'::text) = (sender_member_id IS NOT NULL)))"),
    (AbhaVerificationAttempt, "ck_abha_verification_attempts_abha_pair",
     '((abha_encrypted IS NULL) OR (abha_digest IS NOT NULL))'),
    (AbhaVerificationAttempt, "ck_abha_verification_attempts_named_by_patient",
     "((abha_digest IS NULL) OR ((initiated_by)::text = 'PATIENT'::text))"),
    (AbhaVerificationAttempt, "ck_abha_verification_attempts_method",
     "((method)::text <> 'DISCOVERY_LINK'::text)"),
    (AbhaVerification, "ck_abha_verifications_evidence",
     " CASE WHEN ((method)::text = ANY (ARRAY['DISCOVERY_LINK'::text, 'ABDM_LOGIN_DISCOVERY'::text])) THEN ((callback_id IS NOT NULL) AND (num_nonnulls(patient_session_id, member_session_id, api_key_id, declared_actor) = 0)) ELSE ((callback_id IS NULL) AND (num_nonnulls(patient_session_id, member_session_id, api_key_id) = 1)) END"),
    (AbdmDiscoveryMatch, "ck_abdm_discovery_matches_matched_by",
     "((matched_by)::text = ANY ((ARRAY['M1_BINDING'::character varying, 'ABDM_DEMOGRAPHICS'::character varying])::text[]))"),
    (AbhaVerification, "ck_abha_verifications_number",
     '(((abha_digest IS NULL) = (abha_encrypted IS NULL)) AND ((abha_digest IS NULL) = (abha_mask IS NULL)))'),
    (LabAbdmProfile, "ck_lab_abdm_profiles_dpa",
     '((dpa_signed_on IS NULL) = (dpa_reference IS NULL))'),
    (LabAbdmProfile, "ck_lab_abdm_profiles_hip_name",
     "((hip_name IS NULL) OR ((hip_name)::text ~ '^[A-Za-z0-9 ]{1,15}$'::text))"),
    ):
        model.__table__.append_constraint(CheckConstraint(sql, name=name))


_declare_checks()


class AbhaBindingRelease(Base):
    """Review round 3 (S-1, migration 0075): a BINDING verification set aside (append-only) — by the sender's
    correction before anything was linked (SENDER_CORRECTION) or by the operator's wrong-ABHA route. ``policy.m1_binding``
    never returns a released verification."""
    __tablename__ = "abha_binding_releases"

    id: Mapped[uuid.UUID] = _id()
    verification_id: Mapped[uuid.UUID] = _fk("abha_verifications", nullable=False)
    order_id: Mapped[uuid.UUID] = _fk("orders", nullable=False)
    reason_code: Mapped[str] = mapped_column(String(32), nullable=False)
    released_at: Mapped[datetime] = _ts(False, "now()")

    __table_args__ = (UniqueConstraint("verification_id", name="uq_abha_binding_releases_verification"),
                      Index("ix_abha_binding_releases_order", "order_id"),
                      CheckConstraint("reason_code IN ('SENDER_CORRECTION', 'ANOTHER_PERSONS_ABHA', 'PATIENT_REPORTED', "
                                      "'SENDER_REPORTED', 'LAB_REPORTED')", name="ck_abha_binding_releases_reason"))
