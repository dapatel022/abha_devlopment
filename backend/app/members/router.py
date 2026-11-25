"""Member routes. Literal routes are declared before /{id} routes."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Query

from app.auth.deps import OperatorCaller
from app.db import DbSession
from app.idempotency import IdempotencyDep
from app.joining.schemas import KeyClaimIssued
from app.members import eligibility, service
from app.members.models import MemberKind, VerificationStatus
from app.members.profile import (
    AdminMemberView,
    DoctorOut,
    EvidenceCreate,
    EvidenceOut,
    MemberProfileOut,
    NablVerification,
    SuspendRequest,
    VerificationDecision,
)
from app.members.schemas import (
    ApiKeyCreate,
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
                       needs_review: bool | None = Query(default=None, description=(
                           "Members with anything waiting for the operator: a re-verification marker, or a held "
                           "webhook URL / ABDM client id / HFR id / NABL number / address line 2")),
                       after: str | None = Query(default=None, max_length=200)):
    items, next_after = await service.list_members(db, kind, verification_status, after, suspended=suspended,
                                                   awaiting_verification=awaiting_verification,
                                                   needs_review=needs_review)
    return MemberPage(items=[MemberOut.of(m) for m in items], next_after=next_after)


@router.post("/admin/api-keys/{key_id}/revoke", **admin, response_model=ApiKeyRevoked)
async def revoke_api_key(key_id: uuid.UUID, caller: OperatorCaller, db: DbSession):
    key = await service.revoke_key(db, caller, key_id)
    return ApiKeyRevoked(id=key.id, revoked_at=key.revoked_at)


@router.post("/admin/members/{member_id}/api-keys", **admin, status_code=201, response_model=KeyClaimIssued)
async def issue_api_key(member_id: uuid.UUID, body: ApiKeyCreate, caller: OperatorCaller, db: DbSession,
                        idem: IdempotencyDep):
    """The operator never sees a member's key (review round 2, R2-I1): this sends a one-time key-claim link to
    the member's confirmed contact and returns only the link's id and expiry. Operator keys stay CLI-only."""
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    from app.joining.service import issue_key_claim
    invite = await issue_key_claim(db, caller, member_id, body.name)
    return await idem.finish(201, KeyClaimIssued(member_id=member_id, claim_id=invite.id, expires_at=invite.expires_at,
                                                 destination_mask=invite.destination_mask))


@router.get("/admin/members/{member_id}", **admin, response_model=AdminMemberView)
async def member_detail(member_id: uuid.UUID, caller: OperatorCaller, db: DbSession):
    member = await service.get_member(db, member_id)
    doctors = await service.list_doctors(db, member_id)
    return AdminMemberView(
        profile=MemberProfileOut.of(member, sum(1 for d in doctors if d.is_active)),
        profile_version=member.profile_version,
        eligibility=await eligibility.summary(db, member),
        verification_note=member.verification_note, nominated_by_member_id=member.nominated_by_member_id,
        doctors=[DoctorOut.of(d) for d in doctors],
        evidence=[EvidenceOut.model_validate(e) for e in await service.list_evidence(db, member_id)])


@router.post("/admin/members/{member_id}/evidence", **admin, status_code=201, response_model=EvidenceOut)
async def add_member_evidence(member_id: uuid.UUID, body: EvidenceCreate, caller: OperatorCaller, db: DbSession,
                              idem: IdempotencyDep):
    """The operator records evidence it gathered itself (a registry lookup, a phone call)."""
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    return await idem.finish(201, EvidenceOut.model_validate(await service.add_evidence(db, caller, member_id, body)))


@router.post("/admin/members/{member_id}/verification", **admin, response_model=MemberOut)
async def decide_member(member_id: uuid.UUID, body: VerificationDecision, caller: OperatorCaller, db: DbSession):
    """APPROVE needs a complete profile and evidence of this member; REJECT refuses it everywhere."""
    return MemberOut.of(await service.decide_member(db, caller, member_id, body))


@router.post("/admin/members/{member_id}/doctors/{doctor_id}/verification", **admin, response_model=DoctorOut)
async def decide_doctor(member_id: uuid.UUID, doctor_id: uuid.UUID, body: VerificationDecision,
                        caller: OperatorCaller, db: DbSession):
    return DoctorOut.of(await service.decide_doctor(db, caller, member_id, doctor_id, body))


@router.post("/admin/members/{member_id}/suspend", **admin, response_model=MemberOut)
async def suspend_member(member_id: uuid.UUID, body: SuspendRequest, caller: OperatorCaller, db: DbSession):
    return MemberOut.of(await service.suspend(db, caller, member_id, body.reason))


@router.post("/admin/members/{member_id}/unsuspend", **admin, response_model=MemberOut)
async def unsuspend_member(member_id: uuid.UUID, caller: OperatorCaller, db: DbSession):
    return MemberOut.of(await service.unsuspend(db, caller, member_id))


@router.post("/admin/members/{member_id}/channel/revoke", **admin, response_model=MemberOut)
async def revoke_member_channel(member_id: uuid.UUID, caller: OperatorCaller, db: DbSession):
    """Revocation only. There is deliberately no route that CONFIRMS a channel (design §7.3)."""
    return MemberOut.of(await service.revoke_channel(db, caller, member_id))


@router.post("/admin/members/{member_id}/doctors/{doctor_id}/deactivate", **admin, response_model=DoctorOut)
async def deactivate_doctor(member_id: uuid.UUID, doctor_id: uuid.UUID, caller: OperatorCaller, db: DbSession):
    return DoctorOut.of(await service.set_doctor_active(db, caller, member_id, doctor_id, False))


@router.post("/admin/members/{member_id}/doctors/{doctor_id}/reactivate", **admin, response_model=DoctorOut)
async def reactivate_doctor(member_id: uuid.UUID, doctor_id: uuid.UUID, caller: OperatorCaller, db: DbSession):
    return DoctorOut.of(await service.set_doctor_active(db, caller, member_id, doctor_id, True))


@router.post("/admin/members/{member_id}/nabl-verification", **admin, response_model=MemberOut)
async def verify_nabl(member_id: uuid.UUID, body: NablVerification, caller: OperatorCaller, db: DbSession):
    """The operator checked the NABL certificate; only then does plan 03 show the lab as accredited."""
    return MemberOut.of(await service.verify_nabl(db, caller, member_id, body))


@router.post("/admin/members/{member_id}/doctors/{doctor_id}/unlink", **admin, response_model=DoctorOut)
async def unlink_doctor(member_id: uuid.UUID, doctor_id: uuid.UUID, caller: OperatorCaller, db: DbSession):
    """Remove a wrong "this login is that doctor" link (review round 2, R2-I3)."""
    return DoctorOut.of(await service.unlink_doctor(db, caller, member_id, doctor_id))
