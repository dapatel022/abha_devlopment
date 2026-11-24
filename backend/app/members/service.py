"""Member and API-key operations. Every change is audited in the same transaction."""

from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime, timezone

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditPolicyError, AuditService, actor_handle, assert_no_identifier, record_for
from app.auth.deps import Caller
from app.auth.models import ApiKey, KeyRole, generate_api_key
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
                       awaiting_verification: bool | None = None) -> tuple[list[Member], str | None]:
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


def reset_verification(member: Member) -> None:
    member.verification_status = VerificationStatus.PENDING
    member.verified_at = None
    member.verified_by = None
    member.verification_note = None


async def update_profile(db: AsyncSession, caller: Caller, member_id: uuid.UUID, update: ProfileUpdate) -> Member:
    member = await get_member(db, member_id, for_update=True)
    not_allowed = sorted(update.model_fields_set - KIND_FIELDS[member.kind])
    if not_allowed:
        raise ApiError(422, "FIELD_NOT_FOR_KIND", "This field does not apply to this kind of member", not_allowed[0])
    for field, value in free_text_values(update):
        refuse_identifier(value, field)
    changed = apply_update(member, update)
    if not changed:
        return member
    await db.flush()
    await record_for(db, caller, action="member.profile_updated", subject_type="member", subject_id=member.id,
                     member_id=member.id, detail={"changed_fields": changed})
    identity_changed = [code for code in changed if code in IDENTITY_FIELDS]
    if identity_changed and member.verification_status == VerificationStatus.APPROVED:
        # Ruling P-10: an approval must describe details that still exist.
        reset_verification(member)
        await db.flush()
        await record_for(db, caller, action="member.verification_reset", subject_type="member",
                         subject_id=member.id, member_id=member.id, detail={"changed_fields": identity_changed})
    return member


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
    await record_for(db, caller, action="doctor.added", subject_type="doctor", subject_id=doctor.id,
                     member_id=member.id, detail={"doctor_id": doctor.id})
    return doctor


async def list_doctors(db: AsyncSession, member_id: uuid.UUID) -> list[Doctor]:
    return list((await db.execute(select(Doctor).where(Doctor.member_id == member_id)
                                  .order_by(Doctor.created_at, Doctor.id))).scalars())


async def get_doctor(db: AsyncSession, member_id: uuid.UUID, doctor_id: uuid.UUID) -> Doctor:
    doctor = (await db.execute(select(Doctor).where(Doctor.id == doctor_id, Doctor.member_id == member_id)))\
        .scalar_one_or_none()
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


async def decide_member(db: AsyncSession, caller: Caller, member_id: uuid.UUID, body) -> Member:
    from app.members.profile import missing_fields
    member = await get_member(db, member_id, for_update=True)
    refuse_identifier(body.note, "note")
    evidence_ids = list(dict.fromkeys(body.evidence_ids))
    count = await _evidence_count(db, member.id, None, evidence_ids)
    if body.decision == "APPROVE":
        if missing_fields(member, await active_doctor_count(db, member.id)):
            raise ApiError(409, "PROFILE_INCOMPLETE", "The member's profile is not complete yet", None)
        _require_evidence(count, len(evidence_ids))
    member.verification_status = (VerificationStatus.APPROVED if body.decision == "APPROVE"
                                  else VerificationStatus.REJECTED)
    member.verified_at = datetime.now(timezone.utc)
    member.verified_by = actor_handle(caller)
    member.verification_note = body.note
    await db.flush()
    await record_for(db, caller, action="member.verification_decided", subject_type="member",
                     subject_id=member.id, member_id=member.id,
                     detail={"decision": body.decision, "evidence_count": count})
    return member


async def decide_doctor(db: AsyncSession, caller: Caller, member_id: uuid.UUID, doctor_id: uuid.UUID,
                        body) -> Doctor:
    await get_member(db, member_id)
    doctor = await get_doctor(db, member_id, doctor_id)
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
    await db.flush()
    await record_for(db, caller, action="doctor.verification_decided", subject_type="doctor",
                     subject_id=doctor.id, member_id=member_id,
                     detail={"doctor_id": doctor.id, "decision": body.decision, "evidence_count": count})
    return doctor


async def suspend(db: AsyncSession, caller: Caller, member_id: uuid.UUID, reason: str) -> Member:
    """R-01: stops NEW business only. Idempotent: suspending a suspended member changes nothing."""
    from app.members.models import SuspensionReason
    member = await get_member(db, member_id, for_update=True)
    if member.suspended_at is None:
        member.suspended_at = datetime.now(timezone.utc)
        member.suspension_reason = SuspensionReason(reason)
        await db.flush()
        await record_for(db, caller, action="member.suspended", subject_type="member", subject_id=member.id,
                         member_id=member.id, detail={"reason": reason})
    return member


async def unsuspend(db: AsyncSession, caller: Caller, member_id: uuid.UUID) -> Member:
    member = await get_member(db, member_id, for_update=True)
    if member.suspended_at is not None:
        member.suspended_at = None
        member.suspension_reason = None
        await db.flush()
        await record_for(db, caller, action="member.unsuspended", subject_type="member", subject_id=member.id,
                         member_id=member.id, detail={})
    return member


async def revoke_channel(db: AsyncSession, caller: Caller, member_id: uuid.UUID) -> Member:
    """Revocation direction ONLY (e.g. the number bounced). Confirming is the member's own act."""
    member = await get_member(db, member_id, for_update=True)
    if member.channel_confirmed_at is not None:
        member.channel_confirmed_at = None
        await db.flush()
        await record_for(db, caller, action="member.channel_revoked", subject_type="member", subject_id=member.id,
                         member_id=member.id, detail={})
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
