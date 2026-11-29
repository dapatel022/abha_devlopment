"""Member organisations: clinics, labs and software apps.

★ TWO INDEPENDENT FACTS, NOT ONE STATUS (plan 02, migration 0008):
  ``verification_status`` — did the operator verify this member's identity, with evidence?
  ``suspended_at``        — has the operator withdrawn it for now? (R-01: stops NEW business only)
  Un-suspending therefore never loses "was approved". ``channel_confirmed_at`` is a third,
  independent fact: only the member itself can set it, by completing its link.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class MemberKind(enum.StrEnum):
    CLINIC = "CLINIC"
    LAB = "LAB"
    APP = "APP"


class VerificationStatus(enum.StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class Channel(enum.StrEnum):
    SMS = "SMS"
    WHATSAPP = "WHATSAPP"
    EMAIL = "EMAIL"

    @property
    def is_phone(self) -> bool:
        return self is not Channel.EMAIL


class AppKind(enum.StrEnum):
    EHR = "EHR"
    EMR = "EMR"
    PHR = "PHR"


class EvidenceKind(enum.StrEnum):
    CE_REGISTRATION = "CE_REGISTRATION"
    NABL_CERTIFICATE = "NABL_CERTIFICATE"
    MEDICAL_COUNCIL_REGISTRATION = "MEDICAL_COUNCIL_REGISTRATION"
    HFR_LOOKUP = "HFR_LOOKUP"
    HPR_LOOKUP = "HPR_LOOKUP"
    COMPANY_REGISTRATION = "COMPANY_REGISTRATION"
    OTHER = "OTHER"


class EvidenceSource(enum.StrEnum):
    """Who supplied a piece of evidence. A member's own document and the operator's own check are
    different things and must never be confused when deciding an approval."""
    MEMBER = "MEMBER"
    OPERATOR = "OPERATOR"


#: Evidence only the operator may record: registry lookups are the operator's own check.
OPERATOR_ONLY_EVIDENCE = frozenset({EvidenceKind.HFR_LOOKUP, EvidenceKind.HPR_LOOKUP})


class SuspensionReason(enum.StrEnum):
    REGISTRATION_LAPSED = "REGISTRATION_LAPSED"
    COMPLAINT = "COMPLAINT"
    NON_PAYMENT = "NON_PAYMENT"
    OPERATOR_REVIEW = "OPERATOR_REVIEW"
    OTHER = "OTHER"


def _now() -> datetime:
    return datetime.now(timezone.utc)


LAB_ONLY_CHECK = (
    "kind = 'LAB' OR (ce_registration_number IS NULL AND ce_registration_state IS NULL AND latitude IS NULL "
    "AND longitude IS NULL AND opening_hours IS NULL AND nabl_number IS NULL AND accepting_orders = false "
    "AND nabl_verified_at IS NULL)"
)
#: Plan 04A (migration 0030): webhook URLs are allowed for every kind (labs' and clinics' own software).
APP_ONLY_CHECK = (
    "kind = 'APP' OR (app_kind IS NULL AND abdm_client_id IS NULL AND pending_abdm_client_id IS NULL)"
)
PROTECTED_FP_CHECK = (
    "(contact_phone_digest IS NULL AND contact_email_digest IS NULL) "
    "OR (hmac_key_fp IS NOT NULL AND enc_key_fp IS NOT NULL)"
)


class Member(Base):
    __tablename__ = "members"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    kind: Mapped[MemberKind] = mapped_column(SAEnum(MemberKind, name="member_kind"), nullable=False)
    legal_name: Mapped[str] = mapped_column(String(255), nullable=False)
    verification_status: Mapped[VerificationStatus] = mapped_column(
        SAEnum(VerificationStatus, name="verification_status"), nullable=False,
        default=VerificationStatus.PENDING, server_default="PENDING",
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Actor handle of the operator who decided (key/actor id or dashboard user id).
    verified_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    #: What the operator checked. Free text: kept here, NEVER copied into the audit trail.
    verification_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    suspension_reason: Mapped[SuspensionReason | None] = mapped_column(
        SAEnum(SuspensionReason, name="suspension_reason"), nullable=True)
    #: Set ONLY when the member completes its own link (design §7.3 check 2). No operator route sets it.
    channel_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Review round 1 (V-C1): an APPROVED member changed an identity-bearing field. It stays APPROVED for
    #: existing work (R-01) but cannot receive, send or start new business until the operator re-approves.
    reverification_required_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: When a contact change last completed: no new API key for a cooling-off period after it (review round 3).
    contact_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reverification_fields: Mapped[list | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    #: Incremented on every change the operator's decision rests on (profile, doctors, evidence). A decision
    #: names the version it saw; a mismatch is refused (review round 1, D-I4).
    profile_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))

    # ---- contact channel (protected; app/security/contacts.py). Ruling P-04: one channel only.
    contact_channel: Mapped[Channel | None] = mapped_column(SAEnum(Channel, name="contact_channel"), nullable=True)
    contact_phone_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    contact_phone_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    contact_phone_mask: Mapped[str | None] = mapped_column(String(16), nullable=True)
    contact_email_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    contact_email_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    contact_email_mask: Mapped[str | None] = mapped_column(String(260), nullable=True)
    hmac_key_fp: Mapped[str | None] = mapped_column(String(16), nullable=True)
    enc_key_fp: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # ---- address (all kinds; APP optional)
    address_line1: Mapped[str | None] = mapped_column(String(200), nullable=True)
    address_line2: Mapped[str | None] = mapped_column(String(200), nullable=True)
    city: Mapped[str | None] = mapped_column(String(100), nullable=True)
    district: Mapped[str | None] = mapped_column(String(100), nullable=True)
    state: Mapped[str | None] = mapped_column(String(2), nullable=True)
    pincode: Mapped[str | None] = mapped_column(String(6), nullable=True)
    #: ABDM facility registry id (CLINIC/LAB). Never in audit or outbox payloads.
    hfr_id: Mapped[str | None] = mapped_column(String(12), nullable=True)

    # ---- LAB only
    ce_registration_number: Mapped[str | None] = mapped_column(String(50), nullable=True)
    ce_registration_state: Mapped[str | None] = mapped_column(String(2), nullable=True)
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6), nullable=True)
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6), nullable=True)
    opening_hours: Mapped[list | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    nabl_number: Mapped[str | None] = mapped_column(String(30), nullable=True)
    #: Set only by the operator, with NABL evidence; plan 03 shows "accredited" only when set.
    nabl_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: The lab's own on/off switch (design §7.3 check 3).
    accepting_orders: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                                   server_default=text("false"))
    accepting_orders_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: A CLINIC setting (plan 04A round 2, coordinator ruling R2-6, owner-reversible): when on, every DOCTOR session
    #: of the clinic sees all the clinic's orders; off (default) a doctor sees the orders in their own name.
    doctors_see_all_clinic_orders: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                                                server_default=text("false"))

    # ---- APP only (webhook_url / pending_webhook_url: every kind since plan 04A)
    app_kind: Mapped[AppKind | None] = mapped_column(SAEnum(AppKind, name="app_kind"), nullable=True)
    webhook_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    abdm_client_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    #: A changed webhook / ABDM client id waits here; the approved value keeps being used until the
    #: operator approves the new one (review round 1, V-C1).
    pending_webhook_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    pending_abdm_client_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    #: Plan 04A round 1 (I1): HFR id, NABL number and address line 2 changed after approval wait here for the operator
    #: WITHOUT blocking business; the approved values stay in force until the operator applies these.
    pending_changes: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)

    #: The member that nominated this one, if any. Creates no preference of any kind (design §5).
    nominated_by_member_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 onupdate=_now, server_default=text("now()"))

    __table_args__ = (
        Index("ix_members_created", "created_at", "id"),
        #: Plan 06 review round 1 (P-5, migration 0065): one approved LAB per HFR id.
        Index("uq_members_lab_hfr_id", "hfr_id", unique=True,
              postgresql_where=text("kind = 'LAB' AND verification_status = 'APPROVED' AND hfr_id IS NOT NULL")),
        CheckConstraint("(suspended_at IS NULL) = (suspension_reason IS NULL)",
                        name="ck_members_suspension_has_reason"),
        CheckConstraint(LAB_ONLY_CHECK, name="ck_members_lab_fields"),
        CheckConstraint(APP_ONLY_CHECK, name="ck_members_app_fields"),
        CheckConstraint("hfr_id IS NULL OR kind <> 'APP'", name="ck_members_hfr_not_app"),
        CheckConstraint(PROTECTED_FP_CHECK, name="ck_members_protected_fp"),
    )

    @property
    def is_suspended(self) -> bool:
        return self.suspended_at is not None


class Doctor(Base):
    """A doctor of a CLINIC member. May exist without a dashboard login (design §7.2).

    ``registration_number`` / ``hpr_id`` are professional identifiers: stored here, never written
    into audit or outbox payloads (plan-01 carry-forward)."""
    __tablename__ = "doctors"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    member_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"),
                                                 nullable=False)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    council: Mapped[str] = mapped_column(String(6), nullable=False)
    registration_number: Mapped[str] = mapped_column(String(50), nullable=False)
    hpr_id: Mapped[str | None] = mapped_column(String(14), nullable=True)
    verification_status: Mapped[VerificationStatus] = mapped_column(
        SAEnum(VerificationStatus, name="verification_status"), nullable=False,
        default=VerificationStatus.PENDING, server_default="PENDING")
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verified_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    verification_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: The doctor's own dashboard login, if any (plan 02 task 6: staff invite with role DOCTOR).
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    #: Set the first time any login is linked; after that a clinic admin cannot link THEMSELVES (review round 3).
    first_login_linked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: The person whose login was last removed (plan 02 follow-up): the clinic's own admin or key may re-link this
    #: record only to that same person; anyone else needs an invite issued by the operator.
    previous_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 server_default=text("now()"))

    __table_args__ = (
        UniqueConstraint("member_id", "council", "registration_number", name="uq_doctors_registration"),
        CheckConstraint("user_id IS NULL OR first_login_linked_at IS NOT NULL", name="ck_doctors_login_has_first_link"),
        Index("ix_doctors_member", "member_id"),
        #: One person is at most one doctor per clinic (review round 2, R2-I3).
        Index("uq_doctors_member_user", "member_id", "user_id", unique=True,
              postgresql_where=text("user_id IS NOT NULL")),
    )


class Evidence(Base):
    """What the operator's verification rests on. METADATA ONLY until object storage arrives in
    plan 04 (ruling P-03). Append-only for the service role (no UPDATE/DELETE)."""
    __tablename__ = "member_evidence"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    member_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"),
                                                 nullable=False)
    doctor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True),
                                                        ForeignKey("doctors.id", ondelete="RESTRICT"), nullable=True)
    kind: Mapped[EvidenceKind] = mapped_column(SAEnum(EvidenceKind, name="evidence_kind"), nullable=False)
    document_name: Mapped[str] = mapped_column(String(200), nullable=False)
    content_type: Mapped[str] = mapped_column(String(40), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source: Mapped[EvidenceSource] = mapped_column(SAEnum(EvidenceSource, name="evidence_source"), nullable=False)
    added_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    added_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 server_default=text("now()"))

    __table_args__ = (Index("ix_member_evidence_member", "member_id"),)


class AppAuthorisation(Base):
    """A CLINIC lets an APP member place orders in its (and its doctors') name (design §7.2).
    Without an active one, an app could place orders in any doctor's name. Revoked, never deleted."""
    __tablename__ = "app_authorisations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    clinic_member_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"), nullable=False)
    app_member_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"), nullable=False)
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 server_default=text("now()"))
    granted_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    granted_by: Mapped[str] = mapped_column(String(128), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[str | None] = mapped_column(String(128), nullable=True)

    __table_args__ = (
        CheckConstraint("clinic_member_id <> app_member_id", name="ck_app_authorisations_distinct"),
        Index("uq_app_authorisations_active", "clinic_member_id", "app_member_id", unique=True,
              postgresql_where=text("revoked_at IS NULL")),
        Index("ix_app_authorisations_app", "app_member_id"),
    )
