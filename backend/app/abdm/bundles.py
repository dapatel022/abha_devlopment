"""FHIR inputs from our rows (P6-23, P6-24; plan 06 Task A5, built with A10): one DiagnosticReportRecord bundle per
CURRENT report of the care context's order at its lab, dated inside the requested range — or an entered-in-error
bundle for a withdrawn one when ``ABDM_WITHDRAWN_SERVE=ENTERED_IN_ERROR``. The PDF is read through the existing storage
envelope (verified on the way). Values only for the bundle; nothing is logged.

Review round 1: TWO PHASES (data M-1, DONT-DO #46 in spirit) — ``plan_care_context`` reads the rows in the caller's
session and returns plain values (the PDF's object key, never its bytes); ``render`` streams the PDFs with NO database
transaction open. A report still inside ABDM_LINK_QUIET_MINUTES (``ready_before``) is not served (P-4, OD6-4)."""

from __future__ import annotations

import dataclasses
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm.models import AbdmCareContext, AbdmPatientRef, LabAbdmProfile
from app.config import get_settings
from app.fhir.diagnostic_report import (
    BundleDocument,
    BundleLab,
    BundleObservation,
    BundlePatient,
    BundlePerson,
    FhirEnvironment,
    ReportBundleInput,
    build_bundle,
    bundle_bytes,
)

GENDER = {"FEMALE": "female", "MALE": "male", "OTHER": "other"}


@dataclasses.dataclass(frozen=True)
class PdfRef:
    """Where a report's PDF lives — plain values, so it can be read after the session closed."""
    file_id: uuid.UUID
    object_key: str
    data_key_encrypted: str = dataclasses.field(repr=False)


@dataclasses.dataclass(frozen=True)
class Planned:
    root_id: uuid.UUID
    bundle_input: ReportBundleInput
    pdf: PdfRef | None


async def _pdf_ref(db: AsyncSession, file_id: uuid.UUID) -> PdfRef:
    from app.results.models import ReportFile
    row = await db.get(ReportFile, file_id)
    return PdfRef(file_id, row.object_key, row.data_key_encrypted)


async def read_pdf(ref: PdfRef) -> bytes:
    """No database session: the storage envelope verifies the object on the way."""
    from app.storage import envelope
    return b"".join([piece async for piece in envelope.open_stream(ref.file_id, ref.object_key,
                                                                     ref.data_key_encrypted)])


async def _pdf(db: AsyncSession, file_id: uuid.UUID) -> bytes:
    return await read_pdf(await _pdf_ref(db, file_id))


async def report_input(db: AsyncSession, cc: AbdmCareContext, report, *, entered_in_error: bool = False,
                       load_pdf: bool = True) -> ReportBundleInput:
    """``load_pdf=False`` (the transfer's first phase): the document carries an empty PDF, filled in by ``render``."""
    from app.catalogue.models import CatalogueTest
    from app.members.models import Doctor, Member
    from app.orders.models import Order
    from app.results.models import FHIR_INTERPRETATION, OrderReportTest, ResultValue
    order = await db.get(Order, cc.order_id)
    lab = await db.get(Member, cc.lab_member_id)
    profile = await db.get(LabAbdmProfile, cc.lab_member_id)
    ref = await db.get(AbdmPatientRef, cc.patient_ref_id) if cc.patient_ref_id else None
    tests = (await db.execute(select(CatalogueTest.code, CatalogueTest.name, CatalogueTest.loinc_code)
                              .join(OrderReportTest, OrderReportTest.test_id == CatalogueTest.id)
                              .where(OrderReportTest.report_id == report.id).order_by(CatalogueTest.code))).all()
    one = tests[0] if len(tests) == 1 else None
    requester = None
    if order.doctor_id is not None:
        doctor = await db.get(Doctor, order.doctor_id)
        requester = BundlePerson(name=doctor.full_name, registration=doctor.registration_number, hpr_id=doctor.hpr_id)
    interpreter = (BundlePerson(name=report.interpreter_name, registration=report.interpreter_registration,
                                hpr_id=report.interpreter_hpr_id) if report.interpreter_name else None)
    observations = []
    if not entered_in_error:
        for v in (await db.execute(select(ResultValue).where(ResultValue.report_id == report.id)
                                   .order_by(ResultValue.position))).scalars():
            test = await db.get(CatalogueTest, v.test_id)
            observations.append(BundleObservation(
                loinc=v.loinc_code or test.loinc_code, display=v.analyte or test.name,
                value_quantity=v.value_quantity, comparator=v.comparator, value_text=v.value_text, unit=v.unit,
                reference_low=v.reference_low, reference_high=v.reference_high, reference_text=v.reference_text,
                interpretation=FHIR_INTERPRETATION.get(v.flag) if v.flag else None))
    document = None
    if not entered_in_error:
        document = BundleDocument(title=f"Lab report v{report.version}",
                                  pdf=await _pdf(db, report.file_id) if load_pdf else b"")
    env: FhirEnvironment = "production" if get_settings().ABDM_ENVIRONMENT == "production" else "sandbox"
    return ReportBundleInput(
        report_id=report.id, version=report.version, issued_at=report.created_at, order_id=order.id,
        order_created_at=order.created_at, test_loinc=one.loinc_code if one else None,
        test_display=one.name if one else "Laboratory tests",
        patient=BundlePatient(reference=ref.reference if ref else cc.reference, name=order.patient_name,
                              gender=GENDER.get(order.patient_sex.value, "unknown"),
                              birth_date=order.patient_birth_date),
        lab=BundleLab(hfr_id=lab.hfr_id, name=profile.hip_name if profile and profile.hip_name else "Lab"),
        requester=requester, interpreter=interpreter, conclusion=report.conclusion, observations=observations,
        document=document, environment=env, entered_in_error=entered_in_error)


def _inside(moment: datetime, date_from: datetime | None, date_to: datetime | None) -> bool:
    return (date_from is None or moment >= date_from) and (date_to is None or moment <= date_to)


async def plan_care_context(db: AsyncSession, care_context: AbdmCareContext, *, date_from: datetime | None,
                            date_to: datetime | None, ready_before: datetime | None = None
                            ) -> tuple[list[Planned], bool]:
    """(what to serve, whether a report was held back by the quiet period) — rows only, no PDF read. Current reports of
    the order at that lab inside the range, made before ``ready_before`` (P-4: a report younger than the quiet period
    is neither linked nor served); plus entered-in-error bundles for withdrawn reports when
    ``ABDM_WITHDRAWN_SERVE=ENTERED_IN_ERROR``."""
    from app.abdm.publish import root_of
    from app.results.models import OrderReport
    out: list[Planned] = []
    held = False
    reports = (await db.execute(select(OrderReport).where(
        OrderReport.order_id == care_context.order_id, OrderReport.lab_member_id == care_context.lab_member_id)
        .order_by(OrderReport.version))).scalars().all()
    serve_withdrawn = get_settings().ABDM_WITHDRAWN_SERVE == "ENTERED_IN_ERROR"
    for report in reports:
        if not _inside(report.created_at, date_from, date_to):
            continue
        if report.withdrawn_at is not None:
            if serve_withdrawn and report.superseded_at is None:
                inp = await report_input(db, care_context, report, entered_in_error=True, load_pdf=False)
                out.append(Planned(await root_of(db, report.id), inp, None))
            continue
        if report.superseded_at is not None:
            continue
        if ready_before is not None and report.created_at > ready_before:
            held = True                       # still inside its quiet period (OD6-4)
            continue
        inp = await report_input(db, care_context, report, load_pdf=False)
        out.append(Planned(await root_of(db, report.id), inp, await _pdf_ref(db, report.file_id)))
    return out, held


async def render(planned: list[Planned]) -> list[tuple[uuid.UUID, bytes]]:
    """(root report id, canonical bundle bytes) — the PDFs are read here, with no database session."""
    out = []
    for item in planned:
        inp = item.bundle_input
        if item.pdf is not None and inp.document is not None:
            inp = dataclasses.replace(inp, document=dataclasses.replace(inp.document, pdf=await read_pdf(item.pdf)))
        out.append((item.root_id, bundle_bytes(build_bundle(inp))))
    return out


async def bundles_for_care_context(db: AsyncSession, care_context: AbdmCareContext, *, date_from: datetime | None,
                                   date_to: datetime | None) -> list[tuple[uuid.UUID, bytes]]:
    """(root report id, canonical bundle bytes) per current report of the order at that lab inside the range, plus
    entered-in-error bundles for withdrawn reports when ``ABDM_WITHDRAWN_SERVE=ENTERED_IN_ERROR`` (no quiet cut-off:
    tests and tools)."""
    planned, _held = await plan_care_context(db, care_context, date_from=date_from, date_to=date_to)
    return await render(planned)
