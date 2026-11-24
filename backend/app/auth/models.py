"""API keys.

★ A KEY CARRIES ITS SCOPE. A member key belongs to exactly one member, and every
  query is scoped by that member — never by anything in the request. An
  operator key belongs to no member. A database CHECK enforces the pairing so a
  MEMBER key with no member (which would read everything) cannot exist.

★ Only the SHA-256 of a key is stored. The raw key is shown once, at issue.
"""

from __future__ import annotations

import enum
import secrets
import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, String, text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.security.crypto import hash_api_key

KEY_PREFIX = "onk_"


class KeyRole(enum.StrEnum):
    MEMBER = "MEMBER"
    OPERATOR = "OPERATOR"


def generate_api_key() -> tuple[str, str, str]:
    """Return ``(raw, prefix, hash)``. Only ``prefix`` and ``hash`` are ever stored."""
    raw = KEY_PREFIX + secrets.token_urlsafe(32)
    return raw, raw[:12], hash_api_key(raw)


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    member_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"), nullable=True
    )
    role: Mapped[KeyRole] = mapped_column(SAEnum(KeyRole, name="key_role"), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(12), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc),
        server_default=text("now()"),
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("(role = 'OPERATOR') = (member_id IS NULL)", name="ck_api_keys_role_member"),
        CheckConstraint("revoked_at IS NULL OR is_active = false", name="ck_api_keys_revoked_inactive"),
        Index("ix_api_keys_member", "member_id"),
    )
