"""A member's own routes: /members/me/*. Every query is scoped by ``caller.member_id``, which comes
from the API key or the signed-in membership — never from the request.

R-02: PENDING members may use the onboarding routes here (profile, doctors, evidence).
Literal routes only in this module; there is no /{id} route under /members/me that could shadow them.
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app.auth.deps import MemberOnboardingCaller
from app.db import DbSession
from app.idempotency import IdempotencyDep
from app.members import service
from app.members.profile import (
    DoctorCreate,
    DoctorOut,
    EvidenceCreate,
    EvidenceOut,
    MemberProfileOut,
    ProfileUpdate,
)

router = APIRouter(prefix="/api/v1/members/me", tags=["members"])


class DoctorList(BaseModel):
    items: list[DoctorOut]


class EvidenceList(BaseModel):
    items: list[EvidenceOut]


async def profile_of(db, member_id) -> MemberProfileOut:
    member = await service.get_member(db, member_id)
    return MemberProfileOut.of(member, await service.active_doctor_count(db, member_id))


@router.get("", response_model=MemberProfileOut)
async def my_profile(caller: MemberOnboardingCaller, db: DbSession):
    return await profile_of(db, caller.member_id)


@router.patch("", response_model=MemberProfileOut)
async def update_my_profile(body: ProfileUpdate, caller: MemberOnboardingCaller, db: DbSession):
    await service.update_profile(db, caller, caller.member_id, body)
    return await profile_of(db, caller.member_id)


@router.get("/doctors", response_model=DoctorList)
async def my_doctors(caller: MemberOnboardingCaller, db: DbSession):
    return DoctorList(items=[DoctorOut.of(d) for d in await service.list_doctors(db, caller.member_id)])


@router.post("/doctors", status_code=201, response_model=DoctorOut)
async def add_my_doctor(body: DoctorCreate, caller: MemberOnboardingCaller, db: DbSession, idem: IdempotencyDep):
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    return await idem.finish(201, DoctorOut.of(await service.add_doctor(db, caller, caller.member_id, body)))


@router.get("/evidence", response_model=EvidenceList)
async def my_evidence(caller: MemberOnboardingCaller, db: DbSession):
    return EvidenceList(items=[EvidenceOut.model_validate(e) for e in await service.list_evidence(db, caller.member_id)])


@router.post("/evidence", status_code=201, response_model=EvidenceOut)
async def add_my_evidence(body: EvidenceCreate, caller: MemberOnboardingCaller, db: DbSession, idem: IdempotencyDep):
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    evidence = await service.add_evidence(db, caller, caller.member_id, body)
    return await idem.finish(201, EvidenceOut.model_validate(evidence))
