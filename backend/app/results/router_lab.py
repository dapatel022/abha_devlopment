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
    CorrectionIn,
    DownloadLink,
    FileUploaded,
    NotPerformedIn,
    ReportIn,
    ReportOut,
    ReportRef,
    ResultsOut,
)

router = APIRouter(prefix="/api/v1/lab", tags=["lab results"])


async def _report_out(db, order_id: uuid.UUID, report_id: uuid.UUID) -> ReportOut:
    return next(r for r in await service.report_outs(db, order_id) if r.id == report_id)


@router.post("/orders/{order_id}/report-files", status_code=201, response_model=FileUploaded,
             max_body_size=UPLOAD_BODY_CEILING)
@write_roles("LAB_STAFF")
@binary_upload("application/pdf", "REPORT_NOT_PDF")
async def upload_report_file(order_id: uuid.UUID, request: Request, caller: MemberCaller, db: DbSession):
    """Upload the report PDF as the raw body (``Content-Type: application/pdf``). This route alone raises the body
    limit (the app-wide limit stays 1 MB); the PDF is checked here (type, size cap ``REPORT_MAX_BYTES``, ``%PDF-``
    start, ``%%EOF`` end), encrypted and stored. No filename is kept. Attach it with ``POST …/reports``."""
    # End the authentication transaction first: a large body from a slow connection must not keep a pooled
    # connection idle inside a transaction (the server ends those after 60 s, and the pool is small) — DONT-DO #46.
    await db.commit()
    row = await service.upload_file(db, caller, order_id, await request.body(),
                                    request.headers.get("content-type", ""))
    return FileUploaded(file_id=row.id, size_bytes=row.size_bytes, sha256=row.sha256)


async def _replayed(db, order_id: uuid.UUID, replay) -> ReportOut:
    ref = ReportRef.model_validate_json(replay.body)
    out = await _report_out(db, order_id, ref.id)
    out.repeated_tests = ref.repeated_tests
    return out


@router.post("/orders/{order_id}/reports", status_code=201, response_model=ReportOut)
@write_roles("LAB_STAFF")
async def add_report(order_id: uuid.UUID, body: ReportIn, caller: MemberCaller, db: DbSession, idem: IdempotencyDep):
    """Report some (→ REPORT_READY) or the rest (→ COMPLETED) of the order's tests: the uploaded file, the tests it
    covers, values (optional on the web page, required from lab software), and the lab's "critical" tick. A cumulative
    report may repeat tests already reported if their values are identical (ruling O-3). ``Idempotency-Key``
    (optional): a retry answers the same report (the key table keeps ids only, never values)."""
    if (replay := await idem.begin(caller, body)) is not None:
        return await _replayed(db, order_id, replay)
    report, repeated = await service.add_report(db, caller, order_id, body)
    await idem.finish(201, ReportRef(id=report.id, repeated_tests=repeated))
    out = await _report_out(db, report.order_id, report.id)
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
        return await _replayed(db, order_id, replay)
    report = await service.correct_report(db, caller, order_id, report_id, body)
    await idem.finish(201, ReportRef(id=report.id))
    return await _report_out(db, report.order_id, report.id)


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
    return await service.results_out(db, order)


@router.post("/orders/{order_id}/results/{report_id}/download-link", response_model=DownloadLink)
@write_roles("LAB_STAFF")
async def lab_download_link(order_id: uuid.UUID, report_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    lab_orders.require_lab(caller)
    order = await lab_orders.lab_order(db, caller.member_id, order_id)
    report = await service.report_of(db, order.id, report_id)
    url, expires = await service.issue_download_link(db, order, report, service.member_issuer(caller))
    return DownloadLink(url=url, expires_at=expires)
