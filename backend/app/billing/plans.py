"""Plan assignments and the lab's billing account (plan 07, P7-5, P7-6, P7-7, P7-27).

★ Plans change by whole India months, no proration. The plan for month M is the assignment with the greatest
  ``effective_from ≤ M``; ties go to the highest ``seq`` (an identity column, never a timestamp — DONT-DO #54).
★ No feature is switched on or off by plan in release 1 (P7-7): plans are recorded, shown and billed only.
★ Billing starts in ``lab_billing_start(lab)`` (SQL, migrations 0054/0055): the India month of the lab's FIRST approval
  decision (the ``member.verification_decided`` APPROVE audit record); failing it, the month its account is created.
  Review round 2 (security M-1, NB-028): never ``verified_at`` — migration 0055 wrote a decision record for every
  approved lab that had none, and the service role may set ``verified_at`` only to the present.
★ Review round 1 (K-8): only a lab whose CURRENT status is APPROVED has an account — never ``verified_at`` alone
  (``decide_member`` sets it on a REJECT too). The database refuses an account for any other lab, and one that starts
  before ``lab_billing_start``.
★ Every change takes BILLING_LOCK FIRST, then checks (DONT-DO #61).
★ Review round 2 (data M-3): work on ONE lab's money (a payment, a reversal, a suspension, its reminders, TDS awaited)
  takes ``take_lab_billing_lock``: the billing lock SHARED, then that lab's own lock EXCLUSIVE. Two labs never wait for
  each other; anything that takes the billing lock exclusively (the sweep, issuing, waivers, plans, price lists) still
  excludes them all. Lock order everywhere: the billing lock, then a lab's lock, then any row.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import exists, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import actor_handle, record_for
from app.billing.models import BILLING_LOCK, LabBillingAccount, LabPlan, PlanAssignment, Statement
from app.billing.money import format_month
from app.errors import ApiError
from app.members.models import Member, MemberKind, VerificationStatus

__all__ = ["BILLING_LOCK", "PlanInMonth", "assign_plan", "current_month", "ensure_account", "india_today",
           "plan_in_month", "take_billing_lock", "take_lab_billing_lock"]


async def take_billing_lock(db: AsyncSession) -> None:
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": BILLING_LOCK})


async def take_lab_billing_lock(db: AsyncSession, lab_id: uuid.UUID) -> None:
    """The billing lock SHARED, then the lab's own lock (two-key advisory lock: BILLING_LOCK, a hash of the lab id)."""
    await db.execute(text("SELECT pg_advisory_xact_lock_shared(:k)"), {"k": BILLING_LOCK})
    await db.execute(text("SELECT pg_advisory_xact_lock(:k, hashtext(:lab))"), {"k": BILLING_LOCK, "lab": str(lab_id)})


async def india_today(db: AsyncSession) -> date:
    """Today in India by the DATABASE clock (DONT-DO #30)."""
    from app.orders.family import india_today as _today
    return await _today(db)


async def current_month(db: AsyncSession) -> date:
    return (await india_today(db)).replace(day=1)


@dataclass(frozen=True)
class PlanInMonth:
    plan: LabPlan
    trial: bool
    assignment_id: uuid.UUID | None


async def plan_in_month(db: AsyncSession, lab_id: uuid.UUID, month: date) -> PlanInMonth:
    row = (await db.execute(select(PlanAssignment).where(PlanAssignment.lab_member_id == lab_id,
                                                         PlanAssignment.effective_from <= month)
                            .order_by(PlanAssignment.effective_from.desc(), PlanAssignment.seq.desc()).limit(1))
           ).scalar_one_or_none()
    if row is None:
        return PlanInMonth(LabPlan.FREE, False, None)
    return PlanInMonth(LabPlan(row.plan), row.trial_until is not None and month <= row.trial_until, row.id)


async def current_assignment(db: AsyncSession, lab_id: uuid.UUID, month: date) -> PlanAssignment | None:
    found = await plan_in_month(db, lab_id, month)
    return None if found.assignment_id is None else await db.get(PlanAssignment, found.assignment_id)


def _lab_not_found() -> ApiError:
    return ApiError(404, "LAB_NOT_FOUND", "No lab with this id", "lab_id")


async def _lab(db: AsyncSession, lab_id: uuid.UUID) -> Member:
    member = await db.get(Member, lab_id)
    if member is None or member.kind != MemberKind.LAB:
        raise _lab_not_found()
    return member


lab_member = _lab


def _approved(member: Member) -> bool:
    return member.verification_status == VerificationStatus.APPROVED


def not_approved() -> ApiError:
    return ApiError(409, "LAB_NOT_APPROVED", "This lab is not approved; it has no billing account", "lab_id")


async def ensure_account(db: AsyncSession, lab_id: uuid.UUID) -> LabBillingAccount:
    member = await _lab(db, lab_id)
    if not _approved(member):
        raise not_approved()
    await db.execute(insert(LabBillingAccount).from_select(
        ["lab_member_id", "billing_start_month"],
        select(Member.id, func.lab_billing_start(Member.id)).where(Member.id == lab_id)).on_conflict_do_nothing())
    return (await db.execute(select(LabBillingAccount).where(LabBillingAccount.lab_member_id == lab_id)
                             .execution_options(populate_existing=True))).scalar_one()


async def month_billed(db: AsyncSession, lab_id: uuid.UUID, month: date) -> bool:
    """Is ``month`` (or a later month) already on a statement of this lab?"""
    return (await db.execute(select(exists().where(Statement.lab_member_id == lab_id,
                                                   Statement.billing_month >= month)))).scalar_one()


async def assign_plan(db: AsyncSession, lab_id: uuid.UUID, *, plan: LabPlan, effective_from: date,
                      trial_until: date | None, reason: str, caller: Any) -> PlanAssignment:
    from app.orders.service import refuse_identifiers_in_text
    await take_billing_lock(db)
    await _lab(db, lab_id)
    refuse_identifiers_in_text(reason, "reason")
    if effective_from < await current_month(db):
        raise ApiError(422, "MONTH_IN_THE_PAST", "A plan starts in the current India month or later",
                       "effective_from")
    if trial_until is not None and trial_until < effective_from:
        raise ApiError(422, "TRIAL_BEFORE_START", "A trial cannot end before the plan starts", "trial_until")
    if await month_billed(db, lab_id, effective_from):
        raise ApiError(409, "MONTH_ALREADY_BILLED",
                       "This lab already has a statement for that month or later; start the plan after it",
                       "effective_from")
    await ensure_account(db, lab_id)
    row = PlanAssignment(lab_member_id=lab_id, plan=plan, effective_from=effective_from, trial_until=trial_until,
                         reason=reason, assigned_by_actor_type=caller.actor_type, assigned_by=actor_handle(caller))
    db.add(row)
    await db.flush()
    detail = {"plan": plan.value, "effective_from": format_month(effective_from)}
    if trial_until is not None:
        detail["trial_until"] = format_month(trial_until)
    await record_for(db, caller, action="billing.plan_assigned", subject_type="lab_plan_assignment",
                     subject_id=row.id, member_id=lab_id, detail=detail)
    return row
