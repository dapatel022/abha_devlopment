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
from app.auth.models import ApiKey, KeyRole
from app.config import get_settings
from app.errors import ApiError
from app.joining.models import Invite, InvitePurpose
from app.joining.schemas import (
    ContactChangeCreate,
    ContactConfirm,
    JoinSubmission,
    MemberInviteCreate,
    StaffAccept,
    StaffInviteCreate,
)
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
                    expires_at=now + (timedelta(hours=settings.KEY_CLAIM_TTL_HOURS)
                                      if purpose == InvitePurpose.API_KEY_CLAIM
                                      else timedelta(days=settings.INVITE_TTL_DAYS)))
    db.add(invite)
    await db.flush()
    base = settings.PUBLIC_WEB_BASE_URL.rstrip("/")
    # Web review round 2 (API2-12, SEC-2): the token rides in the URL FRAGMENT, which a browser never sends — no proxy
    # or server log sees it in a request line. The web page reads it and posts it in a body (B10).
    link = f"{base}/claim-key#{raw}" if purpose == InvitePurpose.API_KEY_CLAIM else f"{base}/join#{raw}"
    days = settings.INVITE_TTL_DAYS
    # ★ Security review finding 5 + follow-up: a message carries a member's name ONLY when an operator has
    #   APPROVED that member (i.e. checked the legal name) and the name passes ``message_name``'s allow-list;
    #   otherwise the fixed template with no member text. Never any text typed by the caller of this request
    #   (public sign-up, invitee names typed by an admin). Refusal never fails the send.
    name = message_name(member)
    if purpose == InvitePurpose.API_KEY_CLAIM:
        template = MessageTemplate.KEY_CLAIM
        body = (f"A key for the health order network API is ready for your organisation. Open {link} to collect "
                f"it; it is shown only once. The link works once and expires in {settings.KEY_CLAIM_TTL_HOURS} "
                "hours.")
    elif purpose == InvitePurpose.CONTACT_CHANGE:
        template = MessageTemplate.CONTACT_CHANGE
        body = (f"Please confirm this contact for an organisation on the health order network: open {link}. "
                f"If you did not expect this, ignore it. The link works once and expires in {days} days.")
    elif purpose == InvitePurpose.MEMBER_JOIN:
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


LINK_PURPOSES = (InvitePurpose.MEMBER_JOIN, InvitePurpose.STAFF_JOIN, InvitePurpose.CONTACT_CHANGE)
CLAIM_PURPOSES = (InvitePurpose.API_KEY_CLAIM,)


def _live(raw: str, purposes):
    return (Invite.token_hash == hash_token(raw), Invite.used_at.is_(None), Invite.revoked_at.is_(None),
            Invite.expires_at > func.now(), Invite.purpose.in_(purposes))


async def peek(db: AsyncSession, raw: str, purposes=LINK_PURPOSES) -> tuple[Invite, Member]:
    """Look at a link WITHOUT using it up (opening the page must not burn the only credential)."""
    if not _token_shape_ok(raw):
        raise _not_found()
    row = (await db.execute(
        select(Invite, Member).join(Member, Member.id == Invite.member_id)
        .where(*_live(raw, purposes), Member.verification_status != VerificationStatus.REJECTED)
    )).first()
    if row is None:
        raise _not_found()
    return row[0], row[1]


async def consume(db: AsyncSession, raw: str, purposes=LINK_PURPOSES) -> tuple[Invite, Member]:
    """Use the link up — ONE atomic statement, so it is single-use under concurrency.

    ★ LOCK ORDER: the MEMBER row first, then its invite (review round 1, D-I3). ``reissue`` takes the
      same order; the old order (invite, then member) deadlocked against it and answered 500."""
    if not _token_shape_ok(raw):
        raise _not_found()
    member_id = (await db.execute(select(Invite.member_id).where(*_live(raw, purposes)))).scalar_one_or_none()
    if member_id is None:
        raise _not_found()
    member = await members.get_member(db, member_id, for_update=True)
    invite = (await db.execute(
        update(Invite).where(*_live(raw, purposes), Invite.member_id == member_id)
        .values(used_at=func.now()).returning(Invite).execution_options(synchronize_session=False)
    )).scalar_one_or_none()
    if invite is None:
        raise _not_found()
    return invite, member


#: Links that go to the MEMBER'S contact (staff invites go to each person's own phone).
CONTACT_LINK_PURPOSES = (InvitePurpose.MEMBER_JOIN, InvitePurpose.API_KEY_CLAIM, InvitePurpose.CONTACT_CHANGE)


async def cancel_contact_links(db: AsyncSession, member_id: uuid.UUID) -> None:
    """The contact moved or was revoked: every unused link sent to it dies (review round 2, R2-C1)."""
    await db.execute(update(Invite).where(Invite.member_id == member_id, Invite.purpose.in_(CONTACT_LINK_PURPOSES),
                                          Invite.used_at.is_(None), Invite.revoked_at.is_(None))
                     .values(revoked_at=func.now()))


async def invalidate_outstanding(db: AsyncSession, member_id: uuid.UUID, purpose: InvitePurpose) -> None:
    await db.execute(update(Invite).where(Invite.member_id == member_id, Invite.purpose == purpose,
                                          Invite.used_at.is_(None), Invite.revoked_at.is_(None))
                     .values(revoked_at=func.now()))


# =========================================================================== new members


async def create_invited_member(db: AsyncSession, actor: Any, body: MemberInviteCreate, *,
                                nominated_by: uuid.UUID | None = None) -> tuple[Member, Invite]:
    members.refuse_identifier(body.legal_name, "legal_name")
    member = Member(kind=body.kind, legal_name=body.legal_name, verification_status=VerificationStatus.PENDING,
                    nominated_by_member_id=nominated_by)
    _set_contact(member, body.channel, body.destination)
    db.add(member)
    await db.flush()
    invite, _ = await issue_invite(db, actor, purpose=InvitePurpose.MEMBER_JOIN, member=member,
                                   channel=body.channel, destination=body.destination, nominated_by=nominated_by)
    await enqueue(db, event_type="member.created", payload={"member_id": member.id, "kind": member.kind.value},
                  member_id=member.id)
    return member, invite


async def _member_daily_cap(db: AsyncSession, member_id: uuid.UUID) -> None:
    """Staff invites + nominations one member may send per 24 hours (review round 1)."""
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"invites:{member_id}"})
    sent = (await db.execute(select(func.count()).select_from(Invite).where(
        Invite.created_at > _now() - timedelta(days=1),
        ((Invite.purpose == InvitePurpose.STAFF_JOIN) & (Invite.member_id == member_id))
        | (Invite.nominated_by_member_id == member_id)))).scalar_one()
    if sent >= get_settings().MEMBER_INVITES_PER_DAY:
        raise ApiError(429, "TOO_MANY_INVITES", "This member has sent too many invites today", None)


async def invite_member(db: AsyncSession, caller: Any, body: MemberInviteCreate, *,
                        nominated_by: uuid.UUID | None = None) -> tuple[Member, Invite]:
    if nominated_by is not None:
        await _member_daily_cap(db, nominated_by)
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
    if member.contact_channel is None:
        raise ApiError(409, "NO_CONTACT", "This member has no contact to send a link to", "member_id")
    if member.channel_confirmed_at is not None and not await join_unfinished(db, member):
        raise ApiError(409, "CHANNEL_ALREADY_CONFIRMED", "This member already completed its link", "member_id")
    await invalidate_outstanding(db, member.id, InvitePurpose.MEMBER_JOIN)
    invite, _ = await issue_invite(db, caller, purpose=InvitePurpose.MEMBER_JOIN, member=member,
                                   channel=member.contact_channel, destination=_current_destination(member))
    await record_for(db, caller, action="invite.reissued", subject_type="member", subject_id=member.id,
                     member_id=member.id, detail={"invite_id": invite.id, "channel": invite.channel.value})
    return invite


async def join_unfinished(db: AsyncSession, member: Member) -> bool:
    """A confirmed contact (e.g. after a contact change) does not mean the join was completed: the profile may
    be incomplete or nobody may be able to sign in for a clinic or lab (review round 2, R2-I4)."""
    from app.members.profile import missing_fields
    if member.kind in _ADMIN_ROLE:
        # ★ Any admin (active, or still being asked) means the join is DONE, even if details are missing now: that
        #   admin fills gaps through the profile and doctor routes. A fresh join link would let a second person
        #   become admin (rulings R2-I4, R3-5).
        admins = (await db.execute(select(func.count()).select_from(Membership).where(
            Membership.member_id == member.id, Membership.role == _ADMIN_ROLE[member.kind],
            Membership.revoked_at.is_(None)))).scalar_one()
        return admins == 0
    return bool(missing_fields(member, await members.active_doctor_count(db, member.id)))


# =========================================================================== staff


async def invite_staff(db: AsyncSession, caller: Any, member_id: uuid.UUID, body: StaffInviteCreate) -> Invite:
    member = await members.get_member(db, member_id)
    await _member_daily_cap(db, member.id)
    if body.role not in ROLES_BY_KIND[member.kind]:
        raise ApiError(422, "ROLE_NOT_FOR_KIND", "This role does not exist for this kind of member", "role")
    members.refuse_identifier(body.full_name, "full_name")
    if body.role == UserRole.DOCTOR:
        if body.doctor_id is None:
            raise ApiError(422, "DOCTOR_REQUIRED", "A DOCTOR login belongs to one doctor record", "doctor_id")
        doctor = await members.get_doctor(db, member.id, body.doctor_id)
        if doctor.user_id is not None:
            raise ApiError(409, "DOCTOR_HAS_LOGIN", "This doctor already has a login", "doctor_id")
        if doctor.first_login_linked_at is not None and not await _is_previous_login(db, doctor, phone=body.phone):
            raise _relink_needs_operator()
    elif body.doctor_id is not None:
        raise ApiError(422, "DOCTOR_NOT_EXPECTED", "Only a DOCTOR invite names a doctor", "doctor_id")
    await invalidate_staff_invites_to(db, member.id, body.phone)
    invite, _ = await issue_invite(db, caller, purpose=InvitePurpose.STAFF_JOIN, member=member, channel=Channel.SMS,
                                   destination=body.phone, role=body.role, invitee_name=body.full_name,
                                   doctor_id=body.doctor_id)
    await record_for(db, caller, action="staff.invited", subject_type="invite", subject_id=invite.id,
                     member_id=member.id, detail={"invite_id": invite.id, "role": body.role.value})
    return invite


def _relink_needs_operator() -> ApiError:
    return ApiError(409, "DOCTOR_RELINK_NEEDS_OPERATOR",
                    "This doctor had a login before. The clinic can send the invite only to the same phone as that "
                    "login; to link another phone, ask the network operator", "phone")


async def _is_previous_login(db: AsyncSession, doctor: Doctor, *, phone: str | None = None,
                             user_id: uuid.UUID | None = None) -> bool:
    """Plan 02 follow-up (R3-3 as amended): is this phone / person the doctor record's previous login? A record
    unlinked before ``previous_user_id`` existed has no answer, so the answer is no (the operator decides)."""
    if doctor.previous_user_id is None:
        return False
    if user_id is not None:
        return user_id == doctor.previous_user_id
    previous = await db.get(User, doctor.previous_user_id)
    return previous is not None and previous.phone_digest in contacts.phone_digests(phone)


async def operator_doctor_login_invite(db: AsyncSession, caller: Any, member_id: uuid.UUID, doctor_id: uuid.UUID,
                                       full_name: str, phone: str) -> Invite:
    """The operator sends a DOCTOR login invite to a phone of the operator's choosing (after checking who the
    doctor is, outside the system). The only way to link a doctor record that had a login to a DIFFERENT person:
    a clinic admin cannot do it alone (plan 02 follow-up)."""
    member = await members.get_member(db, member_id)
    doctor = await members.get_doctor(db, member.id, doctor_id)
    if doctor.user_id is not None:
        raise ApiError(409, "DOCTOR_HAS_LOGIN", "This doctor already has a login; unlink it first", "doctor_id")
    members.refuse_identifier(full_name, "full_name")
    await invalidate_staff_invites_to(db, member.id, phone)
    invite, _ = await issue_invite(db, caller, purpose=InvitePurpose.STAFF_JOIN, member=member, channel=Channel.SMS,
                                   destination=phone, role=UserRole.DOCTOR, invitee_name=full_name,
                                   doctor_id=doctor.id)
    await record_for(db, caller, action="staff.invited", subject_type="invite", subject_id=invite.id,
                     member_id=member.id, detail={"invite_id": invite.id, "role": UserRole.DOCTOR.value})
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
_CONFIRM = TypeAdapter(ContactConfirm)


async def complete(db: AsyncSession, raw: str, body: Any) -> tuple[Invite, Member]:
    invite, member = await consume(db, raw)
    if member.verification_status == VerificationStatus.REJECTED:
        raise _not_found()
    if invite.purpose == InvitePurpose.MEMBER_JOIN:
        await _complete_join(db, invite, member, _validate(_JOIN, body))
    elif invite.purpose == InvitePurpose.CONTACT_CHANGE:
        _validate(_CONFIRM, body)
        await _complete_contact_change(db, invite, member)
    else:
        _validate(_ACCEPT, body)
        await _complete_staff(db, invite, member)
    return invite, member


def _set_contact(member: Member, channel: Channel, destination: str) -> None:
    """The member's ONE contact (ruling P-04), protected under the current keys."""
    protected = contacts.protect(destination, _channel_kind(channel))
    member.contact_channel = channel
    member.contact_phone_digest = member.contact_phone_encrypted = member.contact_phone_mask = None
    member.contact_email_digest = member.contact_email_encrypted = member.contact_email_mask = None
    if channel.is_phone:
        member.contact_phone_digest, member.contact_phone_encrypted = protected.digest, protected.encrypted
        member.contact_phone_mask = protected.mask
    else:
        member.contact_email_digest, member.contact_email_encrypted = protected.digest, protected.encrypted
        member.contact_email_mask = protected.mask
    member.hmac_key_fp, member.enc_key_fp = contacts.current_fingerprints()


async def _complete_contact_change(db: AsyncSession, invite: Invite, member: Member) -> None:
    old_channel, old_destination = member.contact_channel, _current_destination(member)
    _set_contact(member, invite.channel, crypto.decrypt(invite.destination_encrypted))
    # ★ The ONLY other place a channel is confirmed: the NEW destination completed its own link.
    member.channel_confirmed_at = _now()
    member.contact_changed_at = member.channel_confirmed_at  # starts the key cooling-off (R3-2)
    if old_destination is not None:
        hours = get_settings().KEY_CLAIM_COOLDOWN_AFTER_CONTACT_CHANGE_HOURS
        await queue_message(db, template=MessageTemplate.CONTACT_CHANGE, channel=old_channel,
                            destination=old_destination,
                            body="The contact for your organisation on the health order network was changed. "
                                 f"No new API key can be issued for {hours} hours. If this was not you, call the "
                                 "network operator now.")
    await cancel_contact_links(db, member.id)  # every link to the old contact dies (R2-C1)
    await db.flush()
    await record_for(db, LINK, action="member.contact_changed", subject_type="member", subject_id=member.id,
                     member_id=member.id, detail={"invite_id": invite.id, "channel": invite.channel.value})
    if member.verification_status == VerificationStatus.APPROVED:
        # Who the network reaches changed: new business waits for the operator's re-check (R2-I1).
        await members.require_reverification(db, LINK, member, ["contact"])


async def _complete_join(db: AsyncSession, invite: Invite, member: Member, submission) -> None:
    if submission.kind != member.kind.value:
        raise ApiError(422, "KIND_MISMATCH", "This link is for a different kind of member", "kind")
    profile = submission.model_dump(exclude={"kind", "doctors", "admin"}, exclude_unset=True)
    await members.update_profile(db, LINK, member.id, ProfileUpdate.model_validate(profile))
    doctors = []
    for doctor in getattr(submission, "doctors", None) or []:
        # Completing a link again (after a channel revocation) must not fail on doctors already added
        # (review round 1, V-I4): an existing registration is reused, not duplicated.
        existing = (await db.execute(select(Doctor).where(
            Doctor.member_id == member.id, Doctor.council == doctor.council,
            Doctor.registration_number == doctor.registration_number))).scalar_one_or_none()
        doctors.append(existing or await members.add_doctor(db, LINK, member.id, doctor))
    admin = getattr(submission, "admin", None)
    if admin is not None:
        members.refuse_identifier(admin.full_name, "admin.full_name")
        user, _ = await people.ensure_user(db, LINK, full_name=admin.full_name, phone=admin.phone, email=admin.email)
        # Active only if THIS link proved the admin's phone (it was sent there); otherwise the membership
        # waits for that person to sign in by phone and ACCEPT it (review round 1, S-C1(c)).
        proven = invite.channel.is_phone and crypto.decrypt(invite.destination_encrypted) == admin.phone
        membership = await people.add_membership(db, LINK, user, member, _ADMIN_ROLE[member.kind], active=proven)
        if admin.doctor_index is not None:  # the solo doctor-admin (review round 1, V-I6)
            doctor = doctors[admin.doctor_index]
            if doctor.user_id not in (None, user.id):
                raise ApiError(409, "DOCTOR_HAS_LOGIN", "This doctor is already linked to someone else",
                               "admin.doctor_index")
            if membership.activated_at is not None:
                await members.link_login(db, LINK, doctor, user.id, via="JOIN", self_link=True)
            else:
                # Not proven: linked only if and when the person ACCEPTS (review round 2, R2-I3).
                membership.pending_doctor_id = doctor.id
    # ★ The ONLY place a channel is confirmed: the member completed its own link.
    member.channel_confirmed_at = _now()
    await db.flush()
    await record_for(db, LINK, action="member.joined", subject_type="member", subject_id=member.id,
                     member_id=member.id, detail={"invite_id": invite.id, "channel": invite.channel.value})


async def _inviter(db: AsyncSession, invite: Invite) -> str | None:
    """Who issued a staff invite, if that credential is still valid: "MEMBER" (an active admin membership or an
    active key of this member), "OPERATOR" (an active operator key or operator membership), or None."""
    if invite.invited_by_membership_id is not None:
        row = (await db.execute(select(Membership.role, Membership.revoked_at, Membership.member_id, User.is_active)
                                .join(User, User.id == Membership.user_id)
                                .where(Membership.id == invite.invited_by_membership_id))).one_or_none()
        if row is None or row.revoked_at is not None or not row.is_active:
            return None
        if row.role == UserRole.OPERATOR:
            return "OPERATOR"
        return "MEMBER" if row.member_id == invite.member_id and row.role in ADMIN_ROLES else None
    if invite.invited_by_key_id is not None:
        key = await db.get(ApiKey, invite.invited_by_key_id)
        if key is None or not key.is_active:
            return None
        if key.role == KeyRole.OPERATOR:
            return "OPERATOR"
        return "MEMBER" if key.member_id == invite.member_id else None
    return None


async def inviter_still_valid(db: AsyncSession, invite: Invite) -> bool:
    """A staff invite is only as good as the credential that issued it (security review finding 7)."""
    return await _inviter(db, invite) is not None


async def _complete_staff(db: AsyncSession, invite: Invite, member: Member) -> None:
    inviter = await _inviter(db, invite)
    if inviter is None:
        raise _not_found()
    phone = crypto.decrypt(invite.destination_encrypted)
    user, _ = await people.ensure_user(db, LINK, full_name=invite.invitee_name, phone=phone)
    await people.add_membership(db, LINK, user, member, invite.role, active=True)  # the link proved this phone
    if invite.doctor_id is not None:
        doctor = (await db.execute(select(Doctor).where(Doctor.id == invite.doctor_id).with_for_update())).scalar_one()
        relink = doctor.first_login_linked_at is not None and doctor.user_id is None
        same_person = await _is_previous_login(db, doctor, user_id=user.id)
        # ★ R3-3 as amended (plan 02 follow-up): a record that HAD a login goes back only to that same person when
        #   the clinic invited; anyone else needs the operator's invite. Checked here, under the row lock, as well
        #   as when the invite was issued (the record's history may have changed since). Raising rolls back the
        #   whole acceptance: the link stays unused, no membership is created.
        if relink and not same_person and inviter != "OPERATOR":
            raise _relink_needs_operator()
        via = "OPERATOR" if inviter == "OPERATOR" else "STAFF_INVITE"
        previous_user_id = doctor.previous_user_id
        await members.link_login(db, LINK, doctor, user.id, via=via, self_link=False)
        if relink:
            await record_for(db, LINK, action="doctor.login_relinked", subject_type="doctor", subject_id=doctor.id,
                             member_id=member.id,
                             detail={"doctor_id": doctor.id, "via": via, "same_person": same_person})
            if not same_person and previous_user_id is not None:
                previous = await db.get(User, previous_user_id)
                if previous is not None:
                    await queue_message(
                        db, template=MessageTemplate.DOCTOR_RELINK, channel=Channel.SMS,
                        destination=crypto.decrypt(previous.phone_encrypted),
                        body="A doctor record you used to sign in to on the health order network has been linked "
                             "to another phone by the network operator. If you did not expect this, call the "
                             "network operator now.")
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


# =========================================================================== API-key claim links (V-I3)


def _may_hold_new_key(member: Member) -> bool:
    """The standing a member needs to receive a NEW key (review round 2, R2-C1): approved, contact confirmed,
    not suspended, no re-verification pending."""
    return (member.verification_status == VerificationStatus.APPROVED and member.channel_confirmed_at is not None
            and member.contact_channel is not None and member.suspended_at is None
            and member.reverification_required_at is None and not members.contact_cooldown_active(member))


async def issue_key_claim(db: AsyncSession, caller: Any, member_id: uuid.UUID, key_name: str) -> Invite:
    """The operator authorises a key for a member; the raw key is shown only to whoever opens the one-time
    link sent to the member's CONFIRMED contact — never to the operator (review round 1 V-I3, round 2 R2-I1).
    Not within the cooling-off after a contact change (review round 3, R3-2)."""
    member = await members.get_member(db, member_id, for_update=True)
    members.refuse_identifier(key_name, "name")
    members.refuse_during_contact_cooldown(member)  # R3-2: named separately so the operator knows why
    if not _may_hold_new_key(member):
        raise ApiError(409, "CLAIM_NOT_POSSIBLE", "Key links go only to an approved member with a confirmed "
                       "contact, not suspended and not awaiting re-verification", "member_id")
    await invalidate_outstanding(db, member.id, InvitePurpose.API_KEY_CLAIM)
    invite, _ = await issue_invite(db, caller, purpose=InvitePurpose.API_KEY_CLAIM, member=member,
                                   channel=member.contact_channel, destination=_current_destination(member),
                                   invitee_name=key_name)
    await record_for(db, caller, action="api_key_claim.issued", subject_type="member", subject_id=member.id,
                     member_id=member.id, detail={"invite_id": invite.id, "channel": invite.channel.value})
    return invite


async def claim_key(db: AsyncSession, raw: str):
    invite, member = await consume(db, raw, CLAIM_PURPOSES)
    # The link must still go to the member's CURRENT contact, and the member must still be in good standing.
    if not _may_hold_new_key(member) or crypto.decrypt(invite.destination_encrypted) != _current_destination(member):
        raise _not_found()
    return await members.issue_key(db, LINK, member.id, invite.invitee_name)


# =========================================================================== contact change (V-I4)


async def request_contact_change(db: AsyncSession, caller: Any, member_id: uuid.UUID,
                                 body: ContactChangeCreate) -> Invite:
    """The operator starts it; only the holder of the NEW destination can confirm it (design §7.3). The
    member's contact stays as it is until then. Also gives a contact to members created without one."""
    member = await members.get_member(db, member_id, for_update=True)
    if member.verification_status == VerificationStatus.REJECTED:
        raise ApiError(409, "MEMBER_NOT_ACTIVE", "This member was not approved", "member_id")
    await invalidate_outstanding(db, member.id, InvitePurpose.CONTACT_CHANGE)
    old_destination = _current_destination(member)
    invite, _ = await issue_invite(db, caller, purpose=InvitePurpose.CONTACT_CHANGE, member=member,
                                   channel=body.channel, destination=body.destination)
    if old_destination is not None:
        # The OLD contact is told, with fixed wording and no link (review round 2, R2-I1).
        await queue_message(db, template=MessageTemplate.CONTACT_CHANGE, channel=member.contact_channel,
                            destination=old_destination,
                            body="The contact for your organisation on the health order network is being changed. "
                                 "If you did not ask for this, contact the network operator straight away.")
    await record_for(db, caller, action="member.contact_change_requested", subject_type="member",
                     subject_id=member.id, member_id=member.id,
                     detail={"invite_id": invite.id, "channel": body.channel.value,
                             "old_contact_notified": old_destination is not None})
    return invite


def _current_destination(member: Member) -> str | None:
    if member.contact_channel is None:
        return None
    encrypted = member.contact_phone_encrypted if member.contact_channel.is_phone else member.contact_email_encrypted
    return crypto.decrypt(encrypted) if encrypted else None
