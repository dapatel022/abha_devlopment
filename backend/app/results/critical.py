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
★ FAMILY ORDERS (no doctor; plan 05 enables them): the patient gets the lab's plain message with the lab's phone, and
  the family app the webhook. No alert row: there is no clinic to escalate to.
★ NEVER LIMITED BY A PLAN (design §9.2): nothing on this path reads a lab's plan (plan 07 must keep it so).
★ Texts never carry the patient's name, a test, a value or a flag (R4B-9).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import actor_handle, record_for
from app.config import get_settings
from app.errors import ApiError
from app.members.models import Channel, Doctor, Member
from app.messaging import templates
from app.messaging.models import MessageTemplate
from app.messaging.service import queue_message
from app.orders import service as orders
from app.orders.models import Order
from app.orders.states import Attention, EventKind
from app.results.models import CriticalAlert, OrderReport
from app.security import crypto


def dashboard_url(order: Order) -> str:
    """Where the doctor or admin acts. The order id is not a secret (the page needs a sign-in)."""
    return f"{get_settings().PUBLIC_WEB_BASE_URL}/orders/{order.id}"


def _clinic_text(clinic: Member | None) -> str:
    return templates._safe(clinic.legal_name if clinic else None) or "your clinic"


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


async def raise_alert(db: AsyncSession, order: Order, report: OrderReport, *, lab: Member,
                      actor: orders.OrderActor) -> CriticalAlert | None:
    """In the report's transaction (the order row is locked)."""
    await orders.record_event(db, order, kind=EventKind.CRITICAL_RESULT, from_status=order.status,
                              to_status=order.status, actor=actor, send_id=order.current_send_id, lab_id=lab.id,
                              report_id=report.id)
    lab_text = templates.lab_name(lab.legal_name)
    if order.doctor_id is None:
        await notify_family(db, order, lab)
        return None
    doctor = await db.get(Doctor, order.doctor_id)
    phone = await _phone_of_user(db, doctor.user_id if doctor and doctor.is_active else None)
    if phone is not None:
        clinic = await db.get(Member, order.clinic_member_id) if order.clinic_member_id else None
        await queue_message(db, template=MessageTemplate.CRITICAL_RESULT_DOCTOR, channel=Channel.SMS,
                            destination=phone, body=templates.critical_doctor(lab_text, _clinic_text(clinic),
                                                                              dashboard_url(order)))
    reachable = phone is not None or await _webhook_capable(db, order.sender_member_id, order.clinic_member_id) or (
        order.clinic_member_id not in (None, order.sender_member_id)
        and await _webhook_capable(db, order.clinic_member_id, order.clinic_member_id))
    minutes = get_settings().CRITICAL_ESCALATE_AFTER_MINUTES if reachable else 0
    alert = CriticalAlert(order_id=order.id, report_id=report.id, doctor_id=order.doctor_id,
                          escalate_due_at=func.now() + func.make_interval(0, 0, 0, 0, 0, 0, minutes * 60),
                          doctor_texted=phone is not None)
    db.add(alert)
    order.attention = Attention.CRITICAL_RESULT
    await db.flush()
    return alert


async def notify_family(db: AsyncSession, order: Order, lab: Member) -> None:
    """The plan 05 hook: design §4.2a's plain message to the order's phone (the family app hears it by webhook)."""
    lab_phone = None
    if lab.contact_phone_encrypted and lab.contact_channel is not None and lab.contact_channel.is_phone:
        lab_phone = crypto.decrypt(lab.contact_phone_encrypted)
    await queue_message(db, template=MessageTemplate.CRITICAL_RESULT_PATIENT, channel=Channel.SMS,
                        destination=crypto.decrypt(order.phone_encrypted),
                        body=templates.critical_patient(templates.lab_name(lab.legal_name), lab_phone))


# =========================================================================== acknowledging


async def acknowledge(db: AsyncSession, caller: Any, order_id: uuid.UUID) -> tuple[int, datetime | None]:
    """Acknowledge every open alert of the order. Returns (how many, when). Visibility first (404 like every order
    read), then the RIGHT to acknowledge (403), then locks in the global order."""
    from app.members.service import doctor_for_caller
    order = await orders.visible_order(db, caller, order_id)
    if caller.user_id is not None:
        own = await doctor_for_caller(db, caller)   # a DOCTOR session, or an admin linked to their own record (R3-3)
        if own is not None and own.id == order.doctor_id:
            role = "DOCTOR"
        elif caller.user_role == "CLINIC_ADMIN":
            role = "CLINIC_ADMIN"
        elif caller.user_role == "DOCTOR":
            raise ApiError(403, "NOT_THE_ORDERING_DOCTOR", "Only the ordering doctor or a clinic admin can "
                           "acknowledge this result", None)
        else:
            raise ApiError(403, "ROLE_NOT_ALLOWED", "Your role cannot acknowledge a critical result", None)
    else:
        if caller.actor_user_id is None:
            raise ApiError(422, "ACTOR_REQUIRED", "Send X-Actor-Id naming the person who acknowledged the result",
                           "X-Actor-Id")
        role = "API_KEY"
    await orders.lock_parties(db, order)
    order = await orders.lock_order(db, order.id)
    open_alerts = list((await db.execute(select(CriticalAlert).where(
        CriticalAlert.order_id == order.id, CriticalAlert.acknowledged_at.is_(None)).with_for_update())).scalars())
    if not open_alerts:
        return 0, None
    await db.execute(update(CriticalAlert).where(CriticalAlert.id.in_([a.id for a in open_alerts])).values(
        acknowledged_at=func.now(), acknowledged_by_actor_type=caller.actor_type,
        acknowledged_by=actor_handle(caller), acknowledged_role=role))
    await db.flush()
    await recompute(db, order)     # round 1 (data m-2): brings back a flag the alert was hiding, never wipes one
    await db.flush()
    await orders.record_event(db, order, kind=EventKind.CRITICAL_ACKNOWLEDGED, from_status=order.status,
                              to_status=order.status, actor=orders.member_actor(caller), send_id=order.current_send_id,
                              lab_id=order.lab_member_id, report_id=open_alerts[-1].report_id)
    await record_for(db, caller, action="critical.acknowledged", subject_type="order", subject_id=order.id,
                     member_id=caller.member_id,
                     detail={"order_id": order.id, "alert_count": len(open_alerts), "role": role})
    at = (await db.execute(select(CriticalAlert.acknowledged_at).where(CriticalAlert.id == open_alerts[0].id))
          ).scalar_one()
    return len(open_alerts), at


# =========================================================================== escalating (the timer sweep)


async def admin_phones(db: AsyncSession, clinic_id: uuid.UUID, *, not_user: uuid.UUID | None = None,
                       not_phone: str | None = None) -> list[str]:
    """Every ACTIVE clinic admin with a phone (memberships accepted, not revoked; person active) — except the ordering
    doctor (by person, and by phone: one person can hold two records)."""
    from app.people.models import Membership, User, UserRole
    rows = (await db.execute(select(User.id, User.phone_encrypted).join(Membership, Membership.user_id == User.id)
                             .where(Membership.member_id == clinic_id, Membership.role == UserRole.CLINIC_ADMIN,
                                    Membership.revoked_at.is_(None), Membership.activated_at.is_not(None),
                                    User.is_active.is_(True))
                             .order_by(Membership.created_at))).all()
    phones: list[str] = []
    for user_id, encrypted in rows:
        phone = crypto.decrypt(encrypted)
        if user_id != not_user and phone != not_phone and phone not in phones:
            phones.append(phone)
    return phones


def _clinic_contact_phone(clinic: Member | None) -> str | None:
    if clinic is None or not clinic.contact_phone_encrypted or clinic.contact_channel is None \
            or not clinic.contact_channel.is_phone:
        return None
    return crypto.decrypt(clinic.contact_phone_encrypted)


UNREACHED_RETRY_MINUTES = 60


async def escalate(db: AsyncSession, order: Order) -> bool:
    """Called by the timer sweep with the order row locked (FOR UPDATE SKIP LOCKED). Idempotent: only alerts still
    open, not yet escalated and due (re-checked under the lock) are escalated, each once. Returns False when nobody
    could be reached (not done; recorded once, retried hourly)."""
    due = list((await db.execute(select(CriticalAlert).where(
        CriticalAlert.order_id == order.id, *_due_conditions()).with_for_update())).scalars())
    if not due:
        return False
    doctor = await db.get(Doctor, order.doctor_id) if order.doctor_id else None
    doctor_phone = await _phone_of_user(db, doctor.user_id if doctor else None)
    clinic = await db.get(Member, order.clinic_member_id) if order.clinic_member_id else None
    phones = await admin_phones(db, clinic.id, not_user=doctor.user_id if doctor else None,
                                not_phone=doctor_phone) if clinic else []
    contact_used = False
    if not phones:
        contact = _clinic_contact_phone(clinic)
        if contact is not None and contact != doctor_phone:
            phones, contact_used = [contact], True
    ids = [a.id for a in due]
    if not phones:
        first_time = all(a.unreached_at is None for a in due)
        await db.execute(update(CriticalAlert).where(CriticalAlert.id.in_(ids)).values(unreached_at=func.now()))
        await recompute(db, order)
        await db.flush()
        if first_time:
            await orders.record_event(db, order, kind=EventKind.CRITICAL_UNREACHED, from_status=order.status,
                                      to_status=order.status, actor=orders.SYSTEM_ACTOR,
                                      send_id=order.current_send_id, lab_id=order.lab_member_id,
                                      report_id=due[-1].report_id)
        return False
    lab = await db.get(Member, order.lab_member_id) if order.lab_member_id else None
    minutes = int(get_settings().CRITICAL_ESCALATE_AFTER_MINUTES)
    at_once = any(a.escalate_due_at <= a.raised_at for a in due)    # due at once: nothing reached the doctor
    for phone in phones:
        await queue_message(db, template=MessageTemplate.CRITICAL_RESULT_ESCALATION, channel=Channel.SMS,
                            destination=phone, body=templates.critical_escalation(
                                templates.lab_name(lab.legal_name if lab else None), minutes, dashboard_url(order),
                                at_once=at_once))
    await db.execute(update(CriticalAlert).where(CriticalAlert.id.in_(ids)).values(
        escalated_at=func.now(), admins_texted=0 if contact_used else len(phones),
        clinic_contact_texted=contact_used, escalated_to=len(phones)))
    await recompute(db, order)
    await db.flush()
    await orders.record_event(db, order, kind=EventKind.CRITICAL_ESCALATED, from_status=order.status,
                              to_status=order.status, actor=orders.SYSTEM_ACTOR, send_id=order.current_send_id,
                              lab_id=order.lab_member_id, report_id=due[-1].report_id)
    return True


async def recompute(db: AsyncSession, order: Order) -> None:
    from app.results.service import recompute_attention
    await recompute_attention(db, order)


def _due_conditions() -> list:
    """Open, not escalated, due (database clock); an escalation that reached nobody is retried hourly; one whose own
    handling keeps failing waits TIMER_RETRY_AFTER_MINUTES after the last failure (its OWN counter, round 1 m-4)."""
    from sqlalchemy import or_
    s = get_settings()
    return [CriticalAlert.acknowledged_at.is_(None), CriticalAlert.escalated_at.is_(None),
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
    """The escalation's OWN failure counter (round 1, data m-4): never mixed with the order's other timers."""
    await db.execute(update(CriticalAlert).where(
        CriticalAlert.order_id == order_id, CriticalAlert.acknowledged_at.is_(None),
        CriticalAlert.escalated_at.is_(None)).values(escalation_failures=CriticalAlert.escalation_failures + 1,
                                                     escalation_failed_at=func.now()))


async def needing_operator(db: AsyncSession) -> tuple[list, list]:
    """(unreached, failing) order ids — open alerts whose escalation reached nobody / keeps failing. Ids only."""
    unreached = list((await db.execute(select(CriticalAlert.order_id).where(
        CriticalAlert.acknowledged_at.is_(None), CriticalAlert.escalated_at.is_(None),
        CriticalAlert.unreached_at.is_not(None)).distinct())).scalars())
    failing = list((await db.execute(select(CriticalAlert.order_id).where(
        CriticalAlert.acknowledged_at.is_(None), CriticalAlert.escalated_at.is_(None),
        CriticalAlert.escalation_failures >= get_settings().TIMER_MAX_FAILURES).distinct())).scalars())
    return unreached, failing


def open_clause():
    """Orders with an unacknowledged critical alert (lists, filters)."""
    from sqlalchemy import exists
    return exists(select(CriticalAlert.id).where(CriticalAlert.order_id == Order.id,
                                                 CriticalAlert.acknowledged_at.is_(None)))
