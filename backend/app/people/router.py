"""Dashboard sign-in: /api/v1/auth/*.

★ PUBLIC (unauthenticated) routes: /auth/otp/request and /auth/otp/verify. They must be rate-limited
  at the proxy (per client address, set by the proxy itself — never a forwarded header the client
  can write). The app adds only limits keyed on the protected destination (people/service.py).
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from app.auth.deps import open_to_every_role, require_session
from app.db import DbSession
from app.people import service
from app.people.schemas import (
    EmailConfirm,
    EmailConfirmationRequest,
    EmailConfirmed,
    Me,
    MembershipOut,
    OtpRequest,
    OtpRequested,
    OtpVerify,
    SignedIn,
    UserOut,
)

router = APIRouter(prefix="/api/v1/auth", tags=["sign-in"])
SessionDep = Annotated[tuple, Depends(require_session)]


def _memberships(views) -> list[MembershipOut]:
    return [MembershipOut(id=m.id, member_id=m.member_id, member_kind=m.member_kind, legal_name=m.legal_name,
                          role=m.role.value) for m in views]


def _user(user) -> UserOut:
    return UserOut(id=user.id, full_name=user.full_name, phone_mask=user.phone_mask)


@router.post("/otp/request", status_code=202, response_model=OtpRequested)
@open_to_every_role
async def request_code(body: OtpRequest, db: DbSession):
    challenge_id, expires_in = await service.request_otp(db, phone=body.phone, email=body.email)
    return OtpRequested(challenge_id=challenge_id, expires_in_seconds=expires_in)


@router.post("/otp/verify", response_model=SignedIn)
@open_to_every_role
async def verify_code(body: OtpVerify, db: DbSession):
    user, session, raw = await service.verify_otp(db, body.challenge_id, body.code)
    return SignedIn(session_token=raw, expires_at=session.expires_at, user=_user(user),
                    memberships=_memberships(await service.active_memberships(db, user.id)),
                    pending_memberships=_memberships(await service.pending_memberships(db, user.id)))


@router.get("/me", response_model=Me)
async def me(found: SessionDep, db: DbSession):
    _, user = found
    return Me(user=_user(user), memberships=_memberships(await service.active_memberships(db, user.id)),
              pending_memberships=_memberships(await service.pending_memberships(db, user.id)))


@router.post("/sign-out")
@open_to_every_role
async def sign_out(found: SessionDep, db: DbSession):
    session, _ = found
    await service.sign_out(db, session)
    return {"status": "signed_out"}


@router.post("/email/confirmation-request", status_code=202, response_model=OtpRequested)
@open_to_every_role
async def request_email_confirmation(body: EmailConfirmationRequest, found: SessionDep, db: DbSession):
    """Set your email. It cannot be used to sign in until you enter the code sent to it."""
    _, user = found
    challenge_id, expires_in = await service.request_email_confirmation(db, user, body.email)
    return OtpRequested(challenge_id=challenge_id, expires_in_seconds=expires_in)


@router.post("/email/confirm", response_model=EmailConfirmed)
@open_to_every_role
async def confirm_email(body: EmailConfirm, found: SessionDep, db: DbSession):
    _, user = found
    user = await service.confirm_email(db, user, body.challenge_id, body.code)
    return EmailConfirmed(email_mask=user.email_mask, confirmed=True)


@router.post("/pending-memberships/{membership_id}/accept", response_model=MembershipOut)
@open_to_every_role
async def accept_membership(membership_id: uuid.UUID, found: SessionDep, db: DbSession):
    """Someone added you to a member using your phone number; nothing is usable until you accept."""
    _, user = found
    await service.decide_pending_membership(db, user, membership_id, accept=True)
    return next(m for m in _memberships(await service.active_memberships(db, user.id)) if m.id == membership_id)


@router.post("/pending-memberships/{membership_id}/decline")
@open_to_every_role
async def decline_membership(membership_id: uuid.UUID, found: SessionDep, db: DbSession):
    _, user = found
    membership = await service.decide_pending_membership(db, user, membership_id, accept=False)
    return {"id": str(membership.id), "declined_at": membership.revoked_at.isoformat()}
