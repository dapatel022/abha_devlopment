"""Outgoing messages (SMS, WhatsApp, email).

★ In the ecosystem phase this table IS the capture inbox (design §10: "all messages are captured
  locally and nothing leaves the machine"). The operator reads it with
  ``python -m app.cli messages-list`` / ``messages-show`` (local/test only).
★ Destination and body are protected like every other contact value: the body of an OTP or an
  invite message is itself a secret (it holds the code or the link), so it is encrypted at rest and
  never logged.
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.members.models import Channel


class MessageTemplate(enum.StrEnum):
    MEMBER_INVITE = "MEMBER_INVITE"
    STAFF_INVITE = "STAFF_INVITE"
    OTP = "OTP"
    KEY_CLAIM = "KEY_CLAIM"
    CONTACT_CHANGE = "CONTACT_CHANGE"
    DOCTOR_RELINK = "DOCTOR_RELINK"
    # ---- plan 04A: messages to patients about one order (fixed texts: app/messaging/templates.py)
    ORDER_LINK = "ORDER_LINK"                  # choose / confirm a lab (link)
    ORDER_SENT = "ORDER_SENT"                  # your tests were sent to <lab> (link to see or cancel)
    ORDER_REMINDER = "ORDER_REMINDER"          # still waiting for your choice (new link)
    ORDER_CHOOSE_AGAIN = "ORDER_CHOOSE_AGAIN"  # the lab declined / is unavailable / has not accepted (link)
    ORDER_CODE = "ORDER_CODE"                  # your "decide later" code
    ORDER_CANCELLED = "ORDER_CANCELLED"        # the clinic cancelled the order (no link)
    ORDER_EXPIRED = "ORDER_EXPIRED"            # no lab was chosen in time (no link)
    ORDER_RECOLLECTION = "ORDER_RECOLLECTION"  # the lab must take the sample again (round 1, I3b)
    ORDER_STALLED = "ORDER_STALLED"            # accepted, nothing happened yet (round 1, I3c)
    ORDER_PAUSED = "ORDER_PAUSED"              # the sender cannot send now: "contact your clinic" (round 2, O-3)
    # ---- plan 04B: results
    RESULT_READY = "RESULT_READY"              # your results (or some of them) are ready (RESULT link)
    RESULT_CORRECTED = "RESULT_CORRECTED"      # the lab corrected your report (RESULT link)
    RESULT_OVERDUE = "RESULT_OVERDUE"          # taking longer than expected (no link)
    CRITICAL_RESULT_DOCTOR = "CRITICAL_RESULT_DOCTOR"          # to the ordering doctor's own phone (no patient data)
    CRITICAL_RESULT_ESCALATION = "CRITICAL_RESULT_ESCALATION"  # to the clinic's admins after the window
    CRITICAL_RESULT_PATIENT = "CRITICAL_RESULT_PATIENT"        # family orders: "contact a doctor today" + lab phone
    # Plan 04B round 2
    RESULT_WITHDRAWN = "RESULT_WITHDRAWN"                      # D-3: a report entered in error was withdrawn
    RESULT_NOT_PERFORMED = "RESULT_NOT_PERFORMED"              # D-5: none of the tests could be done
    CRITICAL_RESULT_DOCTOR_REMINDER = "CRITICAL_RESULT_DOCTOR_REMINDER"  # D-1: still not acknowledged, nobody else
    CRITICAL_UNREACHED_LAB = "CRITICAL_UNREACHED_LAB"          # D-1: "please phone the clinic"
    RESULT_UPDATED = "RESULT_UPDATED"                          # E-5: merged follow-up, points to the earlier link
    #: Plan 05 (P5-13): to the LAB of an order with no doctor — "phone the patient now", then one reminder.
    CRITICAL_NO_DOCTOR_LAB = "CRITICAL_NO_DOCTOR_LAB"
    CRITICAL_NO_DOCTOR_LAB_REMINDER = "CRITICAL_NO_DOCTOR_LAB_REMINDER"
    #: Plan 05 (P5-19): ONE morning text per phone about yesterday's held routine texts (no link).
    PHONE_DAILY_SUMMARY = "PHONE_DAILY_SUMMARY"
    #: Plan 07 (P7-17): to a LAB's contact about its own invoice — issued, overdue, past the grace period.
    BILLING_STATEMENT_ISSUED = "BILLING_STATEMENT_ISSUED"
    BILLING_OVERDUE = "BILLING_OVERDUE"
    BILLING_PAST_GRACE = "BILLING_PAST_GRACE"
    #: Plan 06 (P6-24): the code to link an order's report from the patient's ABHA app (to the ORDER's phone).
    ABDM_LINK_OTP = "ABDM_LINK_OTP"
    #: Plan WEB task B1a (O-5, W-3): a new link the PATIENT asked for ("Text me a new link"), to the ORDER's phone only —
    #: essential (never held, merged or throttled), its own per-order limits, never the clinic's or the app's budget.
    PATIENT_NEW_LINK = "PATIENT_NEW_LINK"


class MessageStatus(enum.StrEnum):
    QUEUED = "QUEUED"
    DELIVERED = "DELIVERED"


class OutgoingMessage(Base):
    __tablename__ = "outgoing_messages"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    template: Mapped[MessageTemplate] = mapped_column(SAEnum(MessageTemplate, name="message_template"),
                                                      nullable=False)
    channel: Mapped[Channel] = mapped_column(SAEnum(Channel, name="contact_channel"), nullable=False)
    destination_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    destination_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    destination_mask: Mapped[str] = mapped_column(String(260), nullable=False)
    #: Review round 3 (security M-1): NULL once redacted — the fixed marker (``templates.REDACTED_BODY``); a redaction
    #: never writes a new text (the database refuses one, migration 0051).
    body_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    hmac_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    enc_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[MessageStatus] = mapped_column(SAEnum(MessageStatus, name="message_status"), nullable=False,
                                                  default=MessageStatus.QUEUED, server_default="QUEUED")
    provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Plan 04A (carry-forward "purge live tokens/OTPs"): set when a body that carried a live link, code or OTP was
    #: replaced by a fixed marker (after delivery by a real provider; after MESSAGE_SECRET_RETENTION_HOURS in capture).
    redacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                 default=lambda: datetime.now(timezone.utc),
                                                 server_default=text("now()"))
    #: Plan 05 review round 1 (G-1): whose order caused a patient order/result text — the per-(sender, phone) budget.
    #: Required on every NEW patient text (trigger ``trg_outgoing_messages_patient_sender``, migration 0048 — a CHECK,
    #: even NOT VALID, also blocked redacting and delivering older rows); null for the rest.
    sender_member_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("members.id",
                                                               ondelete="RESTRICT"), nullable=True)
    #: Review round 2 (H-1): the clinic the order was placed for (a clinic's own order: itself; an EHR app's: the clinic
    #: it ordered for; a family app's: NULL). Budgets are per (sender, clinic, phone). The record of sent texts is
    #: append-only except delivery, redaction and key rotation (``trg_outgoing_messages_legal``, migration 0049).
    clinic_member_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("members.id",
                                                               ondelete="RESTRICT"), nullable=True)
    #: Review round 3 (J-2): caused by a FAMILY APP's own action (create, resend, lab choice, cancel) — the only texts
    #: its daily budget counts (a code the phone holder asks for never does). Frozen (no UPDATE grant, trigger).
    app_action: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))

    __table_args__ = (Index("ix_outgoing_messages_destination", "destination_digest", "created_at"),
                      Index("ix_outgoing_messages_dest_sender", "destination_digest", "sender_member_id", "created_at"),
                      CheckConstraint("body_encrypted IS NOT NULL OR redacted_at IS NOT NULL",
                                      name="ck_outgoing_messages_body_or_redacted"))

    def body_text(self) -> str:
        """The stored text as the operator may read it: the fixed marker once redacted."""
        from app.messaging.templates import REDACTED_BODY
        from app.security import crypto
        return REDACTED_BODY if self.body_encrypted is None else crypto.decrypt(self.body_encrypted)


class PhoneTextHold(Base):
    """Plan 05 (P5-19, NB-017): ROUTINE patient texts HELD for one (sender, phone) on one India date (the ceiling, per
    sender since review round 1, G-1), and when its morning summary went out. The phone is protected like every other
    (digest + Fernet + mask + key fingerprints, covered by key rotation). No DELETE grant; the legal changes are a
    trigger (G-7, migration 0047): the count only grows, the summary and unreadable stamps are set once, the protected
    phone changes only with a key rotation."""
    __tablename__ = "phone_text_holds"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    phone_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    phone_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    phone_mask: Mapped[str] = mapped_column(String(16), nullable=False)
    hmac_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    enc_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    #: The India date (database clock) the texts were held on.
    held_on: Mapped[date] = mapped_column(Date, nullable=False)
    held_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    summary_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    #: Review round 1 (G-1): whose orders' texts were held (null only on rows from before migration 0047).
    sender_member_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("members.id",
                                                               ondelete="RESTRICT"), nullable=True)
    #: Review round 1 (G-9): the summary sweep could not read this row — skipped from then on, shown to the operator.
    unreadable_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Review round 2 (H-1): the clinic an EHR app's held texts were for (per (sender, clinic, phone, day)).
    clinic_member_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("members.id",
                                                               ondelete="RESTRICT"), nullable=True)
    #: Review round 3 (J-8): failed summary attempts of this row's group — retried by later sweeps; stamped unreadable
    #: only after ``ceiling.MAX_SUMMARY_ATTEMPTS``. Only grows for the service role; the owner's clear resets it.
    summary_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))

    __table_args__ = (UniqueConstraint("sender_member_id", "clinic_member_id", "phone_digest", "held_on",
                                       name="uq_phone_text_holds_sender_phone_day", postgresql_nulls_not_distinct=True),
                      CheckConstraint("held_count >= 1", name="ck_phone_text_holds_count"),
                      CheckConstraint("summary_attempts >= 0", name="ck_phone_text_holds_attempts"),
                      Index("ix_phone_text_holds_pending", "held_on", postgresql_where=text("summary_sent_at IS NULL")))


class PhoneTextHoldOrder(Base):
    """Review round 3 (J-3): which orders a held routine text was about — the morning summary gives EACH order an
    instruction that works in its state at summary time. Append-only for the service role (migration 0051)."""
    __tablename__ = "phone_text_hold_orders"

    hold_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("phone_text_holds.id",
                                               ondelete="RESTRICT"), primary_key=True)
    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("orders.id", ondelete="RESTRICT"),
                                                primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))


class KeyFingerprint(Base):
    """Review round 2 (security M-1): a PII key fingerprint the OWNER registered (``python -m app.cli
    register-key-fingerprints``, owner credentials). A held-text row or a sent text changes its key fingerprint only to a
    registered one (the triggers of migration 0049). The service role reads it, never writes it."""
    __tablename__ = "key_fingerprints"

    fingerprint: Mapped[str] = mapped_column(String(16), primary_key=True)
    key_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    registered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                    server_default=text("now()"))
    #: Automated security review S-2 (migration 0050): ONE current fingerprint per kind. A rotation goes only TO it, and
    #: only FROM a fingerprint that is not current — a row on the current key is frozen until the next rotation.
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))

    __table_args__ = (CheckConstraint("key_kind IN ('HMAC', 'ENCRYPTION')", name="ck_key_fingerprints_kind"),
                      Index("uq_key_fingerprints_current", "key_kind", unique=True,
                            postgresql_where=text("is_current")))
