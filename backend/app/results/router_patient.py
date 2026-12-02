"""The patient's result routes (design §4.1 step 4, §8.2): a RESULT link + OTP opens ONE order's results (ruling
R4B-10). The patient sees only the CURRENT version of each report — a corrected one with a "corrected on <date>:
<reason>" line, a cumulative one with a mark when a value it repeated was corrected later — never a superseded or
withdrawn report or file (rulings O-2, D-3, N-2); their own values and the lab's flags; a plain critical notice, never
the clinic's alert timeline (O-6, D-2). They download the PDF through a short-lived link and answer the ABHA question
for this order (the latest answer wins, R4B-11)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter

from app.auth.deps import open_to_every_role
from app.db import DbSession
from app.errors import ApiError
from app.orders.models import LinkPurpose, Order
from app.orders.router_patient import PatientDep
from app.results import abha, service
from app.results.schemas import AbhaIn, AbhaOut, DownloadLink, PatientResultsOut

router = APIRouter(prefix="/api/v1", tags=["patient"])


def _result_session(patient) -> None:
    if patient.purpose != LinkPurpose.RESULT:
        raise ApiError(403, "RESULT_LINK_REQUIRED", "Open the results link we texted you to see your results", None)


@router.get("/patient/order/results", response_model=PatientResultsOut)
async def my_results(patient: PatientDep, db: DbSession):
    """The patient's own view (rulings O-2, O-6): current reports only, a plain notice — never the alert timeline."""
    _result_session(patient)
    order = await db.get(Order, patient.order_id)
    await service.record_patient_results_view(db, patient, order)
    return await service.patient_results_out(db, order)


@router.post("/patient/order/results/{report_id}/download-link", response_model=DownloadLink)
@open_to_every_role
async def my_download_link(report_id: uuid.UUID, patient: PatientDep, db: DbSession):
    _result_session(patient)
    order = await db.get(Order, patient.order_id)
    report = await service.report_of(db, order.id, report_id, current_only=True)
    url, expires = await service.issue_download_link(db, order, report, service.patient_issuer(patient))
    return DownloadLink(url=url, expires_at=expires)


@router.get("/patient/order/abha", response_model=AbhaOut)
async def my_abha(patient: PatientDep, db: DbSession):
    """"Add this report to your ABHA record?" — or, plainly, why it cannot be added."""
    _result_session(patient)
    return await abha.view(db, await db.get(Order, patient.order_id))


@router.post("/patient/order/abha", response_model=AbhaOut)
@open_to_every_role
async def answer_abha(body: AbhaIn, patient: PatientDep, db: DbSession):
    """Recorded with the time and the channel (this link). ABDM is switched off: nothing is sent; the report is added
    when the connection is available (plan 06)."""
    _result_session(patient)
    _our_question_only(body)
    return await abha.record(db, patient, await db.get(Order, patient.order_id), body.agree)


def _our_question_only(body: AbhaIn) -> None:
    """Plan 06 review round 3 (spec M-1): the patient answered OUR question on this page (ABHA_Q1) — a family app's
    question version is refused here."""
    if body.question_version is not None:
        raise ApiError(422, "QUESTION_VERSION_APP_ONLY", "question_version is for a family app's own screen; this page "
                       "asks its own question", "question_version")

