"""The operator's ABDM API (P6-33): readiness inputs, the bridge check and URL, dropped/failed callbacks, failed and
NO_ANSWER requests (re-sent as a NEW row), and the lists of reports stopped after linking. ``OperatorCaller``
(X-Actor-Id) on every route; literal routes before ``/{id}``; lists carry ids, operation names, error codes and HFR ids
ONLY — never a name, phone, ABHA value, OTP, token or body. Not in the public API schema."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import func, select, text

from app.abdm import backoff, readiness
from app.abdm.models import (
    AbdmCallback,
    AbdmCallbackStatus,
    AbdmRequest,
    AbdmRequestStatus,
    LabAbdmProfile,
)
from app.audit.service import AuditService
from app.auth.deps import OperatorCaller
from app.config import get_settings
from app.db import DbSession
from app.errors import ApiError
from app.idempotency import IdempotencyDep
from app.members.models import Member, MemberKind, VerificationStatus

router = APIRouter(prefix="/api/v1/admin/abdm", include_in_schema=False)


def _audit(caller) -> dict:
    return {"actor_key_id": caller.key_id, "actor_type": caller.actor_type, "actor_user_id": caller.actor_user_id,
            "member_id": None}


class LabProfileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hip_name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9 ]{1,15}$")] | None = None
    dpa_signed_on: date | None = None
    dpa_reference: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._/-]{1,64}$")] | None = None


@router.get("/status")
async def status(caller: OperatorCaller, db: DbSession):
    s = get_settings()
    db_now = (await db.execute(text("SELECT now()"))).scalar_one()
    gap = (datetime.now(timezone.utc) - db_now).total_seconds()
    requests = {st.value: 0 for st in AbdmRequestStatus}
    for st, n in (await db.execute(select(AbdmRequest.status, func.count()).group_by(AbdmRequest.status))).all():
        requests[st.value] = n
    # Review round 1: receive-time drops are COUNTED (abdm_callback_drop_counts; their metadata rows are capped), drops
    # while processing are rows (processed_at set).
    dropped: dict[str, int] = {}
    for reason, n in (await db.execute(text(
            "SELECT reason, sum(count) FROM abdm_callback_drop_counts WHERE minute > now() - interval '24 hours' "
            "GROUP BY reason UNION ALL SELECT drop_reason::text, count(*) FROM abdm_callbacks WHERE status = "
            "'DROPPED' AND processed_at IS NOT NULL AND received_at > now() - interval '24 hours' GROUP BY "
            "drop_reason"))).all():
        dropped[reason] = dropped.get(reason, 0) + int(n)
    waiting = (await db.execute(text(
        "SELECT count(*) FROM order_reports r WHERE r.kind = 'ORIGINAL' AND r.withdrawn_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM abha_publications p WHERE p.root_report_id = r.id) "
        "AND (SELECT g.decision::text FROM abha_agreements g WHERE g.order_id = r.order_id ORDER BY g.seq DESC "
        "LIMIT 1) = 'AGREED'"))).scalar_one()
    from app.abdm import clock
    return {"enabled": s.ABDM_ENABLED, "environment": s.ABDM_ENVIRONMENT, "hosts": await backoff.host_status(db),
            "clock_skew": await clock.in_episode(db),
            "host_db_clock_gap_seconds": round(float(gap), 3), "requests": requests, "dropped_last_24h": dropped,
            "waiting_publications": waiting, "callback_token_verify": s.ABDM_CALLBACK_TOKEN_VERIFY}


@router.get("/labs")
async def labs(caller: OperatorCaller, db: DbSession):
    items = []
    for lab in (await db.execute(select(Member).where(Member.kind == MemberKind.LAB).order_by(Member.id))).scalars():
        r = await readiness.lab_readiness(db, lab)
        p = await db.get(LabAbdmProfile, lab.id)
        items.append({"member_id": lab.id, "facility_id": lab.hfr_id, "ready": r.ready, "missing": r.missing,
                      "hip_name_set": bool(p and p.hip_name), "bridge_is_hip": bool(p and p.bridge_is_hip),
                      "bridge_checked_at": p.bridge_checked_at if p else None,
                      "dpa_recorded": bool(p and p.dpa_signed_on and p.dpa_reference),
                      "hfr_id_conflict": await _hfr_id_conflict(db, lab)})
    return {"items": items, "total": len(items)}


async def _hfr_id_conflict(db, lab) -> dict | None:
    """Review round 2 (Q-17): the HFR id a lab sent (held for review) is another approved lab's — shown to the operator
    only (a lab's own view never says so: no cross-tenant oracle)."""
    held = (lab.pending_changes or {}).get("hfr_id")
    if not held:
        return None
    holder = (await db.execute(select(Member.id).where(
        Member.kind == MemberKind.LAB, Member.verification_status == VerificationStatus.APPROVED, Member.hfr_id == held,
        Member.id != lab.id).limit(1))).scalar_one_or_none()
    return {"hfr_id": held, "held_by": str(holder)} if holder is not None else None


@router.put("/labs/{member_id}")
async def set_lab_profile(member_id: uuid.UUID, body: LabProfileIn, caller: OperatorCaller, db: DbSession):
    """The readiness INPUTS (P6-29), each audited by field NAME only; a lab that became ready has its waiting reports
    re-queued (P6-30)."""
    from sqlalchemy.dialects.postgresql import insert
    from sqlalchemy.exc import IntegrityError

    from app.orders.service import refuse_identifiers_in_text
    lab = await db.get(Member, member_id)
    if lab is None or lab.kind != MemberKind.LAB:
        raise ApiError(404, "LAB_NOT_FOUND", "No such lab", None)
    refuse_identifiers_in_text(body.dpa_reference, "dpa_reference")
    fields = [name for name in ("hip_name", "dpa_signed_on", "dpa_reference") if name in body.model_fields_set]
    if not fields:
        raise ApiError(422, "NOTHING_TO_CHANGE", "Send hip_name and/or the DPA (dpa_signed_on + dpa_reference)", None)
    if ("dpa_signed_on" in fields) != ("dpa_reference" in fields):
        raise ApiError(422, "DPA_INCOMPLETE", "A data-processing agreement is its signing date AND its reference",
                       "dpa_reference")
    values = {name: getattr(body, name) for name in fields}
    try:
        async with db.begin_nested():
            await db.execute(insert(LabAbdmProfile).values(lab_member_id=member_id, **values).on_conflict_do_update(
                index_elements=["lab_member_id"], set_={**values, "updated_at": func.now()}))
    except IntegrityError as exc:
        if "uq_lab_abdm_profiles_hip_name" in str(exc.orig):
            raise ApiError(409, "HIP_NAME_TAKEN", "Another lab uses this patient-facing name", "hip_name") from None
        raise
    await AuditService(db).record(**_audit(caller), action="abdm.lab_profile_updated", subject_type="member",
                                  subject_id=str(member_id), detail={"member_id": member_id, "fields": fields})
    from app.abdm import publish
    await publish.requeue_waiting(db, lab_id=member_id)
    db.expire_all()
    r = await readiness.lab_readiness(db, await db.get(Member, member_id))
    return {"member_id": member_id, "ready": r.ready, "missing": r.missing}


@router.post("/bridge/check")
async def bridge_check(caller: OperatorCaller, db: DbSession):
    await db.commit()                       # nothing open while ABDM is called (DONT-DO #46)
    hip, changed, became_ready = await readiness.run_bridge_check(db)
    await AuditService(db).record(**_audit(caller), action="abdm.bridge_check_requested", subject_type="abdm",
                                  subject_id="bridge", detail={"labs_as_hip": hip, "labs_changed": changed})
    from app.abdm import publish
    for lab_id in became_ready:
        await publish.requeue_waiting(db, lab_id=lab_id)
    return {"labs_as_hip": hip, "labs_changed": changed}


@router.post("/bridge/url", status_code=201)
async def bridge_url(caller: OperatorCaller, db: DbSession):
    """Queues ``PATCH bridge/url`` with ABDM_CALLBACK_PUBLIC_BASE_URL (re-register after a tunnel restart)."""
    from app.abdm.ledger import queue_call
    from app.abdm.operations import Op
    base = get_settings().ABDM_CALLBACK_PUBLIC_BASE_URL
    if not base:
        raise ApiError(409, "NO_CALLBACK_URL", "Set ABDM_CALLBACK_PUBLIC_BASE_URL first", None)
    row = await queue_call(db, Op.BRIDGE_URL, {"url": base}, facility_id=None)
    await AuditService(db).record(**_audit(caller), action="abdm.bridge_url_requested", subject_type="abdm",
                                  subject_id="bridge", detail={"request_id": row.id})
    return {"request_id": row.id}


@router.get("/callbacks")
async def callbacks(caller: OperatorCaller, db: DbSession,
                    status: Annotated[Literal["DROPPED", "FAILED"], Query()] = "DROPPED",
                    since: Annotated[datetime | None, Query()] = None):
    q = select(AbdmCallback).where(AbdmCallback.status == AbdmCallbackStatus(status))
    if since is not None:
        q = q.where(AbdmCallback.received_at >= since)
    rows = (await db.execute(q.order_by(AbdmCallback.received_at.desc()).limit(500))).scalars().all()
    items = [{"id": c.id, "kind": c.kind.value, "status": c.status.value,
              "drop_reason": c.drop_reason.value if c.drop_reason else None, "facility_header": c.facility_header,
              "received_at": c.received_at, "request_id": c.request_id, "response_request_id": c.response_request_id,
              "attempts": c.attempts, "last_error": c.last_error} for c in rows]
    return {"items": items, "total": len(items)}


@router.get("/requests")
async def requests(caller: OperatorCaller, db: DbSession,
                   status: Annotated[Literal["FAILED", "NO_ANSWER", "DROPPED_BY_GATE", "EXPIRED_THROTTLED"],
                                     Query()] = "FAILED"):
    rows = (await db.execute(select(AbdmRequest).where(AbdmRequest.status == AbdmRequestStatus(status))
                             .order_by(AbdmRequest.seq.desc()).limit(500))).scalars().all()
    items = [{"id": r.id, "op": r.op.value, "status": r.status.value, "facility_id": r.facility_id,
              "order_id": r.order_id, "attempts": r.attempts, "http_status": r.http_status, "error_code": r.error_code,
              "error_action": r.error_action, "last_error": r.last_error, "created_at": r.created_at,
              "sent_at": r.sent_at, "retry_of_request_id": r.retry_of_request_id} for r in rows]
    return {"items": items, "total": len(items)}


@router.get("/linked-then-withdrawn")
async def linked_then_withdrawn(caller: OperatorCaller, db: DbSession):
    """P6-26: linked care contexts whose report was withdrawn — WRONG_PATIENT first (its display stays in the wrong
    person's ABHA app)."""
    rows = (await db.execute(text(
        "SELECT e.care_context_id, c.order_id, c.lab_member_id, e.root_report_id, e.recorded_at, "
        "(SELECT r.withdrawal_reason::text FROM order_reports r WHERE r.id = e.root_report_id) AS reason "
        "FROM abdm_care_context_events e JOIN abdm_care_contexts c ON c.id = e.care_context_id "
        "WHERE e.kind = 'SERVING_STOPPED_WITHDRAWN' "
        "ORDER BY (SELECT r.withdrawal_reason::text FROM order_reports r WHERE r.id = e.root_report_id) "
        "= 'WRONG_PATIENT' DESC, e.recorded_at DESC LIMIT 500"))).mappings().all()
    items = [{"care_context_id": r["care_context_id"], "order_id": r["order_id"], "lab_id": r["lab_member_id"],
              "root_report_id": r["root_report_id"], "withdrawal_reason": r["reason"], "at": r["recorded_at"]}
             for r in rows]
    return {"items": items, "total": len(items)}


@router.get("/declined-after-link")
async def declined_after_link(caller: OperatorCaller, db: DbSession):
    rows = (await db.execute(text(
        "SELECT e.care_context_id, c.order_id, c.lab_member_id, e.recorded_at FROM abdm_care_context_events e "
        "JOIN abdm_care_contexts c ON c.id = e.care_context_id WHERE e.kind = 'SERVING_STOPPED_DECLINED' "
        "ORDER BY e.recorded_at DESC LIMIT 500"))).mappings().all()
    items = [{"care_context_id": r["care_context_id"], "order_id": r["order_id"], "lab_id": r["lab_member_id"],
              "at": r["recorded_at"]} for r in rows]
    return {"items": items, "total": len(items)}


@router.post("/requests/{request_id}/retry", status_code=201)
async def retry(request_id: uuid.UUID, caller: OperatorCaller, db: DbSession, idem: IdempotencyDep):
    """A FAILED or NO_ANSWER request is re-sent as a NEW row (a new REQUEST-ID, ``retry_of_request_id``)."""
    from app.abdm.dispatcher import retry_as_new_row
    from app.abdm.operations import NO_RETRY
    if idem.key is None:
        raise ApiError(422, "IDEMPOTENCY_KEY_REQUIRED", "Retrying a request needs an Idempotency-Key",
                       "Idempotency-Key")
    if (replay := await idem.begin(caller, {"request_id": str(request_id)})) is not None:
        return replay
    old = (await db.execute(select(AbdmRequest).where(AbdmRequest.id == request_id).with_for_update())
           ).scalar_one_or_none()
    if old is None:
        raise ApiError(404, "REQUEST_NOT_FOUND", "No such ABDM request", None)
    from app.abdm.operations import Op
    if old.op == Op.ON_DISCOVER:
        # Review round 2 (Q-10, data I-4): a discovery reply is answered within ABDM's budget or not at all — a late
        # one is worse than none (the person's ABHA app has moved on); the operator never re-sends it.
        raise ApiError(409, "NEVER_RESENT", "A discovery reply is never re-sent: ABDM's time for it has passed", None)
    if old.status not in (AbdmRequestStatus.FAILED, AbdmRequestStatus.NO_ANSWER,
                          AbdmRequestStatus.EXPIRED_THROTTLED) or old.op in NO_RETRY:
        raise ApiError(409, "NOT_RETRYABLE", "Only a FAILED, NO_ANSWER or EXPIRED_THROTTLED request can be re-sent "
                       "(never an OTP call)", None)
    if (await db.execute(select(AbdmRequest.id).where(AbdmRequest.retry_of_request_id == old.id).limit(1))).first():
        # Data M-6: one replacement per row (the database holds it too) — a second key never makes a second row.
        raise ApiError(409, "ALREADY_RETRIED", "This request was already re-sent; retry the newer request instead",
                       None)
    new = await retry_as_new_row(db, old.id)
    await AuditService(db).record(**_audit(caller), action="abdm.request_retried", subject_type="abdm_request",
                                  subject_id=str(old.id), detail={"request_id": old.id, "new_request_id": new.id})
    return await idem.finish(201, RetryOut(request_id=new.id, retry_of_request_id=old.id))


class RetryOut(BaseModel):
    request_id: uuid.UUID
    retry_of_request_id: uuid.UUID


class WrongAbhaIn(BaseModel):
    """Review round 3 (S-1): a reason CODE only — never free text (no patient detail can be typed in)."""
    model_config = ConfigDict(extra="forbid")
    reason_code: Literal["ANOTHER_PERSONS_ABHA", "PATIENT_REPORTED", "SENDER_REPORTED", "LAB_REPORTED"]


@router.post("/orders/{order_id}/wrong-abha")
async def wrong_abha(order_id: uuid.UUID, body: WrongAbhaIn, caller: OperatorCaller, db: DbSession):
    """Review round 3 (S-1, spec I-1, security I-2): the order's report went to (or is bound to) an ABHA that is not the
    patient's. Under the order lock: every care context of the order that carries an ABHA is marked WRONG_PATIENT — never
    served, notified or linked again; every QUEUED or PUSHING transfer covering one is cancelled (FAILED, NOT_OURS, the
    HIU told); every binding of the order is released, so the sender can correct the ABHA and the patient confirm the
    right one (a NEW care context). Refused 409 while a link is in flight, and when nothing is bound or linked.
    Audited (``abdm.wrong_abha_marked``: ids and counts, never an identifier). ABDM's own record is NOT changed: telling
    ABDM to unlink is Part B work (B-list) — the wrong ABHA app may keep listing the display."""
    from app.abdm import correction, policy, transfer
    from app.abdm.models import AbdmCareContext, CareContextState
    from app.orders import service as orders
    from app.orders.models import Order
    order = await db.get(Order, order_id)
    if order is None:
        raise ApiError(404, "ORDER_NOT_FOUND", "No such order", None)
    await orders.lock_parties(db, order)
    order = await orders.lock_order(db, order_id)
    states = set((await db.execute(select(AbdmCareContext.state).where(AbdmCareContext.order_id == order_id))
                  ).scalars())
    if CareContextState.LINKING in states:
        raise ApiError(409, "LINK_IN_FLIGHT", "A link of this order is in flight; try again in a few minutes", None)
    if await policy.m1_binding(db, order_id) is None and CareContextState.LINKED not in states:
        raise ApiError(409, "NOTHING_BOUND", "This order is not bound or linked to any ABHA", None)
    marked = await correction.mark_wrong_patient(db, order, only_unlinked=False)
    cancelled = await transfer.cancel_for_care_contexts(db, [cc.reference for cc in marked])
    released = await policy.release_bindings(db, order_id, body.reason_code)
    await AuditService(db).record(**_audit(caller), action="abdm.wrong_abha_marked", subject_type="order",
                                  subject_id=str(order_id), detail={
                                      "order_id": order_id, "reason_code": body.reason_code,
                                      "care_context_ids": [cc.id for cc in marked], "bindings_released": released,
                                      "transfers_cancelled": cancelled})
    return {"order_id": order_id, "care_contexts_marked": len(marked), "bindings_released": released,
            "transfers_cancelled": cancelled, "abdm_unlink": "NOT_SENT_PART_B"}
