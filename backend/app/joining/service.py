"""Joining the network (design §7.1): invite links, nominations, public sign-up, staff invites.

★ The member's contact channel is confirmed ONLY here, when the holder of the single-use link
  submits it (design §7.3 check 2). No operator route can set it (tests/test_joining.py scans the
  code for any other assignment).
★ Everything happens in the request's transaction: the token is consumed by one atomic UPDATE, then
  the submission is validated and written. Any error rolls the whole thing back — including the
  consumption — so a typo never burns the link.
★ Messages are queued in the same transaction (app/messaging/service.py), so a link is never sent
  for an invite that was rolled back.
"""

from __future__ import annotations

import hashlib
import secrets
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi.exceptions import RequestValidationError
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import Actor, actor_handle, record_for
from app.auth.models import ApiKey
from app.config import get_settings
from app.errors import ApiError
from app.joining.models import Invite, InvitePurpose
from app.joining.schemas import JoinSubmission, MemberInviteCreate, StaffAccept, StaffInviteCreate
from app.members import service as members
from app.members.models import Channel, Doctor, Member, MemberKind, VerificationStatus
from app.members.profile import ProfileUpdate
from app.messaging.models import MessageTemplate
from app.messaging.service import queue_message
from app.outbox.service import enqueue
from app.people import service as people
from app.people.models import ADMIN_ROLES, ROLES_BY_KIND, Membership, User, UserRole
from app.security import contacts, crypto

TOKEN_PREFIX = "oni_"
SIGN_UP_LOCK = 0x4F4E5355  # "ONSU": the advisory lock that serialises public sign-ups
_TOKEN_LENGTH = len(TOKEN_PREFIX) + 43  # token_urlsafe(32)
LINK = Actor("LINK")
PUBLIC = Actor("PUBLIC")
_ADMIN_ROLE = {MemberKind.CLINIC: UserRole.CLINIC_ADMIN, MemberKind.LAB: UserRole.LAB_ADMIN}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _not_found() -> ApiError:
    # Unknown, expired and used links get exactly the same answer.
    return ApiError(404, "INVITE_NOT_FOUND", "This link is not valid. It may have expired or been used already.",
                    None)


def _channel_kind(channel: Channel) -> str:
    return "phone" if channel.is_phone else "email"


# =========================================================================== tokens


async def issue_invite(db: AsyncSession, actor: Any, *, purpose: InvitePurpose, member: Member, channel: Channel,
                       destination: str, role: UserRole | None = None, invitee_name: str | None = None,
                       doctor_id: uuid.UUID | None = None,
                       nominated_by: uuid.UUID | None = None) -> tuple[Invite, str]:
    """Create the invite and queue its message. ``destination`` is normalised. Returns ``(invite, raw)``;
    the raw token goes ONLY into the message."""
    settings = get_settings()
    raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
    protected = contacts.protect(destination, _channel_kind(channel))
    hmac_fp, enc_fp = contacts.current_fingerprints()
    now = _now()
    invite = Invite(purpose=purpose, created_at=now, member_id=member.id, token_hash=hash_token(raw), channel=channel,
                    destination_digest=protected.digest, destination_encrypted=protected.encrypted,
                    destination_mask=protected.mask, hmac_key_fp=hmac_fp, enc_key_fp=enc_fp, role=role,
                    invitee_name=invitee_name, doctor_id=doctor_id, invited_by_actor_type=actor.actor_type,
                    invited_by=actor_handle(actor) if actor.actor_type not in ("PUBLIC", "LINK") else None,
                    nominated_by_member_id=nominated_by,
                    invited_by_key_id=getattr(actor, "key_id", None),
                    invited_by_membership_id=getattr(actor, "membership_id", None),
                    expires_at=now + timedelta(days=settings.INVITE_TTL_DAYS))
    db.add(invite)
    await db.flush()
    link = f"{settings.PUBLIC_WEB_BASE_URL.rstrip('/')}/join/{raw}"
    days = settings.INVITE_TTL_DAYS
    # ★ Security review finding 5 + follow-up: a message carries a member's name ONLY when an operator has
    #   APPROVED that member (i.e. checked the legal name) and the name passes ``message_name``'s allow-list;
    #   otherwise the fixed template with no member text. Never any text typed by the caller of this request
    #   (public sign-up, invitee names typed by an admin). Refusal never fails the send.
    name = message_name(member)
    if purpose == InvitePurpose.MEMBER_JOIN:
        template = MessageTemplate.MEMBER_INVITE
        who = f" as {name}" if name else ""
        body = (f"You are invited to join the health order network{who}. Open {link} to confirm this contact "
                f"and complete your details. The link works once and expires in {days} days.")
    else:
        template = MessageTemplate.STAFF_INVITE
        who = name or "A member of the health order network"
        body = (f"{who} has added you to the health order network. Open {link} to accept. "
                f"The link works once and expires in {days} days.")
    await queue_message(db, template=template, channel=channel, destination=destination, body=body)
    return invite, raw


MESSAGE_NAME_MAX = 60
_NAME_PUNCTUATION = frozenset(" &.,'-()")


def _allowed_char(ch: str) -> bool:
    """Letters and combining marks of any script (Indic vowel signs are marks), decimal digits, and
    a few punctuation characters. Everything else — underscores, slashes, colons, look-alike dots,
    invisible characters — is refused."""
    return ch in _NAME_PUNCTUATION or unicodedata.category(ch)[0] in ("L", "M") or unicodedata.category(ch) == "Nd"


def _looks_like_domain_or_number(name: str) -> bool:
    for i, ch in enumerate(name):
        if ch == "." and 0 < i < len(name) - 1 and name[i - 1].isalnum() and name[i + 1].isalnum():
            return True  # label.label
    run = 0
    for ch in name:
        run = run + 1 if unicodedata.category(ch) == "Nd" else 0
        if run >= 7:
            return True  # phone-like digit run
    return False


def message_name(member: Member) -> str | None:
    """The member's name as it may appear in an outbound message, or None for the fixed template."""
    if member.verification_status != VerificationStatus.APPROVED or not member.legal_name:
        return None
    name = unicodedata.normalize("NFKC", member.legal_name).strip()
    if (not name or len(name) > MESSAGE_NAME_MAX or not all(_allowed_char(ch) for ch in name)
            or _looks_like_domain_or_number(name)):
        return None
    return name


def _token_shape_ok(raw: str) -> bool:
    return raw.startswith(TOKEN_PREFIX) and len(raw) == _TOKEN_LENGTH


async def peek(db: AsyncSession, raw: str) -> tuple[Invite, Member]:
    """Look at a link WITHOUT using it up (opening the page must not burn the only credential)."""
    if not _token_shape_ok(raw):
        raise _not_found()
    row = (await db.execute(
        select(Invite, Member).join(Member, Member.id == Invite.member_id)
        .where(Invite.token_hash == hash_token(raw), Invite.used_at.is_(None), Invite.revoked_at.is_(None),
               Invite.expires_at > func.now(), Member.verification_status != VerificationStatus.REJECTED)
    )).first()
    if row is None:
        raise _not_found()
    return row[0], row[1]


async def consume(db: AsyncSession, raw: str) -> Invite:
    """Use the link up — ONE atomic statement (same WHERE as ``peek``), so it is single-use under
    concurrency: a second caller waits on the row lock, then finds ``used_at`` set."""
    if not _token_shape_ok(raw):
        raise _not_found()
    invite = (await db.execute(
        update(Invite)
        .where(Invite.token_hash == hash_token(raw), Invite.used_at.is_(None), Invite.revoked_at.is_(None),
               Invite.expires_at > func.now())
        .values(used_at=func.now())
        .returning(Invite)
        .execution_options(synchronize_session=False)
    )).scalar_one_or_none()
    if invite is None:
        raise _not_found()
    return invite


async def invalidate_outstanding(db: AsyncSession, member_id: uuid.UUID, purpose: InvitePurpose) -> None:
    await db.execute(update(Invite).where(Invite.member_id == member_id, Invite.purpose == purpose,
                                          Invite.used_at.is_(None), Invite.revoked_at.is_(None))
                     .values(revoked_at=func.now()))


# =========================================================================== new members


async def create_invited_member(db: AsyncSession, actor: Any, body: MemberInviteCreate, *,
                                nominated_by: uuid.UUID | None = None) -> tuple[Member, Invite]:
    members.refuse_identifier(body.legal_name, "legal_name")
    protected = contacts.protect(body.destination, _channel_kind(body.channel))
    hmac_fp, enc_fp = contacts.current_fingerprints()
    member = Member(kind=body.kind, legal_name=body.legal_name, verification_status=VerificationStatus.PENDING,
                    contact_channel=body.channel, hmac_key_fp=hmac_fp, enc_key_fp=enc_fp,
                    nominated_by_member_id=nominated_by)
    if body.channel.is_phone:
        member.contact_phone_digest, member.contact_phone_encrypted = protected.digest, protected.encrypted
        member.contact_phone_mask = protected.mask
    else:
        member.contact_email_digest, member.contact_email_encrypted = protected.digest, protected.encrypted
        member.contact_email_mask = protected.mask
    db.add(member)
    await db.flush()
    invite, _ = await issue_invite(db, actor, purpose=InvitePurpose.MEMBER_JOIN, member=member,
                                   channel=body.channel, destination=body.destination, nominated_by=nominated_by)
    await enqueue(db, event_type="member.created", payload={"member_id": member.id, "kind": member.kind.value},
                  member_id=member.id)
    return member, invite


async def invite_member(db: AsyncSession, caller: Any, body: MemberInviteCreate, *,
                        nominated_by: uuid.UUID | None = None) -> tuple[Member, Invite]:
    member, invite = await create_invited_member(db, caller, body, nominated_by=nominated_by)
    await record_for(db, caller, action="member.invited", subject_type="member", subject_id=member.id,
                     member_id=member.id, detail={"kind": member.kind.value, "channel": body.channel.value,
                                                  "invite_id": invite.id, "nominated": nominated_by is not None})
    return member, invite


async def sign_up(db: AsyncSession, body: MemberInviteCreate) -> None:
    """Public sign-up. Always answers the same (no enumeration); bounded per destination (silently)
    and globally per hour (429, which reveals nothing about any one destination)."""
    settings = get_settings()
    digests = (contacts.phone_digests if body.channel.is_phone else contacts.email_digests)(body.destination)
    # ★ ONE fixed lock for every public sign-up, held to commit: the hourly cap is a count-then-insert,
    #   which a per-destination lock let concurrent sign-ups to different numbers race past
    #   (security review finding 6). Public sign-ups are rare; serialising them costs nothing.
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": SIGN_UP_LOCK})
    now = _now()
    hourly = (await db.execute(select(func.count()).select_from(Invite).where(
        Invite.purpose == InvitePurpose.MEMBER_JOIN, Invite.invited_by_actor_type == "PUBLIC",
        Invite.created_at > now - timedelta(hours=1)))).scalar_one()
    if hourly >= settings.SIGNUP_MAX_PER_HOUR:
        raise ApiError(429, "SIGN_UP_BUSY", "Too many sign-ups right now. Please try again in an hour.", None)
    same_destination = (await db.execute(select(func.count()).select_from(Invite).where(
        Invite.purpose == InvitePurpose.MEMBER_JOIN, Invite.destination_digest.in_(digests),
        Invite.created_at > now - timedelta(days=1)))).scalar_one()
    if same_destination >= settings.SIGNUP_MAX_PER_DESTINATION_PER_DAY:
        return
    member, invite = await create_invited_member(db, PUBLIC, body)
    await record_for(db, PUBLIC, action="member.signed_up", subject_type="member", subject_id=member.id,
                     member_id=member.id, detail={"kind": member.kind.value, "channel": body.channel.value,
                                                  "invite_id": invite.id})


async def reissue(db: AsyncSession, caller: Any, member_id: uuid.UUID) -> Invite:
    """A fresh join link to the destination ON RECORD (never a caller-supplied one); the old link dies."""
    member = await members.get_member(db, member_id, for_update=True)
    if member.channel_confirmed_at is not None:
        raise ApiError(409, "CHANNEL_ALREADY_CONFIRMED", "This member already completed its link", "member_id")
    if member.contact_channel is None:
        raise ApiError(409, "NO_CONTACT", "This member has no contact to send a link to", "member_id")
    encrypted = member.contact_phone_encrypted if member.contact_channel.is_phone else member.contact_email_encrypted
    await invalidate_outstanding(db, member.id, InvitePurpose.MEMBER_JOIN)
    invite, _ = await issue_invite(db, caller, purpose=InvitePurpose.MEMBER_JOIN, member=member,
                                   channel=member.contact_channel, destination=crypto.decrypt(encrypted))
    await record_for(db, caller, action="invite.reissued", subject_type="member", subject_id=member.id,
                     member_id=member.id, detail={"invite_id": invite.id, "channel": invite.channel.value})
    return invite


# =========================================================================== staff


async def invite_staff(db: AsyncSession, caller: Any, member_id: uuid.UUID, body: StaffInviteCreate) -> Invite:
    member = await members.get_member(db, member_id)
    if body.role not in ROLES_BY_KIND[member.kind]:
        raise ApiError(422, "ROLE_NOT_FOR_KIND", "This role does not exist for this kind of member", "role")
    members.refuse_identifier(body.full_name, "full_name")
    if body.role == UserRole.DOCTOR:
        if body.doctor_id is None:
            raise ApiError(422, "DOCTOR_REQUIRED", "A DOCTOR login belongs to one doctor record", "doctor_id")
        doctor = await members.get_doctor(db, member.id, body.doctor_id)
        if doctor.user_id is not None:
            raise ApiError(409, "DOCTOR_HAS_LOGIN", "This doctor already has a login", "doctor_id")
    elif body.doctor_id is not None:
        raise ApiError(422, "DOCTOR_NOT_EXPECTED", "Only a DOCTOR invite names a doctor", "doctor_id")
    await invalidate_staff_invites_to(db, member.id, body.phone)
    invite, _ = await issue_invite(db, caller, purpose=InvitePurpose.STAFF_JOIN, member=member, channel=Channel.SMS,
                                   destination=body.phone, role=body.role, invitee_name=body.full_name,
                                   doctor_id=body.doctor_id)
    await record_for(db, caller, action="staff.invited", subject_type="invite", subject_id=invite.id,
                     member_id=member.id, detail={"invite_id": invite.id, "role": body.role.value})
    return invite


async def invalidate_staff_invites_to(db: AsyncSession, member_id: uuid.UUID, phone: str) -> None:
    """A newer staff invite to the same person replaces the older one (one live link per person)."""
    await db.execute(update(Invite).where(
        Invite.member_id == member_id, Invite.purpose == InvitePurpose.STAFF_JOIN, Invite.used_at.is_(None),
        Invite.revoked_at.is_(None), Invite.destination_digest.in_(contacts.phone_digests(phone)))
        .values(revoked_at=func.now()))


# =========================================================================== completing a link


def _validate(adapter: TypeAdapter, body: Any):
    try:
        return adapter.validate_python(body)
    except ValidationError as exc:
        raise RequestValidationError([{**e, "loc": ("body", *e["loc"])} for e in exc.errors()]) from None


_JOIN = TypeAdapter(JoinSubmission)
_ACCEPT = TypeAdapter(StaffAccept)


async def complete(db: AsyncSession, raw: str, body: Any) -> tuple[Invite, Member]:
    invite = await consume(db, raw)
    member = await members.get_member(db, invite.member_id, for_update=True)
    if member.verification_status == VerificationStatus.REJECTED:
        raise _not_found()
    if invite.purpose == InvitePurpose.MEMBER_JOIN:
        await _complete_join(db, invite, member, _validate(_JOIN, body))
    else:
        _validate(_ACCEPT, body)
        await _complete_staff(db, invite, member)
    return invite, member


async def _complete_join(db: AsyncSession, invite: Invite, member: Member, submission) -> None:
    if submission.kind != member.kind.value:
        raise ApiError(422, "KIND_MISMATCH", "This link is for a different kind of member", "kind")
    profile = submission.model_dump(exclude={"kind", "doctors", "admin"}, exclude_unset=True)
    await members.update_profile(db, LINK, member.id, ProfileUpdate.model_validate(profile))
    for doctor in getattr(submission, "doctors", None) or []:
        await members.add_doctor(db, LINK, member.id, doctor)
    admin = getattr(submission, "admin", None)
    if admin is not None:
        members.refuse_identifier(admin.full_name, "admin.full_name")
        user, _ = await people.ensure_user(db, LINK, full_name=admin.full_name, phone=admin.phone, email=admin.email)
        # Active only if THIS link proved the admin's phone (it was sent there); otherwise the membership
        # waits for that person's own phone-OTP sign-in (review round 1, S-C1(c)).
        proven = invite.channel.is_phone and crypto.decrypt(invite.destination_encrypted) == admin.phone
        await people.add_membership(db, LINK, user, member, _ADMIN_ROLE[member.kind], active=proven)
    # ★ The ONLY place a channel is confirmed: the member completed its own link.
    member.channel_confirmed_at = _now()
    await db.flush()
    await record_for(db, LINK, action="member.joined", subject_type="member", subject_id=member.id,
                     member_id=member.id, detail={"invite_id": invite.id, "channel": invite.channel.value})


async def inviter_still_valid(db: AsyncSession, invite: Invite) -> bool:
    """A staff invite is only as good as the credential that issued it (security review finding 7)."""
    if invite.invited_by_membership_id is not None:
        row = (await db.execute(select(Membership.role, Membership.revoked_at, Membership.member_id, User.is_active)
                                .join(User, User.id == Membership.user_id)
                                .where(Membership.id == invite.invited_by_membership_id))).one_or_none()
        return (row is not None and row.revoked_at is None and row.member_id == invite.member_id
                and row.role in ADMIN_ROLES and row.is_active)
    if invite.invited_by_key_id is not None:
        key = await db.get(ApiKey, invite.invited_by_key_id)
        return key is not None and key.is_active and key.member_id == invite.member_id
    return False


async def _complete_staff(db: AsyncSession, invite: Invite, member: Member) -> None:
    if not await inviter_still_valid(db, invite):
        raise _not_found()
    phone = crypto.decrypt(invite.destination_encrypted)
    user, _ = await people.ensure_user(db, LINK, full_name=invite.invitee_name, phone=phone)
    await people.add_membership(db, LINK, user, member, invite.role, active=True)  # the link proved this phone
    if invite.doctor_id is not None:
        doctor = (await db.execute(select(Doctor).where(Doctor.id == invite.doctor_id).with_for_update())).scalar_one()
        if doctor.user_id not in (None, user.id):
            raise ApiError(409, "DOCTOR_HAS_LOGIN", "This doctor already has a login", None)
        doctor.user_id = user.id
    await db.flush()
    await record_for(db, LINK, action="invite.accepted", subject_type="invite", subject_id=invite.id,
                     member_id=member.id, detail={"invite_id": invite.id})


# =========================================================================== withdrawing staff invites


async def pending_staff_invites(db: AsyncSession, member_id: uuid.UUID) -> list[Invite]:
    return list((await db.execute(select(Invite).where(
        Invite.member_id == member_id, Invite.purpose == InvitePurpose.STAFF_JOIN, Invite.used_at.is_(None),
        Invite.revoked_at.is_(None), Invite.expires_at > func.now()).order_by(Invite.created_at))).scalars())


async def revoke_staff_invite(db: AsyncSession, caller: Any, member_id: uuid.UUID, invite_id: uuid.UUID) -> Invite:
    invite = (await db.execute(select(Invite).where(
        Invite.id == invite_id, Invite.member_id == member_id, Invite.purpose == InvitePurpose.STAFF_JOIN)
        .with_for_update())).scalar_one_or_none()
    if invite is None:  # another member's invite looks exactly like a missing one
        raise ApiError(404, "INVITE_NOT_FOUND", "No staff invite with this id", "invite_id")
    if invite.used_at is None and invite.revoked_at is None:
        invite.revoked_at = _now()
        await db.flush()
        await record_for(db, caller, action="staff_invite.revoked", subject_type="invite", subject_id=invite.id,
                         member_id=member_id, detail={"invite_id": invite.id})
    return invite


async def withdraw_invites_issued_by(db: AsyncSession, *, membership_id: uuid.UUID | None = None,
                                     key_id: uuid.UUID | None = None) -> None:
    """When a membership or key is revoked, its unused staff invites die with it."""
    column = Invite.invited_by_membership_id if membership_id is not None else Invite.invited_by_key_id
    await db.execute(update(Invite).where(
        column == (membership_id if membership_id is not None else key_id),
        Invite.purpose == InvitePurpose.STAFF_JOIN, Invite.used_at.is_(None), Invite.revoked_at.is_(None))
        .values(revoked_at=func.now()))
