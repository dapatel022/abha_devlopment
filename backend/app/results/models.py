"""Results (plan 04B): report files, reports and their versions, structured values, critical alerts, the patient's ABHA
agreement, and short-lived download links.

★ REPORTS ARE ADDITIVE (ruling R4B-5). Each report covers some of the order's tests; the tests of CURRENT reports never
  overlap (``uq_order_report_tests_current``), so a result that was sent can change only through a CORRECTION — a new
  report for the same tests, with a reason — and the earlier one stays, marked superseded.
★ FILES (R4B-2): the object in storage is ciphertext; its data key is wrapped with the PII encryption key
  (``data_key_encrypted`` + key fingerprints → ``rotate-pii-keys`` re-wraps it). No client filename is stored.
★ VALUES are FHIR Observation-shaped (LOINC, decimal + comparator or text, unit, reference range, the lab's flag): they
  render to an R4 DiagnosticReport/Observation bundle later (design §8.1, §10) without translation. Never logged, never
  in an audit detail, an outbox payload or a webhook.
★ Nothing is deleted by the service (no DELETE grant). ``result_values`` and ``abha_agreements`` are never rewritten.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.orders.states import Door


class ReportKind(enum.StrEnum):
    ORIGINAL = "ORIGINAL"        # tests reported for the first time (a partial report, the rest, or everything)
    CORRECTION = "CORRECTION"    # replaces one current report, same tests, with a reason (design §4.2b)


class CorrectionReason(enum.StrEnum):
    VALUE_ERROR = "VALUE_ERROR"
    TRANSCRIPTION_ERROR = "TRANSCRIPTION_ERROR"
    WRONG_REFERENCE_RANGE = "WRONG_REFERENCE_RANGE"
    RETESTED = "RETESTED"
    ADDED_INFORMATION = "ADDED_INFORMATION"
    OTHER = "OTHER"


class ResultFlag(enum.StrEnum):
    """The LAB's own flag (design §4.2a: the network keeps no thresholds). FHIR v3 ObservationInterpretation codes."""
    NORMAL = "NORMAL"
    LOW = "LOW"
    HIGH = "HIGH"
    ABNORMAL = "ABNORMAL"
    CRITICAL = "CRITICAL"
    CRITICAL_LOW = "CRITICAL_LOW"
    CRITICAL_HIGH = "CRITICAL_HIGH"


#: FHIR R4 Observation.interpretation (v3-ObservationInterpretation) for each flag.
FHIR_INTERPRETATION = {ResultFlag.NORMAL: "N", ResultFlag.LOW: "L", ResultFlag.HIGH: "H", ResultFlag.ABNORMAL: "A",
                       ResultFlag.CRITICAL: "AA", ResultFlag.CRITICAL_LOW: "LL", ResultFlag.CRITICAL_HIGH: "HH"}
CRITICAL_FLAGS = frozenset({ResultFlag.CRITICAL, ResultFlag.CRITICAL_LOW, ResultFlag.CRITICAL_HIGH})


class AbhaDecision(enum.StrEnum):
    AGREED = "AGREED"
    DECLINED = "DECLINED"


class AgreementChannel(enum.StrEnum):
    #: The order's RESULT link + an OTP to the order's phone. Review round 1 (G-3): this proves who holds the ORDER'S
    #: PHONE — not that the patient answered (on a family order that phone is often the account holder's). Renamed from
    #: PATIENT_LINK by migration 0047 (stored rows follow the rename).
    ORDER_PHONE_LINK = "ORDER_PHONE_LINK"
    FAMILY_APP = "FAMILY_APP"       # plan 05: the family app records it for its user
    #: Plan 06 (P6-15): "agree" sent with a successful M1 verification — the OTP went to the ABHA's OWN mobile, so the
    #: ABHA holder decided (the only answer that counts on an adult relative's order, with ABDM_PHR_LINK).
    ABHA_HOLDER_OTP = "ABHA_HOLDER_OTP"
    #: Plan 06 (P6-24): the patient linked the order from their own ABHA app (discovery + OTP), under
    #: ABDM_DISCOVERY_POLICY=STRICT_UNLESS_DECLINED.
    ABDM_PHR_LINK = "ABDM_PHR_LINK"
    #: Review round 2 (Q-1): NO LONGER WRITTEN — a clinic's "agree" is its statement (an audit row); the database
    #: refuses new CLINIC rows (0068) and the gate never counts older ones.
    #: Review round 1 (P-3, migration 0062): a CLINIC sender (dashboard or key, an EHR acting for it) sent "agree"
    #: together with a successful M1 code — the sender's answer (evidence: the verification, which names who acted),
    #: never the ABHA holder's. It counts on a clinic order under the per-order rule; never on a family order.
    CLINIC = "CLINIC"


class PublishStatus(enum.StrEnum):
    """DERIVED, never stored (round 1, I-1): the order's LATEST answer decides; plan 06 re-checks it at send time.
    Plan 06 (P6-31) adds the states of the ABDM path."""
    WAITING_FOR_ABDM = "WAITING_FOR_ABDM"   # latest answer AGREED; ABDM is switched off (R-03)
    NOT_REQUESTED = "NOT_REQUESTED"         # latest answer DECLINED
    WAITING_FOR_ABHA_CHECK = "WAITING_FOR_ABHA_CHECK"   # no verified ABHA address for the order yet (P6-14)
    WAITING_FOR_LAB = "WAITING_FOR_LAB"     # the lab is not ready for ABDM (P6-29)
    ADDING = "ADDING"                       # a link is in flight
    ADDED = "ADDED"                         # ABDM confirmed the link
    STOPPED_AFTER_ADDING = "STOPPED_AFTER_ADDING"   # "no" after linking: serving stopped (OD6-7)
    #: Plan 06 review round 1: an adult relative's confirmed ABHA, only the app said yes (P-6); the only linked report
    #: was withdrawn by the lab (spec M-3).
    WAITING_FOR_YOUR_ANSWER = "WAITING_FOR_YOUR_ANSWER"
    WITHDRAWN_BY_LAB = "WITHDRAWN_BY_LAB"


class WithdrawalReason(enum.StrEnum):
    """Round 2, ruling D-3: why a report was withdrawn (entered in error)."""
    WRONG_PATIENT = "WRONG_PATIENT"
    WRONG_ORDER = "WRONG_ORDER"
    WRONG_FILE = "WRONG_FILE"
    DUPLICATE = "DUPLICATE"
    OTHER = "OTHER"


class ContactKind(enum.StrEnum):
    DOCTOR = "DOCTOR"                    # the first text at raise
    DOCTOR_REMINDER = "DOCTOR_REMINDER"  # D-1: no one else could be reached
    ADMIN = "ADMIN"
    CLINIC_CONTACT = "CLINIC_CONTACT"
    #: D-1: "the doctor could not be reached, please phone the clinic"; plan 05 (no doctor): "phone the patient now".
    LAB = "LAB"
    PATIENT = "PATIENT"                  # plan 05: the patient's own text (an order with no doctor)
    LAB_REMINDER = "LAB_REMINDER"        # plan 05: ONE reminder to the lab when nobody recorded "patient contacted"


#: Review round 2 (H-9): what the operator can truthfully record when closing a no-doctor critical alert — the operator
#: never sees the patient's phone, so it cannot "phone the patient": the LAB confirmed (to the operator) that it reached
#: the patient; the operator reached the family app's ACCOUNT HOLDER (through the app's grievance contact); the patient
#: told the operator they got care. The route, the audit allow-list and the critical module all read this one list.
OPERATOR_CONTACT_REASONS = ("OPERATOR_CONFIRMED_LAB_REACHED_PATIENT", "OPERATOR_REACHED_ACCOUNT_HOLDER",
                            "PATIENT_CONFIRMED_CARE")


class CriticalAlertKind(enum.StrEnum):
    """Plan 05 (P5-13): a doctor's order (escalates to the clinic) or an order with no doctor (never escalates: the lab
    phones the patient; the operator sees it until the lab or the app records that the patient was contacted)."""
    DOCTOR_ORDER = "DOCTOR_ORDER"
    NO_DOCTOR = "NO_DOCTOR"


class AcknowledgedRole(enum.StrEnum):
    DOCTOR = "DOCTOR"              # the ordering doctor
    CLINIC_ADMIN = "CLINIC_ADMIN"
    API_KEY = "API_KEY"            # the clinic's key or its EHR, naming the person
    LAB = "LAB"                    # plan 05: the lab recorded "patient contacted" (no doctor)
    #: Plan 05: the family app, naming the person. Review round 1 (G-6): no longer CLOSES a NO_DOCTOR alert (the app's
    #: acknowledgement is "seen in the app"); kept for rows written before migration 0047.
    APP_USER = "APP_USER"
    OPERATOR = "OPERATOR"          # review round 1 (G-6): the operator recorded "patient contacted" (no doctor)


class ContactOutcome(enum.StrEnum):
    QUEUED = "QUEUED"
    FAILED = "FAILED"


class NotPerformedReason(enum.StrEnum):
    """Round 1, ruling O-1: why the lab could not perform a test after the sample."""
    SAMPLE_UNSUITABLE = "SAMPLE_UNSUITABLE"
    RECOLLECTION_NOT_POSSIBLE = "RECOLLECTION_NOT_POSSIBLE"
    PATIENT_DID_NOT_RETURN = "PATIENT_DID_NOT_RETURN"
    TEST_UNAVAILABLE = "TEST_UNAVAILABLE"
    OTHER = "OTHER"


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                         server_default=text("gen_random_uuid()"))


def _fk(table: str, nullable: bool = False, name: str | None = None) -> Mapped:
    return mapped_column(UUID(as_uuid=True), ForeignKey(f"{table}.id", ondelete="RESTRICT", name=name),
                         nullable=nullable)


def _db_now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))


class ReportFile(Base):
    """One uploaded PDF (encrypted in storage). Attachable once, by the lab that uploaded it, to the same order."""
    __tablename__ = "report_files"

    id: Mapped[uuid.UUID] = _id()
    order_id: Mapped[uuid.UUID] = _fk("orders")
    lab_member_id: Mapped[uuid.UUID] = _fk("members")
    object_key: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    #: SHA-256 of the PDF itself (integrity; the plaintext never reaches storage).
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    data_key_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    hmac_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    enc_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    uploaded_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    uploaded_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = _db_now()

    __table_args__ = (CheckConstraint("size_bytes > 0", name="ck_report_files_size"),
                      #: Round 1 (data I-1): the target of ``fk_order_reports_file_order_lab``.
                      UniqueConstraint("id", "order_id", "lab_member_id", name="uq_report_files_id_order_lab"),
                      Index("ix_report_files_order", "order_id"))


class OrderReport(Base):
    """One report of an order (a version, numbered per order). CURRENT until a correction supersedes it."""
    __tablename__ = "order_reports"

    id: Mapped[uuid.UUID] = _id()
    order_id: Mapped[uuid.UUID] = _fk("orders")
    #: The send (the lab's turn with the order) that produced it — results stay with the send (O-9).
    send_id: Mapped[uuid.UUID] = _fk("order_sends")
    lab_member_id: Mapped[uuid.UUID] = _fk("members")
    version: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("report_files.id", ondelete="RESTRICT"),
                                               nullable=False, unique=True)
    kind: Mapped[ReportKind] = mapped_column(SAEnum(ReportKind, name="report_kind"), nullable=False)
    corrects_report_id: Mapped[uuid.UUID | None] = _fk("order_reports", nullable=True)
    correction_reason: Mapped[CorrectionReason | None] = mapped_column(
        SAEnum(CorrectionReason, name="report_correction_reason"), nullable=True)
    #: The lab's own words for the correction (shown to the doctor and the patient; never logged or in a payload).
    correction_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: The lab ticked "critical" (design §4.2a) …
    critical_ticked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                                  server_default=text("false"))
    #: … or a value is flagged critical by the lab: either way the report is critical.
    critical: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    #: After this report every test on the order was reported (it completed the order, or would have).
    completes_order: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                                  server_default=text("false"))
    comment: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    superseded_by_report_id: Mapped[uuid.UUID | None] = _fk("order_reports", nullable=True)
    # ---- round 2, ruling D-3: withdrawn — entered in error (its tests go back to pending; never a patient's)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    withdrawal_reason: Mapped[WithdrawalReason | None] = mapped_column(
        SAEnum(WithdrawalReason, name="report_withdrawal_reason"), nullable=True)
    withdrawal_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    withdrawn_by_actor_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    withdrawn_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    # ---- plan 06 (P6-28, OD6-8): the signing pathologist and a short conclusion, for a structured ABDM record. Shown to
    #: the clinic and the lab; NEVER on the patient's own pages (E-1) — the conclusion does reach the patient's ABHA app.
    interpreter_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    interpreter_registration: Mapped[str | None] = mapped_column(String(40), nullable=True)
    interpreter_hpr_id: Mapped[str | None] = mapped_column(String(14), nullable=True)
    conclusion: Mapped[str | None] = mapped_column(String(300), nullable=True)
    door: Mapped[Door] = mapped_column(SAEnum(Door, name="order_door"), nullable=False)
    created_at: Mapped[datetime] = _db_now()

    __table_args__ = (
        UniqueConstraint("order_id", "version", name="uq_order_reports_version"),
        #: Round 1 (data I-1, m-8): the file is the report's order's and lab's; children point at (report, order).
        ForeignKeyConstraint(["file_id", "order_id", "lab_member_id"],
                             ["report_files.id", "report_files.order_id", "report_files.lab_member_id"],
                             name="fk_order_reports_file_order_lab", ondelete="RESTRICT"),
        UniqueConstraint("id", "order_id", name="uq_order_reports_id_order"),
        CheckConstraint("version > 0", name="ck_order_reports_version"),
        CheckConstraint("(kind = 'CORRECTION') = (corrects_report_id IS NOT NULL) AND "
                        "(kind = 'CORRECTION') = (correction_reason IS NOT NULL) AND "
                        "(correction_note IS NULL OR kind = 'CORRECTION')", name="ck_order_reports_correction"),
        CheckConstraint("(superseded_at IS NULL) = (superseded_by_report_id IS NULL)",
                        name="ck_order_reports_superseded"),
        CheckConstraint("critical OR NOT critical_ticked", name="ck_order_reports_critical"),
        #: Round 3 (E-3): a superseded report may be withdrawn with its chain; who withdrew is required.
        CheckConstraint("(withdrawn_at IS NULL) = (withdrawal_reason IS NULL) AND (withdrawn_at IS NULL) = "
                        "(withdrawn_by IS NULL) AND (withdrawn_at IS NULL) = (withdrawn_by_actor_type IS NULL)",
                        name="ck_order_reports_withdrawal"),
        #: Verification B-2: one LIVE correction per report — a withdrawn correction (WRONG_FILE / DUPLICATE restores the
        #: version it corrected, ruling E-3) no longer blocks the next correction of that version.
        Index("uq_order_reports_corrects", "corrects_report_id", unique=True,
              postgresql_where=text("corrects_report_id IS NOT NULL AND withdrawn_at IS NULL")),
        Index("ix_order_reports_order", "order_id", "version"),
    )


class OrderReportTest(Base):
    """Which of the order's tests a report covers. ``current`` falls to false when the report is superseded."""
    __tablename__ = "order_report_tests"

    report_id: Mapped[uuid.UUID] = _fk("order_reports")
    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    test_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))

    __table_args__ = (
        PrimaryKeyConstraint("report_id", "test_id", name="pk_order_report_tests"),
        #: Only a test that is ON the order can be reported.
        ForeignKeyConstraint(["order_id", "test_id"], ["order_items.order_id", "order_items.test_id"],
                             name="fk_order_report_tests_item", ondelete="RESTRICT"),
        ForeignKeyConstraint(["report_id", "order_id"], ["order_reports.id", "order_reports.order_id"],
                             name="fk_order_report_tests_report_order", ondelete="RESTRICT"),
        #: One CURRENT report per test: a reported result changes only by a correction (R4B-5).
        Index("uq_order_report_tests_current", "order_id", "test_id", unique=True,
              postgresql_where=text("current")),
    )


class ResultValue(Base):
    """One structured value of a report (FHIR Observation-shaped). Never rewritten."""
    __tablename__ = "result_values"

    id: Mapped[uuid.UUID] = _id()
    report_id: Mapped[uuid.UUID] = _fk("order_reports")
    #: The ordered test (or panel) this value belongs to — one of the report's covered tests.
    covered_test_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    #: The catalogue entry reported: the covered test itself or a component of the covered panel.
    test_id: Mapped[uuid.UUID] = _fk("catalogue_tests")
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    #: A component the catalogue does not list separately (e.g. "Neutrophils" in a CBC).
    analyte: Mapped[str | None] = mapped_column(String(80), nullable=True)
    #: The lab's LOINC for an analyte, else the catalogue's (verified) code; NULL when neither exists.
    loinc_code: Mapped[str | None] = mapped_column(String(10), nullable=True)
    value_quantity: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    comparator: Mapped[str | None] = mapped_column(String(2), nullable=True)
    value_text: Mapped[str | None] = mapped_column(String(200), nullable=True)
    unit: Mapped[str | None] = mapped_column(String(30), nullable=True)
    reference_low: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    reference_high: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    reference_text: Mapped[str | None] = mapped_column(String(120), nullable=True)
    flag: Mapped[ResultFlag | None] = mapped_column(SAEnum(ResultFlag, name="result_flag"), nullable=True)
    comment: Mapped[str | None] = mapped_column(String(500), nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(["report_id", "covered_test_id"], ["order_report_tests.report_id",
                                                                 "order_report_tests.test_id"],
                             name="fk_result_values_covered", ondelete="RESTRICT"),
        UniqueConstraint("report_id", "position", name="uq_result_values_position"),
        CheckConstraint("(value_quantity IS NULL) <> (value_text IS NULL)", name="ck_result_values_one_value"),
        CheckConstraint("comparator IS NULL OR (value_quantity IS NOT NULL AND comparator IN ('<', '<=', '>', '>='))",
                        name="ck_result_values_comparator"),
        CheckConstraint("reference_low IS NULL OR reference_high IS NULL OR reference_low <= reference_high",
                        name="ck_result_values_range"),
        CheckConstraint("loinc_code IS NULL OR loinc_code ~ '^[0-9]{1,7}-[0-9]$'", name="ck_result_values_loinc"),
    )


class CriticalAlert(Base):
    """A critical report of a doctor's order (design §4.2a): who was paged, when it is due to escalate, who
    acknowledged. Family orders (no doctor) have none (R4B-15)."""
    __tablename__ = "critical_alerts"

    id: Mapped[uuid.UUID] = _id()
    order_id: Mapped[uuid.UUID] = _fk("orders")
    report_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("order_reports.id",
                                                                                ondelete="RESTRICT"),
                                                 nullable=False, unique=True)
    doctor_id: Mapped[uuid.UUID | None] = _fk("doctors", nullable=True)
    #: Plan 05: DOCTOR_ORDER (a doctor was paged) or NO_DOCTOR (a family order: the lab phones the patient).
    kind: Mapped[CriticalAlertKind] = mapped_column(SAEnum(CriticalAlertKind, name="critical_alert_kind"),
                                                    nullable=False, default=CriticalAlertKind.DOCTOR_ORDER,
                                                    server_default="DOCTOR_ORDER")
    raised_at: Mapped[datetime] = _db_now()
    #: DATABASE clock: raise + CRITICAL_ESCALATE_AFTER_MINUTES, or the raise itself when nothing reached the doctor.
    escalate_due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: Whether a text went to the doctor's own phone (a login with a phone).
    doctor_texted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    admins_texted: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0, server_default=text("0"))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acknowledged_by_actor_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    acknowledged_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    #: DOCTOR (the ordering doctor), CLINIC_ADMIN, or API_KEY (the clinic's key or its EHR, with X-Actor-Id).
    acknowledged_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # ---- round 1 (spec I-4, data I-3/m-4): whom the escalation reached; "nobody" is recorded, never "done"
    clinic_contact_texted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                                        server_default=text("false"))
    #: People texted by the escalation (admins other than the ordering doctor, or the clinic's contact phone).
    escalated_to: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0, server_default=text("0"))
    #: Set when the escalation could reach nobody (retried hourly; the lab and the operator see it).
    unreached_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: The escalation's OWN failure counter (never poisoned by another timer of the order).
    escalation_failures: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0,
                                                     server_default=text("0"))
    escalation_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Round 2 (D-2): the sender's or the clinic's software was told at raise (a webhook was queued).
    webhook_notified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                                   server_default=text("false"))
    #: Review round 1 (G-6): the family app's acknowledgement — recorded once (who, when); it closes nothing.
    seen_in_app_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    seen_in_app_by: Mapped[str | None] = mapped_column(String(128), nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(["report_id", "order_id"], ["order_reports.id", "order_reports.order_id"],
                             name="fk_critical_alerts_report_order", ondelete="RESTRICT"),
        CheckConstraint("(acknowledged_at IS NULL) = (acknowledged_by IS NULL) AND "
                        "(acknowledged_at IS NULL) = (acknowledged_role IS NULL)", name="ck_critical_alerts_ack"),
        CheckConstraint("acknowledged_role IS NULL OR acknowledged_role IN ('DOCTOR', 'CLINIC_ADMIN', 'API_KEY', "
                        "'LAB', 'APP_USER', 'OPERATOR')", name="ck_critical_alerts_role"),
        CheckConstraint("(seen_in_app_at IS NULL) = (seen_in_app_by IS NULL)", name="ck_critical_alerts_seen"),
        # Review round 1 (G-6): only the LAB or the OPERATOR closes a NO_DOCTOR alert, and they close nothing else.
        # NOT VALID in the database (migration 0047): closures written before it are not checked (NB-024).
        CheckConstraint("(acknowledged_role IS NULL OR acknowledged_role NOT IN ('LAB', 'OPERATOR') OR kind = 'NO_DOCTOR') "
                        "AND (kind <> 'NO_DOCTOR' OR acknowledged_role IS NULL OR acknowledged_role IN ('LAB', 'OPERATOR'))",
                        name="ck_critical_alerts_role_kind"),
        CheckConstraint("(kind = 'NO_DOCTOR') = (doctor_id IS NULL)", name="ck_critical_alerts_kind"),
        Index("ix_critical_alerts_order", "order_id"),
        Index("ix_critical_alerts_due", "escalate_due_at",
              postgresql_where=text("acknowledged_at IS NULL AND escalated_at IS NULL")),
    )


#: Plan 05: each channel carries its own evidence; plan 06 (migration 0057): ONLY its own (the carry-forward tightening:
#: an ORDER_PHONE_LINK row can no longer carry an api key), plus the two ABDM channels.
#: Plan 06 review round 2 (Q-1, migration 0068): the question versions; a PHR-app link answers ABDM's own screen.
ABHA_QUESTION_SQL = ("question_version IN ('ABHA_Q1', 'ABDM_PHR_LINK_1') "
                     "AND (channel = 'ABDM_PHR_LINK') = (question_version = 'ABDM_PHR_LINK_1')")
ABHA_EVIDENCE_SQL = (
    "CASE channel::text "
    "WHEN 'ORDER_PHONE_LINK' THEN num_nonnulls(patient_link_id, patient_session_id) = 2 "
    "AND num_nonnulls(api_key_id, declared_actor, abha_verification_id, callback_id) = 0 "
    "WHEN 'FAMILY_APP' THEN num_nonnulls(api_key_id, declared_actor) = 2 "
    "AND num_nonnulls(patient_link_id, patient_session_id, abha_verification_id, callback_id) = 0 "
    "WHEN 'ABHA_HOLDER_OTP' THEN abha_verification_id IS NOT NULL "
    "AND num_nonnulls(patient_link_id, patient_session_id, api_key_id, declared_actor, callback_id) = 0 "
    "WHEN 'ABDM_PHR_LINK' THEN callback_id IS NOT NULL "
    "AND num_nonnulls(patient_link_id, patient_session_id, api_key_id, declared_actor, abha_verification_id) = 0 "
    "WHEN 'CLINIC' THEN abha_verification_id IS NOT NULL "
    "AND num_nonnulls(patient_link_id, patient_session_id, api_key_id, declared_actor, callback_id) = 0 "
    "ELSE false END")


class AbhaAgreement(Base):
    """The patient's answer to "Add this report to your ABHA record?" for one order (design §8.2). Append-only: a
    change of mind is a new row; the latest wins."""
    __tablename__ = "abha_agreements"

    id: Mapped[uuid.UUID] = _id()
    order_id: Mapped[uuid.UUID] = _fk("orders")
    decision: Mapped[AbhaDecision] = mapped_column(SAEnum(AbhaDecision, name="abha_decision"), nullable=False)
    channel: Mapped[AgreementChannel] = mapped_column(SAEnum(AgreementChannel, name="abha_agreement_channel"),
                                                      nullable=False)
    patient_link_id: Mapped[uuid.UUID | None] = _fk("patient_links", nullable=True)
    patient_session_id: Mapped[uuid.UUID | None] = _fk("patient_sessions", nullable=True)
    #: Plan 05 (P5-16): the family app's answer — its key, and the person it declared (``X-Actor-Id``). A CHECK makes
    #: each channel carry its own evidence (link + session, or key + person).
    api_key_id: Mapped[uuid.UUID | None] = _fk("api_keys", nullable=True)
    declared_actor: Mapped[str | None] = mapped_column(String(128), nullable=True)
    #: Plan 06: the evidence of the two ABDM channels (ABHA_HOLDER_OTP, ABDM_PHR_LINK).
    abha_verification_id: Mapped[uuid.UUID | None] = _fk("abha_verifications", nullable=True)
    callback_id: Mapped[uuid.UUID | None] = _fk("abdm_callbacks", nullable=True)
    #: Round 2 (security N-4): stamped when the row is written, AFTER the order lock — so the answer that commits last
    #: has the highest ``seq`` (the decision is the row with the highest seq), and ``recorded_at`` is that moment.
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                  server_default=text("clock_timestamp()"))
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    #: Plan 06 review round 2 (Q-1): the question this row answers (``results.abha.QUESTIONS``) — the wording shown.
    question_version: Mapped[str] = mapped_column(String(32), nullable=False, server_default=text("'ABHA_Q1'"))

    __table_args__ = (Index("ix_abha_agreements_order", "order_id", "recorded_at"),
                      Index("ix_abha_agreements_order_seq", "order_id", "seq"),
                      CheckConstraint(ABHA_EVIDENCE_SQL, name="ck_abha_agreements_evidence"),
                      CheckConstraint(ABHA_QUESTION_SQL, name="ck_abha_agreements_question"))


class AbhaPublication(Base):
    """Plan 07 review round 1 (K-6, K-9): plan 06's OWN fact that one report chain (its ROOT report) was published to the
    patient's ABHA record. Written by ``results.abha.record_publication`` in the publish transaction, with no billing
    import and no billing lock; the billing sweep turns it into REPORT_PUBLISHED_TO_ABHA, as it does for completions.
    Append-only (trigger + grants); a trigger checks the report is the root of this order and lab."""
    __tablename__ = "abha_publications"

    id: Mapped[uuid.UUID] = _id()
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False, unique=True)
    order_id: Mapped[uuid.UUID] = _fk("orders")
    root_report_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("order_reports.id",
                                                                                     ondelete="RESTRICT"),
                                                      nullable=False, unique=True)
    lab_member_id: Mapped[uuid.UUID] = _fk("members")
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                  server_default=text("clock_timestamp()"))


class FileLink(Base):
    """A short-lived download link (ruling R4B-3): issued after authorisation to one credential for one file."""
    __tablename__ = "file_links"

    id: Mapped[uuid.UUID] = _id()
    file_id: Mapped[uuid.UUID] = _fk("report_files")
    report_id: Mapped[uuid.UUID] = _fk("order_reports")
    order_id: Mapped[uuid.UUID] = _fk("orders")
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    #: DATABASE clock (now() + REPORT_LINK_TTL_SECONDS).
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    issued_to_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    issued_to: Mapped[str] = mapped_column(String(128), nullable=False)
    issued_key_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    issued_member_id: Mapped[uuid.UUID | None] = _fk("members", nullable=True)
    #: Round 1 (security I-2): the dashboard membership that asked; re-checked (not revoked) at download.
    issued_membership_id: Mapped[uuid.UUID | None] = _fk("memberships", nullable=True)
    #: Round 2 (security N-2): the dashboard session that asked; signed out or expired → the link stops.
    issued_session_id: Mapped[uuid.UUID | None] = _fk("user_sessions", nullable=True)
    patient_session_id: Mapped[uuid.UUID | None] = _fk("patient_sessions", nullable=True)
    uses: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _db_now()

    __table_args__ = (Index("ix_file_links_file", "file_id"),)


class OrderTestNotPerformed(Base):
    """Round 1, ruling O-1: a test of the order the lab could not perform (reason + its own words). Never rewritten.
    The order completes when every test is reported or not performed; a not-performed test cannot be reported."""
    __tablename__ = "order_tests_not_performed"

    id: Mapped[uuid.UUID] = _id()
    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    test_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    send_id: Mapped[uuid.UUID] = _fk("order_sends")
    lab_member_id: Mapped[uuid.UUID] = _fk("members")
    reason: Mapped[NotPerformedReason] = mapped_column(SAEnum(NotPerformedReason, name="test_not_performed_reason"),
                                                       nullable=False)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    recorded_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = _db_now()
    #: Round 2 (ruling D-4): the lab reported the test after all — set once, by that report.
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cleared_by_report_id: Mapped[uuid.UUID | None] = _fk("order_reports", nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(["order_id", "test_id"], ["order_items.order_id", "order_items.test_id"],
                             name="fk_order_tests_not_performed_item", ondelete="RESTRICT"),
        #: Round 3 (E-8): a mark belongs to the lab's send — one open mark per (order, send, test).
        Index("uq_order_tests_not_performed_active", "order_id", "send_id", "test_id", unique=True,
              postgresql_where=text("cleared_at IS NULL")),
    )


class OrderReportRepeat(Base):
    """Round 2 (data N-2): a test a cumulative report REPEATED with identical values (ruling O-3). Its values stay
    with the report that holds the test; this row lets a later correction mark the cumulative report."""
    __tablename__ = "order_report_repeats"

    report_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    test_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    #: Round 3 (E-4): the report that held the test when the repeat was checked — when the current holder is another
    #: report (corrected, withdrawn, restored), the cumulative report is marked at read time.
    matched_report_id: Mapped[uuid.UUID | None] = _fk("order_reports", nullable=True)
    created_at: Mapped[datetime] = _db_now()

    __table_args__ = (
        PrimaryKeyConstraint("report_id", "test_id", name="pk_order_report_repeats"),
        ForeignKeyConstraint(["report_id", "order_id"], ["order_reports.id", "order_reports.order_id"],
                             name="fk_order_report_repeats_report_order", ondelete="RESTRICT"),
        ForeignKeyConstraint(["order_id", "test_id"], ["order_items.order_id", "order_items.test_id"],
                             name="fk_order_report_repeats_item", ondelete="RESTRICT"),
    )


class CriticalAlertContact(Base):
    """Round 2 (D-1, data N-12): one row per text an escalation sent — or failed to send — per recipient. The hourly
    retry texts nobody twice; the ordering doctor gets at most 3 texts per alert."""
    __tablename__ = "critical_alert_contacts"

    id: Mapped[uuid.UUID] = _id()
    alert_id: Mapped[uuid.UUID] = _fk("critical_alerts")
    kind: Mapped[ContactKind] = mapped_column(SAEnum(ContactKind, name="critical_contact_kind"), nullable=False)
    user_id: Mapped[uuid.UUID | None] = _fk("users", nullable=True)
    outcome: Mapped[ContactOutcome] = mapped_column(SAEnum(ContactOutcome, name="critical_contact_outcome"),
                                                    nullable=False)
    created_at: Mapped[datetime] = _db_now()

    __table_args__ = (Index("ix_critical_alert_contacts_alert", "alert_id"),)


# Plan 06 (migration 0057): the interpreter.
# The CHECK constraints the migrations create on these tables, declared here so the model metadata names them all
# (tests/test_review_round3.py compares names); the text is the database's own definition (pg_get_constraintdef).
def _declare_checks() -> None:
    from sqlalchemy import CheckConstraint
    for model, name, sql in (
    (OrderReport, "ck_order_reports_interpreter",
     "(((interpreter_name IS NULL) = (interpreter_registration IS NULL)) AND ((interpreter_hpr_id IS NULL) OR ((interpreter_name IS NOT NULL) AND ((interpreter_hpr_id)::text ~ '^[0-9]{14}$'::text))))"),
    ):
        model.__table__.append_constraint(CheckConstraint(sql, name=name))


_declare_checks()
