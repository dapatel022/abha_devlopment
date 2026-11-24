"""Joining routes.

★ PUBLIC (unauthenticated): /public/sign-up and /public/invites/{token}. They MUST be rate-limited
  at the proxy (per client address as the proxy itself sees it — never X-Forwarded-For from the
  client). The app adds only database-backed limits keyed on the protected destination. Invite
  tokens carry 256 random bits, so guessing them is not a practical attack; the proxy limit
  protects the database and the messaging cost.
★ The token sits in the path; logs record route templates only (``/public/invites/{token}``).
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Body, Depends

from app.auth.deps import (
    AdminRole,
    MemberCaller,
    MemberOnboardingCaller,
    NewBusinessCaller,
    OperatorCaller,
    session_write_guard,
)
from app.db import DbSession
from app.idempotency import IdempotencyDep
from app.joining import service
from app.joining.models import InvitePurpose
from app.joining.schemas import (
    InviteCompleted,
    InviteIssued,
    InvitePeek,
    MemberInviteCreate,
    NominationCreate,
    PendingStaffInvite,
    PendingStaffInvites,
    StaffInviteCreate,
    StaffInviteIssued,
)
from app.members.models import MemberKind

router = APIRouter(prefix="/api/v1")
admin = {"include_in_schema": False}


def _issued(member_id, invite) -> InviteIssued:
    return InviteIssued(member_id=member_id, invite_id=invite.id, expires_at=invite.expires_at,
                        destination_mask=invite.destination_mask)


@router.post("/admin/invites", **admin, status_code=201, response_model=InviteIssued)
async def operator_invite(body: MemberInviteCreate, caller: OperatorCaller, db: DbSession, idem: IdempotencyDep):
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    member, invite = await service.invite_member(db, caller, body)
    return await idem.finish(201, _issued(member.id, invite))


@router.post("/admin/members/{member_id}/reissue-invite", **admin, response_model=InviteIssued)
async def reissue_invite(member_id: uuid.UUID, caller: OperatorCaller, db: DbSession):
    invite = await service.reissue(db, caller, member_id)
    return _issued(member_id, invite)


#: Writes under /members/me carry the same deny-by-default session guard as app/members/router_self.py.
_member_write = {"dependencies": [Depends(session_write_guard)]}


@router.post("/members/me/nominations", status_code=201, response_model=InviteIssued, tags=["joining"],
             **_member_write)
async def nominate(body: NominationCreate, caller: NewBusinessCaller, _: AdminRole, db: DbSession,
                   idem: IdempotencyDep):
    """Invite a lab or clinic you work with. It joins on equal terms: nominating gives you no
    preference of any kind (design §5)."""
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    member, invite = await service.invite_member(db, caller, body, nominated_by=caller.member_id)
    return await idem.finish(201, _issued(member.id, invite))


@router.post("/members/me/staff-invites", status_code=201, response_model=StaffInviteIssued, tags=["joining"],
             **_member_write)
async def invite_staff(body: StaffInviteCreate, caller: MemberCaller, _: AdminRole, db: DbSession,
                       idem: IdempotencyDep):
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    invite = await service.invite_staff(db, caller, caller.member_id, body)
    return await idem.finish(201, StaffInviteIssued(invite_id=invite.id, role=invite.role.value,
                                                    expires_at=invite.expires_at,
                                                    destination_mask=invite.destination_mask))


@router.get("/members/me/staff-invites", response_model=PendingStaffInvites, tags=["joining"])
async def pending_staff_invites(caller: MemberOnboardingCaller, _: AdminRole, db: DbSession):
    items = await service.pending_staff_invites(db, caller.member_id)
    return PendingStaffInvites(items=[PendingStaffInvite(
        id=i.id, role=i.role.value, invitee_name=i.invitee_name, destination_mask=i.destination_mask,
        expires_at=i.expires_at, created_at=i.created_at) for i in items])


@router.post("/members/me/staff-invites/{invite_id}/revoke", tags=["joining"], **_member_write)
async def revoke_staff_invite(invite_id: uuid.UUID, caller: MemberOnboardingCaller, _: AdminRole, db: DbSession):
    """Withdraw an unused staff invite. Always allowed (even while PENDING or suspended)."""
    invite = await service.revoke_staff_invite(db, caller, caller.member_id, invite_id)
    return {"id": str(invite.id), "revoked_at": invite.revoked_at.isoformat() if invite.revoked_at else None,
            "used_at": invite.used_at.isoformat() if invite.used_at else None}


@router.post("/public/sign-up", status_code=202, tags=["joining"])
async def public_sign_up(body: MemberInviteCreate, db: DbSession):
    """Public, unauthenticated. The answer never says whether anything was created."""
    await service.sign_up(db, body)
    return {"status": "accepted"}


@router.get("/public/invites/{token}", response_model=InvitePeek, tags=["joining"])
async def open_invite(token: str, db: DbSession):
    invite, member = await service.peek(db, token)
    return InvitePeek(purpose=invite.purpose.value, member_kind=member.kind, legal_name=member.legal_name,
                      destination_mask=invite.destination_mask, expires_at=invite.expires_at,
                      role=invite.role.value if invite.role else None)


@router.post("/public/invites/{token}", response_model=InviteCompleted, tags=["joining"])
async def complete_invite(token: str, db: DbSession, body: Any = Body(...)):
    """MEMBER_JOIN: the profile (by kind) — confirms the contact channel. STAFF_JOIN: ``{"accept": true}``."""
    invite, member = await service.complete(db, token, body)
    joining_app = invite.purpose == InvitePurpose.MEMBER_JOIN and member.kind == MemberKind.APP
    return InviteCompleted(purpose=invite.purpose.value, member_id=member.id,
                           channel_confirmed=member.channel_confirmed_at is not None,
                           next_step="AWAIT_VERIFICATION" if joining_app else "SIGN_IN")
