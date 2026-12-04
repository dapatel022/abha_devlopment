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
from typing import Annotated, Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, StringConstraints

from app.auth.deps import (
    AdminRole,
    MemberCaller,
    MemberOnboardingCaller,
    NewBusinessCaller,
    OperatorCaller,
    open_to_every_role,
)
from app.db import DbSession
from app.errors import ApiError
from app.idempotency import IdempotencyDep
from app.joining import service
from app.joining.models import InvitePurpose
from app.joining.schemas import (
    ContactChangeCreate,
    DoctorLoginInviteCreate,
    InviteCompleted,
    InviteIssued,
    InvitePeek,
    KeyClaimCollect,
    KeyClaimCreate,
    KeyClaimIssued,
    KeyClaimPeek,
    MemberInviteCreate,
    NominationCreate,
    PendingStaffInvite,
    PendingStaffInvites,
    StaffInviteCreate,
    StaffInviteIssued,
)
from app.members.models import MemberKind
from app.members.schemas import ApiKeyIssued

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


@router.post("/members/me/nominations", status_code=201, response_model=InviteIssued, tags=["joining"])
async def nominate(body: NominationCreate, caller: NewBusinessCaller, _: AdminRole, db: DbSession,
                   idem: IdempotencyDep):
    """Invite a lab or clinic you work with. It joins on equal terms: nominating gives you no
    preference of any kind (design §5)."""
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    member, invite = await service.invite_member(db, caller, body, nominated_by=caller.member_id)
    return await idem.finish(201, _issued(member.id, invite))


@router.post("/members/me/staff-invites", status_code=201, response_model=StaffInviteIssued, tags=["joining"])
async def invite_staff(body: StaffInviteCreate, caller: MemberCaller, _: AdminRole, db: DbSession,
                       idem: IdempotencyDep):
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    invite = await service.invite_staff(db, caller, caller.member_id, body)
    return await idem.finish(201, StaffInviteIssued(invite_id=invite.id, role=invite.role.value,
                                                    expires_at=invite.expires_at,
                                                    destination_mask=invite.destination_mask))


@router.post("/admin/members/{member_id}/doctors/{doctor_id}/login-invites", **admin, status_code=201,
             response_model=StaffInviteIssued)
async def operator_doctor_login_invite(member_id: uuid.UUID, doctor_id: uuid.UUID, body: DoctorLoginInviteCreate,
                                       caller: OperatorCaller, db: DbSession, idem: IdempotencyDep):
    """The only way to link a doctor record that had a login to a DIFFERENT person (plan 02 follow-up): the clinic's
    own admin can re-invite only the previous login's phone. The previous login's phone is told when it happens."""
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    invite = await service.operator_doctor_login_invite(db, caller, member_id, doctor_id, body.full_name, body.phone)
    return await idem.finish(201, StaffInviteIssued(invite_id=invite.id, role=invite.role.value,
                                                    expires_at=invite.expires_at,
                                                    destination_mask=invite.destination_mask))


@router.get("/members/me/staff-invites", response_model=PendingStaffInvites, tags=["joining"])
async def pending_staff_invites(caller: MemberOnboardingCaller, _: AdminRole, db: DbSession):
    items = await service.pending_staff_invites(db, caller.member_id)
    return PendingStaffInvites(items=[PendingStaffInvite(
        id=i.id, role=i.role.value, invitee_name=i.invitee_name, destination_mask=i.destination_mask,
        expires_at=i.expires_at, created_at=i.created_at) for i in items])


@router.post("/members/me/staff-invites/{invite_id}/revoke", tags=["joining"])
async def revoke_staff_invite(invite_id: uuid.UUID, caller: MemberOnboardingCaller, _: AdminRole, db: DbSession):
    """Withdraw an unused staff invite. Always allowed (even while PENDING or suspended)."""
    invite = await service.revoke_staff_invite(db, caller, caller.member_id, invite_id)
    return {"id": str(invite.id), "revoked_at": invite.revoked_at.isoformat() if invite.revoked_at else None,
            "used_at": invite.used_at.isoformat() if invite.used_at else None}


@router.post("/public/sign-up", status_code=202, tags=["joining"])
@open_to_every_role
async def public_sign_up(body: MemberInviteCreate, db: DbSession):
    """Public, unauthenticated. The answer never says whether anything was created."""
    await service.sign_up(db, body)
    return {"status": "accepted"}


# ---- Plan WEB B10 (web review SEC-2): the token in a POST BODY — never in a path or query a proxy or the browser's
# history keeps. Literal routes BEFORE the ``/{token}`` routes. The GET/POST-by-path routes below stay until the web
# app has moved to these (retiring them is a later step: ledger B10).


class TokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: Annotated[str, StringConstraints(max_length=200)]


class InviteCompleteIn(TokenIn):
    """``data``: exactly what the retired ``POST /public/invites/{token}`` took (the profile by kind, or ``{"accept": true}``, or
    the contact-change confirmation)."""
    data: Any


class KeyClaimCollectIn(TokenIn):
    claim: Literal[True]


@router.post("/public/invites/peek", response_model=InvitePeek, tags=["joining"])
@open_to_every_role
async def peek_invite(body: TokenIn, db: DbSession):
    """What an invite link is for (the token in the BODY; the GET-by-path route is retired, API2-12)."""
    return await open_invite(body.token, db)


@router.post("/public/invites/complete", response_model=InviteCompleted, tags=["joining"])
@open_to_every_role
async def complete_invite_by_body(body: InviteCompleteIn, db: DbSession):
    """Use an invite link (the token in the BODY, the form in ``data``); the path form is retired (API3-5)."""
    return await complete_invite(body.token, db, body.data)


@router.post("/public/api-key-claims/peek", response_model=KeyClaimPeek, tags=["joining"])
@open_to_every_role
async def peek_key_claim(body: TokenIn, db: DbSession):
    """What a key-claim link is for (the token in the BODY; the GET-by-path route is retired, API2-12)."""
    return await open_key_claim(body.token, db)


@router.post("/public/api-key-claims/collect", status_code=201, response_model=ApiKeyIssued, tags=["joining"])
@open_to_every_role
async def collect_key_by_body(body: KeyClaimCollectIn, db: DbSession):
    """Collect the key (the token in the BODY): shown once, here, and never again (the path form is retired, API3-5)."""
    return await collect_key(body.token, KeyClaimCollect(claim=body.claim), db)


async def open_invite(token: str, db: DbSession) -> InvitePeek:
    """What an invite is for. Web review round 2 (API2-12): the GET-by-path route is RETIRED (a token in a path reaches
    proxy logs); this is the body route's own function."""
    invite, member = await service.peek(db, token)
    return InvitePeek(purpose=invite.purpose.value, member_kind=member.kind, legal_name=member.legal_name,
                      destination_mask=invite.destination_mask, expires_at=invite.expires_at,
                      role=invite.role.value if invite.role else None)


#: Web review round 3 (API3-5, AA-9): the path-form POST routes are RETIRED like the GET ones (API2-12) — a token in the
#: request line reaches proxy and access logs. Their paths answer 405 ``ROUTE_RETIRED``, naming the body route; the
#: token is never read, looked up or used up.
_RETIRED = {"invites": "POST /api/v1/public/invites/complete {token, data}",
            "api-key-claims": "POST /api/v1/public/api-key-claims/collect {token, claim}"}


@router.post("/public/invites/{token}", include_in_schema=False)
@open_to_every_role
async def retired_invite_by_path(token: str):
    raise ApiError(405, "ROUTE_RETIRED", f"This route is retired: send the token in the body — {_RETIRED['invites']}.",
                   None)


@router.post("/public/api-key-claims/{token}", include_in_schema=False)
@open_to_every_role
async def retired_key_claim_by_path(token: str):
    raise ApiError(405, "ROUTE_RETIRED", "This route is retired: send the token in the body — "
                   f"{_RETIRED['api-key-claims']}.", None)


async def complete_invite(token: str, db: DbSession, body: Any):
    """MEMBER_JOIN: the profile (by kind) — confirms the contact channel. STAFF_JOIN: ``{"accept": true}``. Called by
    the body route only (``POST /public/invites/complete``)."""
    invite, member = await service.complete(db, token, body)
    joining_app = invite.purpose == InvitePurpose.MEMBER_JOIN and member.kind == MemberKind.APP
    next_step = ("NONE" if invite.purpose == InvitePurpose.CONTACT_CHANGE
                 else "AWAIT_VERIFICATION" if joining_app else "SIGN_IN")
    return InviteCompleted(purpose=invite.purpose.value, member_id=member.id,
                           channel_confirmed=member.channel_confirmed_at is not None, next_step=next_step)


@router.post("/admin/members/{member_id}/contact-change", **admin, status_code=201, response_model=InviteIssued)
async def change_contact(member_id: uuid.UUID, body: ContactChangeCreate, caller: OperatorCaller, db: DbSession):
    """Sends a confirmation link to the NEW destination; nothing changes until its holder confirms."""
    invite = await service.request_contact_change(db, caller, member_id, body)
    return _issued(member_id, invite)


@router.post("/admin/members/{member_id}/api-key-claims", **admin, status_code=201, response_model=KeyClaimIssued)
async def issue_key_claim(member_id: uuid.UUID, body: KeyClaimCreate, caller: OperatorCaller, db: DbSession,
                          idem: IdempotencyDep):
    """For APP members (no dashboard users): the key is collected by the app through a one-time link
    sent to its confirmed contact. The operator never sees it."""
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    invite = await service.issue_key_claim(db, caller, member_id, body.name)
    return await idem.finish(201, KeyClaimIssued(member_id=member_id, claim_id=invite.id,
                                                 expires_at=invite.expires_at,
                                                 destination_mask=invite.destination_mask))


async def open_key_claim(token: str, db: DbSession) -> KeyClaimPeek:
    """What a key claim is for. Web review round 2 (API2-12): the GET-by-path route is RETIRED; this is the body
    route's own function."""
    invite, _ = await service.peek(db, token, service.CLAIM_PURPOSES)
    return KeyClaimPeek(key_name=invite.invitee_name, expires_at=invite.expires_at,
                        destination_mask=invite.destination_mask)


async def collect_key(token: str, body: KeyClaimCollect, db: DbSession):
    """Public, unauthenticated: the link IS the credential. The key is shown once, here, and never again. Called by the
    body route only (``POST /public/api-key-claims/collect``)."""
    key, raw = await service.claim_key(db, token)
    return ApiKeyIssued(id=key.id, key=raw, key_prefix=key.key_prefix, created_at=key.created_at)
