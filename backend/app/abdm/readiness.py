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
    # Review round 1 (P-5): unique by the database (uq_members_lab_hfr_id) — never "the first of several".
    return (await db.execute(select(Member).where(
        Member.kind == MemberKind.LAB, Member.verification_status == VerificationStatus.APPROVED,
        Member.hfr_id == hfr_id))).scalar_one_or_none()


# ------------------------------------------------------------------------------------------------- Task A8: readiness
from dataclasses import dataclass, field  # noqa: E402
from typing import Literal  # noqa: E402

Missing = Literal["NOT_APPROVED", "NO_HFR_ID", "NO_HIP_NAME", "BRIDGE_NOT_LINKED", "NO_DPA"]


@dataclass
class Readiness:
    ready: bool
    missing: list[Missing] = field(default_factory=list)


async def lab_readiness(db: AsyncSession, lab: Member) -> Readiness:
    """P6-29 — computed FRESH (design §7.3), never a stored flag. Ready when ALL hold: approved and not suspended; an
    APPROVED hfr_id (a held change is not in force); a patient-facing hip_name; the latest bridge check lists the hfr_id
    as a HIP; a recorded data-processing agreement (when ABDM_REQUIRE_LAB_DPA)."""
    from app.abdm.models import LabAbdmProfile
    from app.config import get_settings
    missing: list[Missing] = []
    if (lab.kind != MemberKind.LAB or lab.verification_status != VerificationStatus.APPROVED
            or lab.suspended_at is not None):
        missing.append("NOT_APPROVED")
    if not lab.hfr_id:
        missing.append("NO_HFR_ID")
    profile = await db.get(LabAbdmProfile, lab.id)
    if profile is None or not profile.hip_name:
        missing.append("NO_HIP_NAME")
    if profile is None or not profile.bridge_is_hip:
        missing.append("BRIDGE_NOT_LINKED")
    if get_settings().ABDM_REQUIRE_LAB_DPA and (profile is None or profile.dpa_signed_on is None
                                               or not profile.dpa_reference):
        missing.append("NO_DPA")
    return Readiness(ready=not missing, missing=missing)


async def run_bridge_check(db: AsyncSession) -> tuple[int, int, list]:
    """The BRIDGE_SERVICES sync call: each approved lab with an hfr_id is marked bridge_is_hip from the list (absent →
    false). Returns (labs as HIP, labs whose flag changed, labs that became ready). The caller commits."""
    from sqlalchemy import func
    from sqlalchemy.dialects.postgresql import insert

    from app.abdm.client import send_sync
    from app.abdm.models import LabAbdmProfile
    from app.abdm.operations import Op
    from app.errors import ApiError
    result = await send_sync(Op.BRIDGE_SERVICES, None)
    if result.error is not None or not isinstance(result.json, dict):
        raise ApiError(502, "ABDM_ERROR", "The bridge check did not answer; try again later",
                       result.error.code if result.error else None)
    services = result.json.get("services") or []
    as_hip = {str(s.get("id")) for s in services if isinstance(s, dict) and s.get("isHip") is True
              and s.get("active", True) is not False}
    labs = (await db.execute(select(Member.id, Member.hfr_id).where(
        Member.kind == MemberKind.LAB, Member.hfr_id.is_not(None)).order_by(Member.id))).all()
    hip_count = changed = 0
    became_ready = []
    for lab_id, hfr_id in labs:
        before = await lab_readiness(db, await db.get(Member, lab_id))
        profile = await db.get(LabAbdmProfile, lab_id)
        flag = hfr_id in as_hip
        hip_count += flag
        if bool(profile and profile.bridge_is_hip) != flag:
            changed += 1
        # Review round 1 (P-18): when the lab is absent, keep the FIRST check that missed it (cleared when listed).
        missing = None if flag else func.coalesce(LabAbdmProfile.bridge_missing_since, func.now())
        await db.execute(insert(LabAbdmProfile).values(
            lab_member_id=lab_id, bridge_is_hip=flag, bridge_checked_at=func.now(),
            bridge_missing_since=None if flag else func.now())
            .on_conflict_do_update(index_elements=["lab_member_id"], set_={
                "bridge_is_hip": flag, "bridge_checked_at": func.now(), "updated_at": func.now(),
                "bridge_missing_since": missing}))
        db.expire_all()
        if not before.ready and (await lab_readiness(db, await db.get(Member, lab_id))).ready:
            became_ready.append(lab_id)
    return hip_count, changed, became_ready


async def lab_served(db: AsyncSession, lab_id) -> bool:
    """Review round 1 (P-18, owner Q-1): may this lab's ALREADY-LINKED records still be served? A different question
    from readiness (which gates NEW linking): suspension, a missing DPA or ONE missed bridge check never cut a patient
    off. Only these do: the lab is no longer the approved lab for its approved HFR id, or ABDM's bridge list has not
    listed it for ABDM_BRIDGE_REMOVAL_GRACE_HOURS (a confirmed removal, shown to the operator in the readiness view)."""
    from app.abdm.models import LabAbdmProfile
    from app.config import get_settings
    lab = await db.get(Member, lab_id)
    if lab is None or not lab.hfr_id:
        return False
    served = await served_facility(db, lab.hfr_id)
    if served is None or served.id != lab.id:
        return False
    profile = await db.get(LabAbdmProfile, lab.id)
    if profile is None or profile.bridge_missing_since is None:
        return True
    from sqlalchemy import text
    grace = int(get_settings().ABDM_BRIDGE_REMOVAL_GRACE_HOURS)
    return not bool((await db.execute(text("SELECT CAST(:t AS timestamptz) < now() - make_interval(hours => :h)"),
                                     {"t": profile.bridge_missing_since, "h": grace})).scalar_one())
