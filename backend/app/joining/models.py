"""Single-use invite links (design §7.1).

★ Only the SHA-256 of the token is stored; the raw token exists only in the captured message.
  It never appears in an API response (the operator must not be able to confirm a member's
  channel by hand — design §7.3).
★ 14 days; single use; ``used_at`` is set by ONE atomic UPDATE (copied from the pharmacy
  service's TokenRepository.consume: a select-then-update is not single-use under concurrency).
★ The destination it was sent to is a protected value like every other phone/email.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.members.models import Channel
from app.people.models import UserRole


class InvitePurpose(enum.StrEnum):
    MEMBER_JOIN = "MEMBER_JOIN"   # a new member confirms its channel and completes its profile
    STAFF_JOIN = "STAFF_JOIN"     # a person accepts a role in an existing member
    API_KEY_CLAIM = "API_KEY_CLAIM"    # an APP member collects a key the operator authorised (review round 1, V-I3)
    CONTACT_CHANGE = "CONTACT_CHANGE"  # a new contact destination confirms itself (review round 1, V-I4)


class Invite(Base):
    __tablename__ = "member_invites"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    purpose: Mapped[InvitePurpose] = mapped_column(SAEnum(InvitePurpose, name="invite_purpose"), nullable=False)
    member_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"),
                                                 nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    channel: Mapped[Channel] = mapped_column(SAEnum(Channel, name="contact_channel"), nullable=False)
    destination_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    destination_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    destination_mask: Mapped[str] = mapped_column(String(260), nullable=False)
    hmac_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    enc_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    role: Mapped[UserRole | None] = mapped_column(SAEnum(UserRole, name="user_role"), nullable=True)
    invitee_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    doctor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True),
                                                        ForeignKey("doctors.id", ondelete="RESTRICT"), nullable=True)
    invited_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    invited_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    #: The credential that issued a STAFF_JOIN invite. Redemption re-checks it is still valid (an
    #: active admin membership of this member, or an active key of this member), and revoking it
    #: withdraws the invite (security review finding 7).
    invited_by_key_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("api_keys.id", ondelete="RESTRICT"), nullable=True)
    invited_by_membership_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("memberships.id", ondelete="RESTRICT"), nullable=True)
    nominated_by_member_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Withdrawn before use (re-issue, admin revoke, inviter revoked). Distinct from ``used_at``.
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                 default=lambda: datetime.now(timezone.utc),
                                                 server_default=text("now()"))

    __table_args__ = (
        Index("ix_member_invites_destination", "destination_digest", "created_at"),
        Index("ix_member_invites_member", "member_id"),
        Index("ix_member_invites_inviter_membership", "invited_by_membership_id"),
        Index("ix_member_invites_inviter_key", "invited_by_key_id"),
        Index("ix_member_invites_nominated_by", "nominated_by_member_id"),
        Index("ix_member_invites_purpose_actor_time", "purpose", "invited_by_actor_type", "created_at"),
    )
