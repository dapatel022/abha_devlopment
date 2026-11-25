"""Outgoing messages (SMS, WhatsApp, email).

★ In the ecosystem phase this table IS the capture inbox (design §10: "all messages are captured
  locally and nothing leaves the machine"). The operator reads it with
  ``python -m app.cli messages-list`` / ``messages-show`` (local/test only).
★ Destination and body are protected like every other contact value: the body of an OTP or an
  invite message is itself a secret (it holds the code or the link), so it is encrypted at rest and
  never logged.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Index, String, Text, text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.members.models import Channel


class MessageTemplate(enum.StrEnum):
    MEMBER_INVITE = "MEMBER_INVITE"
    STAFF_INVITE = "STAFF_INVITE"
    OTP = "OTP"
    KEY_CLAIM = "KEY_CLAIM"
    CONTACT_CHANGE = "CONTACT_CHANGE"
    DOCTOR_RELINK = "DOCTOR_RELINK"


class MessageStatus(enum.StrEnum):
    QUEUED = "QUEUED"
    DELIVERED = "DELIVERED"


class OutgoingMessage(Base):
    __tablename__ = "outgoing_messages"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    template: Mapped[MessageTemplate] = mapped_column(SAEnum(MessageTemplate, name="message_template"),
                                                      nullable=False)
    channel: Mapped[Channel] = mapped_column(SAEnum(Channel, name="contact_channel"), nullable=False)
    destination_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    destination_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    destination_mask: Mapped[str] = mapped_column(String(260), nullable=False)
    body_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    hmac_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    enc_key_fp: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[MessageStatus] = mapped_column(SAEnum(MessageStatus, name="message_status"), nullable=False,
                                                  default=MessageStatus.QUEUED, server_default="QUEUED")
    provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                 default=lambda: datetime.now(timezone.utc),
                                                 server_default=text("now()"))

    __table_args__ = (Index("ix_outgoing_messages_destination", "destination_digest", "created_at"),)
