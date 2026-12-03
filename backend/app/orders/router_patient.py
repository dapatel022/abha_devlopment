"""The patient's routes (design §4.1 ②b/③, §7.4–7.5). The web plan renders them; this is the API.

★ PUBLIC: ``POST /patient-links/peek|otp|verify`` (the token in the BODY; the SMS link carries it in the URL fragment)
  need no credential — they MUST be rate-limited at the proxy like plan 02's public routes (README). The app limits
  OTPs per phone number, with the patient's own allowance (round 1, I5).
★ ``/patient/order*`` need ``X-Patient-Token`` (from ``/verify``): a session for ONE order, 30 minutes.
★ The patient's lab list goes through ``lab_list.build_query`` + ``run`` (one code path with the clinics' list) and
  carries NO doctor marks (coordinator ruling, plan 03 review round 2). A doctor's suggestion is shown only for a
  DOCTOR_PRESELECTED order, plainly: "Dr X suggests <lab>".
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import func, select

from app.auth.deps import open_to_every_role
from app.catalogue import lab_list as ll
from app.catalogue.models import CatalogueTest
from app.config import get_settings
from app.db import DbSession
from app.errors import ApiError, raise_if_nul
from app.india import LATITUDE_RANGE, LONGITUDE_RANGE
from app.members.models import Doctor, Member
from app.messaging import templates
from app.orders import patients, self_link, service
from app.orders.models import Order, OrderItem
from app.orders.schemas import PriceOut, TestRef
from app.orders.states import (
    AT_LAB,
    CANCELLABLE,
    PATIENT_MAY_CHOOSE,
    CancelReason,
    ChoiceEvidence,
    ChoiceMode,
    ChosenBy,
    EventReason,
    OrderStatus,
)

router = APIRouter(prefix="/api/v1", tags=["patient"])

LinkToken = Annotated[str, StringConstraints(max_length=100)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LinkPeek(BaseModel):
    phone_mask: str
    expires_at: datetime


class CodeSent(BaseModel):
    challenge_id: uuid.UUID
    expires_in_seconds: int


class LinkIn(_In):
    token: LinkToken


class VerifyIn(LinkIn):
    challenge_id: uuid.UUID
    code: Annotated[str, StringConstraints(pattern=r"^[0-9]{6}$")]


class FindIn(_In):
    """B1c: what the patient types on the "lost your link?" page."""
    phone: Annotated[str, StringConstraints(max_length=40)]
    short_ref: Annotated[str, StringConstraints(max_length=40)]


class Accepted(BaseModel):
    """B1b/B1c: the one answer, whether or not anything was sent (no oracle about orders, phones or links)."""
    status: Literal["ACCEPTED"] = "ACCEPTED"


class PatientSessionOut(BaseModel):
    access_token: str
    expires_at: datetime


class ChooseIn(_In):
    lab_id: uuid.UUID


class AddressOut(BaseModel):
    line1: str | None
    line2: str | None
    city: str | None
    pincode: str | None


class PatientLabOut(BaseModel):
    id: uuid.UUID
    name: str
    address: AddressOut
    opening_hours: list[dict]


class SuggestionOut(BaseModel):
    text: str
    lab: PatientLabOut


class PatientOrderOut(BaseModel):
    id: uuid.UUID
    #: Review round 1 (G-5): the short reference the patient's texts name.
    short_ref: str
    status: OrderStatus
    tests: list[TestRef]
    doctor_name: str | None
    clinic_name: str | None
    choice_mode: ChoiceMode
    chosen_by: ChosenBy | None
    suggestion: SuggestionOut | None
    lab: PatientLabOut | None
    total_price_rupees: str | None
    prices: list[PriceOut]
    can_choose_lab: bool
    can_confirm_suggestion: bool
    can_decide_later: bool
    can_cancel: bool
    code_active: bool
    #: A plain sentence for the patient when the order cannot move right now (round 1, O-3), else null.
    notice: str | None = None
    #: Plan 05 (P5-15): the family app the order came through (no doctor), else null.
    ordered_through: str | None = None
    #: Plan 04B: results exist (see ``/patient/order/results`` with a RESULT link).
    results_available: bool = False
    #: Plan WEB B2 (J-4, family note §12 (a)): wording the page shows AS SENT (one source with the texts).
    #: Who ordered ("Ordered by Dr. X" / "Ordered through <app>" / "Ordered for you by a family member through <app>").
    ordered_by_text: str
    #: Whom to ask about the order ("your clinic", "the app you ordered through", "the family member who …").
    ask_about_text: str
    #: How to get a new link — the self-service button first (B1b), then whoever can resend.
    get_new_link_text: str
    #: A family order for an ADULT relative: the person reading may have ordered nothing (J-4).
    for_adult_relative: bool
    #: Family orders only: on what basis the order was placed (four fixed sentences, OD-W4); null for a clinic's order.
    consent_basis_text: str | None = None


class PatientListItem(BaseModel):
    lab_id: uuid.UUID
    name: str
    address: AddressOut
    distance_km: float
    total_price_paise: int
    total_price_rupees: str
    prices: list[dict]
    accredited: bool
    opening_hours: list[dict]


class PatientLabList(BaseModel):
    items: list[PatientListItem]
    total: int
    limit: int
    offset: int
    sort: str
    radius_km: float
    location_approximate: bool
    #: A name search finds labs WITHIN the radius only (carry-forward: the screen must say so).
    name_search_within_radius: bool


class CodeOut(BaseModel):
    order_code: str
    status: OrderStatus


async def _patient(request: Request, db: DbSession,
                   x_patient_token: str | None = Header(default=None, alias="X-Patient-Token")):
    caller = await patients.patient_caller(db, x_patient_token)
    raise_if_nul(request)
    return caller


PatientDep = Annotated[patients.PatientCaller, Depends(_patient)]


# =========================================================================== link → code → session (public)


@router.post("/patient-links/peek", response_model=LinkPeek)
@open_to_every_role
async def open_link(body: LinkIn, db: DbSession):
    """Opening the link shows only where the code will go. Nothing about the order until the code is entered. The
    token travels in the BODY (round 1): never in a path or query a proxy might log."""
    link, order = await patients.live_link(db, body.token)
    return LinkPeek(phone_mask=order.phone_mask, expires_at=link.expires_at)


@router.post("/patient-links/otp", status_code=202, response_model=CodeSent)
@open_to_every_role
async def send_code(body: LinkIn, db: DbSession):
    challenge_id, expires_in = await patients.request_access_code(db, body.token)
    return CodeSent(challenge_id=challenge_id, expires_in_seconds=expires_in)


@router.post("/patient-links/verify", response_model=PatientSessionOut)
@open_to_every_role
async def verify_code(body: VerifyIn, db: DbSession):
    access, expires, _order = await patients.verify_access_code(db, body.token, body.challenge_id, body.code)
    return PatientSessionOut(access_token=access, expires_at=expires)


@router.post("/patient-links/renew", status_code=202, response_model=Accepted)
@open_to_every_role
async def renew_link(body: LinkIn, db: DbSession):
    """Plan WEB B1b (O-5, W-3): "Text me a new link" from an old link (its token in the BODY). A new link goes ONLY to
    the order's own phone, and only when no link of the order still works; at most 2 per order per India day, 10
    minutes apart. Always ``202 {"status": "ACCEPTED"}`` — the same answer whether or not anything was sent. PUBLIC: the
    hosting proxy MUST rate-limit it (go-live gate, NB-022)."""
    await self_link.renew(db, body.token)
    return Accepted()


@router.post("/patient-links/find", status_code=202, response_model=Accepted)
@open_to_every_role
async def find_link(body: FindIn, db: DbSession):
    """Plan WEB B1c (O-5, W-3): "Lost your link?" — the order's phone number and its reference (``ABCD-EFGH``). A new
    link goes ONLY to the phone the order was placed with (the typed number only finds the order), under the same
    limits. Always ``202 {"status": "ACCEPTED"}``. PUBLIC: proxy rate limit is a go-live gate (NB-022)."""
    await self_link.find(db, body.phone, body.short_ref)
    return Accepted()


# =========================================================================== the one order


def _lab_out(lab: Member) -> PatientLabOut:
    return PatientLabOut(id=lab.id, name=lab.legal_name,
                         address=AddressOut(line1=lab.address_line1, line2=lab.address_line2, city=lab.city,
                                            pincode=lab.pincode), opening_hours=lab.opening_hours or [])


async def _view(db, order: Order) -> PatientOrderOut:
    doctor = await db.get(Doctor, order.doctor_id) if order.doctor_id else None
    clinic = await db.get(Member, order.clinic_member_id) if order.clinic_member_id else None
    doctor_text = templates.doctor_name(doctor.full_name) if doctor else None
    suggestion = None
    if order.status == OrderStatus.AWAITING_PATIENT_CONFIRMATION and order.suggested_lab_member_id:
        suggested = await db.get(Member, order.suggested_lab_member_id)
        suggestion = SuggestionOut(text=f"{doctor_text or 'Your doctor'} suggests {templates.lab_name(suggested.legal_name)}",
                                   lab=_lab_out(suggested))
    lab, prices, total = None, [], None
    if order.lab_member_id and (order.status in AT_LAB or order.status == OrderStatus.CANCELLED):
        lab = _lab_out(await db.get(Member, order.lab_member_id))
        send = (await service.sends_of(db, order.id))[-1]   # the latest send: this lab, its prices at that moment
        prices, total = send.prices, send.total_price_rupees
    paused = order.status in PATIENT_MAY_CHOOSE and not await service.sender_can_send(db, order)
    orderer = await service.orderer_for(db, order)
    return PatientOrderOut(
        notice=service.paused_notice(orderer) if paused else None, ordered_through=orderer.app,
        ordered_by_text=templates.ordered_by_line(orderer), ask_about_text=templates.ask_about(orderer),
        get_new_link_text=f"To get a new link, {templates.get_new_link(orderer)}.",
        for_adult_relative=orderer.relative,
        consent_basis_text=templates.consent_basis_plain(
            order.consent_basis.value if order.consent_basis is not None else None, orderer),
        id=order.id, short_ref=service.short_ref(order.id), status=order.status,
        tests=await service.tests_of(db, order.id), doctor_name=doctor_text,
        clinic_name=clinic.legal_name if clinic else None, choice_mode=order.choice_mode, chosen_by=order.chosen_by,
        suggestion=suggestion, lab=lab, total_price_rupees=total, prices=prices,
        can_choose_lab=order.status in PATIENT_MAY_CHOOSE and not paused,
        can_confirm_suggestion=order.status == OrderStatus.AWAITING_PATIENT_CONFIRMATION and not paused,
        can_decide_later=order.status in (OrderStatus.AWAITING_PATIENT_CHOICE,
                                          OrderStatus.AWAITING_PATIENT_CONFIRMATION)
        and not paused and not await _too_old_for_code(db, order),
        can_cancel=order.status in CANCELLABLE, code_active=order.code_digest is not None,
        results_available=order.status in (OrderStatus.REPORT_READY, OrderStatus.COMPLETED))


@router.get("/patient/order", response_model=PatientOrderOut)
async def my_order(patient: PatientDep, db: DbSession):
    return await _view(db, await db.get(Order, patient.order_id))


@router.get("/patient/order/labs", response_model=PatientLabList)
async def labs_for_my_order(patient: PatientDep, db: DbSession,
                            pincode: str | None = Query(default=None, pattern=r"^[1-9][0-9]{5}$"),
                            lat: float | None = Query(default=None, ge=LATITUDE_RANGE[0], le=LATITUDE_RANGE[1]),
                            lon: float | None = Query(default=None, ge=LONGITUDE_RANGE[0], le=LONGITUDE_RANGE[1]),
                            sort: Literal["distance", "price"] = "distance",
                            radius_km: float = Query(default=ll.DEFAULT_RADIUS_KM, gt=0, le=ll.MAX_RADIUS_KM),
                            limit: int = Query(default=20, ge=1, le=ll.MAX_LIMIT),
                            offset: int = Query(default=0, ge=0),
                            name: str | None = Query(default=None, max_length=100)):
    """Labs that can take ALL of this order's tests right now, nearest (or cheapest) first. No doctor marks."""
    order = await db.get(Order, patient.order_id)
    if order.status not in PATIENT_MAY_CHOOSE:
        raise ApiError(409, "ORDER_STATE_CONFLICT", "The lab can no longer be chosen for this order", None)
    codes = (await db.execute(select(CatalogueTest.code).join(OrderItem, OrderItem.test_id == CatalogueTest.id)
                              .where(OrderItem.order_id == order.id).order_by(OrderItem.position))).scalars().all()
    query = await ll.build_query(db, tests=",".join(codes), pincode=pincode, lat=lat, lon=lon, sort=sort,
                                 radius_km=radius_km, limit=limit, offset=offset, name=name)
    items, total = await ll.run(db, query, shortlisted=None)
    return PatientLabList(items=[PatientListItem(**{k: v for k, v in i.items() if k != "doctor_shortlisted"})
                                 for i in items], total=total, limit=limit, offset=offset, sort=sort,
                          radius_km=radius_km, location_approximate=query.location_approximate,
                          name_search_within_radius=name is not None)


async def _choose(db, patient: patients.PatientCaller, lab_id: uuid.UUID | None, *, confirm: bool) -> Order:
    order = await db.get(Order, patient.order_id)
    if confirm:
        if order.status != OrderStatus.AWAITING_PATIENT_CONFIRMATION:
            raise ApiError(409, "NOTHING_TO_CONFIRM", "There is no doctor's suggestion waiting for you", None)
        lab_id = order.suggested_lab_member_id
    lab = await service.lock_parties(db, order, lab_id)
    order = await service.lock_order(db, order.id)
    if order.status not in PATIENT_MAY_CHOOSE:
        raise ApiError(409, "ORDER_STATE_CONFLICT", "The lab can no longer be chosen for this order", None)
    if confirm and order.status != OrderStatus.AWAITING_PATIENT_CONFIRMATION:
        raise ApiError(409, "NOTHING_TO_CONFIRM", "There is no doctor's suggestion waiting for you", None)
    if order.status == OrderStatus.AWAITING_PATIENT_CONFIRMATION:
        mode = ChoiceMode.DOCTOR_PRESELECTED
        chosen_by = (ChosenBy.DOCTOR_WITH_PATIENT_AGREEMENT if lab_id == order.suggested_lab_member_id
                     else ChosenBy.PATIENT)
    else:
        mode, chosen_by = ChoiceMode.ASK_PATIENT, ChosenBy.PATIENT
    actor = service.patient_actor(patient.link_id)
    await service.send_to_lab(db, order, lab, service.Choice(
        mode=mode, chosen_by=chosen_by, evidence=ChoiceEvidence.PATIENT_LINK_OTP, evidence_actor_type=actor.actor_type,
        evidence_actor=actor.actor, evidence_ref=patient.session_id), actor=actor)
    return order


@router.post("/patient/order/choose", response_model=PatientOrderOut)
@open_to_every_role
async def choose_lab(body: ChooseIn, patient: PatientDep, db: DbSession):
    """Send the order to this lab (also: change a lab that has not accepted yet)."""
    return await _view(db, await _choose(db, patient, body.lab_id, confirm=False))


@router.post("/patient/order/confirm", response_model=PatientOrderOut)
@open_to_every_role
async def confirm_suggestion(patient: PatientDep, db: DbSession):
    """Agree to the doctor's suggested lab (design §4.1 ②b)."""
    return await _view(db, await _choose(db, patient, None, confirm=True))


async def _too_old_for_code(db, order: Order) -> bool:
    """Round 2: a code always gets its full ORDER_EXPIRE_AFTER_HOURS inside the order's ORDER_MAX_LIFETIME_HOURS, so
    the lifetime cap never cuts a live code short (and a code can never stretch an order past it)."""
    s = get_settings()
    room = func.make_interval(0, 0, 0, 0, 0, 0, (s.ORDER_MAX_LIFETIME_HOURS - s.ORDER_EXPIRE_AFTER_HOURS) * 3600)
    return bool((await db.execute(select(Order.created_at < func.now() - room).where(Order.id == order.id)))
                .scalar_one())


@router.post("/patient/order/decide-later", response_model=CodeOut)
@open_to_every_role
async def decide_later(patient: PatientDep, db: DbSession):
    """Get an order code to show at ANY member lab; the lab confirms it with a code sent to this phone."""
    order = await db.get(Order, patient.order_id)
    await service.lock_parties(db, order)
    order = await service.lock_order(db, order.id)
    if order.status not in (OrderStatus.AWAITING_PATIENT_CHOICE, OrderStatus.AWAITING_PATIENT_CONFIRMATION):
        raise ApiError(409, "ORDER_STATE_CONFLICT", "A code is only for an order still waiting for its lab", None)
    if not await service.sender_can_send(db, order):  # round 2 (O-3): nothing can be sent while paused
        raise ApiError(409, "SENDER_NOT_SENDABLE", service.paused_notice(await service.orderer_for(db, order)), None)
    if await _too_old_for_code(db, order):
        ask = templates.ask_about(await service.orderer_for(db, order))
        raise ApiError(409, "ORDER_TOO_OLD_FOR_CODE", f"This order is too old for a new code. Choose a lab now, or ask "
                       f"{ask}.", None)
    actor = service.patient_actor(patient.link_id)
    if order.status == OrderStatus.AWAITING_PATIENT_CONFIRMATION:
        await service.transition(db, order, OrderStatus.AWAITING_PATIENT_CHOICE, actor=actor,
                                 reason=EventReason.DECIDED_LATER)
    shown = await service.issue_code(db, order, actor)
    return CodeOut(order_code=shown, status=order.status)


@router.post("/patient/order/cancel", response_model=PatientOrderOut)
@open_to_every_role
async def cancel_my_order(patient: PatientDep, db: DbSession):
    order = await db.get(Order, patient.order_id)
    await service.lock_parties(db, order)
    order = await service.lock_order(db, order.id)
    await service.cancel(db, order, actor=service.patient_actor(patient.link_id), reason=CancelReason.PATIENT_REQUEST,
                         by_patient=True)
    return await _view(db, order)

