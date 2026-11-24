"""Audit writes. Every caller-influenced column passes the identifier guard
(app/security/identifiers.py) before anything is written."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.models import AuditEvent
from app.security.identifiers import AuditPolicyError, assert_clean_payload, assert_no_identifier

__all__ = ["ActorType", "AuditPolicyError", "AuditService", "assert_clean_payload", "assert_no_identifier"]

#: Which door the actor came through. API_KEY actors are recorded AS DECLARED by
#: the member (X-Actor-Id); DASHBOARD_USER actors are signed in (plan 02).
ActorType = Literal["API_KEY", "DASHBOARD_USER", "CLI", "SYSTEM"]


class AuditService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def record(
        self,
        *,
        actor_key_id: uuid.UUID | None,
        actor_type: ActorType,
        actor_user_id: str | None,
        action: str,
        subject_type: str,
        subject_id: str,
        member_id: uuid.UUID | None = None,
        detail: dict[str, Any] | None = None,
    ) -> AuditEvent:
        payload = detail or {}
        assert_clean_payload(payload)
        for field, value in (("actor_user_id", actor_user_id), ("action", action),
                             ("subject_type", subject_type), ("subject_id", subject_id)):
            assert_no_identifier(value, field)
        event = AuditEvent(
            actor_key_id=actor_key_id,
            actor_type=actor_type,
            actor_user_id=actor_user_id,
            action=action,
            subject_type=subject_type,
            subject_id=str(subject_id),
            member_id=member_id,
            detail=payload,
        )
        self.db.add(event)
        await self.db.flush()
        return event

    async def record_read(self, **kwargs: Any) -> AuditEvent:
        """Same row shape as a write; answers "who looked at this?"."""
        kwargs["detail"] = {**(kwargs.get("detail") or {}), "access": "READ"}
        return await self.record(**kwargs)
