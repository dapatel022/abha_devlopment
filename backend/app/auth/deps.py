"""Request authentication.

★ THE ONE RULE: a member caller's scope comes from its KEY, never from the
  request. ``Caller.member_id`` is read from the key row and nothing else; no
  dependency here reads a member id from a path, query, header or body.

★ TWO DOORS (design §2 goal 5): an API key (``X-API-Key``) or a dashboard session
  (``Authorization: Bearer ons_…``, plan 02). Both at once → 400. A session acts as ONE of the
  person's active memberships, chosen by ``X-Membership-Id`` (ruling P-06) — the header can only
  pick among the person's own memberships, never widen them. Dashboard actions are audited as
  ``DASHBOARD_USER`` with the signed-in user's id; ``X-Actor-Id`` is ignored for them.

★ No in-process key or session cache: every request looks the credential (and the membership)
  up, so a revoked key, session or membership is refused on the very next request.

★ Member state is checked in layers (plan 02, rulings R-01 and R-02):
  - ``require_caller`` refuses REJECTED members everywhere.
  - ``MemberOnboardingCaller``: PENDING or APPROVED, suspended or not — only for a member's
    own profile, evidence and settings (R-02: a PENDING member completes its profile).
  - ``MemberCaller`` (the default): APPROVED; suspension allowed — "continue existing work"
    (R-01: a suspended lab still reports orders it accepted, incl. critical results).
  - ``NewBusinessCaller``: APPROVED and NOT suspended — anything that starts new business
    (sending or receiving a new order, nominating, granting an app authorisation).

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

from fastapi import Depends, Header, Request
from sqlalchemy import select, text

from app.audit.service import AuditPolicyError, assert_no_identifier
from app.auth.models import ApiKey, KeyRole
from app.db import DbSession, get_bookkeeping_engine
from app.errors import ApiError, raise_if_nul
from app.members.models import Member, MemberKind, VerificationStatus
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
    verification_status: VerificationStatus | None
    actor_user_id: str | None
    actor_type: str = "API_KEY"
    suspended: bool = False
    #: An identity-bearing detail changed after approval (review round 1, V-C1): existing work continues,
    #: new business waits for the operator.
    reverification_required: bool = False
    #: Dashboard sessions only (plan 02 task 5).
    user_id: uuid.UUID | None = None
    membership_id: uuid.UUID | None = None
    user_role: str | None = None
    session_id: uuid.UUID | None = None

    @property
    def is_operator(self) -> bool:
        return self.role == KeyRole.OPERATOR


def _unauthorized() -> ApiError:
    return ApiError(401, "INVALID_API_KEY", "API key missing or invalid", "X-API-Key")


def _rejected() -> ApiError:
    return ApiError(403, "MEMBER_REJECTED", "This member was not approved", None)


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


async def touch_session(session_id: uuid.UUID) -> None:
    """Plan WEB B4 (W-4): the session was used — ``last_seen_at = now()`` (DATABASE clock), at most once a minute (the
    comparison is in SQL, never the host's clock against the row). AFTER the session check passed, on the bookkeeping
    connection in its own short transaction (a 409 rollback of the request never loses it); a busy connection or a
    locked row skips it; a failure never fails the request."""
    try:
        async with get_bookkeeping_engine().begin() as conn:
            await conn.execute(text(
                "UPDATE user_sessions SET last_seen_at = now() WHERE id = ("
                "  SELECT id FROM user_sessions WHERE id = :id AND last_seen_at < now() - interval '1 minute'"
                "  FOR UPDATE SKIP LOCKED)"), {"id": session_id})
    except Exception as exc:  # usage bookkeeping must never fail a request
        from app.errors import describe_exception, logger
        logger.debug("last_seen_at update skipped: %s", describe_exception(exc))


async def _touch_unless_background(request: Request, session_id: uuid.UUID) -> None:
    """Decided by the ROUTE (``@background_read``), never by a header the client sends."""
    if not is_background_read(request):
        await touch_session(session_id)


def _invalid_session() -> ApiError:
    return ApiError(401, "INVALID_SESSION", "Session missing, expired or signed out", "Authorization")


def _bearer(authorization: str) -> str:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _invalid_session()
    return token.strip()


async def _session_caller(db, authorization: str, x_membership_id: str | None) -> Caller:
    from app.people.models import UserRole
    from app.people.service import active_memberships, find_session

    found = await find_session(db, _bearer(authorization))
    if found is None:
        raise _invalid_session()
    session, user = found
    memberships = await active_memberships(db, user.id, include_rejected=True)
    if x_membership_id is not None:
        try:
            wanted = uuid.UUID(x_membership_id)
        except ValueError:
            raise ApiError(400, "MEMBERSHIP_INVALID", "X-Membership-Id must be a membership id",
                           "X-Membership-Id") from None
        chosen = next((m for m in memberships if m.id == wanted), None)
        if chosen is None and any(m.id == wanted for m in await active_memberships(
                db, user.id, include_rejected=True, include_pending=True)):
            raise ApiError(403, "MEMBERSHIP_NOT_ACCEPTED", "Accept this membership before using it",
                           "X-Membership-Id")
        if chosen is None:
            # Not this person's, revoked, or in a rejected member: the same answer for all three.
            raise ApiError(403, "MEMBERSHIP_NOT_YOURS", "You do not hold this membership", "X-Membership-Id")
    else:
        if not memberships:
            raise ApiError(403, "NO_MEMBERSHIP", "You do not belong to any member", None)
        if len(memberships) > 1:
            raise ApiError(400, "MEMBERSHIP_REQUIRED", "You belong to several members: send X-Membership-Id",
                           "X-Membership-Id")
        chosen = memberships[0]
    operator = chosen.role == UserRole.OPERATOR
    return Caller(key_id=None, role=KeyRole.OPERATOR if operator else KeyRole.MEMBER, member_id=chosen.member_id,
                  member_kind=MemberKind(chosen.member_kind) if chosen.member_kind else None,
                  verification_status=chosen.verification_status, actor_user_id=str(user.id),
                  actor_type="DASHBOARD_USER", suspended=chosen.suspended,
                  reverification_required=chosen.reverification_required, user_id=user.id,
                  membership_id=chosen.id, user_role=chosen.role.value, session_id=session.id)


async def require_caller(
    request: Request,
    db: DbSession,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    x_actor_id: str | None = Header(default=None, alias="X-Actor-Id"),
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_membership_id: str | None = Header(default=None, alias="X-Membership-Id"),
) -> Caller:
    if authorization is not None and x_api_key:
        raise ApiError(400, "AMBIGUOUS_CREDENTIALS", "Send either X-API-Key or a session, not both", None)
    if authorization is not None:
        caller = await _session_caller(db, authorization, x_membership_id)
        if caller.verification_status == VerificationStatus.REJECTED:
            raise _rejected()
        raise_if_nul(request)  # after authentication (plan 03 review round 3)
        await _touch_unless_background(request, caller.session_id)   # plan WEB B4: after every check passed
        return caller
    if not x_api_key:
        raise _unauthorized()
    row = (await db.execute(
        select(ApiKey.id, ApiKey.role, ApiKey.member_id, ApiKey.last_used_at, Member.kind,
               Member.verification_status, Member.suspended_at, Member.reverification_required_at)
        .outerjoin(Member, Member.id == ApiKey.member_id)
        .where(ApiKey.key_hash == hash_api_key(x_api_key), ApiKey.is_active.is_(True))
    )).first()
    if row is None:
        raise _unauthorized()
    if row.verification_status == VerificationStatus.REJECTED:
        raise _rejected()
    actor = _check_actor(x_actor_id)
    raise_if_nul(request)  # after authentication (plan 03 review round 3)
    if row.last_used_at is None or datetime.now(timezone.utc) - row.last_used_at > _LAST_USED_RESOLUTION:
        await _touch_last_used(row.id)
    return Caller(key_id=row.id, role=row.role, member_id=row.member_id, member_kind=row.kind,
                  verification_status=row.verification_status, actor_user_id=actor, actor_type="API_KEY",
                  suspended=row.suspended_at is not None,
                  reverification_required=row.reverification_required_at is not None)


async def require_operator(caller: Caller = Depends(require_caller)) -> Caller:
    if not caller.is_operator:
        raise _forbidden()
    if caller.actor_user_id is None:
        # One operator key may be shared by a team; every admin action must name the person.
        raise ApiError(400, "ACTOR_REQUIRED", "Operator actions need an X-Actor-Id naming the person",
                       "X-Actor-Id")
    return caller


async def require_member_onboarding(caller: Caller = Depends(require_caller)) -> Caller:
    """A member caller whose member is PENDING or APPROVED, suspended or not. Only for a
    member's OWN profile, evidence and settings (R-02)."""
    if caller.is_operator or caller.member_id is None:
        raise _forbidden()
    return caller


async def require_member(caller: Caller = Depends(require_member_onboarding)) -> Caller:
    """APPROVED; suspension allowed (R-01: continue existing work). The default member route."""
    if caller.verification_status != VerificationStatus.APPROVED:
        raise ApiError(403, "MEMBER_NOT_APPROVED", "This member has not been verified yet", None)
    return caller


async def require_new_business(caller: Caller = Depends(require_member)) -> Caller:
    """APPROVED and NOT suspended: anything that starts new business (R-01)."""
    if caller.suspended:
        raise ApiError(403, "MEMBER_SUSPENDED", "This member is suspended and cannot start new business", None)
    if caller.reverification_required:
        raise ApiError(403, "MEMBER_REVERIFICATION_REQUIRED",
                       "Changed details are waiting for the network operator's check", None)
    return caller


def require_roles(*roles: str):
    """Role gate for dashboard sessions. An API key is the member itself and passes; a session
    needs one of ``roles``. Combine with a state dependency (MemberCaller etc.) on the route."""
    allowed = frozenset(str(r) for r in roles)

    async def _gate(caller: Caller = Depends(require_caller)) -> Caller:
        if caller.user_id is not None and caller.user_role not in allowed:
            raise ApiError(403, "ROLE_NOT_ALLOWED", "Your role cannot do this", None)
        return caller

    return _gate


#: Roles whose dashboard sessions may make ANY write, unless a route opts in to more (review round 1:
#: deny-by-default for the whole app, so routers added by later plans inherit it).
DEFAULT_WRITE_ROLES = frozenset({"CLINIC_ADMIN", "LAB_ADMIN", "OPERATOR"})
EVERY_ROLE = frozenset({"DOCTOR", "CLINIC_STAFF", "CLINIC_ADMIN", "LAB_STAFF", "LAB_ADMIN", "OPERATOR"})
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def write_roles(*roles: str):
    """Decorator (place it UNDER the route decorator): open a write route to more roles than the default."""
    def _mark(endpoint):
        endpoint.__write_roles__ = DEFAULT_WRITE_ROLES | frozenset(str(r) for r in roles)
        return endpoint
    return _mark


def open_to_every_role(endpoint):
    """Decorator for routes any signed-in person may write to (sign-out, email confirmation) and public
    routes that need no session at all."""
    endpoint.__write_roles__ = EVERY_ROLE
    return endpoint


def background_read(endpoint):
    """Decorator (UNDER the route decorator): a patient-free, count-only read a page polls in the background (plan WEB
    B3/B7). Decided by the ROUTE, never by a header: such a request never keeps a dashboard session alive (B4)."""
    endpoint.__background_read__ = True
    return endpoint


def is_background_read(request: Request) -> bool:
    return bool(getattr(request.scope.get("endpoint"), "__background_read__", False))


def write_roles_of(endpoint) -> frozenset[str]:
    return getattr(endpoint, "__write_roles__", DEFAULT_WRITE_ROLES)


async def global_write_guard(request: Request, db: DbSession,
                             authorization: str | None = Header(default=None, alias="Authorization"),
                             x_membership_id: str | None = Header(default=None, alias="X-Membership-Id")) -> None:
    """App-wide dependency: a DASHBOARD session may write only with a default role (admins, operator)
    unless the route opts in to more roles. API keys and anonymous callers are not affected here; their
    own route dependencies decide. Reading is never affected. (Security review finding 3; review round 1
    made it global so every router — including plan 04's — inherits it.)"""
    if request.method in _SAFE_METHODS or authorization is None:
        return
    allowed = write_roles_of(request.scope.get("endpoint"))
    if allowed >= EVERY_ROLE:
        return
    caller = await _session_caller(db, authorization, x_membership_id)
    if caller.user_role not in allowed:
        raise ApiError(403, "ROLE_NOT_ALLOWED", "Your role cannot do this", None)


async def require_session(request: Request, db: DbSession,
                          authorization: str | None = Header(default=None, alias="Authorization")):
    """The signed-in session itself (for /auth/me and /auth/sign-out): no membership chosen."""
    from app.people.service import find_session

    if authorization is None:
        raise _invalid_session()
    found = await find_session(db, _bearer(authorization))
    if found is None:
        raise _invalid_session()
    raise_if_nul(request)
    await _touch_unless_background(request, found[0].id)   # plan WEB B4: /auth/me is the browser's keep-alive
    return found


OperatorCaller = Annotated[Caller, Depends(require_operator)]
MemberCaller = Annotated[Caller, Depends(require_member)]
MemberOnboardingCaller = Annotated[Caller, Depends(require_member_onboarding)]
NewBusinessCaller = Annotated[Caller, Depends(require_new_business)]

AdminRole = Annotated[Caller, Depends(require_roles("CLINIC_ADMIN", "LAB_ADMIN"))]
