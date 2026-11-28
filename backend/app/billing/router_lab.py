"""The lab's own billing view (plan 07, P7-20): ``/api/v1/lab/billing/*``.

★ WHO: the lab's own API keys and LAB_ADMIN sessions. LAB_STAFF sessions get 403 ROLE_NOT_ALLOWED; members that are not
  labs get 403 LAB_ONLY; a PENDING lab gets 403 MEMBER_NOT_APPROVED; a SUSPENDED lab still reads (R-01).
★ SCOPE from the credential only: every query names ``caller.member_id``; another lab's statement is 404.
★ The GSTIN is the LAB_ADMIN's to set — signed in: a lab API key reads but may not change it (review round 1, security
  M-4, owner Q-4: a LIMS key on a shared server must not remove it); the operator may set it too
  (``PUT /api/v1/admin/billing/labs/{id}/profile``). Format + GSTN checksum, and its state must be the lab's address
  state (re-checked when a statement is issued). It applies to statements issued afterwards — issued statements keep
  their snapshot. The audit row says only whether a GSTIN is set, and which door made the change (its actor type).
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from app.audit.service import record_for
from app.auth.deps import Caller, MemberCaller
from app.billing import plans, statements, usage, views
from app.billing.gst import gstin_state, gstin_valid
from app.billing.models import LabBillingAccount, Payment, Statement
from app.billing.money import parse_month
from app.billing.schemas import (
    BillingProfileIn,
    BillingProfileOut,
    BillingSummaryOut,
    LabPaymentsOut,
    StatementOut,
    StatementsOut,
    UsageItemOut,
    UsageOut,
    month_text,
)
from app.db import DbSession
from app.errors import ApiError

router = APIRouter(prefix="/api/v1/lab/billing", tags=["lab billing"])


async def require_lab_admin(caller: MemberCaller) -> Caller:
    from app.orders.lab import require_lab
    require_lab(caller)
    if caller.user_id is not None and caller.user_role != "LAB_ADMIN":
        raise ApiError(403, "ROLE_NOT_ALLOWED", "Only the lab's admins see its billing", None)
    return caller


LabAdmin = Annotated[Caller, Depends(require_lab_admin)]


@router.get("/summary", response_model=BillingSummaryOut)
async def summary(caller: LabAdmin, db: DbSession):
    await plans.ensure_account(db, caller.member_id)
    return await views.billing_summary(db, caller.member_id)


@router.get("/usage", response_model=UsageOut)
async def usage_of_month(caller: LabAdmin, db: DbSession, month: str | None = Query(default=None, max_length=7),
                         limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0)):
    chosen = parse_month(month) if month is not None else await plans.current_month(db)
    counts, rows, total = await usage.usage_for(db, caller.member_id, chosen, limit=limit, offset=offset)
    return UsageOut(billing_month=month_text(chosen), usage_counts=counts, total=total,
                    items=[UsageItemOut(usage_id=r.id, usage_type=r.usage_type, order_id=r.order_id,
                                        occurred_at=r.occurred_at, late=r.late) for r in rows])


@router.get("/statements", response_model=StatementsOut)
async def own_statements(caller: LabAdmin, db: DbSession):
    found = await statements.list_statements(db, lab_id=caller.member_id)
    return StatementsOut(items=[statements.summary_out(s) for s in found])


@router.get("/statements/{statement_id}", response_model=StatementOut)
async def own_statement(statement_id: uuid.UUID, caller: LabAdmin, db: DbSession):
    found = (await db.execute(select(Statement).where(Statement.id == statement_id,
                                                      Statement.lab_member_id == caller.member_id))
             ).scalar_one_or_none()
    if found is None:
        raise ApiError(404, "STATEMENT_NOT_FOUND", "No statement with this id", "statement_id")
    return await statements.statement_out(db, found)


@router.get("/payments", response_model=LabPaymentsOut)
async def own_payments(caller: LabAdmin, db: DbSession):
    rows = (await db.execute(select(Payment).where(Payment.lab_member_id == caller.member_id)
                             .order_by(Payment.recorded_at.desc()).limit(500))).scalars()
    return LabPaymentsOut(items=[views.payment_out(p) for p in rows])


@router.put("/profile", response_model=BillingProfileOut)
async def set_profile(body: BillingProfileIn, caller: LabAdmin, db: DbSession):
    if caller.user_id is None:
        raise ApiError(403, "LAB_ADMIN_SESSION_REQUIRED",
                       "Only the lab's admin, signed in, changes its GSTIN; the lab's API key may read it", None)
    return await set_gstin(db, caller, caller.member_id, body.gstin)


async def set_gstin(db, caller, lab_id: uuid.UUID, gstin: str | None) -> BillingProfileOut:
    """The one write path of a lab's GSTIN (the lab's admin, or the operator)."""
    member = await plans.lab_member(db, lab_id)          # 404 LAB_NOT_FOUND for anything but a lab
    body = BillingProfileIn(gstin=gstin)
    if body.gstin is not None:
        if not gstin_valid(body.gstin):
            raise ApiError(422, "GSTIN_INVALID", "Not a valid GSTIN (shape, state code or check character)", "gstin")
        if not member.state:
            raise ApiError(409, "LAB_STATE_MISSING", "Add the lab's address state before its GSTIN", "gstin")
        if gstin_state(body.gstin).value != member.state:
            raise ApiError(422, "GSTIN_STATE_MISMATCH", "The GSTIN must be registered in the lab's address state",
                           "gstin")
    await plans.ensure_account(db, lab_id)
    account = (await db.execute(select(LabBillingAccount).where(LabBillingAccount.lab_member_id == lab_id)
                                .with_for_update().execution_options(populate_existing=True))).scalar_one()
    account.gstin = body.gstin
    await db.flush()
    await record_for(db, caller, action="billing.profile_changed", subject_type="lab_billing_account",
                     subject_id=lab_id, member_id=lab_id, detail={"gstin_set": body.gstin is not None})
    return BillingProfileOut(gstin=account.gstin, place_of_supply_state=views.place_of_supply_state(member,
                                                                                                    account.gstin))
