"""Member and API-key operations. Every change is audited in the same transaction."""

from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy import update as sa_update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditPolicyError, AuditService, actor_handle, assert_no_identifier, record_for
from app.auth.deps import Caller
from app.auth.models import ApiKey, KeyRole, generate_api_key
from app.config import get_settings
from app.errors import ApiError
from app.members.models import (
    OPERATOR_ONLY_EVIDENCE,
    Doctor,
    Evidence,
    EvidenceKind,
    EvidenceSource,
    Member,
    MemberKind,
    VerificationStatus,
)
from app.members.profile import (
    HELD_FOR_APPROVAL,
    IDENTITY_FIELDS,
    KIND_FIELDS,
    DoctorCreate,
    EvidenceCreate,
    ProfileUpdate,
    apply_update,
    free_text_values,
)
from app.outbox.service import enqueue

PAGE_SIZE = 50


def refuse_identifier(value: str, field: str) -> None:
    """Caller-typed text must not carry a health identifier, phone number or email (400)."""
    if value is None:
        return
    try:
        assert_no_identifier(value, field, caller_supplied=True)
    except AuditPolicyError:
        raise ApiError(400, "IDENTIFIER_NOT_ALLOWED",
                       "This field must not contain a health identifier or phone number", field) from None


def _encode_cursor(member: Member) -> str:
    raw = f"{member.created_at.isoformat()}|{member.id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        created, _, ident = base64.urlsafe_b64decode(padded.encode()).decode().partition("|")
        when = datetime.fromisoformat(created)
        if when.tzinfo is None:
            raise ValueError("cursor time must carry a timezone")
        when = when.astimezone(timezone.utc)
        if not 2000 <= when.year <= 9999:
            raise ValueError("cursor time out of range")
        return when, uuid.UUID(ident)
    except (binascii.Error, UnicodeDecodeError, ValueError, OverflowError):
        raise ApiError(422, "VALIDATION_ERROR", "Request is not valid", "after") from None


async def create_member(db: AsyncSession, caller: Caller, kind: MemberKind, legal_name: str) -> Member:
    refuse_identifier(legal_name, "legal_name")
    member = Member(kind=kind, legal_name=legal_name, verification_status=VerificationStatus.PENDING)
    db.add(member)
    await db.flush()
    await AuditService(db).record(
        actor_type=caller.actor_type,
        actor_key_id=caller.key_id, actor_user_id=caller.actor_user_id, action="member.created",
        subject_type="member", subject_id=str(member.id), member_id=member.id, detail={"kind": kind.value},
    )
    await enqueue(db, event_type="member.created", payload={"member_id": str(member.id), "kind": kind.value},
                  member_id=member.id)
    return member


async def list_members(db: AsyncSession, kind: MemberKind | None, verification_status: VerificationStatus | None,
                       after: str | None, limit: int = PAGE_SIZE, *, suspended: bool | None = None,
                       awaiting_verification: bool | None = None,
                       needs_review: bool | None = None) -> tuple[list[Member], str | None]:
    query = select(Member)
    if kind is not None:
        query = query.where(Member.kind == kind)
    if verification_status is not None:
        query = query.where(Member.verification_status == verification_status)
    if suspended is not None:
        query = query.where(Member.suspended_at.is_not(None) if suspended else Member.suspended_at.is_(None))
    if awaiting_verification is not None:
        # The operator's queue: the member completed its own link and is waiting for a decision.
        awaiting = (Member.verification_status == VerificationStatus.PENDING) & Member.channel_confirmed_at.is_not(None)
        query = query.where(awaiting if awaiting_verification else ~awaiting)
    if needs_review is not None:
        # Plan 04A round 2: held changes no longer set the marker; the operator's review queue is "anything waiting".
        waiting = or_(Member.reverification_required_at.is_not(None), Member.pending_webhook_url.is_not(None),
                      Member.pending_abdm_client_id.is_not(None), Member.pending_changes.is_not(None))
        query = query.where(waiting if needs_review else ~waiting)
    if after:
        created, ident = _decode_cursor(after)
        query = query.where(or_(Member.created_at > created,
                                and_(Member.created_at == created, Member.id > ident)))
    rows = (await db.execute(query.order_by(Member.created_at, Member.id).limit(limit + 1))).scalars().all()
    page = list(rows[:limit])
    next_after = _encode_cursor(page[-1]) if len(rows) > limit else None
    return page, next_after


async def issue_key(db: AsyncSession, caller: Caller, member_id: uuid.UUID, name: str) -> tuple[ApiKey, str]:
    refuse_identifier(name, "name")
    member = await db.get(Member, member_id)
    if member is None:
        raise ApiError(404, "MEMBER_NOT_FOUND", "No member with this id", "member_id")
    if member.suspended_at is not None or member.verification_status == VerificationStatus.REJECTED:
        raise ApiError(409, "MEMBER_NOT_ACTIVE", "Keys cannot be issued to a suspended or rejected member",
                       "member_id")
    active = (await db.execute(select(func.count()).select_from(ApiKey).where(
        ApiKey.member_id == member.id, ApiKey.is_active.is_(True)))).scalar_one()
    if active >= get_settings().MAX_ACTIVE_KEYS_PER_MEMBER:
        raise ApiError(409, "TOO_MANY_KEYS", "This member already holds the maximum number of active keys; "
                       "revoke one first", "member_id")
    raw, prefix, digest = generate_api_key()
    key = ApiKey(role=KeyRole.MEMBER, member_id=member.id, name=name, key_prefix=prefix, key_hash=digest)
    db.add(key)
    await db.flush()
    await AuditService(db).record(
        actor_type=caller.actor_type,
        actor_key_id=caller.key_id, actor_user_id=caller.actor_user_id, action="api_key.created",
        subject_type="api_key", subject_id=str(key.id), member_id=member.id,
        detail={"key_id": str(key.id), "key_prefix": prefix, "role": KeyRole.MEMBER.value},
    )
    return key, raw


async def member_keys(db: AsyncSession, member_id: uuid.UUID, limit: int = 100) -> list[ApiKey]:
    """Newest first, at most ``limit`` (active keys are capped; revoked ones accumulate)."""
    return list((await db.execute(select(ApiKey).where(ApiKey.member_id == member_id)
                                  .order_by(ApiKey.created_at.desc(), ApiKey.id).limit(limit))).scalars())


async def issue_own_key(db: AsyncSession, caller: Caller, name: str) -> tuple[ApiKey, str]:
    """Self-service: the same standing a key-claim link needs (review round 2, R2-C1)."""
    member = await get_member(db, caller.member_id, for_update=True)
    # Re-checked on the LOCKED row: the caller's standing was read before this transaction (review round 3).
    if member.suspended_at is not None:
        raise ApiError(403, "MEMBER_SUSPENDED", "This member is suspended and cannot start new business", None)
    if member.reverification_required_at is not None:
        raise ApiError(403, "MEMBER_REVERIFICATION_REQUIRED", "A changed detail awaits the operator's re-check", None)
    if member.channel_confirmed_at is None:
        raise ApiError(409, "CHANNEL_NOT_CONFIRMED", "Confirm the member's contact first", None)
    refuse_during_contact_cooldown(member)
    return await issue_key(db, caller, member.id, name)


def contact_cooldown_active(member: Member) -> bool:
    """True within KEY_CLAIM_COOLDOWN_AFTER_CONTACT_CHANGE_HOURS of a completed contact change (review round 3,
    R3-2): the real member, warned at its old contact, has time to object before anyone can collect a new key."""
    if member.contact_changed_at is None:
        return False
    hours = get_settings().KEY_CLAIM_COOLDOWN_AFTER_CONTACT_CHANGE_HOURS
    return datetime.now(timezone.utc) - member.contact_changed_at < timedelta(hours=hours)


def refuse_during_contact_cooldown(member: Member) -> None:
    if contact_cooldown_active(member):
        raise ApiError(409, "CONTACT_RECENTLY_CHANGED", "The member's contact changed recently; new API keys can be "
                       f"issued {get_settings().KEY_CLAIM_COOLDOWN_AFTER_CONTACT_CHANGE_HOURS} hours after the change",
                       "member_id")


async def revoke_own_key(db: AsyncSession, caller: Caller, member_id: uuid.UUID, key_id: uuid.UUID) -> ApiKey:
    owned = (await db.execute(select(ApiKey.id).where(ApiKey.id == key_id, ApiKey.member_id == member_id)))\
        .scalar_one_or_none()
    if owned is None:  # another member's key looks exactly like a missing one
        raise ApiError(404, "API_KEY_NOT_FOUND", "No API key with this id", "key_id")
    return await revoke_key(db, caller, key_id)


async def revoke_key(db: AsyncSession, caller: Caller, key_id: uuid.UUID) -> ApiKey:
    key = (await db.execute(select(ApiKey).where(ApiKey.id == key_id).with_for_update())).scalar_one_or_none()
    if key is None:
        raise ApiError(404, "API_KEY_NOT_FOUND", "No API key with this id", "key_id")
    if key.revoked_at is not None:
        return key
    key.is_active = False
    key.revoked_at = datetime.now(timezone.utc)
    await db.flush()
    from app.joining.service import withdraw_invites_issued_by
    await withdraw_invites_issued_by(db, key_id=key.id)
    await AuditService(db).record(
        actor_type=caller.actor_type,
        actor_key_id=caller.key_id, actor_user_id=caller.actor_user_id, action="api_key.revoked",
        subject_type="api_key", subject_id=str(key.id), member_id=key.member_id,
        detail={"key_id": str(key.id), "key_prefix": key.key_prefix},
    )
    return key


# =========================================================================== profiles (plan 02 task 4)


async def get_member(db: AsyncSession, member_id: uuid.UUID, *, for_update: bool = False) -> Member:
    query = select(Member).where(Member.id == member_id)
    if for_update:
        query = query.with_for_update()
    member = (await db.execute(query)).scalar_one_or_none()
    if member is None:
        raise ApiError(404, "MEMBER_NOT_FOUND", "No member with this id", "member_id")
    return member


async def active_doctor_count(db: AsyncSession, member_id: uuid.UUID) -> int:
    return (await db.execute(select(func.count()).select_from(Doctor).where(
        Doctor.member_id == member_id, Doctor.is_active.is_(True)))).scalar_one()


async def bump_version(db: AsyncSession, member_id: uuid.UUID) -> None:
    """Something an operator decision rests on changed (review round 1, D-I4)."""
    await db.execute(sa_update(Member).where(Member.id == member_id)
                     .values(profile_version=Member.profile_version + 1))


async def update_profile(db: AsyncSession, caller: Any, member_id: uuid.UUID, update: ProfileUpdate) -> Member:
    """Apply a profile change. For an APPROVED member (review round 1, V-C1):
    - identity-bearing changes set the re-verification marker: existing work continues (R-01), new
      business waits for the operator;
    - a new webhook URL / ABDM client id is HELD as pending; the approved value keeps being used."""
    member = await get_member(db, member_id, for_update=True)
    not_allowed = sorted(update.model_fields_set - KIND_FIELDS[member.kind])
    if not_allowed:
        raise ApiError(422, "FIELD_NOT_FOR_KIND", "This field does not apply to this kind of member", not_allowed[0])
    for field, value in free_text_values(update):
        refuse_identifier(value, field)
    approved = member.verification_status == VerificationStatus.APPROVED
    held: list[str] = []
    released: list[str] = []
    if approved:  # plan 04A: any kind may hold a webhook URL now; the same rule for where events go
        for field in HELD_FOR_APPROVAL:
            if field not in update.model_fields_set:
                continue
            wanted = getattr(update, field)
            if wanted == getattr(member, field):
                # Back to the approved value: the held change is withdrawn (review round 2, R2-I5).
                if getattr(member, f"pending_{field}") is not None:
                    setattr(member, f"pending_{field}", None)
                    released.append(field)
            elif wanted != getattr(member, f"pending_{field}"):
                setattr(member, f"pending_{field}", wanted)
                held.append(field)
        update = ProfileUpdate.model_validate(update.model_dump(exclude_unset=True, exclude=set(HELD_FOR_APPROVAL)))
        update, more_held, more_released = _hold_reviewed_fields(member, update)
        held += more_held
        released += more_released
    nabl_before = member.nabl_number
    changed = apply_update(member, update)
    if member.nabl_number != nabl_before:
        member.nabl_verified_at = None  # the operator checked a different number
    if not changed and not held and not released:
        return member
    member.profile_version += 1
    # Plan 04A round 1 (I1): held values (webhook, ABDM client id, HFR id, NABL number, address line 2) wait for the
    # operator WITHOUT the re-verification marker: the approved values stay in force and business continues.
    await db.flush()
    await record_for(db, caller, action="member.profile_updated", subject_type="member", subject_id=member.id,
                     member_id=member.id, detail={"changed_fields": changed + held + released})
    # Held changes (webhook, ABDM client id, HFR id, NABL number, address line 2) set NO marker (plan 04A round 1, I1):
    # the operator finds them with GET /admin/members?needs_review=true (round 2) and applies them only by an explicit
    # APPROVE that shows old → new.
    identity_changed = [code for code in changed if code in IDENTITY_FIELDS]
    if identity_changed and approved:
        await require_reverification(db, caller, member, identity_changed)
    return member


async def require_reverification(db: AsyncSession, caller: Any, member: Member, fields: list[str]) -> None:
    """Mark an APPROVED member for the operator's re-check: existing work continues, new business waits."""
    member.reverification_required_at = member.reverification_required_at or datetime.now(timezone.utc)
    earlier = list(member.reverification_fields or [])
    member.reverification_fields = earlier + [code for code in fields if code not in earlier]
    await db.flush()
    await record_for(db, caller, action="member.reverification_required", subject_type="member",
                     subject_id=member.id, member_id=member.id, detail={"changed_fields": fields})
    # Plan 04A round 1 (I1, supersedes O-8 for re-verification): new sends wait; orders already sent stay where they are.


#: Plan 04A round 1 (I1): changes the operator reviews WITHOUT pausing business — held in ``pending_changes``.
REVIEWED_FIELDS = ("hfr_id", "nabl_number", "address_line2")


def _hold_reviewed_fields(member: Member, update: ProfileUpdate) -> tuple[ProfileUpdate, list[str], list[str]]:
    """Take HFR id, NABL number and address line 2 out of an approved member's update: a new value waits in
    ``pending_changes``; sending the approved value again withdraws the held one. Returns the rest of the update and
    the field codes held / released."""
    sent = update.model_fields_set
    wanted: dict[str, str | None] = {}
    if "hfr_id" in sent:
        wanted["hfr_id"] = update.hfr_id
    if "nabl_number" in sent:
        wanted["nabl_number"] = update.nabl_number
    if "address" in sent and update.address is not None:
        wanted["address_line2"] = update.address.line2
    pending = dict(member.pending_changes or {})
    held, released = [], []
    for field, value in wanted.items():
        if value == getattr(member, field):
            if pending.pop(field, None) is not None:
                released.append(field)
        elif pending.get(field) != value:
            pending[field] = value
            held.append(field)
    member.pending_changes = pending or None
    data = update.model_dump(exclude_unset=True, exclude={"hfr_id", "nabl_number"})
    if "address" in data and data["address"] is not None:
        data["address"]["line2"] = member.address_line2  # the approved line 2 stays until the operator applies it
    return ProfileUpdate.model_validate(data), held, released


async def _refuse_hfr_in_use(db: AsyncSession, member: Member) -> None:
    """Plan 06 review round 1 (P-5, owner Q-2): ONE approved lab per HFR id (the database holds it too:
    uq_members_lab_hfr_id) — ABDM's callbacks for a facility must name exactly one lab."""
    if member.kind != MemberKind.LAB or not member.hfr_id:
        return
    with db.no_autoflush:            # the member's own new value is not written yet (the index would refuse it)
        taken = (await db.execute(select(Member.id).where(
            Member.kind == MemberKind.LAB, Member.verification_status == VerificationStatus.APPROVED,
            Member.hfr_id == member.hfr_id, Member.id != member.id).limit(1))).first()
    if taken is not None:
        raise ApiError(409, "HFR_ID_IN_USE", "Another approved lab already holds this HFR id; one approved lab per HFR "
                       "id (a branch needs its own HFR id)", "hfr_id")


def apply_pending_changes(member: Member) -> None:
    """The operator's APPROVE applies held values (round 1, I1)."""
    for field, value in (member.pending_changes or {}).items():
        if field == "nabl_number" and value != member.nabl_number:
            member.nabl_verified_at = None  # the operator checked a different number
        setattr(member, field, value)
    member.pending_changes = None


def _require_kind(member: Member, kind: MemberKind) -> None:
    if member.kind != kind:
        raise ApiError(403, "WRONG_MEMBER_KIND", f"Only a {kind.value} member can do this", None)


async def add_doctor(db: AsyncSession, caller: Caller, member_id: uuid.UUID, body: DoctorCreate) -> Doctor:
    member = await get_member(db, member_id)
    _require_kind(member, MemberKind.CLINIC)
    refuse_identifier(body.full_name, "full_name")
    doctor = Doctor(member_id=member.id, full_name=body.full_name, council=body.council,
                    registration_number=body.registration_number, hpr_id=body.hpr_id)
    try:
        async with db.begin_nested():
            db.add(doctor)
            await db.flush()
    except IntegrityError:
        raise ApiError(409, "DOCTOR_EXISTS", "This clinic already has a doctor with this council registration",
                       "registration_number") from None
    await bump_version(db, member.id)
    await record_for(db, caller, action="doctor.added", subject_type="doctor", subject_id=doctor.id,
                     member_id=member.id, detail={"doctor_id": doctor.id})
    return doctor


async def list_doctors(db: AsyncSession, member_id: uuid.UUID) -> list[Doctor]:
    return list((await db.execute(select(Doctor).where(Doctor.member_id == member_id)
                                  .order_by(Doctor.created_at, Doctor.id))).scalars())


async def get_doctor(db: AsyncSession, member_id: uuid.UUID, doctor_id: uuid.UUID, *,
                     for_update: bool = False) -> Doctor:
    query = select(Doctor).where(Doctor.id == doctor_id, Doctor.member_id == member_id)
    if for_update:
        query = query.with_for_update()
    doctor = (await db.execute(query)).scalar_one_or_none()
    if doctor is None:  # another member's doctor looks exactly like a missing one
        raise ApiError(404, "DOCTOR_NOT_FOUND", "No doctor with this id in this member", "doctor_id")
    return doctor


_DOCTOR_EVIDENCE = {EvidenceKind.MEDICAL_COUNCIL_REGISTRATION, EvidenceKind.HPR_LOOKUP}


async def add_evidence(db: AsyncSession, caller: Caller, member_id: uuid.UUID, body: EvidenceCreate) -> Evidence:
    member = await get_member(db, member_id)
    source = EvidenceSource.OPERATOR if caller.is_operator else EvidenceSource.MEMBER
    if source == EvidenceSource.MEMBER and body.kind in OPERATOR_ONLY_EVIDENCE:
        raise ApiError(403, "EVIDENCE_KIND_OPERATOR_ONLY",
                       "Registry lookups are recorded by the network operator, not by the member", "kind")
    refuse_identifier(body.document_name, "document_name")
    if body.doctor_id is not None:
        await get_doctor(db, member.id, body.doctor_id)
    elif body.kind in _DOCTOR_EVIDENCE:
        raise ApiError(422, "DOCTOR_REQUIRED", "This kind of evidence is about one doctor", "doctor_id")
    evidence = Evidence(member_id=member.id, doctor_id=body.doctor_id, kind=body.kind,
                        document_name=body.document_name, content_type=body.content_type,
                        size_bytes=body.size_bytes, sha256=body.sha256, source=source,
                        added_by_actor_type=caller.actor_type,
                        added_by=actor_handle(caller))
    db.add(evidence)
    await db.flush()
    await bump_version(db, member.id)
    await record_for(db, caller, action="evidence.added", subject_type="evidence", subject_id=evidence.id,
                     member_id=member.id, detail={"evidence_id": evidence.id, "kind": body.kind.value,
                                                  "source": source.value, "doctor_id": body.doctor_id})
    return evidence


async def list_evidence(db: AsyncSession, member_id: uuid.UUID) -> list[Evidence]:
    return list((await db.execute(select(Evidence).where(Evidence.member_id == member_id)
                                  .order_by(Evidence.created_at, Evidence.id))).scalars())


# =========================================================================== verification (plan 02 task 7)


async def _evidence_count(db: AsyncSession, member_id: uuid.UUID, doctor_id: uuid.UUID | None,
                          evidence_ids: list[uuid.UUID]) -> int:
    """How many of ``evidence_ids`` are evidence about exactly this member (or this doctor)."""
    if not evidence_ids:
        return 0
    query = select(func.count()).select_from(Evidence).where(Evidence.id.in_(evidence_ids),
                                                             Evidence.member_id == member_id)
    query = query.where(Evidence.doctor_id == doctor_id if doctor_id else Evidence.doctor_id.is_(None))
    return (await db.execute(query)).scalar_one()


def _require_evidence(count: int, wanted: int) -> None:
    if count == 0 or count != wanted:
        raise ApiError(409, "EVIDENCE_REQUIRED", "Approval needs evidence recorded for exactly this member or "
                       "doctor: an approval with no record of what was checked is an assertion", "evidence_ids")


def _check_version(member: Member, seen: int) -> None:
    if member.profile_version != seen:
        raise ApiError(409, "PROFILE_CHANGED", "The member's details changed since you looked; review them again",
                       "profile_version")


async def decide_member(db: AsyncSession, caller: Caller, member_id: uuid.UUID, body) -> Member:
    """APPROVE: from PENDING (first verification), or APPROVED (clearing a re-verification marker and
    applying held webhook/ABDM values), or REJECTED. REJECT: only from PENDING — an approved member is
    suspended instead (review round 1, V-C1). Both name the profile_version the operator saw (D-I4)."""
    from app.members.profile import missing_fields
    member = await get_member(db, member_id, for_update=True)
    _check_version(member, body.profile_version)
    refuse_identifier(body.note, "note")
    evidence_ids = list(dict.fromkeys(body.evidence_ids))
    count = await _evidence_count(db, member.id, None, evidence_ids)
    if body.decision == "REJECT" and member.verification_status != VerificationStatus.PENDING:
        raise ApiError(409, "REJECT_ONLY_PENDING", "Only a member awaiting its first decision can be rejected; "
                       "suspend an approved member instead", "decision")
    if body.decision == "APPROVE":
        if missing_fields(member, await active_doctor_count(db, member.id)):
            raise ApiError(409, "PROFILE_INCOMPLETE", "The member's profile is not complete yet", None)
        _require_evidence(count, len(evidence_ids))
        member.verification_status = VerificationStatus.APPROVED
        member.reverification_required_at = None
        member.reverification_fields = None
        if member.pending_webhook_url is not None:
            member.webhook_url, member.pending_webhook_url = member.pending_webhook_url, None
        if member.pending_abdm_client_id is not None:
            member.abdm_client_id, member.pending_abdm_client_id = member.pending_abdm_client_id, None
        apply_pending_changes(member)
        await _refuse_hfr_in_use(db, member)
    else:
        member.verification_status = VerificationStatus.REJECTED
    # Plan 07 review round 3 (N-6, DONT-DO #30): the DATABASE clock — the 0055 rule compares verified_at with it, and a
    # host clock a few minutes ahead must never fail an approval.
    member.verified_at = (await db.execute(select(func.now()))).scalar_one()
    member.verified_by = actor_handle(caller)
    member.verification_note = body.note
    # ★ A decision changes what the next decision rests on: a second decision made on the same version
    #   (another operator, a retried click) is refused (review round 2, R2-C2).
    member.profile_version += 1
    try:
        async with db.begin_nested():
            await db.flush()
    except IntegrityError as exc:           # two approvals at once: the database's own one-lab-per-HFR-id rule
        if "uq_members_lab_hfr_id" not in str(exc.orig):
            raise
        raise ApiError(409, "HFR_ID_IN_USE", "Another approved lab already holds this HFR id; one approved lab per HFR "
                       "id (a branch needs its own HFR id)", "hfr_id") from None
    await record_for(db, caller, action="member.verification_decided", subject_type="member",
                     subject_id=member.id, member_id=member.id,
                     detail={"decision": body.decision, "evidence_count": count})
    return member


async def decide_doctor(db: AsyncSession, caller: Caller, member_id: uuid.UUID, doctor_id: uuid.UUID,
                        body) -> Doctor:
    member = await get_member(db, member_id, for_update=True)
    _check_version(member, body.profile_version)
    doctor = await get_doctor(db, member_id, doctor_id, for_update=True)
    refuse_identifier(body.note, "note")
    evidence_ids = list(dict.fromkeys(body.evidence_ids))
    count = await _evidence_count(db, member_id, doctor.id, evidence_ids)
    if body.decision == "APPROVE":
        _require_evidence(count, len(evidence_ids))
    doctor.verification_status = (VerificationStatus.APPROVED if body.decision == "APPROVE"
                                  else VerificationStatus.REJECTED)
    doctor.verified_at = datetime.now(timezone.utc)
    doctor.verified_by = actor_handle(caller)
    doctor.verification_note = body.note
    member.profile_version += 1  # R2-C2
    await db.flush()
    await record_for(db, caller, action="doctor.verification_decided", subject_type="doctor",
                     subject_id=doctor.id, member_id=member_id,
                     detail={"doctor_id": doctor.id, "decision": body.decision, "evidence_count": count})
    return doctor


async def verify_nabl(db: AsyncSession, caller: Caller, member_id: uuid.UUID, body) -> Member:
    """The operator checked the lab's NABL accreditation (plan 03 shows "accredited" only then)."""
    member = await get_member(db, member_id, for_update=True)
    _check_version(member, body.profile_version)
    _require_kind(member, MemberKind.LAB)
    if not member.nabl_number:
        raise ApiError(409, "NO_NABL_NUMBER", "The lab has not given a NABL number", None)
    evidence_ids = list(dict.fromkeys(body.evidence_ids))
    count = (await db.execute(select(func.count()).select_from(Evidence).where(
        Evidence.id.in_(evidence_ids), Evidence.member_id == member.id,
        Evidence.kind == EvidenceKind.NABL_CERTIFICATE))).scalar_one()
    _require_evidence(count, len(evidence_ids))
    member.nabl_verified_at = datetime.now(timezone.utc)
    member.profile_version += 1  # R2-C2
    await db.flush()
    await record_for(db, caller, action="member.nabl_verified", subject_type="member", subject_id=member.id,
                     member_id=member.id, detail={"evidence_count": count})
    return member


async def set_doctor_active(db: AsyncSession, caller: Any, member_id: uuid.UUID, doctor_id: uuid.UUID,
                            active: bool) -> Doctor:
    """An inactive doctor cannot be named on new orders (review round 1, V-I5)."""
    if not active:
        await withdraw_held_links(db, doctor_id)
    await get_member(db, member_id, for_update=True)
    doctor = await get_doctor(db, member_id, doctor_id, for_update=True)
    if doctor.is_active != active:
        doctor.is_active = active
        await db.flush()
        await bump_version(db, member_id)
        await record_for(db, caller, action="doctor.reactivated" if active else "doctor.deactivated",
                         subject_type="doctor", subject_id=doctor.id, member_id=member_id,
                         detail={"doctor_id": doctor.id})
    return doctor


async def link_doctor_to_caller(db: AsyncSession, caller: Any, doctor_id: uuid.UUID) -> Doctor:
    """A signed-in person says "this doctor record is me" (the solo doctor-admin, review round 1, V-I6). Only on a
    doctor record that has NEVER had a login (review round 3, R3-3): otherwise an admin could unlink the real doctor
    and take over their identity."""
    if caller.user_id is None:
        raise ApiError(403, "SESSION_REQUIRED", "Only a signed-in person can link themselves to a doctor", None)
    doctor = await get_doctor(db, caller.member_id, doctor_id, for_update=True)
    await link_login(db, caller, doctor, caller.user_id, via="SELF", self_link=True)
    return doctor


async def link_login(db: AsyncSession, actor: Any, doctor: Doctor, user_id: uuid.UUID, *, via: str,
                     self_link: bool) -> None:
    """★ The ONE place a doctor record gets a login (review round 3). The caller holds the doctor row lock.

    - already this person's: nothing to do;
    - someone else's: 409 DOCTOR_HAS_LOGIN;
    - ``self_link`` (link-me, the join form, accepting a held link) only on a record that never had a login:
      409 DOCTOR_PREVIOUSLY_LINKED — re-linking needs a DOCTOR staff invite to the doctor's own phone;
    - one doctor per person per clinic: 409 ALREADY_LINKED, also when a concurrent link wins the unique index
      (the write runs in a savepoint, so the violation becomes a 409, never a 500 — R3-1)."""
    if doctor.user_id == user_id:
        return
    if doctor.user_id is not None:
        raise ApiError(409, "DOCTOR_HAS_LOGIN", "This doctor is already linked to someone else", "doctor_id")
    if self_link and doctor.first_login_linked_at is not None:
        raise ApiError(409, "DOCTOR_PREVIOUSLY_LINKED", "This doctor has had a login before; send a DOCTOR invite "
                       "to the doctor's own phone to link it again", "doctor_id")
    await refuse_second_doctor_link(db, doctor.member_id, user_id, doctor.id)
    doctor_id, member_id = doctor.id, doctor.member_id
    try:
        async with db.begin_nested():
            doctor.user_id = user_id
            doctor.first_login_linked_at = doctor.first_login_linked_at or datetime.now(timezone.utc)
            await db.flush()
    except IntegrityError:
        raise ApiError(409, "ALREADY_LINKED", "This person is already linked to another doctor in this clinic",
                       "doctor_id") from None
    await record_for(db, actor, action="doctor.login_linked", subject_type="doctor", subject_id=doctor_id,
                     member_id=member_id, detail={"doctor_id": doctor_id, "via": via})


async def refuse_second_doctor_link(db: AsyncSession, member_id: uuid.UUID, user_id: uuid.UUID,
                                    doctor_id: uuid.UUID) -> None:
    """One person is at most one doctor per clinic (review round 2, R2-I3; a unique index backs it)."""
    other = (await db.execute(select(Doctor.id).where(Doctor.member_id == member_id, Doctor.user_id == user_id,
                                                      Doctor.id != doctor_id))).first()
    if other is not None:
        raise ApiError(409, "ALREADY_LINKED", "This person is already linked to another doctor in this clinic",
                       "doctor_id")


async def withdraw_held_links(db: AsyncSession, doctor_id: uuid.UUID) -> None:
    """A join form's "I am this doctor", still waiting for acceptance, is withdrawn (review round 3). Runs BEFORE
    the doctor row is locked: lock order is membership → doctor everywhere (accepting locks the same way)."""
    from app.people.models import Membership
    await db.execute(sa_update(Membership).where(Membership.pending_doctor_id == doctor_id)
                     .values(pending_doctor_id=None))


async def unlink_doctor(db: AsyncSession, caller: Any, member_id: uuid.UUID, doctor_id: uuid.UUID) -> Doctor:
    await get_doctor(db, member_id, doctor_id)  # 404 for another member's doctor before touching anything
    await withdraw_held_links(db, doctor_id)
    doctor = await get_doctor(db, member_id, doctor_id, for_update=True)
    via = "OPERATOR" if getattr(caller, "role", None) == KeyRole.OPERATOR else "ADMIN"
    await clear_login(db, caller, doctor, via=via)
    return doctor


async def clear_login(db: AsyncSession, actor: Any, doctor: Doctor, *, via: str) -> None:
    if doctor.user_id is not None:
        # Remembered so that a clinic can re-link only the SAME person (plan 02 follow-up, R3-3 as amended).
        doctor.previous_user_id = doctor.user_id
        doctor.user_id = None
        await db.flush()
        await record_for(db, actor, action="doctor.login_unlinked", subject_type="doctor", subject_id=doctor.id,
                         member_id=doctor.member_id, detail={"doctor_id": doctor.id, "via": via})


#: Who can be "the doctor" of a session (ruling R2-I3): a DOCTOR membership, or an admin who EXPLICITLY linked
#: themselves (the solo doctor-admin). Never CLINIC_STAFF, even if a link exists.
DOCTOR_SESSION_ROLES = frozenset({"DOCTOR", "CLINIC_ADMIN"})


async def doctor_for_caller(db: AsyncSession, caller: Any) -> Doctor | None:
    """The active doctor record of the signed-in person in the clinic they act for, or None.
    Plan 04 uses it ("a doctor sees all orders in their name")."""
    if caller.user_id is None or caller.member_id is None or caller.member_kind != MemberKind.CLINIC:
        return None
    if caller.user_role not in DOCTOR_SESSION_ROLES:
        return None
    return (await db.execute(select(Doctor).where(
        Doctor.member_id == caller.member_id, Doctor.user_id == caller.user_id,
        Doctor.is_active.is_(True)))).scalar_one_or_none()


async def _non_payment_gate(db: AsyncSession, member: Member) -> None:
    """Plan 07 (P7-19, OD7-5): suspension for non-payment narrows the patient's choice for a money reason, so it is OFF
    unless the deployment switches it on — and then only for a lab past its grace period with money owed. Runs under the
    billing lock (taken by ``suspend`` before the member row), the lock every payment and reversal takes (review round 1,
    K-3, DONT-DO #61): a payment being recorded is waited for and then seen."""
    from app.billing import dues
    if not get_settings().BILLING_NON_PAYMENT_SUSPENSION_ALLOWED:
        raise ApiError(422, "NON_PAYMENT_SUSPENSION_OFF",
                       "Suspending a lab for non-payment is switched off for this deployment", "reason")
    owed = await dues.dues_for(db, member.id)
    if owed.stage != dues.DuesStage.PAST_GRACE or owed.balance_paise <= 0:
        raise ApiError(409, "NOT_PAST_GRACE", "This lab is not past its grace period with money owed", "reason")


async def suspend(db: AsyncSession, caller: Caller, member_id: uuid.UUID, reason: str) -> Member:
    """R-01: stops NEW business only. Suspending a suspended member for the same kind of reason changes nothing.

    Review round 1: for a LAB the billing lock is taken FIRST (then the member row — the order every payment takes:
    billing lock, then the member row's key-share lock), the audit row records the lab's billing stage at that moment
    (security M-6), and a NON_PAYMENT suspension never moves an order a patient chose (K-1): orders already sent stay
    with the lab, which may still accept them; only new orders stop.

    Review round 2 (L-1): a SAFETY reason (anything but NON_PAYMENT) always wins over the money reason — it REPLACES a
    NON_PAYMENT suspension (audited ``member.suspension_reason_changed`` with the old and new reason, and its R-01
    consequences run: waiting orders go back to their patients, texted); NON_PAYMENT never replaces a safety reason
    (409 ``ALREADY_SUSPENDED``, naming the current reason). The lock is the LAB's billing lock (data M-3).

    Review round 3 (security M-5): a safety reason replacing ANOTHER safety reason is stored and audited
    (``member.suspension_reason_changed``, old and new reason); the same reason again changes nothing."""
    from app.members.models import SuspensionReason
    if reason == "NON_PAYMENT" or await _is_lab(db, member_id):
        from app.billing.plans import take_lab_billing_lock
        await take_lab_billing_lock(db, member_id)
    member = await get_member(db, member_id, for_update=True)
    if reason == "NON_PAYMENT" and member.kind != MemberKind.LAB:
        # Doctors, clinics and their software never pay the network (design §9.1, medical council rules).
        raise ApiError(422, "REASON_NOT_FOR_KIND", "Only labs pay the network; NON_PAYMENT applies to labs only",
                       "reason")
    current = member.suspension_reason if member.suspended_at is not None else None
    if reason == "NON_PAYMENT" and current not in (None, SuspensionReason.NON_PAYMENT):
        raise ApiError(409, "ALREADY_SUSPENDED", f"This lab is already suspended for {current.value}; a suspension for "
                       "non-payment never replaces a safety reason", "reason")
    if reason == "NON_PAYMENT":
        await _non_payment_gate(db, member)
    if current == SuspensionReason.NON_PAYMENT and reason != "NON_PAYMENT":
        member.suspension_reason = SuspensionReason(reason)
        await db.flush()
        await record_for(db, caller, action="member.suspension_reason_changed", subject_type="member",
                         subject_id=member.id, member_id=member.id,
                         detail={"from_reason": current.value, "reason": reason,
                                 "billing_stage": await _billing_stage(db, member)})
        from app.orders.lab import announce_unavailable
        await announce_unavailable(db, member)  # the safety reason's R-01 consequences (plan 04A ruling O-8)
        return member
    if current is not None and current.value != reason:
        # Review round 3 (security M-5): one safety reason replacing another is recorded — never a silent 200 (the
        # orders already went back when the first safety suspension began).
        member.suspension_reason = SuspensionReason(reason)
        await db.flush()
        detail = {"from_reason": current.value, "reason": reason}
        if member.kind == MemberKind.LAB:
            detail["billing_stage"] = await _billing_stage(db, member)
        await record_for(db, caller, action="member.suspension_reason_changed", subject_type="member",
                         subject_id=member.id, member_id=member.id, detail=detail)
        return member
    if member.suspended_at is None:
        member.suspended_at = datetime.now(timezone.utc)
        member.suspension_reason = SuspensionReason(reason)
        await db.flush()
        detail: dict = {"reason": reason}
        if member.kind == MemberKind.LAB:
            detail["billing_stage"] = await _billing_stage(db, member)
        await record_for(db, caller, action="member.suspended", subject_type="member", subject_id=member.id,
                         member_id=member.id, detail=detail)
        if member.suspension_reason != SuspensionReason.NON_PAYMENT:
            from app.orders.lab import announce_unavailable
            await announce_unavailable(db, member)  # plan 04A ruling O-8
    return member


async def _billing_stage(db: AsyncSession, member: Member) -> str:
    from app.billing import dues
    return (await dues.dues_for(db, member.id)).stage.value


async def _is_lab(db: AsyncSession, member_id: uuid.UUID) -> bool:
    return (await db.execute(select(Member.kind).where(Member.id == member_id))).scalar_one_or_none() == MemberKind.LAB


async def unsuspend(db: AsyncSession, caller: Caller, member_id: uuid.UUID) -> Member:
    """Review round 3 (spec M-4): the audit row names the reason lifted and, for a LAB, its billing stage and the money
    unpaid at that moment (read under the lab's billing lock, taken before the member row, as ``suspend`` does) — an
    owing lab becoming active is visible to the operator."""
    lab = await _is_lab(db, member_id)
    if lab:
        from app.billing.plans import take_lab_billing_lock
        await take_lab_billing_lock(db, member_id)
    member = await get_member(db, member_id, for_update=True)
    if member.suspended_at is not None:
        detail: dict = {"lifted_reason": member.suspension_reason.value if member.suspension_reason else None}
        if lab:
            from app.billing import dues
            owed = await dues.dues_for(db, member.id)
            detail.update(billing_stage=owed.stage.value, unpaid_paise=max(owed.balance_paise, 0))
        member.suspended_at = None
        member.suspension_reason = None
        await db.flush()
        await record_for(db, caller, action="member.unsuspended", subject_type="member", subject_id=member.id,
                         member_id=member.id, detail=detail)
    return member


async def revoke_channel(db: AsyncSession, caller: Caller, member_id: uuid.UUID) -> Member:
    """Revocation direction ONLY (e.g. the number bounced). Confirming is the member's own act."""
    member = await get_member(db, member_id, for_update=True)
    from app.joining.service import cancel_contact_links
    # Every link sent to that contact dies with it: join links, key-claim links, contact confirmations (R2-C1).
    await cancel_contact_links(db, member.id)
    if member.channel_confirmed_at is not None:
        member.channel_confirmed_at = None
        await db.flush()
        await record_for(db, caller, action="member.channel_revoked", subject_type="member", subject_id=member.id,
                         member_id=member.id, detail={})
    return member


async def set_doctors_see_all(db: AsyncSession, caller: Caller, member_id: uuid.UUID, value: bool) -> Member:
    """A CLINIC setting (plan 04A round 2, ruling R2-6, owner-reversible): every DOCTOR session sees all the clinic's
    orders instead of those in their own name. Audited."""
    member = await get_member(db, member_id, for_update=True)
    _require_kind(member, MemberKind.CLINIC)
    if member.doctors_see_all_clinic_orders != value:
        member.doctors_see_all_clinic_orders = value
        await db.flush()
        await record_for(db, caller, action="member.order_visibility_changed", subject_type="member",
                         subject_id=member.id, member_id=member.id, detail={"doctors_see_all_clinic_orders": value})
    return member


async def set_accepting_orders(db: AsyncSession, caller: Caller, member_id: uuid.UUID, accepting: bool) -> Member:
    member = await get_member(db, member_id, for_update=True)
    _require_kind(member, MemberKind.LAB)
    if member.accepting_orders != accepting:
        member.accepting_orders = accepting
        member.accepting_orders_changed_at = datetime.now(timezone.utc)
        await db.flush()
        await record_for(db, caller, action="member.accepting_orders_changed", subject_type="member",
                         subject_id=member.id, member_id=member.id, detail={"accepting": accepting})
    return member
