"""Operator billing routes (plan 07; not in the public API schema). Every route: ``OperatorCaller`` (X-Actor-Id
required). Literal routes before ``/{id}`` routes."""

from __future__ import annotations

import uuid

from fastapi import APIRouter

from app.auth.deps import OperatorCaller
from app.billing import plans, prices
from app.billing.money import parse_month
from app.billing.schemas import PlanAssignIn, PlanAssignmentOut, PriceListOut, PriceListsOut, month_text
from app.db import DbSession

router = APIRouter(prefix="/api/v1/admin/billing", include_in_schema=False)


def price_list_out(p) -> PriceListOut:
    return PriceListOut(price_list_version=p.version, effective_from=month_text(p.effective_from),
                        standard_monthly_paise=p.standard_monthly_paise, api_monthly_paise=p.api_monthly_paise,
                        order_completed_paise=p.order_completed_paise, abha_report_paise=p.abha_report_paise,
                        api_order_paise=p.api_order_paise, per_order_fee_enabled=p.per_order_fee_enabled,
                        gst_rate_bp=p.gst_rate_bp, sac_code=p.sac_code, loaded_at=p.loaded_at)


@router.get("/price-lists", response_model=PriceListsOut)
async def list_price_lists(caller: OperatorCaller, db: DbSession):
    return PriceListsOut(items=[price_list_out(p) for p in await prices.all_price_lists(db)])


@router.post("/labs/{lab_id}/plan", status_code=201, response_model=PlanAssignmentOut)
async def assign_plan(lab_id: uuid.UUID, body: PlanAssignIn, caller: OperatorCaller, db: DbSession):
    row = await plans.assign_plan(db, lab_id, plan=body.plan, effective_from=parse_month(body.effective_from),
                                  trial_until=parse_month(body.trial_until) if body.trial_until else None,
                                  reason=body.reason, caller=caller)
    return PlanAssignmentOut(assignment_id=row.id, lab_id=row.lab_member_id, billing_plan=row.plan,
                             effective_from=month_text(row.effective_from), trial_until=month_text(row.trial_until),
                             assigned_at=row.created_at)
