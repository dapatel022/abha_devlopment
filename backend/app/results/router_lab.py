"""Lab result routes (dashboard: LAB_STAFF and LAB_ADMIN sessions; API: the lab's key). R-01: a suspended lab still
reports and corrects the orders it holds (``MemberCaller``)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request

from app.auth.deps import MemberCaller, write_roles
from app.config import UPLOAD_BODY_CEILING
from app.db import DbSession
from app.orders import lab as lab_orders
from app.results import service
from app.results.schemas import CorrectionIn, DownloadLink, FileUploaded, ReportIn, ReportOut, ResultsOut

router = APIRouter(prefix="/api/v1/lab", tags=["lab results"])


async def _report_out(db, order_id: uuid.UUID, report_id: uuid.UUID) -> ReportOut:
    return next(r for r in await service.report_outs(db, order_id) if r.id == report_id)


@router.post("/orders/{order_id}/report-files", status_code=201, response_model=FileUploaded,
             max_body_size=UPLOAD_BODY_CEILING)
@write_roles("LAB_STAFF")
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


@router.post("/orders/{order_id}/reports", status_code=201, response_model=ReportOut)
@write_roles("LAB_STAFF")
async def add_report(order_id: uuid.UUID, body: ReportIn, caller: MemberCaller, db: DbSession):
    """Report some (→ REPORT_READY) or the rest (→ COMPLETED) of the order's tests: the uploaded file, the tests it
    covers, values (optional on the web page, required from lab software), and the lab's "critical" tick."""
    report = await service.add_report(db, caller, order_id, body)
    return await _report_out(db, report.order_id, report.id)


@router.post("/orders/{order_id}/reports/{report_id}/correction", status_code=201, response_model=ReportOut)
@write_roles("LAB_STAFF")
async def correct_report(order_id: uuid.UUID, report_id: uuid.UUID, body: CorrectionIn, caller: MemberCaller,
                         db: DbSession):
    """A corrected report (design §4.2b): replaces this CURRENT report (same tests) with a required reason; the old one
    is kept, superseded. The doctor, the patient and the sender's webhook are told. Not a new billable event."""
    report = await service.correct_report(db, caller, order_id, report_id, body)
    return await _report_out(db, report.order_id, report.id)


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
