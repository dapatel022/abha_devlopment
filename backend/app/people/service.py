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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import Actor, record_for
from app.config import get_settings
from app.errors import ApiError
from app.members.models import Channel, Member, VerificationStatus
from app.messaging.models import MessageTemplate
from app.messaging.service import queue_message
from app.outbox.service import enqueue
from app.people.models import ROLES_BY_KIND, Membership, OtpChallenge, OtpPurpose, User, UserRole, UserSession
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
    """Only a CONFIRMED email identifies a person (review round 1, S-C1): an email typed into a join
    form by anyone proves nothing about who holds it."""
    return (await db.execute(select(User).where(User.email_digest.in_(contacts.email_digests(email)),
                                                User.email_confirmed_at.is_not(None)))).scalar_one_or_none()


async def ensure_user(db: AsyncSession, actor: Any, *, full_name: str, phone: str,
                      email: str | None = None) -> tuple[User, bool]:
    """Find the person by phone (one person, many memberships) or create them. ``phone`` and
    ``email`` may be typed by a person; they are normalised here. Returns ``(user, created)``.

    ★ An existing person is returned UNCHANGED: no email is ever attached to or overwritten on them
      (S-C1(d)). A new person's email is stored UNCONFIRMED; it cannot sign in until confirmed."""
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
                         role: UserRole | str, *, active: bool) -> Membership:
    """Give a person a role in a member (or the network OPERATOR role, with no member). Idempotent.

    ``active=False`` when the creating step did not PROVE the person's phone (a join form naming an
    admin phone other than the link's destination; the operator CLI): the membership awaits that
    person's explicit acceptance after a phone-OTP sign-in (S-C1(c) and its follow-up)."""
    role = UserRole(role)
    if (role == UserRole.OPERATOR) != (member is None):
        raise ApiError(422, "ROLE_NOT_FOR_KIND", "OPERATOR is the only role without a member", "role")
    if member is not None and role not in ROLES_BY_KIND[member.kind]:
        raise ApiError(422, "ROLE_NOT_FOR_KIND", "This role does not exist for this kind of member", "role")
    existing = (await db.execute(select(Membership).where(
        Membership.user_id == user.id, Membership.role == role, Membership.revoked_at.is_(None),
        Membership.member_id.is_(None) if member is None else Membership.member_id == member.id,
    ).with_for_update())).scalar_one_or_none()
    if existing is not None:
        if active and existing.activated_at is None:
            existing.activated_at = _now()
            await db.flush()
        return existing
    membership = Membership(user_id=user.id, member_id=member.id if member else None, role=role,
                            activated_at=_now() if active else None)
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
    reverification_required: bool = False


async def active_memberships(db: AsyncSession, user_id: uuid.UUID, *, include_rejected: bool = False,
                             include_pending: bool = False) -> list[MembershipView]:
    """The person's usable memberships: not revoked, ACTIVATED (unless asked), and (unless asked) not in a
    REJECTED member. The session door asks for rejected ones too, so it can answer MEMBER_REJECTED."""
    query = (select(Membership.id, Membership.member_id, Membership.role, Member.kind, Member.legal_name,
                    Member.verification_status, Member.suspended_at, Member.reverification_required_at)
             .outerjoin(Member, Member.id == Membership.member_id)
             .where(Membership.user_id == user_id, Membership.revoked_at.is_(None))
             .order_by(Membership.created_at, Membership.id))
    if not include_pending:
        query = query.where(Membership.activated_at.is_not(None))
    rows = (await db.execute(query)).all()
    return [MembershipView(r.id, r.member_id, r.kind.value if r.kind else None, r.legal_name, r.role,
                           r.verification_status, r.suspended_at is not None,
                           r.reverification_required_at is not None)
            for r in rows if include_rejected or r.verification_status != VerificationStatus.REJECTED]


async def member_memberships(db: AsyncSession, member_id: uuid.UUID) -> list[tuple[Membership, User]]:
    return list((await db.execute(
        select(Membership, User).join(User, User.id == Membership.user_id)
        .where(Membership.member_id == member_id, Membership.revoked_at.is_(None))
        .order_by(Membership.created_at, Membership.id))).all())


async def revoke_membership(db: AsyncSession, caller: Any, member_id: uuid.UUID,
                            membership_id: uuid.UUID) -> Membership:
    from app.members.models import Doctor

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
        # A person who no longer belongs to this clinic is no longer any of its doctors' login (V-I5).
        still_member = (await db.execute(select(func.count()).select_from(Membership).where(
            Membership.user_id == membership.user_id, Membership.member_id == member_id,
            Membership.revoked_at.is_(None), Membership.activated_at.is_not(None)))).scalar_one()
        if not still_member:
            from app.members.service import clear_login
            linked = (await db.execute(select(Doctor).where(Doctor.member_id == member_id,
                                                            Doctor.user_id == membership.user_id)
                                       .with_for_update())).scalars()
            for doctor in list(linked):  # audited like every other unlink (review round 3)
                await clear_login(db, caller, doctor, via="MEMBERSHIP_REVOKED")
        await record_for(db, caller, action="membership.revoked", subject_type="membership",
                         subject_id=membership.id, member_id=member_id,
                         detail={"membership_id": membership.id, "role": membership.role.value})
    return membership


# =========================================================================== OTP sign-in


#: Plan 06 (Task A11): purposes whose code text another module words — purpose → (async wording(db, challenge) →
#: (code → text) or None to send nothing, template). Registered by that module (app.abdm.discovery for ABDM_LINK), so
#: app.people never imports it; an unregistered purpose sends nothing.
CODE_WORDINGS: dict = {}


def _allowance(purpose: OtpPurpose) -> tuple[tuple[OtpPurpose, ...], int, int]:
    """Which purposes share one per-destination allowance, and its limits (plan 04A round 1, I5): staff sign-in and
    email confirmation; a patient opening their own order link; a lab asking for a code at the counter. A lab can never
    use up the codes a patient needs, nor a person's sign-in codes."""
    s = get_settings()
    if purpose == OtpPurpose.ORDER_ACCESS:
        return (OtpPurpose.ORDER_ACCESS,), s.PATIENT_OTP_MAX_PER_DESTINATION_15MIN, s.PATIENT_OTP_MAX_PER_DESTINATION_DAY
    if purpose == OtpPurpose.ABDM_LINK:       # plan 06: ORDER_ACCESS's limits, as its own group
        return (OtpPurpose.ABDM_LINK,), s.PATIENT_OTP_MAX_PER_DESTINATION_15MIN, s.PATIENT_OTP_MAX_PER_DESTINATION_DAY
    if purpose == OtpPurpose.ORDER_CODE_AT_LAB:
        return ((OtpPurpose.ORDER_CODE_AT_LAB,), s.CODE_AT_LAB_OTP_MAX_PER_DESTINATION_15MIN,
                s.CODE_AT_LAB_OTP_MAX_PER_DESTINATION_DAY)
    return (OtpPurpose.SIGN_IN, OtpPurpose.EMAIL_CONFIRM), s.OTP_MAX_PER_DESTINATION_15MIN, s.OTP_MAX_PER_DESTINATION_DAY


async def _new_challenge(db: AsyncSession, *, destination: str, channel: Channel, purpose: OtpPurpose,
                         user_id: uuid.UUID | None = None, order_id: uuid.UUID | None = None,
                         patient_link_id: uuid.UUID | None = None,
                         requested_by_member_id: uuid.UUID | None = None) -> tuple[uuid.UUID, int]:
    """Limit, record and hand to the worker. The same work for every destination. The per-destination, per-purpose
    limits are ABSOLUTE (security review, plan 04A round 2): nothing a caller does — a fresh order code included — resets
    a phone's 15-minute or daily ceiling. A fresh code gets its own allowance only in the per-code counter
    (``order_code_attempts.otp_sent``, keyed by the code's digest)."""
    settings = get_settings()
    phone = channel == Channel.SMS
    digests = contacts.phone_digests(destination) if phone else contacts.email_digests(destination)
    protected = contacts.protect_phone(destination) if phone else contacts.protect_email(destination)
    # Serialise requests for one destination so the limit below cannot be raced past.
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:d))"), {"d": protected.digest})
    now = _now()
    group, per_15min, per_day = _allowance(purpose)
    recent = (await db.execute(select(
        func.count().filter(OtpChallenge.created_at > now - timedelta(minutes=15)),
        func.count().filter(OtpChallenge.created_at > now - timedelta(days=1)),
    ).where(OtpChallenge.destination_digest.in_(digests), OtpChallenge.purpose.in_(group)))).one()
    if recent[0] >= per_15min or recent[1] >= per_day:
        raise ApiError(429, "TOO_MANY_OTP_REQUESTS", "Too many codes requested. Try again later.", None)
    hmac_fp, enc_fp = contacts.current_fingerprints()
    challenge = OtpChallenge(destination_digest=protected.digest, destination_encrypted=protected.encrypted,
                             hmac_key_fp=hmac_fp, enc_key_fp=enc_fp, channel=channel, purpose=purpose,
                             user_id=user_id, expires_at=now + timedelta(seconds=settings.OTP_TTL_SECONDS),
                             order_id=order_id, patient_link_id=patient_link_id,
                             requested_by_member_id=requested_by_member_id)
    db.add(challenge)
    await db.flush()
    await enqueue(db, event_type="otp.requested", payload={"challenge_id": challenge.id})
    return challenge.id, settings.OTP_TTL_SECONDS


async def request_otp(db: AsyncSession, *, phone: str | None = None,
                      email: str | None = None) -> tuple[uuid.UUID, int]:
    """Returns ``(challenge_id, expires_in_seconds)``. The same work for every destination."""
    if phone is not None:
        return await _new_challenge(db, destination=contacts.normalise_phone(phone), channel=Channel.SMS,
                                    purpose=OtpPurpose.SIGN_IN)
    return await _new_challenge(db, destination=contacts.normalise_email(email), channel=Channel.EMAIL,
                                purpose=OtpPurpose.SIGN_IN)


async def _sign_in_user(db: AsyncSession, challenge: OtpChallenge, destination: str) -> User | None:
    if challenge.channel == Channel.SMS:
        user = await find_user_by_phone(db, destination)
        # A phone OTP may ACTIVATE memberships awaiting acceptance, so those count here.
        usable = user is not None and user.is_active and bool(await active_memberships(db, user.id,
                                                                                       include_pending=True))
    else:
        user = await find_user_by_email(db, destination)  # confirmed emails only
        usable = user is not None and user.is_active and bool(await active_memberships(db, user.id))
    return user if usable else None


async def _confirming_user(db: AsyncSession, challenge: OtpChallenge, destination: str) -> User | None:
    user = await db.get(User, challenge.user_id) if challenge.user_id else None
    if user is None or not user.is_active or user.email_digest not in contacts.email_digests(destination):
        return None  # the person changed the email again since asking
    return user


async def issue_code(db: AsyncSession, challenge_id: uuid.UUID) -> None:
    """Outbox handler body (``otp.requested``). Only for a person who may use this code: generate it,
    store its HMAC, queue the message. Idempotent on redelivery. The 5 minutes start NOW."""
    challenge = (await db.execute(select(OtpChallenge).where(OtpChallenge.id == challenge_id)
                                  .with_for_update())).scalar_one_or_none()
    if (challenge is None or challenge.code_hash is not None or challenge.consumed_at is not None
            or challenge.expires_at <= _now()):
        return
    destination = crypto.decrypt(challenge.destination_encrypted)
    if challenge.purpose == OtpPurpose.ABDM_LINK:
        registered = CODE_WORDINGS.get(challenge.purpose)
        wording = await registered[0](db, challenge) if registered else None
        if wording is None:
            return
        code = f"{secrets.randbelow(1_000_000):06d}"
        challenge.code_hash = otp_code_hash(challenge.id, code)
        challenge.expires_at = _now() + timedelta(seconds=get_settings().OTP_TTL_SECONDS)
        await queue_message(db, template=registered[1], channel=challenge.channel, destination=destination,
                            body=wording(code))
        return
    if challenge.purpose in (OtpPurpose.ORDER_ACCESS, OtpPurpose.ORDER_CODE_AT_LAB):
        # Plan 04A: a patient's code for ONE order; the order module decides whether it may be issued.
        from app.orders.patients import order_code_text
        wording = await order_code_text(db, challenge)
        if wording is None:
            return
        code = f"{secrets.randbelow(1_000_000):06d}"
        challenge.code_hash = otp_code_hash(challenge.id, code)
        challenge.expires_at = _now() + timedelta(seconds=get_settings().OTP_TTL_SECONDS)
        await queue_message(db, template=MessageTemplate.OTP, channel=challenge.channel, destination=destination,
                            body=wording(code))
        return
    if challenge.purpose == OtpPurpose.EMAIL_CONFIRM:
        user = await _confirming_user(db, challenge, destination)
        wording = "Your email confirmation code is"
    else:
        user = await _sign_in_user(db, challenge, destination)
        wording = "Your sign-in code is"
    if user is None:
        return
    settings = get_settings()
    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge.user_id = user.id
    challenge.code_hash = otp_code_hash(challenge.id, code)
    challenge.expires_at = _now() + timedelta(seconds=settings.OTP_TTL_SECONDS)
    minutes = settings.OTP_TTL_SECONDS // 60
    await queue_message(db, template=MessageTemplate.OTP, channel=challenge.channel, destination=destination,
                        body=f"{wording} {code}. It expires in {minutes} minutes. Never share it with anyone.")


def _otp_invalid() -> ApiError:
    return ApiError(401, "OTP_INVALID", "The code is wrong, expired or already used", "code")


async def _use_code(db: AsyncSession, challenge_id: uuid.UUID, code: str, purpose: OtpPurpose,
                    user_id: uuid.UUID | None = None, bound: tuple = ()):
    """Count the attempt, check the code, consume it. The attempt is COMMITTED before any 401.
    ``bound``: extra conditions tying the challenge to what it was issued for (plan 04A: the link, the lab)."""
    settings = get_settings()
    conditions = [OtpChallenge.id == challenge_id, OtpChallenge.consumed_at.is_(None),
                  OtpChallenge.expires_at > func.now(), OtpChallenge.attempts < settings.OTP_MAX_ATTEMPTS,
                  OtpChallenge.purpose == purpose, *bound]
    if user_id is not None:
        conditions.append(OtpChallenge.user_id == user_id)
    row = (await db.execute(
        update(OtpChallenge).where(*conditions).values(attempts=OtpChallenge.attempts + 1)
        .returning(OtpChallenge.user_id, OtpChallenge.code_hash, OtpChallenge.channel,
                   OtpChallenge.destination_digest, OtpChallenge.order_id)
    )).one_or_none()
    matches = (row is not None and row.code_hash is not None
               and hmac.compare_digest(row.code_hash, otp_code_hash(challenge_id, code)))
    if not matches:
        await db.commit()  # ★ the attempt must survive the failed request
        raise _otp_invalid()
    await db.execute(update(OtpChallenge).where(OtpChallenge.id == challenge_id).values(consumed_at=func.now()))
    return row


async def verify_otp(db: AsyncSession, challenge_id: uuid.UUID, code: str) -> tuple[User, UserSession, str]:
    """Returns ``(user, session, raw session token)``; raises 401 ``OTP_INVALID`` identically for every
    failure."""
    settings = get_settings()
    row = await _use_code(db, challenge_id, code, OtpPurpose.SIGN_IN)
    user = await db.get(User, row.user_id)
    # A PHONE sign-in may proceed with only memberships awaiting acceptance, so the person can see and
    # accept or decline them. It does NOT accept them: that needs an explicit act (review round 1 follow-up).
    usable = user is not None and user.is_active and bool(await active_memberships(
        db, user.id, include_pending=row.channel == Channel.SMS))
    if not usable:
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


# =========================================================================== accepting memberships


async def pending_memberships(db: AsyncSession, user_id: uuid.UUID) -> list[MembershipView]:
    active_ids = {m.id for m in await active_memberships(db, user_id)}
    return [m for m in await active_memberships(db, user_id, include_pending=True) if m.id not in active_ids]


async def decide_pending_membership(db: AsyncSession, user: User, membership_id: uuid.UUID,
                                    accept: bool) -> Membership:
    """The signed-in person accepts or declines a membership someone else created for their phone number.
    Scoped to that person AND that membership: nobody else can accept it for them."""
    membership = (await db.execute(select(Membership).where(
        Membership.id == membership_id, Membership.user_id == user.id, Membership.activated_at.is_(None),
        Membership.revoked_at.is_(None)).with_for_update())).scalar_one_or_none()
    if membership is None or not user.is_active:
        raise ApiError(404, "MEMBERSHIP_NOT_FOUND", "No membership awaiting your acceptance with this id",
                       "membership_id")
    held_doctor, membership.pending_doctor_id = membership.pending_doctor_id, None
    person = Actor("DASHBOARD_USER", str(user.id))
    if accept:
        membership.activated_at = _now()
        if held_doctor is not None:  # "I am this doctor" from the join form, now that the person agreed (R2-I3)
            await _link_held_doctor(db, person, held_doctor, user.id)
    else:
        membership.revoked_at = _now()
    await db.flush()
    await record_for(db, person,
                     action="membership.accepted" if accept else "membership.declined",
                     subject_type="membership", subject_id=membership.id, member_id=membership.member_id,
                     detail={"membership_id": membership.id})
    return membership


async def _link_held_doctor(db: AsyncSession, person: Actor, doctor_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Accepting never fails because of the held doctor (review round 3): if the link is no longer possible
    (linked to someone, deactivated, had a login before, the person already is another doctor here) the
    membership is still activated, the link is skipped, and why is audited."""
    from app.errors import ApiError
    from app.members.models import Doctor
    from app.members.service import link_login
    doctor = (await db.execute(select(Doctor).where(Doctor.id == doctor_id).with_for_update())).scalar_one()
    member_id = doctor.member_id
    reason = None
    if not doctor.is_active:
        reason = "DOCTOR_INACTIVE"
    else:
        try:
            await link_login(db, person, doctor, user_id, via="ACCEPT", self_link=True)
        except ApiError as refused:
            reason = refused.code
    if reason is not None:
        await record_for(db, person, action="doctor.login_link_skipped", subject_type="doctor", subject_id=doctor_id,
                         member_id=member_id, detail={"doctor_id": doctor_id, "reason": reason})


# =========================================================================== confirming an email


async def request_email_confirmation(db: AsyncSession, user: User, email: str) -> tuple[uuid.UUID, int]:
    """A signed-in person sets an email; it stays UNCONFIRMED (cannot sign in) until they enter the
    code sent to it. Replacing a confirmed email unconfirms the new one until its code is entered."""
    email = contacts.normalise_email(email)
    e = contacts.protect_email(email)
    hmac_fp, enc_fp = contacts.current_fingerprints()
    if user.hmac_key_fp != hmac_fp or user.enc_key_fp != enc_fp:  # keep one key pair per row (rotation)
        phone = crypto.decrypt(user.phone_encrypted)
        user.phone_digest = contacts.protect_phone(phone).digest
        user.phone_encrypted = crypto.encrypt(phone)
        user.hmac_key_fp, user.enc_key_fp = hmac_fp, enc_fp
    user.email_digest, user.email_encrypted, user.email_mask = e.digest, e.encrypted, e.mask
    user.email_confirmed_at = None
    await db.flush()
    return await _new_challenge(db, destination=email, channel=Channel.EMAIL, purpose=OtpPurpose.EMAIL_CONFIRM,
                                user_id=user.id)


async def confirm_email(db: AsyncSession, user: User, challenge_id: uuid.UUID, code: str) -> User:
    row = await _use_code(db, challenge_id, code, OtpPurpose.EMAIL_CONFIRM, user_id=user.id)
    if user.email_digest != row.destination_digest:
        await db.commit()
        raise _otp_invalid()  # the email was changed again after this code was sent
    taken = (await db.execute(select(func.count()).select_from(User).where(
        User.email_digest == user.email_digest, User.email_confirmed_at.is_not(None),
        User.id != user.id))).scalar_one()
    if taken:
        await db.commit()
        raise ApiError(409, "EMAIL_IN_USE", "This email is already confirmed by another person", "email")
    user.email_confirmed_at = _now()
    try:
        async with db.begin_nested():
            await db.flush()
    except IntegrityError:
        raise ApiError(409, "EMAIL_IN_USE", "This email is already confirmed by another person", "email") from None
    await record_for(db, Actor("DASHBOARD_USER", str(user.id)), action="user.email_confirmed", subject_type="user",
                     subject_id=user.id, detail={"user_id": user.id})
    return user


def session_live_clause():
    """Plan WEB B4 (W-4): THE rule for a live dashboard session — not signed out, not past its 12-hour expiry, and not
    idle for ``SESSION_IDLE_MINUTES`` — all on the DATABASE clock (DONT-DO #30). Used by every check of a session (sign-
    in checks and the download re-check, DONT-DO #100); never written out again elsewhere."""
    from sqlalchemy import and_

    from app.config import get_settings
    return and_(UserSession.revoked_at.is_(None), UserSession.expires_at > func.now(),
                UserSession.last_seen_at > func.now() - func.make_interval(
                    0, 0, 0, 0, 0, get_settings().SESSION_IDLE_MINUTES))


async def find_session(db: AsyncSession, raw: str) -> tuple[UserSession, User] | None:
    if not raw.startswith(SESSION_PREFIX):
        return None
    row = (await db.execute(
        select(UserSession, User).join(User, User.id == UserSession.user_id)
        .where(UserSession.token_hash == hash_session_token(raw), session_live_clause(), User.is_active.is_(True))
    )).first()
    return (row[0], row[1]) if row else None


async def sign_out(db: AsyncSession, session: UserSession) -> None:
    if session.revoked_at is None:
        session.revoked_at = _now()
        await db.flush()
        await record_for(db, Actor("DASHBOARD_USER", str(session.user_id)), action="user.signed_out",
                         subject_type="user", subject_id=session.user_id, detail={"session_id": session.id})
