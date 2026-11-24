"""The audit trail: one row per change (and per sensitive read).

★ APPEND-ONLY, ENFORCED for the service: network_app has INSERT/SELECT only, and
  triggers refuse UPDATE, DELETE (0002) and TRUNCATE (0005) for every role. The
  OWNER role can still disable a trigger or drop the table — it owns the schema —
  which is why the running service never holds the owner's credentials.
  ``occurred_at`` is set by the database clock on insert (0005), not the app.

★ NO IDENTIFIERS EVER APPEAR HERE — no ABHA number, phone number or patient id,
  in a column or in ``detail``. Audit tables are the most widely read and
  longest kept data in any system. People are referenced by
  ``crypto.subject_ref`` only. ``AuditService.record`` enforces this.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import ClassVar

from sqlalchemy import CheckConstraint, DateTime, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    #: Set by the database clock on insert (trigger, migration 0005); any value the
    #: app supplies is overwritten. Read back via RETURNING (eager_defaults).
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )
    #: The API key that made the change; NULL for system work (worker, CLI).
    actor_key_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    #: API_KEY (declared by the member), DASHBOARD_USER (signed in), CLI, SYSTEM, LINK, PUBLIC.
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    #: The person behind it, as declared (API) or signed in (dashboard, plan 02).
    actor_user_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    subject_type: Mapped[str] = mapped_column(String(64), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(128), nullable=False)
    #: The member the event belongs to, for scoping reads of the trail.
    member_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    detail: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))

    __mapper_args__: ClassVar[dict] = {"eager_defaults": True}

    __table_args__ = (
        Index("ix_audit_subject", "subject_type", "subject_id"),
        Index("ix_audit_member_time", "member_id", "occurred_at"),
        CheckConstraint("actor_type IN ('API_KEY', 'DASHBOARD_USER', 'CLI', 'SYSTEM', 'LINK', 'PUBLIC')",
                        name="ck_audit_actor_type"),
    )
