"""People who sign in to dashboards, their memberships, OTP challenges and sessions.

★ A PERSON IS NOT A MEMBER. A person (``users``) may belong to several members with a role in
  each (``memberships``, design §7.4); the dashboard request names which one it acts as.
★ Phone numbers and emails are protected values (app/security/contacts.py), never plain.
★ OTP codes are stored only as an HMAC; session tokens only as SHA-256. Neither is ever logged.
★ Nothing here is deleted by the service: memberships and sessions are revoked, users deactivated.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.members.models import Channel, MemberKind


def _now() -> datetime:
    return datetime.now(timezone.utc)


class UserRole(enum.StrEnum):
    DOCTOR = "DOCTOR"
    CLINIC_STAFF = "CLINIC_STAFF"
    CLINIC_ADMIN = "CLINIC_ADMIN"
    LAB_STAFF = "LAB_STAFF"
    LAB_ADMIN = "LAB_ADMIN"
    OPERATOR = "OPERATOR"


#: Roles a membership may hold in each kind of member (design §7.4). APP members have no
#: dashboard users (ruling P-05: the APP door is API only). Roles beyond these need the owner.
ROLES_BY_KIND: dict[MemberKind, frozenset[UserRole]] = {
    MemberKind.CLINIC: frozenset({UserRole.DOCTOR, UserRole.CLINIC_STAFF, UserRole.CLINIC_ADMIN}),
    MemberKind.LAB: frozenset({UserRole.LAB_STAFF, UserRole.LAB_ADMIN}),
    MemberKind.APP: frozenset(),
}
ADMIN_ROLES = frozenset({UserRole.CLINIC_ADMIN, UserRole.LAB_ADMIN})


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    phone_digest: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    phone_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    phone_mask: Mapped[str] = mapped_column(String(16), nullable=False)
    #: Unique only among CONFIRMED emails (review round 1, S-C1): an unconfirmed email proves nothing.
    email_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    email_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    email_mask: Mapped[str | None] = mapped_column(String(260), nullable=True)
    #: Set only when the person entered a code sent to that email. Until then the email cannot sign in.
    email_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    hmac_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    enc_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    phone_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    last_sign_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 server_default=text("now()"))

    __table_args__ = (Index("uq_users_email_confirmed", "email_digest", unique=True,
                            postgresql_where=text("email_confirmed_at IS NOT NULL")),)


class OtpPurpose(enum.StrEnum):
    SIGN_IN = "SIGN_IN"
    EMAIL_CONFIRM = "EMAIL_CONFIRM"
    #: Plan 04A: a patient opens ONE order through its link (code to the order's phone).
    ORDER_ACCESS = "ORDER_ACCESS"
    #: Plan 04A: a lab redeems a "decide later" code; the patient reads this code to the lab.
    ORDER_CODE_AT_LAB = "ORDER_CODE_AT_LAB"
    #: Plan 06 (P6-24): a code to the ORDER's phone to link that order's report from the patient's ABHA app.
    ABDM_LINK = "ABDM_LINK"


class Membership(Base):
    __tablename__ = "memberships"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"),
                                               nullable=False)
    member_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"), nullable=True)
    role: Mapped[UserRole] = mapped_column(SAEnum(UserRole, name="user_role"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 server_default=text("now()"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: NULL = awaiting acceptance: created for a phone number the creating link did not prove. Activated
    #: the first time that person signs in by phone OTP (review round 1, S-C1).
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: A join form said "this admin is that doctor"; linked only when the person accepts (review round 2).
    pending_doctor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("doctors.id", ondelete="RESTRICT"), nullable=True)

    __table_args__ = (
        CheckConstraint("(role = 'OPERATOR') = (member_id IS NULL)", name="ck_memberships_operator_has_no_member"),
        Index("uq_memberships_active", "user_id", "member_id", "role", unique=True,
              postgresql_where=text("revoked_at IS NULL AND member_id IS NOT NULL")),
        Index("uq_memberships_active_operator", "user_id", unique=True,
              postgresql_where=text("revoked_at IS NULL AND role = 'OPERATOR'")),
        Index("ix_memberships_member", "member_id"),
        Index("ix_memberships_pending_doctor", "pending_doctor_id"),
    )


class OtpChallenge(Base):
    """One code: a sign-in (SIGN_IN) or an email confirmation (EMAIL_CONFIRM). The REQUEST only creates
    this row (identical for every number); the outbox worker later decides whether a code is issued, sets
    ``code_hash`` and sends it (security review finding 4). Sign-in rows for destinations nobody may use
    keep ``code_hash`` NULL and can never verify; rate limits count them too (ruling P-09)."""
    __tablename__ = "otp_challenges"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    destination_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    destination_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    hmac_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    enc_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"),
                                                      nullable=True)
    channel: Mapped[Channel] = mapped_column(SAEnum(Channel, name="contact_channel"), nullable=False)
    purpose: Mapped[OtpPurpose] = mapped_column(SAEnum(OtpPurpose, name="otp_purpose"), nullable=False,
                                                default=OtpPurpose.SIGN_IN, server_default="SIGN_IN")
    code_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 server_default=text("now()"))
    #: Plan 04A: the order a patient code is for, the link it was asked through, and the lab that asked (code at lab).
    order_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("orders.id", ondelete="RESTRICT"),
                                                       nullable=True)
    patient_link_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patient_links.id", ondelete="RESTRICT"), nullable=True)
    requested_by_member_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"), nullable=True)

    __table_args__ = (
        Index("ix_otp_challenges_destination", "destination_digest", "created_at"),
        Index("ix_otp_challenges_lab", "requested_by_member_id", "created_at"),
        CheckConstraint("(purpose::text IN ('ORDER_ACCESS', 'ORDER_CODE_AT_LAB', 'ABDM_LINK')) = (order_id IS NOT NULL)",
                        name="ck_otp_challenges_order"),
        CheckConstraint("(purpose::text = 'ORDER_ACCESS') = (patient_link_id IS NOT NULL)", name="ck_otp_challenges_link"),
        CheckConstraint("(purpose::text = 'ORDER_CODE_AT_LAB') = (requested_by_member_id IS NOT NULL)",
                        name="ck_otp_challenges_lab"),
    )


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"),
                                               nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 server_default=text("now()"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Plan WEB B4 (W-4): the last request that passed the session check (DATABASE clock; at most once a minute;
    #: background count routes never touch it). Idle for SESSION_IDLE_MINUTES → the session is dead.
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                   server_default=text("now()"))

    __table_args__ = (Index("ix_user_sessions_user", "user_id"),)
