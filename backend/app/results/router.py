"""Result routes for senders: clinics (doctor, staff, admin sessions; the clinic's key) and authorised EHR/EMR apps.
Visibility is plan 04A's (``orders.service.visible_order``): a doctor sees orders in their name (or all, with the
clinic's setting), staff and admins the clinic's, an app the orders it placed while the clinic authorises it."""

from __future__ import annotations

import uuid

from fastapi import APIRouter

from app.auth.deps import MemberCaller, OperatorCaller, write_roles
from app.db import DbSession
from app.orders import service as orders
from app.results import critical, service
from app.results.schemas import Acknowledged, DownloadLink, ResultsOut

router = APIRouter(prefix="/api/v1", tags=["results"])


@router.get("/orders/{order_id}/results", response_model=ResultsOut)
async def order_results(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    """Every report of the order (current and superseded, with the correction reason), its values, the critical
    alerts. Audited (``order.results_viewed``)."""
    order = await orders.visible_order(db, caller, order_id)
    await service.record_results_view(db, caller, order)
    return await service.results_out(db, order)


@router.post("/orders/{order_id}/results/{report_id}/download-link", response_model=DownloadLink)
@write_roles("DOCTOR", "CLINIC_STAFF")
async def download_link(order_id: uuid.UUID, report_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    """A short-lived link to the report's PDF (``REPORT_LINK_TTL_SECONDS``), issued after the same visibility check as
    reading the order, and audited. Superseded reports stay downloadable (history)."""
    order = await orders.visible_order(db, caller, order_id)
    report = await service.report_of(db, order.id, report_id, hide_withdrawn=True)   # ruling E-2
    url, expires = await service.issue_download_link(db, order, report, service.member_issuer(caller))
    return DownloadLink(url=url, expires_at=expires)


@router.post("/orders/{order_id}/critical-alerts/acknowledge", response_model=Acknowledged)
@write_roles("DOCTOR")
async def acknowledge_critical(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    """The ordering doctor, a clinic admin, or the clinic's software naming the person (``X-Actor-Id``) acknowledges
    the order's critical result(s). Stops the escalation; the lab sees it. A suspended clinic still can (R-01)."""
    count, at = await critical.acknowledge(db, caller, order_id)
    return Acknowledged(acknowledged=count, at=at)


@router.get("/admin/critical-alerts", include_in_schema=False)
async def critical_alerts_needing_the_operator(caller: OperatorCaller, db: DbSession):
    """Round 2 (ruling D-1): the operator's review flag — open critical results whose escalation reached nobody
    (``UNREACHED``) or keeps failing (``FAILING``). Order ids and times only; the operator phones the clinic or the
    lab, and never reads the order."""
    return {"items": await critical.operator_list(db)}


@router.post("/orders/{order_id}/results/mark-reviewed")
@write_roles("DOCTOR", "CLINIC_STAFF")
async def mark_results_reviewed(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    """Ruling E-7 (round 3): a PERSON reviewed the results — "corrected", "withdrawn", "late result" and "not
    performed" flags clear. A dashboard read does this by itself; an EHR (or the clinic's key) calls this route naming
    the person (``X-Actor-Id``). Automatic API reads never clear flags. Audited."""
    from app.audit.service import record_for
    from app.errors import ApiError
    order = await orders.visible_order(db, caller, order_id)
    if caller.user_id is None and caller.actor_user_id is None:
        raise ApiError(422, "ACTOR_REQUIRED", "Send X-Actor-Id naming the person who reviewed the results",
                       "X-Actor-Id")
    await service.mark_reviewed(db, order.id)
    await record_for(db, caller, action="order.results_reviewed", subject_type="order", subject_id=order.id,
                     member_id=caller.member_id, detail={"order_id": order.id})
    return {"order_id": order.id, "reviewed": True}
