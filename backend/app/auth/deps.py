"""Request authentication.

★ THE ONE RULE: a member caller's scope comes from its KEY, never from the
  request. ``Caller.member_id`` is read from the key row and nothing else; no
  dependency here reads a member id from a path, query, header or body.

★ No in-process key cache: every request looks the key up, so a revoked key is
  refused on the very next request on every replica.

★ Member status is checked CENTRALLY, in ``require_caller``: keys of SUSPENDED or
  REJECTED members are refused on every route. ``require_member`` additionally
  requires APPROVED (deny by default, spec §7.1 and the anti-goal "a lab receives
  orders before it is verified"); the few routes an unverified member may use
  declare ``MemberOnboardingCaller`` explicitly.

★ ``last_used_at`` is written on a separate ONE-connection pool, never inside the
  request's transaction (a rollback would lose it; a row lock would queue every
  request on that key) and never from the request pool (pool deadlock under load —
  round-2 review). If that connection is busy, the write is skipped.

★ No in-process rate limiter. The source service needed six attempts to learn
  that an in-process limiter in front of authentication becomes either an outage
  or an unbounded dict; flood control for unauthenticated traffic belongs at the
  proxy, which arrives with the first public endpoint (plan 02).
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import Depends, Header
from sqlalchemy import select, text

from app.audit.service import AuditPolicyError, assert_no_identifier
from app.auth.models import ApiKey, KeyRole
from app.db import DbSession, get_bookkeeping_engine
from app.errors import ApiError
from app.members.models import Member, MemberKind, MemberStatus
from app.security.crypto import hash_api_key

_LAST_USED_RESOLUTION = timedelta(minutes=5)

#: Actor ids are opaque handles chosen by the caller ("dr-rao", "user:1234").
#: No '@' so an email address cannot be used as an actor id and land in the audit trail.
_ACTOR_SHAPE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")


@dataclass(frozen=True)
class Caller:
    """Who is calling. ``key_id`` is None for callers that did not use an API key
    (dashboard users, plan 02). ``actor_type`` is the door they came through."""
    key_id: uuid.UUID | None
    role: KeyRole
    member_id: uuid.UUID | None
    member_kind: MemberKind | None
    member_status: MemberStatus | None
    actor_user_id: str | None
    actor_type: str = "API_KEY"

    @property
    def is_operator(self) -> bool:
        return self.role == KeyRole.OPERATOR


def _unauthorized() -> ApiError:
    return ApiError(401, "INVALID_API_KEY", "API key missing or invalid", "X-API-Key")


def _forbidden() -> ApiError:
    return ApiError(403, "FORBIDDEN", "This key is not allowed to use this endpoint", None)


def _check_actor(value: str | None) -> str | None:
    if value is None:
        return None
    if not _ACTOR_SHAPE.match(value):
        raise ApiError(400, "ACTOR_INVALID", "X-Actor-Id must be 1-128 characters of A-Z a-z 0-9 . _ : / -",
                       "X-Actor-Id")
    try:
        assert_no_identifier(value, "X-Actor-Id", caller_supplied=True)
    except AuditPolicyError:
        raise ApiError(400, "ACTOR_INVALID",
                       "X-Actor-Id must not contain a health identifier or phone number", "X-Actor-Id") from None
    return value


async def _touch_last_used(key_id: uuid.UUID) -> None:
    """Best effort, outside the request transaction, never waits for a lock."""
    try:
        async with get_bookkeeping_engine().begin() as conn:
            await conn.execute(text(
                "UPDATE api_keys SET last_used_at = now() WHERE id = ("
                "  SELECT id FROM api_keys WHERE id = :id"
                "  AND (last_used_at IS NULL OR last_used_at < now() - make_interval(secs => :res))"
                "  FOR UPDATE SKIP LOCKED)"
            ), {"id": key_id, "res": _LAST_USED_RESOLUTION.total_seconds()})
    except Exception as exc:  # usage bookkeeping must never fail a request
        from app.errors import describe_exception, logger
        logger.debug("last_used_at update skipped: %s", describe_exception(exc))


async def require_caller(
    db: DbSession,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    x_actor_id: str | None = Header(default=None, alias="X-Actor-Id"),
) -> Caller:
    if not x_api_key:
        raise _unauthorized()
    row = (await db.execute(
        select(ApiKey.id, ApiKey.role, ApiKey.member_id, ApiKey.last_used_at, Member.kind, Member.status)
        .outerjoin(Member, Member.id == ApiKey.member_id)
        .where(ApiKey.key_hash == hash_api_key(x_api_key), ApiKey.is_active.is_(True))
    )).first()
    if row is None:
        raise _unauthorized()
    if row.status == MemberStatus.SUSPENDED:
        raise ApiError(403, "MEMBER_SUSPENDED", "This member is suspended", None)
    if row.status == MemberStatus.REJECTED:
        raise ApiError(403, "MEMBER_REJECTED", "This member was not approved", None)
    actor = _check_actor(x_actor_id)
    if row.last_used_at is None or datetime.now(timezone.utc) - row.last_used_at > _LAST_USED_RESOLUTION:
        await _touch_last_used(row.id)
    return Caller(key_id=row.id, role=row.role, member_id=row.member_id, member_kind=row.kind,
                  member_status=row.status, actor_user_id=actor, actor_type="API_KEY")


async def require_operator(caller: Caller = Depends(require_caller)) -> Caller:
    if not caller.is_operator:
        raise _forbidden()
    if caller.actor_user_id is None:
        # One operator key may be shared by a team; every admin action must name the person.
        raise ApiError(400, "ACTOR_REQUIRED", "Operator actions need an X-Actor-Id naming the person",
                       "X-Actor-Id")
    return caller


async def require_member_onboarding(caller: Caller = Depends(require_caller)) -> Caller:
    """A member key whose member is PENDING or APPROVED. Only for routes an unverified
    member needs while joining (e.g. GET /members/me)."""
    if caller.is_operator or caller.member_id is None:
        raise _forbidden()
    return caller


async def require_member(caller: Caller = Depends(require_member_onboarding)) -> Caller:
    """A member key whose member is APPROVED. The default for every member route."""
    if caller.member_status != MemberStatus.APPROVED:
        raise ApiError(403, "MEMBER_NOT_APPROVED", "This member has not been verified yet", None)
    return caller


OperatorCaller = Annotated[Caller, Depends(require_operator)]
MemberCaller = Annotated[Caller, Depends(require_member)]
MemberOnboardingCaller = Annotated[Caller, Depends(require_member_onboarding)]
