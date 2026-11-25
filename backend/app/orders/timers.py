"""Order timers (design §4.3) — run by the worker every ``TIMER_SWEEP_SECONDS``; every value is configuration.

★ DATABASE CLOCK (DONT-DO #30): "is it due?" compares timestamps written by the database (``status_changed_at`` by the
  trigger, ``code_issued_at``/``created_at`` by now()) with the database's ``now()``. Tests move rows into the past.
★ ONE ORDER AT A TIME (round 1, I7): each order is handled in its own transaction under ``FOR UPDATE SKIP LOCKED``,
  with the condition re-checked under the lock, oldest due first. A failure is logged by order id and error class,
  counted on the order (``timer_failures``) and the sweep moves on; after ``TIMER_MAX_FAILURES`` the order is skipped
  (and stays visible to support by that count) instead of failing every sweep.
★ ONCE PER WAIT: ``reminded_at`` / ``not_accepted_alerted_at`` / ``stall_alerted_at`` mark a wait as handled; every
  status change clears them (``service.transition``).
★ What each does:
    - waiting for the patient ≥ ORDER_REMINDER_AFTER_HOURS → one reminder (new link) + attention for the clinic —
      not while a "decide later" code is live (the patient chose to decide later, round 1 I2), not while the sender
      cannot send (the patient is told on the page instead, O-3);
    - waiting ≥ ORDER_EXPIRE_AFTER_HOURS → EXPIRED; with a live code, the code's own 7 days count (I2); and no order
      waits longer than ORDER_MAX_LIFETIME_HOURS from creation;
    - SENT, not accepted ≥ ORDER_ACCEPT_ALERT_AFTER_HOURS → one alert (patient may choose another lab; clinic flag);
      ≥ ORDER_SENT_RETURN_AFTER_HOURS → back to the patient's choice (LAB_DID_NOT_RESPOND);
    - ACCEPTED with no progress ≥ ORDER_ACCEPTED_STALL_AFTER_HOURS → clinic flag + patient message, never a cancel;
    - captured message bodies that held a live secret → redacted after MESSAGE_SECRET_RETENTION_HOURS.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from sqlalchemy import and_, exists, func, or_, select, update

from app.config import get_settings
from app.db import SessionLocal
from app.errors import describe_exception
from app.members.models import Member
from app.messaging.models import MessageTemplate
from app.orders import service
from app.orders.models import Order
from app.orders.states import AWAITING, Attention, EventKind, EventReason, OrderStatus, SendEnd

logger = logging.getLogger("app.orders.timers")
BATCH = 100


def _ago(hours: float):
    return func.now() - func.make_interval(0, 0, 0, 0, 0, 0, hours * 3600)


async def _each(condition: list, due, act) -> int:
    """Run ``act(session, order)`` for every order matching ``condition`` (oldest ``due`` first), one locked order per
    transaction; one order's failure never stops the others (round 1, I7)."""
    healthy = Order.timer_failures < get_settings().TIMER_MAX_FAILURES
    async with SessionLocal() as session:
        ids = (await session.execute(select(Order.id).where(*condition, healthy).order_by(due, Order.id)
                                     .limit(BATCH))).scalars().all()
    done = 0
    for order_id in ids:
        try:
            async with SessionLocal() as session, session.begin():
                order = (await session.execute(select(Order).where(Order.id == order_id, *condition, healthy)
                                               .with_for_update(skip_locked=True))).scalar_one_or_none()
                if order is None:  # no longer due, or someone else is handling it
                    continue
                await act(session, order)
                order.timer_failures = 0
            done += 1
        except Exception as exc:  # ids and error classes only: never a value
            logger.error("order timer failed for order %s: %s", order_id, describe_exception(exc))
            async with SessionLocal() as session, session.begin():
                await session.execute(update(Order).where(Order.id == order_id)
                                      .values(timer_failures=Order.timer_failures + 1))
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
    await service.message_patient(session, order, MessageTemplate.ORDER_CHOOSE_AGAIN, lab=lab, why="not_accepted")


async def _return(session, order: Order) -> None:
    lab = await session.get(Member, order.lab_member_id)
    await service.leave_lab(session, order, actor=service.SYSTEM_ACTOR, reason=EventReason.LAB_DID_NOT_RESPOND,
                            end=SendEnd.LAB_DID_NOT_RESPOND)
    order.attention = Attention.LAB_DID_NOT_RESPOND
    await session.flush()
    await service.message_patient(session, order, MessageTemplate.ORDER_CHOOSE_AGAIN, lab=lab, why="did_not_respond")


async def _stall(session, order: Order) -> None:
    order.stall_alerted_at = func.now()
    order.attention = Attention.ACCEPTED_NO_PROGRESS
    await session.flush()
    await service.record_event(session, order, kind=EventKind.STALL_ALERT, from_status=order.status,
                               to_status=order.status, actor=service.SYSTEM_ACTOR, send_id=order.current_send_id,
                               lab_id=order.lab_member_id)
    lab = await session.get(Member, order.lab_member_id)
    await service.message_patient(session, order, MessageTemplate.ORDER_STALLED, lab=lab)


def _sender_paused():
    """The sender or the order's clinic is suspended: no reminders (round 1, O-3; the patient page says why)."""
    return exists(select(Member.id).where(Member.id.in_([Order.sender_member_id, Order.clinic_member_id]),
                                          Member.suspended_at.is_not(None)))


async def sweep() -> dict[str, int]:
    s = get_settings()
    waiting = Order.status.in_(sorted(AWAITING))
    no_code, code = Order.code_digest.is_(None), Order.code_digest.is_not(None)
    expired = await _each([waiting, or_(
        and_(no_code, Order.status_changed_at <= _ago(s.ORDER_EXPIRE_AFTER_HOURS)),
        and_(code, Order.code_issued_at <= _ago(s.ORDER_EXPIRE_AFTER_HOURS)),
        Order.created_at <= _ago(s.ORDER_MAX_LIFETIME_HOURS))], Order.status_changed_at, _expire)
    reminded = await _each([waiting, no_code, Order.reminded_at.is_(None), ~_sender_paused(),
                            Order.status_changed_at <= _ago(s.ORDER_REMINDER_AFTER_HOURS)],
                           Order.status_changed_at, _remind)
    sent = Order.status == OrderStatus.SENT
    returned = await _each([sent, Order.status_changed_at <= _ago(s.ORDER_SENT_RETURN_AFTER_HOURS)],
                           Order.status_changed_at, _return)
    not_accepted = await _each([sent, Order.not_accepted_alerted_at.is_(None),
                                Order.status_changed_at <= _ago(s.ORDER_ACCEPT_ALERT_AFTER_HOURS)],
                               Order.status_changed_at, _alert)
    stalled = await _each([Order.status == OrderStatus.ACCEPTED, Order.stall_alerted_at.is_(None),
                           Order.status_changed_at <= _ago(s.ORDER_ACCEPTED_STALL_AFTER_HOURS)],
                          Order.status_changed_at, _stall)
    from app.messaging.service import redact_old_secret_bodies
    redacted = 0
    try:
        async with SessionLocal() as session, session.begin():
            redacted = await redact_old_secret_bodies(session, s.MESSAGE_SECRET_RETENTION_HOURS)
    except Exception as exc:
        logger.error("message redaction failed: %s", describe_exception(exc))
    result = {"expired": expired, "reminded": reminded, "returned": returned, "not_accepted": not_accepted,
              "stalled": stalled, "redacted": redacted}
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
