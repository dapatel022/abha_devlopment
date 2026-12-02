"""Requests for records and the encrypted transfer (P6-19, P6-20, P6-21, P6-27; Task A10; review round 1).

★ VALIDATED, NEVER TRIMMED (P6-19): an unknown artefact (after the reorder wait), one not GRANTED or expired, a date
  range outside the artefact's, an expired or unreadable HIU key, an artefact for another HIP or without a readable
  patient, no ``DiagnosticReport`` — refused on ``hip/on-request``; nothing is pushed. The same transaction id again is
  answered again with the first outcome (data M-7), never a second transfer.
★ RE-CHECKED BEFORE EVERY PAGE (review round 1, P-9 — DONT-DO #37 at the push): at every pick-up (a lapsed lease
  included) and immediately before EACH page, under the transfer's row lock: the artefact is GRANTED and not expired,
  the deadline has not passed, the lab is still served, and the page's care context still passes the shared gate's
  agreement and binding (``publish.serving_reason``). Any failure stops the transfer: no further push, a FAILED notify
  that names the reason. A REVOKED / EXPIRED notice cancels the consent's queued and in-flight transfers in its own
  transaction (``cancel_for_consent``).
★ ONE ENTRY PER PAGE, A FRESH KEY PAIR AND NONCE PER PAGE (review round 1, P-11): no AES-GCM key and IV pair is ever
  used twice (the HIU reads ``keyMaterial`` per page — whether every HIU accepts per-page key material is UNCONFIRMED,
  Part B B5). Each entry: Fidelius-encrypted canonical FHIR JSON + MD5 checksum of the plaintext. The push goes through
  the egress checks (pinned address, no redirects, one deadline per page, the body never read); the whole job within
  ABDM_TRANSFER_DEADLINE_MINUTES of receipt, else FAILED. ``dataPushUrl`` encrypted; only its host in rows and logs.
★ Served only: care contexts in the artefact AND ours at that lab AND LINKED AND bound to the artefact's patient (fail
  closed: no readable patient → nothing), whose order still passes the gate (OD6-7), and only CURRENT reports older than
  the quiet period (P-4). The PDFs are read with no database transaction open (data M-1).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import uuid
from dataclasses import dataclass, field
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
#: The consent ``frequency`` units we read (UNCONFIRMED: B5) — seconds per unit.
FREQUENCY_UNITS = {"HOUR": 3600, "DAY": 86_400, "WEEK": 604_800, "MONTH": 2_592_000, "YEAR": 31_536_000}


class PushFailed(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class LeaseLost(Exception):
    """A fenced update matched no row: another worker owns the transfer, or a revocation finished it."""


# ------------------------------------------------------------------------------------------------ the request
async def _on_request(db: AsyncSession, row: AbdmCallback, facility_id: str, txn: str, error: tuple[str, str] | None
                      ) -> None:
    from app.abdm import shapes
    from app.abdm.ledger import queue_call
    await queue_call(db, Op.HI_ON_REQUEST, shapes.hi_on_request(row.request_id, transaction_id=txn, error=error),
                     facility_id=facility_id)


def _key_readable(key_b64: object, nonce_b64: object) -> bool:
    """Security minor M-2: the HIU's key decodes to a Curve25519 public key and its nonce to 32 bytes."""
    if not isinstance(key_b64, str) or not isinstance(nonce_b64, str):
        return False
    try:
        fidelius._peer_public(key_b64)
        return len(base64.b64decode(nonce_b64, validate=True)) == fidelius.NONCE_BYTES
    except (ValueError, TypeError):
        return False


async def _frequency_refusal(db: AsyncSession, artefact: AbdmConsentArtefact) -> tuple[str, str] | None:
    """Security minor (owner Q3): only with ABDM_ENFORCE_CONSENT_FREQUENCY. At most ``1 + repeats`` accepted requests
    per ``value`` × ``unit`` window (our reading — UNCONFIRMED until B5); an unreadable frequency is refused."""
    if not get_settings().ABDM_ENFORCE_CONSENT_FREQUENCY:
        return None
    f = artefact.frequency or {}
    unit = FREQUENCY_UNITS.get(str(f.get("unit") or "").upper())
    value, repeats = f.get("value"), f.get("repeats", 0)
    if (unit is None or not isinstance(value, int) or isinstance(value, bool) or value <= 0
            or not isinstance(repeats, int) or isinstance(repeats, bool) or repeats < 0):
        return "FREQUENCY_UNKNOWN", "The consent's frequency cannot be read"
    used = (await db.execute(text(
        "SELECT count(*) FROM abdm_hi_transfers WHERE consent_id = :c AND status <> 'REFUSED' "
        "AND created_at > now() - make_interval(secs => :s)"), {"c": artefact.consent_id, "s": unit * value})
    ).scalar_one()
    if used >= 1 + repeats:
        return "FREQUENCY_EXCEEDED", "The consent's frequency allows no more requests in this window"
    return None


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
    if artefact.patient_abha_address_digest is None:
        # Review round 1 (P-10): fail closed — an artefact whose patient we cannot read serves nothing.
        return "PATIENT_UNKNOWN", "The consent names no patient we can read"
    if "DiagnosticReport" not in (artefact.hi_types or []):
        return "HI_TYPE_NOT_SERVED", "This HIP serves DiagnosticReport only"
    if (date_from is None or date_to is None or artefact.date_from is None or artefact.date_to is None
            or date_from < artefact.date_from or date_to > artefact.date_to or date_from > date_to):
        return OUTSIDE_RANGE, "The requested date range is not inside the consent's"
    now = (await db.execute(text("SELECT now()"))).scalar_one()
    if key_expiry is None or key_expiry <= now:
        return "KEY_EXPIRED", "The HIU key material has expired"
    if not artefact.signature_verified:
        # Review round 2 (Q-14 — B8): an artefact whose signature did not verify is stored, never served.
        return "CONSENT_UNVERIFIED", "The consent artefact's signature could not be verified"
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
    earlier = (await db.execute(select(AbdmHiTransfer.status, AbdmHiTransfer.refuse_code).where(
        AbdmHiTransfer.transaction_id == txn))).first()
    if earlier is not None:
        # Data M-7: the same request again — our first answer may have been lost. Answer again with the first outcome;
        # never a second transfer.
        refused = earlier.status == TransferStatus.REFUSED
        await _on_request(db, row, lab.hfr_id, txn,
                          (earlier.refuse_code, "This request was refused") if refused else None)
        return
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
    if error is None and not _key_readable(dh.get("keyValue"), km.get("nonce")):
        error = ("BAD_KEY", "The HIU key material cannot be read")          # refused once, never re-queued
    if error is None:
        error = await _frequency_refusal(db, artefact)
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
        # A transfer whose worker died mid-push goes back to the queue (its lease expired); it is re-checked at once.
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


_LOST = "LOST"


async def _transfer_stop(db: AsyncSession, t: AbdmHiTransfer | None, attempts: int) -> HiItemReason | str | None:
    """The transfer-level checks (caller holds the row lock): _LOST, a reason to stop, or None."""
    from app.abdm.readiness import lab_served
    if t is None or t.status != TransferStatus.PUSHING or t.attempts != attempts:
        return _LOST
    state = await artefact_state(db, t.consent_id)
    if state.status == "REVOKED":
        return HiItemReason.CONSENT_REVOKED
    if state.status != "GRANTED" or not state.usable:
        return HiItemReason.CONSENT_EXPIRED
    artefact = await db.get(AbdmConsentArtefact, t.consent_artefact_id) if t.consent_artefact_id else None
    if artefact is None or not artefact.signature_verified:
        return HiItemReason.NOT_OURS                     # Q-14: never served on an unverified artefact
    if await _past_deadline(t.id):
        return HiItemReason.DEADLINE_PASSED
    if not await lab_served(db, t.lab_member_id):
        return HiItemReason.LAB_NOT_SERVED
    return None


_SKIP = "SKIP"


async def _report_current(db: AsyncSession, entry: _Entry) -> bool:
    """Review round 2 (Q-13, security I-1): the page's report is still the CURRENT version — not withdrawn (a wrong
    patient!), not superseded by a correction. An entered-in-error page (ABDM_WITHDRAWN_SERVE) stays a withdrawal."""
    from app.results.models import OrderReport
    row = (await db.execute(select(OrderReport.superseded_at, OrderReport.withdrawn_at).where(
        OrderReport.id == entry.report_id))).first()
    if row is None or row.superseded_at is not None:
        return False
    return (row.withdrawn_at is not None) if entry.entered_in_error else row.withdrawn_at is None


async def _check(transfer_id: uuid.UUID, attempts: int, entry: _Entry | None = None) -> HiItemReason | str | None:
    """P-9: under the transfer's row lock (a revocation's cancel waits for it, or it for the cancel), the transfer- and
    care-context-level checks, and (review round 2, Q-13) whether THIS page's report is still current — ``_SKIP`` when
    it is not: that page is never pushed, the rest go on. On success the lease is renewed (data M-2)."""
    from app.abdm.publish import serving_reason
    async with SessionLocal() as db, db.begin():
        t = (await db.execute(select(AbdmHiTransfer).where(AbdmHiTransfer.id == transfer_id).with_for_update())
             ).scalar_one_or_none()
        stop = await _transfer_stop(db, t, attempts)
        if stop is None and entry is not None:
            stop = await serving_reason(db, await db.get(AbdmCareContext, entry.care_context_id))
            if stop is None and not await _report_current(db, entry):
                stop = _SKIP
        if stop is None or stop == _SKIP:
            await db.execute(_fenced(transfer_id, attempts).values(
                leased_until=func.now() + text(f"interval '{LEASE_SECONDS} seconds'")))
        return stop


@dataclass
class _Entry:
    ref: str
    care_context_id: uuid.UUID
    root_id: uuid.UUID
    plain: bytes = field(repr=False)
    #: Review round 2 (Q-13): the report this page carries (re-checked before its push).
    report_id: uuid.UUID | None = None
    entered_in_error: bool = False


@dataclass
class _Plan:
    facts: dict
    #: care context reference → (status, reason, roots) for those refused before anything is pushed
    refused: dict = field(default_factory=dict)
    #: care context reference → its entries, in order
    entries: list[_Entry] = field(default_factory=list)


async def _prepare(transfer_id: uuid.UUID) -> _Plan:
    """Phase 1 reads rows in ONE short session (no PDF); phase 2 reads the PDFs and builds the bundles with no
    transaction open (data M-1)."""
    from app.abdm.bundles import plan_care_context, render
    from app.abdm.publish import serving_reason
    from app.members.models import Member
    minutes = int(get_settings().ABDM_LINK_QUIET_MINUTES)
    planned: list[tuple[str, uuid.UUID, list]] = []
    async with SessionLocal() as db:
        t = await db.get(AbdmHiTransfer, transfer_id)
        artefact = await db.get(AbdmConsentArtefact, t.consent_artefact_id)
        plan = _Plan(facts={"transaction_id": t.transaction_id, "consent_id": t.consent_id,
                            "push_url": crypto.decrypt(t.push_url_encrypted),
                            "hiu_key": crypto.decrypt(t.hiu_key_encrypted), "hiu_nonce": t.hiu_nonce,
                            "lab_id": t.lab_member_id, "expiry": t.hiu_key_expiry, "pages_total": t.pages_total,
                            "facility_id": (await db.get(Member, t.lab_member_id)).hfr_id,
                            "refs": [c["care_context_reference"] for c in artefact.care_contexts]})
        ready_before = (await db.execute(text("SELECT now() - make_interval(mins => :m)"), {"m": max(minutes, 0)})
                        ).scalar_one() if minutes > 0 else None
        for c in artefact.care_contexts:
            ref = c["care_context_reference"]
            cc = (await db.execute(select(AbdmCareContext).where(
                AbdmCareContext.reference == ref, AbdmCareContext.lab_member_id == t.lab_member_id,
                AbdmCareContext.state == CareContextState.LINKED))).scalar_one_or_none()
            # P-10: fail closed — the artefact's patient must be readable AND equal the address this care context is
            # bound to.
            if (cc is None or artefact.patient_abha_address_digest is None or cc.abha_address_encrypted is None
                    or artefact.patient_abha_address_digest not in crypto.lookup_digests(
                        crypto.decrypt(cc.abha_address_encrypted), purpose="abha_address")):
                plan.refused[ref] = (HiItemStatus.ERRORED, HiItemReason.NOT_OURS, [])
                continue
            reason = await serving_reason(db, cc)
            if reason is not None:
                plan.refused[ref] = (HiItemStatus.ERRORED, reason, [])
                continue
            items, held = await plan_care_context(db, cc, date_from=t.date_from, date_to=t.date_to,
                                                  ready_before=ready_before)
            if not items:
                plan.refused[ref] = (HiItemStatus.ERRORED, HiItemReason.NOT_YET_AVAILABLE if held
                                     else HiItemReason.NO_CURRENT_REPORT, [])
                continue
            planned.append((ref, cc.id, items))
    for ref, cc_id, items in planned:                     # no session: the PDFs are streamed here
        for item, (root, plain) in zip(items, await render(items), strict=True):
            plan.entries.append(_Entry(ref, cc_id, root, plain, report_id=item.bundle_input.report_id,
                                       entered_in_error=item.bundle_input.entered_in_error))
    return plan


def _key_material(ours: fidelius.KeyMaterial, expiry: datetime | None) -> dict:
    from app.abdm import shapes
    from app.abdm.headers import format_timestamp
    return shapes.key_material(public_key_b64=ours.public_key_b64, nonce_b64=ours.nonce_b64,
                               expiry=format_timestamp(expiry or datetime.now(timezone.utc)))


def _page(plan: _Plan, number: int, total: int, entry: _Entry) -> dict:
    """P-11: a FRESH key pair and nonce for this page (one entry): no key and IV pair is ever used twice."""
    from app.abdm import shapes
    ours = fidelius.generate_key_material()
    f = plan.facts
    content = fidelius.encrypt(entry.plain, ours=ours, peer_public_key_b64=f["hiu_key"], peer_nonce_b64=f["hiu_nonce"])
    return shapes.push_page(number=number, total=total, transaction_id=f["transaction_id"],
                            entries=[shapes.push_entry(content=content, checksum=fidelius.checksum(entry.plain),
                                                       reference=entry.ref)],
                            keys=_key_material(ours, f["expiry"]))


def _outcomes(plan: _Plan, sent: int, stop: HiItemReason | None, skipped: frozenset = frozenset()) -> list[tuple]:
    """Per care context of the artefact: refused ones keep their reason; one whose pages ALL went is DELIVERED; one
    whose pages were all reached but some SKIPPED (review round 2, Q-13: the report was withdrawn or corrected
    meanwhile) is ERRORED REPORT_NOT_CURRENT naming the roots that did go; any other is ERRORED with ``stop`` (the
    transfer ended early). Order: the artefact's."""
    by_ref: dict[str, list[_Entry]] = {}
    for e in plan.entries:
        by_ref.setdefault(e.ref, []).append(e)
    positions = {id(e): n for n, e in enumerate(plan.entries, start=1)}
    out = []
    for ref in plan.facts["refs"]:
        if ref in plan.refused:
            out.append((ref, *plan.refused[ref]))
            continue
        mine = by_ref.get(ref, [])
        if mine and all(positions[id(e)] <= sent for e in mine):
            went = [e for e in mine if positions[id(e)] not in skipped]
            if len(went) == len(mine):
                out.append((ref, HiItemStatus.DELIVERED, None, list(dict.fromkeys(e.root_id for e in mine))))
            else:
                out.append((ref, HiItemStatus.ERRORED, HiItemReason.REPORT_NOT_CURRENT,
                            list(dict.fromkeys(e.root_id for e in went))))
        else:
            out.append((ref, HiItemStatus.ERRORED, stop or HiItemReason.PUSH_FAILED, []))
    return out


#: Review round 2 (security M-6): the HIU (a doctor's or an insurer's system) is never told the PATIENT's own decision —
#: a "no", or an answer that no longer counts, is "not available" to it; our own items keep the true reason.
NEUTRAL_TO_HIU = {HiItemReason.DECLINED: "NOT_AVAILABLE", HiItemReason.NOT_AGREED: "NOT_AVAILABLE"}


def _notify_body(facts: dict, items: list[tuple], ok: bool) -> dict:
    from app.abdm import shapes
    from app.abdm.headers import format_timestamp
    return shapes.hi_notify(consent_id=facts["consent_id"], transaction_id=facts["transaction_id"],
                            done_at=format_timestamp(datetime.now(timezone.utc)), hip_id=facts["facility_id"], ok=ok,
                            statuses=[(r, s.value, NEUTRAL_TO_HIU.get(why, why.value) if why else "OK")
                                      for r, s, why, _x in items])


async def _finish(transfer_id: uuid.UUID, attempts: int, facts: dict, items: list, ok: bool) -> None:
    """Items (append-only), the HI_NOTIFY row and the final status, in one FENCED transaction: if the fence matches no
    row (the lease was lost, or a revocation finished the transfer) NOTHING is written (data M-2) — LeaseLost."""
    from app.abdm.ledger import queue_call
    async with SessionLocal() as db, db.begin():
        for ref, status, reason, roots in items:
            db.add(AbdmHiTransferItem(transfer_id=transfer_id, care_context_reference=ref, hi_status=status,
                                      reason=reason, root_report_ids=roots))
        notify = await queue_call(db, Op.HI_NOTIFY, _notify_body(facts, items, ok), facility_id=facts["facility_id"])
        result = await db.execute(_fenced(transfer_id, attempts).values(
            status=TransferStatus.TRANSFERRED if ok else TransferStatus.FAILED, finished_at=func.now(),
            leased_until=None, notify_request_id=notify.id))
        if result.rowcount != 1:
            raise LeaseLost(str(transfer_id))


async def _basic_facts(transfer_id: uuid.UUID) -> tuple[dict, list[str]]:
    """What a FAILED notify needs, without building anything (a stop before any page)."""
    from app.members.models import Member
    async with SessionLocal() as db:
        t = await db.get(AbdmHiTransfer, transfer_id)
        artefact = await db.get(AbdmConsentArtefact, t.consent_artefact_id)
        facts = {"transaction_id": t.transaction_id, "consent_id": t.consent_id,
                 "facility_id": (await db.get(Member, t.lab_member_id)).hfr_id}
        return facts, [c["care_context_reference"] for c in artefact.care_contexts]


async def _stop_now(transfer_id: uuid.UUID, attempts: int, reason: HiItemReason) -> None:
    facts, refs = await _basic_facts(transfer_id)
    await _finish(transfer_id, attempts, facts, [(r, HiItemStatus.ERRORED, reason, []) for r in refs], ok=False)


async def _process(transfer_id: uuid.UUID, attempts: int) -> None:
    stop = await _check(transfer_id, attempts)                      # P-9: at pick-up (a lapsed lease included)
    if stop == _LOST:
        return
    if stop is not None:
        logger.info("abdm transfer %s stopped before any page: %s", transfer_id, stop.value)
        await _stop_now(transfer_id, attempts, stop)
        return
    plan = await _prepare(transfer_id)
    total = len(plan.entries)                                       # P-11: one entry per page
    limit = int(get_settings().ABDM_TRANSFER_MAX_PAGE_BYTES)
    if plan.facts["pages_total"] is not None and plan.facts["pages_total"] != total:
        # Data M-8: a re-push must send what the first attempt announced; the content changed meanwhile.
        logger.warning("abdm transfer %s: page count changed on a re-push", transfer_id)
        await _finish(transfer_id, attempts, plan.facts, _outcomes(plan, 0, HiItemReason.CONTENT_CHANGED), ok=False)
        return
    async with SessionLocal() as db, db.begin():
        result = await db.execute(_fenced(transfer_id, attempts).values(pages_total=func.coalesce(
            AbdmHiTransfer.pages_total, total)))
        if result.rowcount != 1:
            return
    skipped: set[int] = set()
    for number, entry in enumerate(plan.entries, start=1):
        body = _page(plan, number, total, entry)        # data M-5: build the page FIRST, then check, then push
        stop = await _check(transfer_id, attempts, entry)                   # P-9: immediately before EACH page
        if stop == _LOST:
            logger.info("abdm transfer %s ended elsewhere before page %d", transfer_id, number)
            return
        if stop == _SKIP:
            # Q-13: this page's report was withdrawn or corrected meanwhile — never pushed; the notify says why.
            logger.info("abdm transfer %s page %d skipped: its report is no longer current", transfer_id, number)
            skipped.add(number)
            continue
        if stop is not None:
            logger.info("abdm transfer %s stopped before page %d of %d: %s", transfer_id, number, total, stop.value)
            await _finish(transfer_id, attempts, plan.facts, _outcomes(plan, number - 1, stop, frozenset(skipped)),
                          ok=False)
            return
        if len(json.dumps(body, separators=(",", ":"))) > limit:
            logger.warning("abdm transfer %s page %d is larger than the page limit (sent alone)", transfer_id, number)
        try:
            await push_page(plan.facts["push_url"], body)
        except PushFailed as failed:
            logger.warning("abdm transfer %s page %d refused or failed: %s", transfer_id, number, failed.code)
            await _finish(transfer_id, attempts, plan.facts, _outcomes(plan, number - 1, HiItemReason.PUSH_FAILED,
                                                                       frozenset(skipped)), ok=False)
            return
        async with SessionLocal() as db, db.begin():
            result = await db.execute(_fenced(transfer_id, attempts).values(
                pages_sent=func.greatest(AbdmHiTransfer.pages_sent, number)))
            if result.rowcount != 1:
                return
    # Review round 3 (security M-4): TRANSFERRED only when at least one page went; otherwise FAILED, each item saying why.
    await _finish(transfer_id, attempts, plan.facts, _outcomes(plan, total, None, frozenset(skipped)),
                  ok=total - len(skipped) > 0)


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
        except LeaseLost:
            logger.info("abdm transfer %s: finished elsewhere (lease lost); nothing written", claimed[0])
        except Exception as exc:
            logger.error("abdm transfer %s failed: %s", claimed[0], describe_exception(exc))
    return done


# ------------------------------------------------------------------------------------------------ revocation
async def cancel_for_care_contexts(db: AsyncSession, references: list[str]) -> int:
    """Review round 3 (S-1): the operator marked these care contexts WRONG_PATIENT — every QUEUED or PUSHING transfer
    whose artefact covers one is cancelled in the mark's own transaction (FAILED, every item ERRORED NOT_OURS, one
    HI_NOTIFY); a worker mid-push finds its fence gone. Returns how many."""
    if not references:
        return 0
    wanted = set(references)
    ids = []
    for t in (await db.execute(select(AbdmHiTransfer).where(
            AbdmHiTransfer.status.in_((TransferStatus.QUEUED, TransferStatus.PUSHING))))).scalars():
        artefact = await db.get(AbdmConsentArtefact, t.consent_artefact_id) if t.consent_artefact_id else None
        if artefact is not None and wanted & {c["care_context_reference"] for c in artefact.care_contexts}:
            ids.append(t.id)
    return await _cancel(db, ids, HiItemReason.NOT_OURS)


async def cancel_for_consent(db: AsyncSession, consent_id: str, reason: HiItemReason) -> int:
    """P-9: a REVOKED / EXPIRED notice cancels the consent's QUEUED and PUSHING transfers IN THE NOTICE'S OWN
    TRANSACTION: FAILED, every care context of the artefact ERRORED with the reason, one HI_NOTIFY. A worker mid-push
    finds its fence gone before its next page and stops (it writes nothing more). Returns how many were cancelled."""
    ids = (await db.execute(select(AbdmHiTransfer.id).where(
        AbdmHiTransfer.consent_id == consent_id,
        AbdmHiTransfer.status.in_((TransferStatus.QUEUED, TransferStatus.PUSHING))))).scalars().all()
    return await _cancel(db, list(ids), reason)


async def _cancel(db: AsyncSession, ids: list, reason: HiItemReason) -> int:
    from app.abdm.ledger import queue_call
    from app.members.models import Member
    if not ids:
        return 0
    rows = (await db.execute(select(AbdmHiTransfer).where(
        AbdmHiTransfer.id.in_(ids), AbdmHiTransfer.status.in_((TransferStatus.QUEUED, TransferStatus.PUSHING)))
        .order_by(AbdmHiTransfer.created_at).with_for_update())).scalars().all()
    for t in rows:
        artefact = await db.get(AbdmConsentArtefact, t.consent_artefact_id) if t.consent_artefact_id else None
        refs = [c["care_context_reference"] for c in (artefact.care_contexts if artefact else [])]
        items = [(r, HiItemStatus.ERRORED, reason, []) for r in refs]
        facts = {"transaction_id": t.transaction_id, "consent_id": t.consent_id,
                 "facility_id": (await db.get(Member, t.lab_member_id)).hfr_id}
        for ref, status, why, roots in items:
            db.add(AbdmHiTransferItem(transfer_id=t.id, care_context_reference=ref, hi_status=status, reason=why,
                                      root_report_ids=roots))
        notify = await queue_call(db, Op.HI_NOTIFY, _notify_body(facts, items, False),
                                  facility_id=facts["facility_id"])
        await db.execute(update(AbdmHiTransfer).where(AbdmHiTransfer.id == t.id).values(
            status=TransferStatus.FAILED, finished_at=func.now(), leased_until=None, notify_request_id=notify.id))
    return len(rows)
