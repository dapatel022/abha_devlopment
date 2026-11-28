"""Read models shared by the operator's and the lab's billing routes (plan 07)."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import dues, plans, prices
from app.billing.gst import gstin_state
from app.billing.models import LabBillingAccount, Payment
from app.billing.schemas import BillingSummaryOut, PaymentOut, month_text
from app.members.models import Member


def payment_out(p: Payment) -> PaymentOut:
    return PaymentOut(payment_id=p.id, lab_id=p.lab_member_id, payment_kind=p.kind, amount_paise=p.amount_paise,
                      method=p.method, reference=p.provider_ref, received_on=p.received_on)


def place_of_supply_state(member: Member, gstin: str | None) -> str | None:
    if gstin:
        return gstin_state(gstin).value
    return member.state


async def billing_summary(db: AsyncSession, lab_id: uuid.UUID) -> BillingSummaryOut:
    month = await plans.current_month(db)
    plan = await plans.plan_in_month(db, lab_id, month)
    assignment = await plans.current_assignment(db, lab_id, month)
    in_force = await prices.price_list_for(db, month)
    owed = await dues.dues_for(db, lab_id)
    account = await db.get(LabBillingAccount, lab_id)
    member = await db.get(Member, lab_id)
    gstin = account.gstin if account else None
    return BillingSummaryOut(
        billing_plan=plan.plan, trial_until=month_text(assignment.trial_until) if assignment else None,
        price_list_version=in_force.version if in_force else None, balance_paise=owed.balance_paise,
        billing_stage=owed.stage.value, oldest_unpaid_due_on=owed.oldest_unpaid_due_on, gstin=gstin,
        place_of_supply_state=place_of_supply_state(member, gstin))
