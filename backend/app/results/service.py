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
    OrderReportRepeat,
    OrderReportTest,
    OrderTestNotPerformed,
    ReportFile,
    ReportKind,
    ResultValue,
)
from app.results.schemas import (
    CorrectedMark,
    CorrectionIn,
    CriticalAlertOut,
    NotPerformedOut,
    PatientCorrectionOut,
    PatientReportOut,
    PatientResultsOut,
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


async def _loose_files(db: AsyncSession, lab_id: uuid.UUID, order_id: uuid.UUID) -> int:
    from sqlalchemy import exists
    return (await db.execute(select(func.count()).select_from(ReportFile).where(
        ReportFile.order_id == order_id, ReportFile.lab_member_id == lab_id,
        ReportFile.created_at > func.now() - func.make_interval(0, 0, 0, 1),
        ~exists(select(OrderReport.id).where(OrderReport.file_id == ReportFile.id))))).scalar_one()


def _closed() -> ApiError:
    return ApiError(409, "ORDER_CLOSED", "This order was closed because no test could be performed. The clinic can "
                    "place a new order.", None)


def _too_many_uploads() -> ApiError:
    return ApiError(429, "TOO_MANY_UPLOADS", "Too many files uploaded for this order and not attached to a report. "
                    "Attach the ones you uploaded, or try again tomorrow.", None)


async def check_upload(db: AsyncSession, caller: Any, order_id: uuid.UUID, content_length: str | None) -> Order:
    """Round 2 (security N-1): everything that can refuse an upload WITHOUT the body — a lab, holding this order,
    in a state that takes reports, a declared size within the cap, under the unattached-file cap — BEFORE the route
    reads up to 25 MiB. The route commits right after (no connection held while the body arrives)."""
    lab_orders.require_lab(caller)
    order = await lab_orders.lab_order(db, caller.member_id, order_id)
    if order.status == OrderStatus.CLOSED_NOT_PERFORMED:
        raise _closed()
    if order.status not in REPORTABLE | {OrderStatus.COMPLETED}:
        raise ApiError(409, "ORDER_STATE_CONFLICT", "A report can be uploaded once the sample has been collected",
                       None)
    if content_length is not None and content_length.isdigit() and int(content_length) > get_settings().REPORT_MAX_BYTES:
        raise ApiError(413, "REPORT_TOO_LARGE", "The report file is too large", None)
    if await _loose_files(db, caller.member_id, order.id) >= get_settings().REPORT_UNATTACHED_FILES_PER_ORDER_PER_DAY:
        raise _too_many_uploads()
    return order


async def upload_file(db: AsyncSession, caller: Any, order_id: uuid.UUID, body: bytes, content_type: str
                      ) -> ReportFile:
    """Validate the PDF (type, size, magic bytes, end marker — the route raised the body limit for this route only),
    encrypt it, store it, and record the row. The file is attached to a report by a second call (ruling R4B-4).
    Round 1 (M-2): at most ``REPORT_UNATTACHED_FILES_PER_ORDER_PER_DAY`` files not yet attached per lab and order —
    round 2 (data N-6): counted again and inserted under a per-(lab, order) advisory lock, so parallel uploads cannot
    pass the cap together (an upload refused there leaves an encrypted object with no row: NB-004)."""
    order = await check_upload(db, caller, order_id, None)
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
    from sqlalchemy import text as sql_text
    await db.execute(sql_text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                     {"k": f"uploads:{caller.member_id}:{order.id}"})
    if await _loose_files(db, caller.member_id, order.id) >= get_settings().REPORT_UNATTACHED_FILES_PER_ORDER_PER_DAY:
        raise _too_many_uploads()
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
    """The file must be this lab's, for this order, recent, and not yet used (the order row is locked: no race). The
    database holds the same rule (``fk_order_reports_file_order_lab``, round 1)."""
    file = (await db.execute(select(ReportFile).where(ReportFile.id == file_id).with_for_update())).scalar_one_or_none()
    if file is None or file.lab_member_id != caller.member_id or file.order_id != order.id:
        raise ApiError(404, "FILE_NOT_FOUND", "No uploaded file with this id for this order", "file_id")
    used = (await db.execute(select(OrderReport.id, OrderReport.version).where(OrderReport.file_id == file.id))
            ).first()
    if used is not None:
        # Round 1 (spec M-7): a retry whose first attempt worked is told so, with the report it made.
        raise ApiError(409, "FILE_ALREADY_USED", f"This file is already attached to report v{used.version} "
                       f"({used.id}): your earlier request succeeded. Read the order's results instead of sending it "
                       "again.", "file_id")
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


async def not_performed(db: AsyncSession, order_id: uuid.UUID) -> set[uuid.UUID]:
    """Tests marked not performed and not since reported (ruling D-4 clears a mark)."""
    return set((await db.execute(select(OrderTestNotPerformed.test_id).where(
        OrderTestNotPerformed.order_id == order_id, OrderTestNotPerformed.cleared_at.is_(None)))).scalars())


async def _covered(db: AsyncSession, order_id: uuid.UUID, codes: list[str]) -> list[uuid.UUID]:
    by_code = {code: test_id for test_id, code in await _items(db, order_id)}
    missing = [c for c in codes if c not in by_code]
    if missing:
        raise ApiError(422, "TEST_NOT_ON_ORDER", f"{', '.join(missing)} is not on this order", "tests")
    return [by_code[c] for c in codes]


@dataclass(frozen=True)
class _Value:
    data: ValueIn
    test_id: uuid.UUID
    covered_test_id: uuid.UUID
    loinc_code: str | None


async def _values(db: AsyncSession, caller: Any, values: list[ValueIn], covered: list[uuid.UUID],
                  required: list[uuid.UUID] | None = None) -> list[_Value]:
    """Each value belongs to a covered test (itself or one of its panel components); text fields refuse phone and
    Aadhaar numbers (``unit`` too, round 1 M-1); lab software (an API key) must send at least one value per NEWLY
    reported test (``required``, default all covered — ruling R4B-6)."""
    for i, v in enumerate(values):
        for name in ("analyte", "value_text", "reference_text", "comment", "unit"):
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
            raise ApiError(422, "VALUE_NOT_FOR_REPORTED_TEST", f"{v.test_code} is not part of a test this report "
                           "covers", f"values.{i}.test_code")
        key = (v.test_code, (v.analyte or "").lower())
        if key in seen:
            raise ApiError(422, "DUPLICATE_VALUE", f"{v.test_code} (and analyte) appears twice", f"values.{i}")
        seen.add(key)
        loinc = v.loinc_code or (None if v.analyte else test.loinc_code)
        out.append(_Value(v, test.id, test.id if test.id in covered else component_of[test.id], loinc))
    need = set(covered if required is None else required)
    if caller.key_id is not None and not need <= {v.covered_test_id for v in out}:
        raise ApiError(422, "VALUES_EXPECTED", "Lab software sends at least one value for every test it reports "
                       "(a text value is fine for a narrative test)", "values")
    return out


def _dec(value) -> Any:
    return None if value is None else value.normalize()


def _canon_in(v: _Value) -> tuple:
    """Round 2 (data N-10): the LOINC code an EHR files the value under is part of the value."""
    d = v.data
    return (_dec(d.value_quantity), d.comparator, d.value_text, d.unit, _dec(d.reference_low), _dec(d.reference_high),
            d.reference_text, d.flag, v.loinc_code)


def _canon_row(r: ResultValue) -> tuple:
    return (_dec(r.value_quantity), r.comparator, r.value_text, r.unit, _dec(r.reference_low), _dec(r.reference_high),
            r.reference_text, r.flag, r.loinc_code)


async def _check_repeats(db: AsyncSession, order: Order, repeated: list[uuid.UUID], values: list[_Value]
                         ) -> set[uuid.UUID]:
    """Ruling O-3: a cumulative report may repeat already-reported tests; a repeated value must be IDENTICAL to the
    current one (13.5 = 13.50). A difference is a change: refused, naming the analyte, pointing to a correction.
    Round 2 (data N-10): compared per analyte — one sent but different "differs", one not sent "is missing", one the
    earlier report did not have "was not in". Returns the repeated tests whose current values are critical."""
    codes = {r.id: r.code for r in (await db.execute(select(CatalogueTest.id, CatalogueTest.code))).all()}
    critical_repeats: set[uuid.UUID] = set()
    for test_id in repeated:
        holder = (await db.execute(select(OrderReport.id, OrderReport.version).join(
            OrderReportTest, OrderReportTest.report_id == OrderReport.id).where(
            OrderReportTest.order_id == order.id, OrderReportTest.test_id == test_id,
            OrderReportTest.current.is_(True)))).one()
        rows = list((await db.execute(select(ResultValue).where(
            ResultValue.report_id == holder.id, ResultValue.covered_test_id == test_id))).scalars())
        if any(r.flag in CRITICAL_FLAGS for r in rows):
            critical_repeats.add(test_id)
        sent = {(v.test_id, (v.data.analyte or "").lower()): v for v in values if v.covered_test_id == test_id}
        if not sent:
            continue        # values for a repeated test are optional; when sent they must match
        stored = {(r.test_id, (r.analyte or "").lower()): r for r in rows}

        def name(key):
            return codes[key[0]] + (f" ({key[1]})" if key[1] else "")
        differs = sorted(name(k) for k in sent.keys() & stored.keys() if _canon_in(sent[k]) != _canon_row(stored[k]))
        missing = sorted(name(k) for k in stored.keys() - sent.keys())
        extra = sorted(name(k) for k in sent.keys() - stored.keys())
        if differs or missing or extra:
            parts = ([f"{', '.join(differs)} differs from report v{holder.version}"] if differs else []) + \
                ([f"{', '.join(missing)} is missing from the repeated values"] if missing else []) + \
                ([f"{', '.join(extra)} was not in report v{holder.version}"] if extra else [])
            raise ApiError(409, "VALUE_DIFFERS", "; ".join(parts) + f". A repeated test must match report "
                           f"v{holder.version} exactly; to change a reported result, send a correction of report "
                           f"v{holder.version}.", "values")
    return critical_repeats


async def _next_version(db: AsyncSession, order_id: uuid.UUID) -> int:
    return (await db.execute(select(func.coalesce(func.max(OrderReport.version), 0)).where(
        OrderReport.order_id == order_id))).scalar_one() + 1


async def _write(db: AsyncSession, caller: Any, order: Order, file: ReportFile, *, covered: list[uuid.UUID],
                 values: list[_Value], data: ReportIn | CorrectionIn, kind: ReportKind, completes: bool,
                 corrects: OrderReport | None = None, repeated: list[uuid.UUID] = (),
                 clear_marks: set[uuid.UUID] = frozenset(), critical: bool | None = None) -> OrderReport:
    critical = (data.critical or any(v.data.flag in CRITICAL_FLAGS for v in values)) if critical is None else critical
    actor = orders.member_actor(caller)
    report = OrderReport(order_id=order.id, send_id=order.current_send_id, lab_member_id=caller.member_id,
                         version=await _next_version(db, order.id), file_id=file.id, kind=kind,
                         corrects_report_id=corrects.id if corrects else None,
                         correction_reason=getattr(data, "reason", None) if corrects else None,
                         correction_note=getattr(data, "note", None) if corrects else None,
                         critical_ticked=data.critical and critical, critical=critical, completes_order=completes,
                         comment=data.comment, created_by_actor_type=caller.actor_type,
                         created_by=actor_handle(caller), door=actor.door)
    db.add(report)
    await db.flush()
    if corrects is not None:
        # The old report is superseded FIRST (the database lets its tests stop being current only then — round 2,
        # security N-5), then its tests stop being current, then the new ones are written.
        corrects.superseded_at = func.now()
        corrects.superseded_by_report_id = report.id
        await db.flush()
        await db.execute(update(OrderReportTest).where(OrderReportTest.report_id == corrects.id)
                         .values(current=False))
    if clear_marks:
        # Ruling D-4: the test was marked not performed; this report clears the mark (once, by this report).
        await db.execute(update(OrderTestNotPerformed).where(
            OrderTestNotPerformed.order_id == order.id, OrderTestNotPerformed.test_id.in_(clear_marks),
            OrderTestNotPerformed.cleared_at.is_(None)).values(cleared_at=func.now(), cleared_by_report_id=report.id))
    db.add_all([OrderReportTest(report_id=report.id, order_id=order.id, test_id=t) for t in covered])
    db.add_all([OrderReportRepeat(report_id=report.id, order_id=order.id, test_id=t) for t in repeated])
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


def open_alert_conditions() -> list:
    """An alert is OPEN while unacknowledged and its report not withdrawn (round 2, ruling D-3: a report entered in
    error — another patient's value — stops paging this order's doctor)."""
    from sqlalchemy import exists
    return [CriticalAlert.acknowledged_at.is_(None),
            ~exists(select(OrderReport.id).where(OrderReport.id == CriticalAlert.report_id,
                                                 OrderReport.withdrawn_at.is_not(None)))]


async def has_open_alert(db: AsyncSession, order_id: uuid.UUID) -> bool:
    return (await db.execute(select(CriticalAlert.id).where(CriticalAlert.order_id == order_id,
                                                            *open_alert_conditions()).limit(1))).first() is not None


def _restart_stall_clock(order: Order) -> None:
    """Round 1 (data I-2): progress without a status change (a later partial report, a test not performed; a new
    sample in ``orders.lab``) restarts the result-stall wait; a status change restarts it by itself."""
    order.result_progress_at = func.now()
    order.stall_alerted_at = None


#: The flags this module owns after the sample (ruling D-7). Others (04A's, before the sample) are left alone.
RESULT_FLAGS = frozenset({Attention.CRITICAL_RESULT, Attention.REPORT_CORRECTED, Attention.REPORT_WITHDRAWN,
                          Attention.TIMER_FAILED, Attention.REPORT_OVERDUE, Attention.RECOLLECTION_NEEDED,
                          Attention.TEST_NOT_PERFORMED})


async def recompute_attention(db: AsyncSession, order: Order) -> None:
    """Ruling D-7 (round 2): ONE attention slot, recomputed from the order's state — never cleared blindly.
    Priority: CRITICAL (an open alert) → CORRECTED / WITHDRAWN (the later one; until the clinic reviews the results
    or acknowledges) → TIMER_FAILED (while poisoned) → OVERDUE (stall alerted, status reportable) → RECOLLECTION (until
    the new sample is collected) / NOT_PERFORMED (the later one; until reviewed, while a mark stands) → whatever
    flag from before the sample was there (04A owns those) → none."""
    await db.flush()
    await db.refresh(order, attribute_names=["stall_alerted_at", "timer_failures", "status", "results_reviewed_seq"])
    reviewed = order.results_reviewed_seq or 0
    if await has_open_alert(db, order.id):
        order.attention = Attention.CRITICAL_RESULT
        return
    rows = (await db.execute(select(OrderEvent.kind, OrderEvent.reason, OrderEvent.to_status,
                                    func.max(OrderEvent.seq)).where(OrderEvent.order_id == order.id)
                             .group_by(OrderEvent.kind, OrderEvent.reason, OrderEvent.to_status))).all()
    last: dict = {}
    for kind, reason, to_status, seq in rows:
        if kind == EventKind.RECOLLECTION_REQUESTED or reason == EventReason.RECOLLECTION_NEEDED:
            key = "RECOLLECTION"
        elif kind == EventKind.SAMPLE_RECOLLECTED or (kind == EventKind.STATUS_CHANGED
                                                      and to_status == OrderStatus.SAMPLE_COLLECTED):
            key = "SAMPLE"
        else:
            key = kind
        last[key] = max(last.get(key, 0), seq)
    reviewable = [(last[k], flag) for k, flag in ((EventKind.REPORT_CORRECTED, Attention.REPORT_CORRECTED),
                                                  (EventKind.REPORT_WITHDRAWN, Attention.REPORT_WITHDRAWN))
                  if last.get(k, 0) > reviewed]
    if reviewable:
        order.attention = max(reviewable)[1]
        return
    if order.timer_failures >= get_settings().TIMER_MAX_FAILURES:
        order.attention = Attention.TIMER_FAILED
        return
    if order.stall_alerted_at is not None and order.status in REPORTABLE:
        order.attention = Attention.REPORT_OVERDUE
        return
    low = []
    if last.get("RECOLLECTION", 0) > last.get("SAMPLE", 0):
        low.append((last["RECOLLECTION"], Attention.RECOLLECTION_NEEDED))
    if last.get(EventKind.TEST_NOT_PERFORMED, 0) > reviewed and await not_performed(db, order.id):
        low.append((last[EventKind.TEST_NOT_PERFORMED], Attention.TEST_NOT_PERFORMED))
    if low:
        order.attention = max(low)[1]
    elif order.attention in RESULT_FLAGS:
        order.attention = None


async def mark_reviewed(db: AsyncSession, order_id: uuid.UUID) -> None:
    """Ruling D-7: the clinic side read the results (or acknowledged): "corrected", "withdrawn" and "not performed"
    flags are answered. Takes the order's row lock (the caller holds no other lock)."""
    order = await orders.lock_order(db, order_id)
    await db.refresh(order, attribute_names=["event_seq"])
    if (order.results_reviewed_seq or 0) < order.event_seq:
        order.results_reviewed_seq = order.event_seq
        await db.flush()
        await recompute_attention(db, order)
        await db.flush()


async def _after_report(db: AsyncSession, caller: Any, order: Order, lab: Member, report: OrderReport,
                        *, raise_alert: bool | None = None) -> None:
    """Critical alert, the clinic's flag, the patient's RESULT link, a waiting ABHA publish — in this transaction."""
    from app.results import abha, critical
    actor = orders.member_actor(caller)
    if report.critical if raise_alert is None else raise_alert:
        await critical.raise_alert(db, order, report, lab=lab, actor=actor)
    await recompute_attention(db, order)
    await db.flush()
    if report.kind == ReportKind.CORRECTION:
        await orders.message_patient(db, order, MessageTemplate.RESULT_CORRECTED, lab=lab)
    else:
        await orders.message_patient(db, order, MessageTemplate.RESULT_READY, lab=lab,
                                     complete=order.status == OrderStatus.COMPLETED,
                                     some_not_done=bool(await not_performed(db, order.id)))
    await abha.queue_publish_if_agreed(db, order, [report.id])


async def add_report(db: AsyncSession, caller: Any, order_id: uuid.UUID, data: ReportIn
                     ) -> tuple[OrderReport, list[str]]:
    """Returns the report and the tests it REPEATED (ruling O-3: identical values of already-reported tests in a
    cumulative report; checked, recorded in ``order_report_repeats``, not stored again).
    Round 2: a test marked not performed may still be reported — the report clears the mark (ruling D-4), even in a
    COMPLETED order (which stays completed); a CLOSED_NOT_PERFORMED order is closed."""
    orders.refuse_identifiers_in_text(data.comment, "comment")
    order, lab = await _locked_at_lab(db, caller, order_id)
    if order.status == OrderStatus.CLOSED_NOT_PERFORMED:
        raise _closed()
    if order.status not in REPORTABLE | {OrderStatus.COMPLETED}:
        raise ApiError(409, "ORDER_STATE_CONFLICT", "A report can be added once the sample has been collected", None)
    file = await _claim_file(db, caller, order, data.file_id)
    requested = await _covered(db, order.id, list(data.tests))
    items = await _items(db, order.id)
    code_of = dict(items)
    skipped = await not_performed(db, order.id)
    current = await current_coverage(db, order.id)
    repeated = [t for t in requested if t in current]
    covered = [t for t in requested if t not in current]
    clear_marks = {t for t in covered if t in skipped}
    if order.status == OrderStatus.COMPLETED and (not covered or set(covered) - clear_marks):
        raise ApiError(409, "CORRECTION_REQUIRED", "Every test is reported; send a correction of a report instead",
                       None)
    if not covered:
        raise ApiError(409, "NOTHING_NEW", "Every test in this report was already reported; to change a result, send "
                       "a correction of its report", "tests")
    values = await _values(db, caller, data.values, requested, required=covered)
    critical_repeats = await _check_repeats(db, order, repeated, values)
    values = [v for v in values if v.covered_test_id not in set(repeated)]
    new_critical = any(v.data.flag in CRITICAL_FLAGS for v in values)
    # Data N-11: the tick on a cumulative report that repeats an already-critical value (identical, so already
    # alerted) is not a new critical result; a newly reported value flagged critical always is.
    critical = new_critical or (data.critical and not critical_repeats)
    completes = (current | set(covered) | (skipped - clear_marks)) == {t for t, _c in items}
    report = await _write(db, caller, order, file, covered=covered, values=values, data=data,
                          kind=ReportKind.ORIGINAL, completes=completes, repeated=repeated, clear_marks=clear_marks,
                          critical=critical or bool(critical_repeats and data.critical))
    actor = orders.member_actor(caller)
    before = order.status
    if order.status in (OrderStatus.SAMPLE_COLLECTED, OrderStatus.IN_TESTING):
        await orders.transition(db, order, OrderStatus.REPORT_READY, actor=actor, lab_id=lab.id, report_id=report.id)
    if completes and order.status == OrderStatus.REPORT_READY:
        await orders.transition(db, order, OrderStatus.COMPLETED, actor=actor, lab_id=lab.id, report_id=report.id)
    if order.status == before:
        _restart_stall_clock(order)     # a later partial report: the wait for the rest starts again (data I-2)
    await orders.record_event(db, order, kind=EventKind.REPORT_ADDED, from_status=order.status,
                              to_status=order.status, actor=actor, send_id=order.current_send_id, lab_id=lab.id,
                              report_id=report.id)
    if clear_marks:
        await orders.record_event(db, order, kind=EventKind.NOT_PERFORMED_CLEARED, from_status=order.status,
                                  to_status=order.status, actor=actor, send_id=order.current_send_id, lab_id=lab.id,
                                  report_id=report.id)
        for test_id in sorted(clear_marks):
            await record_for(db, caller, action="test.not_performed_cleared", subject_type="order",
                             subject_id=order.id, member_id=caller.member_id,
                             detail={"order_id": order.id, "test_id": test_id, "report_id": report.id})
    await _after_report(db, caller, order, lab, report, raise_alert=critical)
    return report, [code_of[t] for t in repeated]


async def mark_not_performed(db: AsyncSession, caller: Any, order_id: uuid.UUID, code: str, reason: Any,
                             note: str | None) -> Order:
    """Ruling O-1, widened by D-5 (round 2): the lab could not perform a pending test (reason + its own words), whether
    or not anything was reported. When every test is reported or not performed the order ends: COMPLETED if at least
    one test was reported, else CLOSED_NOT_PERFORMED (terminal, not billable; patient and doctor told). The doctor is
    told every time (flag, event, webhook)."""
    orders.refuse_identifiers_in_text(note, "note")
    order, lab = await _locked_at_lab(db, caller, order_id)
    if order.status not in REPORTABLE:
        raise ApiError(409, "ORDER_STATE_CONFLICT", "Only an order with a sample and tests still pending can have a "
                       "test marked not performed", None)
    items = await _items(db, order.id)
    test_id = next((t for t, c in items if c == code), None)
    if test_id is None:
        raise ApiError(422, "TEST_NOT_ON_ORDER", f"{code} is not on this order", "code")
    current = await current_coverage(db, order.id)
    if test_id in current:
        raise ApiError(409, "TEST_ALREADY_REPORTED", f"{code} was already reported; send a correction of its report "
                       "instead", "code")
    skipped = await not_performed(db, order.id)
    if test_id in skipped:
        raise ApiError(409, "TEST_NOT_PERFORMED", f"{code} is already marked not performed", "code")
    db.add(OrderTestNotPerformed(order_id=order.id, test_id=test_id, send_id=order.current_send_id,
                                 lab_member_id=lab.id, reason=reason, note=note,
                                 recorded_by_actor_type=caller.actor_type, recorded_by=actor_handle(caller)))
    await db.flush()
    await record_for(db, caller, action="test.not_performed", subject_type="order", subject_id=order.id,
                     member_id=caller.member_id,
                     detail={"order_id": order.id, "test_id": test_id, "reason": reason.value})
    done = (current | skipped | {test_id}) == {t for t, _c in items}
    actor = orders.member_actor(caller)
    if done and current:
        await orders.transition(db, order, OrderStatus.COMPLETED, actor=actor, lab_id=lab.id)
    elif done:
        await orders.transition(db, order, OrderStatus.CLOSED_NOT_PERFORMED, actor=actor, lab_id=lab.id)
    else:
        _restart_stall_clock(order)
    await db.flush()
    await orders.record_event(db, order, kind=EventKind.TEST_NOT_PERFORMED, from_status=order.status,
                              to_status=order.status, actor=actor, send_id=order.current_send_id, lab_id=lab.id)
    await recompute_attention(db, order)
    await db.flush()
    if order.status == OrderStatus.COMPLETED:
        await orders.message_patient(db, order, MessageTemplate.RESULT_READY, lab=lab, complete=True,
                                     some_not_done=True)
    elif order.status == OrderStatus.CLOSED_NOT_PERFORMED:
        await orders.message_patient(db, order, MessageTemplate.RESULT_NOT_PERFORMED, lab=lab)
    return order


async def _report_for_change(db: AsyncSession, caller: Any, order: Order, report_id: uuid.UUID) -> OrderReport:
    old = (await db.execute(select(OrderReport).where(OrderReport.id == report_id, OrderReport.order_id == order.id)
                            .with_for_update())).scalar_one_or_none()
    if old is None or old.lab_member_id != caller.member_id:
        raise ApiError(404, "REPORT_NOT_FOUND", "No report with this id on this order", "report_id")
    if old.withdrawn_at is not None:
        raise ApiError(409, "REPORT_WITHDRAWN", f"Report v{old.version} was withdrawn as entered in error", None)
    if old.superseded_at is not None:
        raise ApiError(409, "REPORT_NOT_CURRENT", f"Report v{old.version} was already corrected; correct the newer "
                       "one", None)
    return old


async def correct_report(db: AsyncSession, caller: Any, order_id: uuid.UUID, report_id: uuid.UUID,
                         data: CorrectionIn) -> OrderReport:
    orders.refuse_identifiers_in_text(data.comment, "comment")
    orders.refuse_identifiers_in_text(data.note, "note")
    order, lab = await _locked_at_lab(db, caller, order_id)
    if order.status not in (OrderStatus.REPORT_READY, OrderStatus.COMPLETED):
        raise ApiError(409, "ORDER_STATE_CONFLICT", "Only a reported order can have a corrected report", None)
    old = await _report_for_change(db, caller, order, report_id)
    old_tests = list((await db.execute(select(OrderReportTest.test_id).where(OrderReportTest.report_id == old.id))
                      ).scalars())
    covered = await _covered(db, order.id, list(data.tests)) if data.tests else old_tests
    if set(covered) != set(old_tests):
        raise ApiError(422, "CORRECTION_MUST_COVER_SAME_TESTS", f"A corrected report covers the same tests as report "
                       f"v{old.version}", "tests")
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


async def withdraw_report(db: AsyncSession, caller: Any, order_id: uuid.UUID, report_id: uuid.UUID, reason: Any,
                          note: str | None) -> Order:
    """Ruling D-3 (round 2): "withdraw — entered in error". The report stays in the history for the clinic and the lab
    (WITHDRAWN, with the reason), its tests go back to pending, the patient never sees it again and it is never
    published to ABHA; the doctor and the sender get REPORT_WITHDRAWN. With no current report left the order goes back
    to IN_TESTING; a completed order with tests pending again goes back to REPORT_READY (the transition table). Usage
    stays the FIRST completion (``completed_orders``)."""
    orders.refuse_identifiers_in_text(note, "note")
    order, lab = await _locked_at_lab(db, caller, order_id)
    if order.status not in (OrderStatus.REPORT_READY, OrderStatus.COMPLETED):
        raise ApiError(409, "ORDER_STATE_CONFLICT", "Only a reported order can have a report withdrawn", None)
    report = await _report_for_change(db, caller, order, report_id)
    report.withdrawn_at = func.now()
    report.withdrawal_reason = reason
    report.withdrawal_note = note
    report.withdrawn_by_actor_type = caller.actor_type
    report.withdrawn_by = actor_handle(caller)
    await db.flush()
    await db.execute(update(OrderReportTest).where(OrderReportTest.report_id == report.id).values(current=False))
    await db.flush()
    await record_for(db, caller, action="report.withdrawn", subject_type="order", subject_id=order.id,
                     member_id=caller.member_id,
                     detail={"order_id": order.id, "report_id": report.id, "reason": reason.value})
    actor = orders.member_actor(caller)
    target = OrderStatus.REPORT_READY if await current_coverage(db, order.id) else OrderStatus.IN_TESTING
    if order.status != target:
        await orders.transition(db, order, target, actor=actor, lab_id=lab.id, report_id=report.id)
    else:
        _restart_stall_clock(order)
    await orders.record_event(db, order, kind=EventKind.REPORT_WITHDRAWN, from_status=order.status,
                              to_status=order.status, actor=actor, send_id=order.current_send_id, lab_id=lab.id,
                              report_id=report.id)
    await recompute_attention(db, order)
    await db.flush()
    await orders.message_patient(db, order, MessageTemplate.RESULT_WITHDRAWN, lab=lab)
    return order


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
    repeats: dict = {i: [] for i in ids}
    for report_id, test_id, code in (await db.execute(
            select(OrderReportRepeat.report_id, OrderReportRepeat.test_id, CatalogueTest.code)
            .join(CatalogueTest, CatalogueTest.id == OrderReportRepeat.test_id)
            .join(OrderItem, (OrderItem.order_id == OrderReportRepeat.order_id)
                  & (OrderItem.test_id == OrderReportRepeat.test_id))
            .where(OrderReportRepeat.report_id.in_(ids)).order_by(OrderItem.position))).all():
        repeats[report_id].append((test_id, code))
    # Round 2 (data N-2): corrections of a test, newest version first (withdrawn ones never count).
    corrections: dict = {}
    by_id = {r.id: r for r in reports}
    for report_id, test_id in (await db.execute(select(OrderReportTest.report_id, OrderReportTest.test_id).where(
            OrderReportTest.report_id.in_([r.id for r in reports if r.kind == ReportKind.CORRECTION
                                           and r.withdrawn_at is None])))).all():
        corrections.setdefault(test_id, []).append(by_id[report_id])

    def marks(r: OrderReport) -> list[CorrectedMark]:
        out = []
        for test_id, code in repeats[r.id]:
            later = [c for c in corrections.get(test_id, []) if c.version > r.version]
            if later:
                newest = max(later, key=lambda c: c.version)
                out.append(CorrectedMark(test=code, corrected_on=newest.created_at, correction_report_id=newest.id))
        return out

    def status(r: OrderReport) -> str:
        return "WITHDRAWN" if r.withdrawn_at is not None else "SUPERSEDED" if r.superseded_at is not None \
            else "CURRENT"
    from app.orders.schemas import LabRef
    return [ReportOut(id=r.id, version=r.version, kind=r.kind, status=status(r), tests=tests[r.id],
                      file_id=r.file_id, size_bytes=sizes[r.file_id], critical=r.critical,
                      critical_ticked=r.critical_ticked, completes_order=r.completes_order, comment=r.comment,
                      corrects_report_id=r.corrects_report_id, correction_reason=r.correction_reason,
                      correction_note=r.correction_note, superseded_at=r.superseded_at,
                      superseded_by_report_id=r.superseded_by_report_id,
                      lab=LabRef(id=r.lab_member_id, name=names.get(r.lab_member_id, "")), created_at=r.created_at,
                      values=values[r.id], repeated_tests=[c for _t, c in repeats[r.id]],
                      corrected_later=marks(r) if status(r) == "CURRENT" else [], withdrawn_at=r.withdrawn_at,
                      withdrawal_reason=r.withdrawal_reason, withdrawal_note=r.withdrawal_note) for r in reports]


async def coverage_codes(db: AsyncSession, order_id: uuid.UUID) -> tuple[list[str], list[str]]:
    """(reported, pending) catalogue codes in the order's own order; a test not performed is neither (O-1)."""
    current = await current_coverage(db, order_id)
    skipped = await not_performed(db, order_id)
    items = await _items(db, order_id)
    return ([c for t, c in items if t in current],
            [c for t, c in items if t not in current and t not in skipped])


async def not_performed_out(db: AsyncSession, order_id: uuid.UUID) -> list[NotPerformedOut]:
    return [NotPerformedOut(code=code, reason=row.reason, note=row.note, at=row.created_at) for row, code in (
        await db.execute(select(OrderTestNotPerformed, CatalogueTest.code)
                         .join(CatalogueTest, CatalogueTest.id == OrderTestNotPerformed.test_id)
                         .where(OrderTestNotPerformed.order_id == order_id,
                                OrderTestNotPerformed.cleared_at.is_(None))
                         .order_by(OrderTestNotPerformed.created_at))).all()]


def alert_out(a: CriticalAlert) -> CriticalAlertOut:
    return CriticalAlertOut(id=a.id, report_id=a.report_id, raised_at=a.raised_at, escalate_due_at=a.escalate_due_at,
                            escalated_at=a.escalated_at, acknowledged_at=a.acknowledged_at,
                            acknowledged_role=a.acknowledged_role, escalated_to=a.escalated_to,
                            escalation_reached_nobody=a.unreached_at is not None and a.escalated_at is None
                            and a.acknowledged_at is None)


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
                      tests_not_performed=await not_performed_out(db, order.id),
                      complete=order.status == OrderStatus.COMPLETED, reports=await report_outs(db, order.id),
                      critical_alerts=[alert_out(a) for a in await alerts_of(db, order.id)])


SEEK_CARE = "If you feel unwell, seek care now."
CRITICAL_NOTICE_DOCTOR = "Your doctor has been alerted about a result that needs attention. " + SEEK_CARE


async def _critical_notice(db: AsyncSession, order: Order) -> str:
    """Ruling D-2 (round 2): "your doctor has been alerted" only when a doctor channel was actually used (the doctor
    texted, the sender's or clinic's software told, or the escalation reached someone); otherwise the plain "contact
    your doctor today" with the lab's phone. Always the seek-care line."""
    from app.results.models import ContactKind, ContactOutcome, CriticalAlertContact
    alerted = order.doctor_id is not None and (await db.execute(
        select(CriticalAlert.id).where(CriticalAlert.order_id == order.id).where(
            (CriticalAlert.doctor_texted.is_(True)) | (CriticalAlert.webhook_notified.is_(True))
            | (CriticalAlert.escalated_at.is_not(None)) | CriticalAlert.id.in_(
                select(CriticalAlertContact.alert_id).where(
                    CriticalAlertContact.kind == ContactKind.DOCTOR_REMINDER,
                    CriticalAlertContact.outcome == ContactOutcome.QUEUED))).limit(1))).first() is not None
    if alerted:
        return CRITICAL_NOTICE_DOCTOR
    from app.messaging import templates
    from app.security import crypto
    lab = await db.get(Member, order.lab_member_id) if order.lab_member_id else None
    lab_name = templates.lab_name(lab.legal_name if lab else None)
    phone = None
    if lab is not None and lab.contact_phone_encrypted and lab.contact_channel is not None \
            and lab.contact_channel.is_phone:
        phone = crypto.decrypt(lab.contact_phone_encrypted)
    call = f" You can call {lab_name} on {phone}." if phone else ""
    return f"One result needs a doctor's attention soon. Please contact your doctor today.{call} {SEEK_CARE}"


async def patient_results_out(db: AsyncSession, order: Order) -> PatientResultsOut:
    """Rulings O-2 and O-6 (review round 1, spec I-2/I-5): the patient's OWN model — only the CURRENT version of each
    report (a corrected one says when and why), their values and the lab's flags, a plain notice when a result is
    critical; never superseded files, never the clinic's alert timeline."""
    reported, pending = await coverage_codes(db, order.id)
    current = [r for r in await report_outs(db, order.id) if r.status == "CURRENT"]
    reports = [PatientReportOut(
        id=r.id, version=r.version, tests=r.tests, critical=r.critical, comment=r.comment, created_at=r.created_at,
        values=r.values, correction=PatientCorrectionOut(corrected_on=r.created_at, reason=r.correction_reason,
                                                         note=r.correction_note)
        if r.corrects_report_id is not None else None, corrected_later=r.corrected_later) for r in current]
    notice = None
    if any(r.critical for r in current) or await has_open_alert(db, order.id):
        notice = await _critical_notice(db, order)
    return PatientResultsOut(order_id=order.id, status=order.status, tests_reported=reported, tests_pending=pending,
                             tests_not_performed=[t.code for t in await not_performed_out(db, order.id)],
                             complete=order.status == OrderStatus.COMPLETED, reports=reports, critical_notice=notice)


async def results_summary(db: AsyncSession, order: Order) -> ResultsSummary:
    reported, pending = await coverage_codes(db, order.id)
    rows = (await db.execute(select(OrderReport.id, OrderReport.superseded_at, OrderReport.withdrawn_at).where(
        OrderReport.order_id == order.id).order_by(OrderReport.version))).all()
    return ResultsSummary(tests_reported=reported, tests_pending=pending, report_count=len(rows),
                          current_report_ids=[r.id for r in rows if r.superseded_at is None
                                              and r.withdrawn_at is None])


async def record_patient_results_view(db: AsyncSession, patient: Any, order: Order) -> None:
    """The patient's own reads are audited too, as the link (ids only)."""
    await AuditService(db).record_read(
        actor_key_id=None, actor_type="LINK", actor_user_id=f"patient_link:{patient.link_id}",
        action="order.results_viewed", subject_type="order", subject_id=str(order.id), member_id=None,
        detail={"order_id": order.id})


async def record_results_view(db: AsyncSession, caller: Any, order: Order) -> None:
    """Audited; and when the CLINIC side reads (doctor, staff, the clinic's key or its EHR — never the lab), the
    "corrected", "withdrawn" and "not performed" flags are answered (ruling D-7)."""
    await AuditService(db).record_read(
        actor_key_id=caller.key_id, actor_type=caller.actor_type, actor_user_id=caller.actor_user_id,
        action="order.results_viewed", subject_type="order", subject_id=str(order.id), member_id=caller.member_id,
        detail={"order_id": order.id})
    if caller.member_id is not None and caller.member_id != order.lab_member_id:
        await mark_reviewed(db, order.id)


async def report_of(db: AsyncSession, order_id: uuid.UUID, report_id: uuid.UUID, *, current_only: bool = False
                    ) -> OrderReport:
    """``current_only``: the patient never gets a superseded file (ruling O-2)."""
    report = (await db.execute(select(OrderReport).where(OrderReport.id == report_id,
                                                         OrderReport.order_id == order_id))).scalar_one_or_none()
    if report is None or (current_only and (report.superseded_at is not None or report.withdrawn_at is not None)):
        raise ApiError(404, "REPORT_NOT_FOUND", "No report with this id on this order", "report_id")
    return report


# =========================================================================== download links (ruling R4B-3)


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Issuer:
    """Who a download link is issued to (and who the download is audited as) — re-checked at download (round 1,
    security I-2): the key still active, the app still authorised, the membership not revoked, the patient's link and
    session still valid."""
    actor_type: str            # API_KEY / DASHBOARD_USER / PATIENT_LINK
    actor: str
    key_id: uuid.UUID | None
    member_id: uuid.UUID | None
    actor_user_id: str | None
    patient_session_id: uuid.UUID | None = None
    membership_id: uuid.UUID | None = None
    session_id: uuid.UUID | None = None

    @property
    def audit_type(self) -> str:
        return "LINK" if self.actor_type == "PATIENT_LINK" else self.actor_type


def member_issuer(caller: Any) -> Issuer:
    return Issuer(caller.actor_type, actor_handle(caller), caller.key_id, caller.member_id, caller.actor_user_id,
                  membership_id=getattr(caller, "membership_id", None), session_id=getattr(caller, "session_id", None))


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
                    issued_member_id=issuer.member_id, issued_membership_id=issuer.membership_id,
                    issued_session_id=issuer.session_id, patient_session_id=issuer.patient_session_id)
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
    link_id: uuid.UUID
    file_id: uuid.UUID
    object_key: str
    wrapped_key: str
    size_bytes: int
    version: int


def _link_not_found() -> ApiError:
    return ApiError(404, "LINK_NOT_FOUND", "This download link is not valid. It may have expired; open the report "
                                           "again to get a new one.", None)


async def _member_caller_now(db: AsyncSession, link: FileLink) -> Any | None:
    """Round 2 (security N-2): the caller who asked, rebuilt as it would authenticate NOW — the key still active, or the
    dashboard session still signed in with its membership live and the person active. None: no longer allowed."""
    from app.auth.deps import Caller
    from app.auth.models import ApiKey
    from app.people.models import Membership, User, UserSession
    member = await db.get(Member, link.issued_member_id)
    if member is None:
        return None
    if link.issued_key_id is not None:
        key = await db.get(ApiKey, link.issued_key_id)
        if key is None or not key.is_active or key.member_id != member.id:
            return None
        return Caller(key_id=key.id, role=key.role, member_id=member.id, member_kind=member.kind,
                      verification_status=member.verification_status, actor_user_id=None, actor_type="API_KEY")
    if link.issued_membership_id is None or link.issued_session_id is None:
        return None
    row = (await db.execute(
        select(Membership, User).join(User, User.id == Membership.user_id)
        .join(UserSession, UserSession.user_id == User.id)
        .where(Membership.id == link.issued_membership_id, Membership.member_id == member.id,
               Membership.revoked_at.is_(None), Membership.activated_at.is_not(None), User.is_active.is_(True),
               UserSession.id == link.issued_session_id, UserSession.revoked_at.is_(None),
               UserSession.expires_at > func.now()))).first()
    if row is None:
        return None
    membership, user = row
    from app.auth.models import KeyRole
    return Caller(key_id=None, role=KeyRole.MEMBER, member_id=member.id, member_kind=member.kind,
                  verification_status=member.verification_status, actor_user_id=str(user.id),
                  actor_type="DASHBOARD_USER", user_id=user.id, membership_id=membership.id,
                  user_role=membership.role.value, session_id=link.issued_session_id)


async def _issuer_still_allowed(db: AsyncSession, link: FileLink, report: OrderReport) -> bool:
    """Round 1 (security I-2) + round 2 (security N-2): whoever asked must still be allowed NOW, by the SAME checks as
    the results page — the credential (key, session, membership, person), then the order's visibility for that caller
    (the clinic's doctor-visibility setting, the doctor's record still active and linked, an app's authorisation, the
    order still at the lab). A patient: the session and link still live, and never a superseded or withdrawn file."""
    from app.members.models import MemberKind
    from app.orders.models import PatientLink, PatientSession
    from app.orders.patients import link_opens
    if link.issued_member_id is not None:
        caller = await _member_caller_now(db, link)
        if caller is None:
            return False
        try:
            if caller.member_kind == MemberKind.LAB:
                await lab_orders.lab_order(db, caller.member_id, link.order_id)
            else:
                await orders.visible_order(db, caller, link.order_id)
        except ApiError:
            return False
        return True
    if link.patient_session_id is not None:
        alive = (await db.execute(
            select(PatientSession.id).join(PatientLink, PatientLink.id == PatientSession.link_id)
            .join(Order, Order.id == PatientSession.order_id)
            .where(PatientSession.id == link.patient_session_id, PatientSession.revoked_at.is_(None),
                   PatientSession.expires_at > func.now(), PatientLink.revoked_at.is_(None),
                   PatientLink.expires_at > func.now(), link_opens()))).first()
        # The patient never gets a superseded (O-2) or withdrawn (D-3) file.
        return alive is not None and report.superseded_at is None and report.withdrawn_at is None
    return False


async def find_download(db: AsyncSession, raw: str) -> Download:
    """READ ONLY (round 1, data I-5): a live link whose requester is still allowed. No lock, no write: the caller
    commits before it talks to storage, then ``count_download`` records the use in a fresh transaction."""
    if not (raw.startswith(FILE_LINK_PREFIX) and len(raw) == _FILE_LINK_LENGTH):
        raise _link_not_found()
    row = (await db.execute(
        select(FileLink, ReportFile, OrderReport).join(ReportFile, ReportFile.id == FileLink.file_id)
        .join(OrderReport, OrderReport.id == FileLink.report_id)
        .where(FileLink.token_hash == _hash(raw), FileLink.expires_at > func.now()))).first()
    if row is None:
        raise _link_not_found()
    link, file, report = row
    if not await _issuer_still_allowed(db, link, report):
        raise _link_not_found()
    return Download(link_id=link.id, file_id=file.id, object_key=file.object_key, wrapped_key=file.data_key_encrypted,
                    size_bytes=file.size_bytes, version=report.version)


async def count_download(db: AsyncSession, link_id: uuid.UUID) -> None:
    """Count the use and audit the download (in the request's transaction, committed before any byte goes out)."""
    link = (await db.execute(select(FileLink).where(FileLink.id == link_id).with_for_update())).scalar_one()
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


# =========================================================================== usage (plan 07)


async def completed_orders(db: AsyncSession, lab_id: uuid.UUID, since: datetime | None = None,
                           until: datetime | None = None) -> list:
    """ORDER_COMPLETED usage events for one lab (design §9.3, ruling R4B-13): the FIRST STATUS_CHANGED event to
    COMPLETED per order — round 2 (ruling D-3): a withdrawal can reopen a completed order and a later report completes
    it again; it is still counted once. Corrections never count; CLOSED_NOT_PERFORMED never counts (D-5); billing of a
    completion with tests not performed is plan 07's (D-8, carry-forward)."""
    first = (select(OrderEvent.order_id, func.min(OrderEvent.created_at).label("created_at")).where(
        OrderEvent.lab_member_id == lab_id, OrderEvent.kind == EventKind.STATUS_CHANGED,
        OrderEvent.to_status == OrderStatus.COMPLETED).group_by(OrderEvent.order_id).subquery())
    query = select(first.c.order_id, first.c.created_at).order_by(first.c.created_at)
    if since is not None:
        query = query.where(first.c.created_at >= since)
    if until is not None:
        query = query.where(first.c.created_at < until)
    return list((await db.execute(query)).all())


__all__ = ["EventReason", "add_report", "completed_orders", "correct_report", "count_download", "find_download",
           "issue_download_link",
           "results_out", "upload_file"]
