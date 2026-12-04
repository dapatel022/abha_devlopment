"""Orders: placing them, sending them to a lab, moving them through their states, cancelling, and reading them.

★ ONE WAY TO A LAB. ``send_to_lab`` is the only code that puts an order at a lab. It re-checks, under locks, that the
  sender may still send (design §7.2), that the lab can receive RIGHT NOW (§7.3, with priced tests) and still offers
  EVERY test on the order (an offer can be withdrawn between the list and the choice), snapshots the lab's own prices,
  and records how the lab was chosen with its evidence (§4.4). Its ``Choice`` combinations are exactly
  ``states.ALLOWED_CHOICES`` — the database refuses any other (``ck_order_sends_choice``): a doctor's pre-selection
  never reaches a lab without the staff tick or the patient's own confirmation ("no silent auto-send", §4.3).
★ ONE WAY TO CHANGE A STATUS. ``transition`` checks the table (and the database trigger checks it again), writes one
  ``order_events`` row with the next per-order sequence number, and queues the webhooks — all in the caller's
  transaction. Plan 04B calls it for REPORT_READY and COMPLETED.
★ LOCK ORDER (DONT-DO #20, #39): member rows (sender, clinic, lab) FOR SHARE → doctor FOR SHARE → order FOR UPDATE →
  its sends, and only THEN rows that reference the order (their foreign keys take FOR KEY SHARE on it). A concurrent
  suspension, doctor deactivation or offer change (each takes its member row FOR UPDATE) waits for us or we wait for
  it — never both.
  The TIMER path is the one exception: it locks the order first (``FOR UPDATE SKIP LOCKED``) and then writes rows that
  reference members (events, messages, webhook deliveries → FOR KEY SHARE on member rows). It cannot deadlock: KEY SHARE
  conflicts only with a member row held FOR UPDATE, and every holder of a member row FOR UPDATE (suspension, doctor or
  offer changes) never waits for an order row; and SKIP LOCKED means the timer never waits for an order either.
★ WHO SEES WHAT: a DOCTOR session sees the orders in its own name — whoever entered them — unless the clinic switched
  on ``doctors_see_all_clinic_orders`` (round 2, ruling R2-6, owner-reversible); clinic staff,
  admins and the clinic's key see the clinic's orders; an app sees the orders it placed; labs read theirs at
  ``/lab/orders``; the operator sees none (no patient data in support tools yet).
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditService, actor_handle, record_for
from app.catalogue.models import CatalogueTest, LabTestOffer
from app.catalogue.schemas import rupees
from app.config import get_settings
from app.errors import ApiError
from app.members.models import AppKind, Channel, Doctor, Member, MemberKind
from app.messaging import templates
from app.messaging.models import MessageTemplate
from app.messaging.service import queue_message
from app.orders.models import Order, OrderEvent, OrderItem, OrderSend, OrderSendPrice, Patient
from app.orders.schemas import (
    DoctorRef,
    EventOut,
    FamilyOut,
    LabRef,
    OrderCreate,
    OrderCreated,
    OrderOut,
    OrderSummary,
    PatientIn,
    PatientOut,
    PriceOut,
    SendOut,
    TestRef,
)
from app.orders.states import (
    AT_LAB,
    AWAITING,
    CANCELLABLE,
    CancelReason,
    ChoiceEvidence,
    ChoiceMode,
    ChosenBy,
    ConsentBasis,
    Door,
    EventKind,
    EventReason,
    OrderKind,
    OrderStatus,
    Relationship,
    SendEnd,
    check_transition,
)
from app.security import contacts, crypto, verhoeff


def _now() -> datetime:
    return datetime.now(timezone.utc)


#: Review round 1 (G-3): orders for an ADULT relative — the person holding the order's phone may not be the account
#: holder, so what that person does through the link stands and is told to them.
ADULT_RELATIVE_BASES = frozenset({ConsentBasis.ADULT_PATIENT_AGREED, ConsentBasis.LAWFUL_GUARDIAN_OF_ADULT})
#: Review round 1 (G-3): sends whose evidence is the order's phone (link + OTP, or the code + OTP at a lab).
PHONE_HOLDER_EVIDENCE = (ChoiceEvidence.PATIENT_LINK_OTP, ChoiceEvidence.LAB_CODE_OTP)
#: Review round 1 (security M-5): how often a family app may move one order to another lab.
APP_LAB_CHANGES_PER_ORDER = 3


def short_ref(order_id: uuid.UUID) -> str:
    """Review round 1 (G-5): the order's short reference — the same one the app shows and the critical text carries,
    so a family sharing one phone can tell which order a text is about. Derived from the id; names nobody."""
    head = order_id.hex[:8].upper()
    return f"{head[:4]}-{head[4:]}"


def adult_relative(order: Order) -> bool:
    return order.family_account_ref is not None and order.consent_basis in ADULT_RELATIVE_BASES


def require_family_actor(caller: Any, order: Order, did: str) -> None:
    """Review round 1 (spec M-3): every write by a family app names the person in the app (``X-Actor-Id``, §4.3)."""
    if order.family_account_ref is not None and caller.key_id is not None and caller.actor_user_id is None:
        raise ApiError(422, "ACTOR_REQUIRED", f"Send X-Actor-Id naming the person who {did}", "X-Actor-Id")


# =========================================================================== who acts


@dataclass(frozen=True)
class OrderActor:
    """Who changed an order, through which door — written on every order event."""
    actor_type: str            # API_KEY / DASHBOARD_USER / PATIENT_LINK / SYSTEM
    actor: str | None          # user id, declared actor, key:<id>, patient_link:<id>, worker
    member_id: uuid.UUID | None
    door: Door


def member_actor(caller: Any) -> OrderActor:
    return OrderActor(caller.actor_type, actor_handle(caller), caller.member_id,
                      Door.DASHBOARD if caller.user_id is not None else Door.API)


def patient_actor(link_id: uuid.UUID) -> OrderActor:
    return OrderActor("PATIENT_LINK", f"patient_link:{link_id}", None, Door.PATIENT_LINK)


SYSTEM_ACTOR = OrderActor("SYSTEM", "worker", None, Door.SYSTEM)


@dataclass(frozen=True)
class Choice:
    """How the lab of one send was chosen, and the evidence (design §4.4)."""
    mode: ChoiceMode
    chosen_by: ChosenBy
    evidence: ChoiceEvidence
    evidence_actor_type: str
    evidence_actor: str
    evidence_ref: uuid.UUID | None = None


# =========================================================================== locks


async def share_member(db: AsyncSession, member_id: uuid.UUID | None) -> Member | None:
    """FOR SHARE + fresh values (a suspension committed while we waited is seen)."""
    if member_id is None:
        return None
    return (await db.execute(select(Member).where(Member.id == member_id).with_for_update(read=True)
                             .execution_options(populate_existing=True))).scalar_one_or_none()


async def share_doctor(db: AsyncSession, doctor_id: uuid.UUID | None) -> Doctor | None:
    if doctor_id is None:
        return None
    return (await db.execute(select(Doctor).where(Doctor.id == doctor_id).with_for_update(read=True)
                             .execution_options(populate_existing=True))).scalar_one_or_none()


async def lock_order(db: AsyncSession, order_id: uuid.UUID) -> Order:
    order = (await db.execute(select(Order).where(Order.id == order_id).with_for_update()
                              .execution_options(populate_existing=True))).scalar_one_or_none()
    if order is None:
        raise _not_found()
    return order


async def lock_parties(db: AsyncSession, order: Order, lab_id: uuid.UUID | None = None) -> Member | None:
    """Member rows (sender, clinic, lab), then the doctor, BEFORE the order row (the global lock order). Returns the
    lab. Call with an order read WITHOUT a lock; lock the order afterwards."""
    await share_member(db, order.sender_member_id)
    if order.clinic_member_id not in (None, order.sender_member_id):
        await share_member(db, order.clinic_member_id)
    lab = await share_member(db, lab_id)
    await share_doctor(db, order.doctor_id)
    return lab


# =========================================================================== errors


def _not_found() -> ApiError:
    return ApiError(404, "ORDER_NOT_FOUND", "No order with this id that you can see", "order_id")


def _cannot_receive() -> ApiError:
    # One answer for "not a lab", "no such member" and "a lab that cannot receive now": no oracle about other members.
    return ApiError(409, "LAB_CANNOT_RECEIVE", "This lab cannot receive orders right now; choose another lab", "lab_id")


# =========================================================================== checks


async def require_sendable(db: AsyncSession, order_or_none: Order | None, *, sender: Member,
                           clinic_id: uuid.UUID | None, doctor_id: uuid.UUID | None, at_send: bool) -> None:
    """Design §7.2, checked at creation AND at every send (carry-forward)."""
    from app.members.eligibility import sendability
    result = await sendability(db, sender=sender, clinic_id=clinic_id if sender.kind == MemberKind.APP else None,
                               doctor_id=doctor_id)
    if result.ok:
        return
    if "APP_NOT_AUTHORISED" in result.reasons:
        raise ApiError(403, "APP_NOT_AUTHORISED", "This clinic has not authorised your app", "clinic_id")
    if "DOCTOR_NOT_IN_CLINIC" in result.reasons:
        raise ApiError(422, "DOCTOR_NOT_FOUND", "No doctor with this id in this clinic", "doctor_id")
    if at_send:  # the patient may be the one asking: say it plainly (round 1, O-3)
        family = order_or_none is not None and order_or_none.family_account_ref is not None
        raise ApiError(409, "SENDER_NOT_SENDABLE", paused_notice(
            templates.Orderer(app="your health app", relative=adult_relative(order_or_none)) if family
            else templates.Orderer()), None)
    raise ApiError(403, "SENDER_NOT_SENDABLE", "This order cannot be sent now: " + ", ".join(result.reasons), None)


PAUSED_NOTICE = "This order can't be sent right now. Please contact your clinic."


def paused_notice(orderer: templates.Orderer) -> str:
    """Round 1 (O-3) / plan 05 (P5-21): what the patient is told while the sender cannot send."""
    return templates.paused_notice(orderer)


async def orderer_for(db: AsyncSession, order: Order) -> templates.Orderer:
    """Plan 05 (P5-15): the doctor for a clinic's order; the family app's name (or "your health app") for a family
    order — never a doctor or a clinic that does not exist."""
    if order.family_account_ref is not None:
        from app.orders.family import app_display
        return templates.Orderer(app=app_display(await db.get(Member, order.sender_member_id)),
                                 relative=adult_relative(order))     # review round 3 (J-4)
    doctor = await db.get(Doctor, order.doctor_id) if order.doctor_id else None
    return templates.Orderer(doctor=templates.doctor_name(doctor.full_name if doctor else None))


async def sender_can_send(db: AsyncSession, order: Order) -> bool:
    """Read-only: could this order be sent now as far as its sender is concerned (O-3: tell the patient if not)?"""
    from app.members.eligibility import sendability
    sender = await db.get(Member, order.sender_member_id)
    result = await sendability(db, sender=sender, clinic_id=order.clinic_member_id
                               if sender.kind == MemberKind.APP else None, doctor_id=order.doctor_id)
    return result.ok


async def lab_prices(db: AsyncSession, lab: Member | None, test_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    """The lab can receive now AND offers every test: its own current price per test (paise)."""
    from app.members.eligibility import lab_can_receive, priced_test_count
    if lab is None or lab.kind != MemberKind.LAB:
        raise _cannot_receive()
    if not lab_can_receive(lab, priced_tests=await priced_test_count(db, lab.id)).ok:
        raise _cannot_receive()
    rows = (await db.execute(
        select(LabTestOffer.test_id, LabTestOffer.price_paise, CatalogueTest.retired_at)
        .join(CatalogueTest, CatalogueTest.id == LabTestOffer.test_id)
        .where(LabTestOffer.lab_member_id == lab.id, LabTestOffer.test_id.in_(test_ids),
               LabTestOffer.withdrawn_at.is_(None)))).all()
    if any(r.retired_at is not None for r in rows):
        raise ApiError(409, "TEST_RETIRED", "A test on this order has been retired from the catalogue", "tests")
    prices = {r.test_id: r.price_paise for r in rows}
    if set(prices) != set(test_ids):
        raise ApiError(409, "LAB_DOES_NOT_OFFER_ALL_TESTS", "This lab does not offer every test on the order",
                       "lab_id")
    return prices


async def order_test_ids(db: AsyncSession, order_id: uuid.UUID) -> list[uuid.UUID]:
    return list((await db.execute(select(OrderItem.test_id).where(OrderItem.order_id == order_id)
                                  .order_by(OrderItem.position))).scalars())


# =========================================================================== events and transitions


async def record_event(db: AsyncSession, order: Order, *, kind: EventKind, from_status: OrderStatus | None,
                       to_status: OrderStatus, actor: OrderActor, reason: EventReason | None = None,
                       send_id: uuid.UUID | None = None, lab_id: uuid.UUID | None = None,
                       recollection_reason: Any = None, note: str | None = None,
                       report_id: uuid.UUID | None = None) -> OrderEvent:
    """One history row with the next per-order sequence number (the order row is locked by the caller), and the
    webhooks for it — in the caller's transaction. ``report_id``: plan 04B's result events (and the status change a
    report caused)."""
    order.event_seq += 1
    event = OrderEvent(order_id=order.id, seq=order.event_seq, kind=kind, from_status=from_status,
                       to_status=to_status, reason=reason, send_id=send_id, lab_member_id=lab_id,
                       actor_type=actor.actor_type, actor=actor.actor, actor_member_id=actor.member_id,
                       door=actor.door, recollection_reason=recollection_reason, note=note, report_id=report_id)
    db.add(event)
    await db.flush()
    from app.webhooks.service import enqueue_order_event
    await enqueue_order_event(db, order, event)
    return event


async def transition(db: AsyncSession, order: Order, target: OrderStatus, *, actor: OrderActor,
                     reason: EventReason | None = None, send_id: uuid.UUID | None = None,
                     lab_id: uuid.UUID | None = None, via: str | None = None, **event_detail: Any) -> OrderEvent:
    """THE status change (plan 04B's hook for REPORT_READY / COMPLETED). The order row must be locked.
    ``via``: round 3 — the backward moves (results → testing) are allowed only ``via=WITHDRAWAL``. The database checks
    the DATA (migration 0040): back to IN_TESTING only with no current report, COMPLETED → REPORT_READY only with a test
    pending."""
    before = order.status
    check_transition(before, target, order.order_kind or "LAB", via=via)
    order.status = target
    order.attention = None                    # a new state answers the old flag; callers flag again after this
    order.reminded_at = None                  # timers start again in the new state
    order.not_accepted_alerted_at = None
    order.stall_alerted_at = None
    order.timer_failures = 0                  # round 2: a new state is a new chance for its timers
    order.timer_failed_at = None
    if target != OrderStatus.AWAITING_PATIENT_CHOICE:
        order.code_digest = None              # a "decide later" code lives only while the patient decides
    await db.flush()
    await db.refresh(order, attribute_names=["status_changed_at", "updated_at"])
    if lab_id is None and (target in AT_LAB or before in AT_LAB):
        lab_id = order.lab_member_id
    return await record_event(db, order, kind=EventKind.STATUS_CHANGED, from_status=before, to_status=target,
                              actor=actor, reason=reason, send_id=send_id or order.current_send_id, lab_id=lab_id,
                              **event_detail)


async def current_send(db: AsyncSession, order: Order) -> OrderSend | None:
    if order.current_send_id is None:
        return None
    return (await db.execute(select(OrderSend).where(OrderSend.id == order.current_send_id).with_for_update()))\
        .scalar_one_or_none()


async def end_current_send(db: AsyncSession, order: Order, reason: SendEnd) -> OrderSend | None:
    send = await current_send(db, order)
    if send is not None and send.ended_at is None:
        send.ended_at = _now()
        send.end_reason = reason
        await db.flush()
    return send


async def leave_lab(db: AsyncSession, order: Order, *, actor: OrderActor, reason: EventReason,
                    end: SendEnd) -> None:
    """The order leaves its lab → AWAITING_PATIENT_CHOICE: from SENT when the patient moves it, the lab declines
    (after DECLINED), the lab is suspended or did not respond in time; from ACCEPTED when the lab RELEASES it (round 1).
    The old lab receives this event (its webhook), then forgets the order."""
    send = await end_current_send(db, order, end)
    await transition(db, order, OrderStatus.AWAITING_PATIENT_CHOICE, actor=actor, reason=reason,
                     send_id=send.id if send else None, lab_id=order.lab_member_id)
    # The order is no longer at any lab: the old lab stops seeing it; its send row keeps the history.
    order.lab_member_id = None
    order.current_send_id = None
    order.chosen_by = None
    order.chosen_at = None
    await db.flush()


async def send_to_lab(db: AsyncSession, order: Order, lab: Member | None, choice: Choice, *, actor: OrderActor,
                      created: bool = False) -> OrderSend:
    """The ONLY way an order reaches a lab. Callers hold: member rows (``lock_parties``) and the order row."""
    from app.orders.states import ALLOWED_CHOICES, PATIENT_MAY_CHOOSE
    if (choice.mode, choice.chosen_by, choice.evidence) not in ALLOWED_CHOICES:
        raise RuntimeError("a send needs a recorded patient choice or agreement")  # the database refuses it too
    if not created and order.status not in PATIENT_MAY_CHOOSE:
        raise ApiError(409, "ORDER_STATE_CONFLICT", f"An order that is {order.status.value} cannot be sent to a lab",
                       None)
    sender = await db.get(Member, order.sender_member_id)
    await require_sendable(db, order, sender=sender, clinic_id=order.clinic_member_id, doctor_id=order.doctor_id,
                           at_send=True)
    test_ids = await order_test_ids(db, order.id)
    if order.family_account_ref is not None:
        await _recheck_family_tests(db, order, test_ids)
    prices = await lab_prices(db, lab, test_ids)
    if order.status == OrderStatus.SENT and not created:
        if order.lab_member_id == lab.id:
            raise ApiError(409, "ALREADY_AT_THIS_LAB", "The order is already at this lab", "lab_id")
        await leave_lab(db, order, actor=actor, reason=EventReason.PATIENT_CHANGED_LAB, end=SendEnd.PATIENT_CHANGED_LAB)
    seq_no = (await db.execute(select(func.count()).select_from(OrderSend).where(OrderSend.order_id == order.id))
              ).scalar_one() + 1
    send = OrderSend(order_id=order.id, seq_no=seq_no, lab_member_id=lab.id, choice_mode=choice.mode,
                     chosen_by=choice.chosen_by, evidence=choice.evidence,
                     evidence_actor_type=choice.evidence_actor_type, evidence_actor=choice.evidence_actor,
                     evidence_ref=choice.evidence_ref, total_price_paise=sum(prices.values()))
    db.add(send)
    await db.flush()
    db.add_all([OrderSendPrice(send_id=send.id, test_id=tid, price_paise=paise) for tid, paise in prices.items()])
    before = order.status
    if not created:
        check_transition(before, OrderStatus.SENT, order.order_kind or "LAB")
    order.lab_member_id = lab.id
    order.current_send_id = send.id
    order.chosen_by = choice.chosen_by
    order.chosen_at = _now()
    order.choice_mode = choice.mode
    order.attention = None
    order.code_digest = None
    order.reminded_at = None
    order.not_accepted_alerted_at = None
    order.timer_failures = 0
    order.timer_failed_at = None
    order.status = OrderStatus.SENT
    await db.flush()
    await db.refresh(order, attribute_names=["status_changed_at", "updated_at"])
    await record_event(db, order, kind=EventKind.STATUS_CHANGED, from_status=None if created else before,
                       to_status=OrderStatus.SENT, actor=actor, send_id=send.id, lab_id=lab.id)
    if choice.evidence in (ChoiceEvidence.CLINIC_RECORDED_PATIENT_CHOICE,
                           ChoiceEvidence.CLINIC_RECORDED_PATIENT_AGREEMENT):
        # The patient was not on the page: tell them where their tests went, with a link to see or cancel.
        await message_patient(db, order, MessageTemplate.ORDER_SENT, lab=lab)
    return send


async def _recheck_family_tests(db: AsyncSession, order: Order, test_ids: list[uuid.UUID]) -> None:
    """Plan 05 (P5-2): a family order's tests are checked again at every send — the catalogue rule may have changed
    since the order was placed (then 409: the order exists, it just cannot go to a lab)."""
    from app.catalogue.family import check_family_tests
    tests = list((await db.execute(select(CatalogueTest).where(CatalogueTest.id.in_(test_ids)))).scalars())
    try:
        check_family_tests(tests, minor=bool(order.patient_is_minor),
                           self_order=order.family_relationship == Relationship.SELF)
    except ApiError as refused:
        raise ApiError(409, refused.code, refused.message, refused.field) from None


# =========================================================================== messages


async def message_patient(db: AsyncSession, order: Order, template: MessageTemplate, *, lab: Member | None = None,
                          why: str = "declined", complete: bool = True, by_clinic: bool = False,
                          some_not_done: bool = False, critical: bool = False, code_voided: bool = False,
                          app_action: bool = False) -> bool:
    """A fixed text to the order's phone; templates that carry a link get a NEW link (older links are revoked).
    Round 2 (O-3): while the sender cannot send, "choose another lab" becomes the plain "contact your clinic".
    Plan 04B: RESULT_READY / RESULT_CORRECTED carry a RESULT link (``complete``: every test reported).
    Review round 1: every text names the order's SENDER (G-1: whose budget it uses); ``critical`` — the report carries
    a critical value (never routine, G-2). Review round 2: the text also names the order's CLINIC (H-1: an EHR app's
    budget is per clinic); ``code_voided`` — the app's choice voided a "decide later" code (spec M-1: the holder is told).
    Review round 3 (J-2): ``app_action`` — a family app's OWN action caused this text (the only texts its budget counts).
    Returns False when nothing was sent (merged, throttled or held)."""
    from app.orders.models import LinkPurpose
    from app.orders.patients import issue_link
    if template in (MessageTemplate.RESULT_READY, MessageTemplate.RESULT_CORRECTED, MessageTemplate.RESULT_OVERDUE,
                    MessageTemplate.RESULT_WITHDRAWN, MessageTemplate.RESULT_NOT_PERFORMED,
                    MessageTemplate.RESULT_UPDATED):
        lab_text = templates.lab_name(lab.legal_name if lab is not None else None)
        has_doctor = order.doctor_id is not None
        # Ruling F-2: a withdrawal always sends its own "issued in error" text (never merged).
        important = (template == MessageTemplate.RESULT_CORRECTED
                     or (template == MessageTemplate.RESULT_READY and complete)) and not by_clinic
        if important and await _merge_result_text(db, order):
            return False    # round 3 (E-5): folded into one later text; the current link keeps working
        partial = template == MessageTemplate.RESULT_READY and not complete
        if partial and not by_clinic and await _automatic_result_links_today(db, order) >= \
                get_settings().RESULT_TEXTS_PER_ORDER_PER_DAY:
            return False    # throttled: the earlier link keeps working and shows the new report
        if await _held(db, order, template, complete=complete or by_clinic or critical
                       or (template == MessageTemplate.RESULT_READY and not await has_live_result_link(db, order))):
            return False    # P5-19: a ROUTINE text above the phone's ceiling — no message, no new link
        if template == MessageTemplate.RESULT_OVERDUE:
            text = templates.result_overdue(lab_text, await orderer_for(db, order))
        elif template == MessageTemplate.RESULT_WITHDRAWN:
            text = templates.result_withdrawn(lab_text, has_doctor=has_doctor)
        elif template == MessageTemplate.RESULT_NOT_PERFORMED:
            text = templates.result_not_performed(lab_text, has_doctor=has_doctor)
        elif template == MessageTemplate.RESULT_UPDATED:
            text = templates.result_updated(lab_text)
        elif by_clinic and order.status not in (OrderStatus.REPORT_READY, OrderStatus.COMPLETED):
            url = await issue_link(db, order, LinkPurpose.RESULT, by_clinic=True)
            text = templates.result_link(lab_text, url)       # round 3 (spec m-N5): nothing current to show yet
        else:
            # Ruling D-6 (round 2): completion and correction texts are ALWAYS sent; only PARTIAL-report texts are
            # throttled by the daily cap (the next text — partial or final — carries a new link anyway).
            url = await issue_link(db, order, LinkPurpose.RESULT, by_clinic=by_clinic)
            text = (templates.result_ready(lab_text, url, complete=complete, some_not_done=some_not_done)
                    if template == MessageTemplate.RESULT_READY else templates.result_corrected(lab_text, url))
        await queue_message(db, template=template, channel=Channel.SMS,
                            destination=crypto.decrypt(order.phone_encrypted), body=text,
                            sender_member_id=order.sender_member_id, clinic_member_id=order.clinic_member_id)
        return True
    paused_why = None
    if template == MessageTemplate.ORDER_CHOOSE_AGAIN and not await sender_can_send(db, order):
        template, paused_why = MessageTemplate.ORDER_PAUSED, why
    if await _held(db, order, template, why=why):
        return False    # P5-19: a ROUTINE text above the phone's ceiling — no message, and NO new link
    orderer = await orderer_for(db, order)
    doctor = orderer.doctor or "Your doctor"
    lab_text = templates.lab_name(lab.legal_name if lab is not None else None)
    url = await issue_link(db, order) if template in (MessageTemplate.ORDER_LINK, MessageTemplate.ORDER_SENT,
                                                      MessageTemplate.ORDER_REMINDER,
                                                      MessageTemplate.ORDER_CHOOSE_AGAIN) else None
    if template == MessageTemplate.ORDER_LINK:
        text = (templates.order_link_suggested(doctor, lab_text, url) if lab is not None
                else templates.order_link_choose(orderer, url))
    elif template == MessageTemplate.ORDER_SENT:
        text = templates.order_sent(orderer, lab_text, url, code_voided=code_voided)
    elif template == MessageTemplate.ORDER_REMINDER:
        text = templates.order_reminder(url)
    elif template == MessageTemplate.ORDER_CHOOSE_AGAIN:
        text = templates.order_choose_again(lab_text, url, why=why)
    elif template == MessageTemplate.ORDER_RECOLLECTION:
        text = templates.order_recollection(lab_text)
    elif template == MessageTemplate.ORDER_STALLED:
        text = templates.order_stalled(lab_text, orderer)
    elif template == MessageTemplate.ORDER_CANCELLED:
        text = templates.order_cancelled(orderer)
    elif template == MessageTemplate.ORDER_EXPIRED:
        text = templates.order_expired(templates.india_date(order.created_at), orderer)
    elif template == MessageTemplate.ORDER_PAUSED:
        # Round 3: words that fit where the order is — still at a lab that has not answered, at a lab that cannot take
        # it, or back with the patient.
        if paused_why == "not_accepted":
            text = templates.order_paused_not_accepted(lab_text, orderer)
        elif paused_why == "unavailable":
            text = templates.order_paused_lab_cannot(lab_text, orderer)
        else:
            text = templates.order_paused(orderer)
    else:
        raise ValueError(f"not an order template: {template}")
    await queue_message(db, template=template, channel=Channel.SMS, destination=crypto.decrypt(order.phone_encrypted),
                        body=text, sender_member_id=order.sender_member_id, clinic_member_id=order.clinic_member_id,
                        app_action=app_action)
    return True


async def has_live_result_link(db: AsyncSession, order: Order) -> bool:
    """Review round 1 (G-2): has the order's phone a RESULT link that still opens the order? The first text carrying
    one is ESSENTIAL (never held), so a patient told results exist always has a way in."""
    from app.orders.models import LinkPurpose, PatientLink
    return (await db.execute(select(PatientLink.id).where(
        PatientLink.order_id == order.id, PatientLink.purpose == LinkPurpose.RESULT, PatientLink.revoked_at.is_(None),
        PatientLink.expires_at > func.now()).limit(1))).first() is not None


async def has_live_choice_link(db: AsyncSession, order: Order) -> bool:
    """Review round 3 (J-2): has the order's phone a CHOICE link that still opens the order (the 429 says so only then)?"""
    from app.orders.models import LinkPurpose, PatientLink
    return (await db.execute(select(PatientLink.id).where(
        PatientLink.order_id == order.id, PatientLink.purpose == LinkPurpose.CHOICE, PatientLink.revoked_at.is_(None),
        PatientLink.expires_at > func.now()).limit(1))).first() is not None


# =========================================================================== the morning summary (review round 3, J-3)

#: How many orders the summary names one by one (the rest are counted).
SUMMARY_ORDERS_LISTED = 3


async def summary_kind(db: AsyncSession, order: Order) -> tuple[str, bool]:
    """The order's state AT SUMMARY TIME as a ``templates.summary_line`` kind, and whether its results link still works.
    Every instruction a kind carries is honoured in that state (tests follow each through the API)."""
    from app.orders.states import PATIENT_MAY_CHOOSE, TERMINAL
    status = order.status
    if status in PATIENT_MAY_CHOOSE:
        if not await sender_can_send(db, order):
            return "paused", False
        return ("not_accepted" if status == OrderStatus.SENT else "choose"), False
    if status == OrderStatus.ACCEPTED:
        return "accepted", False
    if status in (OrderStatus.SAMPLE_COLLECTED, OrderStatus.IN_TESTING):
        return "testing", False
    if status in (OrderStatus.REPORT_READY, OrderStatus.COMPLETED):
        return ("results_partial" if status == OrderStatus.REPORT_READY else "results"), \
            await has_live_result_link(db, order)
    if status in TERMINAL or status == OrderStatus.CLOSED_NOT_PERFORMED:
        return "closed", False
    return "ask", False


async def _find_would_serve(db: AsyncSession, order: Order) -> bool:
    """Plan WEB B1d (DONT-DO #70): the "Lost your link?" sentence only for an order the patient's own ``find`` would
    send a link for in its state NOW — the one purpose rule, called (``self_link.self_link_purpose``), never copied."""
    from app.orders.self_link import self_link_purpose
    return await self_link_purpose(db, order) is not None


async def summary_lines(db: AsyncSession, order_ids: list[uuid.UUID]) -> tuple[list[str], str | None]:
    """Review round 3 (J-3): one line per order the held texts were about (open orders first, oldest first), at most
    ``SUMMARY_ORDERS_LISTED``; the rest counted in one sentence. Short references and safe lab names only."""
    if not order_ids:
        return [], None
    orders = list((await db.execute(select(Order).where(Order.id.in_(order_ids)))).scalars())
    described = []
    for order in orders:
        kind, live = await summary_kind(db, order)
        described.append((kind == "closed", order.created_at, order.id, order, kind, live))
    described.sort(key=lambda d: d[:3])
    lines = []
    new_link_line = get_settings().PHONE_SUMMARY_NEW_LINK_LINE
    for _closed, _at, _id, order, kind, live in described[:SUMMARY_ORDERS_LISTED]:
        lab = await db.get(Member, order.lab_member_id) if order.lab_member_id else None
        line = templates.summary_line(kind, short_ref(order.id), await orderer_for(db, order),
                                      templates.lab_name(lab.legal_name if lab else None), live_link=live)
        if new_link_line and await _find_would_serve(db, order):
            line = f"{line} {templates.summary_new_link(get_settings().PUBLIC_WEB_BASE_URL)}"
        lines.append(line)
    rest = [d[3] for d in described[SUMMARY_ORDERS_LISTED:]]
    more = None
    if rest:
        orderer = await orderer_for(db, rest[0])
        if any(adult_relative(o) for o in rest) and orderer.app is not None:
            orderer = templates.Orderer(app=orderer.app, relative=True)
        more = templates.summary_more(len(rest), orderer)
    return lines, more


# =========================================================================== creating an order


@dataclass(frozen=True)
class _Sender:
    clinic_id: uuid.UUID | None
    doctor_id: uuid.UUID | None
    #: Plan 05: a family (PHR) app's order — no clinic, no doctor; the minor rule decided on India's date.
    family: bool = False
    minor: bool = False


async def _sender_context(db: AsyncSession, caller: Any, body: OrderCreate) -> _Sender:
    """Whose order this is and in which doctor's name (R3-3). Plan 05: a family app's order has neither."""
    from app.members.service import doctor_for_caller
    from app.orders import family
    from app.orders.schemas import FAMILY_MODES
    if caller.member_kind not in (MemberKind.CLINIC, MemberKind.APP):
        raise ApiError(403, "KIND_NOT_ALLOWED", "Only clinics and their software place orders", None)
    app = await db.get(Member, caller.member_id) if caller.member_kind == MemberKind.APP else None
    if app is not None and app.app_kind == AppKind.PHR:
        family.check_family_shape(body, caller)
        minor = family.is_minor(body.patient.birth_date, body.patient.age_years,
                                today_ist=await family.india_today(db))
        family.check_family_consent(body, minor=minor)
        await family.check_consent_time(db, body)
        return _Sender(None, None, family=True, minor=minor)
    if body.family is not None:
        raise ApiError(422, "FAMILY_ONLY_FOR_FAMILY_APPS", "Only a family (PHR) app sends a family block", "family")
    if body.lab_choice.mode in FAMILY_MODES:
        raise ApiError(422, "MODE_NOT_FOR_THIS_SENDER", "CHOSEN_IN_APP and DECIDE_LATER are for family apps",
                       "lab_choice.mode")
    if caller.member_kind == MemberKind.CLINIC:
        if body.clinic_id is not None and body.clinic_id != caller.member_id:
            raise ApiError(403, "NOT_YOUR_CLINIC", "A clinic orders only for itself", "clinic_id")
        doctor_id = body.doctor_id
        if caller.user_id is not None:
            own = await doctor_for_caller(db, caller)
            if caller.user_role == "DOCTOR":
                if own is None:
                    raise ApiError(403, "NOT_A_DOCTOR", "Your doctor record is not active in this clinic", None)
                if doctor_id is not None and doctor_id != own.id:
                    raise ApiError(403, "NOT_YOUR_DOCTOR_RECORD", "A doctor orders only in their own name",
                                   "doctor_id")
                doctor_id = own.id
            elif doctor_id is None and own is not None:   # a self-linked admin ordering as themselves
                doctor_id = own.id
        if doctor_id is None:
            raise ApiError(422, "DOCTOR_REQUIRED", "Name the doctor the order is in the name of", "doctor_id")
        return _Sender(caller.member_id, doctor_id)
    if app is not None:
        if body.clinic_id is None or body.doctor_id is None:
            raise ApiError(422, "DOCTOR_REQUIRED", "An EHR/EMR app names the clinic and the doctor", "doctor_id")
        return _Sender(body.clinic_id, body.doctor_id)
    raise ApiError(403, "KIND_NOT_ALLOWED", "Only clinics and their software place orders", None)


def _protect_abha(raw: str) -> tuple[str, str, str, bool]:
    digits, checksum_ok, structural = verhoeff.describe(raw)
    if structural is not None:
        raise ApiError(422, "ABHA_INVALID", "An ABHA number has 14 digits", "patient.abha_number")
    return (crypto.lookup_digest(digits, purpose="abha"), crypto.encrypt(digits), crypto.mask_abha(digits),
            checksum_ok)


def _protect_abha_address(raw: str) -> tuple[str, str, str]:
    """Plan 06 (P6-16): normalised, digested (purpose ``abha_address``), encrypted, masked — like the number."""
    from app.security.abha_address import protect
    try:
        return protect(raw)
    except ValueError:
        raise ApiError(422, "ABHA_ADDRESS_INVALID", "An ABHA address looks like name@abdm", "patient.abha_address") \
            from None


def _fill_patient(patient: Patient, data: PatientIn) -> None:
    """The sender's latest details for its own record. Earlier orders keep their own snapshot (round 1, C1)."""
    patient.full_name = data.full_name
    patient.sex = data.sex
    patient.birth_date = data.birth_date
    patient.age_years = data.age_years
    patient.age_recorded_at = _now() if data.age_years is not None else None
    if data.abha_number and patient.abha_digest is None:
        hf, ef = contacts.current_fingerprints()
        patient.abha_digest, patient.abha_encrypted, patient.abha_mask, patient.abha_checksum_valid = \
            _protect_abha(data.abha_number)
        patient.hmac_key_fp, patient.enc_key_fp = hf, ef
        patient.abha_verified_at = None
    if data.abha_address and patient.abha_address_digest is None:
        hf, ef = contacts.current_fingerprints()
        patient.abha_address_digest, patient.abha_address_encrypted, patient.abha_address_mask = \
            _protect_abha_address(data.abha_address)
        patient.hmac_key_fp, patient.enc_key_fp = hf, ef


async def _patient_for(db: AsyncSession, owner_id: uuid.UUID, clinic_id: uuid.UUID | None, data: PatientIn,
                       account_ref: str | None = None, relationship: Relationship | None = None) -> Patient:
    """The sender's own record, found by ITS reference only (never by phone or name — design §7.5), and per clinic:
    an EHR's "MRN-77" at clinic A and at clinic B are two people (round 1, C1). Plan 05 (P5-6): a family app's record
    is per (app, account, ref) — the same scope column the order's foreign key checks. An ABHA number that differs from
    the one already on the record is refused (409 ABHA_MISMATCH): the reference points at someone else.
    Review round 2 (H-2): a family patient keeps the relationship of its first order (422 RELATIONSHIP_CHANGED), and an
    account has at most one SELF patient (422 SELF_ALREADY_RECORDED) — the database enforces both too."""
    from app.orders.models import patient_scope_of
    from app.security.identifiers import looks_like_identifier
    if data.ref is not None and looks_like_identifier(data.ref, allow_generated=False):
        raise ApiError(422, "PATIENT_REF_LOOKS_LIKE_IDENTIFIER",
                       "Use your own record number, not a phone, ABHA or Aadhaar number", "patient.ref")
    digits = None
    if data.abha_number:
        _protect_abha(data.abha_number)  # validate before anything is written
        digits = verhoeff.normalise(data.abha_number)
    address = _protect_abha_address(data.abha_address)[0] if data.abha_address else None
    if data.ref is not None:
        existing = (await db.execute(select(Patient).where(
            Patient.owner_member_id == owner_id, Patient.patient_scope == patient_scope_of(clinic_id, account_ref),
            Patient.sender_ref == data.ref).with_for_update())).scalar_one_or_none()
        if existing is not None:
            if account_ref is not None and existing.family_relationship != relationship:
                raise ApiError(422, "RELATIONSHIP_CHANGED", "This family member was first ordered for with another "
                               "relationship, and a patient's relationship never changes; to order for someone else, "
                               "use a new patient reference", "family.relationship")
            if (digits is not None and existing.abha_digest is not None
                    and existing.abha_digest not in crypto.lookup_digests(digits, purpose="abha")):
                raise ApiError(409, "ABHA_MISMATCH", "This patient reference already has a different ABHA number; "
                               "check the reference", "patient.abha_number")
            if address is not None and existing.abha_address_digest is not None:
                from app.security.abha_address import digests
                if existing.abha_address_digest not in digests(data.abha_address):
                    raise ApiError(409, "ABHA_MISMATCH", "This patient reference already has a different ABHA "
                                   "address; check the reference", "patient.abha_address")
            _fill_patient(existing, data)
            await db.flush()
            return existing
    family = account_ref is not None and clinic_id is None
    if family and relationship == Relationship.SELF and (await db.execute(select(Patient.id).where(
            Patient.owner_member_id == owner_id, Patient.family_account_ref == account_ref,
            Patient.family_relationship == Relationship.SELF).limit(1))).first() is not None:
        raise _self_already_recorded()
    patient = Patient(owner_member_id=owner_id, clinic_member_id=clinic_id, sender_ref=data.ref,
                      family_account_ref=account_ref if family else None,
                      family_relationship=relationship if family else None)
    _fill_patient(patient, data)
    try:
        async with db.begin_nested():
            db.add(patient)
            await db.flush()
    except IntegrityError as exc:  # the same reference created concurrently (DONT-DO #27): use that record
        if "uq_patients_one_self" in str(exc.orig):     # H-2: another SELF of this account won the race
            raise _self_already_recorded() from None
        if data.ref is None:
            raise
        return await _patient_for(db, owner_id, clinic_id, data, account_ref, relationship)
    return patient


def _self_already_recorded() -> ApiError:
    return ApiError(422, "SELF_ALREADY_RECORDED", "This account already has a patient recorded as the account holder "
                    "(SELF); order for them with that patient reference", "family.relationship")


def _snapshot(order: Order, data: PatientIn) -> None:
    """The patient AS SENT WITH THIS ORDER (round 1, C1): what the lab, the sender, the patient page and later results
    show — never the live record, which a later order may change."""
    order.patient_name = data.full_name
    order.patient_birth_date = data.birth_date
    order.patient_age_years = data.age_years
    order.patient_age_recorded_at = _now() if data.age_years is not None else None
    order.patient_sex = data.sex
    if data.abha_number:
        order.abha_digest, order.abha_encrypted, order.abha_mask, order.abha_checksum_valid = \
            _protect_abha(data.abha_number)
    if data.abha_address:
        order.abha_address_digest, order.abha_address_encrypted, order.abha_address_mask = \
            _protect_abha_address(data.abha_address)


#: Free text a person types (names, notes, reasons) must not carry a phone or Aadhaar number (product rule 7; review
#: rounds 1–3): stored text is not protected like the phone column is. Ordinary clinical numbers pass (7.2, 120/80, a
#: 12-digit report number that fails the Aadhaar checksum, dengue-style platelet counts "Plt 85000 90000").
#: Ruling R3-G (supersedes R2-G): the text is normalised (NFKC, every Unicode digit → 0-9, zero-width characters
#: removed). A RUN is digit groups joined by separators of 1–3 characters (whitespace, - . / , _ ( ), the dashes
#: U+2010–2015 and minus U+2212; so " - " is one separator). EVERY window of consecutive groups in a run is checked
#: (a neighbouring number never hides one): 12 digits starting 2–9 that pass Verhoeff, in any grouping → Aadhaar;
#: 10 digits starting 6–9 (after an optional 0 / 91 / 0091, inside the window or as the group just before it) →
#: mobile when written as one group, as groups of 2+ digits, or one digit at a time without a decimal point — except a
#: bare 5-5 split whose two halves both end in 00 (rounded lab values: "85000 90000"), unless a phone word
#: (+91, mob, ph, phone, cell, call, tel, contact, WhatsApp, wa) is next to it. A 10-digit number ending in six zeros is
#: not a mobile. Accepted false positive: "ref 6000012345" (cannot be told from a mobile). Linear: a window never spans
#: more than 14 digits.
_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))
_SEP = "\\s\\-./,_()\u2010-\u2015\u2212"
_RUN = re.compile(f"[0-9](?:[{_SEP}]{{1,3}}[0-9]|[0-9])*")
_SEPARATORS = re.compile(f"[{_SEP}]+")
_PHONE_WORD = r"(?:\+\s*91|0091|(?<![a-z])(?:mob(?:ile)?|ph(?:one)?|cell|call|tel(?:ephone)?|contact|whats\s*app|wa)(?![a-z])\.?)"
_PHONE_BEFORE = re.compile(_PHONE_WORD + r"[\W_]{0,3}$", re.IGNORECASE)
_PHONE_AFTER = re.compile(r"^[\W_]{0,3}" + _PHONE_WORD, re.IGNORECASE)
_PREFIX_GROUPS = ("0", "91", "0091")


def _normalise_digits(value: str) -> str:
    import unicodedata
    text = unicodedata.normalize("NFKC", value).translate(_ZERO_WIDTH)
    return "".join(str(unicodedata.digit(ch)) if ch.isdigit() and unicodedata.digit(ch, None) is not None else ch
                   for ch in text)


def _strip_country(digits: str) -> tuple[str, bool]:
    for prefix, total in (("0091", 14), ("91", 12), ("0", 11)):
        if len(digits) == total and digits.startswith(prefix):
            return digits[len(prefix):], True
    return digits, False


def _is_mobile(digits: str) -> bool:
    return len(digits) == 10 and digits[0] in "6789" and not digits.endswith("000000")


def _bank_reference_run(text: str, start: int, groups: list[str], i: int, digits: str) -> bool:
    """Plan 07 review round 3 (spec M-6): in a bank / UPI reference, 12 digits starting "91" with the 91 GLUED to what
    follows (one group: "916014123456", "9160 1412 3456") are a transaction reference — a UPI RRN of days 160–199 of
    2029 has exactly this shape — not "+91" and a mobile number. Written as a phone number it is still one: "+91" or a
    phone word before it, or "91" as a group of its own ("91 98765 43210")."""
    if len(digits) != 12 or not digits.startswith("91") or len(groups[i]) <= 2:
        return False
    before = text[:start] if i == 0 else ""
    return not (before.rstrip().endswith("+") or _PHONE_BEFORE.search(before))


def _run_is_identifier(text: str, start: int, end: int, run: str, aadhaar: bool = True,
                       bank_reference: bool = False) -> bool:
    groups = _SEPARATORS.split(run)
    seps = _SEPARATORS.findall(run)
    for i in range(len(groups)):
        digits = ""
        for j in range(i, len(groups)):
            digits += groups[j]
            if len(digits) > 14:
                break
            if aadhaar and len(digits) == 12 and digits[0] in "23456789" and verhoeff.is_valid(digits):
                return True
            number, prefixed = _strip_country(digits)
            if not _is_mobile(number):
                continue
            if bank_reference and prefixed and _bank_reference_run(text, start, groups, i, digits):
                continue
            window, window_seps = groups[i:j + 1], seps[i:j]
            prefixed = prefixed or (i > 0 and groups[i - 1] in _PREFIX_GROUPS)
            lengths = [len(g) for g in window]
            if lengths == [5, 5]:
                rounded = window[0].endswith("00") and window[1].endswith("00")
                worded = ((i == 0 and _PHONE_BEFORE.search(text[:start]))
                          or (j == len(groups) - 1 and _PHONE_AFTER.search(text[end:])))
                if prefixed or worded or not rounded:
                    return True
            elif set(lengths) == {1}:
                if not any("." in sep for sep in window_seps):  # "9.8 7.6 8.9" is a list of decimals
                    return True
            elif min(lengths) >= 2:
                return True
    return False


def refuse_identifiers_in_text(value: str | None, field: str, *, aadhaar: bool = True,
                               bank_reference: bool = False) -> None:
    """Refuse a phone or Aadhaar number in free text. ``aadhaar=False`` (plan 07 review round 2, L-6: a bank or UPI
    transaction reference, where 12-digit runs are the normal shape) keeps the phone check only; ``bank_reference``
    (round 3, spec M-6) also reads a glued 12-digit "91…" run as a reference, not as "+91" and a mobile number."""
    if not value:
        return
    text = _normalise_digits(value)
    if any(_run_is_identifier(text, m.start(), m.end(), m.group(0), aadhaar, bank_reference)
           for m in _RUN.finditer(text)):
        raise ApiError(422, "IDENTIFIER_IN_TEXT", "Do not type a phone or Aadhaar number here", field)


async def create_order(db: AsyncSession, caller: Any, body: OrderCreate) -> Order:
    from app.catalogue.family import check_family_tests
    from app.catalogue.lab_list import resolve_codes
    ctx = await _sender_context(db, caller, body)
    choice = body.lab_choice
    if ctx.family:
        # Plan 05 (P5-9): every family mode is ③, the patient side's own choice (design §4.2).
        mode = ChoiceMode.ASK_PATIENT
        send_now = choice.mode == "CHOSEN_IN_APP"
    else:
        mode = ChoiceMode(choice.mode)
        send_now = mode == ChoiceMode.PATIENT_CHOSE_IN_CLINIC or (mode == ChoiceMode.DOCTOR_PRESELECTED
                                                                  and choice.patient_agreed)
    if send_now and caller.key_id is not None and caller.actor_user_id is None:
        # Someone recorded the patient's choice or agreement: the record must name them (design §4.4).
        raise ApiError(422, "ACTOR_REQUIRED", "Send X-Actor-Id naming the person who recorded the patient's choice",
                       "X-Actor-Id")
    try:
        phone = contacts.normalise_phone(body.patient.phone)
    except ValueError:
        raise ApiError(422, "PHONE_INVALID", "An Indian mobile number of 10 digits is required",
                       "patient.phone") from None
    refuse_identifiers_in_text(body.patient.full_name, "patient.full_name")
    refuse_identifiers_in_text(body.clinical_note, "clinical_note")
    tests = await resolve_codes(db, list(body.tests))
    if ctx.family:   # P5-2 (+ G-4 SELF_ONLY): checked again at every send
        check_family_tests(tests, minor=ctx.minor, self_order=body.family.relationship == Relationship.SELF)
    # Locks: sender → clinic → lab (members) → doctor.
    sender = await share_member(db, caller.member_id)
    if ctx.clinic_id not in (None, sender.id):
        await share_member(db, ctx.clinic_id)
    lab = await share_member(db, choice.lab_id)
    await share_doctor(db, ctx.doctor_id)
    await require_sendable(db, None, sender=sender, clinic_id=ctx.clinic_id, doctor_id=ctx.doctor_id, at_send=False)
    if choice.lab_id is not None:
        await lab_prices(db, lab, [t.id for t in tests])  # the lab named or suggested can take this order now
    if ctx.family:
        # P5-18 / review round 1 (G-1): family-app orders only, per (this app, phone) — one sender never blocks another,
        # and a doctor's order is never refused by it. Before anything is written.
        from app.messaging.ceiling import check_app_text_budget, check_order_ceiling
        await check_order_ceiling(db, phone, sender.id)
        # Review round 2 (H-4): the texts this creation sends (a link, a code, or "sent to" for an adult relative) — refused
        # at the app's daily text budget for this phone, before anything is written.
        texts = 0 if choice.mode == "CHOSEN_IN_APP" and body.family.consent.basis not in ADULT_RELATIVE_BASES else 1
        await check_app_text_budget(db, phone, sender.id, texts)
    family = body.family if ctx.family else None
    patient = await _patient_for(db, sender.id, ctx.clinic_id, body.patient,
                                 family.account_ref if family is not None else None,
                                 family.relationship if family is not None else None)
    protected = contacts.protect_phone(phone)
    hf, ef = contacts.current_fingerprints()
    actor = member_actor(caller)
    order = Order(sender_member_id=sender.id, sender_kind=sender.kind, clinic_member_id=ctx.clinic_id,
                  doctor_id=ctx.doctor_id, patient_id=patient.id, door=actor.door,
                  entered_by_actor_type=caller.actor_type, entered_by=actor_handle(caller),
                  entered_by_user_id=caller.user_id, entered_by_key_id=caller.key_id, urgency=body.urgency,
                  clinical_note=body.clinical_note, phone_digest=protected.digest,
                  phone_encrypted=protected.encrypted, phone_mask=protected.mask, hmac_key_fp=hf, enc_key_fp=ef,
                  status=(OrderStatus.AWAITING_PATIENT_CONFIRMATION
                          if mode == ChoiceMode.DOCTOR_PRESELECTED and not send_now
                          else OrderStatus.AWAITING_PATIENT_CHOICE),
                  choice_mode=mode,
                  suggested_lab_member_id=lab.id if mode == ChoiceMode.DOCTOR_PRESELECTED else None,
                  order_kind=OrderKind(body.order_kind), fasting=body.fasting, pregnancy=body.pregnancy,
                  lmp_date=body.lmp_date)
    if family is not None:
        order.family_account_ref = family.account_ref
        order.family_relationship = family.relationship
        order.patient_is_minor = ctx.minor
        order.consent_basis = family.consent.basis
        order.consent_recorded_at = family.consent.recorded_at
        order.consent_text_version = family.consent.text_version
    _snapshot(order, body.patient)
    db.add(order)
    await db.flush()
    db.add_all([OrderItem(order_id=order.id, test_id=t.id, position=i) for i, t in enumerate(tests)])
    await db.flush()
    if send_now and ctx.family:
        # P5-9: the patient side chose in the app; the app's declared person is the evidence. No ORDER_SENT text:
        # the app shows it (and receives the webhook).
        await send_to_lab(db, order, lab, Choice(
            mode=ChoiceMode.ASK_PATIENT, chosen_by=ChosenBy.PATIENT,
            evidence=ChoiceEvidence.APP_RECORDED_PATIENT_CHOICE, evidence_actor_type=caller.actor_type,
            evidence_actor=actor_handle(caller)), actor=actor, created=True)
        if adult_relative(order):
            # Review round 1 (G-3): the holder of the order's phone may not be the app's user — tell them where the
            # tests went, with the link to see, change or cancel (the app's own budget, G-1).
            await message_patient(db, order, MessageTemplate.ORDER_SENT, lab=lab, app_action=True)
    elif send_now:
        agreed = mode == ChoiceMode.DOCTOR_PRESELECTED
        await send_to_lab(db, order, lab, Choice(
            mode=mode,
            chosen_by=ChosenBy.DOCTOR_WITH_PATIENT_AGREEMENT if agreed else ChosenBy.PATIENT,
            evidence=(ChoiceEvidence.CLINIC_RECORDED_PATIENT_AGREEMENT if agreed
                      else ChoiceEvidence.CLINIC_RECORDED_PATIENT_CHOICE),
            evidence_actor_type=caller.actor_type, evidence_actor=actor_handle(caller)), actor=actor, created=True)
    else:
        await db.refresh(order, attribute_names=["status_changed_at", "created_at"])
        await record_event(db, order, kind=EventKind.STATUS_CHANGED, from_status=None, to_status=order.status,
                           actor=actor)
        if choice.mode == "DECIDE_LATER":
            await issue_code(db, order, actor, app_action=ctx.family)      # P5-9: the code goes to the order's phone
        else:
            await message_patient(db, order, MessageTemplate.ORDER_LINK,
                                  lab=lab if mode == ChoiceMode.DOCTOR_PRESELECTED else None, app_action=ctx.family)
    await record_for(db, caller, action="order.created", subject_type="order", subject_id=order.id,
                     member_id=ctx.clinic_id or sender.id,
                     detail={"order_id": order.id, "choice_mode": mode.value, "test_count": len(tests),
                             "urgency": body.urgency.value, "door": actor.door.value, "family": ctx.family})
    return order


async def issue_code(db: AsyncSession, order: Order, actor: OrderActor, *, app_action: bool = False) -> str:
    """A "decide later" code for the order (design §4.1 ③): only its SHA-256 is stored, and it is texted to the order's
    phone with its end date. Returns the code for the PATIENT's own page (``/patient/order/decide-later``); order
    creation by a family app never returns it (P5-9). The order row is locked and AWAITING_PATIENT_CHOICE. Review round
    3 (J-2): ``app_action`` only when the APP's order creation asked for it — a code the phone holder asks for on their
    own page is never counted against the app."""
    from datetime import timedelta

    from app.orders import patients
    for _ in range(5):  # a 40-bit code colliding with a live one is very unlikely; try again if it happens
        code = patients.new_code()
        try:
            async with db.begin_nested():
                order.code_digest = patients.code_digest(code)
                order.code_issued_at = func.now()  # the DATABASE clock: the code's 7 days are timed from it
                await db.flush()
            break
        except IntegrityError:
            continue
    else:
        raise ApiError(503, "TRY_AGAIN", "Please try again", None)
    await record_event(db, order, kind=EventKind.CODE_ISSUED, from_status=order.status, to_status=order.status,
                       actor=actor)
    shown = patients.display_code(code)
    await db.refresh(order, attribute_names=["code_issued_at"])
    until = order.code_issued_at + timedelta(hours=get_settings().ORDER_EXPIRE_AFTER_HOURS)
    await queue_message(db, template=MessageTemplate.ORDER_CODE, channel=Channel.SMS,
                        destination=crypto.decrypt(order.phone_encrypted),
                        body=templates.order_code(shown, templates.india_date(until)),
                        sender_member_id=order.sender_member_id, clinic_member_id=order.clinic_member_id,
                        app_action=app_action)
    return shown


def created_out(order: Order) -> OrderCreated:
    return OrderCreated(id=order.id, short_ref=short_ref(order.id), order_kind=order.order_kind, status=order.status, choice_mode=order.choice_mode,
                        chosen_by=order.chosen_by,
                        lab_id=order.lab_member_id if order.status in AT_LAB else None,
                        suggested_lab_id=order.suggested_lab_member_id, created_at=order.created_at,
                        code_sent_to="ORDER_PHONE" if order.code_digest is not None else None)


# =========================================================================== cancelling


async def cancel(db: AsyncSession, order: Order, *, actor: OrderActor, reason: CancelReason,
                 by_patient: bool) -> Order:
    """Before SAMPLE_COLLECTED only (design §4.1). The order row must be locked."""
    if order.status not in CANCELLABLE:
        raise ApiError(409, "ORDER_STATE_CONFLICT", f"An order that is {order.status.value} cannot be cancelled",
                       None)
    at_lab = order.status in AT_LAB
    not_accepted = order.status == OrderStatus.SENT
    send = await end_current_send(db, order, SendEnd.CANCELLED) if at_lab else None
    order.cancel_reason = reason
    await transition(db, order, OrderStatus.CANCELLED, actor=actor,
                     reason=EventReason.CANCELLED_BY_PATIENT if by_patient else EventReason.CANCELLED_BY_SENDER,
                     send_id=send.id if send else None, lab_id=order.lab_member_id if at_lab else None)
    if not_accepted:
        # Round 2 (R2-1): a lab that never accepted is told (the event above) and then forgets the order, as when the
        # patient moves it. A lab that ACCEPTED keeps seeing the cancelled order (it may have prepared for it).
        order.lab_member_id = None
        order.current_send_id = None
        await db.flush()
    if not by_patient:
        if order.family_account_ref is not None and actor.member_id == order.sender_member_id:
            # Review round 3 (J-1): the family app's cancel is NEVER refused for text volume. Below its daily budget the
            # "cancelled" text goes (and counts); at the budget the order is still cancelled, the text is not sent, and
            # the suppression is recorded (ids only) — the holder's link page shows the order as cancelled.
            from app.messaging.ceiling import app_may_text
            if await app_may_text(db, crypto.decrypt(order.phone_encrypted), order.sender_member_id, 1):
                await message_patient(db, order, MessageTemplate.ORDER_CANCELLED, app_action=True)
            else:
                await record_event(db, order, kind=EventKind.TEXT_SUPPRESSED, from_status=order.status,
                                   to_status=order.status, actor=actor, reason=EventReason.APP_TEXT_BUDGET)
        else:
            await message_patient(db, order, MessageTemplate.ORDER_CANCELLED)
    return order


async def _held(db: AsyncSession, order: Order, template: MessageTemplate, *, complete: bool = True,
                why: str | None = None) -> bool:
    """Plan 05 (P5-19, NB-017): rank first, then cap (DONT-DO #52) — only a ROUTINE text is ever held, and only above
    the phone's daily ceiling. Asked BEFORE any link is issued, so a held text never replaces the patient's link."""
    from app.messaging import ceiling
    if ceiling.text_class(template, complete=complete, why=why) != ceiling.TextClass.ROUTINE:
        return False
    return not await ceiling.allow_routine(db, crypto.decrypt(order.phone_encrypted), order.sender_member_id,
                                           order.clinic_member_id, order_id=order.id)


async def _merge_result_text(db: AsyncSession, order: Order) -> bool:
    """Ruling E-5 (round 3): completion, correction and withdrawal texts within RESULT_TEXT_MERGE_MINUTES of the last
    one are not sent now: ONE follow-up (RESULT_UPDATED, pointing to the current link) is due when the window ends
    (``timers``). Returns True when this text was merged; otherwise records that a text goes out now."""
    minutes = get_settings().RESULT_TEXT_MERGE_MINUTES
    recent = (await db.execute(select(Order.result_texted_at > func.now() - func.make_interval(
        0, 0, 0, 0, 0, 0, minutes * 60)).where(Order.id == order.id))).scalar_one()
    if recent:
        if order.result_text_due_at is None:
            order.result_text_due_at = (await db.execute(select(Order.result_texted_at + func.make_interval(
                0, 0, 0, 0, 0, 0, minutes * 60)).where(Order.id == order.id))).scalar_one()
        await db.flush()
        return True
    order.result_texted_at = func.now()
    order.result_text_due_at = None
    await db.flush()
    return False


def _counts_for_resend():
    """Links that use up the clinic's resend allowance: all except AUTOMATIC result links (round 1, M-5 — a busy lab's
    corrections must never stop the clinic resending) and links the PATIENT asked for (plan WEB B1a, W-3 — they have
    their own per-order limits)."""
    from sqlalchemy import and_, not_

    from app.orders.models import LinkPurpose, PatientLink
    return and_(not_(and_(PatientLink.purpose == LinkPurpose.RESULT, PatientLink.requested_by_clinic.is_(False))),
                PatientLink.requested_by_patient.is_(False))


async def _automatic_result_links_today(db: AsyncSession, order: Order) -> int:
    """The lab's AUTOMATIC result links (never the clinic's, never the patient's own — plan WEB B1a, W-3)."""
    from app.orders.models import LinkPurpose, PatientLink
    return (await db.execute(select(func.count()).select_from(PatientLink).where(
        PatientLink.order_id == order.id, PatientLink.purpose == LinkPurpose.RESULT,
        PatientLink.requested_by_clinic.is_(False), PatientLink.requested_by_patient.is_(False),
        PatientLink.created_at > func.now() - func.make_interval(0, 0, 0, 1)))).scalar_one()


async def resend_link(db: AsyncSession, caller: Any, order: Order, purpose: str | None = None) -> None:
    """The clinic sends the patient a NEW link (older links and their sessions stop working). Round 2; plan 04B widened
    it with a PURPOSE (ruling R4B-10): CHOICE while the order waits for its lab, RESULT once results exist (default:
    from the state). Limited per order per day and per phone per day — every link issued counts except AUTOMATIC result
    links (round 1, M-5: those have their own cap, RESULT_TEXTS_PER_ORDER_PER_DAY);
    audited. A paused sender does not block a RESULT link (R-01: results continue). The order is locked."""
    from app.orders.models import LinkPurpose, PatientLink
    from app.orders.states import PATIENT_MAY_CHOOSE, WITH_RESULTS
    from app.results.models import OrderReport
    had_reports = order.status == OrderStatus.IN_TESTING and (await db.execute(select(OrderReport.id).where(
        OrderReport.order_id == order.id).limit(1))).first() is not None     # round 3 (spec m-N5): all withdrawn
    result_states = WITH_RESULTS | ({OrderStatus.IN_TESTING} if had_reports else set())
    wanted = LinkPurpose(purpose) if purpose else (LinkPurpose.RESULT if order.status in result_states
                                                  else LinkPurpose.CHOICE)
    if wanted == LinkPurpose.RESULT:
        if order.status not in result_states:
            raise ApiError(409, "ORDER_STATE_CONFLICT", "A result link is only for an order with results", None)
    else:
        if order.status == OrderStatus.CLOSED_NOT_PERFORMED:
            raise ApiError(409, "ORDER_STATE_CONFLICT", "No test could be performed on this order, so there is no "
                           "link to send; the patient was told by text. Place a new order if tests are still needed.",
                           None)
        if order.status in (OrderStatus.CANCELLED, OrderStatus.EXPIRED):
            raise ApiError(409, "ORDER_STATE_CONFLICT", f"This order is {order.status.value.lower()}; there is no "
                           "link to send.", None)
        if order.status not in PATIENT_MAY_CHOOSE:
            raise ApiError(409, "ORDER_STATE_CONFLICT", "The patient's link is only for an order still waiting for "
                           "its lab", None)
        if not await sender_can_send(db, order):
            raise ApiError(409, "SENDER_NOT_SENDABLE", paused_notice(await orderer_for(db, order)), None)
    issued = (await db.execute(select(func.count()).select_from(PatientLink).where(
        PatientLink.order_id == order.id, PatientLink.created_at > func.now() - func.make_interval(0, 0, 0, 1),
        _counts_for_resend()))).scalar_one()
    if issued >= get_settings().ORDER_LINKS_PER_ORDER_PER_DAY:
        raise ApiError(429, "TOO_MANY_LINKS", "Too many links sent for this order today. Try again tomorrow.", None)
    # Round 3: and per PHONE across all its orders. Review round 1 (G-1): per (this SENDER, phone) — another sender's
    # links (a family app typing this phone) never use up this sender's resends. Review round 2 (H-1): per CLINIC too —
    # two clinics behind one EHR app never use up each other's.
    to_phone = (await db.execute(select(func.count()).select_from(PatientLink).join(Order, Order.id == PatientLink.order_id)
                                 .where(Order.sender_member_id == order.sender_member_id,
                                        Order.clinic_member_id.is_not_distinct_from(order.clinic_member_id),
                                        Order.phone_digest.in_(contacts.phone_digests(crypto.decrypt(
                                            order.phone_encrypted))),
                                        _counts_for_resend(),
                                        PatientLink.created_at > func.now() - func.make_interval(0, 0, 0, 1)))
                ).scalar_one()
    if to_phone >= get_settings().PATIENT_LINKS_PER_PHONE_PER_DAY:
        raise ApiError(429, "TOO_MANY_LINKS", "Too many links sent to this phone today. Try again tomorrow.", None)
    family = order.family_account_ref is not None
    if family and wanted != LinkPurpose.RESULT:
        # Review round 2 (H-4): a family app's resend is its own action — refused at its text budget, before any link.
        # Review round 3 (J-2): a RESULTS link resend is neither counted nor refused (TOO_MANY_LINKS still applies), and
        # the refusal says truthfully whether a working link exists.
        from app.messaging.ceiling import check_app_text_budget
        await check_app_text_budget(db, crypto.decrypt(order.phone_encrypted), order.sender_member_id, 1,
                                    link_works=await has_live_choice_link(db, order))
    if wanted == LinkPurpose.RESULT:
        await message_patient(db, order, MessageTemplate.RESULT_READY, lab=await db.get(Member, order.lab_member_id),
                              complete=order.status == OrderStatus.COMPLETED, by_clinic=True)
    elif order.status == OrderStatus.SENT:
        await message_patient(db, order, MessageTemplate.ORDER_SENT, lab=await db.get(Member, order.lab_member_id),
                              app_action=family)
    else:
        suggested = (await db.get(Member, order.suggested_lab_member_id)
                     if order.status == OrderStatus.AWAITING_PATIENT_CONFIRMATION else None)
        await message_patient(db, order, MessageTemplate.ORDER_LINK, lab=suggested, app_action=family)
    await record_for(db, caller, action="order.link_resent", subject_type="order", subject_id=order.id,
                     member_id=caller.member_id, detail={"order_id": order.id})


# =========================================================================== the family app chooses (again)


async def choose_lab_for_family(db: AsyncSession, caller: Any, order_id: uuid.UUID, lab_id: uuid.UUID) -> Order:
    """Plan 05 (P5-10): the family app that placed the order records the patient side's choice of lab — after a
    decline, a release or no response, or to move an order the lab has not accepted yet. Only through ``send_to_lab``;
    the patient's own link keeps working too (the latest send wins)."""
    if caller.member_kind != MemberKind.APP or (await db.get(Member, caller.member_id)).app_kind != AppKind.PHR:
        raise ApiError(403, "FAMILY_APPS_ONLY", "Only the family app that placed an order chooses its lab here; the "
                       "patient chooses through their link", None)
    if caller.key_id is not None and caller.actor_user_id is None:
        raise ApiError(422, "ACTOR_REQUIRED", "Send X-Actor-Id naming the person who chose the lab", "X-Actor-Id")
    order = await visible_order(db, caller, order_id)
    lab = await lock_parties(db, order, lab_id)
    order = await lock_order(db, order.id)
    from app.orders.states import PATIENT_MAY_CHOOSE
    if order.status not in PATIENT_MAY_CHOOSE:
        raise ApiError(409, "ORDER_STATE_CONFLICT", f"An order that is {order.status.value} cannot change its lab",
                       None)
    # Review round 1 (G-3) / round 2 (H-3), under the order lock (DONT-DO #61): on an adult relative's order, the lab the
    # holder of the order's phone chose or redeemed (link + OTP, code + OTP) is theirs while the order is there.
    if await phone_holder_decided(db, order):
        raise _phone_holder_decided()
    # Review round 1 (security M-5) / round 2 (H-7): at most APP_LAB_CHANGES_PER_ORDER real MOVES by the app — away from
    # a lab the app had chosen. A first choice (after DECIDE_LATER / ASK_PATIENT), a choice after a decline, release or
    # no response, or a move away from the holder's own lab is not one of them.
    current = None
    if order.status == OrderStatus.SENT and order.current_send_id is not None:
        current = (await db.execute(select(OrderSend.evidence).where(OrderSend.id == order.current_send_id))
                   ).scalar_one_or_none()
    if current == ChoiceEvidence.APP_RECORDED_PATIENT_CHOICE:      # this choice MOVES the order off the app's own lab
        moves = await app_moves(db, order.id, caller.member_id)
        if moves >= APP_LAB_CHANGES_PER_ORDER:
            raise ApiError(409, "TOO_MANY_LAB_CHANGES", f"This order was already moved {moves} times away from a lab "
                           "chosen in the app; the person holding the order's phone can still choose through the "
                           "order's link (ask for a new one with resend-link)", None)
    if adult_relative(order):     # H-4: the holder is texted — the app's own action, refused at its text budget
        from app.messaging.ceiling import check_app_text_budget
        await check_app_text_budget(db, crypto.decrypt(order.phone_encrypted), order.sender_member_id, 1,
                                    link_works=await has_live_choice_link(db, order))
    had_code = order.code_digest is not None
    actor = member_actor(caller)
    await send_to_lab(db, order, lab, Choice(
        mode=ChoiceMode.ASK_PATIENT, chosen_by=ChosenBy.PATIENT, evidence=ChoiceEvidence.APP_RECORDED_PATIENT_CHOICE,
        evidence_actor_type=caller.actor_type, evidence_actor=actor_handle(caller)), actor=actor)
    if adult_relative(order):     # G-3: the holder is told (spec M-1: and that a code it held no longer works)
        await message_patient(db, order, MessageTemplate.ORDER_SENT, lab=lab, code_voided=had_code, app_action=True)
    return order


async def app_moves(db: AsyncSession, order_id: uuid.UUID, app_id: uuid.UUID) -> int:
    """H-7: how often the app moved this order AWAY from a lab the app had chosen (the leave event of each move names
    the send it ended; only sends recorded in the app count, only moves by the app itself)."""
    return (await db.execute(select(func.count()).select_from(OrderEvent).join(
        OrderSend, OrderSend.id == OrderEvent.send_id).where(
        OrderEvent.order_id == order_id, OrderEvent.kind == EventKind.STATUS_CHANGED,
        OrderEvent.reason == EventReason.PATIENT_CHANGED_LAB, OrderEvent.actor_member_id == app_id,
        OrderSend.evidence == ChoiceEvidence.APP_RECORDED_PATIENT_CHOICE))).scalar_one()


async def phone_holder_decided(db: AsyncSession, order: Order) -> bool:
    """Review round 2 (H-3): on an adult relative's order, the order is at the lab the holder of the order's phone chose
    through the link or redeemed with the code — its CURRENT send carries that evidence. When that lab declines,
    releases or does not respond, the holder's choice no longer exists (no current send) and the block lifts. Call with
    the order row locked (DONT-DO #61)."""
    if not adult_relative(order) or order.current_send_id is None:
        return False
    evidence = (await db.execute(select(OrderSend.evidence).where(OrderSend.id == order.current_send_id))
                ).scalar_one_or_none()
    return evidence in PHONE_HOLDER_EVIDENCE


def _phone_holder_decided() -> ApiError:
    return ApiError(409, "PHONE_HOLDER_DECIDED", "The person holding this order's phone chose this lab through the "
                    "order's link; only they can change or cancel it, through that link (or the lab, by declining)",
                    None)


async def require_app_may_cancel(db: AsyncSession, caller: Any, order: Order) -> None:
    """Review round 2, for a FAMILY app's cancel (the order row locked): H-3 — not while the order is at the lab the holder
    of an adult relative's phone chose (409 PHONE_HOLDER_DECIDED). Review round 3 (J-1): the text budget NEVER refuses a
    cancel (``cancel`` suppresses the "cancelled" text at the budget instead)."""
    if order.family_account_ref is None or caller.member_kind != MemberKind.APP:
        return
    if await phone_holder_decided(db, order):
        raise _phone_holder_decided()


# =========================================================================== reading


async def visible_clauses(db: AsyncSession, caller: Any, *, own_only: bool = False) -> list:
    """``own_only``: for ACTIONS (cancel, resend link) a DOCTOR session is limited to the orders in their own name even
    when the clinic lets doctors SEE all its orders (round 3)."""
    from app.members.service import doctor_for_caller
    if caller.is_operator or caller.member_id is None:
        raise ApiError(403, "FORBIDDEN", "The operator does not read patients' orders", None)
    if caller.member_kind == MemberKind.CLINIC:
        if caller.user_id is not None and caller.user_role == "DOCTOR":
            own = await doctor_for_caller(db, caller)
            if own is None:
                raise ApiError(403, "NOT_A_DOCTOR", "Your doctor record is not active in this clinic", None)
            clinic = await db.get(Member, caller.member_id)
            if not own_only and clinic is not None and clinic.doctors_see_all_clinic_orders:  # R2-6: seeing only
                return [Order.clinic_member_id == caller.member_id]
            return [Order.clinic_member_id == caller.member_id, Order.doctor_id == own.id]
        return [Order.clinic_member_id == caller.member_id]
    if caller.member_kind == MemberKind.APP:
        return [Order.sender_member_id == caller.member_id, app_still_authorised_clause(caller.member_id)]
    raise ApiError(403, "KIND_NOT_ALLOWED", "Labs read the orders sent to them at /api/v1/lab/orders", None)


def app_still_authorised_clause(app_id: uuid.UUID):
    """An app's access to an order it placed FOR A CLINIC lasts only while that clinic's authorisation is active
    (security review, plan 04A): revoking the app ends its reads, actions and webhooks at once. An order with no clinic
    (a family app's own order, plan 05) depends on the app alone."""
    from sqlalchemy import exists, or_

    from app.members.models import AppAuthorisation
    return or_(Order.clinic_member_id.is_(None), exists(select(AppAuthorisation.id).where(
        AppAuthorisation.clinic_member_id == Order.clinic_member_id, AppAuthorisation.app_member_id == app_id,
        AppAuthorisation.revoked_at.is_(None))))


async def visible_order(db: AsyncSession, caller: Any, order_id: uuid.UUID, *, lock: bool = False,
                        own_only: bool = False) -> Order:
    clauses = await visible_clauses(db, caller, own_only=own_only)
    order = (await db.execute(select(Order).where(Order.id == order_id, *clauses))).scalar_one_or_none()
    if order is None:
        raise _not_found()
    return await lock_order(db, order.id) if lock else order


async def record_view(db: AsyncSession, caller: Any, order: Order) -> None:
    """"Who looked at this patient?" — every detail read of an order is an audit row (ids only)."""
    await AuditService(db).record_read(
        actor_key_id=caller.key_id, actor_type=caller.actor_type, actor_user_id=caller.actor_user_id,
        action="order.viewed", subject_type="order", subject_id=str(order.id), member_id=caller.member_id,
        detail={"order_id": order.id})


async def _names(db: AsyncSession, ids: set) -> dict:
    ids = {i for i in ids if i is not None}
    if not ids:
        return {}
    return dict((await db.execute(select(Member.id, Member.legal_name).where(Member.id.in_(ids)))).all())


async def _doctors(db: AsyncSession, ids: set) -> dict:
    ids = {i for i in ids if i is not None}
    if not ids:
        return {}
    return dict((await db.execute(select(Doctor.id, Doctor.full_name).where(Doctor.id.in_(ids)))).all())


def _lab(lab_id, names) -> LabRef | None:
    return LabRef(id=lab_id, name=names.get(lab_id, "")) if lab_id is not None else None


async def _open_critical(db: AsyncSession, order_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """Plan 04B: which of these orders have a critical result nobody acknowledged yet. Web review round 2 (Z-8, DONT-DO
    #100): the ONE open-alert rule (``results.service.open_alert_conditions`` — a withdrawn report's alert is not open),
    as ``/seq``, the ``critical`` filter and the counts use it."""
    from app.results.models import CriticalAlert
    from app.results.service import open_alert_conditions
    if not order_ids:
        return set()
    return set((await db.execute(select(CriticalAlert.order_id).where(
        CriticalAlert.order_id.in_(order_ids), *open_alert_conditions()))).scalars())


async def summaries(db: AsyncSession, orders: list[Order]) -> list[OrderSummary]:
    names = await _names(db, {o.lab_member_id for o in orders})
    doctors = await _doctors(db, {o.doctor_id for o in orders})
    critical = await _open_critical(db, [o.id for o in orders])
    return [OrderSummary(
        id=o.id, short_ref=short_ref(o.id), order_kind=o.order_kind, status=o.status, status_changed_at=o.status_changed_at, created_at=o.created_at, urgency=o.urgency,
        choice_mode=o.choice_mode, chosen_by=o.chosen_by, clinic_id=o.clinic_member_id,
        doctor=DoctorRef(id=o.doctor_id, full_name=doctors.get(o.doctor_id, "")) if o.doctor_id else None,
        patient_name=o.patient_name, lab=_lab(o.lab_member_id if o.status in AT_LAB or
                                                               o.status == OrderStatus.CANCELLED else None, names),
        attention=o.attention, critical_unacknowledged=o.id in critical) for o in orders]


async def record_list(db: AsyncSession, caller: Any, order_ids: list[uuid.UUID]) -> None:
    """A list shows patients' names: who saw which orders is recorded too (round 1), one row per list, ids only."""
    if order_ids:
        await AuditService(db).record_read(
            actor_key_id=caller.key_id, actor_type=caller.actor_type, actor_user_id=caller.actor_user_id,
            action="orders.listed", subject_type="member", subject_id=str(caller.member_id),
            member_id=caller.member_id, detail={"order_ids": order_ids[:100], "count": len(order_ids)})


async def list_clauses(db: AsyncSession, caller: Any, *, statuses: list[OrderStatus] | None = None,
                       attention: bool | None = None, critical: bool | None = None) -> list:
    """The orders list's filter — the caller's visibility plus the list's own filters. ONE rule for the list and its
    count-only routes (plan WEB B3: ``alert_counts``)."""
    from sqlalchemy import and_, not_, or_

    from app.results.critical import open_clause
    clauses = await visible_clauses(db, caller)
    if statuses:
        clauses.append(Order.status.in_(statuses))
    if attention is not None:
        # Plan 04B: an unacknowledged critical result always needs attention, whatever the flag says.
        needs = or_(Order.attention.is_not(None), open_clause())
        clauses.append(needs if attention else not_(needs))
    if critical is not None:
        clauses.append(open_clause() if critical else and_(not_(open_clause())))
    return clauses


async def count_where(db: AsyncSession, clauses: list) -> int:
    return (await db.execute(select(func.count()).select_from(Order).where(*clauses))).scalar_one()


async def list_orders(db: AsyncSession, caller: Any, *, statuses: list[OrderStatus] | None, attention: bool | None,
                      limit: int, offset: int, critical: bool | None = None) -> tuple[list[OrderSummary], int]:
    clauses = await list_clauses(db, caller, statuses=statuses, attention=attention, critical=critical)
    total = await count_where(db, clauses)
    rows = list((await db.execute(select(Order).where(*clauses).order_by(Order.created_at.desc(), Order.id)
                                  .limit(limit).offset(offset))).scalars())
    await record_list(db, caller, [o.id for o in rows])
    return await summaries(db, rows), total


async def tests_of(db: AsyncSession, order_id: uuid.UUID) -> list[TestRef]:
    return [TestRef(code=c, name=n) for c, n in (await db.execute(
        select(CatalogueTest.code, CatalogueTest.name).join(OrderItem, OrderItem.test_id == CatalogueTest.id)
        .where(OrderItem.order_id == order_id).order_by(OrderItem.position))).all()]


async def sends_of(db: AsyncSession, order_id: uuid.UUID, *, lab_id: uuid.UUID | None = None) -> list[SendOut]:
    query = select(OrderSend).where(OrderSend.order_id == order_id).order_by(OrderSend.seq_no)
    if lab_id is not None:
        query = query.where(OrderSend.lab_member_id == lab_id)
    sends = list((await db.execute(query)).scalars())
    names = await _names(db, {s.lab_member_id for s in sends})
    prices: dict = {s.id: [] for s in sends}
    if sends:
        for send_id, code, paise in (await db.execute(
                select(OrderSendPrice.send_id, CatalogueTest.code, OrderSendPrice.price_paise)
                .join(CatalogueTest, CatalogueTest.id == OrderSendPrice.test_id)
                .where(OrderSendPrice.send_id.in_(prices)).order_by(CatalogueTest.code))).all():
            prices[send_id].append(PriceOut(code=code, price_paise=paise, price_rupees=rupees(paise)))
    recollections = dict((await db.execute(
        select(OrderEvent.send_id, func.count()).where(OrderEvent.order_id == order_id,
                                                        OrderEvent.reason == EventReason.RECOLLECTION_NEEDED)
        .group_by(OrderEvent.send_id))).all()) if sends else {}
    return [SendOut(seq_no=s.seq_no, lab=_lab(s.lab_member_id, names), choice_mode=s.choice_mode,
                    chosen_by=s.chosen_by, evidence=s.evidence, evidence_actor_type=s.evidence_actor_type,
                    evidence_actor=s.evidence_actor, sent_at=s.sent_at, ended_at=s.ended_at, end_reason=s.end_reason,
                    decline_reason=s.decline_reason, decline_note=s.decline_note,
                    release_reason=s.release_reason, release_note=s.release_note,
                    recollection_reason=s.recollection_reason, recollection_note=s.recollection_note,
                    recollections=recollections.get(s.id, 0),
                    total_price_paise=s.total_price_paise, total_price_rupees=rupees(s.total_price_paise),
                    prices=prices[s.id]) for s in sends]


async def events_of(db: AsyncSession, order_id: uuid.UUID) -> list[EventOut]:
    return [EventOut(seq=e.seq, kind=e.kind, from_status=e.from_status, to_status=e.to_status, reason=e.reason,
                     recollection_reason=e.recollection_reason, note=e.note, lab_id=e.lab_member_id, door=e.door, actor_type=e.actor_type, at=e.created_at)
            for e in (await db.execute(select(OrderEvent).where(OrderEvent.order_id == order_id)
                                       .order_by(OrderEvent.seq))).scalars()]


async def abha_verified(db: AsyncSession, order_id: uuid.UUID) -> bool:
    """Plan 06 (P6-14): a verification row exists for the order. Read by SQL: the orders module never imports
    ``app.abdm`` (P6-1)."""
    # Plan 06 review round 3 (S-1): a released binding (the sender's correction, the operator's wrong-ABHA mark) no
    # longer makes the order's ABHA "verified".
    return bool((await db.execute(text(
        "SELECT EXISTS (SELECT 1 FROM abha_verifications v WHERE v.order_id = :o AND v.method::text IN "
        "('M1_ABHA_NUMBER_OTP', 'M1_ABHA_ADDRESS_OTP', 'ABDM_LOGIN_DISCOVERY') AND NOT EXISTS (SELECT 1 FROM "
        "abha_binding_releases r WHERE r.verification_id = v.id))"), {"o": order_id})).scalar_one())


def patient_out(patient: Patient, order: Order, *, verified: bool = False) -> PatientOut:
    """The order's own snapshot (round 1, C1); only the reference comes from the sender's record."""
    return PatientOut(ref=patient.sender_ref, full_name=order.patient_name, birth_date=order.patient_birth_date,
                      age_years=order.patient_age_years, sex=order.patient_sex, phone_mask=order.phone_mask,
                      abha_mask=order.abha_mask, abha_checksum_valid=order.abha_checksum_valid,
                      abha_verified=verified, abha_address_mask=order.abha_address_mask)


async def order_out(db: AsyncSession, order: Order) -> OrderOut:
    """Plan 05 (P5-12): a family order shows its family facts and never the critical-alert timeline (the app gets the
    patient's view)."""
    family = order.family_account_ref is not None
    [summary] = await summaries(db, [order])
    names = await _names(db, {order.suggested_lab_member_id})
    patient = await db.get(Patient, order.patient_id)
    return OrderOut(**summary.model_dump(), sender_id=order.sender_member_id, door=order.door,
                    entered_by_actor_type=order.entered_by_actor_type, tests=await tests_of(db, order.id),
                    clinical_note=order.clinical_note, patient=patient_out(patient, order, verified=await abha_verified(db, order.id)),
                    suggested_lab=_lab(order.suggested_lab_member_id, names), chosen_at=order.chosen_at,
                    cancel_reason=order.cancel_reason, event_seq=order.event_seq, fasting=order.fasting,
                    pregnancy=order.pregnancy, lmp_date=order.lmp_date,
                    sends=await sends_of(db, order.id), events=await events_of(db, order.id),
                    results=await _results_summary(db, order),
                    critical_alert=None if family else await _latest_alert(db, order),
                    family=FamilyOut(relationship=order.family_relationship,
                                     patient_is_minor=order.patient_is_minor, consent_basis=order.consent_basis,
                                     consent_text_version=order.consent_text_version) if family else None,
                    open_flags=await _open_flags(db, order))


async def _open_flags(db: AsyncSession, order: Order):
    from app.results.service import open_attention
    return await open_attention(db, order)


async def _results_summary(db: AsyncSession, order: Order):
    """While the order has results (REPORT_READY, COMPLETED) — and, web review round 3 (API3-3), in IN_TESTING once
    any report exists (every one withdrawn): ``resend_link`` sends a RESULT link then (``had_reports``), and the clinic's
    page offers that link only from this summary's ``report_count``."""
    from app.results.models import OrderReport
    from app.results.service import results_summary
    if order.status in (OrderStatus.REPORT_READY, OrderStatus.COMPLETED):
        return await results_summary(db, order)
    if order.status == OrderStatus.IN_TESTING and (await db.execute(select(OrderReport.id).where(
            OrderReport.order_id == order.id).limit(1))).first() is not None:
        return await results_summary(db, order)
    return None


async def _latest_alert(db: AsyncSession, order: Order):
    from app.results.service import latest_alert
    return await latest_alert(db, order.id)


__all__ = [
    "AWAITING",
    "SYSTEM_ACTOR",
    "Choice",
    "OrderActor",
    "cancel",
    "create_order",
    "lab_prices",
    "leave_lab",
    "lock_order",
    "lock_parties",
    "member_actor",
    "message_patient",
    "order_out",
    "patient_actor",
    "record_event",
    "send_to_lab",
    "transition",
    "visible_order",
]
