"""Lab routes (dashboard: LAB_STAFF and LAB_ADMIN sessions; API: the lab's key). Literal routes before ``/{order_id}``."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, StringConstraints

from app.auth.deps import MemberCaller, background_read, write_roles
from app.db import DbSession
from app.orders import alert_counts as alert_counts_service
from app.orders import lab
from app.orders.schemas import CriticalAlertOut, Note, PriceOut, TestRef
from app.orders.states import (
    ChoiceMode,
    ChosenBy,
    DeclineReason,
    OrderKind,
    OrderStatus,
    Pregnancy,
    RecollectionReason,
    ReleaseReason,
    Sex,
    TriState,
    Urgency,
)
from app.results.schemas import NotPerformedOut

router = APIRouter(prefix="/api/v1/lab", tags=["lab orders"])


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DeclineIn(_In):
    reason: DeclineReason
    #: Shown to the clinic; never logged, never in an event or webhook.
    note: Annotated[Note, StringConstraints(max_length=500)] | None = None


class ReleaseIn(_In):
    reason: ReleaseReason
    note: Annotated[Note, StringConstraints(max_length=500)] | None = None


class RecollectionIn(_In):
    reason: RecollectionReason
    note: Annotated[Note, StringConstraints(max_length=500)] | None = None


class CodeIn(_In):
    code: Annotated[str, StringConstraints(max_length=20)]


class RedeemIn(CodeIn):
    challenge_id: uuid.UUID
    otp: Annotated[str, StringConstraints(pattern=r"^[0-9]{6}$")]


class CodeOtpSent(BaseModel):
    challenge_id: uuid.UUID
    phone_mask: str
    expires_in_seconds: int


class LabPatient(BaseModel):
    full_name: str
    birth_date: date | None
    age_years: int | None
    sex: Sex
    phone_mask: str
    #: The full number once the lab has ACCEPTED (to arrange collection, round 1 O-14); null before.
    phone: str | None


class LabDoctor(BaseModel):
    full_name: str
    council: str
    registration_number: str


class LabClinic(BaseModel):
    id: uuid.UUID
    name: str


class LabReportSummary(BaseModel):
    id: uuid.UUID
    version: int
    kind: str
    status: str
    tests: list[str]
    critical: bool
    created_at: datetime


class LabOrderOut(BaseModel):
    id: uuid.UUID
    #: Plan WEB B7: the order's short reference (the one the clinic, the patient's texts and the app show).
    short_ref: str
    order_kind: OrderKind
    status: OrderStatus
    status_changed_at: datetime
    urgency: Urgency
    tests: list[TestRef]
    clinical_note: str | None
    fasting: TriState | None
    pregnancy: Pregnancy | None
    lmp_date: date | None
    patient: LabPatient
    doctor: LabDoctor | None
    clinic: LabClinic | None
    #: Plan 05 (P5-22): a family order — the app it came through, "no doctor" (phone the patient), and whether the
    #: patient is a minor. Never the account, the relationship or the consent.
    ordered_through: LabClinic | None = None
    no_doctor: bool = False
    patient_is_minor: bool | None = None
    choice_mode: ChoiceMode | None
    chosen_by: ChosenBy | None
    sent_at: datetime | None
    total_price_paise: int | None
    prices: list[PriceOut]
    #: Round 2: the latest "new sample needed" reason and words, and how many there were.
    recollection_reason: RecollectionReason | None
    recollection_note: str | None
    recollections: int
    #: Plan 04B: results — what is reported / pending, the lab's reports, the critical alert, overdue.
    tests_reported: list[str] = []
    tests_pending: list[str] = []
    #: Round 1 (ruling O-1): tests the lab marked not performed, with the reason.
    tests_not_performed: list[NotPerformedOut] = []
    reports: list[LabReportSummary] = []
    critical_alert: CriticalAlertOut | None = None
    overdue: bool = False
    #: Web review round 2 (Z-5, UX2-7): the CLINIC's registered contact number ONLY while a critical alert on your
    #: reports of this order is open — so you can phone the clinic. Null otherwise and for a family order (no clinic:
    #: phone the patient). Round 3 (AA-7, SEC3-2): the clinic's one contact given at joining — also its security
    #: contact and, for a one-doctor clinic, often the doctor's own mobile. Never read from the doctor's login (OD-W11).
    clinic_phone: str | None = None


class LabOrderSummary(BaseModel):
    id: uuid.UUID
    #: Web review round 2 (Z-5): the order's short reference (as the clinic, the patient's texts and the app show it).
    short_ref: str
    order_kind: OrderKind
    status: OrderStatus
    status_changed_at: datetime
    urgency: Urgency
    patient_name: str
    tests: list[str]
    sent_at: datetime | None
    #: Z-5: a critical alert on your reports of this order is open (the same rule as ``alert-counts.critical_open``).
    critical_open: bool = False
    #: Z-5: the result is overdue (the same rule as ``alert-counts.overdue`` and the order view's ``overdue``).
    overdue: bool = False
    #: Z-5: a family order with no doctor and no clinic — phone the patient.
    no_doctor: bool = False


class LabOrderPage(BaseModel):
    items: list[LabOrderSummary]
    total: int
    limit: int
    offset: int


async def _out(db, order, caller=None) -> LabOrderOut:
    """Every answer that carries the patient's details is a read: audited (round 1), ids only."""
    if caller is not None:
        from app.orders.service import record_view
        await record_view(db, caller, order)
    return LabOrderOut(**await lab.lab_view(db, order))


@router.get("/orders", response_model=LabOrderPage)
async def incoming(caller: MemberCaller, db: DbSession, status: list[OrderStatus] | None = Query(default=None),
                   critical: bool | None = Query(default=None), overdue: bool | None = Query(default=None),
                   limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0, le=10_000)):
    """Orders at your lab, newest change first. Web review round 2 (Z-5): ``critical=true`` — a critical alert on your
    reports is open; ``overdue=true`` — the result is overdue (``false`` for the opposite). The totals equal
    ``GET /lab/orders/alert-counts`` (one rule)."""
    lab.require_lab(caller)
    rows, total = await lab.lab_orders(db, caller.member_id, statuses=status, critical=critical, overdue=overdue,
                                       limit=limit, offset=offset)
    from app.orders.service import record_list
    await record_list(db, caller, [o.id for o in rows])
    return LabOrderPage(items=await lab.lab_summaries(db, caller.member_id, rows), total=total, limit=limit,
                        offset=offset)


class LabAlertCounts(BaseModel):
    """Plan WEB B3: counts only — no ids, no names."""
    new_orders: int
    critical_open: int
    overdue: int


@router.get("/orders/alert-counts", response_model=LabAlertCounts)
@background_read
async def alert_counts(caller: MemberCaller, db: DbSession):
    """For a page's background check (every 60 s): new orders waiting (SENT), orders with an open critical alert on
    your reports, and orders whose result is overdue — the same rules as your list and order views. Patient-free, not
    audited, and it does not keep a dashboard session alive."""
    lab.require_lab(caller)
    return LabAlertCounts(**await alert_counts_service.lab_counts(db, caller.member_id))


@router.post("/order-codes/otp", status_code=202, response_model=CodeOtpSent)
@write_roles("LAB_STAFF")
async def code_otp(body: CodeIn, caller: MemberCaller, db: DbSession):
    """The patient shows a "decide later" code at the counter: a code goes to the order's phone, naming this lab."""
    lab.require_lab(caller)
    challenge_id, expires_in, mask = await lab.request_code_otp(db, caller, body.code)
    return CodeOtpSent(challenge_id=challenge_id, phone_mask=mask, expires_in_seconds=expires_in)


@router.post("/order-codes/redeem", response_model=LabOrderOut)
@write_roles("LAB_STAFF")
async def code_redeem(body: RedeemIn, caller: MemberCaller, db: DbSession):
    """The patient read the code back: the order is SENT to this lab (PATIENT_CODE_AT_LAB)."""
    lab.require_lab(caller)
    return await _out(db, await lab.redeem_code(db, caller, body.code, body.challenge_id, body.otp), caller)


@router.get("/orders/{order_id}", response_model=LabOrderOut)
async def one(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    lab.require_lab(caller)
    return await _out(db, await lab.lab_order(db, caller.member_id, order_id), caller)


class LabOrderSeq(BaseModel):
    """Plan WEB B7 (W-6): has the order changed? Patient-free."""
    event_seq: int


@router.get("/orders/{order_id}/seq", response_model=LabOrderSeq)
@background_read
async def order_seq(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    """For an open order page's background check: the order's event sequence. 404 once the order is no longer at
    your lab. Patient-free, not audited, and it does not keep a dashboard session alive."""
    lab.require_lab(caller)
    return LabOrderSeq(event_seq=(await lab.lab_order(db, caller.member_id, order_id)).event_seq)


@router.post("/orders/{order_id}/accept", response_model=LabOrderOut)
@write_roles("LAB_STAFF")
async def accept(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    lab.require_lab(caller)
    return await _out(db, await lab.accept(db, caller, order_id), caller)


@router.post("/orders/{order_id}/decline", response_model=LabOrderOut)
@write_roles("LAB_STAFF")
async def decline(order_id: uuid.UUID, body: DeclineIn, caller: MemberCaller, db: DbSession):
    lab.require_lab(caller)
    order = await lab.decline(db, caller, order_id, body.reason, body.note)
    return await _out(db, order, caller)


@router.post("/orders/{order_id}/release", response_model=LabOrderOut)
@write_roles("LAB_STAFF")
async def release(order_id: uuid.UUID, body: ReleaseIn, caller: MemberCaller, db: DbSession):
    """Give back an ACCEPTED order before the sample (a reason is required): it returns to the patient's choice."""
    lab.require_lab(caller)
    return await _out(db, await lab.release(db, caller, order_id, body.reason, body.note), caller)


@router.post("/orders/{order_id}/recollection-needed", response_model=LabOrderOut)
@write_roles("LAB_STAFF")
async def recollection_needed(order_id: uuid.UUID, body: RecollectionIn, caller: MemberCaller, db: DbSession):
    """The sample must be taken again: back to ACCEPTED; the patient and the clinic are told."""
    lab.require_lab(caller)
    return await _out(db, await lab.recollection(db, caller, order_id, body.reason, body.note), caller)


@router.post("/orders/{order_id}/sample-collected", response_model=LabOrderOut)
@write_roles("LAB_STAFF")
async def sample_collected(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    lab.require_lab(caller)
    return await _out(db, await lab.progress(db, caller, order_id, OrderStatus.SAMPLE_COLLECTED), caller)


@router.post("/orders/{order_id}/in-testing", response_model=LabOrderOut)
@write_roles("LAB_STAFF")
async def in_testing(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    lab.require_lab(caller)
    return await _out(db, await lab.progress(db, caller, order_id, OrderStatus.IN_TESTING), caller)
