"""Family orders (plan 05): an approved family (PHR) app orders lab tests for its account holder or a family member,
with no doctor (design §4.2, §7.5).

★ SEPARATION RULE 2. Nothing here names a particular app: family behaviour keys on ``app_kind == PHR`` and "no clinic"
  only. The owner's family app gets nothing another approved PHR app cannot.
★ THE APP ATTESTS, THE NETWORK RECORDS (P5-4). The relationship and the consent basis are the app's statements; the
  network checks they are consistent (a minor needs a parent or guardian; SELF means the account holder) and records
  them with the declared person (``X-Actor-Id``). Whether someone is a MINOR is worked out here, on India's date from
  the DATABASE clock — never taken from the app.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import Date, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.errors import ApiError
from app.members.models import Member
from app.orders.schemas import FAMILY_MODES, OrderCreate
from app.orders.states import ConsentBasis, Relationship, Urgency

ADULT_AGE = 18
#: How far in the future a consent time may be (clock differences between the app and the network).
CONSENT_FUTURE_SLACK_MINUTES = 5
#: Review round 1 (security M-1): a consent recorded longer ago than this before the order is refused.
CONSENT_MAX_AGE_DAYS = 30
FALLBACK_APP_NAME = "your health app"
#: Review round 1 (spec M-4): relationships a patient under 18 cannot have to the (adult) account holder.
NOT_FOR_A_MINOR = frozenset({Relationship.PARENT, Relationship.SPOUSE, Relationship.GRANDPARENT})


def _clock() -> ColumnElement:
    """The DATABASE clock the minor rule reads. Review round 1 (G-11): one seam, so a test can freeze the moment on
    both sides of 18:30 UTC (00:00 in India) whatever the hour of the run."""
    return func.now()


async def india_date_at(db: AsyncSession, moment: ColumnElement) -> date:
    """India's calendar date at ``moment`` (a timestamp with time zone), worked out by the database."""
    return (await db.execute(select(func.timezone("Asia/Kolkata", moment).cast(Date)))).scalar_one()


async def india_today(db: AsyncSession) -> date:
    """Today's date in India by the DATABASE clock (DONT-DO #30: never the host's UTC date)."""
    return await india_date_at(db, _clock())


def _eighteenth_birthday(birth: date) -> date:
    try:
        return birth.replace(year=birth.year + ADULT_AGE)
    except ValueError:                       # born on 29 February: adult on 1 March (a minor for longer, not shorter)
        return date(birth.year + ADULT_AGE, 3, 1)


def is_minor(birth_date: date | None, age_years: int | None, *, today_ist: date) -> bool:
    if birth_date is not None:
        return today_ist < _eighteenth_birthday(birth_date)
    if age_years is None:
        raise ValueError("a birth date or an age is required")
    return age_years < ADULT_AGE


def _refuse(code: str, message: str, field: str | None) -> ApiError:
    return ApiError(422, code, message, field)


def check_family_shape(body: OrderCreate, caller: Any) -> None:
    """P5-3, P5-6, P5-9 and the declared person: everything decidable without the database."""
    if body.family is None:
        raise _refuse("FAMILY_REQUIRED", "A family app's order names its account, the relationship and the consent",
                      "family")
    for field, present in (("clinic_id", body.clinic_id is not None), ("doctor_id", body.doctor_id is not None),
                           ("clinical_note", body.clinical_note is not None),
                           ("urgency", body.urgency != Urgency.ROUTINE)):
        if present:
            raise _refuse("NOT_FOR_FAMILY_ORDERS", f"A family order has no {field.replace('_', ' ')}: it is placed "
                          "without a doctor (urgency is always ROUTINE)", field)
    if body.lab_choice.mode not in FAMILY_MODES | {"ASK_PATIENT"}:
        raise _refuse("MODE_NOT_FOR_THIS_SENDER", "A family app uses CHOSEN_IN_APP, ASK_PATIENT or DECIDE_LATER",
                      "lab_choice.mode")
    if body.patient.ref is None:
        raise _refuse("PATIENT_REF_REQUIRED", "Send your own reference for this family member", "patient.ref")
    if caller.key_id is not None and caller.actor_user_id is None:
        raise _refuse("ACTOR_REQUIRED", "Send X-Actor-Id naming the account holder who placed the order", "X-Actor-Id")
    from app.security.identifiers import looks_like_identifier
    if looks_like_identifier(body.family.account_ref, allow_generated=False):
        raise _refuse("PATIENT_REF_LOOKS_LIKE_IDENTIFIER",
                      "Use your own account number, not a phone, ABHA or Aadhaar number", "family.account_ref")


def check_family_consent(body: OrderCreate, *, minor: bool) -> None:
    """P5-4: a minor needs a parent's or guardian's consent and never orders for themselves; SELF means the account
    holder, an adult; a parent's or guardian's consent is for a minor only."""
    family = body.family
    basis, relationship = family.consent.basis, family.relationship
    field = "family.consent.basis"
    if minor:
        if basis == ConsentBasis.SELF or relationship == Relationship.SELF:
            raise _refuse("MINOR_NEEDS_GUARDIAN", "A patient under 18 is ordered for by a parent or guardian "
                          "(consent basis PARENT_OR_GUARDIAN_OF_MINOR)", field)
        if relationship in NOT_FOR_A_MINOR:
            raise _refuse("RELATIONSHIP_NOT_POSSIBLE", f"A patient under 18 cannot be the account holder's "
                          f"{relationship.value.lower()}; check the relationship and the birth date",
                          "family.relationship")
        if basis != ConsentBasis.PARENT_OR_GUARDIAN_OF_MINOR:
            raise _refuse("CONSENT_BASIS_MISMATCH", "A patient under 18 needs consent basis "
                          "PARENT_OR_GUARDIAN_OF_MINOR", field)
        return
    if basis == ConsentBasis.PARENT_OR_GUARDIAN_OF_MINOR:
        raise _refuse("CONSENT_BASIS_MISMATCH", "This patient is 18 or older: a parent's consent does not apply", field)
    if (basis == ConsentBasis.SELF) != (relationship == Relationship.SELF):
        raise _refuse("CONSENT_BASIS_MISMATCH", "Consent basis SELF goes with relationship SELF (the account holder "
                      "ordering for themselves), and only with it", field)


async def check_consent_time(db: AsyncSession, body: OrderCreate) -> None:
    """The consent cannot have been recorded in the future (the database clock + a few minutes), more than
    ``CONSENT_MAX_AGE_DAYS`` before the order, or before the patient was born (review round 1, security M-1)."""
    db_now = (await db.execute(select(func.now()))).scalar_one()
    at = body.family.consent.recorded_at
    field = "family.consent.recorded_at"
    if at > db_now + timedelta(minutes=CONSENT_FUTURE_SLACK_MINUTES):
        raise _refuse("CONSENT_TIME_INVALID", "The consent cannot have been recorded in the future", field)
    if at < db_now - timedelta(days=CONSENT_MAX_AGE_DAYS):
        raise _refuse("CONSENT_TIME_INVALID", f"The consent must have been recorded in the last {CONSENT_MAX_AGE_DAYS} "
                      "days; ask again before ordering", field)
    born = body.patient.birth_date
    if born is not None:
        from zoneinfo import ZoneInfo
        if at.astimezone(ZoneInfo("Asia/Kolkata")).date() < born:     # a conversion of the given time, no clock read
            raise _refuse("CONSENT_TIME_INVALID", "The consent cannot have been recorded before the patient was born",
                          field)


def app_display(app: Member | None) -> str:
    """The app's name as patients read it in a text, or a plain fallback when the name is not safe to text."""
    from app.messaging import templates
    from app.orders.service import refuse_identifiers_in_text
    name = templates._safe(app.legal_name if app is not None else None)
    if name is None:
        return FALLBACK_APP_NAME
    try:
        refuse_identifiers_in_text(name, "name")   # stricter than the name rule: no phone in a text, ever
    except ApiError:
        return FALLBACK_APP_NAME
    return name
