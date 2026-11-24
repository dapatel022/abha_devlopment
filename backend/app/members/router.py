"""Member routes. Literal routes are declared before /{id} routes."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Query

from app.auth.deps import MemberOnboardingCaller, OperatorCaller
from app.db import DbSession
from app.idempotency import IdempotencyDep
from app.members import service
from app.members.models import MemberKind, VerificationStatus
from app.members.schemas import (
    ApiKeyCreate,
    ApiKeyIssued,
    ApiKeyRevoked,
    MemberCreate,
    MemberOut,
    MemberPage,
)

router = APIRouter(prefix="/api/v1")
#: Operator routes are not part of the public API schema that integrators read.
admin = {"include_in_schema": False}


@router.post("/admin/members", **admin, status_code=201, response_model=MemberOut)
async def create_member(body: MemberCreate, caller: OperatorCaller, db: DbSession, idem: IdempotencyDep):
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    return await idem.finish(201, MemberOut.of(await service.create_member(db, caller, body.kind, body.legal_name)))


@router.get("/admin/members", **admin, response_model=MemberPage)
async def list_members(caller: OperatorCaller, db: DbSession, kind: MemberKind | None = None,
                       verification_status: VerificationStatus | None = None, suspended: bool | None = None,
                       awaiting_verification: bool | None = None,
                       after: str | None = Query(default=None, max_length=200)):
    items, next_after = await service.list_members(db, kind, verification_status, after, suspended=suspended,
                                                   awaiting_verification=awaiting_verification)
    return MemberPage(items=[MemberOut.of(m) for m in items], next_after=next_after)


@router.post("/admin/api-keys/{key_id}/revoke", **admin, response_model=ApiKeyRevoked)
async def revoke_api_key(key_id: uuid.UUID, caller: OperatorCaller, db: DbSession):
    key = await service.revoke_key(db, caller, key_id)
    return ApiKeyRevoked(id=key.id, revoked_at=key.revoked_at)


@router.post("/admin/members/{member_id}/api-keys", **admin, status_code=201, response_model=ApiKeyIssued)
async def issue_api_key(member_id: uuid.UUID, body: ApiKeyCreate, caller: OperatorCaller, db: DbSession,
                        idem: IdempotencyDep):
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    key, raw = await service.issue_key(db, caller, member_id, body.name)
    issued = ApiKeyIssued(id=key.id, key=raw, key_prefix=key.key_prefix, created_at=key.created_at)
    return await idem.finish(201, issued, secret_fields=("key",))


@router.get("/members/me", response_model=MemberOut)
async def my_member(caller: MemberOnboardingCaller, db: DbSession):
    return MemberOut.of(await service.get_own_member(db, caller))
