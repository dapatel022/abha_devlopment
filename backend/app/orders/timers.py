"""Order timers (design §4.3) — run by the worker every ``TIMER_SWEEP_SECONDS``; values are configuration.

★ DATABASE CLOCK (DONT-DO #30): every "is it due?" compares ``orders.status_changed_at`` (stamped by the database's
  trigger) with the database's ``now()``. Tests move rows into the past instead of moving a clock.
★ IDEMPOTENT: each order is handled in its own short transaction under ``FOR UPDATE SKIP LOCKED``, and the condition is
  re-checked under the lock; ``reminded_at`` / ``not_accepted_alerted_at`` mark that this wait was already handled.
  Both are cleared by every status change (``service.transition``), so a new wait gets its own reminder.
★ What each does:
    - waiting for the patient ≥ ORDER_REMINDER_AFTER_HOURS → one reminder (new link) + attention for the clinic;
    - waiting ≥ ORDER_EXPIRE_AFTER_HOURS → EXPIRED (the patient is told);
    - SENT, not accepted ≥ ORDER_ACCEPT_ALERT_AFTER_HOURS → one alert to the patient (who may choose another lab) +
      attention for the clinic + an event to the lab. A SENT order never expires by itself (the lab may still accept).
    - captured message bodies that held a live secret → redacted after MESSAGE_SECRET_RETENTION_HOURS (ruling M-2).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from sqlalchemy import func, select

from app.config import get_settings
from app.db import SessionLocal
from app.errors import describe_exception
from app.members.models import Member
from app.messaging.models import MessageTemplate
from app.orders import service
from app.orders.models import Order
from app.orders.states import AWAITING, Attention, EventKind, EventReason, OrderStatus

logger = logging.getLogger("app.orders.timers")
BATCH = 100


def _older_than(hours: float):
    return Order.status_changed_at <= func.now() - func.make_interval(0, 0, 0, 0, 0, 0, hours * 3600)


async def _each(condition, act) -> int:
    """Run ``act(session, order)`` for every order matching ``condition``, one locked order per transaction."""
    async with SessionLocal() as session:
        ids = (await session.execute(select(Order.id).where(*condition).limit(BATCH))).scalars().all()
    done = 0
    for order_id in ids:
        async with SessionLocal() as session, session.begin():
            order = (await session.execute(select(Order).where(Order.id == order_id, *condition)
                                           .with_for_update(skip_locked=True))).scalar_one_or_none()
            if order is not None:  # still due, and nobody else is handling it
                await act(session, order)
                done += 1
    return done


async def _expire(session, order: Order) -> None:
    await service.transition(session, order, OrderStatus.EXPIRED, actor=service.SYSTEM_ACTOR,
                             reason=EventReason.NO_CHOICE_IN_TIME)
    await service.message_patient(session, order, MessageTemplate.ORDER_EXPIRED)


async def _remind(session, order: Order) -> None:
    order.reminded_at = func.now()
    order.attention = Attention.AWAITING_PATIENT_TOO_LONG
    await session.flush()
    await service.record_event(session, order, kind=EventKind.REMINDER_SENT, from_status=order.status,
                               to_status=order.status, actor=service.SYSTEM_ACTOR)
    await service.message_patient(session, order, MessageTemplate.ORDER_REMINDER)


async def _alert(session, order: Order) -> None:
    order.not_accepted_alerted_at = func.now()
    order.attention = Attention.NOT_ACCEPTED_IN_TIME
    await session.flush()
    await service.record_event(session, order, kind=EventKind.NOT_ACCEPTED_ALERT, from_status=order.status,
                               to_status=order.status, actor=service.SYSTEM_ACTOR,
                               reason=EventReason.NOT_ACCEPTED_IN_TIME, send_id=order.current_send_id,
                               lab_id=order.lab_member_id)
    lab = await session.get(Member, order.lab_member_id)
    await service.message_patient(session, order, MessageTemplate.ORDER_CHOOSE_AGAIN, lab=lab, not_accepted=True)


async def sweep() -> dict[str, int]:
    s = get_settings()
    waiting = Order.status.in_(sorted(AWAITING))
    expired = await _each([waiting, _older_than(s.ORDER_EXPIRE_AFTER_HOURS)], _expire)
    reminded = await _each([waiting, Order.reminded_at.is_(None), _older_than(s.ORDER_REMINDER_AFTER_HOURS)],
                           _remind)
    not_accepted = await _each([Order.status == OrderStatus.SENT, Order.not_accepted_alerted_at.is_(None),
                                _older_than(s.ORDER_ACCEPT_ALERT_AFTER_HOURS)], _alert)
    from app.messaging.service import redact_old_secret_bodies
    async with SessionLocal() as session, session.begin():
        redacted = await redact_old_secret_bodies(session, s.MESSAGE_SECRET_RETENTION_HOURS)
    result = {"expired": expired, "reminded": reminded, "not_accepted": not_accepted, "redacted": redacted}
    if any(result.values()):
        logger.info("order timers: %s", result)
    return result


async def run(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await sweep()
        except Exception as exc:  # keep the worker alive; the next sweep retries
            logger.error("order timer sweep failed: %s", describe_exception(exc))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=get_settings().TIMER_SWEEP_SECONDS)

