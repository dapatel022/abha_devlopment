"""Lab result routes (dashboard: LAB_STAFF and LAB_ADMIN sessions; API: the lab's key). R-01: a suspended lab still
reports and corrects the orders it holds (``MemberCaller``)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request

from app.auth.deps import MemberCaller, write_roles
from app.catalogue.schemas import PathCode
from app.config import UPLOAD_BODY_CEILING
from app.db import DbSession
from app.errors import binary_upload
from app.idempotency import IdempotencyDep
from app.orders import lab as lab_orders
from app.orders.router_lab import LabOrderOut
from app.results import service
from app.results.schemas import (
    Acknowledged,
    CorrectionIn,
    DownloadLink,
    FileUploaded,
    NotPerformedIn,
    ReportIn,
    ReportOut,
    ReportRef,
    ResultsOut,
    WithdrawIn,
)

router = APIRouter(prefix="/api/v1/lab", tags=["lab results"])


async def _report_out(db, order_id: uuid.UUID, report_id: uuid.UUID, lab_id: uuid.UUID | None = None) -> ReportOut:
    return next(r for r in await service.report_outs(db, order_id, viewer_lab_id=lab_id) if r.id == report_id)


@router.get("/reports/{report_id}", response_model=ReportOut)
async def own_report(report_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    """Ruling F-4: a report THIS lab wrote, by its id — whole (values, comment, notes), withdrawn or not, even after the
    order moved to another lab. Audited as a read of that report (``report.viewed``); it never touches the clinic's
    flags."""
    lab_orders.require_lab(caller)
    report, order = await service.own_report(db, caller, report_id)
    await service.record_own_report_view(db, caller, report)      # a read audit only: a lab never clears flags
    return await _report_out(db, order.id, report.id, caller.member_id)


@router.post("/reports/{report_id}/download-link", response_model=DownloadLink)
@write_roles("LAB_STAFF")
async def own_report_download_link(report_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    """Ruling F-4: a short download link for a report THIS lab wrote, wherever the order is now."""
    lab_orders.require_lab(caller)
    report, order = await service.own_report(db, caller, report_id)
    url, expires = await service.issue_download_link(db, order, report, service.member_issuer(caller))
    return DownloadLink(url=url, expires_at=expires)


@router.post("/orders/{order_id}/report-files", status_code=201, response_model=FileUploaded,
             max_body_size=UPLOAD_BODY_CEILING)
@write_roles("LAB_STAFF")
@binary_upload("application/pdf", "REPORT_NOT_PDF")
async def upload_report_file(order_id: uuid.UUID, request: Request, caller: MemberCaller, db: DbSession):
    """Upload the report PDF as the raw body (``Content-Type: application/pdf``). This route alone raises the body
    limit (the app-wide limit stays 1 MB); the PDF is checked here (type, size cap ``REPORT_MAX_BYTES``, ``%PDF-``
    start, ``%%EOF`` end), encrypted and stored. No filename is kept. Attach it with ``POST …/reports``."""
    # Round 2 (security N-1): refuse everything that does not need the body FIRST — not a lab, not this lab's order, a
    # declared size above the cap, too many unattached files — so no caller makes the API hold 25 MiB for nothing.
    await service.check_upload(db, caller, order_id, request.headers.get("content-length"))
    # End the read-only transaction: a large body from a slow connection must not keep a pooled connection idle
    # inside a transaction (the server ends those after 60 s, and the pool is small) — DONT-DO #46.
    await db.commit()
    row = await service.upload_file(db, caller, order_id, await _read_capped(request),
                                    request.headers.get("content-type", ""))
    return FileUploaded(file_id=row.id, size_bytes=row.size_bytes, sha256=row.sha256)


async def _read_capped(request: Request) -> bytes:
    """The body, but never more than ``REPORT_MAX_BYTES`` + 1 in memory (a missing or false Content-Length)."""
    from app.config import get_settings
    from app.errors import ApiError
    cap = get_settings().REPORT_MAX_BYTES
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > cap:
            raise ApiError(413, "REPORT_TOO_LARGE", "The report file is too large", None)
        chunks.append(chunk)
    return b"".join(chunks)


async def _replayed(db, order_id: uuid.UUID, replay, caller) -> ReportOut:
    ref = ReportRef.model_validate_json(replay.body)
    out = await _report_out(db, order_id, ref.id, caller.member_id)
    out.repeated_tests = ref.repeated_tests
    return out


@router.post("/orders/{order_id}/critical-alerts/patient-contacted", response_model=Acknowledged)
@write_roles("LAB_STAFF")
async def patient_contacted(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    """Plan 05 (P5-13): on an order with NO doctor, the lab records that it phoned the patient about the critical
    result (``X-Actor-Id`` names the person for a key). Closes the alert; the operator's list drops it. 409
    ``ALREADY_ACKNOWLEDGED`` when it was already recorded. Only the lab the order is at (404 otherwise)."""
    from app.results import critical
    count, at = await critical.lab_patient_contacted(db, caller, order_id)
    return Acknowledged(acknowledged=count, at=at)


@router.post("/orders/{order_id}/reports", status_code=201, response_model=ReportOut)
@write_roles("LAB_STAFF")
async def add_report(order_id: uuid.UUID, body: ReportIn, caller: MemberCaller, db: DbSession, idem: IdempotencyDep):
    """Report some (→ REPORT_READY) or the rest (→ COMPLETED) of the order's tests: the uploaded file, the tests it
    covers, values (optional on the web page, required from lab software), and the lab's "critical" tick. A cumulative
    report may repeat tests already reported if their values are identical (ruling O-3). ``Idempotency-Key``
    (optional): a retry answers the same report (the key table keeps ids only, never values)."""
    if (replay := await idem.begin(caller, body)) is not None:
        return await _replayed(db, order_id, replay, caller)
    report, repeated = await service.add_report(db, caller, order_id, body)
    await idem.finish(201, ReportRef(id=report.id, repeated_tests=repeated))
    out = await _report_out(db, report.order_id, report.id, caller.member_id)
    out.repeated_tests = repeated
    return out


@router.post("/orders/{order_id}/reports/{report_id}/correction", status_code=201, response_model=ReportOut)
@write_roles("LAB_STAFF")
async def correct_report(order_id: uuid.UUID, report_id: uuid.UUID, body: CorrectionIn, caller: MemberCaller,
                         db: DbSession, idem: IdempotencyDep):
    """A corrected report (design §4.2b): replaces this CURRENT report (same tests) with a required reason; the old one
    is kept, superseded. The doctor, the patient and the sender's webhook are told. Not a new billable event.
    ``Idempotency-Key`` optional, as for reports."""
    if (replay := await idem.begin(caller, body)) is not None:
        return await _replayed(db, order_id, replay, caller)
    report = await service.correct_report(db, caller, order_id, report_id, body)
    await idem.finish(201, ReportRef(id=report.id))
    return await _report_out(db, report.order_id, report.id, caller.member_id)


@router.post("/orders/{order_id}/reports/{report_id}/withdraw", response_model=LabOrderOut)
@write_roles("LAB_STAFF")
async def withdraw_report(order_id: uuid.UUID, report_id: uuid.UUID, body: WithdrawIn, caller: MemberCaller,
                          db: DbSession):
    """Ruling D-3: withdraw a CURRENT report entered in error (wrong patient, wrong order, wrong file, duplicate,
    other). Its tests go back to pending; the patient never sees it again; the doctor and the sender get
    ``order.report_withdrawn``. ABHA (plan 06): a report not yet linked to the patient's ABHA never will be. A report
    ALREADY linked is no longer served to anyone through ABHA from this moment (OD6-4 / OD6-7), but it CANNOT be taken
    back: the patient's ABHA app keeps listing it, and any app that already fetched it keeps its copy — a report linked
    to the wrong patient stays in that person's ABHA app (the operator is told). A restored earlier version is served
    and announced again."""
    from app.orders.router_lab import _out
    order = await service.withdraw_report(db, caller, order_id, report_id, body.reason, body.note)
    return await _out(db, order, caller)


@router.post("/orders/{order_id}/tests/{code}/not-performed", response_model=LabOrderOut)
@write_roles("LAB_STAFF")
async def test_not_performed(order_id: uuid.UUID, code: PathCode, body: NotPerformedIn, caller: MemberCaller,
                             db: DbSession):
    """Ruling O-1: this pending test could not be performed (reason + note). The order completes when every test is
    reported or not performed; the doctor is told."""
    from app.orders.router_lab import _out
    order = await service.mark_not_performed(db, caller, order_id, code, body.reason, body.note)
    return await _out(db, order, caller)


@router.get("/orders/{order_id}/results", response_model=ResultsOut)
async def lab_results(order_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    lab_orders.require_lab(caller)
    order = await lab_orders.lab_order(db, caller.member_id, order_id)
    await service.record_results_view(db, caller, order)
    # Verification B-1: the lab sees ITS OWN withdrawn reports whole; another lab's are markers.
    return await service.results_out(db, order, viewer_lab_id=caller.member_id)


@router.post("/orders/{order_id}/results/{report_id}/download-link", response_model=DownloadLink)
@write_roles("LAB_STAFF")
async def lab_download_link(order_id: uuid.UUID, report_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    lab_orders.require_lab(caller)
    order = await lab_orders.lab_order(db, caller.member_id, order_id)
    report = await service.report_of(db, order.id, report_id, lab_id=caller.member_id)   # B-1: not another lab's
    url, expires = await service.issue_download_link(db, order, report, service.member_issuer(caller))
    return DownloadLink(url=url, expires_at=expires)
