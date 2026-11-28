"""Operator billing routes (plan 07; not in the public API schema). Every route: ``OperatorCaller`` (X-Actor-Id
required). Literal routes before ``/{id}`` routes."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from app.auth.deps import OperatorCaller
from app.billing import dhis, dues, payments, plans, prices, statements, views
from app.billing.models import PaymentMethod, Statement
from app.billing.money import parse_month
from app.billing.schemas import (
    BillingProfileIn,
    BillingProfileOut,
    BillingSummaryOut,
    CreditNoteOut,
    DhisLabOut,
    DhisOut,
    DuesItemOut,
    DuesOut,
    IssueIn,
    IssueResultOut,
    IssueResultsOut,
    PaymentIn,
    PaymentOut,
    PaymentReverseIn,
    PlanAssignIn,
    PlanAssignmentOut,
    PriceListOut,
    PriceListsOut,
    StatementOut,
    StatementsOut,
    TdsAwaitedIn,
    TdsAwaitedListOut,
    TdsAwaitedOut,
    WaiveIn,
    month_text,
)
from app.db import DbSession, SessionLocal
from app.errors import ApiError
from app.idempotency import IdempotencyDep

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
async def assign_plan(lab_id: uuid.UUID, body: PlanAssignIn, caller: OperatorCaller, db: DbSession,
                      idem: IdempotencyDep):
    # Review round 1 (security M-7): like every other money write, a double submit never writes twice.
    if idem.key is None:
        raise ApiError(422, "IDEMPOTENCY_KEY_REQUIRED", "Assigning a plan needs an Idempotency-Key", "Idempotency-Key")
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    row = await plans.assign_plan(db, lab_id, plan=body.plan, effective_from=parse_month(body.effective_from),
                                  trial_until=parse_month(body.trial_until) if body.trial_until else None,
                                  reason=body.reason, caller=caller)
    return await idem.finish(201, PlanAssignmentOut(
        assignment_id=row.id, lab_id=row.lab_member_id, billing_plan=row.plan,
        effective_from=month_text(row.effective_from), trial_until=month_text(row.trial_until),
        assigned_at=row.created_at))


@router.put("/labs/{lab_id}/profile", response_model=BillingProfileOut)
async def set_lab_profile(lab_id: uuid.UUID, body: BillingProfileIn, caller: OperatorCaller, db: DbSession):
    """Review round 1 (security M-4): the operator may set or clear a lab's GSTIN (same checks, audited)."""
    from app.billing.router_lab import set_gstin
    return await set_gstin(db, caller, lab_id, body.gstin)


# ---- statements (Task 5). Literal routes first.


@router.post("/statements/issue", response_model=IssueResultsOut)
async def issue_statements(body: IssueIn, caller: OperatorCaller, db: DbSession):
    # The request's read-only transaction ends here: each lab-month runs in its OWN session, one at a time, so the
    # request never holds two pooled connections (DONT-DO #8, #46).
    await db.commit()
    results = await statements.issue_through(SessionLocal, through=parse_month(body.through), caller_or_actor=caller,
                                             lab_id=body.lab_id, allow_open_month=body.allow_open_month,
                                             order_fee_zero=body.order_fee_zero)
    return IssueResultsOut(results=[IssueResultOut(lab_id=r.lab_id, billing_month=month_text(r.month),
                                                   statement_id=r.statement_id, already_issued=r.already_issued,
                                                   error=r.error, credit_note_ids=r.credit_note_ids,
                                                   skipped=r.skipped)
                                    for r in results])


@router.get("/statements", response_model=StatementsOut)
async def list_statements(caller: OperatorCaller, db: DbSession, lab_id: uuid.UUID | None = None,
                          month: str | None = Query(default=None, max_length=7)):
    found = await statements.list_statements(db, lab_id=lab_id, month=parse_month(month) if month else None)
    return StatementsOut(items=[statements.summary_out(s) for s in found])


@router.get("/statements/{statement_id}", response_model=StatementOut)
async def get_statement(statement_id: uuid.UUID, caller: OperatorCaller, db: DbSession):
    found = await db.get(Statement, statement_id)
    if found is None:
        raise ApiError(404, "STATEMENT_NOT_FOUND", "No statement with this id", "statement_id")
    return await statements.statement_out(db, found)


@router.post("/statements/{statement_id}/waive", status_code=201, response_model=CreditNoteOut)
async def waive(statement_id: uuid.UUID, body: WaiveIn, caller: OperatorCaller, db: DbSession,
                idem: IdempotencyDep):
    if idem.key is None:
        raise ApiError(422, "IDEMPOTENCY_KEY_REQUIRED", "A waiver needs an Idempotency-Key", "Idempotency-Key")
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    note = await statements.waive(db, statement_id, amount_paise=body.amount_paise, reason=body.reason, caller=caller)
    return await idem.finish(201, statements.credit_note_out(note))


# ---- payments, dues and a lab's summary (Task 6). Literal routes first.


@router.get("/dues", response_model=DuesOut)
async def list_dues(caller: OperatorCaller, db: DbSession, stage: dues.DuesStage | None = None):
    found = await dues.labs_in_stage(db, stage)
    return DuesOut(items=[DuesItemOut(lab_id=lab_id, balance_paise=d.balance_paise, billing_stage=d.stage.value,
                                      oldest_unpaid_statement_id=d.oldest_unpaid_statement_id,
                                      oldest_unpaid_due_on=d.oldest_unpaid_due_on, tds_held_paise=d.tds_held_paise,
                                      tds_held_until=d.tds_held_until, billing_stage_note=d.stage_note)
                          for lab_id, d in found])


@router.post("/tds-awaited/{tds_awaited_id}/cancel", status_code=201, response_model=TdsAwaitedOut)
async def cancel_tds_awaited(tds_awaited_id: uuid.UUID, caller: OperatorCaller, db: DbSession, idem: IdempotencyDep):
    """Review round 3 (N-3): withdraw a mistaken TDS hold — an audited cancel row; the money ages again at once."""
    if idem.key is None:
        raise ApiError(422, "IDEMPOTENCY_KEY_REQUIRED", "Cancelling a TDS hold needs an Idempotency-Key",
                       "Idempotency-Key")
    if (replay := await idem.begin(caller, {"tds_awaited_id": str(tds_awaited_id)})) is not None:
        return replay
    hold, _cancel = await payments.cancel_tds_awaited(db, tds_awaited_id, caller=caller)
    [view] = [h for h in await dues.tds_holds(db, hold.lab_member_id, await plans.india_today(db)) if h.id == hold.id]
    return await idem.finish(201, views.tds_hold_out(view))


@router.post("/payments/{payment_id}/reverse", status_code=201, response_model=PaymentOut)
async def reverse_payment(payment_id: uuid.UUID, body: PaymentReverseIn, caller: OperatorCaller, db: DbSession,
                          idem: IdempotencyDep):
    if idem.key is None:
        raise ApiError(422, "IDEMPOTENCY_KEY_REQUIRED", "A payment reversal needs an Idempotency-Key", "Idempotency-Key")
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    row = await payments.reverse_payment(db, payment_id, reason=body.reason, caller=caller)
    return await idem.finish(201, views.payment_out(row))


@router.post("/labs/{lab_id}/payments", status_code=201, response_model=PaymentOut,
             responses={200: {"model": PaymentOut, "description": "the same payment, already recorded"}})
async def record_payment(lab_id: uuid.UUID, body: PaymentIn, caller: OperatorCaller, db: DbSession):
    from app.audit.service import actor_handle
    if body.method == PaymentMethod.PROVIDER:
        raise ApiError(422, "METHOD_NOT_MANUAL", "The operator records bank transfers, UPI payments and cheques",
                       "method")
    if body.received_on > await plans.india_today(db):
        raise ApiError(422, "RECEIVED_ON_IN_THE_FUTURE", "A payment cannot be received in the future", "received_on")
    notice = payments.PaymentNotice(provider=payments.ManualProvider.name, provider_ref=body.reference, lab_id=lab_id,
                                    amount_paise=body.amount_paise, received_on=body.received_on, method=body.method,
                                    tds_financial_year=body.tds_financial_year, tds_quarter=body.tds_quarter)
    row, created = await payments.record_payment(db, notice, actor_type=caller.actor_type,
                                                 actor=actor_handle(caller), caller=caller)
    out = views.payment_out(row)
    return out if created else JSONResponse(status_code=200, content=out.model_dump(mode="json"))


@router.get("/labs/{lab_id}/tds-awaited", response_model=TdsAwaitedListOut)
async def list_tds_awaited(lab_id: uuid.UUID, caller: OperatorCaller, db: DbSession):
    """Review round 3 (N-3): every TDS hold of the lab — cancelled or not, settled or not, and what it holds today."""
    await plans.lab_member(db, lab_id)
    return TdsAwaitedListOut(items=[views.tds_hold_out(h) for h in await dues.tds_holds(
        db, lab_id, await plans.india_today(db))])


@router.post("/labs/{lab_id}/tds-awaited", status_code=201, response_model=TdsAwaitedOut)
async def tds_awaited(lab_id: uuid.UUID, body: TdsAwaitedIn, caller: OperatorCaller, db: DbSession,
                      idem: IdempotencyDep):
    """Review round 2 (spec M-5): "TDS deducted, certificate awaited" — that amount stops ageing until the quarter's
    TDS return is due plus BILLING_TDS_CERTIFICATE_GRACE_DAYS; the certificate is recorded as a TDS_DEDUCTED payment."""
    if idem.key is None:
        raise ApiError(422, "IDEMPOTENCY_KEY_REQUIRED", "Recording TDS awaited needs an Idempotency-Key",
                       "Idempotency-Key")
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    row = await payments.record_tds_awaited(db, lab_id, amount_paise=body.amount_paise,
                                            financial_year=body.financial_year, quarter=body.quarter, caller=caller)
    return await idem.finish(201, TdsAwaitedOut(
        tds_awaited_id=row.id, lab_id=row.lab_member_id, amount_paise=row.amount_paise,
        financial_year=row.financial_year, quarter=row.quarter,
        held_until=dues.tds_held_until(row.financial_year, row.quarter), recorded_at=row.recorded_at,
        tds_held_paise=row.amount_paise))


@router.get("/labs/{lab_id}/summary", response_model=BillingSummaryOut)
async def lab_summary(lab_id: uuid.UUID, caller: OperatorCaller, db: DbSession):
    await plans.ensure_account(db, lab_id)
    return await views.billing_summary(db, lab_id)


# ---- DHIS (Task 8)


def dhis_out(report) -> DhisOut:
    return DhisOut(billing_month=month_text(report.month), scheme_active=report.scheme_active, note=report.note,
                   labs=[DhisLabOut(lab_id=line.lab_id, hfr_id=line.hfr_id, published=line.published,
                                    counted=line.counted, eligible=line.eligible, amount_paise=line.amount_paise)
                         for line in report.labs],
                   network_counted=report.network_counted, network_facilities=report.network_facilities,
                   network_eligible=report.network_eligible, network_amount_paise=report.network_amount_paise,
                   network_conditions=list(report.network_conditions), rate_category=report.rate_category,
                   past_claim_window=report.past_claim_window)


@router.get("/dhis", response_model=DhisOut)
async def dhis_report(caller: OperatorCaller, db: DbSession, month: str = Query(max_length=7)):
    return dhis_out(await dhis.dhis_report(db, parse_month(month)))
