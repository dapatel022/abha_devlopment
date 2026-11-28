"""Requests for records and the encrypted transfer (P6-19, P6-20, P6-21, P6-27; Task A10).

★ VALIDATED, NEVER TRIMMED (P6-19): an unknown artefact (after the reorder wait), one not GRANTED or expired, a date
  range outside the artefact's, an expired HIU key, an artefact for another HIP, no ``DiagnosticReport`` — refused on
  ``hip/on-request``; nothing is pushed.
★ ONE fresh key pair + 32-byte nonce per transfer; each entry: Fidelius-encrypted canonical FHIR JSON + MD5 checksum of
  the plaintext; pages of at most ABDM_TRANSFER_MAX_PAGE_BYTES of encrypted content; the push goes through the egress
  checks (pinned address, no redirects, one deadline per page, the body never read); the whole job within
  ABDM_TRANSFER_DEADLINE_MINUTES of receipt, else FAILED. ``dataPushUrl`` encrypted; only its host in rows and logs.
★ Served only: care contexts in the artefact AND ours at that lab AND linked, whose order's latest answer still allows
  serving (OD6-7), and only CURRENT reports (a withdrawn one never — or as entered-in-error, OD6-5).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm import fidelius
from app.abdm.consent import artefact_state, parse_time
from app.abdm.inbox import register_callback, retry_later
from app.abdm.models import (
    AbdmCallback,
    AbdmCareContext,
    AbdmConsentArtefact,
    AbdmHiTransfer,
    AbdmHiTransferItem,
    CareContextState,
    HiItemReason,
    HiItemStatus,
    TransferStatus,
)
from app.abdm.operations import CallbackKind, Op
from app.config import get_settings
from app.db import SessionLocal
from app.security import contacts, crypto

logger = logging.getLogger("app.abdm.transfer")
LEASE_SECONDS = 120
#: ABDM's own code for a date range outside the consent (research §2.4); the other refusal codes are ours (UNCONFIRMED
#: which code ABDM expects for each — Part B, B5).
OUTSIDE_RANGE = "ABDM-1063"


class PushFailed(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ------------------------------------------------------------------------------------------------ the request
async def _on_request(db: AsyncSession, row: AbdmCallback, facility_id: str, txn: str, error: tuple[str, str] | None
                      ) -> None:
    from app.abdm.ledger import queue_call
    body: dict = {"hiRequest": {"transactionId": txn, "sessionStatus": "ERRORED" if error else "ACKNOWLEDGED"},
                  "response": {"requestId": str(row.request_id)}}
    if error:
        body["error"] = {"code": error[0], "message": error[1]}
    await queue_call(db, Op.HI_ON_REQUEST, body, facility_id=facility_id)


async def _refuse_reason(db: AsyncSession, artefact: AbdmConsentArtefact | None, row: AbdmCallback, *,
                         date_from, date_to, key_expiry) -> tuple[str, str] | None:
    if artefact is None:
        return "CONSENT_UNKNOWN", "No consent artefact with this id"
    state = await artefact_state(db, artefact.consent_id)
    if state.status != "GRANTED":
        return f"CONSENT_{state.status}", "The consent is not granted"
    if not state.usable:
        return "CONSENT_EXPIRED", "The consent has expired"
    if artefact.hip_id != row.facility_header or artefact.facility_id != row.facility_header:
        return "HIP_MISMATCH", "The consent is for another HIP"
    if "DiagnosticReport" not in (artefact.hi_types or []):
        return "HI_TYPE_NOT_SERVED", "This HIP serves DiagnosticReport only"
    if (date_from is None or date_to is None or artefact.date_from is None or artefact.date_to is None
            or date_from < artefact.date_from or date_to > artefact.date_to or date_from > date_to):
        return OUTSIDE_RANGE, "The requested date range is not inside the consent's"
    now = (await db.execute(text("SELECT now()"))).scalar_one()
    if key_expiry is None or key_expiry <= now:
        return "KEY_EXPIRED", "The HIU key material has expired"
    return None


@register_callback(CallbackKind.HI_REQUEST)
async def on_hi_request(db: AsyncSession, row: AbdmCallback, body: dict) -> None:
    from app.abdm.inbox import Drop
    from app.abdm.models import AbdmDropReason
    from app.abdm.readiness import served_facility
    lab = await served_facility(db, row.facility_header)
    if lab is None:
        raise Drop(AbdmDropReason.FOREIGN_FACILITY)
    txn = body.get("transactionId")
    hi = body.get("hiRequest") or {}
    consent_id = (hi.get("consent") or {}).get("id")
    if not isinstance(txn, str) or not txn or not isinstance(consent_id, str) or not consent_id:
        raise Drop(AbdmDropReason.BAD_BODY)
    txn, consent_id = txn[:64], consent_id[:64]
    if (await db.execute(select(AbdmHiTransfer.id).where(AbdmHiTransfer.transaction_id == txn))).first():
        return                                       # the same request again: answered once
    artefact = (await db.execute(select(AbdmConsentArtefact).where(
        AbdmConsentArtefact.consent_id == consent_id))).scalar_one_or_none()
    if artefact is None:                             # P6-21: the GRANTED notice may still be on its way
        waited = (await db.execute(text("SELECT extract(epoch FROM now() - :t)"), {"t": row.received_at})
                  ).scalar_one()
        if float(waited) < get_settings().ABDM_REORDER_WAIT_SECONDS:
            retry_later(row, 5)
    rng = hi.get("dateRange") or {}
    km = hi.get("keyMaterial") or {}
    dh = km.get("dhPublicKey") or {}
    date_from, date_to, key_expiry = parse_time(rng.get("from")), parse_time(rng.get("to")), parse_time(dh.get("expiry"))
    error = await _refuse_reason(db, artefact, row, date_from=date_from, date_to=date_to, key_expiry=key_expiry)
    push_url = hi.get("dataPushUrl")
    host = urlsplit(push_url).hostname if isinstance(push_url, str) else None
    if error is None and (not host or not isinstance(dh.get("keyValue"), str) or not isinstance(km.get("nonce"), str)):
        error = ("BAD_REQUEST", "dataPushUrl and keyMaterial are required")
    values = dict(transaction_id=txn, consent_id=consent_id, consent_artefact_id=artefact.id if artefact else None,
                  lab_member_id=lab.id, callback_id=row.id, date_from=date_from, date_to=date_to,
                  # the receipt time is the database's own (abdm_callbacks.received_at)
                  deadline_at=row.received_at + timedelta(minutes=int(get_settings().ABDM_TRANSFER_DEADLINE_MINUTES)))
    if error is None:
        hf, ef = contacts.current_fingerprints()
        values.update(status=TransferStatus.QUEUED, push_host=host[:255],
                      push_url_encrypted=crypto.encrypt(push_url), hiu_key_encrypted=crypto.encrypt(dh["keyValue"]),
                      hiu_nonce=km["nonce"][:64], hiu_key_expiry=key_expiry, hmac_key_fp=hf, enc_key_fp=ef)
    else:
        values.update(status=TransferStatus.REFUSED, refuse_code=error[0][:32])
    await db.execute(insert(AbdmHiTransfer).values(**values).on_conflict_do_nothing(
        index_elements=["transaction_id"]))
    await _on_request(db, row, lab.hfr_id, txn, error)


# ------------------------------------------------------------------------------------------------ the push
async def push_page(url: str, body: dict) -> int:
    """POST one page through the egress checks: pinned address, no redirects, ONE deadline for DNS + connect + send +
    the response head, the response body never read; a non-2xx is an error (PushFailed)."""
    import json

    from app.abdm import client
    from app.security.egress import Refused, resolve_target
    budget = float(get_settings().ABDM_HTTP_TIMEOUT_SECONDS)
    raw = json.dumps(body, separators=(",", ":")).encode()
    try:
        async with asyncio.timeout(budget):
            target, host_header, sni = await resolve_target(url)
            extensions = {"sni_hostname": sni} if sni else {}
            async with httpx.AsyncClient(timeout=budget, follow_redirects=False, trust_env=False,
                                         transport=client.transport()) as http, \
                    http.stream("POST", target, content=raw, extensions=extensions,
                                headers={"Host": host_header, "Content-Type": "application/json"}) as response:
                status = response.status_code
    except Refused as refused:
        raise PushFailed(refused.code) from None
    except TimeoutError:
        raise PushFailed("TIMEOUT") from None
    except httpx.HTTPError as exc:
        raise PushFailed(type(exc).__name__[:32]) from None
    if not 200 <= status < 300:
        raise PushFailed(f"HTTP_{status}")
    return status


async def _claim() -> tuple[uuid.UUID, int] | None:
    async with SessionLocal() as db, db.begin():
        # A transfer whose worker died mid-push goes back to the queue (its lease expired).
        await db.execute(update(AbdmHiTransfer).where(
            AbdmHiTransfer.status == TransferStatus.PUSHING, AbdmHiTransfer.leased_until < func.now())
            .values(status=TransferStatus.QUEUED, leased_until=None))
        picked = (await db.execute(select(AbdmHiTransfer.id).where(AbdmHiTransfer.status == TransferStatus.QUEUED)
                                   .order_by(AbdmHiTransfer.created_at).limit(1).with_for_update(skip_locked=True))
                  ).scalar_one_or_none()
        if picked is None:
            return None
        attempts = (await db.execute(update(AbdmHiTransfer).where(AbdmHiTransfer.id == picked).values(
            status=TransferStatus.PUSHING, attempts=AbdmHiTransfer.attempts + 1,
            leased_until=func.now() + text(f"interval '{LEASE_SECONDS} seconds'"),
            started_at=func.coalesce(AbdmHiTransfer.started_at, func.now())).returning(AbdmHiTransfer.attempts))
            ).scalar_one()
        return picked, attempts


def _fenced(transfer_id: uuid.UUID, attempts: int):
    return update(AbdmHiTransfer).where(AbdmHiTransfer.id == transfer_id, AbdmHiTransfer.attempts == attempts,
                                        AbdmHiTransfer.status == TransferStatus.PUSHING)


async def _past_deadline(transfer_id: uuid.UUID) -> bool:
    async with SessionLocal() as db:
        return bool((await db.execute(text("SELECT deadline_at <= now() FROM abdm_hi_transfers WHERE id = :t"),
                                      {"t": transfer_id})).scalar_one())


async def _prepare(transfer_id: uuid.UUID) -> tuple[dict, list[dict], list[tuple[str, HiItemStatus, HiItemReason | None,
                                                                                  list]]]:
    """(transfer facts, entries to push, item outcomes) — read in one short session; the bundles are built here."""
    from app.abdm.bundles import bundles_for_care_context
    from app.abdm.publish import serving_stopped
    async with SessionLocal() as db:
        t = await db.get(AbdmHiTransfer, transfer_id)
        artefact = await db.get(AbdmConsentArtefact, t.consent_artefact_id)
        facts = {"transaction_id": t.transaction_id, "consent_id": t.consent_id,
                 "push_url": crypto.decrypt(t.push_url_encrypted), "hiu_key": crypto.decrypt(t.hiu_key_encrypted),
                 "hiu_nonce": t.hiu_nonce, "lab_id": t.lab_member_id}
        from app.members.models import Member
        facts["facility_id"] = (await db.get(Member, t.lab_member_id)).hfr_id
        ours = fidelius.generate_key_material()
        facts["ours"] = ours
        entries, items = [], []
        for c in artefact.care_contexts:
            ref = c["care_context_reference"]
            cc = (await db.execute(select(AbdmCareContext).where(
                AbdmCareContext.reference == ref, AbdmCareContext.lab_member_id == t.lab_member_id,
                AbdmCareContext.state == CareContextState.LINKED))).scalar_one_or_none()
            if cc is None or (artefact.patient_abha_address_digest is not None and cc.abha_address_digest is not None
                              and artefact.patient_abha_address_digest not in crypto.lookup_digests(
                                  crypto.decrypt(cc.abha_address_encrypted), purpose="abha_address")):
                items.append((ref, HiItemStatus.ERRORED, HiItemReason.NOT_OURS, []))
                continue
            if await serving_stopped(db, cc.id):
                items.append((ref, HiItemStatus.ERRORED, HiItemReason.DECLINED, []))
                continue
            bundles = await bundles_for_care_context(db, cc, date_from=t.date_from, date_to=t.date_to)
            if not bundles:
                items.append((ref, HiItemStatus.ERRORED, HiItemReason.NO_CURRENT_REPORT, []))
                continue
            for _root, plain in bundles:
                entries.append({"content": fidelius.encrypt(plain, ours=ours, peer_public_key_b64=facts["hiu_key"],
                                                            peer_nonce_b64=facts["hiu_nonce"]),
                                "media": "application/fhir+json", "checksum": fidelius.checksum(plain),
                                "careContextReference": ref})
            items.append((ref, HiItemStatus.DELIVERED, None, [root for root, _p in bundles]))
        facts["expiry"] = t.hiu_key_expiry
        return facts, entries, items


def _key_material(ours: fidelius.KeyMaterial, expiry: datetime | None) -> dict:
    from app.abdm.headers import format_timestamp
    return {"cryptoAlg": "ECDH", "curve": "Curve25519",
            "dhPublicKey": {"expiry": format_timestamp(expiry or datetime.now(timezone.utc)),
                            "parameters": "Curve25519/32byte random key", "keyValue": ours.public_key_b64},
            "nonce": ours.nonce_b64}


async def _finish(transfer_id: uuid.UUID, attempts: int, facts: dict, items: list, ok: bool) -> None:
    """Items (append-only), the HI_NOTIFY row and the final status, in one fenced transaction. When the push failed,
    every care context that would have been delivered is ERRORED PUSH_FAILED."""
    from app.abdm.headers import format_timestamp
    from app.abdm.ledger import queue_call
    final = [(r, s, why, roots) if ok or s != HiItemStatus.DELIVERED else
             (r, HiItemStatus.ERRORED, HiItemReason.PUSH_FAILED, []) for r, s, why, roots in items]
    async with SessionLocal() as db, db.begin():
        for ref, status, reason, roots in final:
            db.add(AbdmHiTransferItem(transfer_id=transfer_id, care_context_reference=ref, hi_status=status,
                                      reason=reason, root_report_ids=roots))
        notify = await queue_call(db, Op.HI_NOTIFY, {"notification": {
            "consentId": facts["consent_id"], "transactionId": facts["transaction_id"],
            "doneAt": format_timestamp(datetime.now(timezone.utc)),
            "notifier": {"type": "HIP", "id": facts["facility_id"]},
            "statusNotification": {
                "sessionStatus": "TRANSFERRED" if ok else "FAILED", "hipId": facts["facility_id"],
                "statusResponses": [{"careContextReference": r, "hiStatus": s.value,
                                     "description": why.value if why else "OK"} for r, s, why, _x in final]}}},
            facility_id=facts["facility_id"])
        await db.execute(_fenced(transfer_id, attempts).values(
            status=TransferStatus.TRANSFERRED if ok else TransferStatus.FAILED, finished_at=func.now(),
            leased_until=None, notify_request_id=notify.id))


async def _basic_facts(transfer_id: uuid.UUID) -> tuple[dict, list]:
    """What a FAILED notify needs, without building anything (used when the deadline passed before the work)."""
    from app.members.models import Member
    async with SessionLocal() as db:
        t = await db.get(AbdmHiTransfer, transfer_id)
        artefact = await db.get(AbdmConsentArtefact, t.consent_artefact_id)
        facts = {"transaction_id": t.transaction_id, "consent_id": t.consent_id,
                 "facility_id": (await db.get(Member, t.lab_member_id)).hfr_id}
        items = [(c["care_context_reference"], HiItemStatus.ERRORED, HiItemReason.PUSH_FAILED, [])
                 for c in artefact.care_contexts]
        return facts, items


async def _process(transfer_id: uuid.UUID, attempts: int) -> None:
    if await _past_deadline(transfer_id):
        await _finish(transfer_id, attempts, *await _basic_facts(transfer_id), ok=False)
        return
    facts, entries, items = await _prepare(transfer_id)
    sizes = [len(p) for p in fidelius.paginate([e["content"].encode() for e in entries],
                                               int(get_settings().ABDM_TRANSFER_MAX_PAGE_BYTES))]
    pages, start = [], 0
    for n in sizes:
        pages.append(entries[start:start + n])
        start += n
    async with SessionLocal() as db, db.begin():
        await db.execute(_fenced(transfer_id, attempts).values(pages_total=func.coalesce(
            AbdmHiTransfer.pages_total, len(pages))))
    key_material = _key_material(facts["ours"], facts["expiry"])
    for number, page in enumerate(pages, start=1):
        if await _past_deadline(transfer_id):
            logger.warning("abdm transfer %s stopped at its deadline (page %d of %d)", transfer_id, number, len(pages))
            await _finish(transfer_id, attempts, facts, items, ok=False)
            return
        try:
            await push_page(facts["push_url"], {"pageNumber": number, "pageCount": len(pages),
                                                "transactionId": facts["transaction_id"], "entries": page,
                                                "keyMaterial": key_material})
        except PushFailed as failed:
            logger.warning("abdm transfer %s page %d refused or failed: %s", transfer_id, number, failed.code)
            await _finish(transfer_id, attempts, facts, items, ok=False)
            return
        async with SessionLocal() as db, db.begin():
            await db.execute(_fenced(transfer_id, attempts).values(
                pages_sent=func.greatest(AbdmHiTransfer.pages_sent, number)))
    await _finish(transfer_id, attempts, facts, items, ok=True)


async def run_once(limit: int = 2) -> int:
    from app.errors import describe_exception
    done = 0
    for _ in range(limit):
        claimed = await _claim()
        if claimed is None:
            break
        done += 1
        try:
            await _process(*claimed)
        except Exception as exc:
            logger.error("abdm transfer %s failed: %s", claimed[0], describe_exception(exc))
    return done
