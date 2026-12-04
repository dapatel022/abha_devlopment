"""The lab's side of an order (design §4.1 step 3, §4.3): incoming orders, accept / decline / release / sample
collected / in testing / recollection needed, "decide later" codes redeemed at the counter, and what happens when a lab
is suspended.

★ A lab sees ONLY orders currently at it (SENT onwards, or cancelled while at it). An order the patient moved, the lab
  declined or released, or that left because the lab was suspended disappears from its list; its own send row stays.
★ R-01 and round 1 (I1, I6): SUSPENSION stops new business — accepting a SENT order or redeeming a code — and is checked
  on the LOCKED lab row (a suspension that commits while the request waits is seen). Re-verification blocks only new
  SENDS (the lab list and every send re-check it); an accepted or sent order continues.
★ Ruling O-8 as amended in round 1 (I1): ONLY suspension returns SENT-but-not-accepted orders to the patient's choice
  (reason LAB_UNAVAILABLE), through the outbox (``lab.unavailable``). Re-verification never moves an order. Plan 07
  review round 1 (K-1): a suspension for NON_PAYMENT moves nothing either — the lab keeps and may accept what patients
  already sent it; it only gets no new orders.
★ A lab's ways out (round 1, I3): decline before accepting; RELEASE an accepted order before the sample (a reason is
  required) → back to the patient, told plainly; "recollection needed" after the sample → back to ACCEPTED (patient and
  clinic told). Never a silent cancel.
★ Codes: a lab types the code the patient shows; the patient's phone gets an OTP naming the lab; the lab types it back.
  Every lookup and every redemption is counted and COMMITTED before any branch (DONT-DO #18/#38): per lab (lookups
  and redemptions separately), per code (OTP messages sent, redemptions by this lab, distinct labs).
"""

from __future__ import annotations

import hmac
import uuid
from typing import Any

from sqlalchemy import and_, func, not_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import actor_handle
from app.config import get_settings
from app.errors import ApiError
from app.members.models import Channel, Doctor, Member, MemberKind
from app.messaging.models import MessageTemplate
from app.orders import patients, service
from app.orders.models import Order, OrderCodeAttempt, OrderEvent, OrderItem, OrderSend
from app.orders.states import (
    AT_LAB,
    Attention,
    ChoiceEvidence,
    ChoiceMode,
    ChosenBy,
    DeclineReason,
    EventReason,
    OrderStatus,
    RecollectionReason,
    ReleaseReason,
    SendEnd,
)
from app.security import crypto

#: From these the lab knows the patient will come (or came): it sees the full phone to arrange collection (O-14).
_PHONE_VISIBLE = frozenset({OrderStatus.ACCEPTED, OrderStatus.SAMPLE_COLLECTED, OrderStatus.IN_TESTING,
                            OrderStatus.REPORT_READY, OrderStatus.COMPLETED})


def require_lab(caller: Any) -> None:
    if caller.is_operator or caller.member_kind != MemberKind.LAB:
        raise ApiError(403, "LAB_ONLY", "Only labs use these routes", None)


def _lab_clauses(lab_id: uuid.UUID) -> list:
    return [Order.lab_member_id == lab_id, Order.status.in_(sorted(AT_LAB | {OrderStatus.CANCELLED}))]


def lab_list_clauses(lab_id: uuid.UUID, statuses: list[OrderStatus] | None = None, *, critical: bool | None = None,
                     overdue: bool | None = None) -> list:
    """The lab's list filter — ONE rule for the list and its count-only route (plan WEB B3); web review round 2 (Z-5):
    the ``critical`` and ``overdue`` filters are the counts' own clauses (``open_alert_clause``, ``overdue_clause``)."""
    clauses = _lab_clauses(lab_id)
    if statuses:
        clauses.append(Order.status.in_(statuses))
    if critical is not None:
        clauses.append(open_alert_clause(lab_id) if critical else not_(open_alert_clause(lab_id)))
    if overdue is not None:
        clauses.append(overdue_clause() if overdue else not_(overdue_clause()))
    return clauses


def overdue_clause():
    """The lab view's ``overdue`` (``_result_view``): reportable and the result-stall alert went out."""
    from app.orders.states import REPORTABLE
    return and_(Order.status.in_(sorted(REPORTABLE)), Order.stall_alerted_at.is_not(None))


def open_alert_clause(lab_id: uuid.UUID):
    """An open critical alert on one of THIS lab's reports of the order (the lab view's ``critical_alert`` not yet
    acknowledged; ``results.service.open_alert_conditions`` — a withdrawn report's alert is not open). ONE rule for the
    lab's list marks and filter, its count (plan WEB B3) and the clinic's phone in its order view (Z-5)."""
    from sqlalchemy import exists
    from sqlalchemy.orm import aliased

    from app.results.models import CriticalAlert, OrderReport
    from app.results.service import open_alert_conditions
    mine = aliased(OrderReport)     # open_alert_conditions has its own OrderReport subquery: never correlate into it
    return exists(select(CriticalAlert.id).join(mine, mine.id == CriticalAlert.report_id).where(
        CriticalAlert.order_id == Order.id, mine.lab_member_id == lab_id, *open_alert_conditions()))


async def _marks(db: AsyncSession, lab_id: uuid.UUID, order_ids: list[uuid.UUID]) -> dict:
    """{order id: (critical_open, overdue)} — the SQL clauses themselves, never a Python copy of them."""
    if not order_ids:
        return {}
    rows = await db.execute(select(Order.id, open_alert_clause(lab_id), overdue_clause()).where(
        Order.id.in_(order_ids)))
    return {order_id: (bool(critical), bool(late)) for order_id, critical, late in rows.all()}


async def lab_orders(db: AsyncSession, lab_id: uuid.UUID, *, statuses: list[OrderStatus] | None, limit: int,
                     offset: int, critical: bool | None = None, overdue: bool | None = None
                     ) -> tuple[list[Order], int]:
    clauses = lab_list_clauses(lab_id, statuses, critical=critical, overdue=overdue)
    total = (await db.execute(select(func.count()).select_from(Order).where(*clauses))).scalar_one()
    rows = list((await db.execute(select(Order).where(*clauses).order_by(Order.status_changed_at.desc(), Order.id)
                                  .limit(limit).offset(offset))).scalars())
    return rows, total


async def lab_order(db: AsyncSession, lab_id: uuid.UUID, order_id: uuid.UUID) -> Order:
    order = (await db.execute(select(Order).where(Order.id == order_id, *_lab_clauses(lab_id)))).scalar_one_or_none()
    if order is None:
        raise ApiError(404, "ORDER_NOT_FOUND", "No order with this id at your lab", "order_id")
    return order


async def _locked(db: AsyncSession, caller: Any, order_id: uuid.UUID) -> tuple[Order, Member]:
    """Member rows (sender, clinic, THIS lab) and the doctor FOR SHARE, then the order FOR UPDATE. Returns the order and
    the freshly read lab row."""
    order = await lab_order(db, caller.member_id, order_id)
    lab = await service.lock_parties(db, order, caller.member_id)
    order = await service.lock_order(db, order.id)
    if order.lab_member_id != caller.member_id:  # moved away while we waited
        raise ApiError(404, "ORDER_NOT_FOUND", "No order with this id at your lab", "order_id")
    return order, lab


def _not_suspended(lab: Member) -> None:
    """Checked on the LOCKED row (round 1, I6), never on the flag read at authentication."""
    if lab.suspended_at is not None:
        raise ApiError(403, "MEMBER_SUSPENDED", "This member is suspended and cannot start new business", None)


def _may_accept(lab: Member) -> None:
    """Plan 07 review round 1 (K-1): a lab suspended for NON_PAYMENT keeps the orders patients already sent it and may
    still accept them (a money reason never undoes a patient's choice); any other suspension refuses (R-01)."""
    from app.members.models import SuspensionReason
    if lab.suspension_reason != SuspensionReason.NON_PAYMENT:
        _not_suspended(lab)


async def accept(db: AsyncSession, caller: Any, order_id: uuid.UUID) -> Order:
    order, lab = await _locked(db, caller, order_id)
    # Only a SENT order is accepted: going back to ACCEPTED after the sample is "recollection needed", with a reason
    # (round 1, I3b) — the table allows the move, this door does not.
    if order.status != OrderStatus.SENT:
        raise ApiError(409, "ORDER_STATE_CONFLICT", "Only an order not yet accepted can be accepted", None)
    _may_accept(lab)
    await service.transition(db, order, OrderStatus.ACCEPTED, actor=service.member_actor(caller))
    return order


async def progress(db: AsyncSession, caller: Any, order_id: uuid.UUID, target: OrderStatus) -> Order:
    """SAMPLE_COLLECTED / IN_TESTING: existing work — allowed to a suspended lab (R-01).
    Round 2 (ruling D-7): after a partial report a new sample was asked for (REPORT_READY stays, R4B-7); "sample
    collected" then records SAMPLE_RECOLLECTED without a status change — that is what answers the recollection flag."""
    from app.orders.states import AFTER_SAMPLE, EventKind, check_action
    from app.results.service import recompute_attention
    order, lab = await _locked(db, caller, order_id)
    actor = service.member_actor(caller)
    # Round 3 (data C-2): the action's own from-states first — "in testing" never moves a reported order back.
    check_action("sample-collected" if target == OrderStatus.SAMPLE_COLLECTED else "in-testing", order.status)
    if order.status == OrderStatus.REPORT_READY and target == OrderStatus.SAMPLE_COLLECTED:
        asked = (await db.execute(select(func.max(OrderEvent.seq)).where(
            OrderEvent.order_id == order.id, OrderEvent.kind == EventKind.RECOLLECTION_REQUESTED))).scalar_one()
        collected = (await db.execute(select(func.max(OrderEvent.seq)).where(
            OrderEvent.order_id == order.id, OrderEvent.kind == EventKind.SAMPLE_RECOLLECTED))).scalar_one()
        if asked is None or (collected or 0) > asked:
            raise ApiError(409, "ORDER_STATE_CONFLICT", "No new sample was asked for on this order", None)
        order.result_progress_at = func.now()       # a new sample is progress: the result-stall wait restarts
        order.stall_alerted_at = None
        await db.flush()
        await service.record_event(db, order, kind=EventKind.SAMPLE_RECOLLECTED, from_status=order.status,
                                   to_status=order.status, actor=actor, send_id=order.current_send_id, lab_id=lab.id)
    else:
        await service.transition(db, order, target, actor=actor)
    if order.status in AFTER_SAMPLE:
        await recompute_attention(db, order)
        await db.flush()
    return order


async def decline(db: AsyncSession, caller: Any, order_id: uuid.UUID, reason: DeclineReason,
                  note: str | None) -> Order:
    """SENT → DECLINED (reason recorded) → immediately AWAITING_PATIENT_CHOICE; the patient is told to choose another
    lab and the clinic sees the order flagged."""
    service.refuse_identifiers_in_text(note, "note")
    order, lab = await _locked(db, caller, order_id)
    if order.status != OrderStatus.SENT:
        raise ApiError(409, "ORDER_STATE_CONFLICT", "Only an order not yet accepted can be declined", None)
    send = await service.end_current_send(db, order, SendEnd.DECLINED)
    send.decline_reason = reason
    send.decline_note = note
    actor = service.member_actor(caller)
    await service.transition(db, order, OrderStatus.DECLINED, actor=actor, reason=EventReason.LAB_DECLINED,
                             send_id=send.id, lab_id=lab.id)
    await service.leave_lab(db, order, actor=actor, reason=EventReason.LAB_DECLINED, end=SendEnd.DECLINED)
    order.attention = Attention.LAB_DECLINED
    await db.flush()
    await service.message_patient(db, order, MessageTemplate.ORDER_CHOOSE_AGAIN, lab=lab)
    return order


async def release(db: AsyncSession, caller: Any, order_id: uuid.UUID, reason: ReleaseReason,
                  note: str | None) -> Order:
    """ACCEPTED (no sample yet) → AWAITING_PATIENT_CHOICE (round 1, I3a): the lab cannot do it after all. A reason is
    required; the patient is told plainly and chooses again; the clinic sees the flag."""
    service.refuse_identifiers_in_text(note, "note")
    order, lab = await _locked(db, caller, order_id)
    if order.status != OrderStatus.ACCEPTED:
        raise ApiError(409, "ORDER_STATE_CONFLICT", "Only an accepted order without a sample can be released", None)
    send = await service.end_current_send(db, order, SendEnd.RELEASED)
    send.release_reason = reason
    send.release_note = note  # round 2: its own column (was written into decline_note)
    await service.leave_lab(db, order, actor=service.member_actor(caller), reason=EventReason.LAB_RELEASED,
                            end=SendEnd.RELEASED)
    order.attention = Attention.LAB_RELEASED
    await db.flush()
    await service.message_patient(db, order, MessageTemplate.ORDER_CHOOSE_AGAIN, lab=lab, why="released")
    return order


async def recollection(db: AsyncSession, caller: Any, order_id: uuid.UUID, reason: RecollectionReason,
                       note: str | None) -> Order:
    """SAMPLE_COLLECTED / IN_TESTING → ACCEPTED (round 1, I3b): the sample must be taken again. Patient and clinic told.
    Plan 04B (ruling R4B-7): after a PARTIAL report (REPORT_READY) a new sample for the pending tests is allowed
    WITHOUT moving the status back — the results already sent stay valid; the event RECOLLECTION_REQUESTED records it and
    counts toward the same per-send limit."""
    from app.orders.states import EventKind
    service.refuse_identifiers_in_text(note, "note")
    order, lab = await _locked(db, caller, order_id)
    if order.status not in (OrderStatus.SAMPLE_COLLECTED, OrderStatus.IN_TESTING, OrderStatus.REPORT_READY):
        raise ApiError(409, "ORDER_STATE_CONFLICT", "Only an order with a sample (and tests still pending) can need a "
                       "new sample", None)
    # Counted per SEND (round 3): an order the patient moved to a new lab starts again there.
    done = (await db.execute(select(func.count()).select_from(OrderEvent).where(
        OrderEvent.order_id == order.id, OrderEvent.send_id == order.current_send_id,
        OrderEvent.reason == EventReason.RECOLLECTION_NEEDED))).scalar_one()
    if done >= get_settings().ORDER_MAX_RECOLLECTIONS:
        # Round 2: each one texts the patient; past the limit the lab reports, or the clinic and lab talk.
        raise ApiError(409, "RECOLLECTION_LIMIT_REACHED", "This order has had the most new samples allowed. Report "
                       "what you can and mark the other tests not performed (they then close the order).", None)
    send = await service.current_send(db, order)
    send.recollection_reason = reason  # the latest; every one is also kept on its own event (round 2)
    send.recollection_note = note
    if order.status == OrderStatus.REPORT_READY:
        await service.record_event(db, order, kind=EventKind.RECOLLECTION_REQUESTED, from_status=order.status,
                                   to_status=order.status, actor=service.member_actor(caller),
                                   reason=EventReason.RECOLLECTION_NEEDED, send_id=order.current_send_id,
                                   lab_id=lab.id, recollection_reason=reason, note=note)
    else:
        await service.transition(db, order, OrderStatus.ACCEPTED, actor=service.member_actor(caller),
                                 reason=EventReason.RECOLLECTION_NEEDED, lab_id=lab.id, recollection_reason=reason,
                                 note=note)
    from app.results.service import recompute_attention
    # Plan 04B round 1 (data I-2): a new sample restarts the result-stall clock even without a status change.
    if order.status == OrderStatus.REPORT_READY:      # no status change: restart the wait here (ACCEPTED restarts it)
        order.result_progress_at = func.now()
        order.stall_alerted_at = None
    await db.flush()
    await recompute_attention(db, order)   # RECOLLECTION_NEEDED, unless an unacknowledged critical result keeps its own
    await db.flush()
    await service.message_patient(db, order, MessageTemplate.ORDER_RECOLLECTION, lab=lab)
    return order


async def make_unavailable(db: AsyncSession, lab_id: uuid.UUID) -> int:
    """Outbox handler body (``lab.unavailable``), enqueued by a SUSPENSION only (round 1, I1). Idempotent: only orders
    still SENT to this lab move, and only while the lab is still suspended — and never for a NON_PAYMENT suspension
    (plan 07 review round 1, K-1). Lock order as everywhere: the order's member rows (sender, clinic, this lab) and
    doctor FOR SHARE, then the order (round 1 minor). Returns how many."""
    from app.members.models import SuspensionReason
    moved = 0
    candidates = (await db.execute(select(Order.id).where(Order.lab_member_id == lab_id,
                                                          Order.status == OrderStatus.SENT))).scalars().all()
    for order_id in candidates:
        order = await db.get(Order, order_id)
        lab = await service.lock_parties(db, order, lab_id)
        if lab is None or lab.suspended_at is None or lab.suspension_reason == SuspensionReason.NON_PAYMENT:
            return moved
        order = await service.lock_order(db, order_id)
        if order.status != OrderStatus.SENT or order.lab_member_id != lab_id:
            continue
        await service.leave_lab(db, order, actor=service.SYSTEM_ACTOR, reason=EventReason.LAB_UNAVAILABLE,
                                end=SendEnd.LAB_UNAVAILABLE)
        order.attention = Attention.LAB_UNAVAILABLE
        await db.flush()
        await service.message_patient(db, order, MessageTemplate.ORDER_CHOOSE_AGAIN, lab=lab, why="unavailable")
        moved += 1
    return moved


async def announce_unavailable(db: AsyncSession, member: Member) -> None:
    """Called in a LAB's suspension transaction: hand the moving of its SENT orders to the worker."""
    if member.kind == MemberKind.LAB:
        from app.outbox.service import enqueue
        await enqueue(db, event_type="lab.unavailable", payload={"member_id": member.id}, member_id=member.id)


# =========================================================================== "decide later" codes at the counter


async def _count_attempt(db: AsyncSession, lab_id: uuid.UUID, digest: str | None, kind: str,
                         found: bool | None = None, send_otp: bool = False) -> uuid.UUID:
    """Count this attempt and COMMIT at once: nothing afterwards — a 404, a 409, a wrong OTP, a crash — can roll it
    back. Called BEFORE any branch on whether the code exists. ``send_otp`` RESERVES one OTP message for this code in
    the same locked transaction (round 1, I5: the per-code cap holds under concurrency).

    Windows (one hour, database clock): the lab's own lookups and, separately, its redemptions (anti-enumeration,
    round 1 O-13); per CODE — OTP messages sent (anti-spray), redemptions by THIS lab (one lab's failures never block
    another), DISTINCT labs (a lab already trying continues). A fresh code from the patient has a new digest: fresh
    windows. Lock order: the lab's counter, then the code's."""
    s = get_settings()
    recent = OrderCodeAttempt.created_at > func.now() - text("interval '1 hour'")
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"order-code-lab:{lab_id}"})
    mine = (await db.execute(select(func.count()).select_from(OrderCodeAttempt).where(
        OrderCodeAttempt.lab_member_id == lab_id, OrderCodeAttempt.kind == kind, recent))).scalar_one()
    refused = mine >= (s.ORDER_CODE_LOOKUPS_PER_LAB_PER_HOUR if kind == "LOOKUP"
                       else s.ORDER_CODE_REDEEMS_PER_LAB_PER_HOUR)
    if digest is not None and not refused:
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"order-code:{digest}"})
        on_code = [OrderCodeAttempt.code_digest == digest, recent]
        labs = set((await db.execute(select(OrderCodeAttempt.lab_member_id).where(*on_code).distinct())).scalars())
        if lab_id not in labs and len(labs) >= s.ORDER_CODE_LABS_PER_CODE_PER_HOUR:
            refused = True
        elif kind == "LOOKUP" and send_otp:
            sent = (await db.execute(select(func.count()).select_from(OrderCodeAttempt).where(
                *on_code, OrderCodeAttempt.otp_sent.is_(True)))).scalar_one()
            refused = sent >= s.ORDER_CODE_OTP_SENDS_PER_CODE_PER_HOUR
        elif kind == "REDEEM":
            by_me = (await db.execute(select(func.count()).select_from(OrderCodeAttempt).where(
                *on_code, OrderCodeAttempt.kind == "REDEEM", OrderCodeAttempt.lab_member_id == lab_id))).scalar_one()
            refused = by_me >= s.ORDER_CODE_REDEEMS_PER_LAB_PER_CODE_PER_HOUR
    if refused:
        await db.rollback()
        raise ApiError(429, "TOO_MANY_CODE_ATTEMPTS", "Too many order code attempts. Try again later.", None)
    attempt = OrderCodeAttempt(lab_member_id=lab_id, kind=kind, code_digest=digest, found=found, otp_sent=send_otp)
    db.add(attempt)
    await db.flush()
    await db.commit()  # ★ counted (and the OTP slot reserved) for good before anything else can fail
    return attempt.id


def _code_not_found() -> ApiError:
    return ApiError(404, "ORDER_CODE_NOT_FOUND", "No order is waiting with this code. Check it with the patient.",
                    "code")


def _not_redeemed() -> ApiError:
    """THE answer for every failed redemption: unknown code, wrong or expired OTP, another lab's challenge, an order
    no longer waiting, or a lab that cannot take it now. No oracle (security review)."""
    return ApiError(401, "CODE_NOT_REDEEMED", "The order code or the patient's confirmation code is not valid here. "
                                              "Check both with the patient and try again.", None)


def _typed(typed: str) -> tuple[str | None, list[str]]:
    """``(digest to record, every digest the code may be stored under)``."""
    normal = patients.normalise_code(typed)
    return (patients.code_digest(normal), patients.code_digests(normal)) if normal else (None, [])


async def request_code_otp(db: AsyncSession, caller: Any, typed: str) -> tuple[uuid.UUID, int, str]:
    from app.people.models import OtpPurpose
    from app.people.service import _new_challenge
    digest, digests = _typed(typed)
    order = None
    if digests:
        order = (await db.execute(select(Order).where(Order.code_digest.in_(digests),
                                                      Order.status == OrderStatus.AWAITING_PATIENT_CHOICE))
                 ).scalar_one_or_none()
    # Decide (read-only) BEFORE counting whether an OTP will be sent, so the count and the reservation are one step.
    refusal: ApiError | None = None
    lab = await db.get(Member, caller.member_id)
    if order is not None:
        try:
            _not_suspended(lab)
            await service.lab_prices(db, lab, await service.order_test_ids(db, order.id))
        except ApiError as refused:
            refusal = refused
    order_id = order.id if order is not None else None
    # The OTP slot is reserved here; if sending fails below it stays counted (fail closed).
    attempt_id = await _count_attempt(db, caller.member_id, digest, "LOOKUP", found=order is not None,
                                      send_otp=order is not None and refusal is None)
    if order_id is None:
        raise _code_not_found()
    if refusal is not None:
        raise refusal
    order = await db.get(Order, order_id)
    if order.status != OrderStatus.AWAITING_PATIENT_CHOICE:
        raise _code_not_found()
    try:
        challenge_id, expires_in = await _new_challenge(
            db, destination=crypto.decrypt(order.phone_encrypted), channel=Channel.SMS,
            purpose=OtpPurpose.ORDER_CODE_AT_LAB, order_id=order.id, requested_by_member_id=caller.member_id)
    except ApiError as refused:
        if refused.status_code == 429:  # no message went out: give the code's OTP slot back (round 2)
            await db.rollback()
            await db.execute(update(OrderCodeAttempt).where(OrderCodeAttempt.id == attempt_id).values(otp_sent=False))
            await db.commit()
        raise
    return challenge_id, expires_in, order.phone_mask


async def redeem_code(db: AsyncSession, caller: Any, typed: str, challenge_id: uuid.UUID, otp: str) -> Order:
    """Counted first; the order comes from the OTP challenge THIS lab asked for (not from the typed code); the typed
    code must match it; then the OTP. Every failure is the same 401."""
    from app.people.models import OtpChallenge, OtpPurpose
    from app.people.service import _use_code
    digest, digests = _typed(typed)
    await _count_attempt(db, caller.member_id, digest, "REDEEM")
    try:
        order_id = (await db.execute(select(OtpChallenge.order_id).where(
            OtpChallenge.id == challenge_id, OtpChallenge.purpose == OtpPurpose.ORDER_CODE_AT_LAB,
            OtpChallenge.requested_by_member_id == caller.member_id))).scalar_one_or_none()
        order = await db.get(Order, order_id) if order_id else None
        if (order is None or not digests or order.code_digest is None
                or not any(hmac.compare_digest(order.code_digest, d) for d in digests)
                or order.status != OrderStatus.AWAITING_PATIENT_CHOICE):
            raise _not_redeemed()
        # Lock the order BEFORE consuming the OTP (round 1, found by the two-labs race): consuming updates the
        # challenge row a second time in this transaction, which makes Postgres re-check its order_id foreign key
        # (FOR KEY SHARE on the order); two labs each holding that share then both waiting for FOR UPDATE deadlock.
        lab = await service.lock_parties(db, order, caller.member_id)
        _not_suspended(lab)
        order = await service.lock_order(db, order.id)
        if order.status != OrderStatus.AWAITING_PATIENT_CHOICE or order.code_digest not in digests:
            raise _not_redeemed()
        await _use_code(db, challenge_id, otp, OtpPurpose.ORDER_CODE_AT_LAB,
                        bound=(OtpChallenge.order_id == order.id,
                               OtpChallenge.requested_by_member_id == caller.member_id))
        await service.send_to_lab(db, order, lab, service.Choice(
            mode=ChoiceMode.PATIENT_CODE_AT_LAB, chosen_by=ChosenBy.PATIENT_AT_LAB_WITH_CODE,
            evidence=ChoiceEvidence.LAB_CODE_OTP, evidence_actor_type=caller.actor_type,
            evidence_actor=actor_handle(caller), evidence_ref=challenge_id), actor=service.member_actor(caller))
    except ApiError as refused:
        if refused.status_code == 429:
            raise
        raise _not_redeemed() from None
    return order


# =========================================================================== what the lab sees


async def lab_view(db: AsyncSession, order: Order) -> dict:
    """The order's own patient snapshot (round 1, C1). The full phone, pregnancy and LMP once the lab has accepted (O-14,
    round 2) — not before, not after a cancel."""
    accepted = order.status in _PHONE_VISIBLE
    doctor = await db.get(Doctor, order.doctor_id) if order.doctor_id else None
    clinic = await db.get(Member, order.clinic_member_id) if order.clinic_member_id else None
    family = order.family_account_ref is not None
    app = await db.get(Member, order.sender_member_id) if family else None
    sends = await service.sends_of(db, order.id, lab_id=order.lab_member_id) if order.lab_member_id else []
    send = sends[-1] if sends else None
    return {
        "id": order.id, "short_ref": service.short_ref(order.id), "order_kind": order.order_kind,
        "status": order.status, "status_changed_at": order.status_changed_at, "urgency": order.urgency,
        "tests": await service.tests_of(db, order.id), "clinical_note": order.clinical_note,
        "fasting": order.fasting,
        # Round 2 (R2-1): pregnancy and LMP follow the phone rule — only once the lab has accepted, never after.
        "pregnancy": order.pregnancy if accepted else None, "lmp_date": order.lmp_date if accepted else None,
        "patient": {"full_name": order.patient_name, "birth_date": order.patient_birth_date,
                    "age_years": order.patient_age_years, "sex": order.patient_sex, "phone_mask": order.phone_mask,
                    "phone": crypto.decrypt(order.phone_encrypted) if accepted else None},
        "doctor": {"full_name": doctor.full_name, "council": doctor.council,
                   "registration_number": doctor.registration_number} if doctor else None,
        "clinic": {"id": clinic.id, "name": clinic.legal_name} if clinic else None,
        "ordered_through": {"id": app.id, "name": app.legal_name} if app else None,
        "no_doctor": order.doctor_id is None, "patient_is_minor": order.patient_is_minor if family else None,
        "chosen_by": send.chosen_by if send else None, "choice_mode": send.choice_mode if send else None,
        "sent_at": send.sent_at if send else None,
        "total_price_paise": send.total_price_paise if send else None,
        "prices": send.prices if send else [],
        "recollection_reason": send.recollection_reason if send else None,
        "recollection_note": send.recollection_note if send else None,
        "recollections": send.recollections if send else 0,
        "clinic_phone": await _clinic_phone_while_alert_open(db, order, clinic),
        **await _result_view(db, order),
    }


async def _clinic_phone_while_alert_open(db: AsyncSession, order: Order, clinic: Member | None) -> str | None:
    """Web review round 2 (Z-5, UX2-7): the CLINIC's registered contact number while a critical alert on this lab's
    reports of the order is open — so the lab can phone the clinic, design §4.2a. Round 3 (AA-7, SEC3-2): that number is
    the clinic's ONE contact given at joining — its security contact (invites, key claims, contact-change warnings go
    there) and, for a one-doctor clinic, often the doctor's own mobile; it is already texted about critical results.
    The doctor's LOGIN phone is never read here (owner question OD-W11, reworded); null for a family order (no clinic:
    the lab phones the patient, whose number it already sees)."""
    if clinic is None or order.lab_member_id is None:
        return None
    from app.results.critical import member_contact_phone
    open_ = (await db.execute(select(Order.id).where(Order.id == order.id, open_alert_clause(order.lab_member_id))
                              )).first() is not None
    return member_contact_phone(clinic) if open_ else None


async def _result_view(db: AsyncSession, order: Order) -> dict:
    """Plan 04B: what is reported and pending, the lab's reports, the critical alert ("not yet acknowledged" — so the
    lab can phone the clinic, design §4.2a) and whether the result is overdue."""
    from app.orders.states import REPORTABLE
    from app.results import service as results
    reported, pending = await results.coverage_codes(db, order.id)
    reports = [{"id": r.id, "version": r.version, "kind": r.kind, "status": r.status, "tests": r.tests,
                "critical": r.critical, "created_at": r.created_at} for r in await results.report_outs(db, order.id)]
    return {"tests_reported": reported, "tests_pending": pending, "reports": reports,
            "tests_not_performed": await results.not_performed_out(db, order.id),
            "critical_alert": await results.latest_alert(db, order.id, lab_id=order.lab_member_id),   # B-1
            "overdue": order.status in REPORTABLE and order.stall_alerted_at is not None}


async def lab_summaries(db: AsyncSession, lab_id: uuid.UUID, orders: list[Order]) -> list[dict]:
    """Web review round 2 (Z-5): each row also carries its reference, whether a critical alert on this lab's reports is
    open, whether it is overdue (the counts' clauses) and whether it has no doctor (a family order: phone the patient)."""
    if not orders:
        return []
    from app.catalogue.models import CatalogueTest
    codes: dict = {o.id: [] for o in orders}
    for order_id, code in (await db.execute(
            select(OrderItem.order_id, CatalogueTest.code).join(CatalogueTest, CatalogueTest.id == OrderItem.test_id)
            .where(OrderItem.order_id.in_(codes)).order_by(OrderItem.position))).all():
        codes[order_id].append(code)
    sent = dict((await db.execute(select(OrderSend.id, OrderSend.sent_at).where(
        OrderSend.id.in_({o.current_send_id for o in orders if o.current_send_id})))).all())
    marks = await _marks(db, lab_id, [o.id for o in orders])
    return [{"id": o.id, "short_ref": service.short_ref(o.id), "order_kind": o.order_kind, "status": o.status,
             "status_changed_at": o.status_changed_at, "urgency": o.urgency, "patient_name": o.patient_name,
             "tests": codes[o.id], "sent_at": sent.get(o.current_send_id),
             "critical_open": marks[o.id][0], "overdue": marks[o.id][1], "no_doctor": o.doctor_id is None}
            for o in orders]

