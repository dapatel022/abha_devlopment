"""Read models shared by the operator's and the lab's billing routes (plan 07)."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import dues, plans, prices
from app.billing.gst import gstin_state
from app.billing.models import CreditNote, LabBillingAccount, LabPlan, Payment, PlanAssignment, PriceList
from app.billing.schemas import BillingSummaryOut, PaymentOut, month_text
from app.config import get_settings
from app.members.models import Member


def payment_out(p: Payment) -> PaymentOut:
    return PaymentOut(payment_id=p.id, lab_id=p.lab_member_id, payment_kind=p.kind, amount_paise=p.amount_paise,
                      method=p.method, reference=p.provider_ref, received_on=p.received_on,
                      reversal_reason=p.reversal_reason, reverses_payment_id=p.reverses_payment_id,
                      tds_financial_year=p.tds_financial_year, tds_quarter=p.tds_quarter)


def place_of_supply_state(member: Member, gstin: str | None) -> str | None:
    if gstin:
        return gstin_state(gstin).value
    return member.state


def _plan_price(prices: PriceList, plan: LabPlan, trial: bool) -> int:
    return 0 if trial else {LabPlan.FREE: 0, LabPlan.STANDARD: prices.standard_monthly_paise,
                            LabPlan.API: prices.api_monthly_paise}[plan]


async def credit_explanation(db: AsyncSession, lab_id: uuid.UUID, credit: int) -> str:
    """Review round 2 (spec M-7): where a credit balance came from — the newest credit notes that cover it, else the
    money received beyond the invoices."""
    notes, covered = [], 0
    for note in (await db.execute(select(CreditNote).where(CreditNote.lab_member_id == lab_id)
                                  .order_by(CreditNote.issued_at.desc(), CreditNote.credit_note_no.desc()))).scalars():
        if covered >= credit:
            break
        notes.append(note.credit_note_no)
        covered += note.total_paise
    if not notes:
        return "credit from payments received"
    return "credit from credit note " + ", ".join(notes) + ("" if covered >= credit else " and payments received")


async def billing_summary(db: AsyncSession, lab_id: uuid.UUID) -> BillingSummaryOut:
    month = await plans.current_month(db)
    plan = await plans.plan_in_month(db, lab_id, month)
    assignment = await plans.current_assignment(db, lab_id, month)
    in_force = await prices.price_list_for(db, month)
    owed = await dues.dues_for(db, lab_id)
    account = await db.get(LabBillingAccount, lab_id)
    member = await db.get(Member, lab_id)
    gstin = account.gstin if account else None
    plan_price = order_fee = None
    if in_force is not None:
        plan_price = _plan_price(in_force, plan.plan, plan.trial)
        fee_on = in_force.per_order_fee_enabled and get_settings().BILLING_PER_ORDER_FEE_ALLOWED and not plan.trial
        order_fee = in_force.order_completed_paise if fee_on else 0
    later = (await db.execute(select(PlanAssignment).where(PlanAssignment.lab_member_id == lab_id,
                                                           PlanAssignment.effective_from > month)
                              .order_by(PlanAssignment.effective_from, PlanAssignment.seq.desc()).limit(1))
             ).scalar_one_or_none()
    upcoming = (await db.execute(select(PriceList).where(PriceList.effective_from > month)
                                 .order_by(PriceList.effective_from, PriceList.version.desc()).limit(1))
                ).scalar_one_or_none()
    next_price = None
    if upcoming is not None:
        later_plan = await plans.plan_in_month(db, lab_id, upcoming.effective_from)
        next_price = _plan_price(upcoming, later_plan.plan, later_plan.trial)
    return BillingSummaryOut(
        billing_plan=plan.plan, trial_until=month_text(assignment.trial_until) if assignment else None,
        price_list_version=in_force.version if in_force else None, plan_monthly_paise=plan_price,
        order_fee_paise=order_fee, next_billing_plan=LabPlan(later.plan) if later else None,
        next_billing_plan_from=month_text(later.effective_from) if later else None, balance_paise=owed.balance_paise,
        billing_stage=owed.stage.value, oldest_unpaid_due_on=owed.oldest_unpaid_due_on, gstin=gstin,
        place_of_supply_state=place_of_supply_state(member, gstin),
        gst_rate_bp=in_force.gst_rate_bp if in_force else None,
        next_price_list_version=upcoming.version if upcoming else None,
        next_price_list_from=month_text(upcoming.effective_from) if upcoming else None,
        next_plan_monthly_paise=next_price,
        credit_explanation=(await credit_explanation(db, lab_id, -owed.balance_paise)
                            if owed.balance_paise < 0 else None),
        tds_held_paise=owed.tds_held_paise, tds_held_until=owed.tds_held_until)


def tds_hold_out(hold):
    from app.billing.schemas import TdsAwaitedOut
    return TdsAwaitedOut(tds_awaited_id=hold.id, lab_id=hold.lab_id, amount_paise=hold.amount_paise,
                         financial_year=hold.financial_year, quarter=hold.quarter, held_until=hold.held_until,
                         cancelled=hold.cancelled, cancel_id=hold.cancel_id, recorded_at=hold.recorded_at,
                         certified_paise=hold.certified_paise, tds_held_paise=hold.held_paise)
