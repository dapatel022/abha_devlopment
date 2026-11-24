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

from sqlalchemy import CheckConstraint, DateTime, Index, String, text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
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


class SuspensionReason(enum.StrEnum):
    REGISTRATION_LAPSED = "REGISTRATION_LAPSED"
    COMPLAINT = "COMPLAINT"
    NON_PAYMENT = "NON_PAYMENT"
    OPERATOR_REVIEW = "OPERATOR_REVIEW"
    OTHER = "OTHER"


def _now() -> datetime:
    return datetime.now(timezone.utc)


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
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 onupdate=_now, server_default=text("now()"))

    __table_args__ = (
        Index("ix_members_created", "created_at", "id"),
        CheckConstraint("(suspended_at IS NULL) = (suspension_reason IS NULL)",
                        name="ck_members_suspension_has_reason"),
    )

    @property
    def is_suspended(self) -> bool:
        return self.suspended_at is not None
