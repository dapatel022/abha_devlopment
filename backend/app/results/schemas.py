"""Result API request and response models (plan 04B). Values are FHIR Observation-shaped (ruling R4B-6)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.catalogue.schemas import TestCode
from app.orders.schemas import CriticalAlertOut, LabRef, ResultsSummary, _no_control, _note  # noqa: F401
from app.orders.states import OrderStatus
from app.results.models import CorrectionReason, NotPerformedReason, ReportKind, ResultFlag, WithdrawalReason

Quantity = Annotated[Decimal, Field(max_digits=20, decimal_places=8, allow_inf_nan=False)]
#: Ruling F-3 (verification after round 3): a written VALUE and a written RANGE reach the patient (ruling E-1 shows
#: values, units and ranges), and names cannot be reliably detected — so they are kept short (40 / 60 characters) and
#: still checked for phone and Aadhaar numbers. Comments and notes (which never reach the patient) stay longer.
ValueText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40),
                      AfterValidator(_no_control)]
Unit = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30), AfterValidator(_no_control)]
Analyte = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80),
                    AfterValidator(_no_control)]
RangeText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60),
                      AfterValidator(_no_control)]
Comment = Annotated[str, StringConstraints(max_length=500), AfterValidator(_note)]
ReportComment = Annotated[str, StringConstraints(max_length=1000), AfterValidator(_note)]
Loinc = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,7}-[0-9]$")]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ValueIn(_In):
    #: An ordered test, or a component of an ordered panel (HB under CBC).
    test_code: TestCode
    #: A component the catalogue does not list separately ("Neutrophils" in a CBC); then send its LOINC too.
    analyte: Analyte | None = None
    loinc_code: Loinc | None = None
    value_quantity: Quantity | None = None
    comparator: Literal["<", "<=", ">", ">="] | None = None
    value_text: ValueText | None = Field(default=None, description=(
        "A written result, at most 40 characters. SHOWN TO THE PATIENT: never a name or any other person's detail."))
    unit: Unit | None = None
    reference_low: Quantity | None = None
    reference_high: Quantity | None = None
    reference_text: RangeText | None = Field(default=None, description=(
        "A written reference range, at most 60 characters. SHOWN TO THE PATIENT: never a name."))
    #: The LAB's flag; CRITICAL* makes the report critical (the network keeps no thresholds, design §4.2a).
    flag: ResultFlag | None = None
    comment: Comment | None = None

    @model_validator(mode="after")
    def _shape(self) -> ValueIn:
        if (self.value_quantity is None) == (self.value_text is None):
            raise ValueError("send value_quantity or value_text (exactly one)")
        if self.comparator is not None and self.value_quantity is None:
            raise ValueError("comparator goes with value_quantity")
        if (self.reference_low is not None and self.reference_high is not None
                and self.reference_low > self.reference_high):
            raise ValueError("reference_low must not exceed reference_high")
        return self


class InterpreterIn(_In):
    """Plan 06 (P6-28, OD6-8): the signing pathologist — needed for a structured ABDM record (DiagnosticReportLab
    ``resultsInterpreter``). Shown to the clinic and the lab; never on the patient's own pages."""
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120), AfterValidator(_note)]
    registration_number: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40),
                                   AfterValidator(_note)]
    hpr_id: Annotated[str, StringConstraints(pattern=r"^[0-9]{14}$")] | None = None


#: Plan 06 (P6-28): a short conclusion — it DOES reach the patient's ABHA app (an exception to E-1, OD6-8), never our
#: own patient pages. Identifier-guarded like every free text.
Conclusion = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300), AfterValidator(_note)]


class InterpreterOut(BaseModel):
    name: str
    registration_number: str
    hpr_id: str | None = None


class ReportIn(_In):
    #: From ``POST /lab/orders/{id}/report-files``.
    file_id: uuid.UUID
    #: The ordered tests this report covers (a partial report covers some of them).
    tests: list[TestCode] = Field(min_length=1, max_length=20)
    values: list[ValueIn] = Field(default_factory=list, max_length=200)
    #: The lab's "critical" tick (design §4.2a).
    critical: bool = False
    comment: ReportComment | None = None
    interpreter: InterpreterIn | None = Field(default=None, description="The signing pathologist. When this lab is connected to ABHA, the name and registration REACH THE PATIENT'S ABHA APP inside the structured record (a single-test report with a LOINC code); never shown on our own patient pages.")
    conclusion: Conclusion | None = Field(default=None, description="A short conclusion. When this lab is connected to ABHA it MAY REACH THE PATIENT'S ABHA APP — today only in a report covering exactly one test, sent as a structured record (multi-test reports go as the PDF alone) — an exception to the rule that lab free text never reaches the patient; never shown on our own patient pages. No patient identifiers.")

    @model_validator(mode="after")
    def _distinct(self) -> ReportIn:
        if len(set(self.tests)) != len(self.tests):
            raise ValueError("each test may appear once")
        return self


class CorrectionIn(_In):
    """A corrected report (design §4.2b): it replaces ONE current report and covers the same tests."""
    file_id: uuid.UUID
    #: Optional: defaults to the tests of the report being corrected (and must equal them).
    tests: list[TestCode] | None = Field(default=None, min_length=1, max_length=20)
    values: list[ValueIn] = Field(default_factory=list, max_length=200)
    critical: bool = False
    comment: ReportComment | None = None
    reason: CorrectionReason
    note: Comment | None = None
    interpreter: InterpreterIn | None = Field(default=None, description="The signing pathologist. When this lab is connected to ABHA, the name and registration REACH THE PATIENT'S ABHA APP inside the structured record (a single-test report with a LOINC code); never shown on our own patient pages.")
    conclusion: Conclusion | None = Field(default=None, description="A short conclusion. When this lab is connected to ABHA it MAY REACH THE PATIENT'S ABHA APP — today only in a report covering exactly one test, sent as a structured record (multi-test reports go as the PDF alone) — an exception to the rule that lab free text never reaches the patient; never shown on our own patient pages. No patient identifiers.")


class WithdrawIn(_In):
    """Ruling D-3 (round 2): why the report is withdrawn as entered in error (and the lab's words, identifier-guarded;
    shown to the clinic and the lab only, never to the patient)."""
    reason: WithdrawalReason
    note: Comment | None = None


class CorrectedMark(BaseModel):
    """Round 2 (data N-2), computed at read time since round 3 (E-4): this report repeated ``test``, and the report
    that now holds it is another one (CORRECTED: the value shown comes from ``correction_report_id``), or the value it
    printed was withdrawn (WITHDRAWN, ``corrected_on`` = the withdrawal date; ``correction_report_id`` = the report now
    current, if any). The PDF of this report still prints the old value."""
    test: str
    corrected_on: datetime | None
    correction_report_id: uuid.UUID | None
    change: Literal["CORRECTED", "WITHDRAWN"] = "CORRECTED"


class NotPerformedIn(_In):
    """Ruling O-1: why the lab could not perform this test (and its own words, identifier-guarded)."""
    reason: NotPerformedReason
    note: Comment | None = None


class NotPerformedOut(BaseModel):
    code: str
    reason: NotPerformedReason
    note: str | None
    at: datetime


class ReportRef(BaseModel):
    """What the idempotency table keeps for a report (ids only — never values); a replay re-reads the report."""
    id: uuid.UUID
    repeated_tests: list[str] = []


class FileUploaded(BaseModel):
    file_id: uuid.UUID
    size_bytes: int
    sha256: str


class ValueOut(BaseModel):
    test_code: str
    analyte: str | None
    loinc_code: str | None
    #: Decimal as a string, exactly as stored ("13.50" stays "13.50"; FHIR valueQuantity.value is a decimal).
    value_quantity: str | None
    comparator: str | None
    value_text: str | None
    unit: str | None
    reference_low: str | None
    reference_high: str | None
    reference_text: str | None
    flag: ResultFlag | None
    #: FHIR v3 ObservationInterpretation code (N, L, H, A, AA, LL, HH).
    interpretation: str | None
    comment: str | None


class ReportOut(BaseModel):
    id: uuid.UUID
    version: int
    kind: ReportKind
    status: Literal["CURRENT", "SUPERSEDED", "WITHDRAWN"]
    tests: list[str]
    #: Round 3 (E-2): null for the clinic side when the report is WITHDRAWN (a marker only).
    file_id: uuid.UUID | None
    size_bytes: int | None
    critical: bool
    critical_ticked: bool
    completes_order: bool
    comment: str | None
    corrects_report_id: uuid.UUID | None
    correction_reason: CorrectionReason | None
    correction_note: str | None
    superseded_at: datetime | None
    superseded_by_report_id: uuid.UUID | None
    lab: LabRef
    created_at: datetime
    values: list[ValueOut]
    #: Ruling O-3: tests this (cumulative) report repeated with identical values; they stay with their earlier report
    #: (recorded since round 2, data N-2).
    repeated_tests: list[str] = []
    #: Round 2 (data N-2): repeated tests corrected after this report — "contains a value corrected on <date>".
    corrected_later: list[CorrectedMark] = []
    #: Round 2 (ruling D-3): withdrawn as entered in error.
    withdrawn_at: datetime | None = None
    withdrawal_reason: WithdrawalReason | None = None
    withdrawal_note: str | None = None
    #: Plan 06 (P6-28): the signing pathologist and the conclusion (clinic and lab only; never the patient's pages).
    interpreter: InterpreterOut | None = None
    conclusion: str | None = None


class ResultsOut(BaseModel):
    order_id: uuid.UUID
    status: OrderStatus
    tests_reported: list[str]
    tests_pending: list[str]
    #: Ruling O-1: tests the lab could not perform (with the reason).
    tests_not_performed: list[NotPerformedOut] = []
    complete: bool
    reports: list[ReportOut]
    critical_alerts: list[CriticalAlertOut]


CORRECTION_TEXT = {
    "VALUE_ERROR": "A value was corrected.",
    "TRANSCRIPTION_ERROR": "A typing error was corrected.",
    "WRONG_REFERENCE_RANGE": "A reference range was corrected.",
    "RETESTED": "A test was repeated and the result updated.",
    "ADDED_INFORMATION": "Information was added to the report.",
    "OTHER": "The report was corrected.",
}


class PatientCorrectionOut(BaseModel):
    """Round 3 (ruling E-1): the patient never sees the lab's free text — a fixed sentence per reason code."""
    corrected_on: datetime
    reason: CorrectionReason | None
    text: str


class PatientValueOut(ValueOut):
    """Plan WEB B9 (API-4): the patient's value carries the NAME of its test — a panel component's own catalogue name
    ("Haemoglobin" for HB under CBC), never just its code."""
    test_name: str


class PatientHeader(BaseModel):
    """Plan WEB B9 (UX-7): WHOSE results these are — a family sharing one phone must not read one child's results as
    another's. The least that tells them apart: the first name and the last name's initial, the year of birth (or an
    age band when only an age was recorded), and the order's short reference."""
    name: str
    birth_year: int | None
    age_band: str | None
    short_ref: str


class PatientReportOut(BaseModel):
    """Round 3 (ruling E-1): no lab free text — no comment, no correction note, no value comment."""
    id: uuid.UUID
    version: int
    tests: list[str]
    critical: bool
    created_at: datetime
    values: list[PatientValueOut]
    #: "corrected on <date>: <reason>" when this report replaced an earlier one (ruling O-2).
    correction: PatientCorrectionOut | None
    #: Round 2 (data N-2): a value this report repeated was corrected later — see the correction.
    corrected_later: list[CorrectedMark] = []


class PatientResultsOut(BaseModel):
    """Rulings O-2 / O-6: the patient's own view — current reports only, a plain notice, no alert timeline."""
    order_id: uuid.UUID
    status: OrderStatus
    tests_reported: list[str]
    tests_pending: list[str]
    tests_not_performed: list[str]
    complete: bool
    reports: list[PatientReportOut]
    critical_notice: str | None
    #: Plan WEB B9 (UX-7): whose results these are (a fixed header on the page).
    patient: PatientHeader
    #: Plan WEB B9 (API-4, API-6): the catalogue NAME of every test code this answer mentions (ordered tests, panel
    #: components, pending, not performed, the tests of a corrected/withdrawn mark).
    test_names: dict[str, str]


class DownloadLink(BaseModel):
    #: Relative to the API base; the link is the credential, valid until ``expires_at`` (a few minutes).
    url: str
    expires_at: datetime


class Acknowledged(BaseModel):
    acknowledged: int
    at: datetime | None
    #: Review round 1 (G-6): a family app's acknowledgement is recorded as SEEN_IN_APP — it closes nothing (only the
    #: lab or the operator, having reached the patient, closes a no-doctor alert).
    recorded_as: Literal["ACKNOWLEDGED", "SEEN_IN_APP"] = "ACKNOWLEDGED"


from app.results.models import OPERATOR_CONTACT_REASONS as _OPERATOR_REASONS  # noqa: E402


class OperatorContactIn(_In):
    """Review round 1 (G-6): why the operator records that the patient of a no-doctor order was reached. Round 2 (H-9):
    the codes say what the operator can do (``critical.OPERATOR_CONTACT_REASONS``, the one list)."""
    reason: Literal[_OPERATOR_REASONS]  # type: ignore[valid-type]


class ResendIn(_In):
    purpose: Literal["CHOICE", "RESULT"] | None = None


class AbhaIn(_In):
    agree: bool
    #: Plan 06 review round 3 (spec M-1): a FAMILY APP names the wording it showed (default FAMILY_APP_UNSPECIFIED);
    #: the patient's own route never takes one (422).
    question_version: Literal["FAMILY_APP_UNSPECIFIED", "FAMILY_APP_ABHA_Q1"] | None = None


class AbhaOut(BaseModel):
    can_add: bool
    #: Why it cannot be added: LAB_HAS_NO_HFR_ID | NO_ABHA_NUMBER (null when it can).
    reason: str | None
    question: str | None
    message: str
    decision: Literal["AGREED", "DECLINED"] | None
    recorded_at: datetime | None
    #: DERIVED from the latest answer (never stored): WAITING_FOR_ABDM while it is AGREED.
    #: Plan 06 (P6-31): with ABDM on, the ABDM path's statuses (each with its own message).
    publish_status: Literal["WAITING_FOR_ABDM", "NOT_REQUESTED", "WAITING_FOR_ABHA_CHECK", "WAITING_FOR_LAB", "ADDING",
                            "ADDED", "STOPPED_AFTER_ADDING", "WAITING_FOR_YOUR_ANSWER", "WITHDRAWN_BY_LAB"] | None
    #: Round 1 (spec M-11): which ABHA number the clinic gave (masked), so a wrong one is noticed.
    abha_mask: str | None = None
    #: Plan 05 (P5-16): on a family order, the consent basis the app recorded (whose "yes" this would be).
    consent_basis: str | None = None
    #: Plan 06 (P6-14): the ABHA holder verified the ABHA for this order; the order's ABHA address (masked).
    abha_verified: bool = False
    abha_address_mask: str | None = None
    #: Plan 06 review round 3 (S-2, spec M-8): ONLY in a clinic's / EHR's view — whether the patient has answered (never
    #: the answer) and the ABHA's state on this order.
    patient_answered: bool | None = None
    abha_binding: Literal["NOT_CONFIRMED", "CONFIRMED", "LINKED"] | None = None
