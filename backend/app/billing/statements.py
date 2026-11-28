"""Monthly statements, GST invoices, credit notes and waivers (plan 07, P7-10..P7-14, P7-24, P7-26, P7-27).

★ ONE STATEMENT per lab per India month, even at ₹0, issued in month order from the lab's first billing month and
  only after the month has ended in India (``allow_open_month`` only in local/test — safe because late usage rows roll
  forward). Each lab-month is ONE transaction under BILLING_LOCK: sweep → reconcile (against
  ``results.service.completed_orders``) → draft → refuse or insert → number → audit.
★ THE DRAFT IS PURE (``build_draft``): units from the price list and the plan; a trial month is all ₹0; a completion
  reversed in the same month nets out (the NOT_BILLABLE line); a reversal of a completion billed earlier at U > 0 is a
  credit note against that invoice, with that invoice's tax treatment.
★ Documents are append-only and snapshot everything they were computed from (plan, price-list version, supplier and
  recipient, SAC, rates). Numbers come from a counter row locked FOR UPDATE in the same transaction (gapless).
★ No names, GSTINs or addresses in audit details: ids, the month, the kind and paise.
★ Review round 1: only an APPROVED lab is issued anything (K-8, LAB_NOT_APPROVED); the lab's GSTIN must still belong to
  its address state (security M-5, GSTIN_STATE_MISMATCH); the sweep and the reconciliation run again (at most
  RECONCILE_ATTEMPTS times) when they disagree, so a completion committed between the two never fails a statement
  (data M-4); a month before the earliest price list is priced at the earliest one (data M-6); a per-order fee that is
  no longer allowed can be re-priced at ₹0 for a lab by the operator, audited (data M-6); a tax-inclusive amount
  (waivers, capped credit notes) keeps CGST = SGST on the same taxable value and caps the TAXABLE value, so its total
  may be a paisa or two under the amount asked (data M-1, accountant Q-A11).
★ Review round 2: a statement is inserted only after ``billing_mark_issue`` (the database's issue mark: exclusive
  billing lock + the month rules, L-5); numbers come from their own kind's counter (L-4); a credit note that closes what
  is owed carries the ≤ 2 paise equal heads cannot reach on a ROUND-OFF line, and a remainder under
  BILLING_MIN_CREDIT_NOTE_PAISE is folded into it — no credit note under that on its own (L-3, data M-7); a waiver may
  name any invoice of the lab with money on it, capped by what that invoice still carries AND what the lab owes in all
  (spec M-4, L-7), and refused as INVOICE_PAID only when the lab owes nothing.
★ Review round 3 (N-5): the database checks at commit that an invoice's lines add up to its taxable value and each tax
  head is its rate on it; a WAIVER credit note needs ``billing_mark_waiver`` (which writes its audit row) and a usage
  reversal note a statement of the same transaction. A lab whose billing starts after the month asked for is reported
  as skipped (security M-1).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy import BigInteger, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import actor_handle, record_for
from app.billing import gst
from app.billing.models import (
    CounterKind,
    CreditNote,
    CreditNoteKind,
    DocumentCounter,
    DocumentKind,
    LabBillingAccount,
    LabPlan,
    LineItem,
    PriceList,
    Statement,
    StatementLine,
    StatementUsage,
    UsageEvent,
    UsageType,
    WaiverReason,
)
from app.billing.money import (
    financial_year,
    format_month,
    fy_short,
    month_label,
    next_month,
    round_half_up_div,
)
from app.billing.plans import PlanInMonth, ensure_account, india_today, plan_in_month, take_billing_lock
from app.config import get_settings
from app.errors import ApiError
from app.india import IndianState
from app.members.models import Member


@dataclass(frozen=True)
class Party:
    name: str | None
    gstin: str | None
    state: IndianState | None
    address: str | None


@dataclass(frozen=True)
class DraftLine:
    item: LineItem
    description: str
    quantity: int
    unit_paise: int

    @property
    def amount_paise(self) -> int:
        return self.quantity * self.unit_paise


@dataclass(frozen=True)
class Draft:
    lines: list[DraftLine]
    taxable_paise: int
    tax: gst.TaxSplit
    total_paise: int
    kind: DocumentKind
    plan: PlanInMonth
    charged_usage: dict[uuid.UUID, int]
    credits: dict[uuid.UUID, list[tuple[uuid.UUID, int]]]


class DraftError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


_PLAN_NAME = {LabPlan.FREE: "Free", LabPlan.STANDARD: "Standard", LabPlan.API: "API"}
DESCRIPTIONS = {
    LineItem.ORDER_COMPLETED: "Completed orders",
    LineItem.ORDER_COMPLETED_NOT_BILLABLE: "Completed, then ended without a result (not billed)",
    LineItem.REPORT_PUBLISHED_TO_ABHA: "Reports added to patients' ABHA records (not billed)",
    LineItem.API_ORDER_RECEIVED: "Orders received from connected software (not billed)",
}


def plan_description(plan: PlanInMonth, month: date) -> str:
    return f"{_PLAN_NAME[plan.plan]} plan — {month_label(month)}" + (" (free trial)" if plan.trial else "")


def build_draft(*, month: date, plan: PlanInMonth, prices: PriceList, usage: list[UsageEvent],
                original_units: dict[uuid.UUID, tuple[uuid.UUID, int]], supplier: Party, recipient: Party,
                per_order_fee_allowed: bool) -> Draft:
    """PURE: the statement for one lab and month from its plan, the price list and the month's ledger rows.
    ``original_units`` maps the ORIGINAL usage id of each reversal in ``usage`` whose original was billed on an earlier
    statement to (that statement's id, the unit it was billed at)."""
    def unit(value: int) -> int:
        return 0 if plan.trial else value

    plan_unit = unit({LabPlan.FREE: 0, LabPlan.STANDARD: prices.standard_monthly_paise,
                      LabPlan.API: prices.api_monthly_paise}[plan.plan])
    order_unit = unit(prices.order_completed_paise if prices.per_order_fee_enabled and per_order_fee_allowed else 0)
    abha_unit, api_unit = unit(prices.abha_report_paise), unit(prices.api_order_paise)

    by_type: dict[UsageType, list[UsageEvent]] = {t: [] for t in UsageType}
    for row in usage:
        by_type[UsageType(row.usage_type)].append(row)
    reversed_here = {r.reverses_id for r in by_type[UsageType.ORDER_COMPLETED_REVERSED]}
    month_ids = {r.id for r in usage}
    billed = [r for r in by_type[UsageType.ORDER_COMPLETED] if r.id not in reversed_here]
    netted = [r for r in by_type[UsageType.ORDER_COMPLETED] if r.id in reversed_here]

    charged: dict[uuid.UUID, int] = {}
    credits: dict[uuid.UUID, list[tuple[uuid.UUID, int]]] = {}
    for r in billed:
        charged[r.id] = order_unit
    for r in netted:
        charged[r.id] = 0
    for r in by_type[UsageType.ORDER_COMPLETED_REVERSED]:
        earlier = original_units.get(r.reverses_id) if r.reverses_id not in month_ids else None
        if earlier is not None and earlier[1] > 0:
            credits.setdefault(earlier[0], []).append((r.id, earlier[1]))
        else:
            charged[r.id] = 0     # netted in this month, or its original was billed at ₹0
    for r in by_type[UsageType.REPORT_PUBLISHED_TO_ABHA]:
        charged[r.id] = abha_unit
    for r in by_type[UsageType.API_ORDER_RECEIVED]:
        charged[r.id] = api_unit

    lines = [DraftLine(LineItem.PLAN_MONTHLY, plan_description(plan, month), 1, plan_unit),
             DraftLine(LineItem.ORDER_COMPLETED, DESCRIPTIONS[LineItem.ORDER_COMPLETED], len(billed), order_unit),
             DraftLine(LineItem.ORDER_COMPLETED_NOT_BILLABLE, DESCRIPTIONS[LineItem.ORDER_COMPLETED_NOT_BILLABLE],
                       len(netted), 0),
             DraftLine(LineItem.REPORT_PUBLISHED_TO_ABHA, DESCRIPTIONS[LineItem.REPORT_PUBLISHED_TO_ABHA],
                       len(by_type[UsageType.REPORT_PUBLISHED_TO_ABHA]), abha_unit),
             DraftLine(LineItem.API_ORDER_RECEIVED, DESCRIPTIONS[LineItem.API_ORDER_RECEIVED],
                       len(by_type[UsageType.API_ORDER_RECEIVED]), api_unit)]
    taxable = sum(line.amount_paise for line in lines)
    tax = gst.NO_TAX
    if taxable > 0 and supplier.gstin:
        if recipient.state is None and not recipient.gstin:
            raise DraftError("RECIPIENT_STATE_MISSING")
        tax = gst.split_tax(taxable, rate_bp=prices.gst_rate_bp, supplier_gstin=supplier.gstin,
                            supplier_state=supplier.state, recipient_gstin=recipient.gstin,
                            recipient_state=recipient.state or gst.gstin_state(recipient.gstin))
    total = taxable + tax.tax_paise
    kind = DocumentKind.STATEMENT if total == 0 else (DocumentKind.TAX_INVOICE if supplier.gstin
                                                       else DocumentKind.INVOICE)
    return Draft(lines, taxable, tax, total, kind, plan, charged, credits)


def credit_tax(taxable_paise: int, against: Statement) -> gst.TaxSplit:
    """A credit note repeats its invoice's tax treatment (P7-13): the same heads at the same rates."""
    from app.billing.money import tax_paise
    place = IndianState(against.place_of_supply) if against.place_of_supply else None
    if against.cgst_rate_bp or against.sgst_rate_bp:
        return gst.TaxSplit(place, against.cgst_rate_bp, tax_paise(taxable_paise, against.cgst_rate_bp),
                            against.sgst_rate_bp, tax_paise(taxable_paise, against.sgst_rate_bp), 0, 0)
    if against.igst_rate_bp:
        return gst.TaxSplit(place, 0, 0, 0, 0, against.igst_rate_bp, tax_paise(taxable_paise, against.igst_rate_bp))
    return gst.TaxSplit(place, 0, 0, 0, 0, 0, 0)


def split_amount(amount_paise: int, against: Statement) -> tuple[int, gst.TaxSplit]:
    """A tax-inclusive amount (a waiver, a capped credit note) as taxable + tax heads with the invoice's treatment.
    IGST: the parts sum to the amount exactly. CGST + SGST (review round 1, data M-1): each head is computed on the SAME
    taxable value (so they are equal), and the taxable value is the LARGEST whose total fits in the amount — the total is
    the sum of the parts and may be a paisa or two less than the amount."""
    from app.billing.money import tax_paise
    rate = against.cgst_rate_bp + against.sgst_rate_bp + against.igst_rate_bp
    place = IndianState(against.place_of_supply) if against.place_of_supply else None
    if rate == 0:
        return amount_paise, gst.TaxSplit(place, 0, 0, 0, 0, 0, 0)
    if against.igst_rate_bp:
        taxable = round_half_up_div(amount_paise * 10_000, 10_000 + rate)
        return taxable, gst.TaxSplit(place, 0, 0, 0, 0, against.igst_rate_bp, amount_paise - taxable)

    def total(t: int) -> int:
        return t + tax_paise(t, against.cgst_rate_bp) + tax_paise(t, against.sgst_rate_bp)
    taxable = amount_paise * 10_000 // (10_000 + rate)
    while total(taxable + 1) <= amount_paise:
        taxable += 1
    while taxable > 0 and total(taxable) > amount_paise:
        taxable -= 1
    return taxable, gst.TaxSplit(place, against.cgst_rate_bp, tax_paise(taxable, against.cgst_rate_bp),
                                 against.sgst_rate_bp, tax_paise(taxable, against.sgst_rate_bp), 0, 0)


def credit_note_amounts(taxable: int, outstanding: int, against: Statement) -> tuple[int, gst.TaxSplit, int] | None:
    """A USAGE_REVERSAL credit note's parts (taxable, tax heads, round-off) for ``taxable`` credited against an invoice
    that still carries ``outstanding`` — or None: no note (nothing left, or a note under BILLING_MIN_CREDIT_NOTE_PAISE
    that closes nothing). Capped at ``outstanding`` (closing it exactly, the ≤ 2 paise on the round-off line, L-3); a
    remainder under the minimum is folded into the round-off (data M-7), so no paise-sized note ever follows."""
    minimum = get_settings().BILLING_MIN_CREDIT_NOTE_PAISE
    if outstanding <= 0:
        return None
    tax = credit_tax(taxable, against)
    total = taxable + tax.tax_paise
    if total >= outstanding:
        if total > outstanding:
            taxable, tax = split_amount(outstanding, against)
        return taxable, tax, outstanding - taxable - tax.tax_paise
    if outstanding - total < minimum:
        return taxable, tax, outstanding - total
    if total < minimum:
        return None
    return taxable, tax, 0


# =========================================================================== numbering


async def next_document_no(db: AsyncSession, series: str, fy: str, kind: str) -> str:
    """The next gapless number of ``series`` (of ``kind``: INVOICE / CREDIT_NOTE) in financial year ``fy`` (the counter
    row is locked until commit). The document taking it must be inserted in this transaction (L-4, deferred check)."""
    await db.execute(insert(DocumentCounter).values(series=series, financial_year=fy, next_no=1, kind=kind)
                     .on_conflict_do_nothing())
    counter = (await db.execute(select(DocumentCounter).where(DocumentCounter.series == series,
                                                              DocumentCounter.financial_year == fy)
                                .with_for_update().execution_options(populate_existing=True))).scalar_one()
    number = counter.next_no
    counter.next_no = number + 1
    await db.flush()
    text = f"{series}/{fy_short(fy)}/{number:05d}"
    if len(text) > 16:
        raise RuntimeError("document number longer than 16 characters")
    return text


# =========================================================================== parties


def supplier_party() -> Party:
    s = get_settings()
    return Party(s.NETWORK_LEGAL_NAME, s.NETWORK_GSTIN, IndianState(s.NETWORK_STATE) if s.NETWORK_STATE else None,
                 s.NETWORK_ADDRESS)


def _address(member: Member) -> str | None:
    parts = [p for p in (member.address_line1, member.address_line2, member.city, member.district) if p]
    text = ", ".join(parts)
    if member.pincode:
        text = f"{text} {member.pincode}".strip()
    return text[:600] or None


async def recipient_party(db: AsyncSession, lab_id: uuid.UUID) -> Party:
    member = await db.get(Member, lab_id)
    account = await db.get(LabBillingAccount, lab_id)
    state = IndianState(member.state) if member.state in IndianState.__members__ else None
    return Party(member.legal_name, account.gstin if account else None, state, _address(member))


# =========================================================================== issuing


@dataclass
class IssueResult:
    lab_id: uuid.UUID
    month: date
    statement_id: uuid.UUID | None = None
    already_issued: bool = False
    error: str | None = None
    credit_note_ids: list[uuid.UUID] = field(default_factory=list)
    skipped: str | None = None


async def _last_billed(db: AsyncSession, lab_id: uuid.UUID) -> date | None:
    return (await db.execute(select(func.max(Statement.billing_month)).where(Statement.lab_member_id == lab_id))
            ).scalar_one()


async def _statement_for(db: AsyncSession, lab_id: uuid.UUID, month: date) -> Statement | None:
    return (await db.execute(select(Statement).where(Statement.lab_member_id == lab_id,
                                                     Statement.billing_month == month))).scalar_one_or_none()


async def _original_units(db: AsyncSession, usage: list[UsageEvent]) -> dict[uuid.UUID, tuple[uuid.UUID, int]]:
    originals = [r.reverses_id for r in usage if r.usage_type == UsageType.ORDER_COMPLETED_REVERSED]
    if not originals:
        return {}
    rows = await db.execute(select(StatementUsage.usage_event_id, StatementUsage.statement_id,
                                   StatementUsage.unit_paise).where(StatementUsage.usage_event_id.in_(originals)))
    return {r.usage_event_id: (r.statement_id, r.unit_paise) for r in rows}


async def credited_total(db: AsyncSession, statement_id: uuid.UUID) -> int:
    return (await db.execute(select(func.coalesce(func.sum(CreditNote.total_paise), 0).cast(BigInteger))
                             .where(CreditNote.against_statement_id == statement_id))).scalar_one()


def _tax_values(tax: gst.TaxSplit) -> dict[str, Any]:
    return {"cgst_rate_bp": tax.cgst_rate_bp, "cgst_paise": tax.cgst_paise, "sgst_rate_bp": tax.sgst_rate_bp,
            "sgst_paise": tax.sgst_paise, "igst_rate_bp": tax.igst_rate_bp, "igst_paise": tax.igst_paise}


#: Data M-4: the sweep and the reconciliation are repeated (each under the same billing lock) while they disagree — a
#: completion or a cancellation committed between them is picked up by the next sweep; a real mismatch stays.
RECONCILE_ATTEMPTS = 3


async def _swept_and_reconciled(db: AsyncSession, lab_id: uuid.UUID):
    from app.billing import usage as ledger
    for _ in range(RECONCILE_ATTEMPTS):
        await ledger.sweep_lab_fully(db, lab_id)
        check = await ledger.reconcile(db, lab_id)
        if check.issuable:
            break
    return check


async def _issue_one(db: AsyncSession, lab_id: uuid.UUID, month: date, who: Any, *,
                     order_fee_zero: bool = False) -> IssueResult:
    """One lab-month in the caller's transaction (it commits). Raises DraftError for a refusal of this lab.
    ``order_fee_zero`` (operator, data M-6): a month whose price list enables the per-order fee while the deployment
    no longer allows it is issued with that fee at ₹0 (audited) instead of refused."""
    from app.billing import prices as price_lists
    from app.billing import usage as ledger
    result = IssueResult(lab_id, month)
    await take_billing_lock(db)
    existing = await _statement_for(db, lab_id, month)
    if existing is not None:
        result.statement_id, result.already_issued = existing.id, True
        return result
    try:
        account = await ensure_account(db, lab_id)
    except ApiError as refused:
        if refused.code == "LAB_NOT_APPROVED":
            raise DraftError("LAB_NOT_APPROVED") from None
        raise
    last = await _last_billed(db, lab_id)
    expected = next_month(last) if last is not None else account.billing_start_month
    if month != expected:
        raise DraftError("MONTH_OUT_OF_ORDER")
    check = await _swept_and_reconciled(db, lab_id)
    if not check.issuable:
        raise _Reconciliation(check)
    settings = get_settings()
    in_force = await price_lists.price_list_for_billing(db, month)
    if in_force is None:
        raise DraftError("PRICE_LIST_MISSING")
    fee_zeroed = False
    if in_force.per_order_fee_enabled and not settings.BILLING_PER_ORDER_FEE_ALLOWED:
        if not order_fee_zero:
            raise DraftError("PER_ORDER_FEE_NOT_ALLOWED")
        fee_zeroed = True
    rows = await ledger.usage_rows_of_month(db, lab_id, month)
    supplier, recipient = supplier_party(), await recipient_party(db, lab_id)
    if recipient.gstin and recipient.state is not None and gst.gstin_state(recipient.gstin) != recipient.state:
        raise DraftError("GSTIN_STATE_MISMATCH")
    draft = build_draft(month=month, plan=await plan_in_month(db, lab_id, month), prices=in_force, usage=rows,
                        original_units=await _original_units(db, rows), supplier=supplier, recipient=recipient,
                        per_order_fee_allowed=settings.BILLING_PER_ORDER_FEE_ALLOWED)
    if draft.total_paise > 0 and not (supplier.name and supplier.state and supplier.address):
        raise DraftError("SUPPLIER_DETAILS_MISSING")
    today = await india_today(db)
    fy = financial_year(today)
    money_due = draft.kind != DocumentKind.STATEMENT
    # L-5: the database's issue mark — this transaction holds the exclusive billing lock and the month is the lab's next
    # unbilled one (never after the current India month, never before its start); the statement insert requires it.
    await db.execute(text("SELECT billing_mark_issue(:lab, :month)"), {"lab": lab_id, "month": month})
    statement = Statement(
        lab_member_id=lab_id, billing_month=month, kind=draft.kind,
        invoice_no=await next_document_no(db, settings.BILLING_INVOICE_PREFIX, fy, CounterKind.INVOICE)
        if money_due else None,
        financial_year=fy, issued_on=today,
        due_on=today + timedelta(days=settings.BILLING_PAYMENT_TERMS_DAYS) if money_due else None,
        plan=draft.plan.plan, trial=draft.plan.trial, price_list_version=in_force.version,
        supplier_name=supplier.name, supplier_gstin=supplier.gstin,
        supplier_state=supplier.state.value if supplier.state else None, supplier_address=supplier.address,
        recipient_name=recipient.name, recipient_gstin=recipient.gstin,
        recipient_state=recipient.state.value if recipient.state else None, recipient_address=recipient.address,
        place_of_supply=draft.tax.place_of_supply.value if draft.tax.place_of_supply else None,
        sac_code=in_force.sac_code, taxable_paise=draft.taxable_paise, total_paise=draft.total_paise,
        issued_by_actor_type=who.actor_type, issued_by=actor_handle(who), **_tax_values(draft.tax))
    db.add(statement)
    await db.flush()
    for n, line in enumerate(draft.lines, start=1):
        db.add(StatementLine(statement_id=statement.id, line_no=n, item=line.item, description=line.description,
                             quantity=line.quantity, unit_paise=line.unit_paise, amount_paise=line.amount_paise))
    for usage_id, unit_paise in draft.charged_usage.items():
        db.add(StatementUsage(usage_event_id=usage_id, statement_id=statement.id, unit_paise=unit_paise))
    await db.flush()
    for against_id, credited in sorted(draft.credits.items()):
        note = await _usage_credit_note(db, statement, against_id, credited, today, fy, who)
        if note is not None:
            result.credit_note_ids.append(note.id)
    await record_for(db, who, action="billing.statement_issued", subject_type="statement", subject_id=statement.id,
                     member_id=lab_id, detail={"statement_id": statement.id, "lab_id": lab_id,
                                               "billing_month": format_month(month), "document_kind": draft.kind.value,
                                               "total_paise": draft.total_paise,
                                               "credit_notes": len(result.credit_note_ids)})
    if fee_zeroed:
        await record_for(db, who, action="billing.order_fee_zeroed", subject_type="statement",
                         subject_id=statement.id, member_id=lab_id,
                         detail={"lab_id": lab_id, "billing_month": format_month(month), "statement_id": statement.id})
    result.statement_id = statement.id
    return result


class _Reconciliation(Exception):
    def __init__(self, check) -> None:
        super().__init__("RECONCILIATION_FAILED")
        self.check = check


async def _usage_credit_note(db: AsyncSession, statement: Statement, against_id: uuid.UUID,
                             credited: list[tuple[uuid.UUID, int]], today: date, fy: str, who: Any
                             ) -> CreditNote | None:
    """One USAGE_REVERSAL credit note against an earlier invoice for the reversals credited on this statement. Never
    more than the invoice still carries (earlier credit notes and waivers count first): capped, or none at all."""
    against = await db.get(Statement, against_id)
    outstanding = against.total_paise - await credited_total(db, against_id)
    asked = sum(unit for _usage_id, unit in credited)
    parts = credit_note_amounts(asked, outstanding, against)
    if parts is None:
        for usage_id, _unit in credited:
            db.add(StatementUsage(usage_event_id=usage_id, statement_id=statement.id, unit_paise=0))
        await db.flush()
        return None
    taxable, tax, round_off = parts
    total = taxable + tax.tax_paise + round_off
    units = _shares(credited, taxable) if taxable != asked else {usage_id: unit for usage_id, unit in credited}
    note = CreditNote(credit_note_no=await next_document_no(db, get_settings().BILLING_CREDIT_NOTE_PREFIX, fy,
                                                            CounterKind.CREDIT_NOTE),
                      financial_year=fy, lab_member_id=statement.lab_member_id, kind=CreditNoteKind.USAGE_REVERSAL,
                      against_statement_id=against_id, issued_with_statement_id=statement.id,
                      place_of_supply=against.place_of_supply, taxable_paise=taxable, round_off_paise=round_off,
                      total_paise=total,
                      issued_on=today, issued_by_actor_type=who.actor_type, issued_by=actor_handle(who),
                      **_tax_values(tax))
    db.add(note)
    await db.flush()
    for usage_id, _unit in credited:
        share = units[usage_id]
        db.add(StatementUsage(usage_event_id=usage_id, statement_id=statement.id, unit_paise=-share,
                              credit_note_id=note.id if share > 0 else None))
    await db.flush()
    await record_for(db, who, action="billing.credit_note_issued", subject_type="credit_note", subject_id=note.id,
                     member_id=statement.lab_member_id,
                     detail={"credit_note_id": note.id, "against_statement_id": against_id,
                             "credit_note_kind": CreditNoteKind.USAGE_REVERSAL.value, "total_paise": total})
    return note


def _shares(credited: list[tuple[uuid.UUID, int]], taxable: int) -> dict[uuid.UUID, int]:
    """``taxable`` split over the credited rows in proportion to their units (largest remainder; integer paise)."""
    whole = sum(unit for _u, unit in credited)
    exact = [(usage_id, taxable * unit // whole, taxable * unit % whole) for usage_id, unit in credited]
    left = taxable - sum(share for _u, share, _r in exact)
    bonus = {usage_id for usage_id, _s, _r in sorted(exact, key=lambda e: (-e[2], str(e[0])))[:left]}
    return {usage_id: share + (1 if usage_id in bonus else 0) for usage_id, share, _r in exact}


async def _labs(db: AsyncSession, lab_id: uuid.UUID | None) -> list[uuid.UUID]:
    from app.members.models import VerificationStatus
    query = (select(LabBillingAccount.lab_member_id).join(Member, Member.id == LabBillingAccount.lab_member_id)
             .where(Member.verification_status == VerificationStatus.APPROVED)
             .order_by(LabBillingAccount.lab_member_id))
    if lab_id is not None:
        query = query.where(LabBillingAccount.lab_member_id == lab_id)
    return list((await db.execute(query)).scalars())


def _refuse(status: int, code: str, message: str) -> ApiError:
    return ApiError(status, code, message, "through")


async def issue_through(db_factory: Callable[[], AsyncSession], *, through: date, caller_or_actor: Any,
                        lab_id: uuid.UUID | None = None, allow_open_month: bool = False,
                        today: date | None = None, order_fee_zero: bool = False) -> list[IssueResult]:
    """Issue every unbilled month up to ``through`` for each lab with a billing account (or one lab), one transaction
    per lab-month, one at a time. ``today`` is for tests only: it replaces the database's India date in the three
    month checks below and nowhere else. ``order_fee_zero`` needs ``lab_id`` and a deployment where the per-order fee
    is switched off (data M-6)."""
    from app.billing import usage as ledger
    if allow_open_month and get_settings().ENVIRONMENT not in ("local", "test"):
        raise _refuse(422, "OPEN_MONTH_NOT_ALLOWED", "An open month can be issued only in local or test")
    if order_fee_zero and lab_id is None:
        raise ApiError(422, "LAB_REQUIRED", "Re-pricing the per-order fee at ₹0 is done for one lab at a time", "lab_id")
    if order_fee_zero and get_settings().BILLING_PER_ORDER_FEE_ALLOWED:
        raise ApiError(422, "ORDER_FEE_ZERO_NOT_ALLOWED",
                       "The per-order fee is allowed in this deployment; there is nothing to re-price (use a waiver)",
                       "order_fee_zero")
    async with db_factory() as db, db.begin():
        current = (today or await india_today(db)).replace(day=1)
        if through > current:
            raise _refuse(422, "MONTH_IN_THE_FUTURE", "That month has not started in India yet")
        if through == current and not allow_open_month:
            raise _refuse(422, "MONTH_NOT_ENDED", "Statements are issued after the month has ended in India")
        if lab_id is not None:
            await ensure_account(db, lab_id)
        await ledger.sweep_usage(db, lab_id=lab_id)            # accounts for newly approved labs, and the ledger
    async with db_factory() as db:
        labs = await _labs(db, lab_id)
    results: list[IssueResult] = []
    for lab in labs:
        async with db_factory() as db:
            account = await db.get(LabBillingAccount, lab)
            last = await _last_billed(db, lab)
        month = next_month(last) if last is not None else account.billing_start_month
        if month > through:
            async with db_factory() as db:
                existing = await _statement_for(db, lab, through)
            if existing is not None:
                results.append(IssueResult(lab, through, existing.id, already_issued=True))
            elif account.billing_start_month > through:
                # security M-1 (round 3): never skipped silently — its billing starts after the month asked for
                results.append(IssueResult(lab, account.billing_start_month, skipped="BILLING_STARTS_LATER"))
            continue
        while month <= through:
            outcome = await _issue_month(db_factory, lab, month, caller_or_actor, order_fee_zero=order_fee_zero)
            results.append(outcome)
            if outcome.error is not None:
                break
            month = next_month(month)
    return results


async def _issue_month(db_factory, lab: uuid.UUID, month: date, who: Any, *, order_fee_zero: bool = False
                       ) -> IssueResult:
    try:
        async with db_factory() as db, db.begin():
            return await _issue_one(db, lab, month, who, order_fee_zero=order_fee_zero)
    except _Reconciliation as failed:
        async with db_factory() as db, db.begin():
            await record_for(db, who, action="billing.reconciliation_failed", subject_type="member", subject_id=lab,
                             member_id=lab, detail={"lab_id": lab, "billing_month": format_month(month),
                                                    "missing": len(failed.check.missing),
                                                    "extra": len(failed.check.extra)})
        return IssueResult(lab, month, error="RECONCILIATION_FAILED")
    except DraftError as refused:
        return IssueResult(lab, month, error=refused.code)


# =========================================================================== waivers


async def waive(db: AsyncSession, statement_id: uuid.UUID, *, amount_paise: int, reason: WaiverReason,
                caller: Any) -> CreditNote:
    """P7-13: the operator takes back part of an invoice — a WAIVER credit note against the invoice NAMED (spec M-4: any
    invoice of the lab with money still on it, even one that payments filled first-in-first-out — a dispute about an
    older invoice is credited against THAT invoice; payment matching then re-runs). Capped by what the invoice still
    carries AND by what the lab owes in all (L-7: the network pays no refunds through the system); refused as
    INVOICE_PAID only when the lab owes nothing. A note that closes the cap carries the paise equal CGST/SGST cannot
    reach on its round-off line (L-3), and a remainder under BILLING_MIN_CREDIT_NOTE_PAISE is folded in (data M-7); a
    note under that minimum that closes nothing is refused (WAIVER_TOO_SMALL)."""
    from app.billing import dues
    await take_billing_lock(db)
    statement = await db.get(Statement, statement_id)
    if statement is None:
        raise ApiError(404, "STATEMENT_NOT_FOUND", "No statement with this id", "statement_id")
    if statement.kind == DocumentKind.STATEMENT:
        raise ApiError(422, "NOTHING_TO_WAIVE", "A ₹0 statement has nothing to waive", "amount_paise")
    outstanding = statement.total_paise - await credited_total(db, statement_id)
    owed = sum(left for _invoice, left in await dues.unpaid_by_invoice(db, statement.lab_member_id))
    if outstanding > 0 and owed <= 0:
        raise ApiError(422, "INVOICE_PAID", "This invoice is paid; the network makes no refunds through the system",
                       "statement_id")
    cap = min(outstanding, owed)
    if amount_paise <= 0 or amount_paise > cap:
        raise ApiError(422, "WAIVER_TOO_LARGE", "A waiver cannot exceed what is still unpaid on the invoice, nor what "
                       "the lab owes", "amount_paise")
    taxable, tax = split_amount(amount_paise, statement)
    total = taxable + tax.tax_paise
    round_off = 0
    if cap - total < get_settings().BILLING_MIN_CREDIT_NOTE_PAISE:
        round_off = cap - total                     # it closes what is owed: no paisa stays (L-3, data M-7)
    elif total < get_settings().BILLING_MIN_CREDIT_NOTE_PAISE:
        raise ApiError(422, "WAIVER_TOO_SMALL", "A credit note this small is not issued unless it settles the invoice",
                       "amount_paise")
    total += round_off
    if total <= 0:
        raise ApiError(422, "WAIVER_TOO_SMALL", "The amount is too small to carry its tax", "amount_paise")
    today = await india_today(db)
    fy = financial_year(today)
    note_id = uuid.uuid4()
    await _mark_waiver(db, note_id, statement, total, reason, caller)
    note = CreditNote(id=note_id,
                      credit_note_no=await next_document_no(db, get_settings().BILLING_CREDIT_NOTE_PREFIX, fy,
                                                            CounterKind.CREDIT_NOTE),
                      financial_year=fy, lab_member_id=statement.lab_member_id, kind=CreditNoteKind.WAIVER,
                      against_statement_id=statement.id, waiver_reason=reason,
                      place_of_supply=statement.place_of_supply, taxable_paise=taxable, round_off_paise=round_off,
                      total_paise=total, issued_on=today, issued_by_actor_type=caller.actor_type,
                      issued_by=actor_handle(caller), **_tax_values(tax))
    db.add(note)
    await db.flush()
    return note


async def _mark_waiver(db: AsyncSession, note_id: uuid.UUID, statement: Statement, total: int, reason: WaiverReason,
                       caller: Any) -> None:
    """Review round 3 (N-5): the waiver's audit row is written by the database's ``billing_mark_waiver`` (SECURITY
    DEFINER, owner role) together with the mark the credit-note trigger requires — a waiver credit note without its
    audit row cannot exist. The detail is checked here first, exactly as ``record_for`` would."""
    from app.payloads import validate_audit_detail
    from app.security.identifiers import assert_no_identifier
    validate_audit_detail("billing.waiver_issued", {"credit_note_id": note_id, "against_statement_id": statement.id,
                                                    "amount_paise": total, "reason": reason.value})
    assert_no_identifier(caller.actor_user_id, "actor_user_id")
    await db.execute(text("SELECT billing_mark_waiver(:n, :lab, :s, :t, :r, :k, :at, :au)"),
                     {"n": note_id, "lab": statement.lab_member_id, "s": statement.id, "t": total, "r": reason.value,
                      "k": caller.key_id, "at": caller.actor_type, "au": caller.actor_user_id})


# =========================================================================== views (operator and lab)


def summary_out(s: Statement):
    from app.billing.schemas import StatementSummaryOut, month_text
    return StatementSummaryOut(statement_id=s.id, lab_id=s.lab_member_id, billing_month=month_text(s.billing_month),
                               document_kind=s.kind, invoice_no=s.invoice_no, issued_on=s.issued_on, due_on=s.due_on,
                               total_paise=s.total_paise)


def credit_note_out(note: CreditNote):
    from app.billing.schemas import CreditNoteOut
    return CreditNoteOut(credit_note_id=note.id, credit_note_no=note.credit_note_no, credit_note_kind=note.kind,
                         against_statement_id=note.against_statement_id, taxable_paise=note.taxable_paise,
                         cgst_paise=note.cgst_paise, sgst_paise=note.sgst_paise, igst_paise=note.igst_paise,
                         round_off_paise=note.round_off_paise, total_paise=note.total_paise, issued_on=note.issued_on)


async def statement_out(db: AsyncSession, s: Statement):
    from app.billing.schemas import CreditNoteRefOut, PartyOut, StatementLineOut, StatementOut, month_text
    lines = (await db.execute(select(StatementLine).where(StatementLine.statement_id == s.id)
                              .order_by(StatementLine.line_no))).scalars()
    notes = (await db.execute(select(CreditNote).where(CreditNote.against_statement_id == s.id)
                              .order_by(CreditNote.issued_at, CreditNote.credit_note_no))).scalars()
    return StatementOut(
        statement_id=s.id, lab_id=s.lab_member_id, billing_month=month_text(s.billing_month), document_kind=s.kind,
        invoice_no=s.invoice_no, issued_on=s.issued_on, due_on=s.due_on, billing_plan=s.plan, trial=s.trial,
        lines=[StatementLineOut(item=line.item, description=line.description, quantity=line.quantity,
                                unit_paise=line.unit_paise, amount_paise=line.amount_paise) for line in lines],
        taxable_paise=s.taxable_paise, cgst_rate_bp=s.cgst_rate_bp, cgst_paise=s.cgst_paise,
        sgst_rate_bp=s.sgst_rate_bp, sgst_paise=s.sgst_paise, igst_rate_bp=s.igst_rate_bp, igst_paise=s.igst_paise,
        total_paise=s.total_paise,
        supplier=PartyOut(name=s.supplier_name, gstin=s.supplier_gstin, state=s.supplier_state,
                          address=s.supplier_address),
        recipient=PartyOut(name=s.recipient_name, gstin=s.recipient_gstin, state=s.recipient_state,
                           address=s.recipient_address),
        place_of_supply_state=s.place_of_supply,
        place_of_supply_code=gst.GST_STATE_CODE[IndianState(s.place_of_supply)] if s.place_of_supply else None,
        reverse_charge=False, sac_code=s.sac_code, price_list_version=s.price_list_version,
        credit_notes=[CreditNoteRefOut(credit_note_no=n.credit_note_no, credit_note_kind=n.kind,
                                       taxable_paise=n.taxable_paise, cgst_paise=n.cgst_paise, sgst_paise=n.sgst_paise,
                                       igst_paise=n.igst_paise, round_off_paise=n.round_off_paise,
                                       total_paise=n.total_paise, issued_on=n.issued_on)
                      for n in notes])


async def list_statements(db: AsyncSession, *, lab_id: uuid.UUID | None = None, month: date | None = None,
                          limit: int = 200) -> list[Statement]:
    query = select(Statement).order_by(Statement.billing_month.desc(), Statement.lab_member_id).limit(limit)
    if lab_id is not None:
        query = query.where(Statement.lab_member_id == lab_id)
    if month is not None:
        query = query.where(Statement.billing_month == month)
    return list((await db.execute(query)).scalars())
