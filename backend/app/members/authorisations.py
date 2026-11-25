"""App-acts-for-clinic authorisation (design §7.2).

An APP member (the owner's EHR, any EMR) that places orders for clinics must name, on each order,
a CLINIC and doctor that have authorised that app. The clinic grants and revokes it; the operator
may record it during onboarding. Plan 04 checks ``active_authorisation`` on every API order.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import actor_handle, record_for
from app.auth.deps import MemberCaller, MemberOnboardingCaller, OperatorCaller
from app.db import DbSession
from app.errors import ApiError
from app.idempotency import IdempotencyDep
from app.members.models import AppAuthorisation, AppKind, Member, MemberKind, VerificationStatus


class AuthorisationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app_member_id: uuid.UUID


class OperatorAuthorisationCreate(AuthorisationCreate):
    clinic_member_id: uuid.UUID

    @model_validator(mode="after")
    def _distinct(self) -> OperatorAuthorisationCreate:
        if self.clinic_member_id == self.app_member_id:
            raise ValueError("a member cannot authorise itself")
        return self


class AuthorisationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    clinic_member_id: uuid.UUID
    app_member_id: uuid.UUID
    granted_at: datetime
    revoked_at: datetime | None


class AuthorisationList(BaseModel):
    items: list[AuthorisationOut]


class DirectoryApp(BaseModel):
    id: uuid.UUID
    legal_name: str
    app_kind: AppKind | None


class DirectoryApps(BaseModel):
    items: list[DirectoryApp]


async def active_authorisation(db: AsyncSession, clinic_id: uuid.UUID, app_id: uuid.UUID) -> AppAuthorisation | None:
    return (await db.execute(select(AppAuthorisation).where(
        AppAuthorisation.clinic_member_id == clinic_id, AppAuthorisation.app_member_id == app_id,
        AppAuthorisation.revoked_at.is_(None)))).scalar_one_or_none()


async def grant(db: AsyncSession, caller: Any, clinic_id: uuid.UUID, app_id: uuid.UUID) -> AppAuthorisation:
    clinic = await db.get(Member, clinic_id)
    if clinic is None:
        raise ApiError(404, "MEMBER_NOT_FOUND", "No member with this id", "clinic_member_id")
    if clinic.kind != MemberKind.CLINIC:
        raise ApiError(403, "WRONG_MEMBER_KIND", "Only a CLINIC member can authorise an app", None)
    app = await db.get(Member, app_id)
    if (app is None or app.kind != MemberKind.APP or app.verification_status != VerificationStatus.APPROVED
            or app.suspended_at is not None or app.reverification_required_at is not None):
        raise ApiError(404, "APP_NOT_FOUND", "No verified app with this id", "app_member_id")
    authorisation = AppAuthorisation(clinic_member_id=clinic.id, app_member_id=app.id,
                                     granted_by_actor_type=caller.actor_type, granted_by=actor_handle(caller))
    try:
        async with db.begin_nested():
            db.add(authorisation)
            await db.flush()
    except IntegrityError:
        raise ApiError(409, "ALREADY_AUTHORISED", "This app is already authorised by this clinic",
                       "app_member_id") from None
    await record_for(db, caller, action="app_authorisation.granted", subject_type="app_authorisation",
                     subject_id=authorisation.id, member_id=clinic.id,
                     detail={"authorisation_id": authorisation.id, "clinic_member_id": clinic.id,
                             "app_member_id": app.id})
    return authorisation


async def revoke(db: AsyncSession, caller: Any, clinic_id: uuid.UUID, authorisation_id: uuid.UUID) -> AppAuthorisation:
    authorisation = (await db.execute(select(AppAuthorisation).where(
        AppAuthorisation.id == authorisation_id, AppAuthorisation.clinic_member_id == clinic_id)
        .with_for_update())).scalar_one_or_none()
    if authorisation is None:  # another clinic's grant looks exactly like a missing one
        raise ApiError(404, "AUTHORISATION_NOT_FOUND", "No authorisation with this id", "authorisation_id")
    if authorisation.revoked_at is None:
        authorisation.revoked_at = datetime.now(timezone.utc)
        authorisation.revoked_by = actor_handle(caller)
        await db.flush()
        await record_for(db, caller, action="app_authorisation.revoked", subject_type="app_authorisation",
                         subject_id=authorisation.id, member_id=clinic_id,
                         detail={"authorisation_id": authorisation.id})
    return authorisation


async def list_for(db: AsyncSession, member_id: uuid.UUID, kind: MemberKind) -> list[AppAuthorisation]:
    column = AppAuthorisation.clinic_member_id if kind == MemberKind.CLINIC else AppAuthorisation.app_member_id
    return list((await db.execute(select(AppAuthorisation).where(column == member_id,
                                                                 AppAuthorisation.revoked_at.is_(None))
                                  .order_by(AppAuthorisation.granted_at))).scalars())


# =========================================================================== routes outside /members/me

router = APIRouter(prefix="/api/v1")


@router.get("/directory/apps", response_model=DirectoryApps, tags=["directory"])
async def directory_of_apps(caller: MemberOnboardingCaller, db: DbSession):
    """Verified apps a clinic can authorise. Ordered by name only (no ranking of any kind)."""
    rows = (await db.execute(select(Member).where(
        Member.kind == MemberKind.APP, Member.verification_status == VerificationStatus.APPROVED,
        Member.suspended_at.is_(None), Member.reverification_required_at.is_(None))
        .order_by(Member.legal_name, Member.id))).scalars()
    return DirectoryApps(items=[DirectoryApp(id=m.id, legal_name=m.legal_name, app_kind=m.app_kind) for m in rows])


@router.post("/admin/app-authorisations", include_in_schema=False, status_code=201, response_model=AuthorisationOut)
async def operator_records_authorisation(body: OperatorAuthorisationCreate, caller: OperatorCaller, db: DbSession,
                                         idem: IdempotencyDep):
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    authorisation = await grant(db, caller, body.clinic_member_id, body.app_member_id)
    return await idem.finish(201, AuthorisationOut.model_validate(authorisation))


class AuthorisedDoctor(BaseModel):
    id: uuid.UUID
    full_name: str
    council: str
    registration_number: str


class AuthorisedDoctors(BaseModel):
    items: list[AuthorisedDoctor]


@router.get("/members/me/authorised-clinics/{clinic_id}/doctors", response_model=AuthorisedDoctors, tags=["members"])
async def doctors_of_authorising_clinic(clinic_id: uuid.UUID, caller: MemberCaller, db: DbSession):
    """An app lists the active, approved doctors of a clinic that authorised it, to name one on an order
    (plan 04). Only while the authorisation is active; anything else looks exactly like a missing clinic."""
    if caller.member_kind != MemberKind.APP or await active_authorisation(db, clinic_id, caller.member_id) is None:
        raise ApiError(404, "CLINIC_NOT_FOUND", "No clinic has authorised this app with this id", "clinic_id")
    from app.members.models import Doctor
    rows = (await db.execute(select(Doctor).where(
        Doctor.member_id == clinic_id, Doctor.is_active.is_(True),
        Doctor.verification_status == VerificationStatus.APPROVED).order_by(Doctor.full_name, Doctor.id))).scalars()
    return AuthorisedDoctors(items=[AuthorisedDoctor(id=d.id, full_name=d.full_name, council=d.council,
                                                     registration_number=d.registration_number) for d in rows])
