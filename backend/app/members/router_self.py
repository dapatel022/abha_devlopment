"""A member's own routes: /members/me/*. Every query is scoped by ``caller.member_id``, which comes
from the API key or the signed-in membership — never from the request.

R-02: PENDING members may use the onboarding routes here (profile, doctors, evidence).
Literal routes are declared before parameterised ones.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from app.auth.deps import AdminRole, MemberCaller, MemberOnboardingCaller, NewBusinessCaller
from app.db import DbSession
from app.errors import ApiError
from app.idempotency import IdempotencyDep
from app.members import authorisations, eligibility, service
from app.members.authorisations import AuthorisationCreate, AuthorisationList, AuthorisationOut
from app.members.profile import (
    AcceptingOrders,
    DoctorCreate,
    DoctorOut,
    EligibilityOut,
    EvidenceCreate,
    EvidenceOut,
    MemberProfileOut,
    ProfileUpdate,
    SendabilityOut,
)
from app.members.schemas import ApiKeyCreate, ApiKeyIssued, ApiKeyRevoked
from app.people import service as people
from app.people.schemas import MemberPeople, MemberPersonOut

#: Every write here is admin-only for dashboard sessions unless a route says otherwise: the app-wide
#: ``global_write_guard`` (deny by default) covers this router like every other.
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


@router.get("/memberships", response_model=MemberPeople)
async def my_people(caller: MemberOnboardingCaller, _: AdminRole, db: DbSession):
    rows = await people.member_memberships(db, caller.member_id)
    return MemberPeople(items=[MemberPersonOut(id=m.id, user_id=u.id, full_name=u.full_name, phone_mask=u.phone_mask,
                                               role=m.role.value, created_at=m.created_at) for m, u in rows])


@router.post("/memberships/{membership_id}/revoke")
async def revoke_membership(membership_id: uuid.UUID, caller: MemberOnboardingCaller, _: AdminRole, db: DbSession):
    """Takes effect on the person's very next request (no session cache). Removing access is always
    allowed, even while PENDING or suspended."""
    membership = await people.revoke_membership(db, caller, caller.member_id, membership_id)
    return {"id": str(membership.id), "revoked_at": membership.revoked_at.isoformat()}


@router.get("/app-authorisations", response_model=AuthorisationList)
async def my_app_authorisations(caller: MemberOnboardingCaller, db: DbSession):
    """A clinic sees the apps it authorised; an app sees the clinics that authorised it."""
    items = await authorisations.list_for(db, caller.member_id, caller.member_kind)
    return AuthorisationList(items=[AuthorisationOut.model_validate(a) for a in items])


@router.post("/app-authorisations", status_code=201, response_model=AuthorisationOut)
async def authorise_app(body: AuthorisationCreate, caller: NewBusinessCaller, db: DbSession, idem: IdempotencyDep):
    """Let an app place orders in this clinic's name (new business: approved and not suspended)."""
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    authorisation = await authorisations.grant(db, caller, caller.member_id, body.app_member_id)
    return await idem.finish(201, AuthorisationOut.model_validate(authorisation))


@router.post("/app-authorisations/{authorisation_id}/revoke", response_model=AuthorisationOut)
async def revoke_app_authorisation(authorisation_id: uuid.UUID, caller: MemberOnboardingCaller, db: DbSession):
    """Withdrawing an authorisation is always allowed (even while PENDING or suspended)."""
    return AuthorisationOut.model_validate(
        await authorisations.revoke(db, caller, caller.member_id, authorisation_id))


@router.get("/eligibility", response_model=EligibilityOut)
async def my_eligibility(caller: MemberOnboardingCaller, db: DbSession):
    """Computed now from the stored facts (design §7.3); never a stored flag."""
    return EligibilityOut(**await eligibility.summary(db, await service.get_member(db, caller.member_id)))


@router.get("/sendability", response_model=SendabilityOut)
async def my_sendability(caller: MemberOnboardingCaller, db: DbSession, doctor_id: uuid.UUID | None = None,
                         clinic_id: uuid.UUID | None = None):
    """Could this member send an order right now, for this doctor (and, for an app, this clinic)?"""
    sender = await service.get_member(db, caller.member_id)
    result = await eligibility.sendability(db, sender=sender, clinic_id=clinic_id, doctor_id=doctor_id)
    return SendabilityOut(ok=result.ok, reasons=list(result.reasons))


@router.put("/accepting-orders", response_model=MemberProfileOut)
async def set_accepting_orders(body: AcceptingOrders, caller: MemberOnboardingCaller, db: DbSession):
    """The lab's own on/off switch (holidays, overload). LAB_ADMIN or the lab's key."""
    await service.set_accepting_orders(db, caller, caller.member_id, body.accepting)
    return await profile_of(db, caller.member_id)


class OrderVisibility(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doctors_see_all_clinic_orders: bool


@router.put("/order-visibility", response_model=MemberProfileOut)
async def set_order_visibility(body: OrderVisibility, caller: MemberOnboardingCaller, db: DbSession):
    """A clinic's choice (CLINIC_ADMIN or the clinic's key): may every doctor of the clinic see all its orders? Off by
    default — a doctor sees the orders placed in their name, whoever entered them. Audited."""
    await service.set_doctors_see_all(db, caller, caller.member_id, body.doctors_see_all_clinic_orders)
    return await profile_of(db, caller.member_id)


@router.post("/doctors/{doctor_id}/deactivate", response_model=DoctorOut)
async def deactivate_my_doctor(doctor_id: uuid.UUID, caller: MemberOnboardingCaller, db: DbSession):
    """A doctor who left: no new orders can name them. Their past orders are untouched."""
    return DoctorOut.of(await service.set_doctor_active(db, caller, caller.member_id, doctor_id, False))


@router.post("/doctors/{doctor_id}/reactivate", response_model=DoctorOut)
async def reactivate_my_doctor(doctor_id: uuid.UUID, caller: MemberOnboardingCaller, db: DbSession):
    return DoctorOut.of(await service.set_doctor_active(db, caller, caller.member_id, doctor_id, True))


@router.post("/doctors/{doctor_id}/link-me", response_model=DoctorOut)
async def link_me_to_doctor(doctor_id: uuid.UUID, caller: MemberOnboardingCaller, db: DbSession):
    """The signed-in admin is this doctor (e.g. a solo practice)."""
    return DoctorOut.of(await service.link_doctor_to_caller(db, caller, doctor_id))


# ---------------------------------------------------------------- self-service API keys (review round 1, V-I3)


class MyKey(BaseModel):
    id: uuid.UUID
    name: str
    key_prefix: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class MyKeys(BaseModel):
    items: list[MyKey]


def _session_only(caller) -> None:
    if caller.user_id is None:
        raise ApiError(403, "SESSION_REQUIRED", "Keys are managed by a signed-in admin, not by another key", None)


@router.get("/api-keys", response_model=MyKeys)
async def my_api_keys(caller: MemberCaller, _: AdminRole, db: DbSession):
    keys = await service.member_keys(db, caller.member_id)
    return MyKeys(items=[MyKey(id=k.id, name=k.name, key_prefix=k.key_prefix, created_at=k.created_at,
                               last_used_at=k.last_used_at, revoked_at=k.revoked_at) for k in keys])


@router.post("/api-keys", status_code=201, response_model=ApiKeyIssued)
async def create_my_api_key(body: ApiKeyCreate, caller: NewBusinessCaller, _: AdminRole, db: DbSession,
                            idem: IdempotencyDep):
    """A verified member asks for an API key (design §7.1). Shown once; only its hash is stored. Needs the same
    standing as a key-claim link: approved, contact confirmed, not suspended, no re-verification pending."""
    _session_only(caller)
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    key, raw = await service.issue_own_key(db, caller, body.name)
    issued = ApiKeyIssued(id=key.id, key=raw, key_prefix=key.key_prefix, created_at=key.created_at)
    return await idem.finish(201, issued, secret_fields=("key",))


@router.delete("/api-keys/{key_id}", response_model=ApiKeyRevoked)
async def revoke_my_api_key(key_id: uuid.UUID, caller: MemberOnboardingCaller, _: AdminRole, db: DbSession):
    """Revoking is always allowed (even while suspended); refused on the very next request."""
    _session_only(caller)
    key = await service.revoke_own_key(db, caller, caller.member_id, key_id)
    return ApiKeyRevoked(id=key.id, revoked_at=key.revoked_at)


@router.post("/doctors/{doctor_id}/unlink", response_model=DoctorOut)
async def unlink_my_doctor(doctor_id: uuid.UUID, caller: MemberOnboardingCaller, db: DbSession):
    """Remove a doctor record's login link (a wrong link, or a person who left)."""
    return DoctorOut.of(await service.unlink_doctor(db, caller, caller.member_id, doctor_id))
