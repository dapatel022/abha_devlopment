"""Who may receive and who may send orders — COMPUTED FRESH EVERY TIME, NEVER STORED AS A FLAG.

★ A lab can receive orders (design §7.3) only when ALL of these hold at that moment (the spec's four, plus
  no re-verification pending — review round 1):
    1. identity approved by the operator, with evidence
    2. contact channel confirmed by the lab itself (it completed its link)
    3. accepting orders (the lab's own on/off switch)
    4. not suspended
    5. no re-verification pending (an identity-bearing detail changed after approval)
    6. at least one priced test: an active offer of a catalogue test that is not retired (plan 03; design §7.2
       lists "tests offered with prices" as required — a lab with none is incomplete and is never listed)
  ``lab_can_receive`` (one member, with reasons) and ``lab_can_receive_clause`` (SQL, for plan 03's
  lab list) are the same checks; a test proves they agree.

★ A sender is sendable (design §7.2) when: the clinic is approved, not suspended and its channel
  confirmed (ruling P-02: critical results must be able to reach it); the doctor is approved, active
  and belongs to that clinic; and — for an APP sender — the app is itself approved, not suspended,
  channel confirmed, and authorised by that clinic. An app with no clinic (family orders, plan 05)
  is checked on its own. An app that is not authorised learns nothing else about the clinic.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import ColumnElement, and_, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.members.models import AppKind, Doctor, Member, MemberKind, VerificationStatus


@dataclass(frozen=True)
class Eligibility:
    ok: bool
    reasons: tuple[str, ...]

    @classmethod
    def of(cls, reasons: list[str]) -> Eligibility:
        return cls(ok=not reasons, reasons=tuple(reasons))


def _standing(member: Member) -> list[str]:
    reasons = []
    if member.verification_status != VerificationStatus.APPROVED:
        reasons.append("NOT_APPROVED")
    if member.channel_confirmed_at is None:
        reasons.append("CHANNEL_NOT_CONFIRMED")
    return reasons


def lab_can_receive(member: Member, *, priced_tests: int) -> Eligibility:
    """``priced_tests``: ``await priced_test_count(db, member.id)`` — required, so no caller can forget it."""
    if member.kind != MemberKind.LAB:
        return Eligibility.of(["NOT_A_LAB"])
    reasons = _standing(member)
    if not member.accepting_orders:
        reasons.append("NOT_ACCEPTING_ORDERS")
    if member.suspended_at is not None:
        reasons.append("SUSPENDED")
    if member.reverification_required_at is not None:
        reasons.append("REVERIFICATION_REQUIRED")
    if priced_tests <= 0:
        reasons.append("NO_PRICED_TESTS")
    return Eligibility.of(reasons)


def _priced_offer_conditions(member_id_column) -> list:
    from app.catalogue.models import CatalogueTest, LabTestOffer
    return [LabTestOffer.lab_member_id == member_id_column, LabTestOffer.withdrawn_at.is_(None),
            CatalogueTest.id == LabTestOffer.test_id, CatalogueTest.retired_at.is_(None)]


async def priced_test_count(db: AsyncSession, member_id: uuid.UUID) -> int:
    from app.catalogue.models import CatalogueTest, LabTestOffer
    return (await db.execute(select(func.count()).select_from(LabTestOffer).join(
        CatalogueTest, CatalogueTest.id == LabTestOffer.test_id).where(*_priced_offer_conditions(member_id)))
    ).scalar_one()


def lab_can_receive_clause() -> ColumnElement[bool]:
    """The same checks as ``lab_can_receive``, as a WHERE clause on ``members``."""
    from app.catalogue.models import CatalogueTest, LabTestOffer
    priced = exists(select(LabTestOffer.id).select_from(LabTestOffer).join(
        CatalogueTest, CatalogueTest.id == LabTestOffer.test_id).where(*_priced_offer_conditions(Member.id)))
    return and_(Member.kind == MemberKind.LAB, Member.verification_status == VerificationStatus.APPROVED,
                Member.channel_confirmed_at.is_not(None), Member.accepting_orders.is_(True),
                Member.suspended_at.is_(None), Member.reverification_required_at.is_(None), priced)


def member_may_send(member: Member) -> Eligibility:
    """Member-level standing of a sender (CLINIC or APP): approved, channel confirmed, not suspended."""
    if member.kind not in (MemberKind.CLINIC, MemberKind.APP):
        return Eligibility.of(["NOT_A_SENDER"])
    reasons = _standing(member)
    if member.suspended_at is not None:
        reasons.append("SUSPENDED")
    if member.reverification_required_at is not None:
        reasons.append("REVERIFICATION_REQUIRED")
    return Eligibility.of(reasons)


async def _doctor_reasons(db: AsyncSession, clinic_id: uuid.UUID, doctor_id: uuid.UUID | None) -> list[str]:
    if doctor_id is None:
        return ["DOCTOR_REQUIRED"]
    doctor = (await db.execute(select(Doctor).where(Doctor.id == doctor_id))).scalar_one_or_none()
    if doctor is None or doctor.member_id != clinic_id:
        return ["DOCTOR_NOT_IN_CLINIC"]
    if not doctor.is_active:
        return ["DOCTOR_INACTIVE"]
    if doctor.verification_status != VerificationStatus.APPROVED:
        return ["DOCTOR_NOT_APPROVED"]
    return []


async def sendability(db: AsyncSession, *, sender: Member, clinic_id: uuid.UUID | None,
                      doctor_id: uuid.UUID | None) -> Eligibility:
    from app.members.authorisations import active_authorisation

    own = member_may_send(sender)
    if sender.kind == MemberKind.CLINIC:
        if clinic_id is not None and clinic_id != sender.id:
            return Eligibility.of(["NOT_YOUR_CLINIC"])
        return Eligibility.of(list(own.reasons) + await _doctor_reasons(db, sender.id, doctor_id))
    if sender.kind != MemberKind.APP:
        return own
    if clinic_id is None:
        # Only a family (PHR) app sends without a clinic (plan 05); an EHR/EMR always names an
        # authorising clinic and its doctor (review round 1, V-I2).
        if sender.app_kind != AppKind.PHR:
            return Eligibility.of([*own.reasons, "CLINIC_REQUIRED"])
        return own
    if await active_authorisation(db, clinic_id, sender.id) is None:
        return Eligibility.of([*own.reasons, "APP_NOT_AUTHORISED"])
    clinic = await db.get(Member, clinic_id)
    return Eligibility.of(list(own.reasons) + list(member_may_send(clinic).reasons)
                          + await _doctor_reasons(db, clinic.id, doctor_id))


async def summary(db: AsyncSession, member: Member) -> dict:
    """The block shown on a member's own and the operator's view. A clinic with no approved, active
    doctor cannot send (review round 1)."""
    if member.kind == MemberKind.LAB:
        receive = lab_can_receive(member, priced_tests=await priced_test_count(db, member.id))
        return {"can_receive_orders": receive.ok, "can_send_orders": None, "reasons": list(receive.reasons)}
    reasons = list(member_may_send(member).reasons)
    if member.kind == MemberKind.CLINIC:
        doctors = (await db.execute(select(func.count()).select_from(Doctor).where(
            Doctor.member_id == member.id, Doctor.is_active.is_(True),
            Doctor.verification_status == VerificationStatus.APPROVED))).scalar_one()
        if not doctors:
            reasons.append("NO_APPROVED_DOCTOR")
    return {"can_receive_orders": None, "can_send_orders": not reasons, "reasons": reasons}
