"""A doctor's personal shortlist of labs they trust (design §5).

★ It MARKS entries in the lab list (``doctor_shortlisted``) and never changes their order — the mark is attached
  after the ordered query ran. The patient always sees that a lab was the doctor's suggestion (plan 04 shows it).
★ Per doctor, scoped by the clinic. Who the doctor is:
    - a dashboard session: ``members.service.doctor_for_caller`` (a DOCTOR membership, or an admin who linked
      THEMSELVES to a doctor record — never CLINIC_STAFF; R3-3);
    - the clinic's own API key (its EHR acting for the doctor) naming ``doctor_id`` of that clinic;
    - an EHR/EMR app naming ``clinic_id`` + ``doctor_id`` of a clinic that AUTHORISED it.
  Editing is the doctor's (or the clinic software's on the doctor's behalf). Staff may READ the marks for a doctor of
  their own clinic (they place orders in the doctor's name), never edit them.
★ Removed, never deleted (history: who suggested what, when).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import actor_handle, record_for
from app.catalogue.models import DoctorLabShortlist
from app.errors import ApiError
from app.members.models import AppKind, Doctor, Member, MemberKind, VerificationStatus

#: A shortlist is a short list of trusted labs, not a copy of the network (review round 1).
MAX_ACTIVE_ENTRIES = 50


@dataclass(frozen=True)
class DoctorRef:
    clinic_id: uuid.UUID
    doctor_id: uuid.UUID


def _doctor_not_found() -> ApiError:
    return ApiError(404, "DOCTOR_NOT_FOUND", "No active doctor with this id in this clinic", "doctor_id")


async def _clinic_doctor(db: AsyncSession, clinic_id: uuid.UUID, doctor_id: uuid.UUID) -> Doctor:
    doctor = (await db.execute(select(Doctor).where(Doctor.id == doctor_id, Doctor.member_id == clinic_id,
                                                    Doctor.is_active.is_(True)))).scalar_one_or_none()
    if doctor is None:
        raise _doctor_not_found()
    return doctor


async def resolve_doctor(db: AsyncSession, caller: Any, *, doctor_id: uuid.UUID | None,
                         clinic_id: uuid.UUID | None, for_write: bool) -> DoctorRef:
    """Whose shortlist this request is about. ``for_write``: only the doctor (or the clinic software for them)."""
    from app.members.authorisations import active_authorisation
    from app.members.service import doctor_for_caller
    if caller.is_operator or caller.member_id is None:
        raise ApiError(403, "FORBIDDEN", "This key is not allowed to use this endpoint", None)
    if caller.verification_status != VerificationStatus.APPROVED:
        raise ApiError(403, "MEMBER_NOT_APPROVED", "This member has not been verified yet", None)
    if caller.member_kind == MemberKind.CLINIC:
        if clinic_id is not None and clinic_id != caller.member_id:
            raise ApiError(403, "NOT_YOUR_CLINIC", "A clinic acts only for itself", "clinic_id")
        if caller.user_id is not None:
            own = await doctor_for_caller(db, caller)
            if caller.user_role == "DOCTOR" and own is None:
                # Ruling S-3 (review round 1): a DOCTOR session is limited to its OWN active record — if that record
                # is deactivated it may not fall back to the staff rule and read a colleague's list.
                raise ApiError(403, "NOT_A_DOCTOR", "Your doctor record is not active in this clinic", None)
            if own is not None:
                if doctor_id is not None and doctor_id != own.id:
                    raise ApiError(403, "NOT_YOUR_DOCTOR_RECORD", "You can use only your own shortlist", "doctor_id")
                return DoctorRef(caller.member_id, own.id)
            if for_write or doctor_id is None:
                raise ApiError(403, "NOT_A_DOCTOR", "Only a doctor keeps a shortlist", None)
        elif doctor_id is None:
            raise ApiError(422, "DOCTOR_REQUIRED", "Name the doctor whose shortlist this is", "doctor_id")
        doctor = await _clinic_doctor(db, caller.member_id, doctor_id)
        return DoctorRef(caller.member_id, doctor.id)
    if caller.member_kind == MemberKind.APP:
        app = await db.get(Member, caller.member_id)
        if app.app_kind == AppKind.PHR:
            raise ApiError(403, "KIND_NOT_ALLOWED", "A family app has no doctors", None)
        if clinic_id is None or doctor_id is None:
            raise ApiError(422, "DOCTOR_REQUIRED", "Name the clinic and the doctor", "doctor_id")
        if await active_authorisation(db, clinic_id, caller.member_id) is None:
            raise ApiError(403, "APP_NOT_AUTHORISED", "This clinic has not authorised your app", "clinic_id")
        doctor = await _clinic_doctor(db, clinic_id, doctor_id)
        return DoctorRef(clinic_id, doctor.id)
    raise ApiError(403, "KIND_NOT_ALLOWED", "Only clinics and their software keep doctors' shortlists", None)


async def active_entries(db: AsyncSession, ref: DoctorRef) -> list[DoctorLabShortlist]:
    return list((await db.execute(select(DoctorLabShortlist).where(
        DoctorLabShortlist.doctor_id == ref.doctor_id, DoctorLabShortlist.clinic_member_id == ref.clinic_id,
        DoctorLabShortlist.removed_at.is_(None)).order_by(DoctorLabShortlist.added_at))).scalars())


async def add(db: AsyncSession, caller: Any, ref: DoctorRef, lab_id: uuid.UUID) -> DoctorLabShortlist:
    lab = await db.get(Member, lab_id)
    if lab is None or lab.kind != MemberKind.LAB or lab.verification_status != VerificationStatus.APPROVED:
        # One answer for "not a lab", "no such member" and "a lab not (yet) verified": the shortlist is not an oracle
        # for other members' verification status (review round 1).
        raise ApiError(422, "LAB_NOT_AVAILABLE", "Only a lab the network verified can be shortlisted", "lab_id")
    # The cap must hold under concurrency (review round 2) — count under a lock. ONE LOCK ORDER (review round 3, DONT-DO
    # #20): the clinic's MEMBER row first, then the doctor, as plan 02's doctor writes do; the reverse order deadlocked
    # (40P01 → 500). The doctor is re-checked under the lock: a deactivation committed while we waited refuses the add.
    await db.execute(select(Member.id).where(Member.id == ref.clinic_id).with_for_update(key_share=True))
    still_active = (await db.execute(select(Doctor.id).where(
        Doctor.id == ref.doctor_id, Doctor.member_id == ref.clinic_id, Doctor.is_active.is_(True))
        .with_for_update())).scalar_one_or_none()
    if still_active is None:
        raise _doctor_not_found()
    entries = await active_entries(db, ref)
    existing = [e for e in entries if e.lab_member_id == lab_id]
    if existing:
        return existing[0]
    if len(entries) >= MAX_ACTIVE_ENTRIES:
        raise ApiError(409, "SHORTLIST_FULL", f"A shortlist holds at most {MAX_ACTIVE_ENTRIES} labs; remove one first",
                       "lab_id")
    entry = DoctorLabShortlist(clinic_member_id=ref.clinic_id, doctor_id=ref.doctor_id, lab_member_id=lab_id,
                               added_by_actor_type=caller.actor_type, added_by=actor_handle(caller))
    try:
        async with db.begin_nested():
            db.add(entry)
            await db.flush()
    except IntegrityError:  # a concurrent add won the unique index: return that one (DONT-DO #27)
        return next(e for e in await active_entries(db, ref) if e.lab_member_id == lab_id)
    await record_for(db, caller, action="shortlist.added", subject_type="doctor", subject_id=ref.doctor_id,
                     member_id=ref.clinic_id, detail={"entry_id": entry.id, "doctor_id": ref.doctor_id,
                                                      "lab_member_id": lab_id})
    return entry


async def remove(db: AsyncSession, caller: Any, ref: DoctorRef, lab_id: uuid.UUID) -> bool:
    entries = [e for e in await active_entries(db, ref) if e.lab_member_id == lab_id]
    for entry in entries:
        entry.removed_at = datetime.now(timezone.utc)
        entry.removed_by = actor_handle(caller)
        await db.flush()
        await record_for(db, caller, action="shortlist.removed", subject_type="doctor", subject_id=ref.doctor_id,
                         member_id=ref.clinic_id, detail={"entry_id": entry.id, "doctor_id": ref.doctor_id})
    return bool(entries)


async def entries_with_labs(db: AsyncSession, ref: DoctorRef) -> list[tuple]:
    """``(entry, lab name, can receive now)`` in ONE query (review round 1: no query per entry)."""
    from app.members.eligibility import lab_can_receive_clause
    return [tuple(row) for row in (await db.execute(
        select(DoctorLabShortlist, Member.legal_name, lab_can_receive_clause().label("can_receive"))
        .join(Member, Member.id == DoctorLabShortlist.lab_member_id)
        .where(DoctorLabShortlist.doctor_id == ref.doctor_id, DoctorLabShortlist.clinic_member_id == ref.clinic_id,
               DoctorLabShortlist.removed_at.is_(None))
        .order_by(DoctorLabShortlist.added_at, DoctorLabShortlist.id))).all()]
