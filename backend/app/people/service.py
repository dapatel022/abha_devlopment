"""People, memberships, phone-OTP sign-in and sessions.

★ OTP RULES (design §7.4; plan 02 global constraints): 6 digits, stored only as
  HMAC(PII_HMAC_KEY, "otp:<challenge id>:<code>"), 5 minutes, 5 attempts, single use.
  ★ A WRONG CODE MUST COST AN ATTEMPT EVEN THOUGH THE REQUEST FAILS. The request transaction rolls
    back on any error, which would quietly undo the attempt counter and allow unlimited guessing —
    so the attempt is COMMITTED before the 401 is raised.
  ★ Single use: the attempt UPDATE locks the challenge row, so two concurrent verifies serialise;
    the second sees ``consumed_at`` set and fails.
★ NO ENUMERATION (security review finding 4): the REQUEST does identical work for every number —
  normalise, lock, count, insert one challenge, enqueue one ``otp.requested`` event keyed only on the
  challenge id. It never looks the number up. The WORKER (``issue_code``) decides whether a code is
  generated and sent. Rate limits count per protected destination digest for known and unknown
  numbers alike (ruling P-09). Never trusts a forwarded header.
★ Sessions: ``ons_`` + 32 random bytes, only SHA-256 stored, fixed 12 hours (ruling P-07).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import Actor, record_for
from app.config import get_settings
from app.errors import ApiError
from app.members.models import Channel, Member, VerificationStatus
from app.messaging.models import MessageTemplate
from app.messaging.service import queue_message
from app.outbox.service import enqueue
from app.people.models import ROLES_BY_KIND, Membership, OtpChallenge, User, UserRole, UserSession
from app.security import contacts, crypto

SESSION_PREFIX = "ons_"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def hash_session_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def otp_code_hash(challenge_id: uuid.UUID, code: str) -> str:
    key = get_settings().PII_HMAC_KEY.encode("utf-8")
    return hmac.new(key, f"otp:{challenge_id}:{code}".encode(), hashlib.sha256).hexdigest()


# =========================================================================== people


async def find_user_by_phone(db: AsyncSession, phone: str) -> User | None:
    return (await db.execute(select(User).where(User.phone_digest.in_(contacts.phone_digests(phone)))))\
        .scalar_one_or_none()


async def find_user_by_email(db: AsyncSession, email: str) -> User | None:
    return (await db.execute(select(User).where(User.email_digest.in_(contacts.email_digests(email)))))\
        .scalar_one_or_none()


async def ensure_user(db: AsyncSession, actor: Any, *, full_name: str, phone: str,
                      email: str | None = None) -> tuple[User, bool]:
    """Find the person by phone (one person, many memberships) or create them. ``phone`` and
    ``email`` may be typed by a person; they are normalised here. Returns ``(user, created)``."""
    phone = contacts.normalise_phone(phone)
    existing = await find_user_by_phone(db, phone)
    if existing is not None:
        return existing, False
    p = contacts.protect_phone(phone)
    hmac_fp, enc_fp = contacts.current_fingerprints()
    user = User(full_name=full_name, phone_digest=p.digest, phone_encrypted=p.encrypted, phone_mask=p.mask,
                hmac_key_fp=hmac_fp, enc_key_fp=enc_fp)
    if email:
        e = contacts.protect_email(contacts.normalise_email(email))
        user.email_digest, user.email_encrypted, user.email_mask = e.digest, e.encrypted, e.mask
    db.add(user)
    await db.flush()
    await record_for(db, actor, action="user.created", subject_type="user", subject_id=user.id,
                     detail={"user_id": user.id})
    return user, True


async def add_membership(db: AsyncSession, actor: Any, user: User, member: Member | None,
                         role: UserRole | str) -> Membership:
    """Give a person a role in a member (or the network OPERATOR role, with no member). Idempotent."""
    role = UserRole(role)
    if (role == UserRole.OPERATOR) != (member is None):
        raise ApiError(422, "ROLE_NOT_FOR_KIND", "OPERATOR is the only role without a member", "role")
    if member is not None and role not in ROLES_BY_KIND[member.kind]:
        raise ApiError(422, "ROLE_NOT_FOR_KIND", "This role does not exist for this kind of member", "role")
    existing = (await db.execute(select(Membership).where(
        Membership.user_id == user.id, Membership.role == role, Membership.revoked_at.is_(None),
        Membership.member_id.is_(None) if member is None else Membership.member_id == member.id,
    ))).scalar_one_or_none()
    if existing is not None:
        return existing
    membership = Membership(user_id=user.id, member_id=member.id if member else None, role=role)
    db.add(membership)
    await db.flush()
    await record_for(db, actor, action="membership.created", subject_type="membership", subject_id=membership.id,
                     member_id=membership.member_id,
                     detail={"membership_id": membership.id, "user_id": user.id, "role": role.value})
    return membership


@dataclass(frozen=True)
class MembershipView:
    id: uuid.UUID
    member_id: uuid.UUID | None
    member_kind: str | None
    legal_name: str | None
    role: UserRole
    verification_status: VerificationStatus | None
    suspended: bool


async def active_memberships(db: AsyncSession, user_id: uuid.UUID, *,
                             include_rejected: bool = False) -> list[MembershipView]:
    """The person's usable memberships: not revoked, and (unless asked) not in a REJECTED member.
    The session door asks for rejected ones too, so it can answer MEMBER_REJECTED explicitly."""
    rows = (await db.execute(
        select(Membership.id, Membership.member_id, Membership.role, Member.kind, Member.legal_name,
               Member.verification_status, Member.suspended_at)
        .outerjoin(Member, Member.id == Membership.member_id)
        .where(Membership.user_id == user_id, Membership.revoked_at.is_(None))
        .order_by(Membership.created_at, Membership.id)
    )).all()
    return [MembershipView(r.id, r.member_id, r.kind.value if r.kind else None, r.legal_name, r.role,
                           r.verification_status, r.suspended_at is not None)
            for r in rows if include_rejected or r.verification_status != VerificationStatus.REJECTED]


async def member_memberships(db: AsyncSession, member_id: uuid.UUID) -> list[tuple[Membership, User]]:
    return list((await db.execute(
        select(Membership, User).join(User, User.id == Membership.user_id)
        .where(Membership.member_id == member_id, Membership.revoked_at.is_(None))
        .order_by(Membership.created_at, Membership.id))).all())


async def revoke_membership(db: AsyncSession, caller: Any, member_id: uuid.UUID,
                            membership_id: uuid.UUID) -> Membership:
    membership = (await db.execute(select(Membership).where(
        Membership.id == membership_id, Membership.member_id == member_id).with_for_update())).scalar_one_or_none()
    if membership is None:  # another member's membership looks exactly like a missing one
        raise ApiError(404, "MEMBERSHIP_NOT_FOUND", "No membership with this id in this member", "membership_id")
    if membership.id == caller.membership_id:
        raise ApiError(409, "CANNOT_REVOKE_SELF", "You cannot remove your own membership", "membership_id")
    if membership.revoked_at is None:
        membership.revoked_at = _now()
        await db.flush()
        from app.joining.service import withdraw_invites_issued_by
        await withdraw_invites_issued_by(db, membership_id=membership.id)
        await record_for(db, caller, action="membership.revoked", subject_type="membership",
                         subject_id=membership.id, member_id=member_id,
                         detail={"membership_id": membership.id, "role": membership.role.value})
    return membership


# =========================================================================== OTP sign-in


async def request_otp(db: AsyncSession, *, phone: str | None = None,
                      email: str | None = None) -> tuple[uuid.UUID, int]:
    """Returns ``(challenge_id, expires_in_seconds)``. The same work for every destination."""
    settings = get_settings()
    if phone is not None:
        destination, channel = contacts.normalise_phone(phone), Channel.SMS
        digests, protected = contacts.phone_digests(destination), contacts.protect_phone(destination)
    else:
        destination, channel = contacts.normalise_email(email), Channel.EMAIL
        digests, protected = contacts.email_digests(destination), contacts.protect_email(destination)
    # Serialise requests for one destination so the limit below cannot be raced past.
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:d))"), {"d": protected.digest})
    now = _now()
    recent = (await db.execute(select(
        func.count().filter(OtpChallenge.created_at > now - timedelta(minutes=15)),
        func.count().filter(OtpChallenge.created_at > now - timedelta(days=1)),
    ).where(OtpChallenge.destination_digest.in_(digests)))).one()
    if recent[0] >= settings.OTP_MAX_PER_DESTINATION_15MIN or recent[1] >= settings.OTP_MAX_PER_DESTINATION_DAY:
        raise ApiError(429, "TOO_MANY_OTP_REQUESTS", "Too many sign-in codes requested. Try again later.", None)
    hmac_fp, enc_fp = contacts.current_fingerprints()
    challenge = OtpChallenge(destination_digest=protected.digest, destination_encrypted=protected.encrypted,
                             hmac_key_fp=hmac_fp, enc_key_fp=enc_fp, channel=channel,
                             expires_at=now + timedelta(seconds=settings.OTP_TTL_SECONDS))
    db.add(challenge)
    await db.flush()
    await enqueue(db, event_type="otp.requested", payload={"challenge_id": challenge.id})
    return challenge.id, settings.OTP_TTL_SECONDS


async def issue_code(db: AsyncSession, challenge_id: uuid.UUID) -> None:
    """Outbox handler body (``otp.requested``). Only for a person with an account and a usable
    membership: generate the code, store its HMAC, queue the message. Idempotent on redelivery."""
    challenge = (await db.execute(select(OtpChallenge).where(OtpChallenge.id == challenge_id)
                                  .with_for_update())).scalar_one_or_none()
    if (challenge is None or challenge.code_hash is not None or challenge.consumed_at is not None
            or challenge.expires_at <= _now()):
        return
    destination = crypto.decrypt(challenge.destination_encrypted)
    user = await (find_user_by_phone(db, destination) if challenge.channel == Channel.SMS
                  else find_user_by_email(db, destination))
    if user is None or not user.is_active or not await active_memberships(db, user.id):
        return
    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge.user_id = user.id
    challenge.code_hash = otp_code_hash(challenge.id, code)
    minutes = get_settings().OTP_TTL_SECONDS // 60
    await queue_message(db, template=MessageTemplate.OTP, channel=challenge.channel, destination=destination,
                        body=f"Your sign-in code is {code}. It expires in {minutes} minutes. "
                             "Never share it with anyone.")


def _otp_invalid() -> ApiError:
    return ApiError(401, "OTP_INVALID", "The code is wrong, expired or already used", "code")


async def verify_otp(db: AsyncSession, challenge_id: uuid.UUID, code: str) -> tuple[User, UserSession, str]:
    """Returns ``(user, session, raw session token)``; raises 401 ``OTP_INVALID`` identically for every
    failure. The attempt is committed BEFORE any 401 (see module docstring)."""
    settings = get_settings()
    row = (await db.execute(
        update(OtpChallenge)
        .where(OtpChallenge.id == challenge_id, OtpChallenge.consumed_at.is_(None),
               OtpChallenge.expires_at > func.now(), OtpChallenge.attempts < settings.OTP_MAX_ATTEMPTS)
        .values(attempts=OtpChallenge.attempts + 1)
        .returning(OtpChallenge.user_id, OtpChallenge.code_hash, OtpChallenge.channel)
    )).one_or_none()
    matches = (row is not None and row.code_hash is not None
               and hmac.compare_digest(row.code_hash, otp_code_hash(challenge_id, code)))
    if not matches:
        await db.commit()  # ★ the attempt must survive the failed request
        raise _otp_invalid()
    await db.execute(update(OtpChallenge).where(OtpChallenge.id == challenge_id).values(consumed_at=func.now()))
    user = await db.get(User, row.user_id)
    if user is None or not user.is_active or not await active_memberships(db, user.id):
        await db.commit()
        raise _otp_invalid()
    raw = SESSION_PREFIX + secrets.token_urlsafe(32)
    session = UserSession(user_id=user.id, token_hash=hash_session_token(raw),
                          expires_at=_now() + timedelta(hours=settings.SESSION_TTL_HOURS))
    db.add(session)
    user.last_sign_in_at = _now()
    if row.channel == Channel.SMS and user.phone_confirmed_at is None:
        user.phone_confirmed_at = _now()
    await db.flush()
    await record_for(db, Actor("DASHBOARD_USER", str(user.id)), action="user.signed_in", subject_type="user",
                     subject_id=user.id, detail={"session_id": session.id, "channel": row.channel.value})
    return user, session, raw


async def find_session(db: AsyncSession, raw: str) -> tuple[UserSession, User] | None:
    if not raw.startswith(SESSION_PREFIX):
        return None
    row = (await db.execute(
        select(UserSession, User).join(User, User.id == UserSession.user_id)
        .where(UserSession.token_hash == hash_session_token(raw), UserSession.revoked_at.is_(None),
               UserSession.expires_at > func.now(), User.is_active.is_(True))
    )).first()
    return (row[0], row[1]) if row else None


async def sign_out(db: AsyncSession, session: UserSession) -> None:
    if session.revoked_at is None:
        session.revoked_at = _now()
        await db.flush()
        await record_for(db, Actor("DASHBOARD_USER", str(session.user_id)), action="user.signed_out",
                         subject_type="user", subject_id=session.user_id, detail={"session_id": session.id})
