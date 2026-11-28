"""Signed webhooks for order events (design §10): who receives what, the per-member secret, and the signature.

★ RECIPIENTS of one order event: the sender (the clinic's key/EHR, or the app), the clinic the order is from (if it is
  not the sender), and the lab the event concerns (a lab hears only about its own sends: arrival, cancellation, the
  order leaving it, and the work it did). A member receives nothing unless it has an APPROVED ``webhook_url`` (never the
  pending one) and an active secret.
★ PAYLOAD: ids, statuses, reason codes and times — no names, phones, tests or notes. Receivers fetch details with their
  key. Schema: ``app/payloads.py`` "webhook.order" (the allow-list for everything that leaves the network).
★ SIGNATURE: ``X-Network-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>." + raw body)>``. Receivers check
  it, refuse a ``t`` older than 5 minutes (replay window), and de-duplicate on ``X-Network-Event-Id`` (delivery is
  at-least-once; a retry carries the same id). ``seq`` orders one order's events (deliveries may arrive out of order).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import actor_handle, record_for
from app.members.models import Member
from app.orders.states import EventKind
from app.payloads import validate_event_payload
from app.security import contacts, crypto
from app.webhooks.models import WebhookDelivery, WebhookSecret

SECRET_PREFIX = "whsec_"
SIGNATURE_HEADER = "X-Network-Signature"
EVENT_ID_HEADER = "X-Network-Event-Id"
EVENT_TYPE_HEADER = "X-Network-Event-Type"

EVENT_TYPES = {
    EventKind.STATUS_CHANGED: "order.status_changed",
    EventKind.REMINDER_SENT: "order.reminder_sent",
    EventKind.NOT_ACCEPTED_ALERT: "order.not_accepted_alert",
    EventKind.CODE_ISSUED: "order.code_issued",
    EventKind.STALL_ALERT: "order.stall_alert",
    # ---- plan 04B (ruling R4B-14)
    EventKind.REPORT_ADDED: "order.report_added",
    EventKind.REPORT_CORRECTED: "order.report_corrected",
    EventKind.CRITICAL_RESULT: "order.critical_result",
    EventKind.CRITICAL_ACKNOWLEDGED: "order.critical_acknowledged",
    EventKind.CRITICAL_ESCALATED: "order.critical_escalated",
    EventKind.RECOLLECTION_REQUESTED: "order.recollection_requested",
    EventKind.TEST_NOT_PERFORMED: "order.test_not_performed",
    EventKind.CRITICAL_UNREACHED: "order.critical_unreached",
    EventKind.REPORT_WITHDRAWN: "order.report_withdrawn",
    EventKind.NOT_PERFORMED_CLEARED: "order.test_not_performed_cleared",
    EventKind.SAMPLE_RECOLLECTED: "order.sample_recollected",
    # ---- plan 05 review round 1 (data M-1): the reminder was HELD by the per-phone ceiling (no text went)
    EventKind.REMINDER_HELD: "order.reminder_held",
    # ---- review round 3 (J-1): the app's cancel at its text budget went through without the "cancelled" text
    EventKind.TEXT_SUPPRESSED: "order.text_suppressed",
}


async def active_secret(db: AsyncSession, member_id: uuid.UUID) -> WebhookSecret | None:
    return (await db.execute(select(WebhookSecret).where(WebhookSecret.member_id == member_id,
                                                         WebhookSecret.revoked_at.is_(None)))).scalar_one_or_none()


async def new_secret(db: AsyncSession, caller: Any) -> tuple[WebhookSecret, str]:
    """A new signing secret for the caller's member; the previous one stops at once. The raw value is returned ONCE."""
    member = (await db.execute(select(Member).where(Member.id == caller.member_id).with_for_update())).scalar_one()
    from sqlalchemy import func
    await db.execute(update(WebhookSecret).where(WebhookSecret.member_id == member.id,
                                                 WebhookSecret.revoked_at.is_(None)).values(revoked_at=func.now()))
    raw = SECRET_PREFIX + secrets.token_urlsafe(32)
    hf, ef = contacts.current_fingerprints()
    row = WebhookSecret(member_id=member.id, secret_encrypted=crypto.encrypt(raw), hmac_key_fp=hf, enc_key_fp=ef,
                        created_by_actor_type=caller.actor_type, created_by=actor_handle(caller))
    db.add(row)
    await db.flush()
    await db.refresh(row, attribute_names=["created_at"])
    await record_for(db, caller, action="webhook_secret.created", subject_type="member", subject_id=member.id,
                     member_id=member.id, detail={"secret_id": row.id})
    return row, raw


_NULLABLE = ("previous_status", "reason", "lab_id", "clinic_id", "doctor_id", "report_id", "report_version",
             "report_final", "report_critical", "corrects_report_id", "tests_reported", "tests_total")


async def may_receive(db: AsyncSession, member: Member, clinic_id: uuid.UUID | None) -> bool:
    """An APP hears about a clinic's order only while that clinic authorises it (security review, plan 04A); checked
    when the delivery is queued AND again just before it is sent."""
    from app.members.authorisations import active_authorisation
    from app.members.models import MemberKind
    if member.kind != MemberKind.APP or clinic_id is None:
        return True
    return await active_authorisation(db, clinic_id, member.id) is not None


async def report_facts(db: AsyncSession, order, report_id: uuid.UUID | None) -> dict:
    """Plan 04B: what a result webhook says about its report — ids, the version, flags and COUNTS only."""
    if report_id is None:
        return {}
    from sqlalchemy import func

    from app.orders.models import OrderItem
    from app.results.models import OrderReport, OrderReportTest
    report = await db.get(OrderReport, report_id)
    reported = (await db.execute(select(func.count()).select_from(OrderReportTest).where(
        OrderReportTest.order_id == order.id, OrderReportTest.current.is_(True)))).scalar_one()
    total = (await db.execute(select(func.count()).select_from(OrderItem).where(OrderItem.order_id == order.id))
             ).scalar_one()
    return {"report_id": report.id, "report_version": report.version, "report_final": report.completes_order,
            "report_critical": report.critical, "corrects_report_id": report.corrects_report_id,
            "tests_reported": reported, "tests_total": total}


def payload_for(order, event, facts: dict | None = None) -> dict:
    """Validated against the allow-list; absent values are sent as explicit nulls (a stable shape for receivers)."""
    return {name: None for name in _NULLABLE} | validate_event_payload("webhook.order", {**(facts or {}),
        "id": event.id, "type": EVENT_TYPES[event.kind], "order_kind": order.order_kind.value, "order_id": order.id,
        "seq": event.seq, "clinical_details_present": any(
            v is not None for v in (order.fasting, order.pregnancy, order.lmp_date)),
        "status": event.to_status.value, "previous_status": event.from_status.value if event.from_status else None,
        "reason": event.reason.value if event.reason else None, "lab_id": event.lab_member_id,
        "clinic_id": order.clinic_member_id, "doctor_id": order.doctor_id, "occurred_at": event.created_at})


async def enqueue_order_event(db: AsyncSession, order, event) -> int:
    """One delivery row per receiving member, in the order's transaction. Returns how many."""
    await db.refresh(event, attribute_names=["created_at"])  # the database stamped it
    recipients = [order.sender_member_id, order.clinic_member_id, event.lab_member_id]
    seen: set = set()
    queued = 0
    payload = None
    for member_id in recipients:
        if member_id is None or member_id in seen:
            continue
        seen.add(member_id)
        member = await db.get(Member, member_id)
        if member is None or not member.webhook_url or await active_secret(db, member_id) is None:
            continue
        if not await may_receive(db, member, order.clinic_member_id):
            continue
        payload = payload or payload_for(order, event, await report_facts(db, order, event.report_id))
        await db.execute(insert(WebhookDelivery).values(
            member_id=member_id, event_id=event.id, order_id=order.id, event_type=payload["type"], seq=event.seq,
            payload=payload).on_conflict_do_nothing(constraint="uq_webhook_deliveries_member_event"))
        queued += 1
    return queued


def body_bytes(payload: dict) -> bytes:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")


def sign(secret: str, raw: bytes, timestamp: int | None = None) -> str:
    t = int(time.time()) if timestamp is None else timestamp
    digest = hmac.new(secret.encode("utf-8"), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()
    return f"t={t},v1={digest}"


# =========================================================================== replay (plan 07, P7-25)

#: At most this many delivery ids in one replay audit row (and one bulk replay).
REPLAY_BATCH = 200


def _not_found():
    from app.errors import ApiError
    return ApiError(404, "DELIVERY_NOT_FOUND", "No delivery with this id in your log", "delivery_id")


async def replay(db: AsyncSession, caller, *, delivery_id: uuid.UUID | None = None, limit: int = REPLAY_BATCH
                 ) -> list[uuid.UUID]:
    """Re-queue the caller's OWN permanently FAILED deliveries (one, or up to ``limit``), each at most
    WEBHOOK_MAX_REPLAYS times: PENDING again, a fresh attempt budget, due now. At delivery the dispatcher checks the
    member's authorisation (``may_receive``) and URL again. A stale attempt cannot record over it (FAILED rows hold no
    lease, and the outcome is fenced on ``attempts``). Audited, ids only."""
    from sqlalchemy import func

    from app.audit.service import record_for
    from app.config import get_settings
    from app.errors import ApiError
    from app.webhooks.models import DeliveryStatus, WebhookDelivery
    most = get_settings().WEBHOOK_MAX_REPLAYS
    if delivery_id is not None:
        row = (await db.execute(select(WebhookDelivery).where(WebhookDelivery.id == delivery_id,
                                                              WebhookDelivery.member_id == caller.member_id)
                                .with_for_update())).scalar_one_or_none()
        if row is None:
            raise _not_found()
        if row.status != DeliveryStatus.FAILED:
            raise ApiError(409, "NOT_FAILED", "Only a FAILED delivery can be replayed", "delivery_id")
        if row.replay_count >= most:
            # Review round 1 (spec M-6): no operator replay exists, so the message says what the member CAN do.
            raise ApiError(409, "REPLAY_LIMIT", "This delivery was replayed as often as allowed; read the order's "
                           "current state through the API (GET /api/v1/orders/{id})", "delivery_id")
        ids = [row.id]
    else:
        ids = list((await db.execute(select(WebhookDelivery.id).where(
            WebhookDelivery.member_id == caller.member_id, WebhookDelivery.status == DeliveryStatus.FAILED,
            WebhookDelivery.replay_count < most).order_by(WebhookDelivery.created_at)
            .limit(min(limit, REPLAY_BATCH)).with_for_update(skip_locked=True))).scalars())
    if not ids:
        return []
    await db.execute(update(WebhookDelivery).where(WebhookDelivery.id.in_(ids)).values(
        status=DeliveryStatus.PENDING, attempts=0, available_at=func.now(), last_error=None, last_status_code=None,
        leased_until=None, replay_count=WebhookDelivery.replay_count + 1).execution_options(synchronize_session=False))
    await record_for(db, caller, action="webhook.delivery_replayed", subject_type="member",
                     subject_id=caller.member_id, member_id=caller.member_id,
                     detail={"count": len(ids), "delivery_ids": ids})
    return ids
