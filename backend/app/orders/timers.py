"""Order timers (design §4.3) — run by the worker every ``TIMER_SWEEP_SECONDS``; every value is configuration.

★ DATABASE CLOCK (DONT-DO #30): "is it due?" compares timestamps written by the database (``status_changed_at`` by the
  trigger, ``code_issued_at``/``created_at`` by now()) with the database's ``now()``. Tests move rows into the past.
★ ONE ORDER AT A TIME (round 1, I7): each order is handled in its own transaction under ``FOR UPDATE SKIP LOCKED``,
  with the condition re-checked under the lock, oldest due first. A failure is logged by order id and error class,
  counted on the order (``timer_failures``) and the sweep moves on. Round 2: after ``TIMER_MAX_FAILURES`` the order is
  flagged for the clinic (attention TIMER_FAILED), listed for the operator (``poisoned_orders``, CLI
  ``order-timer-status``) and tried again ``TIMER_RETRY_AFTER_MINUTES`` after its last failure — never dropped for
  good. Any status change clears the count.
★ ONCE PER WAIT: ``reminded_at`` / ``not_accepted_alerted_at`` / ``stall_alerted_at`` mark a wait as handled; every
  status change clears them (``service.transition``).
★ What each does:
    - waiting for the patient ≥ ORDER_REMINDER_AFTER_HOURS → one reminder (new link) + attention for the clinic —
      not while a "decide later" code is live (the patient chose to decide later, round 1 I2), not while the sender
      cannot send — the same ``sender_can_send`` check as the patient's page (the page says why; O-3, round 2);
    - waiting ≥ ORDER_EXPIRE_AFTER_HOURS → EXPIRED; with a live code, the code's own 7 days count (I2); and no order
      waits longer than ORDER_MAX_LIFETIME_HOURS from creation;
    - SENT, not accepted ≥ ORDER_ACCEPT_ALERT_AFTER_HOURS → one alert (patient may choose another lab; clinic flag);
      ≥ ORDER_SENT_RETURN_AFTER_HOURS → back to the patient's choice (LAB_DID_NOT_RESPOND);
    - ACCEPTED with no progress ≥ ORDER_ACCEPTED_STALL_AFTER_HOURS → clinic flag + patient message, never a cancel;
    - plan 04B: a critical result nobody acknowledged by its due time → the clinic's admins are texted, once
      (``results.critical.escalate``; due time = raise + CRITICAL_ESCALATE_AFTER_MINUTES, or at once when nothing
      reached the doctor);
    - plan 04B: SAMPLE_COLLECTED / IN_TESTING / REPORT_READY with no status change, report, not-performed mark or
      recollection for ≥ ORDER_RESULT_STALL_AFTER_HOURS → clinic flag, lab event + webhook, patient told; never a
      cancel (round 1: the clock restarts at every report — ``result_progress_at``);
    - captured message bodies that held a live secret → redacted after MESSAGE_SECRET_RETENTION_HOURS.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from sqlalchemy import and_, case, func, literal, or_, select, update

from app.config import get_settings
from app.db import SessionLocal
from app.errors import describe_exception
from app.members.models import Member
from app.messaging.models import MessageTemplate
from app.orders import service
from app.orders.models import Order
from app.orders.states import (
    AFTER_SAMPLE,
    AWAITING,
    REPORTABLE,
    Attention,
    EventKind,
    EventReason,
    OrderStatus,
    SendEnd,
)

logger = logging.getLogger("app.orders.timers")
BATCH = 100


def _ago(hours: float):
    return func.now() - func.make_interval(0, 0, 0, 0, 0, 0, hours * 3600)


async def _each(condition: list, due, act, *, on_failure=None) -> int:
    """Run ``act(session, order)`` for every order matching ``condition`` (oldest ``due`` first), one locked order per
    transaction; one order's failure never stops the others (round 1, I7). ``on_failure(session, order_id)``: a timer
    with its OWN failure counter (critical escalation, plan 04B round 1) — the order's shared counter is neither read
    nor touched for it."""
    healthy = _healthy() if on_failure is None else literal(True)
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
                if on_failure is None:
                    # Round 2 (data N-4): healthy BEFORE the act, so a flag the act derives (REPORT_OVERDUE) is not
                    # hidden behind TIMER_FAILED and then blanked.
                    order.timer_failures = 0
                    order.timer_failed_at = None
                acted = await act(session, order)
                if on_failure is None and order.attention == Attention.TIMER_FAILED:
                    await _reflag(session, order)      # round 3: a retry that worked clears the flag
            if acted is not False:  # False: looked at, nothing to do (e.g. a reminder held back while paused)
                done += 1
        except Exception as exc:  # ids and error classes only: never a value
            logger.error("order timer failed for order %s: %s", order_id, describe_exception(exc))
            if on_failure is not None:
                async with SessionLocal() as session, session.begin():
                    await on_failure(session, order_id)
                continue
            limit = get_settings().TIMER_MAX_FAILURES
            async with SessionLocal() as session, session.begin():
                await session.execute(update(Order).where(Order.id == order_id).values(
                    timer_failures=Order.timer_failures + 1, timer_failed_at=func.now(),
                    attention=case((Order.timer_failures + 1 >= limit,
                                    literal(Attention.TIMER_FAILED, type_=Order.__table__.c.attention.type)),
                                   else_=Order.attention)))
                # Round 2 (data N-4, ruling D-7): after the sample the flag is recomputed — TIMER_FAILED never hides an
                # open critical result (nor a correction or withdrawal waiting for review).
                order = await session.get(Order, order_id)
                if order is not None and order.status in AFTER_SAMPLE:
                    from app.results.service import recompute_attention
                    await recompute_attention(session, order)
    return done


async def _reflag(session, order: Order) -> None:
    """A retry worked: the TIMER_FAILED flag gives way — to the recomputed flag after the sample, else to none."""
    if order.status in AFTER_SAMPLE:
        from app.results.service import recompute_attention
        await recompute_attention(session, order)
    else:
        order.attention = None


def _healthy():
    """Not poisoned — or poisoned, but its backoff has passed (round 2: retried, never dropped)."""
    s = get_settings()
    return or_(Order.timer_failures < s.TIMER_MAX_FAILURES,
               Order.timer_failed_at <= func.now() - func.make_interval(0, 0, 0, 0, 0, 0,
                                                                        s.TIMER_RETRY_AFTER_MINUTES * 60))


async def poisoned_orders(session) -> list:
    """Ids of orders whose timers keep failing (for the operator; ids only)."""
    return list((await session.execute(select(Order.id).where(
        Order.timer_failures >= get_settings().TIMER_MAX_FAILURES).order_by(Order.timer_failed_at))).scalars())


async def _expire(session, order: Order) -> None:
    await service.transition(session, order, OrderStatus.EXPIRED, actor=service.SYSTEM_ACTOR,
                             reason=EventReason.NO_CHOICE_IN_TIME)
    await service.message_patient(session, order, MessageTemplate.ORDER_EXPIRED)


async def _remind(session, order: Order) -> bool | None:
    order.reminded_at = func.now()  # handled for this wait, sent or not
    if not await service.sender_can_send(session, order):
        return False  # round 2 (O-3): no "choose a lab" reminder while the sender cannot send; the page says why
    order.attention = Attention.AWAITING_PATIENT_TOO_LONG
    await session.flush()
    sent = await service.message_patient(session, order, MessageTemplate.ORDER_REMINDER)
    # Review round 1 (data M-1): a HELD reminder is recorded as held — the app never hears "reminder sent" for nothing.
    await service.record_event(session, order, kind=EventKind.REMINDER_SENT if sent else EventKind.REMINDER_HELD,
                               from_status=order.status, to_status=order.status, actor=service.SYSTEM_ACTOR)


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


async def _escalate(session, order: Order) -> bool:
    """Plan 04B (design §4.2a): an unacknowledged critical result past its window → the clinic's admins."""
    from app.results import critical
    return await critical.escalate(session, order)


async def _report_overdue(session, order: Order) -> None:
    """Plan 04B (ruling R4B-12): sample taken, no complete report in time → the clinic is flagged (unless a critical
    result is waiting, which keeps its own flag), the lab hears it (event + webhook; its view says "overdue") and the
    patient is told plainly. Never a cancel."""
    from app.results.service import recompute_attention
    order.stall_alerted_at = func.now()
    await session.flush()
    await recompute_attention(session, order)   # REPORT_OVERDUE, unless a critical result keeps its own flag
    await session.flush()
    await service.record_event(session, order, kind=EventKind.STALL_ALERT, from_status=order.status,
                               to_status=order.status, actor=service.SYSTEM_ACTOR,
                               reason=EventReason.NO_REPORT_IN_TIME, send_id=order.current_send_id,
                               lab_id=order.lab_member_id)
    lab = await session.get(Member, order.lab_member_id)
    await service.message_patient(session, order, MessageTemplate.RESULT_OVERDUE, lab=lab)


async def _merged_result_text(session, order: Order) -> None:
    """Round 3 (E-5): the ONE follow-up for result texts merged within the window — no new link (the earlier one opens
    the current results)."""
    order.result_text_due_at = None
    order.result_texted_at = func.now()
    await session.flush()
    lab = await session.get(Member, order.lab_member_id) if order.lab_member_id else None
    await service.message_patient(session, order, MessageTemplate.RESULT_UPDATED, lab=lab)


async def sweep() -> dict[str, int]:
    s = get_settings()
    waiting = Order.status.in_(sorted(AWAITING))
    no_code, code = Order.code_digest.is_(None), Order.code_digest.is_not(None)
    expired = await _each([waiting, or_(
        and_(no_code, Order.status_changed_at <= _ago(s.ORDER_EXPIRE_AFTER_HOURS)),
        and_(code, Order.code_issued_at <= _ago(s.ORDER_EXPIRE_AFTER_HOURS)),
        Order.created_at <= _ago(s.ORDER_MAX_LIFETIME_HOURS))], Order.status_changed_at, _expire)
    reminded = await _each([waiting, no_code, Order.reminded_at.is_(None),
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
    # Plan 04B: critical results nobody acknowledged (due time stamped by the database), then overdue results.
    from app.results.critical import count_failure, due_clause
    escalated = await _each([due_clause()], Order.status_changed_at, _escalate, on_failure=count_failure)
    # Round 1 (data I-2): the wait restarts at every report / not-performed / recollection, not only status changes.
    waited_since = func.greatest(Order.status_changed_at, func.coalesce(Order.result_progress_at,
                                                                        Order.status_changed_at))
    report_overdue = await _each([Order.status.in_(sorted(REPORTABLE)), Order.stall_alerted_at.is_(None),
                                  waited_since <= _ago(s.ORDER_RESULT_STALL_AFTER_HOURS)],
                                 waited_since, _report_overdue)
    result_texts = await _each([Order.result_text_due_at <= func.now()], Order.result_text_due_at,
                               _merged_result_text)
    from app.messaging.service import redact_old_secret_bodies
    redacted = 0
    try:
        async with SessionLocal() as session, session.begin():
            redacted = await redact_old_secret_bodies(session, s.MESSAGE_SECRET_RETENTION_HOURS)
    except Exception as exc:
        logger.error("message redaction failed: %s", describe_exception(exc))
    # Plan 05 (P5-19): yesterday's held routine texts → ONE summary per phone, from PHONE_SUMMARY_HOUR_IST (India).
    from app.messaging.ceiling import send_morning_summaries
    summaries = 0
    try:
        async with SessionLocal() as session, session.begin():
            summaries = await send_morning_summaries(session)
    except Exception as exc:
        logger.error("phone summaries failed: %s", describe_exception(exc))
    result = {"expired": expired, "reminded": reminded, "returned": returned, "not_accepted": not_accepted,
              "stalled": stalled, "escalated": escalated, "report_overdue": report_overdue,
              "result_texts": result_texts, "redacted": redacted, "summaries": summaries}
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
