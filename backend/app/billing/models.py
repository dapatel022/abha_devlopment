"""Billing tables (plan 07; design §9). Labs, and only labs, are billed.

★ APPEND-ONLY. Price lists, plan assignments, the usage ledger, statements, their lines, credit notes, the usage each
  statement settled, payments and reminders are never rewritten or deleted (``append_only_guard`` trigger, no UPDATE or
  DELETE grant). A mistake is corrected by a NEW row: a new price-list version or plan assignment from an unbilled
  month, a credit note, a payment REVERSAL.
★ Only two columns are writable by the service: ``lab_billing_accounts.gstin`` (the lab's own GSTIN; a trigger bumps
  ``profile_version``) and ``document_counters.next_no`` (a trigger lets it grow by exactly one: gapless numbers).
★ Every ``lab_member_id`` is a LAB (``billing_lab_only`` trigger, P7-22). No billing table points at a doctor.
★ Money is BIGINT paise (P7-15). India months are DATE (the 1st), computed by ``india_month(ts)`` in the database.
★ No names, GSTINs, references or digests in logs, audit details or outbox payloads — ids, months, codes, paise only.
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime
from typing import ClassVar

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

#: P7-24: ONE transaction advisory lock serialises the ledger sweep, statement issuance, waivers and price-list/plan
#: changes. Usage inserts take it SHARED (trigger, migration 0052 keeps a frozen copy of the number). "ONBL".
BILLING_LOCK = 0x4F4E424C
#: Server-set columns (clock_timestamp, identity, trigger values) are read back at flush, never lazily.
_EAGER = {"eager_defaults": True}


class LabPlan(enum.StrEnum):
    FREE = "FREE"
    STANDARD = "STANDARD"
    API = "API"


class UsageType(enum.StrEnum):
    ORDER_COMPLETED = "ORDER_COMPLETED"
    ORDER_COMPLETED_REVERSED = "ORDER_COMPLETED_REVERSED"   # P7-10: a billed order later ENDED without a result
    REPORT_PUBLISHED_TO_ABHA = "REPORT_PUBLISHED_TO_ABHA"   # P7-3: counted, never priced in release 1
    API_ORDER_RECEIVED = "API_ORDER_RECEIVED"               # P7-3/P7-4: counted, never priced in release 1


class DocumentKind(enum.StrEnum):
    TAX_INVOICE = "TAX_INVOICE"   # money due and the network is GST-registered
    INVOICE = "INVOICE"           # money due, network not registered: no GST shown or charged
    STATEMENT = "STATEMENT"       # nothing due: no number, no due date


class LineItem(enum.StrEnum):
    PLAN_MONTHLY = "PLAN_MONTHLY"
    ORDER_COMPLETED = "ORDER_COMPLETED"
    ORDER_COMPLETED_NOT_BILLABLE = "ORDER_COMPLETED_NOT_BILLABLE"
    REPORT_PUBLISHED_TO_ABHA = "REPORT_PUBLISHED_TO_ABHA"
    API_ORDER_RECEIVED = "API_ORDER_RECEIVED"


#: P7-12: the five lines of every statement, in this order.
LINE_ORDER: tuple[LineItem, ...] = tuple(LineItem)


class CreditNoteKind(enum.StrEnum):
    USAGE_REVERSAL = "USAGE_REVERSAL"   # P7-13: a billed completion later ended without a result (E-9)
    WAIVER = "WAIVER"                   # the operator took back part of an invoice, with a reason


class WaiverReason(enum.StrEnum):
    GOODWILL = "GOODWILL"
    BILLING_ERROR = "BILLING_ERROR"
    DISPUTE_SETTLED = "DISPUTE_SETTLED"
    OTHER = "OTHER"


class PaymentKind(enum.StrEnum):
    PAYMENT = "PAYMENT"
    REVERSAL = "REVERSAL"     # a bounced, mistaken or refunded payment — a new row, never an edit


class PaymentMethod(enum.StrEnum):
    BANK_TRANSFER = "BANK_TRANSFER"
    UPI = "UPI"
    CHEQUE = "CHEQUE"
    PROVIDER = "PROVIDER"     # a payment provider's notice (FakeProvider in local/test; a real one is a later plan)
    #: Review round 1 (owner ruling, accountant Q-A9): tax the lab deducted at source and paid to the government on the
    #: network's behalf — recorded with the TDS certificate reference, like any payment.
    TDS_DEDUCTED = "TDS_DEDUCTED"


class PaymentReversalReason(enum.StrEnum):
    BOUNCED = "BOUNCED"
    ENTERED_IN_ERROR = "ENTERED_IN_ERROR"
    REFUNDED = "REFUNDED"


class ReminderKind(enum.StrEnum):
    STATEMENT_ISSUED = "STATEMENT_ISSUED"
    OVERDUE = "OVERDUE"
    PAST_GRACE = "PAST_GRACE"


class ReminderOutcome(enum.StrEnum):
    QUEUED = "QUEUED"
    NO_CONTACT = "NO_CONTACT"   # DONT-DO #48: recorded, never counted as sent


def _enum(cls: type[enum.Enum], name: str, *, nullable: bool = False):
    return mapped_column(SAEnum(cls, name=name), nullable=nullable)


def _id() -> Mapped[uuid.UUID]:
    # No Python-side default: an INSERT … SELECT would stamp ONE uuid on every row (and ON CONFLICT DO NOTHING would
    # silently keep only the first). The database makes each id.
    return mapped_column(UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))


def _lab_fk(*, primary_key: bool = False) -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"), nullable=False,
                         primary_key=primary_key)


def _fk(table: str, *, nullable: bool = False) -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), ForeignKey(f"{table}.id", ondelete="RESTRICT"), nullable=nullable)


def _clock() -> Mapped[datetime]:
    """Set by the database's ``clock_timestamp()`` (DONT-DO #54: the time the row was really written)."""
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()"))


def _paise(nullable: bool = False) -> Mapped[int]:
    return mapped_column(BigInteger, nullable=nullable)


class PriceList(Base):
    """P7-1: what a lab pays, by version. The Free plan is always ₹0 (no column)."""
    __tablename__ = "billing_price_lists"
    __mapper_args__: ClassVar[dict] = _EAGER

    id: Mapped[uuid.UUID] = _id()
    version: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    standard_monthly_paise: Mapped[int] = _paise()
    api_monthly_paise: Mapped[int] = _paise()
    order_completed_paise: Mapped[int] = _paise()
    abha_report_paise: Mapped[int] = _paise()
    api_order_paise: Mapped[int] = _paise()
    per_order_fee_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    gst_rate_bp: Mapped[int] = mapped_column(Integer, nullable=False)
    sac_code: Mapped[str] = mapped_column(String(8), nullable=False)
    source_note: Mapped[str] = mapped_column(String(200), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    loaded_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    loaded_by: Mapped[str] = mapped_column(String(128), nullable=False)
    loaded_at: Mapped[datetime] = _clock()

    __table_args__ = (
        CheckConstraint("EXTRACT(DAY FROM effective_from) = 1", name="ck_billing_price_lists_month"),
        CheckConstraint("version > 0", name="ck_billing_price_lists_version"),
        CheckConstraint("standard_monthly_paise >= 0 AND api_monthly_paise >= 0 AND order_completed_paise >= 0 "
                        "AND abha_report_paise >= 0 AND api_order_paise >= 0", name="ck_billing_price_lists_paise"),
        CheckConstraint("per_order_fee_enabled OR order_completed_paise = 0", name="ck_billing_price_lists_fee_lock"),
        CheckConstraint("abha_report_paise = 0 AND api_order_paise = 0", name="ck_billing_price_lists_count_only"),
        CheckConstraint("gst_rate_bp BETWEEN 0 AND 2800", name="ck_billing_price_lists_gst_rate"),
        CheckConstraint("sac_code ~ '^[0-9]{6}$'", name="ck_billing_price_lists_sac"),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="ck_billing_price_lists_sha"),
    )


class LabBillingAccount(Base):
    __tablename__ = "lab_billing_accounts"
    __mapper_args__: ClassVar[dict] = _EAGER

    lab_member_id: Mapped[uuid.UUID] = _lab_fk(primary_key=True)
    gstin: Mapped[str | None] = mapped_column(String(15), nullable=True)
    billing_start_month: Mapped[date] = mapped_column(Date, nullable=False)
    profile_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    created_at: Mapped[datetime] = _clock()
    updated_at: Mapped[datetime] = _clock()

    __table_args__ = (
        CheckConstraint("gstin IS NULL OR gstin ~ '^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$'",
                        name="ck_lab_billing_accounts_gstin"),
        CheckConstraint("EXTRACT(DAY FROM billing_start_month) = 1", name="ck_lab_billing_accounts_month"),
    )


class PlanAssignment(Base):
    """P7-6: the plan for month M is the assignment with the greatest ``effective_from ≤ M``, ties to the highest seq."""
    __tablename__ = "lab_plan_assignments"
    __mapper_args__: ClassVar[dict] = _EAGER

    id: Mapped[uuid.UUID] = _id()
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False, unique=True)
    lab_member_id: Mapped[uuid.UUID] = _lab_fk()
    plan: Mapped[LabPlan] = _enum(LabPlan, "lab_plan")
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    trial_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    reason: Mapped[str] = mapped_column(String(200), nullable=False)
    assigned_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    assigned_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = _clock()

    __table_args__ = (
        CheckConstraint("EXTRACT(DAY FROM effective_from) = 1", name="ck_lab_plan_assignments_month"),
        CheckConstraint("trial_until IS NULL OR (EXTRACT(DAY FROM trial_until) = 1 AND trial_until >= effective_from)",
                        name="ck_lab_plan_assignments_trial"),
        Index("ix_lab_plan_assignments_lab", "lab_member_id", "effective_from"),
    )


class UsageEvent(Base):
    """P7-9..P7-11: one row per billable event, written exactly once. ``recorded_at``, ``billing_month`` and ``late``
    are set by the insert trigger (a row for a month already on a statement rolls forward, marked late)."""
    __tablename__ = "usage_events"
    __mapper_args__: ClassVar[dict] = _EAGER

    id: Mapped[uuid.UUID] = _id()
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False, unique=True)
    lab_member_id: Mapped[uuid.UUID] = _lab_fk()
    usage_type: Mapped[UsageType] = _enum(UsageType, "usage_type")
    order_id: Mapped[uuid.UUID] = _fk("orders")
    send_id: Mapped[uuid.UUID | None] = _fk("order_sends", nullable=True)
    report_id: Mapped[uuid.UUID | None] = _fk("order_reports", nullable=True)
    reverses_id: Mapped[uuid.UUID | None] = _fk("usage_events", nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_at: Mapped[datetime] = _clock()
    billing_month: Mapped[date] = mapped_column(Date, nullable=False, server_default=text("'1970-01-01'"))
    late: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    __table_args__ = (
        CheckConstraint("(usage_type = 'ORDER_COMPLETED_REVERSED') = (reverses_id IS NOT NULL)",
                        name="ck_usage_events_reversal"),
        CheckConstraint("(usage_type = 'API_ORDER_RECEIVED') = (send_id IS NOT NULL)", name="ck_usage_events_send"),
        CheckConstraint("(usage_type = 'REPORT_PUBLISHED_TO_ABHA') = (report_id IS NOT NULL)",
                        name="ck_usage_events_report"),
        Index("uq_usage_events_completed", "order_id", unique=True,
              postgresql_where=text("usage_type = 'ORDER_COMPLETED'")),
        Index("uq_usage_events_reversed", "order_id", unique=True,
              postgresql_where=text("usage_type = 'ORDER_COMPLETED_REVERSED'")),
        Index("uq_usage_events_send", "send_id", unique=True,
              postgresql_where=text("usage_type = 'API_ORDER_RECEIVED'")),
        Index("uq_usage_events_report", "report_id", unique=True,
              postgresql_where=text("usage_type = 'REPORT_PUBLISHED_TO_ABHA'")),
        Index("ix_usage_events_lab_month", "lab_member_id", "billing_month"),
    )


_TAX_TOTAL = "total_paise = taxable_paise + cgst_paise + sgst_paise + igst_paise"
#: Review round 2 (L-3, data M-7): a credit note's total also carries its round-off line (0–99 paise).
_CREDIT_TOTAL = "total_paise = taxable_paise + cgst_paise + sgst_paise + igst_paise + round_off_paise"
_TAX_NON_NEGATIVE = ("taxable_paise >= 0 AND cgst_paise >= 0 AND sgst_paise >= 0 AND igst_paise >= 0 AND "
                     "cgst_rate_bp >= 0 AND sgst_rate_bp >= 0 AND igst_rate_bp >= 0")


class Statement(Base):
    """P7-12: one per lab per India month, even at ₹0. Snapshots everything it was computed from."""
    __tablename__ = "statements"
    __mapper_args__: ClassVar[dict] = _EAGER

    id: Mapped[uuid.UUID] = _id()
    lab_member_id: Mapped[uuid.UUID] = _lab_fk()
    billing_month: Mapped[date] = mapped_column(Date, nullable=False)
    kind: Mapped[DocumentKind] = _enum(DocumentKind, "billing_document_kind")
    invoice_no: Mapped[str | None] = mapped_column(String(16), nullable=True, unique=True)
    financial_year: Mapped[str] = mapped_column(String(7), nullable=False)
    issued_at: Mapped[datetime] = _clock()
    issued_on: Mapped[date] = mapped_column(Date, nullable=False)
    due_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    plan: Mapped[LabPlan] = _enum(LabPlan, "lab_plan")
    trial: Mapped[bool] = mapped_column(Boolean, nullable=False)
    price_list_version: Mapped[int] = mapped_column(Integer, nullable=False)
    supplier_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    supplier_gstin: Mapped[str | None] = mapped_column(String(15), nullable=True)
    supplier_state: Mapped[str | None] = mapped_column(String(2), nullable=True)
    supplier_address: Mapped[str | None] = mapped_column(String(600), nullable=True)
    recipient_name: Mapped[str] = mapped_column(String(255), nullable=False)
    recipient_gstin: Mapped[str | None] = mapped_column(String(15), nullable=True)
    recipient_state: Mapped[str | None] = mapped_column(String(2), nullable=True)
    recipient_address: Mapped[str | None] = mapped_column(String(600), nullable=True)
    place_of_supply: Mapped[str | None] = mapped_column(String(2), nullable=True)
    sac_code: Mapped[str] = mapped_column(String(8), nullable=False)
    taxable_paise: Mapped[int] = _paise()
    cgst_rate_bp: Mapped[int] = mapped_column(Integer, nullable=False)
    cgst_paise: Mapped[int] = _paise()
    sgst_rate_bp: Mapped[int] = mapped_column(Integer, nullable=False)
    sgst_paise: Mapped[int] = _paise()
    igst_rate_bp: Mapped[int] = mapped_column(Integer, nullable=False)
    igst_paise: Mapped[int] = _paise()
    total_paise: Mapped[int] = _paise()
    issued_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    issued_by: Mapped[str] = mapped_column(String(128), nullable=False)
    #: Review round 1 (K-4): the top-level transaction that inserted the row (stamped by trigger
    #: ``statements_legal``; any value written is replaced). Lines and usage links are accepted only in it.
    issue_xact: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    __table_args__ = (
        UniqueConstraint("lab_member_id", "billing_month", name="uq_statements_lab_month"),
        CheckConstraint("EXTRACT(DAY FROM billing_month) = 1", name="ck_statements_month"),
        CheckConstraint(_TAX_NON_NEGATIVE, name="ck_statements_non_negative"),
        CheckConstraint(_TAX_TOTAL, name="ck_statements_total"),
        CheckConstraint("(kind = 'STATEMENT') = (total_paise = 0)", name="ck_statements_kind_total"),
        CheckConstraint("(kind = 'STATEMENT') = (invoice_no IS NULL) AND (kind = 'STATEMENT') = (due_on IS NULL)",
                        name="ck_statements_kind_number"),
        CheckConstraint("kind <> 'TAX_INVOICE' OR supplier_gstin IS NOT NULL", name="ck_statements_tax_invoice"),
        CheckConstraint("kind <> 'INVOICE' OR cgst_paise + sgst_paise + igst_paise = 0", name="ck_statements_invoice"),
        CheckConstraint("NOT (cgst_paise > 0 AND igst_paise > 0)", name="ck_statements_one_tax_kind"),
        CheckConstraint("kind = 'STATEMENT' OR (supplier_name IS NOT NULL AND supplier_state IS NOT NULL "
                        "AND supplier_address IS NOT NULL)", name="ck_statements_supplier"),
        CheckConstraint("due_on IS NULL OR due_on >= issued_on", name="ck_statements_due"),
        CheckConstraint("financial_year ~ '^[0-9]{4}-[0-9]{2}$'", name="ck_statements_fy"),
    )


class StatementLine(Base):
    __tablename__ = "statement_lines"
    __mapper_args__: ClassVar[dict] = _EAGER

    id: Mapped[uuid.UUID] = _id()
    statement_id: Mapped[uuid.UUID] = _fk("statements")
    line_no: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    item: Mapped[LineItem] = _enum(LineItem, "billing_line_item")
    description: Mapped[str] = mapped_column(String(120), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_paise: Mapped[int] = _paise()
    amount_paise: Mapped[int] = _paise()

    __table_args__ = (
        UniqueConstraint("statement_id", "line_no", name="uq_statement_lines_no"),
        CheckConstraint("quantity >= 0 AND unit_paise >= 0", name="ck_statement_lines_non_negative"),
        CheckConstraint("amount_paise = quantity * unit_paise", name="ck_statement_lines_amount"),
    )


class CreditNote(Base):
    """P7-13: a GST credit note against one invoice, in its own gapless series."""
    __tablename__ = "credit_notes"
    __mapper_args__: ClassVar[dict] = _EAGER

    id: Mapped[uuid.UUID] = _id()
    credit_note_no: Mapped[str] = mapped_column(String(16), nullable=False, unique=True)
    financial_year: Mapped[str] = mapped_column(String(7), nullable=False)
    lab_member_id: Mapped[uuid.UUID] = _lab_fk()
    kind: Mapped[CreditNoteKind] = _enum(CreditNoteKind, "credit_note_kind")
    against_statement_id: Mapped[uuid.UUID] = _fk("statements")
    issued_with_statement_id: Mapped[uuid.UUID | None] = _fk("statements", nullable=True)
    waiver_reason: Mapped[WaiverReason | None] = _enum(WaiverReason, "billing_waiver_reason", nullable=True)
    place_of_supply: Mapped[str | None] = mapped_column(String(2), nullable=True)
    taxable_paise: Mapped[int] = _paise()
    cgst_rate_bp: Mapped[int] = mapped_column(Integer, nullable=False)
    cgst_paise: Mapped[int] = _paise()
    sgst_rate_bp: Mapped[int] = mapped_column(Integer, nullable=False)
    sgst_paise: Mapped[int] = _paise()
    igst_rate_bp: Mapped[int] = mapped_column(Integer, nullable=False)
    igst_paise: Mapped[int] = _paise()
    total_paise: Mapped[int] = _paise()
    issued_at: Mapped[datetime] = _clock()
    issued_on: Mapped[date] = mapped_column(Date, nullable=False)
    issued_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    issued_by: Mapped[str] = mapped_column(String(128), nullable=False)
    #: Review round 1 (K-4): stamped by trigger ``credit_notes_legal`` (which also checks lab, kind, cap and number).
    issue_xact: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    #: Review round 2 (L-3, data M-7): the paise a note that closes what is owed cannot carry as equal CGST/SGST (≤ 2),
    #: plus any remainder under BILLING_MIN_CREDIT_NOTE_PAISE it folds in, so no paisa is left owed or later credited.
    round_off_paise: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))

    __table_args__ = (
        CheckConstraint(_TAX_NON_NEGATIVE, name="ck_credit_notes_non_negative"),
        CheckConstraint(_CREDIT_TOTAL, name="ck_credit_notes_total"),
        CheckConstraint("round_off_paise BETWEEN 0 AND 99", name="ck_credit_notes_round_off"),
        CheckConstraint("total_paise > 0", name="ck_credit_notes_positive"),
        CheckConstraint("(kind = 'WAIVER') = (waiver_reason IS NOT NULL)", name="ck_credit_notes_waiver"),
        CheckConstraint("(kind = 'USAGE_REVERSAL') = (issued_with_statement_id IS NOT NULL)",
                        name="ck_credit_notes_issued_with"),
        CheckConstraint("NOT (cgst_paise > 0 AND igst_paise > 0)", name="ck_credit_notes_one_tax_kind"),
        Index("ix_credit_notes_against", "against_statement_id"),
    )


class StatementUsage(Base):
    """Which statement settled each ledger row, at what unit (0 for count-only and netted rows; −U for a credited
    reversal, with its credit note)."""
    __tablename__ = "statement_usage"
    __mapper_args__: ClassVar[dict] = _EAGER

    id: Mapped[uuid.UUID] = _id()
    usage_event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("usage_events.id",
                                                                                     ondelete="RESTRICT"),
                                                      nullable=False, unique=True)
    statement_id: Mapped[uuid.UUID] = _fk("statements")
    unit_paise: Mapped[int] = _paise()
    credit_note_id: Mapped[uuid.UUID | None] = _fk("credit_notes", nullable=True)

    __table_args__ = (
        CheckConstraint("(unit_paise < 0) = (credit_note_id IS NOT NULL)", name="ck_statement_usage_credit"),
        Index("ix_statement_usage_statement", "statement_id"),
    )


class DocumentCounter(Base):
    """P7-14/P7-24: the next number of a series in a financial year, locked FOR UPDATE (gapless)."""
    __tablename__ = "document_counters"
    __mapper_args__: ClassVar[dict] = _EAGER

    series: Mapped[str] = mapped_column(String(8), primary_key=True)
    financial_year: Mapped[str] = mapped_column(String(7), primary_key=True)
    next_no: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Review round 2 (L-4): INVOICE or CREDIT_NOTE — one kind per series; a number comes from its own kind's counter,
    #: and a counter moves only in the transaction that inserts the document taking that number (deferred trigger).
    kind: Mapped[str] = mapped_column(String(12), nullable=False)

    __table_args__ = (CheckConstraint("next_no >= 1", name="ck_document_counters_next"),
                      CheckConstraint("kind IN ('INVOICE', 'CREDIT_NOTE')", name="ck_document_counters_kind"))


class CounterKind:
    INVOICE = "INVOICE"
    CREDIT_NOTE = "CREDIT_NOTE"


#: Review round 3 (N-4): the reference class and the normalised reference of a payment (also in migration 0056).
PAYMENT_REF_CLASS = "(CASE WHEN method = 'TDS_DEDUCTED' THEN 'TDS' ELSE 'MONEY' END)"
PAYMENT_REF_NORMALISED = "upper(translate(provider_ref, ' -./', ''))"


class Payment(Base):
    """P7-16: a payment received from a lab, or the REVERSAL of one. Idempotent by (lab, reference class, normalised
    reference) among live payments (review round 3, N-4)."""
    __tablename__ = "payments"
    __mapper_args__: ClassVar[dict] = _EAGER

    id: Mapped[uuid.UUID] = _id()
    lab_member_id: Mapped[uuid.UUID] = _lab_fk()
    kind: Mapped[PaymentKind] = _enum(PaymentKind, "payment_kind")
    amount_paise: Mapped[int] = _paise()
    method: Mapped[PaymentMethod] = _enum(PaymentMethod, "payment_method")
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    provider_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    received_on: Mapped[date] = mapped_column(Date, nullable=False)
    reverses_payment_id: Mapped[uuid.UUID | None] = _fk("payments", nullable=True)
    reversal_reason: Mapped[PaymentReversalReason | None] = _enum(PaymentReversalReason, "payment_reversal_reason",
                                                                  nullable=True)
    recorded_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String(128), nullable=False)
    recorded_at: Mapped[datetime] = _clock()
    #: Review round 1 (K-7): the n-th PAYMENT with this (provider, lab, method, reference) — set by trigger
    #: ``payments_legal``, which allows a new one only when every earlier one was REVERSED (a re-presented cheque). A
    #: reversal copies its payment's. Review round 2 (data M-2): a reference is unique per lab and method, not globally.
    occurrence: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("1"))
    #: Review round 3 (data M-1): a TDS certificate (TDS_DEDUCTED) names the financial year and quarter it covers — it
    #: settles the "TDS awaited" hold of THAT quarter (never matched by time). NULL for every other method.
    tds_financial_year: Mapped[str | None] = mapped_column(String(7), nullable=True)
    tds_quarter: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    #: Review round 3 (N-4): computed by the database (STORED generated columns), never written.
    ref_class: Mapped[str] = mapped_column(String(5), Computed(PAYMENT_REF_CLASS, persisted=True), nullable=False)
    ref_normalised: Mapped[str] = mapped_column(String(64), Computed(PAYMENT_REF_NORMALISED, persisted=True),
                                                nullable=False)

    __table_args__ = (
        CheckConstraint("amount_paise > 0", name="ck_payments_amount"),
        CheckConstraint("occurrence >= 1", name="ck_payments_occurrence"),
        CheckConstraint("provider_ref ~ '^[A-Za-z0-9/_.-]{1,64}$'", name="ck_payments_ref"),
        CheckConstraint("(kind = 'REVERSAL') = (reverses_payment_id IS NOT NULL) AND "
                        "(kind = 'REVERSAL') = (reversal_reason IS NOT NULL)", name="ck_payments_reversal"),
        CheckConstraint("(tds_financial_year IS NULL) = (tds_quarter IS NULL) AND (tds_financial_year IS NULL OR "
                        "(method = 'TDS_DEDUCTED' AND tds_financial_year ~ '^[0-9]{4}-[0-9]{2}$' AND tds_quarter "
                        "BETWEEN 1 AND 4))", name="ck_payments_tds_quarter"),
        #: Review round 3 (N-4): one live payment per (lab, reference class, normalised reference): MONEY (every
        #: method but a TDS certificate) or TDS; without spaces, dashes, dots and slashes, upper case.
        Index("uq_payments_ref", "lab_member_id", "ref_class", "ref_normalised", "occurrence", unique=True,
              postgresql_where=text("kind = 'PAYMENT'")),
        Index("uq_payments_reverses", "reverses_payment_id", unique=True, postgresql_where=text("kind = 'REVERSAL'")),
        Index("ix_payments_lab", "lab_member_id"),
    )


class BillingReminder(Base):
    """P7-17: at most one reminder of each kind per invoice."""
    __tablename__ = "billing_reminders"
    __mapper_args__: ClassVar[dict] = _EAGER

    id: Mapped[uuid.UUID] = _id()
    statement_id: Mapped[uuid.UUID] = _fk("statements")
    kind: Mapped[ReminderKind] = _enum(ReminderKind, "billing_reminder_kind")
    outcome: Mapped[ReminderOutcome] = _enum(ReminderOutcome, "billing_reminder_outcome")
    message_id: Mapped[uuid.UUID | None] = _fk("outgoing_messages", nullable=True)
    created_at: Mapped[datetime] = _clock()

    __table_args__ = (
        UniqueConstraint("statement_id", "kind", name="uq_billing_reminders_kind"),
        CheckConstraint("(outcome = 'QUEUED') = (message_id IS NOT NULL)", name="ck_billing_reminders_message"),
    )


class TdsAwaited(Base):
    """Review round 2 (spec M-5): "TDS deducted, certificate awaited" — the operator's record that a lab deducted TDS
    (``amount_paise``) for a financial quarter. That amount stops ageing until the quarter's TDS return is due plus
    BILLING_TDS_CERTIFICATE_GRACE_DAYS; a TDS_DEDUCTED payment (the certificate) settles it. Append-only."""
    __tablename__ = "tds_awaited"
    __mapper_args__: ClassVar[dict] = _EAGER

    id: Mapped[uuid.UUID] = _id()
    lab_member_id: Mapped[uuid.UUID] = _lab_fk()
    amount_paise: Mapped[int] = _paise()
    financial_year: Mapped[str] = mapped_column(String(7), nullable=False)
    quarter: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    recorded_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String(128), nullable=False)
    recorded_at: Mapped[datetime] = _clock()
    #: Review round 3 (N-3): a CANCEL ROW names the hold it cancels (same lab, amount, year and quarter; once per hold —
    #: the table stays append-only).
    cancels_id: Mapped[uuid.UUID | None] = _fk("tds_awaited", nullable=True)

    __table_args__ = (
        CheckConstraint("amount_paise > 0", name="ck_tds_awaited_amount"),
        CheckConstraint("quarter BETWEEN 1 AND 4", name="ck_tds_awaited_quarter"),
        CheckConstraint("financial_year ~ '^[0-9]{4}-[0-9]{2}$'", name="ck_tds_awaited_fy"),
        Index("ix_tds_awaited_lab", "lab_member_id", "recorded_at"),
        Index("uq_tds_awaited_cancels", "cancels_id", unique=True, postgresql_where=text("cancels_id IS NOT NULL")),
    )


class BillingIssueMark(Base):
    """Review round 2 (L-5): written ONLY by ``billing_mark_issue`` (SECURITY DEFINER, owner role) — the service role has
    no privilege on this table; the statements trigger requires the mark of its own transaction."""
    __tablename__ = "billing_issue_marks"

    xact: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    lab_member_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    billing_month: Mapped[date] = mapped_column(Date, primary_key=True)
    marked_at: Mapped[datetime] = _clock()


class BillingCreditMark(Base):
    """Review round 3 (N-5): written ONLY by ``billing_mark_waiver`` (SECURITY DEFINER, owner role), which also writes
    the waiver's audit row — the credit-note trigger requires the mark of its own transaction for that note, lab,
    invoice and total. The service role has no privilege on this table."""
    __tablename__ = "billing_credit_marks"

    xact: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    credit_note_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    lab_member_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    against_statement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    total_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    marked_at: Mapped[datetime] = _clock()


class BillingIssuePolicy(Base):
    """Review round 2 (L-5): owner-only. A row with ``future_months_allowed`` lets a TEST database issue statements for
    months after the current India month (the database clock cannot move); production has no row."""
    __tablename__ = "billing_issue_policy"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    future_months_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))


#: Every billing table (migration 0052, the neutrality related-rows test and the privilege allow-list use it).
BILLING_TABLES: tuple[str, ...] = ("billing_price_lists", "lab_billing_accounts", "lab_plan_assignments",
                                   "usage_events", "statements", "statement_lines", "credit_notes", "statement_usage",
                                   "document_counters", "payments", "billing_reminders")
