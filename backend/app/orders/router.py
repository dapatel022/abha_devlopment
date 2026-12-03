"""Order routes for senders: clinics (doctor, staff, admin sessions; the clinic's key) and EHR/EMR apps.

★ Writes are opened to DOCTOR and CLINIC_STAFF sessions explicitly (the app-wide guard allows only admins otherwise):
  staff place and cancel orders in a doctor's name (design §2 goal 6).
★ Placing an order is new business (``NewBusinessCaller``: approved, not suspended, no re-verification pending — R-01);
  reading and cancelling existing orders is not (``MemberCaller``: a suspended clinic still reads and cancels).
★ Literal routes before ``/{order_id}``.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from app.auth.deps import MemberCaller, NewBusinessCaller, background_read, write_roles
from app.db import DbSession
from app.errors import ApiError
from app.idempotency import IdempotencyDep
from app.orders import alert_counts as alert_counts_service
from app.orders import service
from app.orders.schemas import CancelIn, LabChoiceLaterIn, OrderCreate, OrderCreated, OrderOut, OrderPage
from app.orders.states import Attention, OrderStatus  # noqa: F401 — documented in OpenAPI
from app.results.schemas import ResendIn

router = APIRouter(prefix="/api/v1", tags=["orders"])


@router.post("/orders", status_code=201, response_model=OrderCreated)
@write_roles("DOCTOR", "CLINIC_STAFF")
async def place_order(body: OrderCreate, caller: NewBusinessCaller, db: DbSession, idem: IdempotencyDep):
    """Place a lab order in a doctor's name. ``Idempotency-Key`` is REQUIRED: a retried request returns the same order
    (design §10). The answer holds ids and states only; read the order for its details."""
    if idem.key is None:
        raise ApiError(422, "IDEMPOTENCY_KEY_REQUIRED", "Send an Idempotency-Key header with every new order",
                       "Idempotency-Key")
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    order = await service.create_order(db, caller, body)
    return await idem.finish(201, service.created_out(order))


@router.get("/orders", response_model=OrderPage)
async def list_orders(caller: MemberCaller, db: DbSession,
                      status: list[OrderStatus] | None = Query(default=None),
                      attention: bool | None = Query(default=None, description="Only orders needing attention"),
                      critical: bool | None = Query(default=None, description="Only orders with a critical result "
                                                    "nobody has acknowledged yet (plan 04B)"),
                      limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0, le=10_000)):
    items, total = await service.list_orders(db, caller, statuses=status, attention=attention, limit=limit,
                                             offset=offset, critical=critical)
    return OrderPage(items=items, total=total, limit=limit, offset=offset)


class AlertCounts(BaseModel):
    """Plan WEB B3: counts only — no ids, no names."""
    critical_unacknowledged: int
    attention: int


@router.get("/orders/alert-counts", response_model=AlertCounts)
@background_read
async def alert_counts(caller: MemberCaller, db: DbSession):
    """For a page's background check (every 60 s): how many of the orders you can see have an unacknowledged critical
    result, and how many need attention — the totals of ``GET /orders?critical=true`` and ``?attention=true``. Patient-
    free, not audited, never a results read, and it does not keep a dashboard session alive."""
    return AlertCounts(**await alert_counts_service.clinic_counts(db, caller))


@router.get("/orders/{order_id}", response_model=OrderOut)
async def get_order(order_id: uuid.UUID, caller: MemberCaller, db: DbSession, request: Request):
    """The order (audited as a read). Plan WEB B7: ``open_flags`` lists every outstanding attention kind and
    ``viewer_actions`` what YOU may do with it; reading the order never reads its results (E-7)."""
    from app.orders.viewer import viewer_actions
    order = await service.visible_order(db, caller, order_id)
    await service.record_view(db, caller, order)
    out = await service.order_out(db, order)
    out.viewer_actions = await viewer_actions(db, caller, order, request.app)
    return out


class OrderSeq(BaseModel):
    """Plan WEB B7 (W-6): has the order changed? Patient-free."""
    event_seq: int
    critical_unacknowledged: bool


@router.get("/orders/{order_id}/seq", response_model=OrderSeq)
@background_read
async def order_seq(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    """For an open order page's background check (every 30 s): the order's event sequence (it grows with every event)
    and whether a critical result is unacknowledged. Your visibility as for ``GET /orders/{id}``; patient-free, not
    audited, never a results read, and it does not keep a dashboard session alive."""
    from app.results.service import has_open_alert
    order = await service.visible_order(db, caller, order_id)
    return OrderSeq(event_seq=order.event_seq, critical_unacknowledged=await has_open_alert(db, order.id))


@router.post("/orders/{order_id}/cancel", response_model=OrderOut)
@write_roles("DOCTOR", "CLINIC_STAFF")
async def cancel_order(order_id: uuid.UUID, body: CancelIn, caller: MemberCaller, db: DbSession):
    """Cancel before the sample is collected. The patient is told; the lab (if any) receives the event. A doctor acts
    only on orders in their own name, even when the clinic lets doctors see all its orders (round 3)."""
    order = await service.visible_order(db, caller, order_id, own_only=True)
    service.require_family_actor(caller, order, "cancelled the order")
    await service.lock_parties(db, order)
    order = await service.lock_order(db, order.id)
    await service.require_app_may_cancel(db, caller, order)      # review round 2 (H-3, H-4), under the order lock
    await service.cancel(db, order, actor=service.member_actor(caller), reason=body.reason, by_patient=False)
    await service.record_view(db, caller, order)  # the answer carries the patient's details: a read (round 2)
    return await service.order_out(db, order)


@router.post("/orders/{order_id}/lab-choice", response_model=OrderOut)
async def choose_lab(order_id: uuid.UUID, body: LabChoiceLaterIn, caller: MemberCaller, db: DbSession):
    """Plan 05 (P5-10): a FAMILY app records the patient side's choice of lab for an order it placed — while the order
    waits for a lab, or is at a lab that has not accepted it yet. ``X-Actor-Id`` (the person in the app) is required.
    The lab must be able to take every test now (409 LAB_CANNOT_RECEIVE otherwise)."""
    order = await service.choose_lab_for_family(db, caller, order_id, body.lab_id)
    await service.record_view(db, caller, order)
    return await service.order_out(db, order)


class LinkResent(BaseModel):
    sent: bool = True


@router.post("/orders/{order_id}/resend-link", status_code=202, response_model=LinkResent)
@write_roles("DOCTOR", "CLINIC_STAFF")
async def resend_link(order_id: uuid.UUID, caller: MemberCaller, db: DbSession, body: ResendIn | None = None):
    """Text the patient a NEW link for this order (the old one stops working): a CHOICE link while the order waits for
    its lab, a RESULT link once results exist (plan 04B; ``purpose`` optional, default from the state). At most
    ``ORDER_LINKS_PER_ORDER_PER_DAY`` links a day per order and ``PATIENT_LINKS_PER_PHONE_PER_DAY`` per phone, whatever
    the purpose; audited. A doctor only for orders in their own name. Nothing about the patient in the answer."""
    order = await service.visible_order(db, caller, order_id, own_only=True)
    service.require_family_actor(caller, order, "asked for the new link")
    await service.lock_parties(db, order)
    order = await service.lock_order(db, order.id)
    await service.resend_link(db, caller, order, body.purpose if body else None)
    return LinkResent()
