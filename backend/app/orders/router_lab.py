"""Lab routes (dashboard: LAB_STAFF and LAB_ADMIN sessions; API: the lab's key). Literal routes before ``/{order_id}``."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, StringConstraints

from app.auth.deps import MemberCaller, write_roles
from app.db import DbSession
from app.orders import lab
from app.orders.schemas import Note, PriceOut, TestRef
from app.orders.states import ChoiceMode, ChosenBy, DeclineReason, OrderStatus, Sex, Urgency

router = APIRouter(prefix="/api/v1/lab", tags=["lab orders"])


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DeclineIn(_In):
    reason: DeclineReason
    #: Shown to the clinic; never logged, never in an event or webhook.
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


class LabDoctor(BaseModel):
    full_name: str
    council: str
    registration_number: str


class LabClinic(BaseModel):
    id: uuid.UUID
    name: str


class LabOrderOut(BaseModel):
    id: uuid.UUID
    status: OrderStatus
    status_changed_at: datetime
    urgency: Urgency
    tests: list[TestRef]
    clinical_note: str | None
    patient: LabPatient
    doctor: LabDoctor | None
    clinic: LabClinic | None
    choice_mode: ChoiceMode | None
    chosen_by: ChosenBy | None
    sent_at: datetime | None
    total_price_paise: int | None
    prices: list[PriceOut]


class LabOrderSummary(BaseModel):
    id: uuid.UUID
    status: OrderStatus
    status_changed_at: datetime
    urgency: Urgency
    patient_name: str
    tests: list[str]
    sent_at: datetime | None


class LabOrderPage(BaseModel):
    items: list[LabOrderSummary]
    total: int
    limit: int
    offset: int


async def _out(db, order) -> LabOrderOut:
    return LabOrderOut(**await lab.lab_view(db, order))


@router.get("/orders", response_model=LabOrderPage)
async def incoming(caller: MemberCaller, db: DbSession, status: list[OrderStatus] | None = Query(default=None),
                   limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0, le=10_000)):
    lab.require_lab(caller)
    rows, total = await lab.lab_orders(db, caller.member_id, statuses=status, limit=limit, offset=offset)
    return LabOrderPage(items=await lab.lab_summaries(db, rows), total=total, limit=limit, offset=offset)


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
    return await _out(db, await lab.redeem_code(db, caller, body.code, body.challenge_id, body.otp))


@router.get("/orders/{order_id}", response_model=LabOrderOut)
async def one(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    from app.orders.service import record_view
    lab.require_lab(caller)
    order = await lab.lab_order(db, caller.member_id, order_id)
    await record_view(db, caller, order)
    return await _out(db, order)


@router.post("/orders/{order_id}/accept", response_model=LabOrderOut)
@write_roles("LAB_STAFF")
async def accept(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    lab.require_lab(caller)
    return await _out(db, await lab.accept(db, caller, order_id))


@router.post("/orders/{order_id}/decline", response_model=LabOrderOut)
@write_roles("LAB_STAFF")
async def decline(order_id: uuid.UUID, body: DeclineIn, caller: MemberCaller, db: DbSession):
    lab.require_lab(caller)
    order = await lab.decline(db, caller, order_id, body.reason, body.note)
    return LabOrderOut(**{**await lab.lab_view(db, order), "status": order.status})


@router.post("/orders/{order_id}/sample-collected", response_model=LabOrderOut)
@write_roles("LAB_STAFF")
async def sample_collected(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    lab.require_lab(caller)
    return await _out(db, await lab.progress(db, caller, order_id, OrderStatus.SAMPLE_COLLECTED))


@router.post("/orders/{order_id}/in-testing", response_model=LabOrderOut)
@write_roles("LAB_STAFF")
async def in_testing(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    lab.require_lab(caller)
    return await _out(db, await lab.progress(db, caller, order_id, OrderStatus.IN_TESTING))
