"""Billing request and response models (plan 07).

★ Billing fields have DISTINCTIVE names (``BILLING_KEYS``, P7-21): ``billing_plan`` never ``plan``, ``document_kind``
  never ``kind``. A test walks the OpenAPI schema: none of these names appears in any schema outside
  ``/api/v1/lab/billing`` and ``/api/v1/admin/billing`` — so no money field can leak into an order, a result, a webhook
  or a patient page through a shared schema.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.billing.models import LabPlan

Month = Annotated[str, Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$", examples=["2026-11"])]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanAssignIn(_In):
    plan: LabPlan
    effective_from: Month
    trial_until: Month | None = None
    reason: Annotated[str, Field(min_length=1, max_length=200)]


class PlanAssignmentOut(BaseModel):
    assignment_id: uuid.UUID
    lab_id: uuid.UUID
    billing_plan: LabPlan
    effective_from: Month
    trial_until: Month | None
    assigned_at: datetime


class PriceListOut(BaseModel):
    price_list_version: int
    effective_from: Month
    standard_monthly_paise: int
    api_monthly_paise: int
    order_completed_paise: int
    abha_report_paise: int
    api_order_paise: int
    per_order_fee_enabled: bool
    gst_rate_bp: int
    sac_code: str
    loaded_at: datetime


class PriceListsOut(BaseModel):
    items: list[PriceListOut]


def month_text(month: date | None) -> str | None:
    return None if month is None else f"{month.year:04d}-{month.month:02d}"


# ---- statements (Task 5)
from app.billing.models import CreditNoteKind, DocumentKind, LineItem, WaiverReason  # noqa: E402


class IssueIn(_In):
    through: Month
    lab_id: uuid.UUID | None = None
    allow_open_month: bool = False
    #: Review round 1 (data M-6): issue this lab's months with the per-order fee at ₹0 when its price list enables the
    #: fee but the deployment no longer allows it (needs ``lab_id``; audited ``billing.order_fee_zeroed``).
    order_fee_zero: bool = False


class IssueResultOut(BaseModel):
    lab_id: uuid.UUID
    billing_month: Month
    statement_id: uuid.UUID | None
    already_issued: bool
    error: str | None
    credit_note_ids: list[uuid.UUID]
    #: Review round 3 (security M-1): a lab the run passed over, and why (BILLING_STARTS_LATER: its billing starts
    #: in ``billing_month``, after the month asked for) — never skipped silently.
    skipped: str | None = None


class IssueResultsOut(BaseModel):
    results: list[IssueResultOut]


class StatementLineOut(BaseModel):
    item: LineItem
    description: str
    quantity: int
    unit_paise: int
    amount_paise: int


class PartyOut(BaseModel):
    name: str | None
    gstin: str | None
    state: str | None
    address: str | None


class CreditNoteRefOut(BaseModel):
    """Review round 1 (spec M-1): with its tax heads — a GST-registered lab reverses its input tax credit from them."""
    credit_note_no: str
    credit_note_kind: CreditNoteKind
    taxable_paise: int
    cgst_paise: int
    sgst_paise: int
    igst_paise: int
    #: Review round 2 (L-3, data M-7): the round-off line (0–99 paise) of a note that closes what is owed.
    round_off_paise: int
    total_paise: int
    issued_on: date


class StatementSummaryOut(BaseModel):
    statement_id: uuid.UUID
    lab_id: uuid.UUID
    billing_month: Month
    document_kind: DocumentKind
    invoice_no: str | None
    issued_on: date
    due_on: date | None
    total_paise: int


class StatementsOut(BaseModel):
    items: list[StatementSummaryOut]


class StatementOut(BaseModel):
    statement_id: uuid.UUID
    lab_id: uuid.UUID
    billing_month: Month
    document_kind: DocumentKind
    invoice_no: str | None
    issued_on: date
    due_on: date | None
    billing_plan: LabPlan
    trial: bool
    lines: list[StatementLineOut]
    taxable_paise: int
    cgst_rate_bp: int
    cgst_paise: int
    sgst_rate_bp: int
    sgst_paise: int
    igst_rate_bp: int
    igst_paise: int
    total_paise: int
    supplier: PartyOut
    recipient: PartyOut
    place_of_supply_state: str | None
    #: Review round 1 (spec M-4, CGST Rule 46): the numeric GST state code of the place of supply ("29").
    place_of_supply_code: str | None
    #: Rule 46(o): tax is never payable on reverse charge on these invoices ("No").
    reverse_charge: bool
    sac_code: str
    price_list_version: int
    credit_notes: list[CreditNoteRefOut]


#: Review round 3 (security M-2): an amount typed by the operator is at most ₹100 crore (above it: 422) — and an amount
#: is never read as an identifier, whatever its digits look like.
InputPaise = Annotated[int, Field(gt=0, le=10**11)]


class WaiveIn(_In):
    amount_paise: InputPaise
    reason: WaiverReason


class CreditNoteOut(BaseModel):
    credit_note_id: uuid.UUID
    credit_note_no: str
    credit_note_kind: CreditNoteKind
    against_statement_id: uuid.UUID
    taxable_paise: int
    cgst_paise: int
    sgst_paise: int
    igst_paise: int
    round_off_paise: int
    total_paise: int
    issued_on: date


# ---- payments, dues and the summary (Task 6)
from app.billing.models import PaymentKind, PaymentMethod, PaymentReversalReason  # noqa: E402

Reference = Annotated[str, Field(pattern=r"^[A-Za-z0-9/_.-]{1,64}$")]
ManualMethod = Annotated[PaymentMethod, Field(description="BANK_TRANSFER, UPI or CHEQUE")]


FinancialYear = Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}$", examples=["2026-27"])]


class PaymentIn(_In):
    amount_paise: InputPaise
    method: ManualMethod
    reference: Reference
    received_on: date
    #: Review round 3 (data M-1): a TDS certificate (TDS_DEDUCTED) names the financial year and quarter it covers.
    tds_financial_year: FinancialYear | None = None
    tds_quarter: Annotated[int, Field(ge=1, le=4)] | None = None


class PaymentReverseIn(_In):
    reason: PaymentReversalReason


class PaymentOut(BaseModel):
    payment_id: uuid.UUID
    lab_id: uuid.UUID
    payment_kind: PaymentKind
    amount_paise: int
    method: PaymentMethod
    reference: str
    received_on: date
    #: Review round 1 (spec M-1): for a REVERSAL, why (a code, never free text) and which payment it reverses.
    reversal_reason: PaymentReversalReason | None = None
    reverses_payment_id: uuid.UUID | None = None
    tds_financial_year: str | None = None
    tds_quarter: int | None = None


class BillingSummaryOut(BaseModel):
    billing_plan: LabPlan
    trial_until: Month | None
    price_list_version: int | None
    #: Review round 1 (spec M-1): what the lab pays this month — its plan's monthly price and the per-order fee in force
    #: (0 while the fee is off) — and a plan change already scheduled for a later month.
    plan_monthly_paise: int | None
    order_fee_paise: int | None
    next_billing_plan: LabPlan | None
    next_billing_plan_from: Month | None
    balance_paise: int
    billing_stage: str
    oldest_unpaid_due_on: date | None
    gstin: str | None
    place_of_supply_state: str | None
    #: Review round 2 (spec M-7): prices are BEFORE GST (the rate is the price list's); a price list already loaded for
    #: a later month is shown with the lab's plan price under it; a credit balance (negative ``balance_paise``) says
    #: where it came from.
    prices_before_gst: bool = True
    gst_rate_bp: int | None
    next_price_list_version: int | None
    next_price_list_from: Month | None
    next_plan_monthly_paise: int | None
    credit_explanation: str | None
    #: Review round 3 (N-3, spec M-5): TDS awaiting its certificate — it does not age until ``tds_held_until``.
    tds_held_paise: int = 0
    tds_held_until: date | None = None


class TdsAwaitedIn(_In):
    """Review round 2 (spec M-5): TDS a lab deducted, its certificate (Form 16A) awaited."""
    amount_paise: InputPaise
    financial_year: FinancialYear
    quarter: Annotated[int, Field(ge=1, le=4)]


class TdsAwaitedOut(BaseModel):
    tds_awaited_id: uuid.UUID
    lab_id: uuid.UUID
    amount_paise: int
    financial_year: str
    quarter: int
    held_until: date
    #: Review round 3 (N-3): cancelled (by an audited cancel row), what its quarter's certificates settled, and what it
    #: still holds today.
    cancelled: bool = False
    cancel_id: uuid.UUID | None = None
    recorded_at: datetime | None = None
    certified_paise: int = 0
    tds_held_paise: int = 0


class TdsAwaitedListOut(BaseModel):
    items: list[TdsAwaitedOut]


class DuesItemOut(BaseModel):
    lab_id: uuid.UUID
    balance_paise: int
    billing_stage: str
    oldest_unpaid_statement_id: uuid.UUID | None
    oldest_unpaid_due_on: date | None
    #: Review round 3 (N-3): the TDS held and until when; why the stage is what it is (TDS_AWAITED, BELOW_MINIMUM).
    tds_held_paise: int = 0
    tds_held_until: date | None = None
    billing_stage_note: str | None = None


class DuesOut(BaseModel):
    items: list[DuesItemOut]


# ---- the lab's own view (Task 7)
from app.billing.models import UsageType  # noqa: E402


class UsageItemOut(BaseModel):
    usage_id: uuid.UUID
    usage_type: UsageType
    order_id: uuid.UUID
    occurred_at: datetime
    late: bool


class UsageOut(BaseModel):
    billing_month: Month
    usage_counts: dict[UsageType, int]
    items: list[UsageItemOut]
    total: int


class LabPaymentsOut(BaseModel):
    items: list[PaymentOut]


class BillingProfileIn(_In):
    gstin: Annotated[str, Field(max_length=15)] | None


class BillingProfileOut(BaseModel):
    gstin: str | None
    place_of_supply_state: str | None



# ---- DHIS (Task 8): counts only, never an ABHA digest
class DhisLabOut(BaseModel):
    lab_id: uuid.UUID
    hfr_id: str | None
    published: int
    counted: int
    eligible: bool
    amount_paise: int | None


class DhisOut(BaseModel):
    billing_month: Month
    scheme_active: bool
    note: str | None
    labs: list[DhisLabOut]
    network_counted: int
    network_facilities: int
    network_eligible: bool
    network_amount_paise: int | None
    #: Review round 1 (K-5): conditions the network itself must meet to be paid anything (Corrigendum 7) — owner-side
    #: facts, listed so nobody reads an amount as payable without them.
    network_conditions: list[str]
    #: Review round 2 (spec M-6): CATEGORY_2 for April–June 2026 unless the network was ABDM v3 compliant then (Corrigendum
    #: 7 ¶6(xiv)(a)); a month older than DHIS_CLAIM_WINDOW_MONTHS is past the claim window (¶5).
    rate_category: str
    past_claim_window: bool


#: P7-21: the distinctive names of billing response fields. No schema outside /api/v1/lab/billing and
#: /api/v1/admin/billing may contain any of them (tests/test_billing_neutrality.py walks the OpenAPI schema and the
#: stored payloads). A clash is fixed by renaming the BILLING field.
BILLING_KEYS: frozenset[str] = frozenset({
    "billing_plan", "billing_stage", "balance_paise", "usage_counts", "invoice_no", "credit_note_no", "credit_notes",
    "credit_note_kind", "gstin", "trial_until", "price_list_version", "taxable_paise", "cgst_paise", "sgst_paise",
    "igst_paise", "due_on", "document_kind", "payment_kind",
    # review round 1
    "plan_monthly_paise", "order_fee_paise", "next_billing_plan", "next_billing_plan_from", "reversal_reason",
    "reverses_payment_id", "place_of_supply_code", "reverse_charge", "network_conditions",
    # review round 2
    "round_off_paise", "prices_before_gst", "gst_rate_bp", "next_price_list_version", "next_price_list_from",
    "next_plan_monthly_paise", "credit_explanation", "tds_awaited_id", "held_until", "rate_category",
    "past_claim_window",
    # review round 3
    "tds_held_paise", "tds_held_until", "billing_stage_note", "tds_financial_year", "tds_quarter", "certified_paise"})
