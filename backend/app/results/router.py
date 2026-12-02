"""Result routes for senders: clinics (doctor, staff, admin sessions; the clinic's key) and authorised EHR/EMR apps.
Visibility is plan 04A's (``orders.service.visible_order``): a doctor sees orders in their name (or all, with the
clinic's setting), staff and admins the clinic's, an app the orders it placed while the clinic authorises it."""

from __future__ import annotations

import uuid

from fastapi import APIRouter

from app.auth.deps import MemberCaller, OperatorCaller, write_roles
from app.db import DbSession
from app.errors import ApiError
from app.orders import service as orders
from app.results import critical, service
from app.results.schemas import (
    AbhaIn,
    AbhaOut,
    Acknowledged,
    DownloadLink,
    OperatorContactIn,
    PatientResultsOut,
    ResultsOut,
)

router = APIRouter(prefix="/api/v1", tags=["results"])


@router.get("/orders/{order_id}/results", response_model=ResultsOut)
async def order_results(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    """Every report of the order (current and superseded, with the correction reason), its values, the critical
    alerts. Audited (``order.results_viewed``). A family app reads the PATIENT's view instead (plan 05, P5-12):
    403 ``FAMILY_APP_PATIENT_VIEW`` — use ``/orders/{order_id}/patient-results``."""
    order = await orders.visible_order(db, caller, order_id)
    if order.family_account_ref is not None:
        raise ApiError(403, "FAMILY_APP_PATIENT_VIEW", "A family app reads the patient's view of the results: "
                       "GET /api/v1/orders/{order_id}/patient-results", None)
    await service.record_results_view(db, caller, order)
    return await service.results_out(db, order)


def _family_order_only(order) -> None:
    if order.family_account_ref is None:
        raise ApiError(403, "FAMILY_APPS_ONLY", "This view is for the family app that placed the order", None)


@router.get("/orders/{order_id}/patient-results", response_model=PatientResultsOut)
async def family_patient_results(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    """Plan 05 (P5-12): the family app's view of its order's results — exactly what the patient sees through the
    result link (ruling E-1): current reports only, fixed correction sentences, the plain critical notice; never the
    lab's comments or notes, superseded files or alert times. Audited (``order.results_viewed``)."""
    order = await orders.visible_order(db, caller, order_id)
    _family_order_only(order)
    await service.record_results_view(db, caller, order)
    return await service.patient_results_out(db, order)


@router.get("/orders/{order_id}/abha", response_model=AbhaOut)
async def family_abha_question(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    """Plan 05 (P5-16): the ABHA question for a family order ("Add the results of this order to your ABHA record?"),
    with the order's consent basis. Plan 06 review round 3 (S-2, spec M-8): a clinic or its EHR reads its order's ABHA
    STATUS here — the masked identifiers, ``abha_binding`` (NOT_CONFIRMED / CONFIRMED / LINKED) and
    ``patient_answered`` — never the patient's answer (``decision`` is always null for them)."""
    from app.results import abha
    order = await orders.visible_order(db, caller, order_id)
    return await abha.view(db, order, for_patient=False)


@router.post("/orders/{order_id}/abha", response_model=AbhaOut)
async def family_abha_answer(order_id: uuid.UUID, body: AbhaIn, caller: MemberCaller, db: DbSession):
    """Plan 05 (P5-16): the family app records its user's answer (``X-Actor-Id`` names the person). Recorded with
    channel FAMILY_APP; the latest answer wins across the app and the patient's link; nothing is pushed while ABDM is
    off (R-03). 409 ``ABHA_NOT_POSSIBLE`` when the lab has no HFR id or the order no ABHA number."""
    from app.results import abha
    order = await orders.visible_order(db, caller, order_id)
    _family_order_only(order)
    return await abha.record_by_app(db, caller, order, body.agree, question_version=body.question_version)


@router.post("/orders/{order_id}/results/{report_id}/download-link", response_model=DownloadLink)
@write_roles("DOCTOR", "CLINIC_STAFF")
async def download_link(order_id: uuid.UUID, report_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    """A short-lived link to the report's PDF (``REPORT_LINK_TTL_SECONDS``), issued after the same visibility check as
    reading the order, and audited. Superseded reports stay downloadable (history)."""
    order = await orders.visible_order(db, caller, order_id)
    # Ruling E-2; plan 05 (P5-12): a family app downloads CURRENT reports only, like the patient.
    report = await service.report_of(db, order.id, report_id, hide_withdrawn=True,
                                     current_only=order.family_account_ref is not None)
    url, expires = await service.issue_download_link(db, order, report, service.member_issuer(caller))
    return DownloadLink(url=url, expires_at=expires)


@router.post("/orders/{order_id}/critical-alerts/acknowledge", response_model=Acknowledged)
@write_roles("DOCTOR")
async def acknowledge_critical(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    """The ordering doctor, a clinic admin, or the clinic's software naming the person (``X-Actor-Id``) acknowledges
    the order's critical result(s). Stops the escalation; the lab sees it. A suspended clinic still can (R-01)."""
    count, at, recorded_as = await critical.acknowledge(db, caller, order_id)
    return Acknowledged(acknowledged=count, at=at, recorded_as=recorded_as)


@router.get("/admin/critical-alerts", include_in_schema=False)
async def critical_alerts_needing_the_operator(caller: OperatorCaller, db: DbSession):
    """Round 2 (ruling D-1): the operator's review flag — open critical results whose escalation reached nobody
    (``UNREACHED``) or keeps failing (``FAILING``), "since" the alert was raised (review round 1). Order ids and times
    only; the operator phones the clinic or the lab, and never reads the order."""
    return {"items": await critical.operator_list(db)}


@router.post("/admin/critical-alerts/{order_id}/patient-contacted", include_in_schema=False,
             response_model=Acknowledged)
async def operator_patient_contacted(order_id: uuid.UUID, body: OperatorContactIn, caller: OperatorCaller,
                                     db: DbSession):
    """Review round 1 (G-6): the operator records that the patient of an order with NO doctor was reached about its
    critical result (``reason`` required; ``X-Actor-Id`` names the operator). Closes the alert; audited. 409 for a
    doctor's alert, or when the contact was already recorded."""
    count, at = await critical.operator_patient_contacted(db, caller, order_id, body.reason)
    return Acknowledged(acknowledged=count, at=at)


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
