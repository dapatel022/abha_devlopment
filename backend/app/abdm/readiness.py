"""Which labs ABDM may talk to us about (P6-5), and — Task A8 — whether a lab is ready (P6-29)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.members.models import Member, MemberKind, VerificationStatus


async def served_facility(db: AsyncSession, hfr_id: str | None) -> Member | None:
    """The APPROVED lab whose APPROVED ``hfr_id`` (a held change is not in force) equals the header, or None. A suspended
    lab is still served for its existing records (R-01 stops new business only; ledger Ruling A4-1)."""
    if not hfr_id:
        return None
    return (await db.execute(select(Member).where(
        Member.kind == MemberKind.LAB, Member.verification_status == VerificationStatus.APPROVED,
        Member.hfr_id == hfr_id).limit(1))).scalar_one_or_none()
