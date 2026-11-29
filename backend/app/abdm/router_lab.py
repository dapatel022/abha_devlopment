"""Review round 1 (spec M-9): a lab's own, read-only view of its ABHA readiness — ``GET /api/v1/lab/abdm/readiness``.

What the operator sees for this lab (P6-29), in the lab's words: whether new reports can be added to patients' ABHA
records, what is missing and why, and whether its already-linked records are still served (P-18). Read-only: the
inputs are the operator's (``/api/v1/admin/abdm/labs``). Answers with ABDM off too (``abdm_enabled`` false)."""

from __future__ import annotations

from fastapi import APIRouter

from app.auth.deps import MemberCaller
from app.config import get_settings
from app.db import DbSession

router = APIRouter(prefix="/api/v1/lab/abdm", tags=["lab ABHA"])

#: The lab's plain words for each missing input (P6-29).
EXPLAIN = {
    "NOT_APPROVED": "The network has not approved this lab, or has suspended it: no NEW report is added to ABHA "
                    "(reports already added stay available to patients).",
    "NO_HFR_ID": "No approved HFR (facility registry) id is on record for this lab. Send it in your profile; the "
                 "network checks it.",
    "NO_HIP_NAME": "The short name patients see in their ABHA app is not set yet (the network sets it with you).",
    "BRIDGE_NOT_LINKED": "ABDM does not list this lab as a health information provider of the network yet.",
    "NO_DPA": "The data-processing agreement between this lab and the network is not recorded yet.",
}


@router.get("/readiness")
async def readiness(caller: MemberCaller, db: DbSession) -> dict:
    from app.abdm.models import LabAbdmProfile
    from app.abdm.readiness import lab_readiness, lab_served
    from app.members.models import Member
    from app.orders.lab import require_lab
    require_lab(caller)
    lab = await db.get(Member, caller.member_id)
    result = await lab_readiness(db, lab)
    profile = await db.get(LabAbdmProfile, lab.id)
    return {"abdm_enabled": get_settings().ABDM_ENABLED, "ready": result.ready, "missing": result.missing,
            "explanations": [EXPLAIN[m] for m in result.missing],
            "hfr_id_held_for_review": "hfr_id" in (lab.pending_changes or {}),
            "hip_name": profile.hip_name if profile else None,
            "bridge_missing_since": profile.bridge_missing_since if profile else None,
            "linked_records_served": await lab_served(db, lab.id)}
