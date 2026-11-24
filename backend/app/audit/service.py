"""Audit writes. ``detail`` must match the schema registered for its action in
app/payloads.py (the allow-list); every other caller-influenced column passes the
identifier guard (app/security/identifiers.py) before anything is written."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.models import AuditEvent
from app.payloads import validate_audit_detail
from app.security.identifiers import AuditPolicyError, assert_clean_payload, assert_no_identifier

__all__ = ["Actor", "ActorType", "AuditPolicyError", "AuditService", "actor_handle", "assert_clean_payload",
           "assert_no_identifier", "record_for"]

#: Which door the actor came through. API_KEY actors are recorded AS DECLARED by
#: the member (X-Actor-Id); DASHBOARD_USER actors are signed in (plan 02); LINK = whoever holds a
#: single-use invite link; PUBLIC = an anonymous caller (public sign-up).
ActorType = Literal["API_KEY", "DASHBOARD_USER", "CLI", "SYSTEM", "LINK", "PUBLIC"]


@dataclass(frozen=True)
class Actor:
    """An actor that is not an authenticated request caller (CLI, worker, link holder, public)."""
    actor_type: ActorType
    actor_user_id: str | None = None
    key_id: uuid.UUID | None = None
    is_operator: bool = False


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
        detail: dict[str, Any] | BaseModel | None = None,
        _access_read: bool = False,
    ) -> AuditEvent:
        payload = validate_audit_detail(action, detail)
        if _access_read:
            payload["access"] = "READ"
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
        return await self.record(**kwargs, _access_read=True)


def actor_handle(caller: Any) -> str:
    """The person/credential to record as having done something on a row (evidence, decisions):
    the signed-in user id, the declared X-Actor-Id, or the key id."""
    if getattr(caller, "actor_user_id", None):
        return str(caller.actor_user_id)
    return f"key:{caller.key_id}"


async def record_for(db: AsyncSession, caller: Any, *, action: str, subject_type: str, subject_id: Any,
                     member_id: uuid.UUID | None = None, detail: dict[str, Any] | BaseModel | None = None) -> AuditEvent:
    """Audit an action by an authenticated caller (API key or dashboard user)."""
    return await AuditService(db).record(
        actor_key_id=caller.key_id, actor_type=caller.actor_type, actor_user_id=caller.actor_user_id,
        action=action, subject_type=subject_type, subject_id=str(subject_id), member_id=member_id, detail=detail)
