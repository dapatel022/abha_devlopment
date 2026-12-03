"""The patient's own "Text me a new link" (plan WEB tasks B1a–B1d; carry-forward O-5; coordinator ruling W-3).

★ ONLY TO THE ORDER'S OWN PHONE. Whoever presses the button (an old link's holder, or someone typing a phone number and
  an order reference) never chooses where the link goes: it is texted to the phone the order was placed with, and the
  page's answer is the same whether anything was sent or not (the routes in ``router_patient``).
★ ITS OWN TEXT AND ITS OWN LIMITS. A self-requested link (``patient_links.requested_by_patient``) is texted through the
  essential ``PATIENT_NEW_LINK`` (never held, merged or throttled; never a family app's budget — ``app_action`` false).
  At most ``PATIENT_SELF_LINKS_PER_ORDER_PER_INDIA_DAY`` per ORDER per India day (database clock) and none within
  ``PATIENT_SELF_LINK_MIN_MINUTES`` of the order's last one. Never counted per phone across senders (DONT-DO #62), and
  never using up the clinic's resends (``service._counts_for_resend``), the lab's automatic result texts
  (``service._automatic_result_links_today``) or the routine-text ceiling (``ceiling.texts_today``).
★ WHICH LINK (``self_link_purpose`` — ONE rule, also used by ``find`` and the morning summary): a RESULT link when a
  RESULT link would open the order (``patients.RESULT_STATES`` with at least one report) and its latest report is
  younger than ``PATIENT_SELF_LINK_RESULTS_WINDOW_DAYS``; else a CHOICE link while the patient may still choose and the
  sender can send; else nothing (the page tells the patient whom to ask).
★ LOCK ORDER as the clinic's resend (``router.resend_link``): the order read unlocked, the member rows
  (``service.lock_parties``), then the order row (``service.lock_order``), then the state rules and the counts
  (DONT-DO #20, #26, #61). The order lock also serialises two presses on one order, so the limits cannot be raced.
"""

from __future__ import annotations

import re
import uuid
from typing import Literal

from sqlalchemy import Date, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditService
from app.config import get_settings
from app.members.models import Channel
from app.messaging import templates
from app.messaging.models import MessageTemplate
from app.messaging.service import queue_message
from app.orders import patients, service
from app.orders.models import LinkPurpose, Order, PatientLink
from app.orders.states import PATIENT_MAY_CHOOSE
from app.security import crypto

Via = Literal["RENEW", "FIND"]


async def _latest_report_is_recent(db: AsyncSession, order: Order) -> bool:
    """At least one report exists and the newest is younger than the results window (database clock)."""
    from app.results.models import OrderReport
    days = get_settings().PATIENT_SELF_LINK_RESULTS_WINDOW_DAYS
    latest = func.max(OrderReport.created_at)
    return bool((await db.execute(select(func.coalesce(latest > func.now() - func.make_interval(0, 0, 0, days), False))
                                  .where(OrderReport.order_id == order.id))).scalar_one())


async def self_link_purpose(db: AsyncSession, order: Order) -> LinkPurpose | None:
    """Which link a patient who asks for one gets for this order now — or None (nothing is sent)."""
    if order.status in patients.RESULT_STATES:
        if await _latest_report_is_recent(db, order):
            return LinkPurpose.RESULT
        return None
    if order.status in PATIENT_MAY_CHOOSE and await service.sender_can_send(db, order):
        return LinkPurpose.CHOICE
    return None


async def _within_limits(db: AsyncSession, order: Order) -> bool:
    """The order's own counter: per India day (database clock) and a minimum gap. Call under the order lock."""
    from app.orders.family import india_today
    s = get_settings()
    mine = (PatientLink.order_id == order.id, PatientLink.requested_by_patient.is_(True))
    today = await india_today(db)
    on_india_day = func.timezone("Asia/Kolkata", PatientLink.created_at).cast(Date) == today
    used, recent = (await db.execute(select(
        func.count().filter(on_india_day),
        func.count().filter(PatientLink.created_at > func.now() - func.make_interval(
            0, 0, 0, 0, 0, s.PATIENT_SELF_LINK_MIN_MINUTES))).where(*mine))).one()
    return used < s.PATIENT_SELF_LINKS_PER_ORDER_PER_INDIA_DAY and recent == 0


async def _has_live_link(db: AsyncSession, order_id: uuid.UUID) -> bool:
    """A link of this order that would open it NOW (not revoked, not expired, its purpose fits the state)."""
    return (await db.execute(select(PatientLink.id).join(Order, Order.id == PatientLink.order_id).where(
        PatientLink.order_id == order_id, PatientLink.revoked_at.is_(None), PatientLink.expires_at > func.now(),
        patients.link_opens()).limit(1))).first() is not None


async def send_fresh_link(db: AsyncSession, order_id: uuid.UUID, *, via: Via, unless_live: bool = False) -> bool:
    """Text a new link the patient asked for to the ORDER's phone. Returns whether a link was sent (the routes never
    tell the caller). Audited (ids and codes only). ``unless_live`` (renew): nothing when the order already has a link
    that opens it — checked under the order lock, so a resend that just landed is never replaced."""
    order = await db.get(Order, order_id)
    if order is None:
        return False
    await service.lock_parties(db, order)
    order = await service.lock_order(db, order.id)
    if unless_live and await _has_live_link(db, order.id):
        return False
    purpose = await self_link_purpose(db, order)
    if purpose is None or not await _within_limits(db, order):
        return False
    # Rank before capping (DONT-DO #52): PATIENT_NEW_LINK is ESSENTIAL, so this is never held — asked the same way as
    # every other patient text, so a change of its class could not slip past the ceiling unnoticed.
    if await service._held(db, order, MessageTemplate.PATIENT_NEW_LINK):
        return False
    url = await patients.issue_link(db, order, purpose, by_patient=True)
    text = templates.patient_new_link(await service.orderer_for(db, order), url, service.short_ref(order.id))
    await queue_message(db, template=MessageTemplate.PATIENT_NEW_LINK, channel=Channel.SMS,
                        destination=crypto.decrypt(order.phone_encrypted), body=text,
                        sender_member_id=order.sender_member_id, clinic_member_id=order.clinic_member_id,
                        app_action=False)
    await AuditService(db).record(actor_key_id=None, actor_type="PUBLIC", actor_user_id=None,
                                  action="order.link_self_requested", subject_type="order", subject_id=str(order.id),
                                  detail={"order_id": order.id, "purpose": purpose.value, "via": via})
    return True


# =========================================================================== the two doors (routes in router_patient)


async def renew(db: AsyncSession, raw: str) -> bool:
    """B1b: the holder of an OLD link asks for a new one. The link is found by its hash WITHOUT the expiry/revocation
    filter. Nothing when the token's own link still opens the order (the page simply continues) or when ANY link of the
    order still does (a revoked old token never replaces the newest link); otherwise ``send_fresh_link``."""
    if not (raw.startswith(patients.LINK_PREFIX) and len(raw) == patients._LINK_LENGTH):
        return False
    order_id = (await db.execute(select(PatientLink.order_id).where(
        PatientLink.token_hash == patients.hash_token(raw)))).scalar_one_or_none()
    if order_id is None:
        return False
    return await send_fresh_link(db, order_id, via="RENEW", unless_live=True)


_SEPARATORS = re.compile(r"[\s\-_./:]+")
_HEX8 = re.compile(r"[0-9a-f]{8}")


def normalise_short_ref(typed: str) -> str | None:
    """``ABCD-EFGH`` in any case, with any spaces, hyphens, dots, slashes or underscores → 8 lower-case hex digits (the
    first 8 of the order id, ``service.short_ref``); anything else → None."""
    value = _SEPARATORS.sub("", (typed or "").strip()).lower()
    return value if _HEX8.fullmatch(value) else None


def candidates_query(head: str, digests: list[str]):
    """B1c: orders whose id starts with ``head`` (8 hex digits) — a PRIMARY-KEY RANGE (``orders_pkey``), never a text
    match that scans the table — and whose phone is the typed one (any key in use). Newest first."""
    low = uuid.UUID(f"{head}-0000-0000-0000-000000000000")
    high = uuid.UUID(f"{head}-ffff-ffff-ffff-ffffffffffff")
    return (select(Order).where(Order.id.between(low, high), Order.phone_digest.in_(digests))
            .order_by(Order.created_at.desc(), Order.id.desc()))


async def find(db: AsyncSession, phone: str, ref: str) -> bool:
    """B1c: someone types a phone number and an order reference. The newest order on that phone with that reference
    whose purpose rule gives a link gets one — texted to the ORDER's phone (the typed number only ever selects; it is
    never a destination). Nothing otherwise; the caller never learns which."""
    from app.security import contacts
    head = normalise_short_ref(ref)
    if head is None:
        return False
    try:
        normalised = contacts.normalise_phone(phone)
    except ValueError:
        return False
    for order in (await db.execute(candidates_query(head, contacts.phone_digests(normalised)))).scalars():
        if await self_link_purpose(db, order) is not None:
            return await send_fresh_link(db, order.id, via="FIND")
    return False
