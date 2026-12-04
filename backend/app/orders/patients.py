"""The patient's door (design §7.4–7.5): a link sent to the order's phone, an OTP to that phone, and a short session
for that ONE order.

★ A LINK OPENS ONE ORDER. The token (``onp_`` + 256 random bits) is stored only as its SHA-256; it names one order.
  Opening it shows nothing about the order until an OTP sent to the ORDER'S phone is entered; the OTP buys a
  ``patient_sessions`` token for that order only. Another order on the same phone needs its own link and OTP (families
  share phones: a phone is a contact, not an identity).
★ Ruling O-1: "signed" = an unguessable server-side token, not a self-contained signed URL, so a link can be revoked
  (the newest link of an order revokes the older ones) and expires with the order's choice window.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.orders.models import LinkPurpose, Order, PatientLink

LINK_PREFIX = "onp_"
SESSION_PREFIX = "onps_"
_LINK_LENGTH = len(LINK_PREFIX) + 43     # token_urlsafe(32)
_SESSION_LENGTH = len(SESSION_PREFIX) + 43


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def issue_link(db: AsyncSession, order: Order, purpose: LinkPurpose = LinkPurpose.CHOICE, *,
                     by_clinic: bool = False, by_patient: bool = False, self_via: str | None = None) -> str:
    """A new link for the order (older ones are revoked, whatever their purpose: one live link per order — ruling
    R4B-10). Returns the URL for the message; the raw token exists only in the message body (captured, encrypted,
    redacted later — ruling M-2). ``by_patient`` (plan WEB B1a, W-3): the patient asked for it (``self_link``) —
    never together with ``by_clinic`` (the database refuses both). THE ONLY writer of ``patient_links`` rows (a test
    greps for any other)."""
    if by_clinic and by_patient:
        raise ValueError("a link is asked for by the clinic or by the patient, never both")
    if (self_via is not None) != by_patient:
        raise ValueError("a patient's own link names its door (RENEW or FIND); no other link does (AA-8)")
    settings = get_settings()
    await db.execute(update(PatientLink).where(PatientLink.order_id == order.id, PatientLink.revoked_at.is_(None))
                     .values(revoked_at=func.now()))
    raw = LINK_PREFIX + secrets.token_urlsafe(32)
    hours = settings.RESULT_LINK_TTL_HOURS if purpose == LinkPurpose.RESULT else settings.PATIENT_LINK_TTL_HOURS
    # Plan WEB B1a: stamped by the DATABASE clock — every limit on links compares created_at with now() (DONT-DO #30).
    db.add(PatientLink(order_id=order.id, token_hash=hash_token(raw), purpose=purpose, requested_by_clinic=by_clinic,
                       requested_by_patient=by_patient, self_via=self_via,
                       # AA-8: the order's lab when the patient asked (the operator counts FIND per lab).
                       self_lab_member_id=order.lab_member_id if by_patient else None, created_at=func.now(),
                       expires_at=datetime.now(timezone.utc) + timedelta(hours=hours)))
    await db.flush()
    # The token rides in the URL FRAGMENT: browsers never send it to a server, so no proxy or access log sees it
    # (round 1); the web page posts it to /api/v1/patient-links/* in the body.
    return f"{settings.PUBLIC_WEB_BASE_URL}/o#{raw}"


# =========================================================================== link → OTP → session

import uuid  # noqa: E402
from collections.abc import Callable  # noqa: E402
from dataclasses import dataclass  # noqa: E402

from sqlalchemy import select  # noqa: E402

from app.errors import ApiError  # noqa: E402
from app.members.models import Channel, Member  # noqa: E402
from app.orders.models import PatientSession  # noqa: E402
from app.orders.states import OrderStatus  # noqa: E402


def _link_not_found() -> ApiError:
    # Unknown, expired, revoked and malformed links get exactly the same answer.
    return ApiError(404, "LINK_NOT_FOUND", "This link is not valid. It may have expired or been replaced by a newer "
                                           "message.", None)


def _session_invalid() -> ApiError:
    return ApiError(401, "PATIENT_SESSION_INVALID", "Open your link again and enter the code sent to your phone",
                    "X-Patient-Token")


#: Orders a CHOICE link no longer opens (round 1): nothing left to choose.
CLOSED = (OrderStatus.CANCELLED, OrderStatus.EXPIRED, OrderStatus.COMPLETED, OrderStatus.CLOSED_NOT_PERFORMED)
#: Plan 04B: a RESULT link opens an order with results — round 3 (spec m-N5): also one whose reports were all
#: withdrawn (IN_TESTING; a RESULT link exists only once results were issued) or that closed with nothing performed.
RESULT_STATES = (OrderStatus.REPORT_READY, OrderStatus.COMPLETED, OrderStatus.IN_TESTING,
                 OrderStatus.CLOSED_NOT_PERFORMED)


def link_opens():
    """The one rule for "does this link still open its order" (links, sessions, OTP texts): by PURPOSE (R4B-10)."""
    from sqlalchemy import and_, or_
    return or_(and_(PatientLink.purpose == LinkPurpose.CHOICE, Order.status.not_in(CLOSED)),
               and_(PatientLink.purpose == LinkPurpose.RESULT, Order.status.in_(RESULT_STATES)))


def link_opens_now(link: PatientLink, order: Order) -> bool:
    if link.purpose == LinkPurpose.RESULT:
        return order.status in RESULT_STATES
    return order.status not in CLOSED


async def live_link(db: AsyncSession, raw: str) -> tuple[PatientLink, Order]:
    if not (raw.startswith(LINK_PREFIX) and len(raw) == _LINK_LENGTH):
        raise _link_not_found()
    row = (await db.execute(
        select(PatientLink, Order).join(Order, Order.id == PatientLink.order_id)
        .where(PatientLink.token_hash == hash_token(raw), PatientLink.revoked_at.is_(None),
               PatientLink.expires_at > func.now(), link_opens()))).first()
    if row is None:
        # Review round 3 (J-1): a link that is still valid in itself (not revoked, not expired) for an order that was
        # CANCELLED says so plainly — the holder's page shows the order as cancelled (the family app's cancel at its
        # text budget sends no "cancelled" text). No detail of the order; unknown, expired and revoked links keep the
        # one uniform answer.
        cancelled = (await db.execute(
            select(PatientLink.id).join(Order, Order.id == PatientLink.order_id)
            .where(PatientLink.token_hash == hash_token(raw), PatientLink.revoked_at.is_(None),
                   PatientLink.expires_at > func.now(), Order.status == OrderStatus.CANCELLED))).first()
        if cancelled is not None:
            raise ApiError(410, "ORDER_CANCELLED", "This lab order was cancelled. Nothing more will happen with it.",
                           None)
        raise _link_not_found()
    return row[0], row[1]


async def request_access_code(db: AsyncSession, raw: str) -> tuple[uuid.UUID, int]:
    """An OTP to the ORDER'S phone (the same limits per number as sign-in: plan 02)."""
    from app.people.models import OtpPurpose
    from app.people.service import _new_challenge
    from app.security import crypto
    link, order = await live_link(db, raw)
    link.last_opened_at = datetime.now(timezone.utc)
    return await _new_challenge(db, destination=crypto.decrypt(order.phone_encrypted), channel=Channel.SMS,
                                purpose=OtpPurpose.ORDER_ACCESS, order_id=order.id, patient_link_id=link.id)


async def verify_access_code(db: AsyncSession, raw: str, challenge_id: uuid.UUID, code: str) -> tuple[str, datetime,
                                                                                                    Order]:
    """A correct code on THIS link's challenge → a session for THIS order only."""
    from app.people.models import OtpChallenge, OtpPurpose
    from app.people.service import _use_code
    link, order = await live_link(db, raw)
    await _use_code(db, challenge_id, code, OtpPurpose.ORDER_ACCESS,
                    bound=(OtpChallenge.patient_link_id == link.id, OtpChallenge.order_id == order.id))
    token = SESSION_PREFIX + secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(minutes=get_settings().PATIENT_SESSION_MINUTES)
    db.add(PatientSession(link_id=link.id, order_id=order.id, challenge_id=challenge_id, token_hash=hash_token(token),
                          expires_at=expires))
    await db.flush()
    return token, expires, order


@dataclass(frozen=True)
class PatientCaller:
    session_id: uuid.UUID
    link_id: uuid.UUID
    order_id: uuid.UUID
    #: Plan 04B: what the link was sent for. Result routes need a RESULT session.
    purpose: LinkPurpose = LinkPurpose.CHOICE


async def patient_caller(db: AsyncSession, raw: str | None) -> PatientCaller:
    if not raw or not (raw.startswith(SESSION_PREFIX) and len(raw) == _SESSION_LENGTH):
        raise _session_invalid()
    # Round 1: the session lives only while its link does (a newer message replaces the link) and the order is open.
    row = (await db.execute(
        select(PatientSession, PatientLink.purpose).join(PatientLink, PatientLink.id == PatientSession.link_id)
        .join(Order, Order.id == PatientSession.order_id)
        .where(PatientSession.token_hash == hash_token(raw), PatientSession.revoked_at.is_(None),
               PatientSession.expires_at > func.now(), PatientLink.revoked_at.is_(None),
               PatientLink.expires_at > func.now(), link_opens()))).first()
    if row is None:
        raise _session_invalid()
    session, purpose = row
    return PatientCaller(session.id, session.link_id, session.order_id, purpose)


async def order_code_text(db: AsyncSession, challenge) -> Callable[[str], str] | None:
    """For ``people.service.issue_code``: may this order code be issued, and with which words? None → no code."""
    from app.messaging import templates
    from app.people.models import OtpPurpose
    from app.security import contacts, crypto
    order = await db.get(Order, challenge.order_id)
    if order is None or challenge.destination_digest not in contacts.phone_digests(
            crypto.decrypt(order.phone_encrypted)):
        return None
    minutes = get_settings().OTP_TTL_SECONDS // 60
    if challenge.purpose == OtpPurpose.ORDER_ACCESS:
        link = await db.get(PatientLink, challenge.patient_link_id)
        if (link is None or link.revoked_at is not None or link.expires_at <= datetime.now(timezone.utc)
                or not link_opens_now(link, order)):
            return None
        return lambda code: templates.order_access_otp(code, minutes)
    # ORDER_CODE_AT_LAB: only while the patient is still deciding and the code is live.
    if order.status != OrderStatus.AWAITING_PATIENT_CHOICE or order.code_digest is None:
        return None
    lab = await db.get(Member, challenge.requested_by_member_id)
    lab_text = templates.lab_name(lab.legal_name if lab else None)
    return lambda code: templates.code_at_lab_otp(lab_text, code, minutes)


# =========================================================================== "decide later" codes

#: Crockford base32 without I, L, O, U: read aloud and typed at a lab counter without confusion.
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 8  # 40 bits; a lab may look up at most ORDER_CODE_LOOKUPS_PER_LAB_PER_HOUR codes, found or not


def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def normalise_code(typed: str) -> str | None:
    value = (typed or "").upper().replace("-", "").replace(" ", "")
    value = value.translate(str.maketrans({"O": "0", "I": "1", "L": "1"}))
    if len(value) != CODE_LENGTH or any(ch not in CODE_ALPHABET for ch in value):
        return None
    return value


def code_digest(normalised: str) -> str:
    """KEYED (round 1): a database copy alone cannot test 2^40 codes offline. Writes use the current key."""
    from app.security import crypto
    return crypto.lookup_digest(normalised, purpose="order_code")


def code_digests(normalised: str) -> list[str]:
    """Every digest a live code may be stored under during a PII_HMAC_KEY rotation (current key first)."""
    from app.security import crypto
    return crypto.lookup_digests(normalised, purpose="order_code")


def display_code(normalised: str) -> str:
    return f"{normalised[:4]}-{normalised[4:]}"
