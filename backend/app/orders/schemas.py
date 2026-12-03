"""Order API request and response models (plan 04A)."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timezone
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.catalogue.schemas import TestCode
from app.orders.models import NOTE_MAX
from app.orders.states import (
    Attention,
    CancelReason,
    ChoiceEvidence,
    ChoiceMode,
    ChosenBy,
    ConsentBasis,
    DeclineReason,
    Door,
    EventKind,
    EventReason,
    OrderKind,
    OrderStatus,
    Pregnancy,
    RecollectionReason,
    Relationship,
    ReleaseReason,
    SendEnd,
    Sex,
    TriState,
    Urgency,
)

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_CONTROL_EXCEPT_LINES = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _no_control(value: str) -> str:
    if _CONTROL.search(value):
        raise ValueError("must not contain control characters")
    return value


def _note(value: str) -> str:
    if _CONTROL_EXCEPT_LINES.search(value):
        raise ValueError("may contain line breaks but no other control characters")
    return value


PersonName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120),
                       AfterValidator(_no_control)]
#: The sender's own reference. The service refuses one that looks like a phone, ABHA or Aadhaar number (DONT-DO #6).
PatientRef = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:/-]{1,64}$")]
Note = Annotated[str, StringConstraints(max_length=NOTE_MAX), AfterValidator(_note)]
PhoneIn = Annotated[str, StringConstraints(max_length=20)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PatientIn(_In):
    ref: PatientRef | None = None
    full_name: PersonName
    #: The phone that receives the link and the OTPs (design §7.4–7.5); an Indian mobile.
    phone: PhoneIn
    birth_date: date | None = None
    age_years: int | None = Field(default=None, ge=0, le=130)
    sex: Sex
    #: 14 digits, separators allowed. Stored protected; verification through ABDM is plan 06.
    abha_number: Annotated[str, StringConstraints(max_length=20)] | None = None
    #: Plan 06 (P6-16): the ABHA ADDRESS (name@abdm / name@sbx), optional; stored protected, unverified until the ABHA
    #: holder confirms it (an OTP to the ABHA's own mobile, or a link from their ABHA app).
    abha_address: Annotated[str, StringConstraints(max_length=64)] | None = None

    @model_validator(mode="after")
    def _birth_date_or_age(self) -> PatientIn:
        if (self.birth_date is None) == (self.age_years is None):
            raise ValueError("send birth_date or age_years (exactly one)")
        if self.birth_date is not None:
            today = datetime.now(timezone.utc).date()
            if self.birth_date > today or self.birth_date.year < today.year - 130:
                raise ValueError("birth_date is not plausible")
        return self


#: Plan 05 (P5-9): the modes a family (PHR) app uses; clinics and EHR/EMR apps use the others.
FAMILY_MODES = frozenset({"CHOSEN_IN_APP", "DECIDE_LATER"})
#: Modes in which the patient has not chosen yet: no lab is named.
_NO_LAB_MODES = frozenset({"ASK_PATIENT", "DECIDE_LATER"})


class LabChoiceIn(_In):
    mode: Literal["PATIENT_CHOSE_IN_CLINIC", "DOCTOR_PRESELECTED", "ASK_PATIENT", "CHOSEN_IN_APP", "DECIDE_LATER"]
    lab_id: uuid.UUID | None = None
    #: ②a: staff ticked "the patient agreed in the clinic". Only with DOCTOR_PRESELECTED.
    patient_agreed: bool = False

    @model_validator(mode="after")
    def _shape(self) -> LabChoiceIn:
        if self.mode in _NO_LAB_MODES and self.lab_id is not None:
            raise ValueError(f"{self.mode} names no lab: the patient chooses")
        if self.mode not in _NO_LAB_MODES and self.lab_id is None:
            raise ValueError("this mode needs lab_id")
        if self.patient_agreed and self.mode != "DOCTOR_PRESELECTED":
            raise ValueError("patient_agreed is only for DOCTOR_PRESELECTED")
        return self


#: Plan 05: the version of the consent wording the family app showed its user (the lawyer writes it, OD-2).
ConsentTextVersion = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,32}$")]


class ConsentIn(_In):
    """Plan 05 (P5-4): the account holder's consent as the family app recorded it — the app attests it (design §7.5)."""
    basis: ConsentBasis
    recorded_at: AwareDatetime
    text_version: ConsentTextVersion


class FamilyIn(_In):
    """Plan 05 (P5-4): who orders (the app's account) and for whom. Never in a log, payload or webhook."""
    #: The family app's own account id (its account holder). Refused if it looks like a phone, ABHA or Aadhaar number.
    account_ref: PatientRef
    relationship: Relationship
    consent: ConsentIn


class OrderCreate(_In):
    #: What is ordered (round 1, I4). Release 1: "LAB" only.
    order_kind: Literal["LAB"] = "LAB"
    #: An EHR/EMR app names the clinic that authorised it; a clinic may omit it (or name itself).
    clinic_id: uuid.UUID | None = None
    #: The ordering doctor. A DOCTOR session may omit it (its own record); staff, keys and apps must name it.
    doctor_id: uuid.UUID | None = None
    patient: PatientIn
    tests: list[TestCode] = Field(min_length=1, max_length=20)
    urgency: Urgency = Urgency.ROUTINE
    clinical_note: Note | None = None
    #: Structured details for the lab (round 1, O-14); shown to the lab and the sender, never sent in a webhook.
    fasting: TriState | None = None
    pregnancy: Pregnancy | None = None
    lmp_date: date | None = None
    lab_choice: LabChoiceIn
    #: Plan 05: REQUIRED from a family (PHR) app, refused from anyone else.
    family: FamilyIn | None = None

    @model_validator(mode="after")
    def _lmp_is_plausible(self) -> OrderCreate:
        if self.lmp_date is not None:
            today = datetime.now(timezone.utc).date()
            if self.lmp_date > today or (today - self.lmp_date).days > 366:
                raise ValueError("lmp_date is not plausible")
        if self.patient.sex == Sex.MALE and ((self.pregnancy not in (None, Pregnancy.NOT_APPLICABLE))
                                             or self.lmp_date is not None):
            raise ValueError("pregnancy and lmp_date do not apply to a male patient")  # round 2
        return self

    @model_validator(mode="after")
    def _distinct_tests(self) -> OrderCreate:
        if len(set(self.tests)) != len(self.tests):
            raise ValueError("each test may appear once")
        return self


class CancelIn(_In):
    reason: CancelReason = CancelReason.OTHER


class LabChoiceLaterIn(_In):
    """Plan 05 (P5-10): the family app records the patient side's (new) choice of lab."""
    lab_id: uuid.UUID


# =========================================================================== responses


class OrderCreated(BaseModel):
    """What order creation answers (and what an Idempotency-Key replay returns): ids and states only — no patient data
    is ever stored in the idempotency table (ruling O-6)."""
    id: uuid.UUID
    #: Review round 1 (G-5): the order's short reference (from its id) — the app shows it; critical texts carry it.
    short_ref: str
    order_kind: OrderKind
    status: OrderStatus
    choice_mode: ChoiceMode
    chosen_by: ChosenBy | None
    lab_id: uuid.UUID | None
    suggested_lab_id: uuid.UUID | None
    created_at: datetime
    #: Plan 05 (P5-9): DECIDE_LATER only — the code went by text to the order's phone ("ORDER_PHONE"); the code itself
    #: is never in an answer, and no phone digits are (ruling O-6: nothing about the patient in the idempotency table).
    code_sent_to: Literal["ORDER_PHONE"] | None = None


class LabRef(BaseModel):
    id: uuid.UUID
    name: str


class TestRef(BaseModel):
    code: str
    name: str


class PriceOut(BaseModel):
    code: str
    price_paise: int
    price_rupees: str


class SendOut(BaseModel):
    seq_no: int
    lab: LabRef
    choice_mode: ChoiceMode
    chosen_by: ChosenBy
    evidence: ChoiceEvidence
    evidence_actor_type: str
    evidence_actor: str
    sent_at: datetime
    ended_at: datetime | None
    end_reason: SendEnd | None
    decline_reason: DeclineReason | None
    decline_note: str | None
    #: Round 2: why the lab gave the accepted order back, and its own words.
    release_reason: ReleaseReason | None
    release_note: str | None
    #: Round 2: the LATEST recollection's reason and words, and how many there were (each one is also an event).
    recollection_reason: RecollectionReason | None
    recollection_note: str | None
    recollections: int
    total_price_paise: int
    total_price_rupees: str
    prices: list[PriceOut]


class EventOut(BaseModel):
    seq: int
    kind: EventKind
    from_status: OrderStatus | None
    to_status: OrderStatus
    reason: EventReason | None
    #: Round 2 (history kept): a recollection's own reason and the lab's words for it.
    recollection_reason: RecollectionReason | None = None
    note: str | None = None
    lab_id: uuid.UUID | None
    door: Door
    actor_type: str
    at: datetime


class PatientOut(BaseModel):
    ref: str | None
    full_name: str
    birth_date: date | None
    age_years: int | None
    sex: Sex
    phone_mask: str
    abha_mask: str | None
    abha_checksum_valid: bool | None
    #: Plan 06 (P6-14): true once the ABHA holder verified the ABHA for THIS order.
    abha_verified: bool
    abha_address_mask: str | None = None


class DoctorRef(BaseModel):
    id: uuid.UUID
    full_name: str


class CriticalAlertOut(BaseModel):
    """Plan 04B: a critical result's alert (design §4.2a) — when raised, due to escalate, escalated, acknowledged."""
    id: uuid.UUID
    report_id: uuid.UUID
    raised_at: datetime
    escalate_due_at: datetime
    escalated_at: datetime | None
    acknowledged_at: datetime | None
    acknowledged_role: str | None
    #: Round 1 (spec I-4): how many people the escalation texted; true when it could reach nobody (phone the clinic).
    escalated_to: int = 0
    escalation_reached_nobody: bool = False
    #: Round 3 (data m-2, spec m-N3): WITHDRAWN when its report was withdrawn — closed, never counted or escalated.
    closed_reason: str | None = None
    #: Plan 05 (P5-13): an order with no doctor — the lab phones the PATIENT and records "patient contacted".
    no_doctor: bool = False


class ResultsSummary(BaseModel):
    """Plan 04B: where the order's results stand (details at ``GET /orders/{id}/results``)."""
    tests_reported: list[str]
    tests_pending: list[str]
    report_count: int
    current_report_ids: list[uuid.UUID]


class OrderSummary(BaseModel):
    id: uuid.UUID
    #: Review round 1 (G-5): the short reference a patient's critical text names (the same for app and patient).
    short_ref: str
    order_kind: OrderKind
    status: OrderStatus
    status_changed_at: datetime
    created_at: datetime
    urgency: Urgency
    choice_mode: ChoiceMode
    chosen_by: ChosenBy | None
    clinic_id: uuid.UUID | None
    doctor: DoctorRef | None
    patient_name: str
    lab: LabRef | None
    attention: Attention | None
    #: Plan 04B: a critical result nobody has acknowledged yet (the alert row is the truth, not ``attention``).
    critical_unacknowledged: bool = False


class FamilyOut(BaseModel):
    """Plan 05: the family facts, shown to the app that placed the order (and nobody else)."""
    relationship: Relationship
    patient_is_minor: bool
    consent_basis: ConsentBasis
    consent_text_version: str


class ViewerActions(BaseModel):
    """Plan WEB B7 (W-9, "seeing is not acting"): what THIS caller may do with the order — each computed by the check
    its action route uses (``app.orders.viewer``), so a page never offers a button the API would refuse."""
    may_cancel: bool
    may_resend: bool
    may_acknowledge: bool
    may_correct_abha: bool


class OrderOut(OrderSummary):
    sender_id: uuid.UUID
    door: Door
    entered_by_actor_type: str
    tests: list[TestRef]
    clinical_note: str | None
    patient: PatientOut
    suggested_lab: LabRef | None
    chosen_at: datetime | None
    cancel_reason: CancelReason | None
    event_seq: int
    fasting: TriState | None
    pregnancy: Pregnancy | None
    lmp_date: date | None
    sends: list[SendOut]
    events: list[EventOut]
    #: Plan 04B.
    results: ResultsSummary | None = None
    #: Plan 05 (P5-12): null on a family order — the app shows the patient's notice, never the alert timeline.
    critical_alert: CriticalAlertOut | None = None
    #: Plan 05: the family facts of a family order (null for clinic orders).
    family: FamilyOut | None = None
    #: Plan WEB B7 (W-1): EVERY outstanding attention kind, highest priority first (``attention`` is the first) — read
    #: without reading the results, so opening the order never clears a flag (E-7).
    open_flags: list[Attention] = []
    #: Plan WEB B7: what the caller may do (only on ``GET /orders/{id}``; null in the answers of actions).
    viewer_actions: ViewerActions | None = None


class OrderPage(BaseModel):
    items: list[OrderSummary]
    total: int
    limit: int
    offset: int
