"""Ceilings per (SENDER, CLINIC, PHONE) (plan 05, rulings P5-18 and P5-19; review round 1 G-1; review round 2 H-1, H-4;
KNOWN-BUGS NB-017, NB-022; owner decision OD-4 pending).

★ PER SENDER (G-1, security C-1): every count is per (sender member, phone) — and per CLINIC for an EHR app's orders
  (H-1: two clinics behind one EHR never use up, hold or refuse each other's). One sender's orders, links or texts never
  count against, hold back or refuse another sender's. A text counts against the budget of the sender whose order
  caused it. (A family app has no clinic: its key is (app, NULL, phone); a clinic's own: (clinic, clinic, phone).)
★ ORDERS (family apps only): at most ``ORDERS_PER_PHONE_PER_DAY`` orders from one family app to one phone in a rolling
  24 hours (database clock), cancelled ones included, counted under a transaction advisory lock on (app, phone) — two
  concurrent orders cannot both slip under it. Above it: 429 ``TOO_MANY_ORDERS_FOR_PHONE``, nothing created. A doctor's
  order (a clinic, or an EHR on a clinic's behalf) is NEVER refused by it.
★ THE APP'S OWN ACTIONS (H-4, review round 3 J-1/J-2): texts a FAMILY APP's own actions cause (order link, code,
  "sent to", cancelled — ``outgoing_messages.app_action``) are at most ``APP_TEXTS_PER_PHONE_PER_DAY`` per (app, phone)
  in 24 hours. A create, a CHOICE resend or a lab choice that would exceed it is REFUSED (429
  ``TOO_MANY_TEXTS_FOR_PHONE``) before anything is stored or sent. A CANCEL is never refused: at the budget it goes
  through without its text (order event TEXT_SUPPRESSED). Texts the lab, a timer, results or the phone holder (a code
  they ask for) cause never count and are never refused; a RESULTS link resend is neither counted nor refused.
★ TEXTS: rank before capping (DONT-DO #52). ESSENTIAL patient texts are always sent (and counted). Once a sender has
  queued ``PATIENT_TEXTS_PER_PHONE_PER_DAY`` patient texts of ANY kind to a phone in 24 hours, its ROUTINE ones are HELD:
  not queued, and no new link is issued (the earlier link keeps working). Each hold is counted in ``phone_text_holds``
  (per sender, clinic, phone digest and India date), and from ``PHONE_SUMMARY_HOUR_IST`` India time the next day ONE
  summary per (sender, clinic, phone) goes out — never two on one India day, however the rows fall into batches (data
  M-1). OTP texts keep their own caps. The first text carrying an order's results link is never routine (G-2).
★ ABSOLUTE (DONT-DO #43): nothing a caller does — a new order, a resend, a fresh code, a new link — lowers a count.
★ Phones are never printed: the operator sees digests and counts (CLI ``phone-text-status``, ``cancelled-order-status``).
★ ONE BAD ROW OR GROUP NEVER STOPS THE SWEEP, AND NOTHING IS LOST FOR GOOD BY A PASSING ERROR (G-9, data M-7; review
  round 3 J-8, DONT-DO #41): ONE sweep at a time (a transaction-level advisory lock; a second sweep skips at once).
  A row is stamped ``unreadable_at`` (a transaction-local mark the trigger checks, data M-6) only when it is truly
  corrupt: its key IS loaded and it still cannot be decrypted (or it names no sender). A row on a key this process has
  not loaded is left alone, counted and reported ("key not available") and retried. A group whose summary fails for any
  other reason is left unstamped with its attempt counted, retried on later sweeps, and stamped only after
  ``MAX_SUMMARY_ATTEMPTS``. The OWNER can clear a stamp (``python -m app.cli clear-unreadable-holds``, audited).
"""

from __future__ import annotations

import enum
import logging

from sqlalchemy import Date, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.errors import ApiError
from app.members.models import Channel
from app.messaging.models import MessageTemplate, OutgoingMessage, PhoneTextHold, PhoneTextHoldOrder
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
    M.PHONE_DAILY_SUMMARY, M.PATIENT_NEW_LINK,
})
#: Plan WEB task B1a (W-3): patient texts the PATIENT asked for — they name their sender (the database requires it) but
#: never count toward the sender's routine-text ceiling (``texts_today``): a patient asking for their own link must
#: never hold back the clinic's or the app's texts to that phone. They have their own per-order limits (self_link).
PATIENT_REQUESTED: frozenset[MessageTemplate] = frozenset({M.PATIENT_NEW_LINK})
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


#: Review round 2 (H-4): the templates a family app's OWN actions send (create, resend, lab choice, cancel). Since
#: review round 3 (J-2) the budget counts the texts MARKED as the app's action (``app_action``), so a code the phone
#: holder asks for (also ORDER_CODE) never counts; lab, timer and result texts are never marked.
APP_ACTION_TEMPLATES: frozenset[MessageTemplate] = frozenset({M.ORDER_LINK, M.ORDER_CODE, M.ORDER_SENT,
                                                              M.ORDER_CANCELLED})


async def _lock(db: AsyncSession, purpose: str, sender_id, phone: str, clinic_id=None) -> list[str]:
    digests = contacts.phone_digests(phone)
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(
        f"{purpose}:{sender_id}:{clinic_id}:{digests[0]}", 0))))
    return digests


def _day_ago():
    return func.now() - func.make_interval(0, 0, 0, 1)


async def texts_today(db: AsyncSession, phone: str, sender_id, clinic_id=None) -> int:
    """Patient order/result texts this SENDER's orders (for this CLINIC, H-1) caused to this phone in the last 24 hours
    (database clock; current + previous key) — never the texts the patient asked for (``PATIENT_REQUESTED``, W-3)."""
    return (await db.execute(select(func.count()).select_from(OutgoingMessage).where(
        OutgoingMessage.template.in_(sorted(PATIENT_TEMPLATES - PATIENT_REQUESTED)),
        OutgoingMessage.destination_digest.in_(contacts.phone_digests(phone)),
        OutgoingMessage.sender_member_id == sender_id,
        OutgoingMessage.clinic_member_id.is_not_distinct_from(clinic_id),
        OutgoingMessage.created_at > _day_ago()))).scalar_one()


async def app_may_text(db: AsyncSession, phone: str, app_id, texts: int) -> bool:
    """H-4 / J-1: may this family app's own action send ``texts`` more texts to this phone without going above
    ``APP_TEXTS_PER_PHONE_PER_DAY`` (24 hours, database clock)? Counts only the texts marked as the app's own action
    (J-2). Takes the lock the routine-text ceiling takes, held until the transaction ends, so two actions cannot both
    slip under it."""
    if texts <= 0:
        return True
    digests = await _lock(db, "texts", app_id, phone)
    sent = (await db.execute(select(func.count()).select_from(OutgoingMessage).where(
        OutgoingMessage.app_action.is_(True), OutgoingMessage.destination_digest.in_(digests),
        OutgoingMessage.sender_member_id == app_id, OutgoingMessage.clinic_member_id.is_(None),
        OutgoingMessage.created_at > _day_ago()))).scalar_one()
    return sent + texts <= get_settings().APP_TEXTS_PER_PHONE_PER_DAY


async def check_app_text_budget(db: AsyncSession, phone: str, app_id, texts: int, *,
                                link_works: bool | None = None) -> None:
    """H-4: 429 when the action would take the app above its budget. Call BEFORE anything is stored. Review round 3
    (J-2): the refusal never claims a link that does not exist — ``link_works`` True / False for an order (does a CHOICE
    link still open it?), None for a new order."""
    if await app_may_text(db, phone, app_id, texts):
        return
    tail = {True: " The link already sent for this order still works.",
            False: " This order has no working link on that phone now; the app shows its status.",
            None: ""}[link_works]
    raise ApiError(429, "TOO_MANY_TEXTS_FOR_PHONE", "Your app has caused too many texts to this phone number today. "
                   f"Nothing was done; try again tomorrow.{tail}", "patient.phone")


async def _india_today(db: AsyncSession):
    from app.orders.family import india_today
    return await india_today(db)


async def allow_routine(db: AsyncSession, phone: str, sender_id, clinic_id=None, *, order_id=None) -> bool:
    """True: the routine text may go. False: it is HELD — counted for the (sender, clinic, phone) morning summary, and
    (review round 3, J-3) the order it was about recorded, so the summary can give that order an instruction that works."""
    digests = await _lock(db, "texts", sender_id, phone, clinic_id)
    if await texts_today(db, phone, sender_id, clinic_id) < get_settings().PATIENT_TEXTS_PER_PHONE_PER_DAY:
        return True
    today = await _india_today(db)
    hold_id = (await db.execute(update(PhoneTextHold).where(
        PhoneTextHold.sender_member_id == sender_id, PhoneTextHold.clinic_member_id.is_not_distinct_from(clinic_id),
        PhoneTextHold.phone_digest.in_(digests), PhoneTextHold.held_on == today)
        .values(held_count=PhoneTextHold.held_count + 1).returning(PhoneTextHold.id))).scalars().first()
    if hold_id is None:
        protected = contacts.protect_phone(phone)
        hf, ef = contacts.current_fingerprints()
        hold_id = (await db.execute(insert(PhoneTextHold).values(
            sender_member_id=sender_id, clinic_member_id=clinic_id, phone_digest=protected.digest,
            phone_encrypted=protected.encrypted, phone_mask=protected.mask, hmac_key_fp=hf, enc_key_fp=ef,
            held_on=today, held_count=1
        ).on_conflict_do_update(constraint="uq_phone_text_holds_sender_phone_day",
                                set_={"held_count": PhoneTextHold.held_count + 1})
            .returning(PhoneTextHold.id))).scalar_one()
    if order_id is not None:
        await db.execute(insert(PhoneTextHoldOrder).values(hold_id=hold_id, order_id=order_id)
                         .on_conflict_do_nothing())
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
#: Review round 3 (J-8): a group whose summary fails this many times is stamped unreadable (and reported).
MAX_SUMMARY_ATTEMPTS = 5
#: Review round 3 (J-8): one summary sweep at a time (transaction-level advisory lock; "PHSU").
SUMMARY_SWEEP_LOCK = 0x50485355


def loaded_encryption_fingerprints() -> set[str]:
    """Review round 3 (J-8): the encryption keys THIS process can decrypt with (current and previous)."""
    s = get_settings()
    return {crypto.key_fingerprint(k) for k in (s.PII_ENCRYPTION_KEY, s.PII_ENCRYPTION_KEY_PREVIOUS) if k}


async def _stamp_unreadable(session: AsyncSession, row_ids: list, why: Exception | str) -> int:
    """Data M-6 / M-7: stamp rows the sweep cannot use — the database accepts the stamp only with this transaction's
    mark naming the row. A failure to stamp is logged, never raised (one row never stops the sweep). Returns how many
    were stamped."""
    from app.errors import describe_exception
    stamped = 0
    reason = why if isinstance(why, str) else describe_exception(why)
    for row_id in row_ids:
        logger.error("phone summary skipped unreadable hold %s: %s", row_id, reason)
        try:
            async with session.begin_nested():
                await session.execute(select(func.set_config("app.unreadable_hold", str(row_id), True)))
                await session.execute(update(PhoneTextHold).where(PhoneTextHold.id == row_id).values(
                    unreadable_at=func.now()))
            stamped += 1
        except Exception as exc:
            logger.error("phone summary could not mark hold %s unreadable: %s", row_id, describe_exception(exc))
    return stamped


async def _failed_attempt(session: AsyncSession, row_ids: list, why: Exception) -> int:
    """Review round 3 (J-8): a group's summary failed (a deadlock, a database error, a failed queue insert…) — the rows
    stay unstamped with one more attempt counted, so a later sweep retries them; only the MAX_SUMMARY_ATTEMPTS-th
    failure stamps them (reported). Returns how many were stamped."""
    from app.errors import describe_exception
    logger.error("phone summary failed for %d held-text row(s) (%s); retried on a later sweep: %s", len(row_ids),
                 ", ".join(str(r) for r in row_ids), describe_exception(why))
    try:
        async with session.begin_nested():
            attempts = list((await session.execute(update(PhoneTextHold).where(PhoneTextHold.id.in_(row_ids)).values(
                summary_attempts=PhoneTextHold.summary_attempts + 1).returning(PhoneTextHold.summary_attempts))
                ).scalars())
    except Exception as exc:
        logger.error("phone summary could not count the failed attempt: %s", describe_exception(exc))
        return 0
    if attempts and max(attempts) >= MAX_SUMMARY_ATTEMPTS:
        return await _stamp_unreadable(session, row_ids, f"gave up after {MAX_SUMMARY_ATTEMPTS} failed attempts "
                                                         f"({describe_exception(why)})")
    return 0


async def _summarised_today(session: AsyncSession, sender_id, clinic_id, phone: str, today) -> bool:
    """Data M-1: this (sender, clinic, phone) already got its summary on this India day (another batch, another sweep)."""
    return (await session.execute(select(OutgoingMessage.id).where(
        OutgoingMessage.template == MessageTemplate.PHONE_DAILY_SUMMARY,
        OutgoingMessage.destination_digest.in_(contacts.phone_digests(phone)),
        OutgoingMessage.sender_member_id == sender_id,
        OutgoingMessage.clinic_member_id.is_not_distinct_from(clinic_id),
        func.timezone("Asia/Kolkata", OutgoingMessage.created_at).cast(Date) == today).limit(1))).first() is not None


async def _summary_body(session: AsyncSession, sender, row_ids: list) -> str:
    """Review round 3 (J-3): the summary's words — each order the held texts were about, in its state NOW."""
    from app.members.models import AppKind
    from app.messaging import templates
    from app.orders.family import app_display
    from app.orders.service import summary_lines
    order_ids = list((await session.execute(select(PhoneTextHoldOrder.order_id).where(
        PhoneTextHoldOrder.hold_id.in_(row_ids)).distinct())).scalars())
    lines, more = await summary_lines(session, order_ids)
    family = sender is not None and sender.app_kind == AppKind.PHR
    return templates.phone_daily_summary(lines, more=more, app=app_display(sender) if family else None)


async def send_morning_summaries(session: AsyncSession) -> int:
    """From PHONE_SUMMARY_HOUR_IST (India time): ONE summary per (sender, clinic, phone) for its held texts of earlier
    India days, then those holds are stamped. One sweep at a time (J-8); ``FOR UPDATE SKIP LOCKED`` plus a per-group lock
    and an "already summed up today" check: a backlog split into batches never sends one group two summaries in a day.
    Only true corruption is stamped; a key not loaded is reported and retried; any other failure is retried and stamped
    only after MAX_SUMMARY_ATTEMPTS (J-8). Returns how many summaries went out."""
    from app.members.models import Member
    from app.messaging import service as messaging
    hour = (await session.execute(select(func.extract("hour", func.timezone("Asia/Kolkata", func.now()))))).scalar_one()
    if hour < get_settings().PHONE_SUMMARY_HOUR_IST:
        return 0
    if not (await session.execute(select(func.pg_try_advisory_xact_lock(SUMMARY_SWEEP_LOCK)))).scalar_one():
        return 0    # J-8: another sweep is running (another worker, or an overlap during a deploy) — skip, touch nothing
    today = await _india_today(session)
    rows = list((await session.execute(select(PhoneTextHold).where(
        PhoneTextHold.held_on < today, PhoneTextHold.summary_sent_at.is_(None), PhoneTextHold.unreadable_at.is_(None))
        .order_by(PhoneTextHold.held_on, PhoneTextHold.id).limit(SUMMARY_BATCH)
        .with_for_update(skip_locked=True))).scalars())
    loaded = loaded_encryption_fingerprints()
    groups: dict[tuple, list[PhoneTextHold]] = {}
    unreadable = not_loaded = 0
    for row in rows:
        if row.sender_member_id is None:     # can never be summarised: nobody to name
            unreadable += await _stamp_unreadable(session, [row.id], "a hold without a sender")
            continue
        if row.enc_key_fp not in loaded:     # J-8: a misconfigured key is not corruption — left for a later sweep
            not_loaded += 1
            continue
        try:
            phone = crypto.decrypt(row.phone_encrypted)
        except Exception as exc:  # its key IS loaded and it still cannot be read: true corruption (id + error class)
            unreadable += await _stamp_unreadable(session, [row.id], exc)
            continue
        groups.setdefault((row.sender_member_id, row.clinic_member_id, phone), []).append(row)
    sent = 0
    for (sender_id, clinic_id, phone), held in groups.items():
        ids = [h.id for h in held]
        try:
            async with session.begin_nested():
                await _lock(session, "texts", sender_id, phone, clinic_id)
                if not await _summarised_today(session, sender_id, clinic_id, phone, today):
                    sender = await session.get(Member, sender_id)
                    await messaging.queue_message(session, template=MessageTemplate.PHONE_DAILY_SUMMARY,
                                                  channel=Channel.SMS, destination=phone,
                                                  body=await _summary_body(session, sender, ids),
                                                  sender_member_id=sender_id, clinic_member_id=clinic_id)
                    sent += 1
                await session.execute(update(PhoneTextHold).where(PhoneTextHold.id.in_(ids)).values(
                    summary_sent_at=func.now()))
        except Exception as exc:  # J-8: never stamped for a passing error — retried, given up only after 5 attempts
            unreadable += await _failed_attempt(session, ids, exc)
    if sent:
        logger.info("phone summaries sent: %d", sent)
    if not_loaded:
        logger.error("phone summaries: %d held-text row(s) are on an encryption key this process has not loaded (key not "
                     "available); left for a later sweep — configure the key (phone-text-status counts them)",
                     not_loaded)
    if unreadable:
        logger.error("phone summaries: %d held-text row(s) marked unreadable (phone-text-status lists them)",
                     unreadable)
    return sent
