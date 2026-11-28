"""The patient's ABHA agreement for one order, and the publish request that waits behind the ABDM switch (design §8.2;
R-03; ruling R4B-11).

★ ASKED PER ORDER in the result link ("Add the results of this order to your ABHA record?"); recorded append-only with the database
  time, the channel and the link + session as evidence; the latest answer wins.
★ HONEST: when the lab has no approved HFR id, or the order carries no ABHA number, the patient is told plainly that
  the order's results cannot be added, and no agreement is recorded (409 ``ABHA_NOT_POSSIBLE``).
★ LATEST ANSWER WINS (review round 1, I-1): the decision is the order's LATEST row; no publish state is stored on the
  append-only rows (it could never follow a change of mind). Plan 06 publishes a report only if the latest answer is
  AGREED AT THE MOMENT OF SENDING (``publishable``, re-checked inside the handler) — never by scanning stored rows.
★ NOTHING IS PUSHED while ABDM is switched off: an AGREED answer queues ``abha.publish_requested`` per current report;
  the handler does nothing while ``ABDM_ENABLED`` is false, does nothing when the latest answer is no longer AGREED, and
  refuses loudly if ABDM is switched on before plan 06 exists. A new report or a correction of an agreed order queues
  again (the corrected report replaces the original, design §4.2b). Recording an answer takes the order's row lock, so
  a report arriving at the same moment is queued by one transaction or the other.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditService
from app.config import get_settings
from app.errors import ApiError
from app.members.models import Member
from app.orders.models import Order
from app.results.models import AbhaAgreement, AbhaDecision, AgreementChannel, OrderReport, PublishStatus
from app.results.schemas import AbhaOut

#: Round 3 (spec m-N11): one answer covers every report of this order, later ones and corrections too.
QUESTION = "Add the results of this order to your ABHA record?"


async def latest(db: AsyncSession, order_id: uuid.UUID) -> AbhaAgreement | None:
    """The order's decision: the row written LAST under the order lock (round 2, security N-4: ``seq`` — the answer
    that commits last wins; ``recorded_at`` alone was the transaction START time)."""
    return (await db.execute(select(AbhaAgreement).where(AbhaAgreement.order_id == order_id)
                             .order_by(AbhaAgreement.seq.desc()).limit(1))).scalar_one_or_none()


async def report_still_current(db: AsyncSession, report_id: uuid.UUID) -> bool:
    """Round 2 (ruling D-3, spec m-4): only a CURRENT report is ever published — never a superseded or withdrawn one."""
    row = (await db.execute(select(OrderReport.superseded_at, OrderReport.withdrawn_at).where(
        OrderReport.id == report_id))).first()
    return row is not None and row.superseded_at is None and row.withdrawn_at is None


async def why_not(db: AsyncSession, order: Order) -> str | None:
    """None when the report CAN be added to an ABHA record (once ABDM is on)."""
    lab = await db.get(Member, order.lab_member_id) if order.lab_member_id else None
    if lab is None or not lab.hfr_id:      # the APPROVED HFR id only (a held change is not in force)
        return "LAB_HAS_NO_HFR_ID"
    if order.abha_digest is None and order.abha_address_digest is None:
        return "NO_ABHA_NUMBER"     # the code stays (clients depend on it); an ABHA address alone is enough (P6-16)
    return None


_NOT_POSSIBLE = {
    "LAB_HAS_NO_HFR_ID": "This lab is not yet connected to ABHA, so the results of this order cannot be added to your ABHA record. "
                         "You can still see and download it here.",
    "NO_ABHA_NUMBER": "No ABHA number or ABHA address was given with this order, so its results cannot be added to "
                      "your ABHA record. You can still see and download it here.",
}


def _message(decision: AbhaDecision | None) -> str:
    if decision == AbhaDecision.AGREED:
        return ("Thank you. The results of this order will be added to your ABHA record when the connection is available. "
                "Nothing has been sent yet.")
    if decision == AbhaDecision.DECLINED:
        return "The results of this order will not be added to your ABHA record."
    return "You decide whether the results of this order are added to your ABHA record."


def _status(decision: AbhaDecision | None) -> str | None:
    if decision is None:
        return None
    return (PublishStatus.WAITING_FOR_ABDM if decision == AbhaDecision.AGREED else PublishStatus.NOT_REQUESTED).value


async def publishable(db: AsyncSession, order_id: uuid.UUID) -> bool:
    """THE check plan 06 must make at the moment of sending: the order's LATEST answer is AGREED."""
    row = await latest(db, order_id)
    return row is not None and row.decision == AbhaDecision.AGREED


async def view(db: AsyncSession, order: Order) -> AbhaOut:
    from app.orders.service import abha_verified
    reason = await why_not(db, order)
    row = await latest(db, order.id)
    basis = order.consent_basis.value if order.consent_basis is not None else None
    verified = await abha_verified(db, order.id)
    if reason is not None:
        return AbhaOut(can_add=False, reason=reason, question=None, message=_NOT_POSSIBLE[reason], decision=None,
                       recorded_at=None, publish_status=None, abha_mask=order.abha_mask, consent_basis=basis,
                       abha_verified=verified, abha_address_mask=order.abha_address_mask)
    return AbhaOut(can_add=True, reason=None, question=QUESTION, message=_message(row.decision if row else None),
                   decision=row.decision.value if row else None, recorded_at=row.recorded_at if row else None,
                   publish_status=_status(row.decision if row else None), abha_mask=order.abha_mask,
                   consent_basis=basis, abha_verified=verified, abha_address_mask=order.abha_address_mask)


async def record(db: AsyncSession, patient: Any, order: Order, agree: bool) -> AbhaOut:
    """The answer through the order's result link (+ OTP to the order's phone). Review round 1 (G-3): recorded as
    what it proves — the person HOLDING THE ORDER'S PHONE answered (``ORDER_PHONE_LINK``), not "the patient"."""
    return await _record(db, order, agree, channel=AgreementChannel.ORDER_PHONE_LINK,
                         evidence={"patient_link_id": patient.link_id, "patient_session_id": patient.session_id},
                         audit={"actor_key_id": None, "actor_type": "LINK",
                                "actor_user_id": f"patient_link:{patient.link_id}", "member_id": None})


async def record_by_app(db: AsyncSession, caller: Any, order: Order, agree: bool) -> AbhaOut:
    """Plan 05 (P5-16): the family app records its user's answer (channel FAMILY_APP, its key and the declared
    person). Same rules as the link: the latest answer wins across both, nothing is pushed while ABDM is off."""
    if caller.actor_user_id is None:
        raise ApiError(422, "ACTOR_REQUIRED", "Send X-Actor-Id naming the person who answered", "X-Actor-Id")
    from app.orders.service import adult_relative
    # Final review (Important 2) + review round 1 (G-3): on an ADULT relative's order (the patient agreed, or a lawful
    # guardian decides), once the holder of the order's phone answered through the order's link + OTP, the app no
    # longer answers — the holder may still change their mind, through the link. Checked in _record UNDER the order
    # lock (DONT-DO #61). Whether the holder IS the patient is plan 06's question (an OTP to the ABHA's own mobile).
    return await _record(db, order, agree, channel=AgreementChannel.FAMILY_APP,
                         deny_if_holder_decided=adult_relative(order),
                         evidence={"api_key_id": caller.key_id, "declared_actor": caller.actor_user_id},
                         audit={"actor_key_id": caller.key_id, "actor_type": caller.actor_type,
                                "actor_user_id": caller.actor_user_id, "member_id": caller.member_id})


async def record_by_holder(db: AsyncSession, order: Order, agree: bool, *, verification_id: uuid.UUID,
                           audit: dict) -> AbhaOut:
    """Plan 06 (P6-15): "agree" sent WITH a successful M1 verification — the OTP went to the ABHA's own mobile, so
    this is the ABHA HOLDER's answer (channel ABHA_HOLDER_OTP, evidence: the verification). Same rules and lock as
    every other answer; the latest answer wins."""
    return await _record(db, order, agree, channel=AgreementChannel.ABHA_HOLDER_OTP,
                         evidence={"abha_verification_id": verification_id}, audit=audit)


async def _record(db: AsyncSession, order: Order, agree: bool, *, channel: AgreementChannel, evidence: dict,
                  audit: dict, deny_if_holder_decided: bool = False) -> AbhaOut:
    from app.orders import service as orders
    await orders.lock_parties(db, order)
    order = await orders.lock_order(db, order.id)   # a report arriving at the same moment waits for us (or we for it)
    if deny_if_holder_decided and (await db.execute(select(AbhaAgreement.id).where(
            AbhaAgreement.order_id == order.id, AbhaAgreement.channel == AgreementChannel.ORDER_PHONE_LINK).limit(1))
            ).first() is not None:
        # ANY answer through the order's link (not only the latest): once the holder answered, the app never does.
        raise ApiError(409, "PHONE_HOLDER_DECIDED", "The person holding this order's phone answered this question "
                       "through the order's link; only they can change it, through that link", None)
    reason = await why_not(db, order)
    if reason is not None:
        raise ApiError(409, "ABHA_NOT_POSSIBLE", _NOT_POSSIBLE[reason], None)
    decision = AbhaDecision.AGREED if agree else AbhaDecision.DECLINED
    row = AbhaAgreement(order_id=order.id, decision=decision, channel=channel, **evidence)
    db.add(row)
    await db.flush()
    await AuditService(db).record(**audit, action="abha.agreement_recorded", subject_type="order",
                                  subject_id=str(order.id),
                                  detail={"order_id": order.id, "decision": decision.value, "channel": channel.value})
    if agree:
        current = list((await db.execute(select(OrderReport.id).where(
            OrderReport.order_id == order.id, OrderReport.superseded_at.is_(None),
            OrderReport.withdrawn_at.is_(None)).order_by(OrderReport.version))   # round 3 (security M-1)
        ).scalars())
        await _queue(db, order, current)
    return await view(db, order)


async def _queue(db: AsyncSession, order: Order, report_ids: list[uuid.UUID]) -> None:
    from app.outbox.service import enqueue
    for report_id in report_ids:
        await enqueue(db, event_type="abha.publish_requested", payload={"order_id": order.id, "report_id": report_id},
                      member_id=order.lab_member_id)


async def queue_publish_if_agreed(db: AsyncSession, order: Order, report_ids: list[uuid.UUID]) -> None:
    """After a new report or a correction: queue it if the patient's latest answer for this order is AGREED."""
    row = await latest(db, order.id)
    if row is not None and row.decision == AbhaDecision.AGREED and await why_not(db, order) is None:
        await _queue(db, order, report_ids)


async def publish_requested(session: AsyncSession | None, payload: dict) -> None:
    """Outbox handler body (``abha.publish_requested``). With ABDM off: nothing (the agreement stays WAITING_FOR_ABDM;
    plan 06 publishes the waiting ones). Switched on before plan 06: fail loudly — the outbox retries and the operator
    sees FAILED events — never a silent success."""
    if not get_settings().ABDM_ENABLED:
        return
    if session is not None and not await publishable(session, uuid.UUID(str(payload["order_id"]))):
        return          # the patient withdrew (latest answer is not AGREED): never published (round 1, I-1)
    if session is not None and not await report_still_current(session, uuid.UUID(str(payload["report_id"]))):
        return          # superseded or withdrawn since it was queued: never published (round 2, D-3)
    raise RuntimeError("ABDM publishing is not built yet (plan 06); switch ABDM_ENABLED off")


async def record_publication(db: AsyncSession, *, lab_id: uuid.UUID, order_id: uuid.UUID, root_report_id: uuid.UUID,
                             published_at) -> bool:
    """Plan 07 review round 1 (K-6, K-9): THE record that a report chain reached the patient's ABHA record — plan 06
    calls it in its publish transaction, once per chain (the ROOT report id, so a corrected report published as a
    replacement never counts again). It imports nothing from billing and takes no billing lock: the billing sweep reads
    this table later. Lock order for plan 06: the order row first, then this insert. Returns True when it wrote the
    row. Plan 07 review round 3 (security M-3, N-6): pass ``published_at=func.now()`` (the DATABASE clock) — the
    database refuses a time before the order was created or more than 5 minutes after its own clock (DONT-DO #30)."""
    from sqlalchemy.dialects.postgresql import insert

    from app.results.models import AbhaPublication
    result = await db.execute(insert(AbhaPublication).values(
        order_id=order_id, root_report_id=root_report_id, lab_member_id=lab_id, published_at=published_at)
        .on_conflict_do_nothing(index_elements=["root_report_id"]).returning(AbhaPublication.id))
    return result.scalar_one_or_none() is not None
