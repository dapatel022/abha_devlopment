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

from sqlalchemy import select, text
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
#: Plan 06 review round 2 (Q-1): every agreement row names the question it answered (``question_version``). A new
#: wording gets a NEW key here and in the database CHECK (migration 0068); a key is never re-used for other words.
QUESTION_VERSION = "ABHA_Q1"
PHR_LINK_VERSION = "ABDM_PHR_LINK_1"
#: Plan 06 review round 3 (spec M-1, migration 0075): a family app shows its OWN screen; its answer names the APP's
#: question version — the app declares it from this short list (a new entry needs a migration), never our ABHA_Q1.
FAMILY_APP_VERSIONS = ("FAMILY_APP_UNSPECIFIED", "FAMILY_APP_ABHA_Q1")
FAMILY_APP_DEFAULT_VERSION = "FAMILY_APP_UNSPECIFIED"
QUESTIONS = {
    "FAMILY_APP_UNSPECIFIED": "Answered in the family app; the app did not say which wording it showed.",
    "FAMILY_APP_ABHA_Q1": "Answered in the family app, which declares it showed: \"Add the results of this order to "
                          "your ABHA record?\"",
    QUESTION_VERSION: QUESTION,
    #: No question of ours is shown: the person linked the report in their own ABHA app, after ABDM's login, with the
    #: code texted to the order's phone (``discovery.otp_wording``: "<code> is your code to add a lab report from <lab>
    #: to your ABHA app").
    PHR_LINK_VERSION: "Linked in the person's own ABHA app with the code texted to the order's phone: \"<code> is your "
                      "code to add a lab report from <lab> to your ABHA app.\"",
}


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
        # Plan 06 review round 1 (C-13): an order sent with no ABHA becomes ABHA-capable once a BINDING verification
        # names one (ABDM's own login through a verified discovery, or M1) — its ABHA is then known.
        from app.abdm.policy import m1_binding
        if await m1_binding(db, order.id) is None:
            return "NO_ABHA_NUMBER"  # the code stays (clients depend on it); an ABHA address alone is enough (P6-16)
    return None


_NOT_POSSIBLE = {
    "LAB_HAS_NO_HFR_ID": "This lab is not yet connected to ABHA, so the results of this order cannot be added to your ABHA record. "
                         "You can still see and download them here.",
    #: Review round 2 (Q-5): the step that exists — the patient confirms their own ABHA here, or the sender adds it.
    "NO_ABHA_NUMBER": "No ABHA number or ABHA address was given with this order, so its results cannot be added to "
                      "your ABHA record yet. You can still see and download them here. To add them, confirm your own "
                      "ABHA on this page (ABDM sends a code to the mobile number registered with your ABHA), or ask "
                      "the clinic or app that placed the order to add it.",
}


def _message(decision: AbhaDecision | None) -> str:
    if decision == AbhaDecision.AGREED:
        return ("Thank you. The results of this order will be added to your ABHA record when the connection is available. "
                "Nothing has been sent yet.")
    if decision == AbhaDecision.DECLINED:
        return "The results of this order will not be added to your ABHA record."
    return "You decide whether the results of this order are added to your ABHA record."


async def _abdm_view(db: AsyncSession, order: Order) -> tuple[str, str] | None:
    """Plan 06 (P6-31): with ABDM on, the publish status of the ABDM path; None keeps the plan-04B texts."""
    if not get_settings().ABDM_ENABLED:
        return None
    from app.abdm.publish import publish_view
    return await publish_view(db, order)


def _status(decision: AbhaDecision | None) -> str | None:
    if decision is None:
        return None
    return (PublishStatus.WAITING_FOR_ABDM if decision == AbhaDecision.AGREED else PublishStatus.NOT_REQUESTED).value


async def publishable(db: AsyncSession, order_id: uuid.UUID) -> bool:
    """THE check plan 06 must make at the moment of sending: the order's LATEST answer is AGREED."""
    row = await latest(db, order_id)
    return row is not None and row.decision == AbhaDecision.AGREED


_CLINIC_NOT_POSSIBLE = {
    "LAB_HAS_NO_HFR_ID": "This lab is not yet connected to ABHA, so the results of this order cannot be added to the "
                         "patient's ABHA record yet.",
    "NO_ABHA_NUMBER": "No ABHA was given with this order. Add it with PATCH /api/v1/orders/{order_id}/abha, or the "
                      "patient can confirm their own ABHA on their results link.",
}


async def _clinic_view(db: AsyncSession, order: Order, reason: str | None, row, verified: bool) -> AbhaOut:
    """Plan 06 review round 3 (S-2, spec M-8): what a clinic and its EHR see — the masked identifiers, whether the
    ABHA is confirmed or linked, whether the patient has answered; NEVER the answer (it is the patient's), in the
    sender's voice."""
    from app.abdm.policy import counting_for, counts
    answered = row is not None and counts(row.channel, counting_for(order))
    linked = (await db.execute(text("SELECT EXISTS (SELECT 1 FROM abdm_care_contexts WHERE order_id = :o AND state = "
                                    "'LINKED')"), {"o": order.id})).scalar_one()
    binding = "LINKED" if linked else "CONFIRMED" if verified else "NOT_CONFIRMED"
    if reason is not None:
        message = _CLINIC_NOT_POSSIBLE[reason].replace("{order_id}", str(order.id))
    else:
        message = ("Only the patient decides whether the results of this order are added to their ABHA record, on "
                   "their results link or in their ABHA app. " + ("The patient has answered." if answered else
                                                                   "The patient has not answered yet."))
    return AbhaOut(can_add=reason is None, reason=reason, question=QUESTION if reason is None else None,
                   message=message, decision=None, recorded_at=None, publish_status=None, abha_mask=order.abha_mask,
                   consent_basis=None, abha_verified=verified, abha_address_mask=order.abha_address_mask,
                   patient_answered=answered, abha_binding=binding)


async def view(db: AsyncSession, order: Order, *, for_patient: bool = True) -> AbhaOut:
    """Review round 2 (spec M-1, Q-1): the PATIENT's view shows a decision only when it is theirs (it came through one
    of the order's counting channels) — never the family app's answer on an adult relative's order, never an older
    clinic row. The sender's view (``for_patient=False``) shows the latest answer whatever its channel."""
    from app.abdm.policy import counting_for, counts
    from app.orders.service import abha_verified
    reason = await why_not(db, order)
    row = await latest(db, order.id)
    if for_patient and row is not None and not counts(row.channel, counting_for(order)):
        row = None
    basis = order.consent_basis.value if order.consent_basis is not None else None
    verified = await abha_verified(db, order.id)
    if not for_patient and order.family_account_ref is None:
        return await _clinic_view(db, order, reason, await latest(db, order.id), verified)
    if reason is not None:
        return AbhaOut(can_add=False, reason=reason, question=None, message=_NOT_POSSIBLE[reason], decision=None,
                       recorded_at=None, publish_status=None, abha_mask=order.abha_mask, consent_basis=basis,
                       abha_verified=verified, abha_address_mask=order.abha_address_mask)
    abdm = await _abdm_view(db, order)
    status, message = abdm if abdm is not None else (_status(row.decision if row else None),
                                                       _message(row.decision if row else None))
    return AbhaOut(can_add=True, reason=None, question=QUESTION, message=message,
                   decision=row.decision.value if row else None, recorded_at=row.recorded_at if row else None,
                   publish_status=status, abha_mask=order.abha_mask,
                   consent_basis=basis, abha_verified=verified, abha_address_mask=order.abha_address_mask)


async def record(db: AsyncSession, patient: Any, order: Order, agree: bool) -> AbhaOut:
    """The answer through the order's result link (+ OTP to the order's phone). Review round 1 (G-3): recorded as
    what it proves — the person HOLDING THE ORDER'S PHONE answered (``ORDER_PHONE_LINK``), not "the patient"."""
    return await _record(db, order, agree, channel=AgreementChannel.ORDER_PHONE_LINK,
                         evidence={"patient_link_id": patient.link_id, "patient_session_id": patient.session_id},
                         audit={"actor_key_id": None, "actor_type": "LINK",
                                "actor_user_id": f"patient_link:{patient.link_id}", "member_id": None})


async def record_by_app(db: AsyncSession, caller: Any, order: Order, agree: bool,
                        question_version: str | None = None) -> AbhaOut:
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
                         deny_if_holder_decided=adult_relative(order), for_patient=False,
                         question_version=question_version or FAMILY_APP_DEFAULT_VERSION,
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


async def record_for_app(db: AsyncSession, order: Order, agree: bool, *, api_key_id, declared_actor, audit: dict,
                         deny_if_holder_decided: bool, question_version: str | None = None) -> AbhaOut:
    """Plan 06 review round 1 (P-3): a family app's "agree" sent with its M1 code — the APP's answer (FAMILY_APP), with
    the same holder rule as ``record_by_app``."""
    return await _record(db, order, agree, channel=AgreementChannel.FAMILY_APP,
                         deny_if_holder_decided=deny_if_holder_decided, for_patient=False,
                         question_version=question_version or FAMILY_APP_DEFAULT_VERSION,
                         evidence={"api_key_id": api_key_id, "declared_actor": declared_actor}, audit=audit)


async def record_by_phr_link(db: AsyncSession, order: Order, *, callback_id: uuid.UUID) -> AbhaOut:
    """Plan 06 (P6-24, STRICT_UNLESS_DECLINED): the patient linked this order's report from their ABHA (PHR) app with
    the code texted to the order's phone — an AGREED answer through ``ABDM_PHR_LINK`` (evidence: the LINK_CONFIRM
    callback). Same rules and lock as every other answer."""
    return await _record(db, order, True, channel=AgreementChannel.ABDM_PHR_LINK,
                         evidence={"callback_id": callback_id}, question_version=PHR_LINK_VERSION,
                         audit={"actor_key_id": None, "actor_type": "SYSTEM", "actor_user_id": "abdm:phr-link",
                                "member_id": None})


async def _record(db: AsyncSession, order: Order, agree: bool, *, channel: AgreementChannel, evidence: dict,
                  audit: dict, deny_if_holder_decided: bool = False, question_version: str = QUESTION_VERSION,
                  for_patient: bool = True) -> AbhaOut:
    from app.abdm.policy import OWN_ACT_CHANNELS
    from app.orders import service as orders
    await orders.lock_parties(db, order)
    order = await orders.lock_order(db, order.id)   # a report arriving at the same moment waits for us (or we for it)
    # Review round 2 (Q-2, spec I-1 — a repeat of plan 05's final-review Important 2): ANY earlier answer that was the
    # person's OWN act (the ONE shared set, policy.OWN_ACT_CHANNELS — the gate reads the same set), not only the latest
    # and not only the order's link: once the person answered themselves, the app never answers. Under the order lock
    # (DONT-DO #61).
    if deny_if_holder_decided and (await db.execute(select(AbhaAgreement.id).where(
            AbhaAgreement.order_id == order.id,
            AbhaAgreement.channel.in_([AgreementChannel(c) for c in sorted(OWN_ACT_CHANNELS)])).limit(1))
            ).first() is not None:
        raise ApiError(409, "PHONE_HOLDER_DECIDED", "The person this order is for has answered this question "
                       "themselves; only they can change it, through their own link", None)
    reason = await why_not(db, order)
    if reason is not None:
        raise ApiError(409, "ABHA_NOT_POSSIBLE", _NOT_POSSIBLE[reason], None)
    decision = AbhaDecision.AGREED if agree else AbhaDecision.DECLINED
    if channel == AgreementChannel.FAMILY_APP and question_version not in FAMILY_APP_VERSIONS:
        question_version = FAMILY_APP_DEFAULT_VERSION      # round 3 (spec M-1): never our ABHA_Q1 for the app's screen
    row = AbhaAgreement(order_id=order.id, decision=decision, channel=channel, question_version=question_version,
                        **evidence)
    db.add(row)
    await db.flush()
    await AuditService(db).record(**audit, action="abha.agreement_recorded", subject_type="order",
                                  subject_id=str(order.id),
                                  detail={"order_id": order.id, "decision": decision.value, "channel": channel.value,
                                          "question_version": question_version})
    # Plan 06 (OD6-7): a "no" after linking stops serving and notifying at once (both re-check the latest answer);
    # the operator's list gets an event. Lazy import: only when a care context can exist.
    if not agree and (await db.execute(text("SELECT EXISTS (SELECT 1 FROM abdm_care_contexts WHERE order_id = :o AND "
                                            "state = 'LINKED')"), {"o": order.id})).scalar_one():
        from app.abdm.linking import note_declined
        await note_declined(db, order)
    if agree:
        current = list((await db.execute(select(OrderReport.id).where(
            OrderReport.order_id == order.id, OrderReport.superseded_at.is_(None),
            OrderReport.withdrawn_at.is_(None)).order_by(OrderReport.version))   # round 3 (security M-1)
        ).scalars())
        await _queue(db, order, current)
    return await view(db, order, for_patient=for_patient)


async def _queue(db: AsyncSession, order: Order, report_ids: list[uuid.UUID]) -> None:
    from app.outbox.service import enqueue
    for report_id in report_ids:
        await enqueue(db, event_type="abha.publish_requested", payload={"order_id": order.id, "report_id": report_id},
                      member_id=order.lab_member_id)


async def _may_queue(decision: AbhaDecision | None) -> bool:
    """Plan 06 (OD6-1/OD6-2): AGREED as before; with ABDM on, the link policy (AUTO_UNLESS_DECLINED: unless DECLINED)
    and the SMS-link policy (ALWAYS: unless DECLINED) may queue too — the handler's gate decides what is sent."""
    if decision == AbhaDecision.AGREED:
        return True
    if not get_settings().ABDM_ENABLED:
        return False
    from app.abdm import policy
    return policy.may_queue(decision) or policy.sms_allowed(decision)


async def queue_publish_if_agreed(db: AsyncSession, order: Order, report_ids: list[uuid.UUID]) -> None:
    """After a new report or a correction: queue it if the patient's latest answer for this order allows it."""
    row = await latest(db, order.id)
    if await _may_queue(row.decision if row else None) and await why_not(db, order) is None:
        await _queue(db, order, report_ids)


async def note_withdrawn(db: AsyncSession, order: Order, report: OrderReport) -> None:
    """Plan 06 (P6-26): a withdrawn report of a LINKED care context is never served again — an event for the operator.
    Lazy import, only when a care context can exist."""
    if (await db.execute(text("SELECT EXISTS (SELECT 1 FROM abdm_care_contexts WHERE order_id = :o)"),
                         {"o": order.id})).scalar_one():
        from app.abdm.linking import note_withdrawn as note
        await note(db, order, report)


async def publish_requested(session: AsyncSession | None, payload: dict) -> None:
    """Outbox handler body (``abha.publish_requested``). With ABDM off: nothing (the agreement stays WAITING_FOR_ABDM;
    ``abdm-requeue-waiting`` queues the waiting ones after switching on). With ABDM on (plan 06): the ABDM path."""
    if not get_settings().ABDM_ENABLED:
        return
    if session is None:
        return
    # Plan 06: the ABDM path — database work only (ledger rows); the gate there re-checks everything with the order
    # locked, and again at sending.
    from app.abdm.publish import on_publish_requested
    await on_publish_requested(session, uuid.UUID(str(payload["order_id"])), uuid.UUID(str(payload["report_id"])))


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
