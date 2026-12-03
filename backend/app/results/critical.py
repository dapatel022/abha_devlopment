"""Critical results (design §4.2a; rulings R4B-8, R4B-9, R4B-15).

★ THE LAB DECIDES what is critical (a tick, or a value it flagged critical). The network keeps no thresholds.
★ DOCTOR ORDERS: at once, every channel the network has — the order's dashboard flag (``attention`` + the alert row the
  lists read), a text to the ORDERING doctor's own phone when they have a login, the webhook to the sender (the EHR) and
  the clinic, and the lab's view ("not yet acknowledged"). If nobody acknowledges within
  ``CRITICAL_ESCALATE_AFTER_MINUTES`` — or AT ONCE when nothing could reach the doctor directly (no login phone, no
  webhook-capable sender or clinic) — the timer sweep texts every active CLINIC_ADMIN once (``escalate``), never the
  ordering doctor again, never a revoked or unaccepted admin. Round 1 (spec I-4, data I-3): with no such admin, the
  clinic's own contact phone; with nobody at all the escalation is NOT done — it is recorded (event CRITICAL_UNREACHED,
  ``unreached_at``), shown to the lab ("escalation could not reach anyone": phone the clinic), listed for the operator
  (CLI ``critical-alert-status``) and retried hourly. Escalation has its own failure counter. A doctor who merely SEES
  all the clinic's orders is never paged.
★ WHO ACKNOWLEDGES: the ordering doctor (R3-3, ``doctor_for_caller``), a CLINIC_ADMIN of the order's clinic, or the
  clinic's key / an authorised EHR naming the person (``X-Actor-Id``, recorded as declared). A suspended clinic still
  can (R-01).
★ ORDERS WITH NO DOCTOR (plan 05, P5-13): the patient gets the lab's plain message with the lab's phone and "seek care
  now" — review round 1 (G-5): with the order's short reference and its RESULT link (essential) — the family app the
  webhook, and the LAB a text asking it to phone the patient. Review round 1 (G-6): a NO_DOCTOR alert closes ONLY when a
  person reached the patient — the LAB records "patient contacted", or the OPERATOR does (audited, with a reason). The
  app's acknowledgement is recorded as "seen in the app" and closes nothing. Past the window the lab is reminded ONCE
  and the operator lists it (since the alert was RAISED). It is never "escalated" and never pages a clinic admin.
★ NEVER LIMITED BY A PLAN (design §9.2): nothing on this path reads a lab's plan (plan 07 must keep it so).
★ Texts never carry the patient's name, a test, a value or a flag (R4B-9).
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import actor_handle, record_for
from app.config import get_settings
from app.errors import ApiError, describe_exception
from app.members.models import Channel, Doctor, Member
from app.messaging import templates
from app.messaging.models import MessageTemplate
from app.messaging.service import queue_message
from app.orders import service as orders
from app.orders.models import Order
from app.orders.states import Attention, EventKind
from app.results.models import (
    OPERATOR_CONTACT_REASONS,  # review round 2 (H-9): the one list
    AcknowledgedRole,
    ContactKind,
    ContactOutcome,
    CriticalAlert,
    CriticalAlertContact,
    CriticalAlertKind,
    OrderReport,
)
from app.security import crypto

logger = logging.getLogger("app.results")


def dashboard_url(order: Order) -> str:
    """Where the doctor or admin acts. The order id is not a secret (the page needs a sign-in)."""
    return f"{get_settings().PUBLIC_WEB_BASE_URL}/orders/{order.id}"


def _clinic_text(clinic: Member | None) -> str:
    return templates.safe_name(clinic.legal_name if clinic else None) or "your clinic"


async def _phone_of_user(db: AsyncSession, user_id: uuid.UUID | None) -> str | None:
    from app.people.models import User
    if user_id is None:
        return None
    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        return None
    return crypto.decrypt(user.phone_encrypted)


async def _webhook_capable(db: AsyncSession, member_id: uuid.UUID | None, clinic_id: uuid.UUID | None) -> bool:
    from app.webhooks.service import active_secret, may_receive
    if member_id is None:
        return False
    member = await db.get(Member, member_id)
    return bool(member and member.webhook_url and await active_secret(db, member_id) is not None
                and await may_receive(db, member, clinic_id))


async def _sender_or_clinic_hears(db: AsyncSession, order: Order) -> bool:
    return await _webhook_capable(db, order.sender_member_id, order.clinic_member_id) or (
        order.clinic_member_id not in (None, order.sender_member_id)
        and await _webhook_capable(db, order.clinic_member_id, order.clinic_member_id))


async def raise_alert(db: AsyncSession, order: Order, report: OrderReport, *, lab: Member,
                      actor: orders.OrderActor) -> CriticalAlert | None:
    """In the report's transaction (the order row is locked)."""
    await orders.record_event(db, order, kind=EventKind.CRITICAL_RESULT, from_status=order.status,
                              to_status=order.status, actor=actor, send_id=order.current_send_id, lab_id=lab.id,
                              report_id=report.id)
    lab_text = templates.lab_name(lab.legal_name)
    if order.doctor_id is None:
        return await _raise_no_doctor(db, order, report, lab)
    doctor = await db.get(Doctor, order.doctor_id)
    phone = await _phone_of_user(db, doctor.user_id if doctor and doctor.is_active else None)
    if phone is not None:
        clinic = await db.get(Member, order.clinic_member_id) if order.clinic_member_id else None
        await queue_message(db, template=MessageTemplate.CRITICAL_RESULT_DOCTOR, channel=Channel.SMS,
                            destination=phone, body=templates.critical_doctor(lab_text, _clinic_text(clinic),
                                                                              dashboard_url(order)))
    hears = await _sender_or_clinic_hears(db, order)
    minutes = get_settings().CRITICAL_ESCALATE_AFTER_MINUTES if (phone is not None or hears) else 0
    alert = CriticalAlert(order_id=order.id, report_id=report.id, doctor_id=order.doctor_id,
                          escalate_due_at=func.now() + func.make_interval(0, 0, 0, 0, 0, 0, minutes * 60),
                          doctor_texted=phone is not None, webhook_notified=hears)
    db.add(alert)
    await db.flush()
    if phone is not None:
        db.add(CriticalAlertContact(alert_id=alert.id, kind=ContactKind.DOCTOR, user_id=doctor.user_id,
                                    outcome=ContactOutcome.QUEUED))
    order.attention = Attention.CRITICAL_RESULT
    await db.flush()
    return alert


async def notify_family(db: AsyncSession, order: Order, lab: Member, report: OrderReport) -> None:
    """The plan 05 hook: design §4.2a's plain message to the order's phone (the family app hears it by webhook).
    Review round 1 (G-5, G-2): it names the order's short reference and carries a NEW RESULT link — this text IS the
    results text of the report (``_after_report`` sends no second one), and it counts as the order's latest result
    text (a completion within the merge window points back to this link). Never held: critical texts are ESSENTIAL.
    Review round 2 (H-6): it says what kind of report it is — a CORRECTION says so (never an identical second alarm);
    otherwise all results ready (and whether some tests could not be done), or some ready and the rest to follow."""
    from app.orders.models import LinkPurpose
    from app.orders.patients import issue_link
    from app.orders.states import OrderStatus
    from app.results.models import ReportKind
    from app.results.service import not_performed
    lab_phone = None
    if lab.contact_phone_encrypted and lab.contact_channel is not None and lab.contact_channel.is_phone:
        lab_phone = crypto.decrypt(lab.contact_phone_encrypted)
    url = await issue_link(db, order, LinkPurpose.RESULT)
    order.result_texted_at = func.now()
    order.result_text_due_at = None
    await db.flush()
    await queue_message(db, template=MessageTemplate.CRITICAL_RESULT_PATIENT, channel=Channel.SMS,
                        destination=crypto.decrypt(order.phone_encrypted),
                        body=templates.critical_patient(
                            templates.lab_name(lab.legal_name), lab_phone, orders.short_ref(order.id), url,
                            corrected=report.kind == ReportKind.CORRECTION,
                            complete=order.status == OrderStatus.COMPLETED,
                            some_not_done=bool(await not_performed(db, order.id))),
                        sender_member_id=order.sender_member_id, clinic_member_id=order.clinic_member_id)


async def _app_text(db: AsyncSession, order: Order) -> str:
    from app.orders.family import app_display
    return app_display(await db.get(Member, order.sender_member_id))


async def _raise_no_doctor(db: AsyncSession, order: Order, report: OrderReport, lab: Member) -> CriticalAlert:
    """Plan 05 (P5-13, OD-3): no doctor to page, and the network never picks one. At once: the patient's plain text,
    the app's webhook (the event above), and a text asking the LAB to phone the patient. With no lab phone the order
    goes on the operator's list at once. Never "escalated": it stays open until the lab or the operator records that
    the patient was contacted (G-6)."""
    await notify_family(db, order, lab, report)
    hears = await _sender_or_clinic_hears(db, order)
    minutes = get_settings().CRITICAL_ESCALATE_AFTER_MINUTES
    alert = CriticalAlert(order_id=order.id, report_id=report.id, doctor_id=None, kind=CriticalAlertKind.NO_DOCTOR,
                          escalate_due_at=func.now() + func.make_interval(0, 0, 0, 0, 0, 0, minutes * 60),
                          doctor_texted=False, webhook_notified=hears)
    db.add(alert)
    await db.flush()
    db.add(CriticalAlertContact(alert_id=alert.id, kind=ContactKind.PATIENT, user_id=None,
                                outcome=ContactOutcome.QUEUED))
    lab_phone = _clinic_contact_phone(lab)
    reached = False
    if lab_phone is not None:
        app = await _app_text(db, order)

        async def tell_lab():
            await queue_message(db, template=MessageTemplate.CRITICAL_NO_DOCTOR_LAB, channel=Channel.SMS,
                                destination=lab_phone, body=templates.critical_no_doctor_lab(app))
        reached = await _text(db, [alert], ContactKind.LAB, None, tell_lab)
    order.attention = Attention.CRITICAL_RESULT
    await db.flush()
    if not reached:     # nobody can be asked to phone the patient: the operator's list, at once (DONT-DO #48)
        await db.execute(update(CriticalAlert).where(CriticalAlert.id == alert.id).values(unreached_at=func.now()))
        await db.flush()
        await orders.record_event(db, order, kind=EventKind.CRITICAL_UNREACHED, from_status=order.status,
                                  to_status=order.status, actor=orders.SYSTEM_ACTOR, send_id=order.current_send_id,
                                  lab_id=order.lab_member_id, report_id=report.id)
    return alert


async def _escalate_no_doctor(db: AsyncSession, order: Order, due: list[CriticalAlert]) -> bool:
    """Plan 05 (P5-13): the window passed and nobody recorded "patient contacted": ONE reminder to the lab per alert,
    ever; the order goes on the operator's list (``unreached_at``). ``escalated_at`` is never set — no clinician was
    reached — so it stays listed until the lab or the operator records the contact (G-6). No clinic admin is ever
    paged."""
    lab = await db.get(Member, order.lab_member_id) if order.lab_member_id else None
    lab_phone = _clinic_contact_phone(lab)
    app = await _app_text(db, order)
    for alert in due:
        kinds = [k for k, _u in await _contacted(db, [alert.id])]
        if lab_phone is not None and ContactKind.LAB_REMINDER not in kinds:
            async def remind():
                await queue_message(db, template=MessageTemplate.CRITICAL_NO_DOCTOR_LAB_REMINDER, channel=Channel.SMS,
                                    destination=lab_phone, body=templates.critical_no_doctor_lab_reminder(app))
            await _text(db, [alert], ContactKind.LAB_REMINDER, None, remind)
    first_time = [a for a in due if a.unreached_at is None]
    await db.execute(update(CriticalAlert).where(CriticalAlert.id.in_([a.id for a in due])).values(
        unreached_at=func.now()))
    await recompute(db, order)
    await db.flush()
    for alert in first_time:
        await orders.record_event(db, order, kind=EventKind.CRITICAL_UNREACHED, from_status=order.status,
                                  to_status=order.status, actor=orders.SYSTEM_ACTOR, send_id=order.current_send_id,
                                  lab_id=order.lab_member_id, report_id=alert.report_id)
    return False


async def lab_patient_contacted(db: AsyncSession, caller: Any, order_id: uuid.UUID) -> tuple[int, datetime | None]:
    """Plan 05 (P5-13): the lab the order is at records that it phoned the patient about the critical result of an
    order with no doctor. Closes the alert (role LAB). Never clears the app's other flags (a lab read never does)."""
    from app.orders.lab import lab_order, require_lab
    from app.results.service import open_alert_conditions
    require_lab(caller)
    order = await lab_order(db, caller.member_id, order_id)
    if caller.user_id is None and caller.actor_user_id is None:
        raise ApiError(422, "ACTOR_REQUIRED", "Send X-Actor-Id naming the person who phoned the patient", "X-Actor-Id")
    await orders.lock_parties(db, order, caller.member_id)
    order = await orders.lock_order(db, order.id)
    if order.lab_member_id != caller.member_id:      # review round 1 (security M-4, DONT-DO #61): re-checked under
        raise orders._not_found()                    # the lock — the order may have moved while we waited
    open_alerts = list((await db.execute(select(CriticalAlert).where(
        CriticalAlert.order_id == order.id, CriticalAlert.kind == CriticalAlertKind.NO_DOCTOR,
        *open_alert_conditions()).with_for_update())).scalars())
    if not open_alerts:
        done = (await db.execute(select(CriticalAlert.id).where(
            CriticalAlert.order_id == order.id, CriticalAlert.kind == CriticalAlertKind.NO_DOCTOR,
            CriticalAlert.acknowledged_at.is_not(None)).limit(1))).first()
        if done is not None:
            raise ApiError(409, "ALREADY_ACKNOWLEDGED", "The patient contact was already recorded", None)
        raise ApiError(409, "NO_OPEN_CRITICAL_ALERT", "This order has no critical result waiting for a patient call",
                       None)
    await db.execute(update(CriticalAlert).where(CriticalAlert.id.in_([a.id for a in open_alerts])).values(
        acknowledged_at=func.now(), acknowledged_by_actor_type=caller.actor_type,
        acknowledged_by=actor_handle(caller), acknowledged_role=AcknowledgedRole.LAB.value))
    await db.flush()
    await orders.record_event(db, order, kind=EventKind.CRITICAL_ACKNOWLEDGED, from_status=order.status,
                              to_status=order.status, actor=orders.member_actor(caller), send_id=order.current_send_id,
                              lab_id=order.lab_member_id, report_id=open_alerts[-1].report_id)
    await recompute(db, order)
    await db.flush()
    await record_for(db, caller, action="critical.acknowledged", subject_type="order", subject_id=order.id,
                     member_id=caller.member_id,
                     detail={"order_id": order.id, "alert_count": len(open_alerts), "role": AcknowledgedRole.LAB.value})
    at = (await db.execute(select(CriticalAlert.acknowledged_at).where(CriticalAlert.id == open_alerts[0].id))
          ).scalar_one()
    return len(open_alerts), at




async def operator_patient_contacted(db: AsyncSession, caller: Any, order_id: uuid.UUID, reason: str
                                     ) -> tuple[int, datetime | None]:
    """Review round 1 (G-6, spec I-5): the OPERATOR records that the patient of an order with NO doctor was reached about
    its critical result (the operator phoned them, or the lab confirmed it by phone). Closes the NO_DOCTOR alert (role
    OPERATOR, the operator named); audited with the reason code. Never closes a doctor's alert (409). The operator
    never reads the order: ids and the reason only."""
    from app.results.service import open_alert_conditions
    if reason not in OPERATOR_CONTACT_REASONS:
        raise ApiError(422, "REASON_INVALID", "Give why the contact is recorded", "reason")
    found = await db.get(Order, order_id)
    if found is None:
        raise orders._not_found()
    await orders.lock_parties(db, found)
    order = await orders.lock_order(db, found.id)
    open_alerts = list((await db.execute(select(CriticalAlert).where(
        CriticalAlert.order_id == order.id, CriticalAlert.kind == CriticalAlertKind.NO_DOCTOR,
        *open_alert_conditions()).with_for_update())).scalars())
    if not open_alerts:
        done = (await db.execute(select(CriticalAlert.id).where(
            CriticalAlert.order_id == order.id, CriticalAlert.kind == CriticalAlertKind.NO_DOCTOR,
            CriticalAlert.acknowledged_at.is_not(None)).limit(1))).first()
        if done is not None:
            raise ApiError(409, "ALREADY_ACKNOWLEDGED", "The patient contact was already recorded", None)
        raise ApiError(409, "NO_OPEN_CRITICAL_ALERT", "This order has no critical result waiting for a patient call "
                       "(a doctor's critical result is acknowledged by the clinic)", None)
    await db.execute(update(CriticalAlert).where(CriticalAlert.id.in_([a.id for a in open_alerts])).values(
        acknowledged_at=func.now(), acknowledged_by_actor_type=caller.actor_type,
        acknowledged_by=actor_handle(caller), acknowledged_role=AcknowledgedRole.OPERATOR.value))
    await db.flush()
    from app.orders.states import Door
    actor = orders.OrderActor(caller.actor_type, actor_handle(caller), None,
                              Door.DASHBOARD if caller.user_id is not None else Door.API)
    await orders.record_event(db, order, kind=EventKind.CRITICAL_ACKNOWLEDGED, from_status=order.status,
                              to_status=order.status, actor=actor, send_id=order.current_send_id,
                              lab_id=order.lab_member_id, report_id=open_alerts[-1].report_id)
    await recompute(db, order)
    await db.flush()
    await record_for(db, caller, action="critical.acknowledged", subject_type="order", subject_id=order.id,
                     member_id=None, detail={"order_id": order.id, "alert_count": len(open_alerts),
                                             "role": AcknowledgedRole.OPERATOR.value, "reason": reason})
    at = (await db.execute(select(CriticalAlert.acknowledged_at).where(CriticalAlert.id == open_alerts[0].id))
          ).scalar_one()
    return len(open_alerts), at


# =========================================================================== acknowledging


async def acknowledge_role(db: AsyncSession, caller: Any, order: Order) -> str:
    """WHO may acknowledge this (visible) order's critical result, as what — or the refusal (403; 422 for a key that
    names no person). ONE rule for the acknowledge route and the order page's ``viewer_actions`` (plan WEB B7)."""
    from app.members.service import doctor_for_caller
    if caller.user_id is not None:
        own = await doctor_for_caller(db, caller)   # a DOCTOR session, or an admin linked to their own record (R3-3)
        if own is not None and own.id == order.doctor_id:
            return "DOCTOR"
        if caller.user_role == "CLINIC_ADMIN":
            return "CLINIC_ADMIN"
        if caller.user_role == "DOCTOR":
            raise ApiError(403, "NOT_THE_ORDERING_DOCTOR", "Only the ordering doctor or a clinic admin can "
                           "acknowledge this result", None)
        raise ApiError(403, "ROLE_NOT_ALLOWED", "Your role cannot acknowledge a critical result", None)
    if caller.actor_user_id is None:
        raise ApiError(422, "ACTOR_REQUIRED", "Send X-Actor-Id naming the person who acknowledged the result",
                       "X-Actor-Id")
    # Plan 05: the family app that placed an order with no doctor, naming its user.
    return "APP_USER" if order.family_account_ref is not None else "API_KEY"


async def may_acknowledge(db: AsyncSession, caller: Any, order: Order) -> bool:
    """Plan WEB B7: the order page offers "Acknowledge" only when the route would not refuse this caller."""
    try:
        await acknowledge_role(db, caller, order)
    except ApiError:
        return False
    return True


async def acknowledge(db: AsyncSession, caller: Any, order_id: uuid.UUID) -> tuple[int, datetime | None, str]:
    """Acknowledge every open alert of the order. Returns (how many, when, recorded as). Visibility first (404 like
    every order read), then the RIGHT to acknowledge (403), then locks in the global order. Round 2 (ruling D-7): an
    acknowledgement is also a review of the results (the "corrected" / "withdrawn" / "not performed" flags clear).
    Review round 1 (G-6): the FAMILY app's acknowledgement is "seen in the app" — recorded (who, when) on the open
    alerts, and it closes nothing: the lab reminder still goes and the operator still sees the order."""
    from app.results.service import mark_reviewed
    order = await orders.visible_order(db, caller, order_id)
    role = await acknowledge_role(db, caller, order)
    await orders.lock_parties(db, order)
    order = await orders.lock_order(db, order.id)
    from app.results.service import open_alert_conditions
    # Round 3 (data m-2): a withdrawn report's alert is closed — never acknowledged or counted.
    open_alerts = list((await db.execute(select(CriticalAlert).where(
        CriticalAlert.order_id == order.id, *open_alert_conditions()).with_for_update())).scalars())
    if not open_alerts:
        return 0, None, "ACKNOWLEDGED"
    if role == "APP_USER":
        unseen = [a.id for a in open_alerts if a.seen_in_app_at is None]
        if unseen:
            await db.execute(update(CriticalAlert).where(CriticalAlert.id.in_(unseen)).values(
                seen_in_app_at=func.now(), seen_in_app_by=actor_handle(caller)))
            await db.flush()
        # Review round 2 (security M-4): EVERY person's acknowledgement is audited (the declared actor) — the alert row
        # keeps the first; a second person's statement that they saw the result is never lost.
        await record_for(db, caller, action="critical.seen_in_app", subject_type="order", subject_id=order.id,
                         member_id=caller.member_id, detail={"order_id": order.id, "alert_count": len(open_alerts),
                                                             "first_seen": bool(unseen)})
        await mark_reviewed(db, order.id)      # D-7: the app's user reviewed the results; the alert stays open
        await recompute(db, order)
        await db.flush()
        seen = (await db.execute(select(func.min(CriticalAlert.seen_in_app_at)).where(
            CriticalAlert.id.in_([a.id for a in open_alerts])))).scalar_one()
        return 0, seen, "SEEN_IN_APP"
    await db.execute(update(CriticalAlert).where(CriticalAlert.id.in_([a.id for a in open_alerts])).values(
        acknowledged_at=func.now(), acknowledged_by_actor_type=caller.actor_type,
        acknowledged_by=actor_handle(caller), acknowledged_role=role))
    await db.flush()
    await orders.record_event(db, order, kind=EventKind.CRITICAL_ACKNOWLEDGED, from_status=order.status,
                              to_status=order.status, actor=orders.member_actor(caller), send_id=order.current_send_id,
                              lab_id=order.lab_member_id, report_id=open_alerts[-1].report_id)
    await mark_reviewed(db, order.id)          # recomputes: brings back a flag the alert was hiding (round 1, m-2)
    await recompute(db, order)
    await db.flush()
    await record_for(db, caller, action="critical.acknowledged", subject_type="order", subject_id=order.id,
                     member_id=caller.member_id,
                     detail={"order_id": order.id, "alert_count": len(open_alerts), "role": role})
    at = (await db.execute(select(CriticalAlert.acknowledged_at).where(CriticalAlert.id == open_alerts[0].id))
          ).scalar_one()
    return len(open_alerts), at, "ACKNOWLEDGED"


# =========================================================================== escalating (the timer sweep)


async def _admins(db: AsyncSession, clinic_id: uuid.UUID) -> list[tuple[uuid.UUID, str]]:
    """Every ACTIVE clinic admin (membership accepted, not revoked; person active): (user id, encrypted phone)."""
    from app.people.models import Membership, User, UserRole
    return [(r.id, r.phone_encrypted) for r in (await db.execute(
        select(User.id, User.phone_encrypted).join(Membership, Membership.user_id == User.id).where(
            Membership.member_id == clinic_id, Membership.role == UserRole.CLINIC_ADMIN,
            Membership.revoked_at.is_(None), Membership.activated_at.is_not(None), User.is_active.is_(True))
        .order_by(Membership.created_at))).all()]


async def admin_phones(db: AsyncSession, clinic_id: uuid.UUID, *, not_user: uuid.UUID | None = None,
                       not_phone: str | None = None) -> list[str]:
    """Phones of the active clinic admins except the ordering doctor (by person and by phone). A phone that cannot be
    decrypted is skipped (round 2, data N-12)."""
    phones: list[str] = []
    for user_id, encrypted in await _admins(db, clinic_id):
        try:
            phone = crypto.decrypt(encrypted)
        except Exception:
            continue
        if user_id != not_user and phone != not_phone and phone not in phones:
            phones.append(phone)
    return phones


def _clinic_contact_phone(member: Member | None) -> str | None:
    if member is None or not member.contact_phone_encrypted or member.contact_channel is None \
            or not member.contact_channel.is_phone:
        return None
    return crypto.decrypt(member.contact_phone_encrypted)


UNREACHED_RETRY_MINUTES = 60
#: Ruling D-1: the ordering doctor gets at most this many texts per alert (the first, then one reminder).
MAX_DOCTOR_TEXTS = 3


async def _contacted(db: AsyncSession, alert_ids: list[uuid.UUID]) -> list[tuple[ContactKind, uuid.UUID | None]]:
    return [(r.kind, r.user_id) for r in (await db.execute(select(
        CriticalAlertContact.kind, CriticalAlertContact.user_id).where(
        CriticalAlertContact.alert_id.in_(alert_ids), CriticalAlertContact.outcome == ContactOutcome.QUEUED))).all()]


async def _text(db: AsyncSession, alerts: list[CriticalAlert], kind: ContactKind, user_id: uuid.UUID | None,
                send) -> bool:
    """Send one text and record it against every due alert; a failure is recorded, never raised (data N-12)."""
    try:
        async with db.begin_nested():
            await send()
        outcome = ContactOutcome.QUEUED
    except _Skip:
        raise
    except Exception as exc:  # one recipient's failure is recorded; ids and error class only
        logger.error("critical escalation text failed for alert %s: %s", alerts[-1].id, describe_exception(exc))
        outcome = ContactOutcome.FAILED
    db.add_all([CriticalAlertContact(alert_id=a.id, kind=kind, user_id=user_id, outcome=outcome) for a in alerts])
    await db.flush()
    return outcome == ContactOutcome.QUEUED


async def escalate(db: AsyncSession, order: Order) -> bool:
    """Called by the timer sweep with the order row locked (FOR UPDATE SKIP LOCKED). Only alerts still open (not
    withdrawn), not yet escalated and due (re-checked under the lock) are escalated, each once.

    Recipients (round 1 R4B-19, round 2 D-1): every active clinic admin except the ordering doctor and anyone already
    texted for this alert; with none, the clinic's contact phone (if it is not the doctor's own). Each text is recorded
    per recipient; one failure never undoes the others (data N-12). Reaching someone → escalated (done).
    Reaching nobody → NOT done: ``unreached_at`` stamped, one CRITICAL_UNREACHED event per alert (data N-8), the
    ordering doctor reminded once (at most ``MAX_DOCTOR_TEXTS`` per alert) and the lab texted once ("phone the
    clinic"), the operator's list shows it; retried hourly for NEWLY reachable admins only — nobody is texted twice."""
    due = list((await db.execute(select(CriticalAlert).where(
        CriticalAlert.order_id == order.id, *_due_conditions()).with_for_update())).scalars())
    if not due:
        return False
    if order.doctor_id is None:
        return await _escalate_no_doctor(db, order, due)
    ids = [a.id for a in due]
    done = await _contacted(db, ids)
    texted_users = {u for _k, u in done if u is not None}
    doctor = await db.get(Doctor, order.doctor_id) if order.doctor_id else None
    doctor_phone = await _phone_of_user(db, doctor.user_id if doctor else None)
    clinic = await db.get(Member, order.clinic_member_id) if order.clinic_member_id else None
    lab = await db.get(Member, order.lab_member_id) if order.lab_member_id else None
    lab_text = templates.lab_name(lab.legal_name if lab else None)
    minutes = int(get_settings().CRITICAL_ESCALATE_AFTER_MINUTES)
    at_once = any(a.escalate_due_at <= a.raised_at for a in due)    # due at once: nothing reached the doctor
    reached, admins_texted, contact_texted = 0, 0, False

    def escalation_text(phone: str):
        async def send():
            await queue_message(db, template=MessageTemplate.CRITICAL_RESULT_ESCALATION, channel=Channel.SMS,
                                destination=phone, body=templates.critical_escalation(
                                    lab_text, minutes, dashboard_url(order), at_once=at_once))
        return send

    if clinic is not None:
        seen: set[str] = set()
        for user_id, encrypted in await _admins(db, clinic.id):
            if user_id in texted_users or (doctor is not None and user_id == doctor.user_id):
                continue

            async def admin_send(encrypted=encrypted, user_id=user_id):
                phone = crypto.decrypt(encrypted)
                if phone == doctor_phone or phone in seen:
                    raise _Skip
                seen.add(phone)
                await escalation_text(phone)()
            try:
                ok = await _text(db, due, ContactKind.ADMIN, user_id, admin_send)
            except _Skip:
                continue
            if ok:
                reached += 1
                admins_texted += 1
        if not reached and not any(k == ContactKind.CLINIC_CONTACT for k, _u in done):
            contact = _clinic_contact_phone(clinic)
            if contact is not None and contact != doctor_phone and await _text(
                    db, due, ContactKind.CLINIC_CONTACT, None, escalation_text(contact)):
                reached, contact_texted = 1, True
    if reached:
        await db.execute(update(CriticalAlert).where(CriticalAlert.id.in_(ids)).values(
            escalated_at=func.now(), admins_texted=admins_texted, clinic_contact_texted=contact_texted,
            escalated_to=reached))
        await recompute(db, order)
        await db.flush()
        await orders.record_event(db, order, kind=EventKind.CRITICAL_ESCALATED, from_status=order.status,
                                  to_status=order.status, actor=orders.SYSTEM_ACTOR, send_id=order.current_send_id,
                                  lab_id=order.lab_member_id, report_id=due[-1].report_id)
        return True
    # ---- nobody besides the ordering doctor (ruling D-1) — bounded PER ALERT (round 3, data m-1)
    lab_phone = _clinic_contact_phone(lab)
    for alert in due:
        kinds = [k for k, _u in await _contacted(db, [alert.id])]
        doctor_texts = kinds.count(ContactKind.DOCTOR) + kinds.count(ContactKind.DOCTOR_REMINDER)
        if doctor_phone is not None and ContactKind.DOCTOR_REMINDER not in kinds and doctor_texts < MAX_DOCTOR_TEXTS:
            async def remind():
                await queue_message(db, template=MessageTemplate.CRITICAL_RESULT_DOCTOR_REMINDER,
                                    channel=Channel.SMS, destination=doctor_phone,
                                    body=templates.critical_doctor_reminder(lab_text, _clinic_text(clinic),
                                                                            dashboard_url(order)))
            await _text(db, [alert], ContactKind.DOCTOR_REMINDER, doctor.user_id, remind)
        if lab_phone is not None and ContactKind.LAB not in kinds:
            async def tell_lab():
                await queue_message(db, template=MessageTemplate.CRITICAL_UNREACHED_LAB, channel=Channel.SMS,
                                    destination=lab_phone,
                                    body=templates.critical_unreached_lab(_clinic_text(clinic)))
            await _text(db, [alert], ContactKind.LAB, None, tell_lab)
    first_time = [a for a in due if a.unreached_at is None]
    await db.execute(update(CriticalAlert).where(CriticalAlert.id.in_(ids)).values(unreached_at=func.now()))
    await recompute(db, order)
    await db.flush()
    for alert in first_time:      # one event (and webhook) per alert, the first time it reached nobody (data N-8)
        await orders.record_event(db, order, kind=EventKind.CRITICAL_UNREACHED, from_status=order.status,
                                  to_status=order.status, actor=orders.SYSTEM_ACTOR, send_id=order.current_send_id,
                                  lab_id=order.lab_member_id, report_id=alert.report_id)
    return False


class _Skip(Exception):
    """An admin who turns out to be the doctor (same phone) or a phone already texted: not a recipient."""


async def recompute(db: AsyncSession, order: Order) -> None:
    from app.results.service import recompute_attention
    await recompute_attention(db, order)


def _due_conditions() -> list:
    """Open (unacknowledged, report not withdrawn), not escalated, due (database clock); an escalation that reached
    nobody is retried hourly; one whose own handling keeps failing waits TIMER_RETRY_AFTER_MINUTES after the last
    failure (its OWN counter, round 1 m-4)."""
    from sqlalchemy import or_

    from app.results.service import open_alert_conditions
    s = get_settings()
    return [*open_alert_conditions(), CriticalAlert.escalated_at.is_(None),
            CriticalAlert.escalate_due_at <= func.now(),
            or_(CriticalAlert.unreached_at.is_(None),
                CriticalAlert.unreached_at <= func.now() - func.make_interval(0, 0, 0, 0, 0, UNREACHED_RETRY_MINUTES)),
            or_(CriticalAlert.escalation_failures < s.TIMER_MAX_FAILURES,
                CriticalAlert.escalation_failed_at <= func.now() - func.make_interval(
                    0, 0, 0, 0, 0, 0, s.TIMER_RETRY_AFTER_MINUTES * 60))]


def due_clause():
    """For the sweep: orders with an alert that is open, not escalated and due (database clock)."""
    from sqlalchemy import exists
    return exists(select(CriticalAlert.id).where(CriticalAlert.order_id == Order.id, *_due_conditions()))


async def count_failure(db: AsyncSession, order_id: uuid.UUID) -> None:
    """The escalation's OWN failure counter (round 1, data m-4) — only the alerts that were DUE (round 2, N-12)."""
    await db.execute(update(CriticalAlert).where(CriticalAlert.order_id == order_id, *_due_conditions())
                     .values(escalation_failures=CriticalAlert.escalation_failures + 1,
                             escalation_failed_at=func.now()))


async def needing_operator(db: AsyncSession) -> tuple[list, list]:
    """(unreached, failing) order ids — open alerts whose escalation reached nobody / keeps failing. Ids only. This is
    the operator's review flag (CLI ``critical-alert-status`` and ``GET /api/v1/admin/critical-alerts``)."""
    from app.results.service import open_alert_conditions
    unreached = list((await db.execute(select(CriticalAlert.order_id).where(
        *open_alert_conditions(), CriticalAlert.escalated_at.is_(None),
        CriticalAlert.unreached_at.is_not(None)).distinct())).scalars())
    failing = list((await db.execute(select(CriticalAlert.order_id).where(
        *open_alert_conditions(), CriticalAlert.escalated_at.is_(None),
        CriticalAlert.escalation_failures >= get_settings().TIMER_MAX_FAILURES).distinct())).scalars())
    return unreached, failing


async def operator_list(db: AsyncSession) -> list[dict]:
    """For ``GET /api/v1/admin/critical-alerts``: order id, reason (UNREACHED / FAILING), since when, and the alert's
    KIND (review round 2, H-9: NO_DOCTOR alerts are the operator's to close; DOCTOR_ORDER ones the clinic's). Ids and
    times only — no patient, test or value (the operator does not read orders). Review round 1 (G-6, data M-5): "since"
    is the alert's RAISE time — hourly retries never move it, so a week-old alert never looks minutes old."""
    from app.results.service import open_alert_conditions
    rows = (await db.execute(select(CriticalAlert.order_id, CriticalAlert.unreached_at, CriticalAlert.escalation_failures,
                                    CriticalAlert.raised_at, CriticalAlert.kind).where(
        *open_alert_conditions(), CriticalAlert.escalated_at.is_(None),
        (CriticalAlert.unreached_at.is_not(None))
        | (CriticalAlert.escalation_failures >= get_settings().TIMER_MAX_FAILURES))
        .order_by(CriticalAlert.raised_at))).all()
    out: dict = {}
    for order_id, unreached_at, _failures, raised_at, kind in rows:
        reason = "UNREACHED" if unreached_at is not None else "FAILING"
        out.setdefault(order_id, {"order_id": order_id, "reason": reason, "since": raised_at, "kind": kind.value})
    return list(out.values())


def open_clause():
    """Orders with an open critical alert (lists, filters)."""
    from sqlalchemy import exists

    from app.results.service import open_alert_conditions
    return exists(select(CriticalAlert.id).where(CriticalAlert.order_id == Order.id, *open_alert_conditions()))
