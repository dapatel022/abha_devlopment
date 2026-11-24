"""Member and API-key operations. Every change is audited in the same transaction."""

from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime, timezone

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditPolicyError, AuditService, assert_no_identifier
from app.auth.deps import Caller
from app.auth.models import ApiKey, KeyRole, generate_api_key
from app.errors import ApiError
from app.members.models import Member, MemberKind, VerificationStatus
from app.outbox.service import enqueue

PAGE_SIZE = 50


def _refuse_identifier(value: str, field: str) -> None:
    try:
        assert_no_identifier(value, field, caller_supplied=True)
    except AuditPolicyError:
        raise ApiError(400, "IDENTIFIER_NOT_ALLOWED",
                       "This field must not contain a health identifier or phone number", field) from None


def _encode_cursor(member: Member) -> str:
    raw = f"{member.created_at.isoformat()}|{member.id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        created, _, ident = base64.urlsafe_b64decode(padded.encode()).decode().partition("|")
        when = datetime.fromisoformat(created)
        if when.tzinfo is None:
            raise ValueError("cursor time must carry a timezone")
        when = when.astimezone(timezone.utc)
        if not 2000 <= when.year <= 9999:
            raise ValueError("cursor time out of range")
        return when, uuid.UUID(ident)
    except (binascii.Error, UnicodeDecodeError, ValueError, OverflowError):
        raise ApiError(422, "VALIDATION_ERROR", "Request is not valid", "after") from None


async def create_member(db: AsyncSession, caller: Caller, kind: MemberKind, legal_name: str) -> Member:
    _refuse_identifier(legal_name, "legal_name")
    member = Member(kind=kind, legal_name=legal_name, verification_status=VerificationStatus.PENDING)
    db.add(member)
    await db.flush()
    await AuditService(db).record(
        actor_type=caller.actor_type,
        actor_key_id=caller.key_id, actor_user_id=caller.actor_user_id, action="member.created",
        subject_type="member", subject_id=str(member.id), member_id=member.id, detail={"kind": kind.value},
    )
    await enqueue(db, event_type="member.created", payload={"member_id": str(member.id), "kind": kind.value},
                  member_id=member.id)
    return member


async def list_members(db: AsyncSession, kind: MemberKind | None, verification_status: VerificationStatus | None,
                       after: str | None, limit: int = PAGE_SIZE, *, suspended: bool | None = None,
                       awaiting_verification: bool | None = None) -> tuple[list[Member], str | None]:
    query = select(Member)
    if kind is not None:
        query = query.where(Member.kind == kind)
    if verification_status is not None:
        query = query.where(Member.verification_status == verification_status)
    if suspended is not None:
        query = query.where(Member.suspended_at.is_not(None) if suspended else Member.suspended_at.is_(None))
    if awaiting_verification is not None:
        # The operator's queue: the member completed its own link and is waiting for a decision.
        awaiting = (Member.verification_status == VerificationStatus.PENDING) & Member.channel_confirmed_at.is_not(None)
        query = query.where(awaiting if awaiting_verification else ~awaiting)
    if after:
        created, ident = _decode_cursor(after)
        query = query.where(or_(Member.created_at > created,
                                and_(Member.created_at == created, Member.id > ident)))
    rows = (await db.execute(query.order_by(Member.created_at, Member.id).limit(limit + 1))).scalars().all()
    page = list(rows[:limit])
    next_after = _encode_cursor(page[-1]) if len(rows) > limit else None
    return page, next_after


async def issue_key(db: AsyncSession, caller: Caller, member_id: uuid.UUID, name: str) -> tuple[ApiKey, str]:
    _refuse_identifier(name, "name")
    member = await db.get(Member, member_id)
    if member is None:
        raise ApiError(404, "MEMBER_NOT_FOUND", "No member with this id", "member_id")
    if member.suspended_at is not None or member.verification_status == VerificationStatus.REJECTED:
        raise ApiError(409, "MEMBER_NOT_ACTIVE", "Keys cannot be issued to a suspended or rejected member",
                       "member_id")
    raw, prefix, digest = generate_api_key()
    key = ApiKey(role=KeyRole.MEMBER, member_id=member.id, name=name, key_prefix=prefix, key_hash=digest)
    db.add(key)
    await db.flush()
    await AuditService(db).record(
        actor_type=caller.actor_type,
        actor_key_id=caller.key_id, actor_user_id=caller.actor_user_id, action="api_key.created",
        subject_type="api_key", subject_id=str(key.id), member_id=member.id,
        detail={"key_id": str(key.id), "key_prefix": prefix, "role": KeyRole.MEMBER.value},
    )
    return key, raw


async def revoke_key(db: AsyncSession, caller: Caller, key_id: uuid.UUID) -> ApiKey:
    key = (await db.execute(select(ApiKey).where(ApiKey.id == key_id).with_for_update())).scalar_one_or_none()
    if key is None:
        raise ApiError(404, "API_KEY_NOT_FOUND", "No API key with this id", "key_id")
    if key.revoked_at is not None:
        return key
    key.is_active = False
    key.revoked_at = datetime.now(timezone.utc)
    await db.flush()
    await AuditService(db).record(
        actor_type=caller.actor_type,
        actor_key_id=caller.key_id, actor_user_id=caller.actor_user_id, action="api_key.revoked",
        subject_type="api_key", subject_id=str(key.id), member_id=key.member_id,
        detail={"key_id": str(key.id), "key_prefix": key.key_prefix},
    )
    return key


async def get_own_member(db: AsyncSession, caller: Caller) -> Member:
    member = await db.get(Member, caller.member_id)
    if member is None:  # the FK makes this unreachable; never fall back to anything else
        raise ApiError(404, "MEMBER_NOT_FOUND", "No member for this key", None)
    return member
