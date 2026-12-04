"""Orders (plan 04A): patients per sender, orders, their tests, every send to a lab with its price snapshot, the
append-only order history, and the patient's link and short session.

★ PATIENT DATA. A patient's name, birth date/age and sex live ONLY in ``patients``; the order's phone (where OTPs and
  links go) and the ABHA number are protected values (digest + Fernet + mask + key fingerprints, rotated by
  ``app/security/rotation.py``). Nothing here is copied into logs, audit details, outbox or webhook payloads.
★ A PATIENT RECORD BELONGS TO ITS SENDER (design §7.5): ``patients.owner_member_id`` is the member whose credential
  placed the order; ``sender_ref`` is that member's own reference. Records of different senders are never joined by
  phone or name (only a verified ABHA may join them, plan 06).
★ HISTORY. ``order_events`` is append-only (trigger + no UPDATE/DELETE grant), one row per change with a per-order
  sequence number (``orders.event_seq`` is the last one used, incremented under the order's row lock).
★ Nothing is deleted by the service (no DELETE grant on any table here).
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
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
from app.members.models import MemberKind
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
    choice_check_sql,
)

#: The order's clinical note: free text for the lab (newlines allowed). Never logged, never in a payload.
NOTE_MAX = 2000


def _now() -> datetime:
    return datetime.now(timezone.utc)


#: Plan 05 (P5-6): whose record space a patient (and an order's patient) belongs to — the clinic, or the family app's
#: account. Stored, generated, NOT NULL on both tables; ``fk_orders_patient_owner`` includes it, so a clinic-less order
#: can never point at a clinic's record or at another account's record (the MATCH SIMPLE gap of plan 04A round 3).
PATIENT_SCOPE_SQL = "COALESCE(clinic_member_id::text, 'acct:' || family_account_ref)"


def patient_scope_of(clinic_id: uuid.UUID | None, account_ref: str | None) -> str:
    return str(clinic_id) if clinic_id is not None else f"acct:{account_ref}"


#: Plan 05 (P5-3, P5-4): a family order is exactly "an APP order with no clinic"; it carries every family fact and no
#: clinical note or urgency; a minor's order rests on a parent's or guardian's consent; SELF means the account holder.
FAMILY_SHAPE_SQL = (
    "((sender_kind = 'APP' AND clinic_member_id IS NULL) = (family_account_ref IS NOT NULL)) "
    "AND (family_account_ref IS NULL) = (family_relationship IS NULL) "
    "AND (family_account_ref IS NULL) = (patient_is_minor IS NULL) "
    "AND (family_account_ref IS NULL) = (consent_basis IS NULL) "
    "AND (family_account_ref IS NULL) = (consent_recorded_at IS NULL) "
    "AND (family_account_ref IS NULL) = (consent_text_version IS NULL) "
    "AND (family_account_ref IS NULL OR (urgency = 'ROUTINE' AND clinical_note IS NULL "
    "AND patient_is_minor = (consent_basis = 'PARENT_OR_GUARDIAN_OF_MINOR') "
    "AND (consent_basis = 'SELF') = (family_relationship = 'SELF')))"
)


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                         server_default=text("gen_random_uuid()"))


def _member_fk(nullable: bool = False) -> Mapped:
    return mapped_column(UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"), nullable=nullable)


def _enum(cls, name: str, nullable: bool = False) -> Mapped:
    return mapped_column(SAEnum(cls, name=name), nullable=nullable)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, default=_now, server_default=text("now()"))


class Patient(Base):
    __tablename__ = "patients"

    id: Mapped[uuid.UUID] = _id()
    owner_member_id: Mapped[uuid.UUID] = _member_fk()
    #: Round 1 (C1): the clinic the record belongs to — the owner itself for a clinic; for an EHR/EMR app, the clinic
    #: it ordered for (an app's "MRN-77" at clinic A and at clinic B are two people); NULL for a family app (plan 05).
    clinic_member_id: Mapped[uuid.UUID | None] = _member_fk(nullable=True)
    #: Plan 05: the family app's account the record belongs to (exactly one of this and ``clinic_member_id``).
    family_account_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    patient_scope: Mapped[str] = mapped_column(Text, Computed(PATIENT_SCOPE_SQL, persisted=True), nullable=False)
    #: The sender's own patient reference (optional). Refused if it looks like a phone, ABHA or Aadhaar number.
    sender_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    birth_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    #: When only an age is known: the age and when it was given.
    age_years: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    age_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True,
                                                             server_default=text("now()"))
    sex: Mapped[Sex] = _enum(Sex, "patient_sex")
    # ---- ABHA number (optional), protected exactly like plan 01's crypto; verification is plan 06.
    abha_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    abha_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    abha_mask: Mapped[str | None] = mapped_column(String(20), nullable=True)
    abha_checksum_valid: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    abha_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Plan 06 (P6-16): the ABHA ADDRESS, protected like the number (digest purpose ``abha_address``); unverified.
    abha_address_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    abha_address_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    abha_address_mask: Mapped[str | None] = mapped_column(String(40), nullable=True)
    hmac_key_fp: Mapped[str | None] = mapped_column(String(16), nullable=True)
    enc_key_fp: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 onupdate=_now, server_default=text("now()"))
    #: Review round 2 (H-2): a family patient's relationship to the account holder, fixed by its first order (frozen by
    #: ``trg_patients_relationship_frozen``; every order carries it — ``fk_orders_patient_relationship``); NULL for a
    #: clinic's patient. One SELF patient per (app, account): ``uq_patients_one_self``.
    family_relationship: Mapped[Relationship | None] = _enum(Relationship, "order_family_relationship", nullable=True)

    __table_args__ = (
        #: The target of ``fk_orders_patient_owner``: an order's patient belongs to its sender AND its scope (the clinic,
        #: or the family app's account — plan 05, P5-6).
        UniqueConstraint("id", "owner_member_id", "patient_scope", name="uq_patients_id_owner_scope"),
        CheckConstraint("(clinic_member_id IS NULL) <> (family_account_ref IS NULL)", name="ck_patients_scope_source"),
        CheckConstraint("(birth_date IS NULL) <> (age_years IS NULL)", name="ck_patients_birth_date_or_age"),
        CheckConstraint("age_years IS NULL OR age_years BETWEEN 0 AND 130", name="ck_patients_age_range"),
        CheckConstraint("(abha_digest IS NULL) = (abha_encrypted IS NULL) AND (abha_digest IS NULL) = "
                        "(abha_mask IS NULL) AND (abha_digest IS NULL) = (abha_checksum_valid IS NULL)",
                        name="ck_patients_abha_complete"),
        CheckConstraint("abha_digest IS NULL OR (hmac_key_fp IS NOT NULL AND enc_key_fp IS NOT NULL)",
                        name="ck_patients_protected_fp"),
        Index("uq_patients_owner_clinic_ref", "owner_member_id", "patient_scope", "sender_ref", unique=True,
              postgresql_where=text("sender_ref IS NOT NULL")),
        Index("ix_patients_owner", "owner_member_id"),
        Index("ix_patients_abha_digest", "abha_digest"),
        CheckConstraint("(family_account_ref IS NULL) = (family_relationship IS NULL)",
                        name="ck_patients_family_relationship"),
        UniqueConstraint("id", "family_relationship", name="uq_patients_id_relationship"),
        Index("uq_patients_one_self", "owner_member_id", "family_account_ref", unique=True,
              postgresql_where=text("family_relationship = 'SELF'")),
    )


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = _id()
    #: What is ordered (round 1, I4): 'LAB' in release 1; the transition trigger is keyed by it.
    order_kind: Mapped[OrderKind] = mapped_column(SAEnum(OrderKind, name="order_kind"), nullable=False,
                                                  default=OrderKind.LAB, server_default="LAB")
    #: The member whose credential placed the order (a clinic, or an app acting for one).
    sender_member_id: Mapped[uuid.UUID] = _member_fk()
    sender_kind: Mapped[MemberKind] = _enum(MemberKind, "member_kind")
    #: The clinic the order is from (= sender for clinic orders; the authorising clinic for an EHR/EMR app;
    #: NULL for a family app's order, plan 05).
    clinic_member_id: Mapped[uuid.UUID | None] = _member_fk(nullable=True)
    doctor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("doctors.id",
                                                                                       ondelete="RESTRICT"),
                                                        nullable=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("patients.id", ondelete="RESTRICT"),
                                                  nullable=False)
    # ---- plan 05: a family order (a PHR app, no clinic). Set at creation, never updated; never logged or in a payload.
    #: The app's own account id of the account holder who ordered.
    family_account_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: The patient's relationship to the account holder (attested by the app, P5-4).
    family_relationship: Mapped[Relationship | None] = _enum(Relationship, "order_family_relationship", nullable=True)
    #: Under 18 on India's date when the order was placed (worked out here, never taken from the app).
    patient_is_minor: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    consent_basis: Mapped[ConsentBasis | None] = _enum(ConsentBasis, "order_consent_basis", nullable=True)
    consent_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consent_text_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    patient_scope: Mapped[str] = mapped_column(Text, Computed(PATIENT_SCOPE_SQL, persisted=True), nullable=False)
    door: Mapped[Door] = _enum(Door, "order_door")
    entered_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    #: Signed-in user id, the API key's declared actor, or ``key:<id>`` (audit.actor_handle).
    entered_by: Mapped[str] = mapped_column(String(128), nullable=False)
    entered_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    entered_by_key_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("api_keys.id", ondelete="RESTRICT"), nullable=True)
    urgency: Mapped[Urgency] = _enum(Urgency, "order_urgency")
    clinical_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # ---- structured clinical details for the lab (round 1, O-14): never in a webhook (only "present")
    fasting: Mapped[TriState | None] = _enum(TriState, "order_tri_state", nullable=True)
    pregnancy: Mapped[Pregnancy | None] = _enum(Pregnancy, "order_pregnancy", nullable=True)
    lmp_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # ---- the patient AS SENT WITH THIS ORDER (round 1, C1): a later order may update the sender's record, never this
    patient_name: Mapped[str] = mapped_column(String(120), nullable=False)
    patient_birth_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    patient_age_years: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    patient_age_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    patient_sex: Mapped[Sex] = _enum(Sex, "patient_sex")
    #: The ABHA number sent with THIS order (protected; covered by the same key fingerprints as the phone).
    abha_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    abha_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    abha_mask: Mapped[str | None] = mapped_column(String(20), nullable=True)
    abha_checksum_valid: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    #: Plan 06 (P6-16): the ABHA ADDRESS as sent with this order — protected, unverified until P6-14.
    abha_address_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    abha_address_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    abha_address_mask: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # ---- the order's phone: where the patient's link and OTPs go (protected)
    phone_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    phone_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    phone_mask: Mapped[str] = mapped_column(String(16), nullable=False)
    hmac_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    enc_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    # ---- state
    status: Mapped[OrderStatus] = _enum(OrderStatus, "order_status")
    #: Written by the DATABASE clock (DONT-DO #30): timers compare it with now().
    status_changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                        server_default=text("now()"))
    event_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    # ---- the lab choice (design §4.4)
    choice_mode: Mapped[ChoiceMode] = _enum(ChoiceMode, "order_choice_mode")
    chosen_by: Mapped[ChosenBy | None] = _enum(ChosenBy, "order_chosen_by", nullable=True)
    chosen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    suggested_lab_member_id: Mapped[uuid.UUID | None] = _member_fk(nullable=True)
    lab_member_id: Mapped[uuid.UUID | None] = _member_fk(nullable=True)
    #: The current (latest) send; no foreign key (order_sends points back here).
    current_send_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("order_sends.id", ondelete="RESTRICT", name="fk_orders_current_send",
                                       use_alter=True), nullable=True)
    # ---- what needs the clinic's attention, and timer stamps (reset when the status changes)
    attention: Mapped[Attention | None] = _enum(Attention, "order_attention", nullable=True)
    reminded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    not_accepted_alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: ACCEPTED with no progress: alerted once per wait (round 1, I3c).
    stall_alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Plan 04B round 1 (data I-2): the last report / not-performed / recollection without a status change — the
    #: result-stall clock runs from the later of this and ``status_changed_at`` (DATABASE clock).
    result_progress_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Plan 04B round 2 (ruling D-7): the order's event seq when the clinic side (doctor, staff, its key or EHR) last
    #: read the results or acknowledged — "corrected", "withdrawn" and "not performed" flags clear on review.
    results_reviewed_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Round 3 (E-5): the last completion/correction/withdrawal text, and when a merged follow-up is due (texts within
    #: RESULT_TEXT_MERGE_MINUTES of the last one are folded into ONE later text that points to the current link).
    result_texted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result_text_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Timer handling that failed for this order; skipped after TIMER_MAX_FAILURES (round 1, I7).
    timer_failures: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0, server_default=text("0"))
    #: When it last failed (round 2): a poisoned order is retried TIMER_RETRY_AFTER_MINUTES later, not never.
    timer_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # ---- "decide later" code: only its SHA-256 is stored; live only while AWAITING_PATIENT_CHOICE
    code_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    code_issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_reason: Mapped[CancelReason | None] = _enum(CancelReason, "order_cancel_reason", nullable=True)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 onupdate=_now, server_default=text("now()"))

    __table_args__ = (
        ForeignKeyConstraint(["patient_id", "sender_member_id", "patient_scope"],
                             ["patients.id", "patients.owner_member_id", "patients.patient_scope"],
                             name="fk_orders_patient_owner", ondelete="RESTRICT"),
        #: Review round 2 (H-2): an order for a family patient carries that patient's (frozen) relationship.
        ForeignKeyConstraint(["patient_id", "family_relationship"], ["patients.id", "patients.family_relationship"],
                             name="fk_orders_patient_relationship", ondelete="RESTRICT"),
        CheckConstraint(FAMILY_SHAPE_SQL, name="ck_orders_family_shape"),
        CheckConstraint("sender_kind IN ('CLINIC', 'APP')", name="ck_orders_sender_kind"),
        CheckConstraint("sender_kind <> 'CLINIC' OR (clinic_member_id = sender_member_id AND doctor_id IS NOT NULL)",
                        name="ck_orders_clinic_has_doctor"),
        CheckConstraint("sender_kind <> 'APP' OR ((clinic_member_id IS NULL) = (doctor_id IS NULL))",
                        name="ck_orders_app_clinic_and_doctor"),
        CheckConstraint("choice_mode <> 'DOCTOR_PRESELECTED' OR (doctor_id IS NOT NULL "
                        "AND suggested_lab_member_id IS NOT NULL)", name="ck_orders_preselection"),
        CheckConstraint("status NOT IN ('SENT', 'ACCEPTED', 'SAMPLE_COLLECTED', 'IN_TESTING', 'REPORT_READY', "
                        "'COMPLETED', 'CLOSED_NOT_PERFORMED') OR (lab_member_id IS NOT NULL AND chosen_by IS NOT NULL "
                        "AND current_send_id IS NOT NULL)", name="ck_orders_sent_has_lab"),
        CheckConstraint("code_digest IS NULL OR status = 'AWAITING_PATIENT_CHOICE'", name="ck_orders_code_live"),
        CheckConstraint(f"char_length(clinical_note) <= {NOTE_MAX}", name="ck_orders_note_length"),
        CheckConstraint("event_seq >= 0", name="ck_orders_event_seq"),
        CheckConstraint("(patient_birth_date IS NULL) <> (patient_age_years IS NULL)", name="ck_orders_patient_age"),
        CheckConstraint("(abha_digest IS NULL) = (abha_encrypted IS NULL) AND (abha_digest IS NULL) = "
                        "(abha_mask IS NULL) AND (abha_digest IS NULL) = (abha_checksum_valid IS NULL)",
                        name="ck_orders_abha_complete"),
        Index("ix_orders_lab_changed", "lab_member_id", "status_changed_at"),
        Index("uq_orders_code_digest", "code_digest", unique=True, postgresql_where=text("code_digest IS NOT NULL")),
        Index("ix_orders_clinic_created", "clinic_member_id", "created_at"),
        Index("ix_orders_sender_created", "sender_member_id", "created_at"),
        Index("ix_orders_doctor_created", "doctor_id", "created_at"),
        Index("ix_orders_lab_status", "lab_member_id", "status"),
        Index("ix_orders_status_changed", "status", "status_changed_at"),
        Index("ix_orders_patient", "patient_id"),
        #: Plan 05 review round 1 (G-8): the per-(app, phone) order ceiling and the per-(sender, phone) resend count.
        Index("ix_orders_sender_phone_created", "sender_member_id", "phone_digest", "created_at"),
        #: Plan 06 review round 1 (P-14, migration 0066): discovery's lookup by the phone ABDM verified.
        Index("ix_orders_lab_phone", "lab_member_id", "phone_digest"),
    )


class OrderItem(Base):
    """The catalogue tests on an order (fixed at creation)."""
    __tablename__ = "order_items"

    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("orders.id", ondelete="RESTRICT"),
                                                nullable=False)
    test_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True),
                                               ForeignKey("catalogue_tests.id", ondelete="RESTRICT"), nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)

    __table_args__ = (PrimaryKeyConstraint("order_id", "test_id", name="pk_order_items"),
                      UniqueConstraint("order_id", "position", name="uq_order_items_position"))


class OrderSend(Base):
    """One sending of the order to one lab: who chose it, how, on what evidence, and the price at that moment."""
    __tablename__ = "order_sends"

    id: Mapped[uuid.UUID] = _id()
    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("orders.id", ondelete="RESTRICT"),
                                                nullable=False)
    seq_no: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    lab_member_id: Mapped[uuid.UUID] = _member_fk()
    choice_mode: Mapped[ChoiceMode] = _enum(ChoiceMode, "order_choice_mode")
    chosen_by: Mapped[ChosenBy] = _enum(ChosenBy, "order_chosen_by")
    evidence: Mapped[ChoiceEvidence] = _enum(ChoiceEvidence, "order_choice_evidence")
    #: Who gave the evidence: API_KEY / DASHBOARD_USER (clinic staff, lab staff) or PATIENT_LINK.
    evidence_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    evidence_actor: Mapped[str] = mapped_column(String(128), nullable=False)
    #: The patient link (link choices) or the OTP challenge (code at the lab) that proves it.
    evidence_ref: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    total_price_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_reason: Mapped[SendEnd | None] = _enum(SendEnd, "order_send_end", nullable=True)
    decline_reason: Mapped[DeclineReason | None] = _enum(DeclineReason, "order_decline_reason", nullable=True)
    #: The lab's own words when declining or releasing (shown to the clinic; never logged, never in a payload).
    decline_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: Round 1 (I3): why an accepted order was given back; why the sample must be taken again (the latest time).
    release_reason: Mapped[ReleaseReason | None] = _enum(ReleaseReason, "order_release_reason", nullable=True)
    recollection_reason: Mapped[RecollectionReason | None] = _enum(RecollectionReason, "order_recollection_reason",
                                                                   nullable=True)
    recollection_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: Round 2: the lab's own words when RELEASING (no longer written into decline_note).
    release_note: Mapped[str | None] = mapped_column(String(500), nullable=True)

    __table_args__ = (
        UniqueConstraint("order_id", "seq_no", name="uq_order_sends_seq"),
        CheckConstraint("total_price_paise > 0", name="ck_order_sends_total"),
        CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name="ck_order_sends_end"),
        CheckConstraint("decline_reason IS NULL OR end_reason = 'DECLINED'", name="ck_order_sends_decline"),
        CheckConstraint("release_reason IS NULL OR end_reason::text = 'RELEASED'", name="ck_order_sends_release"),
        #: "No silent auto-send" in the database: only the combinations in states.ALLOWED_CHOICES.
        CheckConstraint(choice_check_sql(), name="ck_order_sends_choice"),
        Index("ix_order_sends_lab", "lab_member_id", "sent_at"),
    )


class OrderSendPrice(Base):
    """The lab's own price for each test at the moment the order was SENT (prices change daily; no history table)."""
    __tablename__ = "order_send_prices"

    send_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("order_sends.id", ondelete="RESTRICT"),
                                               nullable=False)
    test_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True),
                                               ForeignKey("catalogue_tests.id", ondelete="RESTRICT"), nullable=False)
    price_paise: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (PrimaryKeyConstraint("send_id", "test_id", name="pk_order_send_prices"),
                      CheckConstraint("price_paise > 0", name="ck_order_send_prices_positive"))


class OrderEvent(Base):
    """One change in an order's life: who, when, through which door. Append-only."""
    __tablename__ = "order_events"

    id: Mapped[uuid.UUID] = _id()
    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("orders.id", ondelete="RESTRICT"),
                                                nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[EventKind] = _enum(EventKind, "order_event_kind")
    from_status: Mapped[OrderStatus | None] = _enum(OrderStatus, "order_status", nullable=True)
    to_status: Mapped[OrderStatus] = _enum(OrderStatus, "order_status")
    reason: Mapped[EventReason | None] = _enum(EventReason, "order_event_reason", nullable=True)
    #: Round 2 (history kept): each recollection's own reason, and the lab's own words for it (shown to the sender;
    #: never in a webhook, never logged).
    recollection_reason: Mapped[RecollectionReason | None] = _enum(RecollectionReason, "order_recollection_reason",
                                                                   nullable=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    send_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("order_sends.id", ondelete="RESTRICT", name="fk_order_events_send"),
        nullable=True)
    #: The lab this event concerns (the lab of ``send_id``), for scoping and webhooks.
    lab_member_id: Mapped[uuid.UUID | None] = _member_fk(nullable=True)
    #: Plan 04B: the report a result event is about (added, corrected, critical; and the status change it caused).
    report_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("order_reports.id", ondelete="RESTRICT", name="fk_order_events_report",
                                       use_alter=True), nullable=True)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor: Mapped[str | None] = mapped_column(String(128), nullable=True)
    actor_member_id: Mapped[uuid.UUID | None] = _member_fk(nullable=True)
    door: Mapped[Door] = _enum(Door, "order_door")
    #: Set by the database clock on insert (trigger).
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                 server_default=text("now()"))

    __table_args__ = (
        UniqueConstraint("order_id", "seq", name="uq_order_events_seq"),
        CheckConstraint("seq > 0", name="ck_order_events_seq"),
        Index("ix_order_events_created", "created_at"),
    )


class LinkPurpose(enum.StrEnum):
    """Plan 04B (ruling R4B-10): what a patient link is for. One live link per order, whatever its purpose."""
    CHOICE = "CHOICE"    # choose / confirm / see or cancel the order (plan 04A)
    RESULT = "RESULT"    # see and download the results, answer the ABHA question (plan 04B)


class PatientLink(Base):
    """A link sent to the order's phone. It opens ONE order, and only after an OTP to that phone (design §7.4–7.5).
    Only the SHA-256 of the token is stored; the newest link of an order revokes the older ones."""
    __tablename__ = "patient_links"

    id: Mapped[uuid.UUID] = _id()
    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("orders.id", ondelete="RESTRICT"),
                                                nullable=False)
    purpose: Mapped[LinkPurpose] = mapped_column(SAEnum(LinkPurpose, name="patient_link_purpose"), nullable=False,
                                                 default=LinkPurpose.CHOICE, server_default="CHOICE")
    #: Plan 04B round 1: the clinic asked for this link (its resend allowance counts these; automatic RESULT links
    #: never use it up).
    requested_by_clinic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                                      server_default=text("false"))
    #: Plan WEB task B1a (O-5, W-3): the PATIENT asked for this link ("Text me a new link"). Such links have their own
    #: per-order limits (``app.orders.self_link``) and never use up the clinic's resends or the automatic result texts.
    requested_by_patient: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                                       server_default=text("false"))
    #: Web review round 3 (AA-8, SEC3-3/SEC3-4): which door the patient's request came through — RENEW (proved an
    #: earlier link of the order) or FIND (a phone and a reference every party to the order holds) — and the order's lab
    #: at that moment (ids only). RENEW never draws on the per-(sender, clinic, phone) day bucket; the operator counts
    #: FIND per sender, clinic and lab. NULL on rows from before 0078 (counted as FIND: never fewer limits).
    self_via: Mapped[str | None] = mapped_column(String(8), nullable=True)
    self_lab_member_id: Mapped[uuid.UUID | None] = _member_fk(nullable=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _created()

    __table_args__ = (Index("ix_patient_links_order", "order_id"),
                      CheckConstraint("NOT (requested_by_patient AND requested_by_clinic)",
                                      name="ck_patient_links_one_requester"),
                      CheckConstraint("self_via IS NULL OR (requested_by_patient AND self_via IN ('RENEW', 'FIND'))",
                                      name="ck_patient_links_self_via"),
                      CheckConstraint("self_lab_member_id IS NULL OR requested_by_patient",
                                      name="ck_patient_links_self_lab"),
                      Index("ix_patient_links_self_created", "created_at",
                            postgresql_where=text("requested_by_patient")))


class PatientSession(Base):
    """What a correct OTP on a link buys: a short session for THAT order only (``X-Patient-Token``)."""
    __tablename__ = "patient_sessions"

    id: Mapped[uuid.UUID] = _id()
    link_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("patient_links.id",
                                                                              ondelete="RESTRICT"), nullable=False)
    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("orders.id", ondelete="RESTRICT"),
                                                nullable=False)
    challenge_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True),
                                                    ForeignKey("otp_challenges.id", ondelete="RESTRICT"),
                                                    nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _created()

    __table_args__ = (Index("ix_patient_sessions_order", "order_id"),)


class OrderCodeAttempt(Base):
    """Every "decide later" code a lab typed, found or not — the per-lab rate limit counts these (a lab cannot probe
    codes faster than ``ORDER_CODE_LOOKUPS_PER_LAB_PER_HOUR``)."""
    __tablename__ = "order_code_attempts"

    id: Mapped[uuid.UUID] = _id()
    lab_member_id: Mapped[uuid.UUID] = _member_fk()
    #: LOOKUP (the code typed, an OTP asked for) or REDEEM (code + OTP sent back). Both count (security review).
    kind: Mapped[str] = mapped_column(String(8), nullable=False, server_default="LOOKUP")
    #: SHA-256 of the typed code (as orders store it), for the per-code window; NULL if it was not code-shaped.
    code_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: LOOKUP only: whether a waiting order had this code, and whether an OTP was then sent to the patient.
    found: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    otp_sent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                 server_default=text("now()"))

    __table_args__ = (Index("ix_order_code_attempts_lab", "lab_member_id", "created_at"),
                      Index("ix_order_code_attempts_code", "code_digest", "created_at"),
                      CheckConstraint("kind IN ('LOOKUP', 'REDEEM')", name="ck_order_code_attempts_kind"))


# Plan 06 (migration 0057): the ABHA address columns.
# The CHECK constraints the migrations create on these tables, declared here so the model metadata names them all
# (tests/test_review_round3.py compares names); the text is the database's own definition (pg_get_constraintdef).
def _declare_checks() -> None:
    from sqlalchemy import CheckConstraint
    for model, name, sql in (
    (Order, "ck_orders_abha_address_complete",
     '(((abha_address_digest IS NULL) = (abha_address_encrypted IS NULL)) AND ((abha_address_digest IS NULL) = (abha_address_mask IS NULL)))'),
    (Patient, "ck_patients_abha_address_complete",
     '(((abha_address_digest IS NULL) = (abha_address_encrypted IS NULL)) AND ((abha_address_digest IS NULL) = (abha_address_mask IS NULL)))'),
    (Patient, "ck_patients_abha_address_keyed",
     '((abha_address_digest IS NULL) OR ((hmac_key_fp IS NOT NULL) AND (enc_key_fp IS NOT NULL)))'),
    ):
        model.__table__.append_constraint(CheckConstraint(sql, name=name))


_declare_checks()
