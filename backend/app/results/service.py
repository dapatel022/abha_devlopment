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
    WITHDRAWAL,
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
    InterpreterOut,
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


def _sender_words(order: Order) -> str:
    """Review round 1 (spec M-2): whom the LAB is pointed to — the app a family order came through, never a clinic
    that does not exist."""
    return "the app it was ordered through" if order.family_account_ref is not None else "the clinic"


def _closed(order: Order) -> ApiError:
    return ApiError(409, "ORDER_CLOSED", "This order was closed because no test could be performed. "
                    f"{_sender_words(order).capitalize()} can place a new order.", None)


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
        raise _closed(order)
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


def _marks_of_current_send(order_id: uuid.UUID) -> list:
    """Round 3 (ruling E-8): a "not performed" mark belongs to the lab (send) that made it; a lab the order moves to
    starts clean."""
    return [OrderTestNotPerformed.order_id == order_id, OrderTestNotPerformed.cleared_at.is_(None),
            OrderTestNotPerformed.send_id == select(Order.current_send_id).where(Order.id == order_id)
            .scalar_subquery()]


async def not_performed(db: AsyncSession, order_id: uuid.UUID) -> set[uuid.UUID]:
    """Tests marked not performed by the current lab and not since reported (ruling D-4 clears a mark)."""
    return set((await db.execute(select(OrderTestNotPerformed.test_id).where(
        *_marks_of_current_send(order_id)))).scalars())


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
    holders = await current_holders(db, order.id) if repeated else {}
    report = OrderReport(order_id=order.id, send_id=order.current_send_id, lab_member_id=caller.member_id,
                         version=await _next_version(db, order.id), file_id=file.id, kind=kind,
                         corrects_report_id=corrects.id if corrects else None,
                         correction_reason=getattr(data, "reason", None) if corrects else None,
                         correction_note=getattr(data, "note", None) if corrects else None,
                         critical_ticked=data.critical and critical, critical=critical, completes_order=completes,
                         comment=data.comment, created_by_actor_type=caller.actor_type,
                         created_by=actor_handle(caller), door=actor.door,
                         interpreter_name=data.interpreter.name if data.interpreter else None,
                         interpreter_registration=data.interpreter.registration_number if data.interpreter else None,
                         interpreter_hpr_id=data.interpreter.hpr_id if data.interpreter else None,
                         conclusion=data.conclusion)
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
    # Verification (security M-2): the new report's test rows are written FIRST, not yet current — the database clears a
    # not-performed mark only by a report that covers that test — then the marks, then the rows become current.
    db.add_all([OrderReportTest(report_id=report.id, order_id=order.id, test_id=t, current=False) for t in covered])
    db.add_all([OrderReportRepeat(report_id=report.id, order_id=order.id, test_id=t,
                                  matched_report_id=holders[t].id if t in holders else None) for t in repeated])
    await db.flush()
    if clear_marks:
        # Ruling D-4: the test was marked not performed; this report clears the mark (once, by this report).
        await db.execute(update(OrderTestNotPerformed).where(
            *_marks_of_current_send(order.id), OrderTestNotPerformed.test_id.in_(clear_marks))
            .values(cleared_at=func.now(), cleared_by_report_id=report.id))
    if covered:
        await db.execute(update(OrderReportTest).where(OrderReportTest.report_id == report.id).values(current=True))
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
                          Attention.LATE_RESULT,
                          Attention.TIMER_FAILED, Attention.REPORT_OVERDUE, Attention.RECOLLECTION_NEEDED,
                          Attention.TEST_NOT_PERFORMED})


async def open_attention(db: AsyncSession, order: Order) -> list[Attention]:
    """Plan WEB B7 (W-1): EVERY outstanding attention kind of the order, in the priority order of ruling D-7 (refined by
    E-6 / E-8 / data I-4, round 3) — the FIRST is the order's one attention slot (``recompute_attention``):
    CRITICAL (an open alert) → CORRECTED / WITHDRAWN / LATE_RESULT (newest first; until a person reviews the results or
    acknowledges) → TIMER_FAILED (while poisoned) → OVERDUE (stall alerted, status reportable) → RECOLLECTION (until the
    new sample is collected, or the order completes or closes) / NOT_PERFORMED (until reviewed, while a mark of the
    current lab stands; newest first) → the flag from before the sample that is stored on the order (04A owns those).
    New-sample and not-performed events of an EARLIER lab's send never count (E-8); an unreviewed correction or
    withdrawal by an earlier lab still does. Reads only (never flushes, never clears anything): the order page calls it
    on every read."""
    reviewed = order.results_reviewed_seq or 0
    flags: list[Attention] = []
    if await has_open_alert(db, order.id):
        flags.append(Attention.CRITICAL_RESULT)
    rows = (await db.execute(select(OrderEvent.kind, OrderEvent.reason, OrderEvent.to_status, OrderEvent.send_id,
                                    func.max(OrderEvent.seq)).where(OrderEvent.order_id == order.id)
                             .group_by(OrderEvent.kind, OrderEvent.reason, OrderEvent.to_status,
                                       OrderEvent.send_id))).all()
    last: dict = {}
    for kind, reason, to_status, send_id, seq in rows:
        if send_id != order.current_send_id and kind not in (EventKind.REPORT_CORRECTED, EventKind.REPORT_WITHDRAWN):
            continue        # E-8: new-sample and not-performed facts belong to the lab; unreviewed changes do not
        if kind == EventKind.RECOLLECTION_REQUESTED or reason == EventReason.RECOLLECTION_NEEDED:
            key = "RECOLLECTION"
        elif kind == EventKind.SAMPLE_RECOLLECTED or (kind == EventKind.STATUS_CHANGED
                                                      and to_status == OrderStatus.SAMPLE_COLLECTED):
            key = "SAMPLE"
        elif kind == EventKind.NOT_PERFORMED_CLEARED and to_status == OrderStatus.COMPLETED:
            key = "LATE"
        else:
            key = kind
        last[key] = max(last.get(key, 0), seq)
    reviewable = [(last[k], flag) for k, flag in ((EventKind.REPORT_CORRECTED, Attention.REPORT_CORRECTED),
                                                  (EventKind.REPORT_WITHDRAWN, Attention.REPORT_WITHDRAWN),
                                                  ("LATE", Attention.LATE_RESULT))
                  if last.get(k, 0) > reviewed]
    flags += [flag for _seq, flag in sorted(reviewable, reverse=True)]
    if order.timer_failures >= get_settings().TIMER_MAX_FAILURES:
        flags.append(Attention.TIMER_FAILED)
    if order.stall_alerted_at is not None and order.status in REPORTABLE:
        flags.append(Attention.REPORT_OVERDUE)
    low = []
    finished = order.status in (OrderStatus.COMPLETED, OrderStatus.CLOSED_NOT_PERFORMED)
    if last.get("RECOLLECTION", 0) > last.get("SAMPLE", 0) and not finished:
        low.append((last["RECOLLECTION"], Attention.RECOLLECTION_NEEDED))
    if last.get(EventKind.TEST_NOT_PERFORMED, 0) > reviewed and await not_performed(db, order.id):
        low.append((last[EventKind.TEST_NOT_PERFORMED], Attention.TEST_NOT_PERFORMED))
    flags += [flag for _seq, flag in sorted(low, reverse=True)]
    if order.attention is not None and order.attention not in RESULT_FLAGS:
        flags.append(order.attention)
    return list(dict.fromkeys(flags))


async def recompute_attention(db: AsyncSession, order: Order) -> None:
    """Ruling D-7: ONE attention slot, recomputed from the order's state — the first of ``open_attention`` (plan WEB
    B7: one rule, two outputs — the slot and the order page's ``open_flags``)."""
    await db.flush()
    await db.refresh(order, attribute_names=["stall_alerted_at", "timer_failures", "status", "results_reviewed_seq",
                                             "current_send_id"])
    order.attention = (await open_attention(db, order) or [None])[0]


async def mark_reviewed(db: AsyncSession, order_id: uuid.UUID) -> bool:
    """Ruling D-7 / E-7: a PERSON reviewed the results (dashboard read, explicit mark-reviewed, acknowledgement):
    "corrected", "withdrawn", "late result" and "not performed" flags are answered. Round 3 (security M-5, data m-7):
    a read takes the order's row lock ONLY when something is left to answer; only orders after the sample (data m-4)."""
    from app.orders.states import AFTER_SAMPLE
    seen = (await db.execute(select(Order.results_reviewed_seq, Order.event_seq, Order.status).where(
        Order.id == order_id))).one()
    if (seen.results_reviewed_seq or 0) >= seen.event_seq or seen.status not in AFTER_SAMPLE:
        return False
    order = await orders.lock_order(db, order_id)
    await db.refresh(order, attribute_names=["event_seq", "results_reviewed_seq"])
    if (order.results_reviewed_seq or 0) >= order.event_seq:
        return False
    order.results_reviewed_seq = order.event_seq
    await db.flush()
    await recompute_attention(db, order)
    await db.flush()
    return True


async def _after_report(db: AsyncSession, caller: Any, order: Order, lab: Member, report: OrderReport,
                        *, raise_alert: bool | None = None) -> None:
    """Critical alert, the clinic's flag, the patient's RESULT link, a waiting ABHA publish — in this transaction."""
    from app.results import abha, critical
    actor = orders.member_actor(caller)
    is_critical = report.critical if raise_alert is None else raise_alert
    if is_critical:
        await critical.raise_alert(db, order, report, lab=lab, actor=actor)
    await recompute_attention(db, order)
    await db.flush()
    if is_critical and order.doctor_id is None:
        pass    # review round 1 (G-5): the critical text to the order's phone carried this report's RESULT link
    elif report.kind == ReportKind.CORRECTION:
        await orders.message_patient(db, order, MessageTemplate.RESULT_CORRECTED, lab=lab)
    else:
        await orders.message_patient(db, order, MessageTemplate.RESULT_READY, lab=lab,
                                     complete=order.status == OrderStatus.COMPLETED,
                                     some_not_done=bool(await not_performed(db, order.id)), critical=is_critical)
    await abha.queue_publish_if_agreed(db, order, [report.id])


def _check_structured_inputs(data: ReportIn | CorrectionIn) -> None:
    """Plan 06 (P6-28): the pathologist's name and registration and the conclusion are free text that reaches ABDM —
    the same identifier guard as every other free text (phones, ABHA, Aadhaar; NB-019: not names)."""
    orders.refuse_identifiers_in_text(data.conclusion, "conclusion")
    if data.interpreter is not None:
        orders.refuse_identifiers_in_text(data.interpreter.name, "interpreter.name")
        orders.refuse_identifiers_in_text(data.interpreter.registration_number, "interpreter.registration_number")


async def _require_structured(db: AsyncSession, lab: Any, data: ReportIn | CorrectionIn, tests: list[str]) -> None:
    """OD6-8: with ``ABDM_STRUCTURED_REPORTS=REQUIRED`` a lab with an approved HFR id sends the pathologist and the
    conclusion with every report and correction that becomes a STRUCTURED record — review round 1 (P-7): only a report
    covering exactly ONE test with a LOINC code is (ledger Ruling A6-2); a multi-test report goes PDF-only, so nothing
    more is demanded for it."""
    from app.config import get_settings
    if get_settings().ABDM_STRUCTURED_REPORTS != "REQUIRED" or not lab.hfr_id or (
            data.interpreter is not None and data.conclusion):
        return
    if len(tests) != 1 or (await db.execute(select(CatalogueTest.loinc_code).where(
            CatalogueTest.code == tests[0]))).scalar_one_or_none() is None:
        return
    raise ApiError(422, "INTERPRETER_REQUIRED", "Send the signing pathologist (interpreter) and a short conclusion "
                   "with this report: a single-test report reaches ABHA as a structured record", "interpreter")


async def add_report(db: AsyncSession, caller: Any, order_id: uuid.UUID, data: ReportIn
                     ) -> tuple[OrderReport, list[str]]:
    """Returns the report and the tests it REPEATED (ruling O-3: identical values of already-reported tests in a
    cumulative report; checked, recorded in ``order_report_repeats``, not stored again).
    Round 2: a test marked not performed may still be reported — the report clears the mark (ruling D-4), even in a
    COMPLETED order (which stays completed); a CLOSED_NOT_PERFORMED order is closed."""
    orders.refuse_identifiers_in_text(data.comment, "comment")
    _check_structured_inputs(data)
    order, lab = await _locked_at_lab(db, caller, order_id)
    await _require_structured(db, lab, data, list(data.tests))
    if order.status == OrderStatus.CLOSED_NOT_PERFORMED:
        raise _closed(order)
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


async def _changes_today(db: AsyncSession, order: Order, lab_id: uuid.UUID) -> None:
    """Ruling E-5 (round 3): a lab's 6th correction or withdrawal on one order in one day is refused (each texts the
    patient; a lab-software loop must not text without limit)."""
    done = (await db.execute(select(func.count()).select_from(OrderEvent).where(
        OrderEvent.order_id == order.id, OrderEvent.lab_member_id == lab_id,
        OrderEvent.kind.in_([EventKind.REPORT_CORRECTED, EventKind.REPORT_WITHDRAWN]),
        OrderEvent.created_at > func.now() - func.make_interval(0, 0, 0, 1)))).scalar_one()
    if done >= get_settings().REPORT_CHANGES_PER_ORDER_PER_DAY:
        raise ApiError(429, "TOO_MANY_CHANGES", "Too many corrections and withdrawals on this order today. Contact "
                       f"{_sender_words(order)}, or try again tomorrow.", None)


async def current_holders(db: AsyncSession, order_id: uuid.UUID) -> dict[uuid.UUID, OrderReport]:
    """Test id → the current report that holds it."""
    return {test_id: report for test_id, report in (await db.execute(
        select(OrderReportTest.test_id, OrderReport).join(OrderReport, OrderReport.id == OrderReportTest.report_id)
        .where(OrderReportTest.order_id == order_id, OrderReportTest.current.is_(True)))).all()}


async def correct_report(db: AsyncSession, caller: Any, order_id: uuid.UUID, report_id: uuid.UUID,
                         data: CorrectionIn) -> OrderReport:
    """A corrected report replaces one current report: its own tests, a reason. Round 3 (data I-3, spec m-N7): a
    correction of a CUMULATIVE report may also repeat the tests it printed that other reports hold — checked identical
    like a report's repeats and recorded, so a later correction of those tests marks it."""
    orders.refuse_identifiers_in_text(data.comment, "comment")
    orders.refuse_identifiers_in_text(data.note, "note")
    _check_structured_inputs(data)
    order, lab = await _locked_at_lab(db, caller, order_id)
    if order.status not in (OrderStatus.REPORT_READY, OrderStatus.COMPLETED):
        raise ApiError(409, "ORDER_STATE_CONFLICT", "Only a reported order can have a corrected report", None)
    old = await _report_for_change(db, caller, order, report_id)
    from app.results.models import OrderReportTest
    await _require_structured(db, lab, data, list(data.tests) if data.tests else list((await db.execute(
        select(CatalogueTest.code).join(OrderReportTest, OrderReportTest.test_id == CatalogueTest.id)
        .where(OrderReportTest.report_id == old.id))).scalars()))
    await _changes_today(db, order, lab.id)
    items = await _items(db, order.id)
    code_of = dict(items)
    old_tests = [t for t, _c in items if t in set((await db.execute(select(OrderReportTest.test_id).where(
        OrderReportTest.report_id == old.id))).scalars())]
    requested = await _covered(db, order.id, list(data.tests)) if data.tests else old_tests
    holders = await current_holders(db, order.id)
    missing = [t for t in old_tests if t not in requested]
    extra = [t for t in requested if t not in old_tests]
    elsewhere = [t for t in extra if t in holders and holders[t].id != old.id]
    if missing or set(extra) - set(elsewhere):
        held = ", ".join(f"{code_of[t]} is in report v{holders[t].version}" for t in elsewhere) or ""
        unreported = [code_of[t] for t in extra if t not in elsewhere]
        parts = [f"A corrected report covers the tests of report v{old.version} "
                 f"({', '.join(code_of[t] for t in old_tests)})"]
        if missing:
            parts.append(f"{', '.join(code_of[t] for t in missing)} is missing")
        if unreported:
            parts.append(f"{', '.join(unreported)} is not reported on this order")
        if held:
            parts.append(f"({held}: a repeat of it must match that report; to change it, correct that report)")
        raise ApiError(422, "CORRECTION_MUST_COVER_SAME_TESTS", "; ".join(parts), "tests")
    file = await _claim_file(db, caller, order, data.file_id)
    values = await _values(db, caller, data.values, requested, required=old_tests)
    await _check_repeats(db, order, elsewhere, values)
    values = [v for v in values if v.covered_test_id not in set(elsewhere)]
    report = await _write(db, caller, order, file, covered=old_tests, values=values, data=data,
                          kind=ReportKind.CORRECTION, completes=old.completes_order or
                          order.status == OrderStatus.COMPLETED, corrects=old, repeated=elsewhere)
    await orders.record_event(db, order, kind=EventKind.REPORT_CORRECTED, from_status=order.status,
                              to_status=order.status, actor=orders.member_actor(caller),
                              send_id=order.current_send_id, lab_id=lab.id, report_id=report.id)
    await _after_report(db, caller, order, lab, report)
    return report


CHAIN_REASONS = frozenset({"WRONG_PATIENT", "WRONG_ORDER"})


async def withdraw_report(db: AsyncSession, caller: Any, order_id: uuid.UUID, report_id: uuid.UUID, reason: Any,
                          note: str | None) -> Order:
    """Ruling D-3, extended by E-3 / E-4 (round 3): "withdraw — entered in error".
    - WRONG_PATIENT / WRONG_ORDER: the whole correction CHAIN (this report and every report it superseded) is withdrawn;
      their alerts close (R4B-31); its tests go back to pending.
    - WRONG_FILE / DUPLICATE / OTHER on a CORRECTION: only the correction is withdrawn and the version it replaced is
      CURRENT again (its alert, if any, stays for the doctor to acknowledge). On an original: its tests go to pending.
    - Refused (409) while a test that would go back to pending is repeated in another current cumulative report: that
      report prints the value — correct or withdraw it first.
    Withdrawn reports stay in the history: the lab sees them whole, the clinic only a marker (E-2), the patient nothing.
    The status follows the coverage (back to IN_TESTING / REPORT_READY only through ``via=WITHDRAWAL``); usage stays the
    first completion (``completed_orders``)."""
    orders.refuse_identifiers_in_text(note, "note")
    order, lab = await _locked_at_lab(db, caller, order_id)
    if order.status not in (OrderStatus.REPORT_READY, OrderStatus.COMPLETED):
        raise ApiError(409, "ORDER_STATE_CONFLICT", "Only a reported order can have a report withdrawn", None)
    report = await _report_for_change(db, caller, order, report_id)
    whole_chain = getattr(reason, "value", reason) in CHAIN_REASONS
    if not whole_chain:     # ruling F-1: a wrong-patient / wrong-order withdrawal is never refused (it still counts)
        await _changes_today(db, order, lab.id)
    chain = [report]
    while chain[-1].corrects_report_id is not None:
        chain.append((await db.execute(select(OrderReport).where(OrderReport.id == chain[-1].corrects_report_id)
                                       .with_for_update())).scalar_one())
    restore = chain[1] if (not whole_chain and len(chain) > 1) else None
    to_withdraw = chain if whole_chain else [report]
    own_tests = list((await db.execute(select(OrderReportTest.test_id).where(
        OrderReportTest.report_id == report.id, OrderReportTest.current.is_(True)))).scalars())
    going_pending = [] if restore is not None else own_tests
    if going_pending:
        blocker = (await db.execute(
            select(OrderReport.version, CatalogueTest.code)
            .join(OrderReportRepeat, OrderReportRepeat.report_id == OrderReport.id)
            .join(CatalogueTest, CatalogueTest.id == OrderReportRepeat.test_id)
            .where(OrderReport.order_id == order.id, OrderReport.superseded_at.is_(None),
                   OrderReport.withdrawn_at.is_(None), OrderReport.id.not_in([r.id for r in to_withdraw]),
                   OrderReportRepeat.test_id.in_(going_pending)).order_by(OrderReport.version).limit(1))).first()
        if blocker is not None:
            raise ApiError(409, "REPEATED_BY_CURRENT_REPORT", f"{blocker.code} is also printed in report "
                           f"v{blocker.version}. Correct or withdraw report v{blocker.version} first.", None)
    for r in to_withdraw:
        r.withdrawn_at = func.now()
        r.withdrawal_reason = reason
        r.withdrawal_note = note
        r.withdrawn_by_actor_type = caller.actor_type
        r.withdrawn_by = actor_handle(caller)
    await db.flush()
    await db.execute(update(OrderReportTest).where(OrderReportTest.report_id == report.id).values(current=False))
    await db.flush()
    if restore is not None:
        restore.superseded_at = None
        restore.superseded_by_report_id = None
        await db.flush()
        await db.execute(update(OrderReportTest).where(OrderReportTest.report_id == restore.id).values(current=True))
        await db.flush()
    for r in to_withdraw:
        await record_for(db, caller, action="report.withdrawn", subject_type="order", subject_id=order.id,
                         member_id=caller.member_id,
                         detail={"order_id": order.id, "report_id": r.id, "reason": getattr(reason, "value", reason)})
    actor = orders.member_actor(caller)
    current = await current_coverage(db, order.id)
    done = (current | await not_performed(db, order.id)) == {t for t, _c in await _items(db, order.id)}
    target = OrderStatus.IN_TESTING if not current else (
        OrderStatus.COMPLETED if done and order.status == OrderStatus.COMPLETED else OrderStatus.REPORT_READY)
    if order.status != target:
        await orders.transition(db, order, target, actor=actor, lab_id=lab.id, report_id=report.id,
                                via=WITHDRAWAL)
    else:
        _restart_stall_clock(order)
    await orders.record_event(db, order, kind=EventKind.REPORT_WITHDRAWN, from_status=order.status,
                              to_status=order.status, actor=actor, send_id=order.current_send_id, lab_id=lab.id,
                              report_id=report.id)
    await recompute_attention(db, order)
    await db.flush()
    # Plan 06 (P6-26): a linked report is never served again; a restored earlier version is announced again.
    from app.results import abha
    for r in to_withdraw:
        await abha.note_withdrawn(db, order, r)
    if restore is not None:
        await abha.queue_publish_if_agreed(db, order, [restore.id])
    await orders.message_patient(db, order, MessageTemplate.RESULT_WITHDRAWN, lab=lab)
    return order


# =========================================================================== reading


def _num(value) -> str | None:
    return None if value is None else format(value, "f")


async def report_outs(db: AsyncSession, order_id: uuid.UUID, *, viewer_lab_id: uuid.UUID | None = None
                      ) -> list[ReportOut]:
    """Ruling E-2, narrowed by verification B-1: a WITHDRAWN report is a marker only — version, tests, date, reason
    code; no values, file, comment or notes — for EVERY viewer except the lab that WROTE it (``viewer_lab_id``). Fails
    closed: a caller that passes no lab sees markers (the clinic side, the patient view, a later lab)."""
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
    matched = {(r.report_id, r.test_id): r.matched_report_id for r in (await db.execute(
        select(OrderReportRepeat.report_id, OrderReportRepeat.test_id, OrderReportRepeat.matched_report_id).where(
            OrderReportRepeat.report_id.in_(ids)))).all()}
    for report_id, test_id, code in (await db.execute(
            select(OrderReportRepeat.report_id, OrderReportRepeat.test_id, CatalogueTest.code)
            .join(CatalogueTest, CatalogueTest.id == OrderReportRepeat.test_id)
            .join(OrderItem, (OrderItem.order_id == OrderReportRepeat.order_id)
                  & (OrderItem.test_id == OrderReportRepeat.test_id))
            .where(OrderReportRepeat.report_id.in_(ids)).order_by(OrderItem.position))).all():
        repeats[report_id].append((test_id, code, matched.get((report_id, test_id))))
    # Round 3 (ruling E-4, data I-3): the mark is COMPUTED AT READ TIME — a repeated test whose current holder is no
    # longer the report the repeat was checked against (corrected, withdrawn, or restored) marks the cumulative report.
    holders = await current_holders(db, order_id)
    by_id = {r.id: r for r in reports}

    def marks(r: OrderReport) -> list[CorrectedMark]:
        out = []
        for test_id, code, was in repeats[r.id]:
            holder = holders.get(test_id)
            if holder is None:
                out.append(CorrectedMark(test=code, corrected_on=None, correction_report_id=None, change="WITHDRAWN"))
            elif (holder.id != was) if was is not None else holder.version > r.version:
                matched = by_id.get(was)
                if matched is not None and matched.withdrawn_at is not None:
                    # Data N-3: the value this report printed was WITHDRAWN (e.g. a wrong-file correction, the
                    # earlier version restored) — say so, with the withdrawal date.
                    out.append(CorrectedMark(test=code, corrected_on=matched.withdrawn_at,
                                             correction_report_id=holder.id, change="WITHDRAWN"))
                else:
                    out.append(CorrectedMark(test=code, corrected_on=holder.created_at,
                                             correction_report_id=holder.id, change="CORRECTED"))
        return out

    def status(r: OrderReport) -> str:
        return "WITHDRAWN" if r.withdrawn_at is not None else "SUPERSEDED" if r.superseded_at is not None \
            else "CURRENT"
    from app.orders.schemas import LabRef
    out = []
    for r in reports:
        masked = r.withdrawn_at is not None and (viewer_lab_id is None or viewer_lab_id != r.lab_member_id)
        out.append(ReportOut(
            id=r.id, version=r.version, kind=r.kind, status=status(r), tests=tests[r.id],
            file_id=None if masked else r.file_id, size_bytes=None if masked else sizes[r.file_id],
            critical=r.critical, critical_ticked=r.critical_ticked, completes_order=r.completes_order,
            comment=None if masked else r.comment, corrects_report_id=r.corrects_report_id,
            correction_reason=r.correction_reason, correction_note=None if masked else r.correction_note,
            superseded_at=r.superseded_at, superseded_by_report_id=r.superseded_by_report_id,
            lab=LabRef(id=r.lab_member_id, name=names.get(r.lab_member_id, "")), created_at=r.created_at,
            values=[] if masked else values[r.id], repeated_tests=[c for _t, c, _m in repeats[r.id]],
            corrected_later=marks(r) if status(r) == "CURRENT" else [], withdrawn_at=r.withdrawn_at,
            withdrawal_reason=r.withdrawal_reason, withdrawal_note=None if masked else r.withdrawal_note,
            interpreter=None if masked or r.interpreter_name is None else InterpreterOut(
                name=r.interpreter_name, registration_number=r.interpreter_registration,
                hpr_id=r.interpreter_hpr_id),
            conclusion=None if masked else r.conclusion))
    return out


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
                         .where(*_marks_of_current_send(order_id))
                         .order_by(OrderTestNotPerformed.created_at))).all()]


def alert_out(a: CriticalAlert, withdrawn: bool = False) -> CriticalAlertOut:
    open_ = a.acknowledged_at is None and not withdrawn
    return CriticalAlertOut(id=a.id, report_id=a.report_id, raised_at=a.raised_at, escalate_due_at=a.escalate_due_at,
                            escalated_at=a.escalated_at, acknowledged_at=a.acknowledged_at,
                            acknowledged_role=a.acknowledged_role, escalated_to=a.escalated_to,
                            escalation_reached_nobody=a.unreached_at is not None and a.escalated_at is None
                            and open_, closed_reason="WITHDRAWN" if withdrawn else None,
                            no_doctor=a.kind == CriticalAlertKind.NO_DOCTOR)


async def alerts_of(db: AsyncSession, order_id: uuid.UUID, *, lab_id: uuid.UUID | None = None
                    ) -> list[tuple[CriticalAlert, bool]]:
    """Every alert of the order with whether its report was withdrawn (round 3: closed). ``lab_id``: only alerts of
    that lab's reports (verification B-1: a lab's order view never shows another lab's alert)."""
    where = [CriticalAlert.order_id == order_id] + ([OrderReport.lab_member_id == lab_id] if lab_id else [])
    return [(a, w) for a, w in (await db.execute(
        select(CriticalAlert, OrderReport.withdrawn_at.is_not(None)).join(
            OrderReport, OrderReport.id == CriticalAlert.report_id).where(*where)
        .order_by(CriticalAlert.raised_at, CriticalAlert.id))).all()]


async def latest_alert(db: AsyncSession, order_id: uuid.UUID, *, lab_id: uuid.UUID | None = None
                       ) -> CriticalAlertOut | None:
    """The newest alert, but an OPEN one first (the lab must see "not yet acknowledged"); a withdrawn report's alert is
    shown closed (round 3, data m-2)."""
    alerts = await alerts_of(db, order_id, lab_id=lab_id)
    if not alerts:
        return None
    open_ = [(a, w) for a, w in alerts if a.acknowledged_at is None and not w]
    a, w = (open_ or alerts)[-1]
    return alert_out(a, w)


async def results_out(db: AsyncSession, order: Order, *, viewer_lab_id: uuid.UUID | None = None) -> ResultsOut:
    reported, pending = await coverage_codes(db, order.id)
    return ResultsOut(order_id=order.id, status=order.status, tests_reported=reported, tests_pending=pending,
                      tests_not_performed=await not_performed_out(db, order.id),
                      complete=order.status == OrderStatus.COMPLETED,
                      reports=await report_outs(db, order.id, viewer_lab_id=viewer_lab_id),
                      # Final check NEW-B: a lab sees only the alerts of its own reports; the clinic sees all.
                      critical_alerts=[alert_out(a, w) for a, w in await alerts_of(db, order.id,
                                                                                  lab_id=viewer_lab_id)])


from app.results.models import CriticalAlertKind  # noqa: E402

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
    # Plan 05 (P5-13): an order with no doctor never says "your doctor".
    whom = "your doctor" if order.doctor_id is not None else "a doctor"
    return f"One result needs a doctor's attention soon. Please contact {whom} today.{call} {SEEK_CARE}"


async def patient_results_out(db: AsyncSession, order: Order) -> PatientResultsOut:
    """Rulings O-2 and O-6 (review round 1, spec I-2/I-5): the patient's OWN model — only the CURRENT version of each
    report (a corrected one says when and why), their values and the lab's flags, a plain notice when a result is
    critical; never superseded files, never the clinic's alert timeline."""
    reported, pending = await coverage_codes(db, order.id)
    current = [r for r in await report_outs(db, order.id) if r.status == "CURRENT"]
    from app.results.schemas import CORRECTION_TEXT, PatientValueOut
    not_done = [t.code for t in await not_performed_out(db, order.id)]
    names = await _catalogue_names(db, {*reported, *pending, *not_done, *(c for r in current for c in r.tests),
                                        *(v.test_code for r in current for v in r.values),
                                        *(m.test for r in current for m in r.corrected_later)})
    reports = [PatientReportOut(
        id=r.id, version=r.version, tests=r.tests, critical=r.critical, created_at=r.created_at,
        values=[PatientValueOut(**v.model_dump(), test_name=names.get(v.test_code, v.test_code)).model_copy(
            update={"comment": None}) for v in r.values],                         # E-1: no lab free text
        correction=PatientCorrectionOut(corrected_on=r.created_at, reason=r.correction_reason,
                                        text=CORRECTION_TEXT.get(getattr(r.correction_reason, "value",
                                                                         r.correction_reason) or "OTHER",
                                                                 CORRECTION_TEXT["OTHER"]))
        if r.corrects_report_id is not None else None, corrected_later=r.corrected_later) for r in current]
    notice = None
    if any(r.critical for r in current) or await has_open_alert(db, order.id):
        notice = await _critical_notice(db, order)
    return PatientResultsOut(order_id=order.id, status=order.status, tests_reported=reported, tests_pending=pending,
                             tests_not_performed=not_done,
                             complete=order.status == OrderStatus.COMPLETED, reports=reports, critical_notice=notice,
                             patient=patient_header(order), test_names=names)


async def _catalogue_names(db: AsyncSession, codes: set[str]) -> dict[str, str]:
    """Plan WEB B9: the catalogue's name for each code (a code the catalogue no longer has keeps its code)."""
    from app.catalogue.models import CatalogueTest
    if not codes:
        return {}
    found = dict((await db.execute(select(CatalogueTest.code, CatalogueTest.name).where(
        CatalogueTest.code.in_(sorted(codes))))).all())
    return {code: found.get(code, code) for code in sorted(codes)}


def short_display_name(full_name: str) -> str:
    """Plan WEB B9 (UX-7): "Meena Rao Test" → "Meena T." — the first name and the LAST name's initial; one word stays
    as it is. Whitespace of any kind separates words; any script."""
    words = full_name.split()
    if not words:
        return ""
    if len(words) == 1:
        return words[0]
    return f"{words[0]} {words[-1][0]}."


def age_band(age_years: int | None) -> str | None:
    """A ten-year band ("40-49") from the age recorded on the order; under 10: "0-9"; 100 and over: "100+"."""
    if age_years is None:
        return None
    if age_years >= 100:
        return "100+"
    low = (age_years // 10) * 10
    return f"{low}-{low + 9}"


def patient_header(order: Order):
    """Plan WEB B9 (UX-7): from the order's own snapshot of the patient — the year of birth when a birth date was
    given, else the age band of the age recorded."""
    from app.orders.service import short_ref
    from app.results.schemas import PatientHeader
    return PatientHeader(name=short_display_name(order.patient_name),
                         birth_year=order.patient_birth_date.year if order.patient_birth_date else None,
                         age_band=None if order.patient_birth_date else age_band(order.patient_age_years),
                         short_ref=short_ref(order.id))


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
    # Ruling E-7 (round 3): only a PERSON on the clinic side (a dashboard session) answers the flags by reading; an
    # automatic API read never does (the EHR calls mark-reviewed naming the person).
    # Final check (NEW-A): never a LAB — not the holding lab, not a former lab reading its own report.
    from app.members.models import MemberKind
    if caller.user_id is not None and caller.member_id is not None and caller.member_kind != MemberKind.LAB \
            and caller.member_id != order.lab_member_id:
        await mark_reviewed(db, order.id)


async def record_own_report_view(db: AsyncSession, caller: Any, report: OrderReport) -> None:
    """Ruling F-4 read (final check NEW-A / NEW-C): a read audit naming the report — and nothing else (no flags)."""
    await AuditService(db).record_read(
        actor_key_id=caller.key_id, actor_type=caller.actor_type, actor_user_id=caller.actor_user_id,
        action="report.viewed", subject_type="order", subject_id=str(report.order_id), member_id=caller.member_id,
        detail={"order_id": report.order_id, "report_id": report.id})


async def own_report(db: AsyncSession, caller: Any, report_id: uuid.UUID) -> tuple[OrderReport, Order]:
    """Ruling F-4 (verification B-1): a lab reads a report it WROTE by the report's id — whole, withdrawn or not,
    wherever the order is now (the order itself may have moved to another lab, whose routes then answer 404 to this
    lab). Nothing else of the order: no other lab's reports, no progress. 404 for any report it did not write."""
    report = (await db.execute(select(OrderReport).where(OrderReport.id == report_id,
                                                         OrderReport.lab_member_id == caller.member_id))
              ).scalar_one_or_none()
    if report is None:
        raise ApiError(404, "REPORT_NOT_FOUND", "No report with this id from your lab", "report_id")
    return report, await db.get(Order, report.order_id)


async def report_of(db: AsyncSession, order_id: uuid.UUID, report_id: uuid.UUID, *, current_only: bool = False,
                    hide_withdrawn: bool = False, lab_id: uuid.UUID | None = None) -> OrderReport:
    """``current_only``: the patient never gets a superseded file (ruling O-2). ``hide_withdrawn``: the clinic side
    never gets a withdrawn report's file (ruling E-2)."""
    report = (await db.execute(select(OrderReport).where(OrderReport.id == report_id,
                                                         OrderReport.order_id == order_id))).scalar_one_or_none()
    if report is None or (current_only and (report.superseded_at is not None or report.withdrawn_at is not None)) \
            or (hide_withdrawn and report.withdrawn_at is not None) \
            or (lab_id is not None and report.withdrawn_at is not None and report.lab_member_id != lab_id):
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
    from app.members.models import VerificationStatus
    from app.people.models import Membership, User, UserSession
    from app.people.service import session_live_clause
    member = await db.get(Member, link.issued_member_id)
    if member is None or member.verification_status == VerificationStatus.REJECTED:
        return None       # final check NEW-D: the same rule as sign-in (a rejected member is refused everywhere)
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
               UserSession.id == link.issued_session_id, session_live_clause()))).first()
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
        if caller.member_kind == MemberKind.LAB and report.lab_member_id == caller.member_id:
            return True       # ruling F-4: the lab that WROTE a report keeps its own file, wherever the order went
        try:
            if caller.member_kind == MemberKind.LAB:
                await lab_orders.lab_order(db, caller.member_id, link.order_id)
            else:
                await orders.visible_order(db, caller, link.order_id)
        except ApiError:
            return False
        # Ruling E-2 / verification B-1: a withdrawn report's file is its WRITING lab's only (and the operator's under
        # legal hold) — never the clinic side's, never another lab's.
        return report.withdrawn_at is None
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

#: Ruling E-9: an order that ENDS in one of these states is never billable (and a billed one is credited back, P7-10).
NOT_BILLABLE_ENDS = frozenset({OrderStatus.CANCELLED, OrderStatus.EXPIRED, OrderStatus.CLOSED_NOT_PERFORMED})


def first_completions():
    """THE ONE DEFINITION of "first completion" (plan 07, P7-9; rulings R4B-13, D-3, E-9): per order, the FIRST
    STATUS_CHANGED → COMPLETED event by (created_at, seq), whichever lab made it — even if a withdrawal later reopens the
    order and another lab completes it. Columns ``order_id``, ``lab_member_id``, ``completed_at``. Billing's ledger
    sweep and ``completed_orders`` both read it."""
    ranked = (select(OrderEvent.order_id, OrderEvent.lab_member_id, OrderEvent.created_at.label("completed_at"),
                     func.row_number().over(partition_by=OrderEvent.order_id,
                                            order_by=(OrderEvent.created_at, OrderEvent.seq)).label("n"))
              .where(OrderEvent.kind == EventKind.STATUS_CHANGED, OrderEvent.to_status == OrderStatus.COMPLETED)
              .subquery())
    return (select(ranked.c.order_id, ranked.c.lab_member_id, ranked.c.completed_at)
            .where(ranked.c.n == 1).subquery("first_completions"))


async def completed_orders(db: AsyncSession, lab_id: uuid.UUID, since: datetime | None = None,
                           until: datetime | None = None) -> list:
    """ORDER_COMPLETED usage for one lab (design §9.3; rulings R4B-13, D-3, D-5, D-8, E-9): an order is billable ONCE,
    to the lab whose reports completed it FIRST — even if a withdrawal later reopens it and another lab completes it —
    and never when it ends CANCELLED, EXPIRED or CLOSED_NOT_PERFORMED (including complete → withdraw → closed).
    Corrections never count. A first completion always has at least one reported test (D-8). Plan 07 reconciles its
    ledger against this at every statement (``app.billing.usage.reconcile``)."""
    firsts = first_completions()
    first = (select(firsts.c.order_id, firsts.c.completed_at.label("created_at"))
             .join(Order, Order.id == firsts.c.order_id)
             .where(firsts.c.lab_member_id == lab_id, Order.status.not_in(NOT_BILLABLE_ENDS)).subquery())
    query = select(first.c.order_id, first.c.created_at).order_by(first.c.created_at)
    if since is not None:
        query = query.where(first.c.created_at >= since)
    if until is not None:
        query = query.where(first.c.created_at < until)
    return list((await db.execute(query)).all())


__all__ = [
    "NOT_BILLABLE_ENDS",
    "EventReason",
    "add_report",
    "completed_orders",
    "correct_report",
    "count_download",
    "find_download",
    "first_completions",
    "issue_download_link",
    "results_out",
    "upload_file",
]
