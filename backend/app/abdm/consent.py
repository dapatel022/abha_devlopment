"""Consent artefacts for our labs (P6-18, P6-21; Task A10): the ``hip/notify`` handler and the artefact's state.

★ Insert-only artefacts (every research §2.5 field, the raw body encrypted, the signature stored UNVERIFIED until B8);
  state changes are append-only ``abdm_consent_events``.
★ REVOKED / EXPIRED are TERMINAL whatever the order of arrival: a late GRANTED never revives an artefact (P6-18). A
  terminal notice for an unknown consent id is stored as an orphan event and applies when the GRANTED arrives (P6-21).
★ Usable only while GRANTED and the DATABASE time is before ``permission.dataEraseAt`` (UNCONFIRMED as the expiry; B5).
★ An artefact whose ``hip.id`` is not the facility it was sent to is stored with NO usable care contexts.
★ Review round 1 (P-10, fail closed): an artefact whose patient id is missing, empty or not an ABHA address we can read
  is stored with NO usable care contexts (and its requests are refused PATIENT_UNKNOWN); serving checks again that each
  care context is bound to the artefact's patient.
★ Review round 1 (P-9): a REVOKED / EXPIRED notice cancels the consent's queued and in-flight transfers in the SAME
  transaction (``transfer.cancel_for_consent``); every push re-checks the artefact anyway.
★ Review round 2 (Q-14): the artefact's signature is VERIFIED at receipt (``artefact_signature``) and the outcome stored
  (``signature_verified``); an unverified artefact is never served. (security M-1) A REVOKED / EXPIRED notice for an
  artefact we hold is ALWAYS recorded and acted on — even while its lab's HFR id is not in force (the notice is keyed by
  consent id; the acknowledgement goes out under the artefact's facility).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm import artefact_signature
from app.abdm.inbox import register_callback
from app.abdm.models import AbdmCallback, AbdmConsentArtefact, AbdmConsentEvent, ConsentStatus
from app.abdm.operations import CallbackKind, Op
from app.security import contacts, crypto

TERMINAL = (ConsentStatus.REVOKED, ConsentStatus.EXPIRED)


def parse_time(value) -> datetime | None:
    """An ABDM timestamp (ISO 8601; a time without a zone is UTC) or None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


@dataclass
class ArtefactState:
    status: Literal["GRANTED", "REVOKED", "EXPIRED", "UNKNOWN"]
    usable: bool


async def artefact_state(db: AsyncSession, consent_id: str) -> ArtefactState:
    statuses = set((await db.execute(select(AbdmConsentEvent.status).where(
        AbdmConsentEvent.consent_id == consent_id))).scalars())
    for terminal in TERMINAL:
        if terminal in statuses:
            return ArtefactState(terminal.value, False)
    artefact = (await db.execute(select(AbdmConsentArtefact.id, AbdmConsentArtefact.data_erase_at > func.now()).where(
        AbdmConsentArtefact.consent_id == consent_id))).first()
    if artefact is None or ConsentStatus.GRANTED not in statuses:
        return ArtefactState("UNKNOWN", False)
    return ArtefactState("GRANTED", bool(artefact[1]))


async def _ack(db: AsyncSession, row: AbdmCallback, facility_id: str, consent_id: str) -> None:
    from app.abdm import shapes
    from app.abdm.ledger import queue_call
    await queue_call(db, Op.CONSENT_ON_NOTIFY, shapes.consent_on_notify(row.request_id, consent_id=consent_id),
                     facility_id=facility_id)


def _care_contexts(detail: dict) -> list[dict]:
    out = []
    for c in detail.get("careContexts") or []:
        if isinstance(c, dict) and isinstance(c.get("careContextReference"), str):
            out.append({"patient_reference": str(c.get("patientReference") or "")[:64],
                        "care_context_reference": c["careContextReference"][:64]})
    return out


@register_callback(CallbackKind.CONSENT_HIP_NOTIFY)
async def on_hip_notify(db: AsyncSession, row: AbdmCallback, body: dict) -> None:
    from app.abdm.abha_ids import normalise_abha_address
    from app.abdm.inbox import Drop
    from app.abdm.models import AbdmDropReason
    from app.abdm.readiness import served_facility
    notification = body.get("notification") or {}
    consent_id = notification.get("consentId")
    status = notification.get("status")
    lab = await served_facility(db, row.facility_header)
    if not isinstance(consent_id, str) or not consent_id or status not in ConsentStatus.__members__:
        raise Drop(AbdmDropReason.FOREIGN_FACILITY if lab is None else AbdmDropReason.BAD_BODY)
    consent_id = consent_id[:64]
    if lab is None:
        # Review round 2 (security M-1): a withdrawal of a consent we HOLD for this facility is recorded whatever the
        # lab's HFR id is today; anything else from an unserved facility is dropped.
        held = (await db.execute(select(AbdmConsentArtefact.facility_id).where(
            AbdmConsentArtefact.consent_id == consent_id,
            AbdmConsentArtefact.facility_id == row.facility_header))).scalar_one_or_none()
        if status == "GRANTED" or held is None:
            raise Drop(AbdmDropReason.FOREIGN_FACILITY)
        await _terminal(db, row, consent_id, status)
        await db.flush()
        await _ack(db, row, held, consent_id)
        return
    if status == "GRANTED":
        # Review round 2 (Q-18): every field stored or acted on comes from the SIGNED detail — the consent id too; the
        # envelope's id is only echoed in the acknowledgement. verify() fails unless the two agree, and a signed detail
        # already verified under another consent id is refused (stored unverified: nothing served).
        outer_id = consent_id
        detail = notification.get("consentDetail") if isinstance(notification.get("consentDetail"), dict) else {}
        signed_id = detail.get("consentId")
        consent_id = signed_id[:64] if isinstance(signed_id, str) and signed_id else consent_id
        digest = hashlib.sha256(artefact_signature.canonical_detail(detail)).hexdigest()
        verified = artefact_signature.verify(notification) and not (await db.execute(
            select(AbdmConsentArtefact.id).where(AbdmConsentArtefact.signed_detail_sha256 == digest,
                                                 AbdmConsentArtefact.signature_verified,
                                                 AbdmConsentArtefact.consent_id != consent_id).limit(1))).first()
        permission = detail.get("permission") or {}
        date_range = permission.get("dateRange") or {}
        hip_id = str((detail.get("hip") or {}).get("id") or "")[:64]
        patient = str((detail.get("patient") or {}).get("id") or "")
        try:
            address = normalise_abha_address(patient)
        except ValueError:
            address = None
        hf, ef = contacts.current_fingerprints()
        values = dict(
            consent_id=consent_id, lab_member_id=lab.id, facility_id=lab.hfr_id, hip_id=hip_id or None,
            schema_version=str(detail.get("schemaVersion") or "")[:16] or None,
            purpose_code=str((detail.get("purpose") or {}).get("code") or "")[:16] or None,
            hiu_id=str((detail.get("hiu") or {}).get("id") or "")[:64] or None,
            hi_types=[str(t)[:32] for t in detail.get("hiTypes") or [] if isinstance(t, str)],
            access_mode=str(permission.get("accessMode") or "")[:16] or None,
            date_from=parse_time(date_range.get("from")), date_to=parse_time(date_range.get("to")),
            data_erase_at=parse_time(permission.get("dataEraseAt")),
            frequency=permission.get("frequency") if isinstance(permission.get("frequency"), dict) else None,
            patient_abha_address_digest=crypto.lookup_digest(address, purpose="abha_address") if address else None,
            patient_abha_address_encrypted=crypto.encrypt(address) if address else None,
            # The artefact's hip must be the facility it was sent to, and its patient readable (P-10); otherwise nothing
            # in it is usable.
            care_contexts=_care_contexts(detail) if hip_id == lab.hfr_id and address else [],
            signature=str(notification.get("signature") or "")[:4000] or None,
            raw_encrypted=crypto.encrypt(json.dumps(body, sort_keys=True)), hmac_key_fp=hf, enc_key_fp=ef,
            created_at_abdm=parse_time(detail.get("createdAt")), callback_id=row.id,
            signature_verified=bool(verified), signed_detail_sha256=digest)
        inserted = (await db.execute(insert(AbdmConsentArtefact).values(**values).on_conflict_do_nothing(
            index_elements=["consent_id"]).returning(AbdmConsentArtefact.id))).scalar_one_or_none()
        if inserted is not None:
            db.add(AbdmConsentEvent(consent_id=consent_id, status=ConsentStatus.GRANTED, callback_id=row.id))
        await db.flush()
        await _ack(db, row, lab.hfr_id, outer_id)
        return
    await _terminal(db, row, consent_id, status)
    await db.flush()
    await _ack(db, row, lab.hfr_id, consent_id)


async def _terminal(db: AsyncSession, row: AbdmCallback, consent_id: str, status: str) -> None:
    db.add(AbdmConsentEvent(consent_id=consent_id, status=ConsentStatus(status), callback_id=row.id))
    await db.flush()
    from app.abdm.models import HiItemReason
    from app.abdm.transfer import cancel_for_consent
    await cancel_for_consent(db, consent_id, HiItemReason.CONSENT_REVOKED if status == "REVOKED"
                             else HiItemReason.CONSENT_EXPIRED)
