"""Webhooks (plan 04A): each member's signing secret and the delivery log (= the delivery queue).

★ The secret is shown ONCE when created; stored only encrypted (we must sign with it, so it cannot be a hash), covered
  by key rotation. A new secret replaces the old one at once.
★ ``webhook_deliveries`` is written in the SAME transaction as the order event it carries (a transactional outbox of
  its own), so the worker can claim per destination: at most one delivery in flight per member.
★ Payloads hold ids, statuses and times only (``app/payloads.py`` "webhook.order"); the log keeps the status code and
  an error CLASS — never a response body, never the URL in a log line.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class DeliveryStatus(enum.StrEnum):
    PENDING = "PENDING"
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"


def _fk(table: str) -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), ForeignKey(f"{table}.id", ondelete="RESTRICT"), nullable=False)


class WebhookSecret(Base):
    __tablename__ = "member_webhook_secrets"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    member_id: Mapped[uuid.UUID] = _fk("members")
    secret_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    hmac_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    enc_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    created_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                 server_default=text("now()"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("uq_member_webhook_secrets_active", "member_id", unique=True,
                            postgresql_where=text("revoked_at IS NULL")),)


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    member_id: Mapped[uuid.UUID] = _fk("members")
    event_id: Mapped[uuid.UUID] = _fk("order_events")
    order_id: Mapped[uuid.UUID] = _fk("orders")
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[DeliveryStatus] = mapped_column(SAEnum(DeliveryStatus, name="webhook_status"), nullable=False,
                                                   default=DeliveryStatus.PENDING, server_default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    #: DATABASE clock (server default; DONT-DO #30).
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                   server_default=text("now()"))
    #: Set while one worker is delivering it: no second delivery to the same member starts meanwhile.
    leased_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(40), nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                 server_default=text("now()"))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Plan 07 (P7-25): times the member re-queued this FAILED delivery (at most WEBHOOK_MAX_REPLAYS; the database lets
    #: it only go up by one, together with FAILED → PENDING — migration 0053).
    replay_count: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0, server_default=text("0"))

    __table_args__ = (
        UniqueConstraint("member_id", "event_id", name="uq_webhook_deliveries_member_event"),
        CheckConstraint("replay_count >= 0", name="ck_webhook_deliveries_replay_count"),
        Index("ix_webhook_deliveries_due", "available_at", postgresql_where=text("status = 'PENDING'")),
        Index("ix_webhook_deliveries_member", "member_id", "created_at"),
    )
