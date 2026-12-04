"""The operator's text-status lists (plan WEB task B6): ONE implementation for the CLI (``phone-text-status``,
``cancelled-order-status``) and the operator's web routes (``/api/v1/admin/texts/*``). Ids, digest prefixes, dates
and counts only — never a phone number, a name or a text.

★ ``phone_text_status``: plan 05 (P5-19) — routine texts HELD per (sender, clinic, phone digest), with the morning
  summary's state; EVERY unreadable row first (however old), then the newest 200 others (review round 2, data I-2).
★ ``cancelled_order_status``: review round 1 (G-1) — orders CANCELLED before any lab acted, per (sender, phone digest),
  in the last ``days`` days (an app spraying a phone with orders and cancelling them shows up here). Most first.
★ ``self_link_counts``: web review round 2 (Z-13 (c), SEC2-1) — links the PATIENT asked for ("Text me a new link"),
  per (order's sender, India day), for the last ``SELF_LINK_DAYS`` India days: a sender's staff farming ``find`` with
  the references they hold shows up here. Counts only — no phone digest, no order.
"""

from __future__ import annotations

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.messaging.models import PhoneTextHold

#: How much of a phone digest the operator sees (enough to tell rows apart; the same as the CLI always printed).
DIGEST_SHOWN = 12


def _hold_state(row) -> str:
    if row.unreadable_at is not None:
        return "unreadable"          # review round 1 (G-9): skipped by the summary sweep — look at this row
    return "summary sent" if row.summary_sent_at is not None else "summary pending"


async def phone_text_status(db: AsyncSession) -> list[dict]:
    bad = list((await db.execute(select(PhoneTextHold).where(PhoneTextHold.unreadable_at.is_not(None))
                                 .order_by(PhoneTextHold.held_on, PhoneTextHold.id))).scalars())
    rest = list((await db.execute(select(PhoneTextHold).where(PhoneTextHold.unreadable_at.is_(None))
                                  .order_by(PhoneTextHold.held_on.desc(), PhoneTextHold.phone_digest)
                                  .limit(200))).scalars())
    return [{"phone_digest": r.phone_digest[:DIGEST_SHOWN], "sender_member_id": r.sender_member_id,
             "clinic_member_id": r.clinic_member_id, "held_on": r.held_on, "held_count": r.held_count,
             "state": _hold_state(r)} for r in bad + rest]


async def unreadable_hold_count(db: AsyncSession) -> int:
    """Review round 2 (data I-2): the count the operator sees first — held-text rows the sweep could not read."""
    return (await db.execute(select(func.count()).select_from(PhoneTextHold).where(
        PhoneTextHold.unreadable_at.is_not(None)))).scalar_one()


async def key_not_loaded_hold_count(db: AsyncSession) -> int:
    """Review round 3 (J-8): pending held-text rows on an encryption key THIS process has not loaded — the sweep leaves
    them alone (never stamps them) until the key is configured."""
    from app.messaging.ceiling import loaded_encryption_fingerprints
    return (await db.execute(select(func.count()).select_from(PhoneTextHold).where(
        PhoneTextHold.unreadable_at.is_(None), PhoneTextHold.summary_sent_at.is_(None),
        PhoneTextHold.enc_key_fp.not_in(sorted(loaded_encryption_fingerprints()))))).scalar_one()


#: Z-13 (c): how many India days (today included) the self-link counts cover.
SELF_LINK_DAYS = 7


async def self_link_counts(db: AsyncSession) -> list[dict]:
    """Self-requested links per (order's sender, India day), today first, most first (database clock)."""
    return [{"sender_member_id": r.sender_member_id, "india_day": r.india_day, "self_links": r.self_links}
            for r in (await db.execute(text(
                "SELECT o.sender_member_id, (pl.created_at AT TIME ZONE 'Asia/Kolkata')::date AS india_day, "
                "count(*) AS self_links FROM patient_links pl JOIN orders o ON o.id = pl.order_id "
                "WHERE pl.requested_by_patient AND pl.created_at > now() - make_interval(days => :d + 1) "
                "AND (pl.created_at AT TIME ZONE 'Asia/Kolkata')::date > (now() AT TIME ZONE 'Asia/Kolkata')::date - :d "
                "GROUP BY 1, 2 ORDER BY india_day DESC, self_links DESC, o.sender_member_id LIMIT 200"),
                {"d": SELF_LINK_DAYS})).all()]


async def cancelled_order_status(db: AsyncSession, days: int) -> list[dict]:
    if not 1 <= days <= 90:
        raise ValueError("days must be 1-90")
    return [{"sender_member_id": r.sender_member_id, "phone_digest": r.phone_digest[:DIGEST_SHOWN],
             "cancelled": r.cancelled} for r in (await db.execute(text(
                 "SELECT o.sender_member_id, o.phone_digest, count(*) AS cancelled FROM orders o "
                 "WHERE o.status = 'CANCELLED' AND o.created_at > now() - make_interval(days => :d) AND NOT EXISTS ("
                 "  SELECT 1 FROM order_events e WHERE e.order_id = o.id AND (e.to_status = 'ACCEPTED' "
                 "  OR e.reason = 'LAB_DECLINED')) "
                 "GROUP BY o.sender_member_id, o.phone_digest ORDER BY cancelled DESC, o.sender_member_id LIMIT 100"),
                 {"d": days})).all()]
