"""Who may ask for the lab list, and for which clinic/doctor (plan 03 rulings).

- CLINIC members (any clinic role, or the clinic's key), APPROVED. Read-only: a suspended clinic may still look (R-01),
  it just cannot send (plan 04 checks sendability at send time).
- APP members: a family (PHR) app on its own; an EHR/EMR app only for a clinic that has AUTHORISED it (design §7.2) —
  otherwise any app could read the network as if it were a clinic.
- The operator (support), with X-Actor-Id like every operator call.
- LABS may not: the list exists for those who order. A lab sees and maintains its own prices only; it is not a tool
  for watching competitors (ruling L-1 — they could still see a list through a clinic, but not at scale by key).
- PENDING / REJECTED members may not (R-02).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ApiError
from app.members.models import AppKind, Member, MemberKind, VerificationStatus


@dataclass(frozen=True)
class ListContext:
    #: The clinic the list is for (a clinic caller's own, or the clinic an EHR/EMR app acts for); None for PHR/operator.
    clinic_id: uuid.UUID | None


async def list_context(db: AsyncSession, caller: Any, clinic_id: uuid.UUID | None) -> ListContext:
    if caller.is_operator:
        if caller.actor_user_id is None:
            raise ApiError(400, "ACTOR_REQUIRED", "Operator actions need an X-Actor-Id naming the person", "X-Actor-Id")
        return ListContext(clinic_id=clinic_id)
    if caller.member_id is None:
        raise ApiError(403, "FORBIDDEN", "This key is not allowed to use this endpoint", None)
    if caller.verification_status != VerificationStatus.APPROVED:
        raise ApiError(403, "MEMBER_NOT_APPROVED", "This member has not been verified yet", None)
    if caller.member_kind == MemberKind.CLINIC:
        if clinic_id is not None and clinic_id != caller.member_id:
            raise ApiError(403, "NOT_YOUR_CLINIC", "A clinic asks only for itself", "clinic_id")
        return ListContext(clinic_id=caller.member_id)
    if caller.member_kind == MemberKind.APP:
        from app.members.authorisations import active_authorisation
        app = await db.get(Member, caller.member_id)
        if clinic_id is None:
            if app.app_kind != AppKind.PHR:
                raise ApiError(403, "CLINIC_REQUIRED", "An EHR/EMR app asks for a clinic that authorised it",
                               "clinic_id")
            return ListContext(clinic_id=None)
        if await active_authorisation(db, clinic_id, caller.member_id) is None:
            raise ApiError(403, "APP_NOT_AUTHORISED", "This clinic has not authorised your app", "clinic_id")
        return ListContext(clinic_id=clinic_id)
    raise ApiError(403, "KIND_NOT_ALLOWED", "Labs cannot query the lab list", None)
