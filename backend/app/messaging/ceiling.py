"""Ceilings per PHONE across all orders and senders (plan 05, rulings P5-18 and P5-19; KNOWN-BUGS NB-017; owner decision
OD-4 pending).

★ ORDERS: at most ``ORDERS_PER_PHONE_PER_DAY`` orders to one phone in a rolling 24 hours (database clock), whoever
  sends them (clinics, EHRs, family apps), counted under a transaction advisory lock on the phone's digest — two
  concurrent orders cannot both slip under it. Above it: 429 ``TOO_MANY_ORDERS_FOR_PHONE``, nothing created.
★ TEXTS: rank before capping (DONT-DO #52). ESSENTIAL patient texts are always sent (and counted). ROUTINE ones above
  ``PATIENT_TEXTS_PER_PHONE_PER_DAY`` are HELD: not queued, and no new link is issued (the earlier link keeps working).
  Each hold is counted in ``phone_text_holds`` (per phone digest, per India date), and the next morning — from
  ``PHONE_SUMMARY_HOUR_IST`` India time — ONE summary text goes to the phone. OTP texts keep their own caps.
★ ABSOLUTE (DONT-DO #43): nothing a caller does — a new order, a resend, a fresh code, a new link — lowers a count.
★ Phones are never printed: the operator sees digests and counts (CLI ``phone-text-status``).
"""

from __future__ import annotations

import enum
import logging

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.errors import ApiError
from app.members.models import Channel
from app.messaging.models import MessageTemplate, OutgoingMessage, PhoneTextHold
from app.security import contacts, crypto

logger = logging.getLogger("app.messaging")


class TextClass(enum.StrEnum):
    ESSENTIAL = "ESSENTIAL"   # always sent: the patient must know (a link, a change of lab, results, a correction…)
    ROUTINE = "ROUTINE"       # may be held above the phone's daily ceiling (summed up the next morning)


M = MessageTemplate
#: Every patient-facing ORDER/RESULT text (never OTPs, never texts to doctors, admins, labs or members).
PATIENT_TEMPLATES: frozenset[MessageTemplate] = frozenset({
    M.ORDER_LINK, M.ORDER_SENT, M.ORDER_REMINDER, M.ORDER_CHOOSE_AGAIN, M.ORDER_CODE, M.ORDER_CANCELLED,
    M.ORDER_EXPIRED, M.ORDER_RECOLLECTION, M.ORDER_STALLED, M.ORDER_PAUSED, M.RESULT_READY, M.RESULT_CORRECTED,
    M.RESULT_OVERDUE, M.RESULT_WITHDRAWN, M.RESULT_NOT_PERFORMED, M.RESULT_UPDATED, M.CRITICAL_RESULT_PATIENT,
    M.PHONE_DAILY_SUMMARY,
})
#: Final review (Important 1): RESULT_UPDATED is NOT routine — it is the merged completion/correction notice (E-5), and on
#: an order with no doctor the patient is its only reader; holding it overnight would lose a correction.
_ALWAYS_ROUTINE = frozenset({M.ORDER_REMINDER, M.ORDER_STALLED, M.RESULT_OVERDUE})


def text_class(template: MessageTemplate, *, complete: bool = True, why: str | None = None) -> TextClass:
    """ROUTINE: reminder, stall, overdue, a PARTIAL result, "not accepted yet". Everything else a patient
    is texted is ESSENTIAL (order link, sent, code, choose again after a decline / release / no response /
    unavailable, cancelled, expired, recollection, paused, results complete, corrected, withdrawn, not performed,
    critical, the merged result update, the summary itself)."""
    if template in _ALWAYS_ROUTINE:
        return TextClass.ROUTINE
    if template == M.RESULT_READY and not complete:
        return TextClass.ROUTINE
    if template == M.ORDER_CHOOSE_AGAIN and why == "not_accepted":
        return TextClass.ROUTINE
    return TextClass.ESSENTIAL


async def _lock(db: AsyncSession, purpose: str, phone: str) -> list[str]:
    digests = contacts.phone_digests(phone)
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"{purpose}:{digests[0]}", 0))))
    return digests


def _day_ago():
    return func.now() - func.make_interval(0, 0, 0, 1)


async def texts_today(db: AsyncSession, phone: str) -> int:
    """Patient order/result texts queued to this phone in the last 24 hours (database clock; current + previous key)."""
    return (await db.execute(select(func.count()).select_from(OutgoingMessage).where(
        OutgoingMessage.template.in_(sorted(PATIENT_TEMPLATES)),
        OutgoingMessage.destination_digest.in_(contacts.phone_digests(phone)),
        OutgoingMessage.created_at > _day_ago()))).scalar_one()


async def _india_today(db: AsyncSession):
    from app.orders.family import india_today
    return await india_today(db)


async def allow_routine(db: AsyncSession, phone: str) -> bool:
    """True: the routine text may go. False: it is HELD — counted for the phone's morning summary."""
    digests = await _lock(db, "texts", phone)
    if await texts_today(db, phone) < get_settings().PATIENT_TEXTS_PER_PHONE_PER_DAY:
        return True
    today = await _india_today(db)
    done = (await db.execute(update(PhoneTextHold).where(
        PhoneTextHold.phone_digest.in_(digests), PhoneTextHold.held_on == today).values(
        held_count=PhoneTextHold.held_count + 1))).rowcount
    if not done:
        protected = contacts.protect_phone(phone)
        hf, ef = contacts.current_fingerprints()
        await db.execute(insert(PhoneTextHold).values(
            phone_digest=protected.digest, phone_encrypted=protected.encrypted, phone_mask=protected.mask,
            hmac_key_fp=hf, enc_key_fp=ef, held_on=today, held_count=1).on_conflict_do_update(
            constraint="uq_phone_text_holds_phone_day", set_={"held_count": PhoneTextHold.held_count + 1}))
    return False


async def check_order_ceiling(db: AsyncSession, phone: str) -> None:
    """P5-18: 429 when this phone already has ORDERS_PER_PHONE_PER_DAY orders in the last 24 hours (all senders)."""
    from app.orders.models import Order
    digests = await _lock(db, "orders", phone)
    placed = (await db.execute(select(func.count()).select_from(Order).where(
        Order.phone_digest.in_(digests), Order.created_at > _day_ago()))).scalar_one()
    if placed >= get_settings().ORDERS_PER_PHONE_PER_DAY:
        raise ApiError(429, "TOO_MANY_ORDERS_FOR_PHONE", "Too many lab orders for this phone number today. Try again "
                       "tomorrow.", "patient.phone")


async def send_morning_summaries(session: AsyncSession) -> int:
    """From PHONE_SUMMARY_HOUR_IST (India time): ONE summary per phone for its held texts of earlier India days, then
    those holds are stamped. ``FOR UPDATE SKIP LOCKED``: two sweeps at once never send twice. Returns phones texted."""
    from app.messaging import templates
    from app.messaging.service import queue_message
    hour = (await session.execute(select(func.extract("hour", func.timezone("Asia/Kolkata", func.now()))))).scalar_one()
    if hour < get_settings().PHONE_SUMMARY_HOUR_IST:
        return 0
    today = await _india_today(session)
    rows = list((await session.execute(select(PhoneTextHold).where(
        PhoneTextHold.held_on < today, PhoneTextHold.summary_sent_at.is_(None))
        .order_by(PhoneTextHold.held_on).with_for_update(skip_locked=True))).scalars())
    phones: dict[str, list[PhoneTextHold]] = {}
    for row in rows:
        phones.setdefault(crypto.decrypt(row.phone_encrypted), []).append(row)
    for phone, held in phones.items():
        await queue_message(session, template=MessageTemplate.PHONE_DAILY_SUMMARY, channel=Channel.SMS,
                            destination=phone, body=templates.phone_daily_summary())
        await session.execute(update(PhoneTextHold).where(PhoneTextHold.id.in_([h.id for h in held])).values(
            summary_sent_at=func.now()))
    if phones:
        logger.info("phone summaries sent: %d", len(phones))
    return len(phones)
