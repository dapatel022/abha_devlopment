"""Idempotency-Key for create endpoints.

A client that retries a create (timeout, dropped connection) sends the same ``Idempotency-Key``
and gets the SAME answer instead of a second member/doctor/invite. Plan-01 carry-forward: operator
retries created duplicate members.

★ HOW IT IS SAFE UNDER CONCURRENCY. ``begin`` inserts the key row inside the request's own
  transaction with ``ON CONFLICT DO NOTHING``. PostgreSQL makes a second insert of the same key
  WAIT until the first transaction ends: if it committed, the second sees the stored answer; if it
  rolled back (the create failed), the second proceeds as a fresh request. The answer is written
  by ``finish`` in the same transaction as the create, so they commit or vanish together.

★ SECRETS ARE NEVER STORED. A response that carries a secret (an issued API key) is stored without
  it, and a replay answers 409 ``IDEMPOTENT_REPLAY_HAS_SECRET`` — a secret is shown once, ever.

★ The header is optional (ruling P-08). Keys are scoped to the caller's credential (API key id or
  dashboard user id), so two callers can never see each other's answers.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import Boolean, DateTime, Integer, String, UniqueConstraint, select, text, update
from sqlalchemy.dialects.postgresql import JSONB, UUID, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, DbSession
from app.errors import ApiError

_KEY_SHAPE = re.compile(r"[A-Za-z0-9_.:-]{8,100}")


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_keys"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    scope: Mapped[str] = mapped_column(String(80), nullable=False)
    idem_key: Mapped[str] = mapped_column(String(100), nullable=False)
    route: Mapped[str] = mapped_column(String(200), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_body: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    has_secret: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                 default=lambda: datetime.now(timezone.utc),
                                                 server_default=text("now()"))

    __table_args__ = (UniqueConstraint("scope", "idem_key", name="uq_idempotency_scope_key"),)


def _scope(caller: Any) -> str:
    # Per MEMBERSHIP for sessions: one person acting for two members must never get member A's stored
    # answer while acting as member B (review round 1, S-I2/D-I2).
    if getattr(caller, "membership_id", None) is not None:
        return f"membership:{caller.membership_id}"
    if getattr(caller, "key_id", None) is not None:
        return f"key:{caller.key_id}"
    raise RuntimeError("idempotency needs an authenticated caller")


class Idempotency:
    def __init__(self, db: AsyncSession, request: Request, key: str | None) -> None:
        self.db, self.request, self.key = db, request, key
        self._row_id: uuid.UUID | None = None

    async def begin(self, caller: Any, body: BaseModel | dict | None = None) -> JSONResponse | None:
        """Reserve the key, or return the stored answer to replay. None → go ahead and create."""
        if self.key is None:
            return None
        route = f"{self.request.method} {getattr(self.request.scope.get('route'), 'path', '-')}"
        content = body.model_dump(mode="json") if isinstance(body, BaseModel) else (body or {})
        # The declared actor (X-Actor-Id) is part of the request (plan 04A round 1): one key reused by another person
        # behind the same API key is a different request, never a replay of someone else's answer.
        request_hash = hashlib.sha256(json.dumps(
            {"route": route, "path": self.request.path_params, "body": content,
             "actor": getattr(caller, "actor_user_id", None)}, sort_keys=True, default=str,
        ).encode()).hexdigest()
        scope = _scope(caller)
        inserted = (await self.db.execute(
            insert(IdempotencyRecord)
            .values(scope=scope, idem_key=self.key, route=route, request_hash=request_hash)
            .on_conflict_do_nothing(constraint="uq_idempotency_scope_key")
            .returning(IdempotencyRecord.id)
        )).scalar_one_or_none()
        if inserted is not None:
            self._row_id = inserted
            return None
        row = (await self.db.execute(select(IdempotencyRecord).where(
            IdempotencyRecord.scope == scope, IdempotencyRecord.idem_key == self.key))).scalar_one()
        if row.route != route or row.request_hash != request_hash:
            raise ApiError(422, "IDEMPOTENCY_KEY_REUSED",
                           "This Idempotency-Key was already used for a different request", "Idempotency-Key")
        if row.has_secret:
            raise ApiError(409, "IDEMPOTENT_REPLAY_HAS_SECRET",
                           "This request was already completed; its secret is shown only once. "
                           "Revoke it and make a new request if it was lost.", "Idempotency-Key")
        if row.status_code is None:  # cannot happen: the answer commits with the reservation
            raise ApiError(409, "IDEMPOTENCY_IN_PROGRESS", "This request is still being processed", "Idempotency-Key")
        return JSONResponse(status_code=row.status_code, content=row.response_body)

    async def finish(self, status_code: int, body: BaseModel, secret_fields: tuple[str, ...] = ()) -> BaseModel:
        """Store the answer (without secrets) in the create's own transaction; return ``body``."""
        if self._row_id is not None:
            stored = body.model_dump(mode="json", exclude=set(secret_fields))
            await self.db.execute(update(IdempotencyRecord).where(IdempotencyRecord.id == self._row_id).values(
                status_code=status_code, response_body=stored, has_secret=bool(secret_fields)))
        return body


async def get_idempotency(db: DbSession, request: Request,
                          idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> Idempotency:
    if idempotency_key is not None and not _KEY_SHAPE.fullmatch(idempotency_key):
        raise ApiError(422, "IDEMPOTENCY_KEY_INVALID",
                       "Idempotency-Key must be 8-100 characters of A-Z a-z 0-9 _ . : -", "Idempotency-Key")
    return Idempotency(db, request, idempotency_key)


IdempotencyDep = Annotated[Idempotency, Depends(get_idempotency)]
