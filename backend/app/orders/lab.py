"""The lab's side of an order (design §4.1 step 3, §4.3): incoming orders, accept / decline / sample collected / in
testing, "decide later" codes redeemed at the counter, and what happens when a lab becomes unavailable.

★ A lab sees ONLY orders currently at it (SENT onwards, or cancelled while at it). An order the patient moved, the lab
  declined, or that left because the lab became unavailable disappears from its list; its own send row stays.
★ R-01: accepting a SENT order or redeeming a code is NEW business (a suspended lab, or one waiting for re-verification,
  cannot); work on orders it already accepted continues (sample, testing — and plan 04B's results).
★ Ruling O-8 (carry-forward): when a lab is suspended or flagged for re-verification, its SENT-but-not-accepted orders
  go back to the patient's choice (reason LAB_UNAVAILABLE) — through the outbox (``lab.unavailable``), so the
  suspension's own transaction never locks order rows (one lock order). The patient is told to choose another lab;
  the clinic sees the order flagged ``LAB_UNAVAILABLE``.
★ Codes: a lab types the code the patient shows; the patient's phone gets an OTP naming the lab; the lab types it
  back. Every lookup counts toward ``ORDER_CODE_REQUESTS_PER_LAB_PER_HOUR`` — found or not — and that count is
  committed even when the answer is 404 (DONT-DO #18).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import actor_handle
from app.config import get_settings
from app.errors import ApiError
from app.members.models import Channel, Doctor, Member, MemberKind
from app.messaging.models import MessageTemplate
from app.orders import patients, service
from app.orders.models import Order, OrderCodeAttempt, OrderItem, OrderSend, Patient
from app.orders.states import (
    AT_LAB,
    Attention,
    ChoiceEvidence,
    ChoiceMode,
    ChosenBy,
    DeclineReason,
    EventReason,
    OrderStatus,
    SendEnd,
)
from app.security import crypto


def require_lab(caller: Any) -> None:
    if caller.is_operator or caller.member_kind != MemberKind.LAB:
        raise ApiError(403, "LAB_ONLY", "Only labs use these routes", None)


def _lab_clauses(lab_id: uuid.UUID) -> list:
    return [Order.lab_member_id == lab_id, Order.status.in_(sorted(AT_LAB | {OrderStatus.CANCELLED}))]


async def lab_orders(db: AsyncSession, lab_id: uuid.UUID, *, statuses: list[OrderStatus] | None, limit: int,
                     offset: int) -> tuple[list[Order], int]:
    clauses = _lab_clauses(lab_id)
    if statuses:
        clauses.append(Order.status.in_(statuses))
    total = (await db.execute(select(func.count()).select_from(Order).where(*clauses))).scalar_one()
    rows = list((await db.execute(select(Order).where(*clauses).order_by(Order.status_changed_at.desc(), Order.id)
                                  .limit(limit).offset(offset))).scalars())
    return rows, total


async def lab_order(db: AsyncSession, lab_id: uuid.UUID, order_id: uuid.UUID) -> Order:
    order = (await db.execute(select(Order).where(Order.id == order_id, *_lab_clauses(lab_id)))).scalar_one_or_none()
    if order is None:
        raise ApiError(404, "ORDER_NOT_FOUND", "No order with this id at your lab", "order_id")
    return order


async def _locked(db: AsyncSession, caller: Any, order_id: uuid.UUID) -> Order:
    order = await lab_order(db, caller.member_id, order_id)
    await service.lock_parties(db, order, caller.member_id)
    order = await service.lock_order(db, order.id)
    if order.lab_member_id != caller.member_id:  # moved away while we waited
        raise ApiError(404, "ORDER_NOT_FOUND", "No order with this id at your lab", "order_id")
    return order


def _new_business(caller: Any) -> None:
    if caller.suspended:
        raise ApiError(403, "MEMBER_SUSPENDED", "This member is suspended and cannot start new business", None)
    if caller.reverification_required:
        raise ApiError(403, "MEMBER_REVERIFICATION_REQUIRED",
                       "Changed details are waiting for the network operator's check", None)


async def accept(db: AsyncSession, caller: Any, order_id: uuid.UUID) -> Order:
    _new_business(caller)
    order = await _locked(db, caller, order_id)
    await service.transition(db, order, OrderStatus.ACCEPTED, actor=service.member_actor(caller))
    return order


async def progress(db: AsyncSession, caller: Any, order_id: uuid.UUID, target: OrderStatus) -> Order:
    """SAMPLE_COLLECTED / IN_TESTING: existing work — allowed to a suspended lab (R-01)."""
    order = await _locked(db, caller, order_id)
    await service.transition(db, order, target, actor=service.member_actor(caller))
    return order


async def decline(db: AsyncSession, caller: Any, order_id: uuid.UUID, reason: DeclineReason,
                  note: str | None) -> Order:
    """SENT → DECLINED (reason recorded) → immediately AWAITING_PATIENT_CHOICE; the patient is told to choose another
    lab and the clinic sees the order flagged."""
    order = await _locked(db, caller, order_id)
    if order.status != OrderStatus.SENT:
        raise ApiError(409, "ORDER_STATE_CONFLICT", "Only an order not yet accepted can be declined", None)
    lab = await db.get(Member, caller.member_id)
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


async def make_unavailable(db: AsyncSession, lab_id: uuid.UUID) -> int:
    """Outbox handler body (``lab.unavailable``). Idempotent: only orders still SENT to this lab move, and only while
    the lab is still suspended or waiting for re-verification. Returns how many moved."""
    lab = await service.share_member(db, lab_id)
    if lab is None or (lab.suspended_at is None and lab.reverification_required_at is None):
        return 0
    moved = 0
    candidates = (await db.execute(select(Order.id).where(Order.lab_member_id == lab_id,
                                                          Order.status == OrderStatus.SENT))).scalars().all()
    for order_id in candidates:
        order = await db.get(Order, order_id)
        await service.lock_parties(db, order)
        order = await service.lock_order(db, order_id)
        if order.status != OrderStatus.SENT or order.lab_member_id != lab_id:
            continue
        await service.leave_lab(db, order, actor=service.SYSTEM_ACTOR, reason=EventReason.LAB_UNAVAILABLE,
                                end=SendEnd.LAB_UNAVAILABLE)
        order.attention = Attention.LAB_UNAVAILABLE
        await db.flush()
        await service.message_patient(db, order, MessageTemplate.ORDER_CHOOSE_AGAIN, lab=lab)
        moved += 1
    return moved


async def announce_unavailable(db: AsyncSession, member: Member) -> None:
    """Called in the suspension / re-verification transaction of a LAB: hand the moving of its orders to the worker."""
    if member.kind == MemberKind.LAB:
        from app.outbox.service import enqueue
        await enqueue(db, event_type="lab.unavailable", payload={"member_id": member.id}, member_id=member.id)


# =========================================================================== "decide later" codes at the counter


async def _count_attempt(db: AsyncSession, lab_id: uuid.UUID, digest: str | None, kind: str,
                         found: bool | None = None) -> uuid.UUID:
    """Count this attempt, then COMMIT at once (security review): nothing afterwards — a 404, a 409, a wrong OTP, a
    crash — can roll it back. Called BEFORE any branch on whether the code exists. Returns the attempt's id.

    Windows (one hour, database clock): the LAB's own allowance (all its lookups and redemptions: anti-enumeration);
    and per CODE — OTP messages sent (anti-spray), redemptions by THIS lab (so one lab's failures never block another
    lab), and how many DIFFERENT labs may try it (a lab already trying continues). A fresh code from the patient has a
    new digest, so its windows start empty. Lock order: the lab's counter, then the code's."""
    settings = get_settings()
    hour_ago = func.now() - text("interval '1 hour'")
    recent = OrderCodeAttempt.created_at > hour_ago
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"order-code-lab:{lab_id}"})
    by_lab = (await db.execute(select(func.count()).select_from(OrderCodeAttempt).where(
        OrderCodeAttempt.lab_member_id == lab_id, recent))).scalar_one()
    refused = by_lab >= settings.ORDER_CODE_REQUESTS_PER_LAB_PER_HOUR
    if digest is not None and not refused:
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"order-code:{digest}"})
        on_code = [OrderCodeAttempt.code_digest == digest, recent]
        labs = set((await db.execute(select(OrderCodeAttempt.lab_member_id).where(*on_code).distinct())).scalars())
        if lab_id not in labs and len(labs) >= settings.ORDER_CODE_LABS_PER_CODE_PER_HOUR:
            refused = True
        elif kind == "LOOKUP":
            sent = (await db.execute(select(func.count()).select_from(OrderCodeAttempt).where(
                *on_code, OrderCodeAttempt.otp_sent.is_(True)))).scalar_one()
            refused = sent >= settings.ORDER_CODE_OTP_SENDS_PER_CODE_PER_HOUR
        else:
            mine = (await db.execute(select(func.count()).select_from(OrderCodeAttempt).where(
                *on_code, OrderCodeAttempt.kind == "REDEEM", OrderCodeAttempt.lab_member_id == lab_id))).scalar_one()
            refused = mine >= settings.ORDER_CODE_REDEEMS_PER_LAB_PER_CODE_PER_HOUR
    if refused:
        raise ApiError(429, "TOO_MANY_CODE_ATTEMPTS", "Too many order code attempts. Try again later.", None)
    attempt = OrderCodeAttempt(lab_member_id=lab_id, kind=kind, code_digest=digest, found=found)
    db.add(attempt)
    await db.flush()
    await db.commit()  # ★ counted for good before anything else can fail
    return attempt.id


def _code_not_found() -> ApiError:
    return ApiError(404, "ORDER_CODE_NOT_FOUND", "No order is waiting with this code. Check it with the patient.",
                    "code")


def _not_redeemed() -> ApiError:
    """THE answer for every failed redemption: unknown code, wrong or expired OTP, another lab's challenge, an order
    no longer waiting, or a lab that cannot take it now. No oracle (security review)."""
    return ApiError(401, "CODE_NOT_REDEEMED", "The order code or the patient's confirmation code is not valid here. "
                                              "Check both with the patient and try again.", None)


def _typed_digest(typed: str) -> str | None:
    normal = patients.normalise_code(typed)
    return patients.code_digest(normal) if normal else None


async def request_code_otp(db: AsyncSession, caller: Any, typed: str) -> tuple[uuid.UUID, int, str]:
    from app.people.models import OtpPurpose
    from app.people.service import _new_challenge
    _new_business(caller)
    digest = _typed_digest(typed)
    order = None
    if digest is not None:
        order = (await db.execute(select(Order).where(Order.code_digest == digest,
                                                      Order.status == OrderStatus.AWAITING_PATIENT_CHOICE))
                 ).scalar_one_or_none()
    attempt_id = await _count_attempt(db, caller.member_id, digest, "LOOKUP", found=order is not None)
    if order is None:
        raise _code_not_found()
    order = await db.get(Order, order.id)
    lab = await db.get(Member, caller.member_id)
    await service.lab_prices(db, lab, await service.order_test_ids(db, order.id))  # can it take it? ask before SMS
    challenge_id, expires_in = await _new_challenge(
        db, destination=crypto.decrypt(order.phone_encrypted), channel=Channel.SMS,
        purpose=OtpPurpose.ORDER_CODE_AT_LAB, order_id=order.id, requested_by_member_id=caller.member_id)
    from sqlalchemy import update
    await db.execute(update(OrderCodeAttempt).where(OrderCodeAttempt.id == attempt_id).values(otp_sent=True))
    return challenge_id, expires_in, order.phone_mask


async def redeem_code(db: AsyncSession, caller: Any, typed: str, challenge_id: uuid.UUID, otp: str) -> Order:
    """Counted first; the order comes from the OTP challenge THIS lab asked for (not from the typed code); the typed
    code must match it; then the OTP. Every failure is the same 401."""
    import hmac

    from app.people.models import OtpChallenge, OtpPurpose
    from app.people.service import _use_code
    _new_business(caller)
    digest = _typed_digest(typed)
    await _count_attempt(db, caller.member_id, digest, "REDEEM")
    try:
        order_id = (await db.execute(select(OtpChallenge.order_id).where(
            OtpChallenge.id == challenge_id, OtpChallenge.purpose == OtpPurpose.ORDER_CODE_AT_LAB,
            OtpChallenge.requested_by_member_id == caller.member_id))).scalar_one_or_none()
        order = await db.get(Order, order_id) if order_id else None
        if (order is None or digest is None or order.code_digest is None
                or not hmac.compare_digest(order.code_digest, digest)
                or order.status != OrderStatus.AWAITING_PATIENT_CHOICE):
            raise _not_redeemed()
        await _use_code(db, challenge_id, otp, OtpPurpose.ORDER_CODE_AT_LAB,
                        bound=(OtpChallenge.order_id == order.id,
                               OtpChallenge.requested_by_member_id == caller.member_id))
        lab = await service.lock_parties(db, order, caller.member_id)
        order = await service.lock_order(db, order.id)
        if order.status != OrderStatus.AWAITING_PATIENT_CHOICE or order.code_digest != digest:
            raise _not_redeemed()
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
    patient = await db.get(Patient, order.patient_id)
    doctor = await db.get(Doctor, order.doctor_id) if order.doctor_id else None
    clinic = await db.get(Member, order.clinic_member_id) if order.clinic_member_id else None
    sends = await service.sends_of(db, order.id, lab_id=order.lab_member_id)
    send = sends[-1] if sends else None
    return {
        "id": order.id, "status": order.status, "status_changed_at": order.status_changed_at,
        "urgency": order.urgency, "tests": await service.tests_of(db, order.id), "clinical_note": order.clinical_note,
        "patient": {"full_name": patient.full_name, "birth_date": patient.birth_date, "age_years": patient.age_years,
                    "sex": patient.sex, "phone_mask": order.phone_mask},
        "doctor": {"full_name": doctor.full_name, "council": doctor.council,
                   "registration_number": doctor.registration_number} if doctor else None,
        "clinic": {"id": clinic.id, "name": clinic.legal_name} if clinic else None,
        "chosen_by": send.chosen_by if send else None, "choice_mode": send.choice_mode if send else None,
        "sent_at": send.sent_at if send else None,
        "total_price_paise": send.total_price_paise if send else None,
        "prices": send.prices if send else [],
    }


async def lab_summaries(db: AsyncSession, orders: list[Order]) -> list[dict]:
    if not orders:
        return []
    names = dict((await db.execute(select(Patient.id, Patient.full_name).where(
        Patient.id.in_({o.patient_id for o in orders})))).all())
    from app.catalogue.models import CatalogueTest
    codes: dict = {o.id: [] for o in orders}
    for order_id, code in (await db.execute(
            select(OrderItem.order_id, CatalogueTest.code).join(CatalogueTest, CatalogueTest.id == OrderItem.test_id)
            .where(OrderItem.order_id.in_(codes)).order_by(OrderItem.position))).all():
        codes[order_id].append(code)
    sent = dict((await db.execute(select(OrderSend.id, OrderSend.sent_at).where(
        OrderSend.id.in_({o.current_send_id for o in orders if o.current_send_id})))).all())
    return [{"id": o.id, "status": o.status, "status_changed_at": o.status_changed_at, "urgency": o.urgency,
             "patient_name": names.get(o.patient_id, ""), "tests": codes[o.id],
             "sent_at": sent.get(o.current_send_id)} for o in orders]
