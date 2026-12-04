"""The operator's support views (plan WEB task B6; carry-forward O-12).

★ IDS, STATUSES AND TIMES ONLY. The operator helps a clinic, a lab or a patient on the phone without ever reading a
  patient's details: an order's support view carries no name, phone, test, value, note or price — the order's ids, its
  states, its sends (which lab, how chosen, when, why it ended) and its events (what happened when, through which door).
★ AUDITED: every view writes ``order.support_viewed`` (the order id); the text-status lists write
  ``texts.status_viewed`` (which list, how many rows).
★ OperatorCaller (an operator key with ``X-Actor-Id``, or an operator's dashboard session); out of the public schema.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.audit.service import record_for
from app.auth.deps import OperatorCaller
from app.db import DbSession
from app.errors import ApiError
from app.messaging import status
from app.orders import service
from app.orders.models import Order
from app.orders.schemas import CriticalAlertOut
from app.orders.states import (
    Attention,
    ChoiceEvidence,
    ChoiceMode,
    ChosenBy,
    DeclineReason,
    Door,
    EventKind,
    EventReason,
    OrderKind,
    OrderStatus,
    RecollectionReason,
    ReleaseReason,
    SendEnd,
)

router = APIRouter(prefix="/api/v1/admin", tags=["operator"])


class SupportSend(BaseModel):
    seq_no: int
    lab_member_id: uuid.UUID
    choice_mode: ChoiceMode
    chosen_by: ChosenBy
    evidence: ChoiceEvidence
    sent_at: datetime
    ended_at: datetime | None
    end_reason: SendEnd | None
    decline_reason: DeclineReason | None
    release_reason: ReleaseReason | None
    recollection_reason: RecollectionReason | None
    recollections: int


class SupportEvent(BaseModel):
    seq: int
    kind: EventKind
    from_status: OrderStatus | None
    to_status: OrderStatus
    reason: EventReason | None
    lab_id: uuid.UUID | None
    door: Door
    actor_type: str
    at: datetime


class SupportOrder(BaseModel):
    id: uuid.UUID
    short_ref: str
    order_kind: OrderKind
    status: OrderStatus
    status_changed_at: datetime
    created_at: datetime
    door: Door
    sender_member_id: uuid.UUID
    clinic_member_id: uuid.UUID | None
    lab_member_id: uuid.UUID | None
    attention: Attention | None
    critical_alert: CriticalAlertOut | None
    sends: list[SupportSend]
    events: list[SupportEvent]


@router.get("/orders/{order_id}", response_model=SupportOrder, include_in_schema=False)
async def support_view(order_id: uuid.UUID, caller: OperatorCaller, db: DbSession):
    """One order for the operator's support work: ids, states and the timeline — never the patient, the tests, notes
    or prices. Audited (``order.support_viewed``)."""
    from app.results.service import latest_alert
    order = await db.get(Order, order_id)
    if order is None:
        raise ApiError(404, "ORDER_NOT_FOUND", "No order with this id", "order_id")
    sends = await service.sends_of(db, order.id)
    events = await service.events_of(db, order.id)
    await record_for(db, caller, action="order.support_viewed", subject_type="order", subject_id=order.id,
                     detail={"order_id": order.id})
    return SupportOrder(
        id=order.id, short_ref=service.short_ref(order.id), order_kind=order.order_kind, status=order.status,
        status_changed_at=order.status_changed_at, created_at=order.created_at, door=order.door,
        sender_member_id=order.sender_member_id, clinic_member_id=order.clinic_member_id,
        lab_member_id=order.lab_member_id, attention=order.attention,
        critical_alert=await latest_alert(db, order.id),
        sends=[SupportSend(seq_no=s.seq_no, lab_member_id=s.lab.id, choice_mode=s.choice_mode,
                           chosen_by=s.chosen_by, evidence=s.evidence, sent_at=s.sent_at, ended_at=s.ended_at,
                           end_reason=s.end_reason, decline_reason=s.decline_reason, release_reason=s.release_reason,
                           recollection_reason=s.recollection_reason, recollections=s.recollections) for s in sends],
        events=[SupportEvent(**e.model_dump(include=set(SupportEvent.model_fields))) for e in events])


class HeldTextRow(BaseModel):
    phone_digest: str
    sender_member_id: uuid.UUID | None
    clinic_member_id: uuid.UUID | None
    held_on: date
    held_count: int
    state: str


class SelfLinkRow(BaseModel):
    """Web review round 2 (Z-13 (c)): links the patient asked for, per (order's sender, India day). Counts only.
    Round 3 (API3-7, AA-8): per CLINIC too (the budget's own key), and how many came through FIND."""
    sender_member_id: uuid.UUID
    clinic_member_id: uuid.UUID | None
    india_day: date
    self_links: int
    found: int


class SelfLinkLabRow(BaseModel):
    """Web review round 3 (AA-8, SEC3-4): links asked through FIND per (the order's lab then, India day). Counts only."""
    lab_member_id: uuid.UUID
    india_day: date
    found: int


class SelfLinkPhoneRow(BaseModel):
    """Web review round 3 (AA-8): a phone with more self links on an India day than one sender's budget, across all
    senders — its MASK, the count and how many senders. Never the number."""
    phone_mask: str
    india_day: date
    self_links: int
    senders: int


class PhoneTextStatus(BaseModel):
    unreadable: int
    key_not_available: int
    rows: list[HeldTextRow]
    #: Z-13 (c): the last ``status.SELF_LINK_DAYS`` India days, today first.
    self_links: list[SelfLinkRow] = []
    #: AA-8: the same window — FIND per lab, and phones swept across senders.
    self_link_labs: list[SelfLinkLabRow] = []
    self_link_phones: list[SelfLinkPhoneRow] = []


class CancelledRow(BaseModel):
    sender_member_id: uuid.UUID
    phone_digest: str
    cancelled: int


class CancelledOrderStatus(BaseModel):
    days: int
    rows: list[CancelledRow]


@router.get("/texts/phone-status", response_model=PhoneTextStatus, include_in_schema=False)
async def phone_text_status(caller: OperatorCaller, db: DbSession):
    """The CLI's ``phone-text-status``: routine texts held per (sender, clinic, phone digest prefix), unreadable rows
    first; and (web review round 2, Z-13 (c)) the links patients asked for per (sender, India day). Digest prefixes,
    ids, dates and counts only. Audited (``texts.status_viewed``)."""
    rows = await status.phone_text_status(db)
    out = PhoneTextStatus(unreadable=await status.unreadable_hold_count(db),
                          key_not_available=await status.key_not_loaded_hold_count(db),
                          rows=[HeldTextRow(**r) for r in rows],
                          self_links=[SelfLinkRow(**r) for r in await status.self_link_counts(db)],
                          self_link_labs=[SelfLinkLabRow(**r) for r in await status.self_link_lab_counts(db)],
                          self_link_phones=[SelfLinkPhoneRow(**r) for r in await status.self_link_phone_counts(db)])
    await record_for(db, caller, action="texts.status_viewed", subject_type="phone_text_holds",
                     subject_id="phone_text_holds", detail={"view": "PHONE_STATUS", "rows": len(rows)})
    return out


@router.get("/texts/cancelled-orders", response_model=CancelledOrderStatus, include_in_schema=False)
async def cancelled_orders(caller: OperatorCaller, db: DbSession, days: int = Query(default=7, ge=1, le=90)):
    """The CLI's ``cancelled-order-status``: orders cancelled before any lab acted, per (sender, phone digest prefix),
    in the last ``days`` days (1–90). Audited (``texts.status_viewed``)."""
    rows = await status.cancelled_order_status(db, days)
    await record_for(db, caller, action="texts.status_viewed", subject_type="orders", subject_id="orders",
                     detail={"view": "CANCELLED_ORDERS", "rows": len(rows), "days": days})
    return CancelledOrderStatus(days=days, rows=[CancelledRow(**r) for r in rows])
