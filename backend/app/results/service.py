"""Results: the lab uploads report files and reports (partial, the rest, corrections); senders, labs and patients read
them and download the PDF through a short-lived link (plan 04B).

★ ONE WAY TO CHANGE A STATUS: a report moves the order with ``orders.service.transition`` only — SAMPLE_COLLECTED /
  IN_TESTING → REPORT_READY on the first report, → COMPLETED when every test is reported (two events when one report
  covers everything, like DECLINED). Corrections never change the status (design §4.2b; billing counts COMPLETED once).
★ NO SILENT CHANGE OF A RESULT (ruling R4B-5): the tests of current reports never overlap (database index); a test
  already reported changes only through a correction of the report that holds it — same tests, a reason — and the old
  report stays, superseded, visible with the reason.
★ LOCK ORDER as everywhere (DONT-DO #20/#39): member rows and the doctor FOR SHARE, the order FOR UPDATE, then rows that
  reference the order (the file, the report, its tests and values, events, alerts, messages).
★ R-01: a suspended lab still reports and corrects orders it holds (``MemberCaller``; no suspension check here).
★ VALUES never leave this module except to an authorised reader: not in logs, audit details, outbox or webhook payloads.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditService, actor_handle, record_for
from app.catalogue.models import CataloguePanelItem, CatalogueTest
from app.config import get_settings
from app.errors import ApiError
from app.members.models import Member
from app.messaging.models import MessageTemplate
from app.orders import lab as lab_orders
from app.orders import service as orders
from app.orders.models import Order, OrderEvent, OrderItem
from app.orders.states import (
    REPORTABLE,
    Attention,
    EventKind,
    EventReason,
    OrderStatus,
)
from app.results.models import (
    CRITICAL_FLAGS,
    FHIR_INTERPRETATION,
    CriticalAlert,
    FileLink,
    OrderReport,
    OrderReportTest,
    ReportFile,
    ReportKind,
    ResultValue,
)
from app.results.schemas import (
    CorrectionIn,
    CriticalAlertOut,
    ReportIn,
    ReportOut,
    ResultsOut,
    ResultsSummary,
    ValueIn,
    ValueOut,
)
from app.security import contacts
from app.storage import envelope, s3

FILE_LINK_PREFIX = "onf_"
_FILE_LINK_LENGTH = len(FILE_LINK_PREFIX) + 43
PDF_MAGIC = b"%PDF-"


# =========================================================================== upload


def _not_pdf() -> ApiError:
    return ApiError(422, "REPORT_NOT_PDF", "The report must be a PDF file", None)


async def upload_file(db: AsyncSession, caller: Any, order_id: uuid.UUID, body: bytes, content_type: str
                      ) -> ReportFile:
    """Validate the PDF (type, size, magic bytes, end marker — the route raised the body limit for this route only),
    encrypt it, store it, and record the row. The file is attached to a report by a second call (ruling R4B-4)."""
    lab_orders.require_lab(caller)
    order = await lab_orders.lab_order(db, caller.member_id, order_id)
    if order.status not in REPORTABLE | {OrderStatus.COMPLETED}:
        raise ApiError(409, "ORDER_STATE_CONFLICT", "A report can be uploaded once the sample has been collected",
                       None)
    if content_type.split(";", 1)[0].strip().lower() != "application/pdf":
        raise ApiError(415, "REPORT_NOT_PDF", "Send the report as Content-Type: application/pdf", None)
    if len(body) > get_settings().REPORT_MAX_BYTES:
        raise ApiError(413, "REPORT_TOO_LARGE", "The report file is too large", None)
    if not body.startswith(PDF_MAGIC) or b"%%EOF" not in body[-1024:]:
        raise _not_pdf()
    file_id = uuid.uuid4()
    await db.commit()  # nothing written yet: release the connection while the file travels to storage (DONT-DO #46)
    try:
        stored = await envelope.store(file_id, body)
    except s3.StorageError:
        raise ApiError(503, "FILE_STORAGE_UNAVAILABLE", "The report could not be stored. Try again shortly.",
                       None) from None
    hf, ef = contacts.current_fingerprints()
    row = ReportFile(id=file_id, order_id=order.id, lab_member_id=caller.member_id, object_key=stored.object_key,
                     size_bytes=stored.size_bytes, sha256=stored.sha256, data_key_encrypted=stored.wrapped_key,
                     hmac_key_fp=hf, enc_key_fp=ef, uploaded_by_actor_type=caller.actor_type,
                     uploaded_by=actor_handle(caller))
    db.add(row)
    await db.flush()
    await record_for(db, caller, action="report_file.uploaded", subject_type="order", subject_id=order.id,
                     member_id=caller.member_id,
                     detail={"order_id": order.id, "file_id": row.id, "size_bytes": row.size_bytes})
    return row


# =========================================================================== reports


async def _locked_at_lab(db: AsyncSession, caller: Any, order_id: uuid.UUID) -> tuple[Order, Member]:
    lab_orders.require_lab(caller)
    order = await lab_orders.lab_order(db, caller.member_id, order_id)
    lab = await orders.lock_parties(db, order, caller.member_id)
    order = await orders.lock_order(db, order.id)
    if order.lab_member_id != caller.member_id:
        raise ApiError(404, "ORDER_NOT_FOUND", "No order with this id at your lab", "order_id")
    return order, lab


async def _claim_file(db: AsyncSession, caller: Any, order: Order, file_id: uuid.UUID) -> ReportFile:
    """The file must be this lab's, for this order, recent, and not yet used (the order row is locked: no race)."""
    file = (await db.execute(select(ReportFile).where(ReportFile.id == file_id).with_for_update())).scalar_one_or_none()
    if file is None or file.lab_member_id != caller.member_id or file.order_id != order.id:
        raise ApiError(404, "FILE_NOT_FOUND", "No uploaded file with this id for this order", "file_id")
    if (await db.execute(select(OrderReport.id).where(OrderReport.file_id == file.id))).first() is not None:
        raise ApiError(409, "FILE_ALREADY_USED", "This file is already attached to a report; upload it again",
                       "file_id")
    too_old = (await db.execute(select(ReportFile.created_at < func.now() - func.make_interval(
        0, 0, 0, 0, 0, 0, get_settings().REPORT_FILE_ATTACH_HOURS * 3600)).where(ReportFile.id == file.id))
    ).scalar_one()
    if too_old:
        raise ApiError(409, "FILE_EXPIRED", "This upload is too old to attach; upload the file again", "file_id")
    return file


async def _items(db: AsyncSession, order_id: uuid.UUID) -> list[tuple[uuid.UUID, str]]:
    """The order's tests as (test id, code), in order."""
    return [(r.test_id, r.code) for r in (await db.execute(
        select(OrderItem.test_id, CatalogueTest.code).join(CatalogueTest, CatalogueTest.id == OrderItem.test_id)
        .where(OrderItem.order_id == order_id).order_by(OrderItem.position))).all()]


async def current_coverage(db: AsyncSession, order_id: uuid.UUID) -> set[uuid.UUID]:
    return set((await db.execute(select(OrderReportTest.test_id).where(
        OrderReportTest.order_id == order_id, OrderReportTest.current.is_(True)))).scalars())


async def _covered(db: AsyncSession, order_id: uuid.UUID, codes: list[str]) -> list[uuid.UUID]:
    by_code = {code: test_id for test_id, code in await _items(db, order_id)}
    missing = [c for c in codes if c not in by_code]
    if missing:
        raise ApiError(422, "TEST_NOT_ON_ORDER", "A test in this report is not on the order", "tests")
    return [by_code[c] for c in codes]


@dataclass(frozen=True)
class _Value:
    data: ValueIn
    test_id: uuid.UUID
    covered_test_id: uuid.UUID
    loinc_code: str | None


async def _values(db: AsyncSession, caller: Any, values: list[ValueIn], covered: list[uuid.UUID]) -> list[_Value]:
    """Each value belongs to a covered test (itself or one of its panel components); text fields refuse phone and
    Aadhaar numbers; lab software (an API key) must send at least one value per covered test (ruling R4B-6)."""
    for i, v in enumerate(values):
        for name in ("analyte", "value_text", "reference_text", "comment"):
            orders.refuse_identifiers_in_text(getattr(v, name), f"values.{i}.{name}")
    catalogue = {r.code: r for r in (await db.execute(select(CatalogueTest.id, CatalogueTest.code,
                                                             CatalogueTest.loinc_code).where(
        CatalogueTest.code.in_({v.test_code for v in values})))).all()} if values else {}
    component_of = dict((await db.execute(select(CataloguePanelItem.test_id, CataloguePanelItem.panel_id).where(
        CataloguePanelItem.panel_id.in_(covered)))).all()) if values else {}
    out: list[_Value] = []
    seen: set = set()
    for i, v in enumerate(values):
        test = catalogue.get(v.test_code)
        if test is None or (test.id not in covered and test.id not in component_of):
            raise ApiError(422, "VALUE_NOT_FOR_REPORTED_TEST", "A value is for a test this report does not cover",
                           f"values.{i}.test_code")
        key = (v.test_code, (v.analyte or "").lower())
        if key in seen:
            raise ApiError(422, "DUPLICATE_VALUE", "The same test (and analyte) appears twice", f"values.{i}")
        seen.add(key)
        loinc = v.loinc_code or (None if v.analyte else test.loinc_code)
        out.append(_Value(v, test.id, test.id if test.id in covered else component_of[test.id], loinc))
    if caller.key_id is not None and {v.covered_test_id for v in out} != set(covered):
        raise ApiError(422, "VALUES_EXPECTED", "Lab software sends at least one value for every test it reports "
                       "(a text value is fine for a narrative test)", "values")
    return out


async def _next_version(db: AsyncSession, order_id: uuid.UUID) -> int:
    return (await db.execute(select(func.coalesce(func.max(OrderReport.version), 0)).where(
        OrderReport.order_id == order_id))).scalar_one() + 1


async def _write(db: AsyncSession, caller: Any, order: Order, file: ReportFile, *, covered: list[uuid.UUID],
                 values: list[_Value], data: ReportIn | CorrectionIn, kind: ReportKind, completes: bool,
                 corrects: OrderReport | None = None) -> OrderReport:
    critical = data.critical or any(v.data.flag in CRITICAL_FLAGS for v in values)
    actor = orders.member_actor(caller)
    report = OrderReport(order_id=order.id, send_id=order.current_send_id, lab_member_id=caller.member_id,
                         version=await _next_version(db, order.id), file_id=file.id, kind=kind,
                         corrects_report_id=corrects.id if corrects else None,
                         correction_reason=getattr(data, "reason", None) if corrects else None,
                         correction_note=getattr(data, "note", None) if corrects else None,
                         critical_ticked=data.critical, critical=critical, completes_order=completes,
                         comment=data.comment, created_by_actor_type=caller.actor_type,
                         created_by=actor_handle(caller), door=actor.door)
    db.add(report)
    await db.flush()
    if corrects is not None:
        # The old report's tests stop being current BEFORE the new ones are written (one current report per test).
        await db.execute(update(OrderReportTest).where(OrderReportTest.report_id == corrects.id)
                         .values(current=False))
        corrects.superseded_at = func.now()
        corrects.superseded_by_report_id = report.id
        await db.flush()
    db.add_all([OrderReportTest(report_id=report.id, order_id=order.id, test_id=t) for t in covered])
    await db.flush()
    db.add_all([ResultValue(report_id=report.id, covered_test_id=v.covered_test_id, test_id=v.test_id, position=i,
                            analyte=v.data.analyte, loinc_code=v.loinc_code, value_quantity=v.data.value_quantity,
                            comparator=v.data.comparator, value_text=v.data.value_text, unit=v.data.unit,
                            reference_low=v.data.reference_low, reference_high=v.data.reference_high,
                            reference_text=v.data.reference_text, flag=v.data.flag, comment=v.data.comment)
                for i, v in enumerate(values)])
    await db.flush()
    await record_for(db, caller, action="report.added", subject_type="order", subject_id=order.id,
                     member_id=caller.member_id,
                     detail={"order_id": order.id, "report_id": report.id, "version": report.version,
                             "kind": kind.value, "critical": critical, "completes_order": completes,
                             "test_count": len(covered), "value_count": len(values)})
    return report


async def has_open_alert(db: AsyncSession, order_id: uuid.UUID) -> bool:
    return (await db.execute(select(CriticalAlert.id).where(CriticalAlert.order_id == order_id,
                                                            CriticalAlert.acknowledged_at.is_(None)).limit(1))
            ).first() is not None


async def _after_report(db: AsyncSession, caller: Any, order: Order, lab: Member, report: OrderReport) -> None:
    """Critical alert, the clinic's flag, the patient's RESULT link, a waiting ABHA publish — in this transaction."""
    from app.results import abha, critical
    actor = orders.member_actor(caller)
    if report.critical:
        await critical.raise_alert(db, order, report, lab=lab, actor=actor)
    if report.critical or await has_open_alert(db, order.id):
        order.attention = Attention.CRITICAL_RESULT     # never hidden by a later report while unacknowledged
    elif report.kind == ReportKind.CORRECTION:
        order.attention = Attention.REPORT_CORRECTED
    elif order.attention in (Attention.RECOLLECTION_NEEDED, Attention.REPORT_OVERDUE):
        order.attention = None                          # a new report answers "new sample" / "overdue"
    await db.flush()
    if report.kind == ReportKind.CORRECTION:
        await orders.message_patient(db, order, MessageTemplate.RESULT_CORRECTED, lab=lab)
    else:
        await orders.message_patient(db, order, MessageTemplate.RESULT_READY, lab=lab,
                                     complete=order.status == OrderStatus.COMPLETED)
    await abha.queue_publish_if_agreed(db, order, [report.id])


async def add_report(db: AsyncSession, caller: Any, order_id: uuid.UUID, data: ReportIn) -> OrderReport:
    orders.refuse_identifiers_in_text(data.comment, "comment")
    order, lab = await _locked_at_lab(db, caller, order_id)
    if order.status == OrderStatus.COMPLETED:
        raise ApiError(409, "CORRECTION_REQUIRED", "Every test is reported; send a correction of a report instead",
                       None)
    if order.status not in REPORTABLE:
        raise ApiError(409, "ORDER_STATE_CONFLICT", "A report can be added once the sample has been collected", None)
    file = await _claim_file(db, caller, order, data.file_id)
    covered = await _covered(db, order.id, list(data.tests))
    current = await current_coverage(db, order.id)
    if current & set(covered):
        raise ApiError(409, "TEST_ALREADY_REPORTED", "A test in this report was already reported; send a correction "
                       "of that report instead", "tests")
    values = await _values(db, caller, data.values, covered)
    all_tests = {t for t, _c in await _items(db, order.id)}
    completes = (current | set(covered)) == all_tests
    report = await _write(db, caller, order, file, covered=covered, values=values, data=data,
                          kind=ReportKind.ORIGINAL, completes=completes)
    actor = orders.member_actor(caller)
    if order.status in (OrderStatus.SAMPLE_COLLECTED, OrderStatus.IN_TESTING):
        await orders.transition(db, order, OrderStatus.REPORT_READY, actor=actor, lab_id=lab.id, report_id=report.id)
    if completes:
        await orders.transition(db, order, OrderStatus.COMPLETED, actor=actor, lab_id=lab.id, report_id=report.id)
    await orders.record_event(db, order, kind=EventKind.REPORT_ADDED, from_status=order.status,
                              to_status=order.status, actor=actor, send_id=order.current_send_id, lab_id=lab.id,
                              report_id=report.id)
    await _after_report(db, caller, order, lab, report)
    return report


async def correct_report(db: AsyncSession, caller: Any, order_id: uuid.UUID, report_id: uuid.UUID,
                         data: CorrectionIn) -> OrderReport:
    orders.refuse_identifiers_in_text(data.comment, "comment")
    orders.refuse_identifiers_in_text(data.note, "note")
    order, lab = await _locked_at_lab(db, caller, order_id)
    if order.status not in (OrderStatus.REPORT_READY, OrderStatus.COMPLETED):
        raise ApiError(409, "ORDER_STATE_CONFLICT", "Only a reported order can have a corrected report", None)
    old = (await db.execute(select(OrderReport).where(OrderReport.id == report_id, OrderReport.order_id == order.id)
                            .with_for_update())).scalar_one_or_none()
    if old is None or old.lab_member_id != caller.member_id:
        raise ApiError(404, "REPORT_NOT_FOUND", "No report with this id on this order", "report_id")
    if old.superseded_at is not None:
        raise ApiError(409, "REPORT_NOT_CURRENT", "This report was already corrected; correct the newer one", None)
    old_tests = list((await db.execute(select(OrderReportTest.test_id).where(OrderReportTest.report_id == old.id))
                      ).scalars())
    covered = await _covered(db, order.id, list(data.tests)) if data.tests else old_tests
    if set(covered) != set(old_tests):
        raise ApiError(422, "CORRECTION_MUST_COVER_SAME_TESTS", "A corrected report covers the same tests as the "
                       "report it replaces", "tests")
    file = await _claim_file(db, caller, order, data.file_id)
    values = await _values(db, caller, data.values, covered)
    report = await _write(db, caller, order, file, covered=covered, values=values, data=data,
                          kind=ReportKind.CORRECTION, completes=old.completes_order or
                          order.status == OrderStatus.COMPLETED, corrects=old)
    await orders.record_event(db, order, kind=EventKind.REPORT_CORRECTED, from_status=order.status,
                              to_status=order.status, actor=orders.member_actor(caller),
                              send_id=order.current_send_id, lab_id=lab.id, report_id=report.id)
    await _after_report(db, caller, order, lab, report)
    return report


# =========================================================================== reading


def _num(value) -> str | None:
    return None if value is None else format(value, "f")


async def report_outs(db: AsyncSession, order_id: uuid.UUID) -> list[ReportOut]:
    reports = list((await db.execute(select(OrderReport).where(OrderReport.order_id == order_id)
                                     .order_by(OrderReport.version))).scalars())
    if not reports:
        return []
    ids = [r.id for r in reports]
    tests: dict = {i: [] for i in ids}
    for report_id, code in (await db.execute(
            select(OrderReportTest.report_id, CatalogueTest.code)
            .join(CatalogueTest, CatalogueTest.id == OrderReportTest.test_id)
            .join(OrderItem, (OrderItem.order_id == OrderReportTest.order_id)
                  & (OrderItem.test_id == OrderReportTest.test_id))
            .where(OrderReportTest.report_id.in_(ids)).order_by(OrderItem.position))).all():
        tests[report_id].append(code)
    values: dict = {i: [] for i in ids}
    for v, code in (await db.execute(select(ResultValue, CatalogueTest.code)
                                     .join(CatalogueTest, CatalogueTest.id == ResultValue.test_id)
                                     .where(ResultValue.report_id.in_(ids))
                                     .order_by(ResultValue.report_id, ResultValue.position))).all():
        values[v.report_id].append(ValueOut(
            test_code=code, analyte=v.analyte, loinc_code=v.loinc_code, value_quantity=_num(v.value_quantity),
            comparator=v.comparator, value_text=v.value_text, unit=v.unit, reference_low=_num(v.reference_low),
            reference_high=_num(v.reference_high), reference_text=v.reference_text, flag=v.flag,
            interpretation=FHIR_INTERPRETATION.get(v.flag) if v.flag else None, comment=v.comment))
    sizes = dict((await db.execute(select(ReportFile.id, ReportFile.size_bytes).where(
        ReportFile.id.in_([r.file_id for r in reports])))).all())
    names = dict((await db.execute(select(Member.id, Member.legal_name).where(
        Member.id.in_({r.lab_member_id for r in reports})))).all())
    from app.orders.schemas import LabRef
    return [ReportOut(id=r.id, version=r.version, kind=r.kind,
                      status="SUPERSEDED" if r.superseded_at is not None else "CURRENT", tests=tests[r.id],
                      file_id=r.file_id, size_bytes=sizes[r.file_id], critical=r.critical,
                      critical_ticked=r.critical_ticked, completes_order=r.completes_order, comment=r.comment,
                      corrects_report_id=r.corrects_report_id, correction_reason=r.correction_reason,
                      correction_note=r.correction_note, superseded_at=r.superseded_at,
                      superseded_by_report_id=r.superseded_by_report_id,
                      lab=LabRef(id=r.lab_member_id, name=names.get(r.lab_member_id, "")), created_at=r.created_at,
                      values=values[r.id]) for r in reports]


async def coverage_codes(db: AsyncSession, order_id: uuid.UUID) -> tuple[list[str], list[str]]:
    """(reported, pending) catalogue codes in the order's own order."""
    current = await current_coverage(db, order_id)
    items = await _items(db, order_id)
    return [c for t, c in items if t in current], [c for t, c in items if t not in current]


def alert_out(a: CriticalAlert) -> CriticalAlertOut:
    return CriticalAlertOut(id=a.id, report_id=a.report_id, raised_at=a.raised_at, escalate_due_at=a.escalate_due_at,
                            escalated_at=a.escalated_at, acknowledged_at=a.acknowledged_at,
                            acknowledged_role=a.acknowledged_role)


async def alerts_of(db: AsyncSession, order_id: uuid.UUID) -> list[CriticalAlert]:
    return list((await db.execute(select(CriticalAlert).where(CriticalAlert.order_id == order_id)
                                  .order_by(CriticalAlert.raised_at, CriticalAlert.id))).scalars())


async def latest_alert(db: AsyncSession, order_id: uuid.UUID) -> CriticalAlertOut | None:
    """The newest alert, but an UNACKNOWLEDGED one first (the lab must see "not yet acknowledged")."""
    alerts = await alerts_of(db, order_id)
    if not alerts:
        return None
    open_ = [a for a in alerts if a.acknowledged_at is None]
    return alert_out((open_ or alerts)[-1])


async def results_out(db: AsyncSession, order: Order) -> ResultsOut:
    reported, pending = await coverage_codes(db, order.id)
    return ResultsOut(order_id=order.id, status=order.status, tests_reported=reported, tests_pending=pending,
                      complete=order.status == OrderStatus.COMPLETED, reports=await report_outs(db, order.id),
                      critical_alerts=[alert_out(a) for a in await alerts_of(db, order.id)])


async def results_summary(db: AsyncSession, order: Order) -> ResultsSummary:
    reported, pending = await coverage_codes(db, order.id)
    rows = (await db.execute(select(OrderReport.id, OrderReport.superseded_at).where(
        OrderReport.order_id == order.id).order_by(OrderReport.version))).all()
    return ResultsSummary(tests_reported=reported, tests_pending=pending, report_count=len(rows),
                          current_report_ids=[r.id for r in rows if r.superseded_at is None])


async def record_patient_results_view(db: AsyncSession, patient: Any, order: Order) -> None:
    """The patient's own reads are audited too, as the link (ids only)."""
    await AuditService(db).record_read(
        actor_key_id=None, actor_type="LINK", actor_user_id=f"patient_link:{patient.link_id}",
        action="order.results_viewed", subject_type="order", subject_id=str(order.id), member_id=None,
        detail={"order_id": order.id})


async def record_results_view(db: AsyncSession, caller: Any, order: Order) -> None:
    await AuditService(db).record_read(
        actor_key_id=caller.key_id, actor_type=caller.actor_type, actor_user_id=caller.actor_user_id,
        action="order.results_viewed", subject_type="order", subject_id=str(order.id), member_id=caller.member_id,
        detail={"order_id": order.id})


async def report_of(db: AsyncSession, order_id: uuid.UUID, report_id: uuid.UUID) -> OrderReport:
    report = (await db.execute(select(OrderReport).where(OrderReport.id == report_id,
                                                         OrderReport.order_id == order_id))).scalar_one_or_none()
    if report is None:
        raise ApiError(404, "REPORT_NOT_FOUND", "No report with this id on this order", "report_id")
    return report


# =========================================================================== download links (ruling R4B-3)


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Issuer:
    """Who a download link is issued to (and who the download is audited as)."""
    actor_type: str            # API_KEY / DASHBOARD_USER / PATIENT_LINK
    actor: str
    key_id: uuid.UUID | None
    member_id: uuid.UUID | None
    actor_user_id: str | None
    patient_session_id: uuid.UUID | None = None

    @property
    def audit_type(self) -> str:
        return "LINK" if self.actor_type == "PATIENT_LINK" else self.actor_type


def member_issuer(caller: Any) -> Issuer:
    return Issuer(caller.actor_type, actor_handle(caller), caller.key_id, caller.member_id, caller.actor_user_id)


def patient_issuer(patient: Any) -> Issuer:
    handle = f"patient_link:{patient.link_id}"
    return Issuer("PATIENT_LINK", handle, None, None, handle, patient.session_id)


async def issue_download_link(db: AsyncSession, order: Order, report: OrderReport, issuer: Issuer
                              ) -> tuple[str, datetime]:
    raw = FILE_LINK_PREFIX + secrets.token_urlsafe(32)
    ttl = get_settings().REPORT_LINK_TTL_SECONDS
    link = FileLink(file_id=report.file_id, report_id=report.id, order_id=order.id, token_hash=_hash(raw),
                    expires_at=func.now() + func.make_interval(0, 0, 0, 0, 0, 0, ttl),
                    issued_to_actor_type=issuer.actor_type, issued_to=issuer.actor, issued_key_id=issuer.key_id,
                    issued_member_id=issuer.member_id, patient_session_id=issuer.patient_session_id)
    db.add(link)
    await db.flush()
    await db.refresh(link, attribute_names=["expires_at"])
    await AuditService(db).record(
        actor_key_id=issuer.key_id, actor_type=issuer.audit_type, actor_user_id=issuer.actor_user_id,
        action="report.download_link_issued", subject_type="order", subject_id=str(order.id),
        member_id=issuer.member_id, detail={"order_id": order.id, "report_id": report.id, "link_id": link.id})
    return f"/api/v1/files/{raw}", link.expires_at


@dataclass(frozen=True)
class Download:
    """Plain values copied INSIDE the request (DONT-DO #36): the stream that follows uses no session at all."""
    file_id: uuid.UUID
    object_key: str
    wrapped_key: str
    size_bytes: int
    version: int


def _link_not_found() -> ApiError:
    return ApiError(404, "LINK_NOT_FOUND", "This download link is not valid. It may have expired; open the report "
                                           "again to get a new one.", None)


async def open_download(db: AsyncSession, raw: str) -> Download:
    """A live link → count the use and audit the download (in the request transaction, before any byte goes out)."""
    if not (raw.startswith(FILE_LINK_PREFIX) and len(raw) == _FILE_LINK_LENGTH):
        raise _link_not_found()
    row = (await db.execute(
        select(FileLink, ReportFile, OrderReport.version).join(ReportFile, ReportFile.id == FileLink.file_id)
        .join(OrderReport, OrderReport.id == FileLink.report_id)
        .where(FileLink.token_hash == _hash(raw), FileLink.expires_at > func.now()).with_for_update(of=FileLink))
    ).first()
    if row is None:
        raise _link_not_found()
    link, file, version = row
    link.uses += 1
    link.last_used_at = func.now()
    await db.flush()
    issuer_type = "LINK" if link.issued_to_actor_type == "PATIENT_LINK" else link.issued_to_actor_type
    await AuditService(db).record_read(
        actor_key_id=link.issued_key_id, actor_type=issuer_type,
        actor_user_id=None if link.issued_to.startswith("key:") else link.issued_to,
        action="report.downloaded", subject_type="order", subject_id=str(link.order_id),
        member_id=link.issued_member_id,
        detail={"order_id": link.order_id, "report_id": link.report_id, "link_id": link.id})
    return Download(file_id=file.id, object_key=file.object_key, wrapped_key=file.data_key_encrypted,
                    size_bytes=file.size_bytes, version=version)


# =========================================================================== usage (plan 07)


async def completed_orders(db: AsyncSession, lab_id: uuid.UUID, since: datetime | None = None,
                           until: datetime | None = None) -> list:
    """ORDER_COMPLETED usage events for one lab (design §9.3, ruling R4B-13): the single STATUS_CHANGED event to
    COMPLETED per order (terminal — it cannot repeat). Corrections are REPORT_CORRECTED events and never count."""
    query = (select(OrderEvent.order_id, OrderEvent.created_at).where(
        OrderEvent.lab_member_id == lab_id, OrderEvent.kind == EventKind.STATUS_CHANGED,
        OrderEvent.to_status == OrderStatus.COMPLETED).order_by(OrderEvent.created_at))
    if since is not None:
        query = query.where(OrderEvent.created_at >= since)
    if until is not None:
        query = query.where(OrderEvent.created_at < until)
    return list((await db.execute(query)).all())


__all__ = ["EventReason", "add_report", "completed_orders", "correct_report", "issue_download_link", "open_download",
           "results_out", "upload_file"]
