"""Ceilings per (SENDER, PHONE) (plan 05, rulings P5-18 and P5-19; review round 1 ruling G-1; KNOWN-BUGS NB-017, NB-022;
owner decision OD-4 pending).

★ PER SENDER (G-1, security C-1): every count is per (sender member, phone). One sender's orders, links or texts never
  count against, hold back or refuse another sender's — a family app whose user types a stranger's phone cannot block
  that stranger's doctor. A text counts against the budget of the sender whose order caused it.
★ ORDERS (family apps only): at most ``ORDERS_PER_PHONE_PER_DAY`` orders from one family app to one phone in a rolling
  24 hours (database clock), cancelled ones included, counted under a transaction advisory lock on (app, phone) — two
  concurrent orders cannot both slip under it. Above it: 429 ``TOO_MANY_ORDERS_FOR_PHONE``, nothing created. A doctor's
  order (a clinic, or an EHR on a clinic's behalf) is NEVER refused by it.
★ TEXTS: rank before capping (DONT-DO #52). ESSENTIAL patient texts are always sent (and counted). Once a sender has
  queued ``PATIENT_TEXTS_PER_PHONE_PER_DAY`` patient texts of ANY kind to a phone in 24 hours, its ROUTINE ones are HELD:
  not queued, and no new link is issued (the earlier link keeps working). Each hold is counted in ``phone_text_holds``
  (per sender, phone digest and India date), and from ``PHONE_SUMMARY_HOUR_IST`` India time the next day ONE summary per
  (sender, phone) goes out. OTP texts keep their own caps. The first text carrying an order's results link is never
  routine (G-2).
★ ABSOLUTE (DONT-DO #43): nothing a caller does — a new order, a resend, a fresh code, a new link — lowers a count.
★ Phones are never printed: the operator sees digests and counts (CLI ``phone-text-status``, ``cancelled-order-status``).
★ ONE BAD ROW NEVER STOPS THE SWEEP (G-9, DONT-DO #41): a hold row that cannot be read is stamped ``unreadable_at``,
  logged as id + error class, listed for the operator and skipped.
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


async def _lock(db: AsyncSession, purpose: str, sender_id, phone: str) -> list[str]:
    digests = contacts.phone_digests(phone)
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"{purpose}:{sender_id}:{digests[0]}",
                                                                            0))))
    return digests


def _day_ago():
    return func.now() - func.make_interval(0, 0, 0, 1)


async def texts_today(db: AsyncSession, phone: str, sender_id) -> int:
    """Patient order/result texts this SENDER's orders caused to this phone in the last 24 hours (database clock;
    current + previous key)."""
    return (await db.execute(select(func.count()).select_from(OutgoingMessage).where(
        OutgoingMessage.template.in_(sorted(PATIENT_TEMPLATES)),
        OutgoingMessage.destination_digest.in_(contacts.phone_digests(phone)),
        OutgoingMessage.sender_member_id == sender_id,
        OutgoingMessage.created_at > _day_ago()))).scalar_one()


async def _india_today(db: AsyncSession):
    from app.orders.family import india_today
    return await india_today(db)


async def allow_routine(db: AsyncSession, phone: str, sender_id) -> bool:
    """True: the routine text may go. False: it is HELD — counted for the (sender, phone) morning summary."""
    digests = await _lock(db, "texts", sender_id, phone)
    if await texts_today(db, phone, sender_id) < get_settings().PATIENT_TEXTS_PER_PHONE_PER_DAY:
        return True
    today = await _india_today(db)
    done = (await db.execute(update(PhoneTextHold).where(
        PhoneTextHold.sender_member_id == sender_id, PhoneTextHold.phone_digest.in_(digests),
        PhoneTextHold.held_on == today).values(held_count=PhoneTextHold.held_count + 1))).rowcount
    if not done:
        protected = contacts.protect_phone(phone)
        hf, ef = contacts.current_fingerprints()
        await db.execute(insert(PhoneTextHold).values(
            sender_member_id=sender_id, phone_digest=protected.digest, phone_encrypted=protected.encrypted,
            phone_mask=protected.mask, hmac_key_fp=hf, enc_key_fp=ef, held_on=today, held_count=1
        ).on_conflict_do_update(constraint="uq_phone_text_holds_sender_phone_day",
                                set_={"held_count": PhoneTextHold.held_count + 1}))
    return False


def order_ceiling_query(sender_id, digests: list[str]):
    """The count ``check_order_ceiling`` runs (index ``ix_orders_sender_phone_created``, G-8): every order of this
    sender to this phone in the last 24 hours, whatever its status (cancelled ones count: G-1)."""
    from app.orders.models import Order
    return select(func.count()).select_from(Order).where(
        Order.sender_member_id == sender_id, Order.phone_digest.in_(digests), Order.created_at > _day_ago())


async def check_order_ceiling(db: AsyncSession, phone: str, sender_id) -> None:
    """P5-18 / G-1: 429 when this family app already sent ORDERS_PER_PHONE_PER_DAY orders to this phone in the last 24
    hours. Never called for a doctor's order."""
    digests = await _lock(db, "orders", sender_id, phone)
    placed = (await db.execute(order_ceiling_query(sender_id, digests))).scalar_one()
    if placed >= get_settings().ORDERS_PER_PHONE_PER_DAY:
        raise ApiError(429, "TOO_MANY_ORDERS_FOR_PHONE", "Too many lab orders from your app for this phone number "
                       "today. Try again tomorrow.", "patient.phone")


#: How many hold rows one sweep reads at most (the rest wait for the next sweep).
SUMMARY_BATCH = 500


async def send_morning_summaries(session: AsyncSession) -> int:
    """From PHONE_SUMMARY_HOUR_IST (India time): ONE summary per (sender, phone) for its held texts of earlier India
    days, then those holds are stamped. ``FOR UPDATE SKIP LOCKED``: two sweeps at once never send twice. A row that
    cannot be read is stamped ``unreadable_at`` and skipped (G-9). Returns how many summaries went out."""
    from app.errors import describe_exception
    from app.members.models import AppKind, Member
    from app.messaging import templates
    from app.messaging.service import queue_message
    hour = (await session.execute(select(func.extract("hour", func.timezone("Asia/Kolkata", func.now()))))).scalar_one()
    if hour < get_settings().PHONE_SUMMARY_HOUR_IST:
        return 0
    today = await _india_today(session)
    rows = list((await session.execute(select(PhoneTextHold).where(
        PhoneTextHold.held_on < today, PhoneTextHold.summary_sent_at.is_(None), PhoneTextHold.unreadable_at.is_(None))
        .order_by(PhoneTextHold.held_on, PhoneTextHold.id).limit(SUMMARY_BATCH)
        .with_for_update(skip_locked=True))).scalars())
    groups: dict[tuple, list[PhoneTextHold]] = {}
    for row in rows:
        try:
            phone = crypto.decrypt(row.phone_encrypted)
            if row.sender_member_id is None:
                raise ValueError("a hold without a sender")
        except Exception as exc:  # one bad row never stops the others (DONT-DO #41): id + error class only
            logger.error("phone summary skipped unreadable hold %s: %s", row.id, describe_exception(exc))
            await session.execute(update(PhoneTextHold).where(PhoneTextHold.id == row.id).values(
                unreadable_at=func.now()))
            continue
        groups.setdefault((row.sender_member_id, phone), []).append(row)
    for (sender_id, phone), held in groups.items():
        sender = await session.get(Member, sender_id)
        family = sender is not None and sender.app_kind == AppKind.PHR
        await queue_message(session, template=MessageTemplate.PHONE_DAILY_SUMMARY, channel=Channel.SMS,
                            destination=phone, body=templates.phone_daily_summary(family=family),
                            sender_member_id=sender_id)
        await session.execute(update(PhoneTextHold).where(PhoneTextHold.id.in_([h.id for h in held])).values(
            summary_sent_at=func.now()))
    if groups:
        logger.info("phone summaries sent: %d", len(groups))
    return len(groups)
