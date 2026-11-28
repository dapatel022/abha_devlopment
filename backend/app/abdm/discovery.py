"""User-initiated discovery and OTP linking (P6-24, OD6-3; Task A11).

★ STRICT matcher over this lab's orders that have a current report and whose latest answer the discovery policy
  allows: (a) the order's VERIFIED ABHA address equals the request's, or (b) ALL of: the verified mobile's digest equals
  the order's phone digest, the normalised full name, the gender and the year of birth equal the order's (an order with
  only an age never matches by demographics). An ABHA number on both sides must be equal.
★ NO ORACLE: "no such patient" and "matched but declined / not allowed" give the SAME no-match answer.
★ LATE IS WORSE THAN NONE: a DISCOVER processed (or an ON_DISCOVER about to be sent) after
  ABDM_DISCOVERY_BUDGET_SECONDS is dropped (LATE / DROPPED_BY_GATE).
★ Link init texts an OTP to the ORDER's phone (``OtpPurpose.ABDM_LINK``, the ``ABDM_LINK_OTP`` text, ORDER_ACCESS's
  limits as its own group); link confirm with the right code stores a ``DISCOVERY_LINK`` verification with the request's
  ABHA address, under STRICT_UNLESS_DECLINED an AGREED answer through ``ABDM_PHR_LINK``, and the care context LINKED —
  the PHR-initiated link IS the link (no LINK_CARE_CONTEXT call) — then a publication per current chain.
"""

from __future__ import annotations

import json
import unicodedata
import uuid
from dataclasses import dataclass

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm import policy
from app.abdm.inbox import Drop, register_callback
from app.abdm.models import (
    AbdmCallback,
    AbdmCareContext,
    AbdmCareContextEvent,
    AbdmDropReason,
    AbdmPatientRef,
    AbdmRequest,
    AbhaVerification,
    CareContextEventKind,
    CareContextState,
    VerificationMethod,
)
from app.abdm.operations import CallbackKind, Op
from app.config import get_settings
from app.members.models import Member
from app.security import contacts, crypto

#: The "no match" error — its code is UNCONFIRMED (not in the research; Part B, B3 confirms). The SAME body for "no
#: such patient" and "matched but not allowed" (no oracle).
NO_MATCH = {"code": "ABDM-1010", "message": "No matching records found"}
LINK_REFUSED = {"code": "ABDM-1011", "message": "The link could not be completed"}      # UNCONFIRMED code (B3)
GENDER = {"F": "FEMALE", "M": "MALE", "O": "OTHER", "FEMALE": "FEMALE", "MALE": "MALE", "OTHER": "OTHER"}


@dataclass
class DiscoverRequest:
    abha_address: str
    name: str
    gender: str
    year_of_birth: int | None
    verified_mobile: str | None
    abha_number: str | None

    @classmethod
    def parse(cls, body: dict) -> DiscoverRequest:
        from app.abdm.abha_ids import normalise_abha_address
        p = body.get("patient") or {}
        ids = {str(i.get("type")): str(i.get("value") or "") for i in p.get("verifiedIdentifiers") or []
               if isinstance(i, dict)}
        try:
            address = normalise_abha_address(str(p.get("id") or ""))
        except ValueError:
            address = ""
        year = p.get("yearOfBirth")
        return cls(abha_address=address, name=str(p.get("name") or ""), gender=str(p.get("gender") or "").upper(),
                   year_of_birth=year if isinstance(year, int) and not isinstance(year, bool) and year > 0 else None,
                   verified_mobile=ids.get("MOBILE") or None, abha_number=ids.get("ABHA_NUMBER") or None)


def normalise_name(name: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def _mobile_digests(mobile: str | None) -> list[str]:
    if not mobile:
        return []
    digits = "".join(ch for ch in mobile if ch.isdigit())
    if len(digits) == 10:
        digits = "91" + digits
    try:
        return contacts.phone_digests(contacts.normalise_phone("+" + digits))
    except Exception:
        return []


def _abha_digits(value: str) -> str:
    return "".join(ch for ch in value if ch.isdigit())


async def _allowed(db: AsyncSession, order) -> bool:
    """Review C-9: the SAME gate as publishing (policy.order_allowed): the decision, its channel and the adult-relative
    rule — for match, link init and link confirm alike."""
    return await policy.order_allowed(db, order, gate="discovery")


async def match(db: AsyncSession, lab: Member, req: DiscoverRequest) -> list[AbdmCareContext]:
    """P6-24. Creates a care context (unlinked, no address yet) for each matched order that has none."""
    from app.abdm.models import LabAbdmProfile
    from app.abdm.policy import care_context_display
    from app.abdm.publish import current_roots, opaque_reference
    from app.abdm.verification import latest_verification
    from app.orders.models import Order
    if get_settings().ABDM_DISCOVERY_POLICY == "OFF" or not req.abha_address:
        return []
    address_digests = set(crypto.lookup_digests(req.abha_address, purpose="abha_address"))
    mobiles = set(_mobile_digests(req.verified_mobile))
    name = normalise_name(req.name)
    sex = GENDER.get(req.gender)
    number_digests = set(crypto.lookup_digests(_abha_digits(req.abha_number), purpose="abha")) \
        if req.abha_number else set()
    orders = (await db.execute(select(Order).where(Order.lab_member_id == lab.id).order_by(Order.created_at))
              ).scalars().all()
    matched = []
    for order in orders:
        if not await current_roots(db, order.id, lab.id) or not await _allowed(db, order):
            continue
        if number_digests and order.abha_digest and order.abha_digest not in number_digests:
            continue
        verification = await latest_verification(db, order.id)
        by_address = verification is not None and verification.abha_address_digest in address_digests
        by_demographics = (bool(mobiles) and order.phone_digest in mobiles and bool(name)
                           and normalise_name(order.patient_name) == name and sex == order.patient_sex.value
                           and order.patient_birth_date is not None and req.year_of_birth is not None
                           and order.patient_birth_date.year == req.year_of_birth)
        if by_address or by_demographics:
            matched.append(order)
    out = []
    profile = await db.get(LabAbdmProfile, lab.id)
    for order in matched:
        cc = (await db.execute(select(AbdmCareContext).where(
            AbdmCareContext.order_id == order.id, AbdmCareContext.lab_member_id == lab.id))).scalar_one_or_none()
        if cc is None:
            from app.results.models import OrderReport
            first = (await db.execute(select(func.min(OrderReport.created_at)).where(
                OrderReport.order_id == order.id, OrderReport.lab_member_id == lab.id))).scalar_one()
            cc = AbdmCareContext(order_id=order.id, lab_member_id=lab.id, reference=opaque_reference(),
                                 display=care_context_display(profile.hip_name if profile else "Lab", first),
                                 state=CareContextState.PENDING_LINK)    # no address yet (the database's rule)
            db.add(cc)
            await db.flush()
        out.append(cc)
    return out


async def patient_ref(db: AsyncSession, lab: Member, address: str) -> AbdmPatientRef:
    from sqlalchemy.dialects.postgresql import insert

    from app.abdm.publish import opaque_reference
    digests = crypto.lookup_digests(address, purpose="abha_address")
    q = select(AbdmPatientRef).where(AbdmPatientRef.lab_member_id == lab.id,
                                     AbdmPatientRef.abha_address_digest.in_(digests))
    ref = (await db.execute(q)).scalar_one_or_none()
    if ref is None:
        hf, ef = contacts.current_fingerprints()
        await db.execute(insert(AbdmPatientRef).values(
            lab_member_id=lab.id, abha_address_digest=crypto.lookup_digest(address, purpose="abha_address"),
            abha_address_encrypted=crypto.encrypt(address), hmac_key_fp=hf, enc_key_fp=ef,
            reference=opaque_reference()).on_conflict_do_nothing())
        ref = (await db.execute(q)).scalar_one()
    return ref


async def _lab(db: AsyncSession, row: AbdmCallback) -> Member:
    from app.abdm.readiness import served_facility
    lab = await served_facility(db, row.facility_header)
    if lab is None:
        raise Drop(AbdmDropReason.FOREIGN_FACILITY)
    return lab


async def _late(db: AsyncSession, moment) -> bool:
    waited = (await db.execute(text("SELECT extract(epoch FROM now() - :t)"), {"t": moment})).scalar_one()
    return float(waited) > get_settings().ABDM_DISCOVERY_BUDGET_SECONDS


def _reply(row: AbdmCallback) -> dict:
    return {"response": {"requestId": str(row.request_id)}}


# ------------------------------------------------------------------------------------------------ discover
@register_callback(CallbackKind.DISCOVER)
async def on_discover(db: AsyncSession, row: AbdmCallback, body: dict) -> None:
    from app.abdm.ledger import queue_call
    from app.orders.models import Order
    if await _late(db, row.received_at):
        raise Drop(AbdmDropReason.LATE)                # a late answer is worse than none
    lab = await _lab(db, row)
    req = DiscoverRequest.parse(body)
    txn = str(body.get("transactionId") or "")[:64]
    found = await match(db, lab, req)
    answer: dict = {"transactionId": txn, **_reply(row)}
    if found:
        ref = await patient_ref(db, lab, req.abha_address)
        first = await db.get(Order, found[0].order_id)
        answer["patient"] = [{"referenceNumber": ref.reference, "display": first.patient_name,
                              "careContexts": [{"referenceNumber": c.reference, "display": c.display} for c in found],
                              "hiType": "DiagnosticReport", "count": len(found)}]
        answer["matchedBy"] = ["ABHA_ADDRESS" if req.abha_address else "MOBILE"]
    else:
        answer["error"] = dict(NO_MATCH)
    await queue_call(db, Op.ON_DISCOVER, answer, facility_id=lab.hfr_id)


async def gate_on_discover(db: AsyncSession, req: AbdmRequest) -> bool:
    return not await _late(db, req.created_at)


# ------------------------------------------------------------------------------------------------ link init
async def _requested(db: AsyncSession, lab: Member, body: dict) -> list[AbdmCareContext]:
    refs = []
    for p in body.get("patient") or []:
        for c in (p or {}).get("careContexts") or []:
            if isinstance(c, dict) and isinstance(c.get("referenceNumber"), str):
                refs.append(c["referenceNumber"][:64])
    if not refs:
        return []
    return list((await db.execute(select(AbdmCareContext).where(
        AbdmCareContext.reference.in_(refs), AbdmCareContext.lab_member_id == lab.id)
        .order_by(AbdmCareContext.created_at))).scalars())


@register_callback(CallbackKind.LINK_INIT)
async def on_link_init(db: AsyncSession, row: AbdmCallback, body: dict) -> None:
    from app.abdm.ledger import queue_call
    from app.orders.models import Order
    from app.people.models import OtpPurpose
    from app.people.service import _new_challenge
    lab = await _lab(db, row)
    txn = str(body.get("transactionId") or "")[:64]
    ccs = await _requested(db, lab, body)
    orders = [await db.get(Order, c.order_id) for c in ccs]
    phones = {o.phone_digest for o in orders}
    allowed = ccs and len(phones) == 1 and all([await _allowed(db, o) for o in orders])
    answer: dict = {"transactionId": txn, **_reply(row)}
    if not allowed:
        answer["error"] = dict(NO_MATCH)
        await queue_call(db, Op.ON_LINK_INIT, answer, facility_id=lab.hfr_id)
        return
    from app.messaging.models import Channel
    phone = crypto.decrypt(orders[0].phone_encrypted)
    try:
        challenge_id, ttl = await _new_challenge(db, destination=phone, channel=Channel.SMS,
                                                 purpose=OtpPurpose.ABDM_LINK, order_id=orders[0].id)
    except Exception as exc:                       # the phone's code limits (429): answered as a refusal
        from app.errors import ApiError
        if not isinstance(exc, ApiError):
            raise
        answer["error"] = dict(LINK_REFUSED)
        await queue_call(db, Op.ON_LINK_INIT, answer, facility_id=lab.hfr_id)
        return
    from datetime import datetime, timedelta, timezone

    from app.abdm.headers import format_timestamp
    answer["link"] = {"referenceNumber": str(challenge_id), "authenticationType": "DIRECT",
                      "meta": {"communicationMedium": "MOBILE", "communicationHint": "OTP",
                               "communicationExpiry": format_timestamp(datetime.now(timezone.utc)
                                                                       + timedelta(seconds=ttl))}}
    await queue_call(db, Op.ON_LINK_INIT, answer, facility_id=lab.hfr_id, order_id=orders[0].id)


async def otp_wording(db: AsyncSession, challenge) -> object | None:
    """The ABDM_LINK text (registered with people.service: app.people never imports app.abdm)."""
    from app.abdm.models import LabAbdmProfile
    from app.messaging.templates import safe_name
    from app.orders.models import Order
    order = await db.get(Order, challenge.order_id) if challenge.order_id else None
    if order is None or order.lab_member_id is None:
        return None
    profile = await db.get(LabAbdmProfile, order.lab_member_id)
    hip = safe_name(profile.hip_name if profile else None) or "the lab"
    minutes = get_settings().OTP_TTL_SECONDS // 60

    def wording(code: str) -> str:
        return (f"{code} is your code to add a lab report from {hip} to your ABHA app. It expires in {minutes} "
                f"minutes. Do not share it.")
    return wording


# ------------------------------------------------------------------------------------------------ link confirm
async def _init_body(db: AsyncSession, challenge_id: uuid.UUID, order_id: uuid.UUID) -> dict | None:
    """The LINK_INIT this challenge answered: our ON_LINK_INIT row (same order) names the challenge and the init's
    REQUEST-ID; the init callback holds the ABHA address and the care contexts."""
    from app.abdm.ledger import read_body
    for r in (await db.execute(select(AbdmRequest).where(AbdmRequest.op == Op.ON_LINK_INIT,
                                                         AbdmRequest.order_id == order_id))).scalars():
        sent = read_body(r.body_encrypted)
        if sent and (sent.get("link") or {}).get("referenceNumber") == str(challenge_id):
            request_id = (sent.get("response") or {}).get("requestId")
            init = (await db.execute(select(AbdmCallback).where(
                AbdmCallback.request_id == str(request_id), AbdmCallback.kind == CallbackKind.LINK_INIT))
                    ).scalar_one_or_none()
            if init is not None and init.body_encrypted:
                return json.loads(crypto.decrypt(init.body_encrypted))
    return None


async def _check_code(challenge_id: uuid.UUID, code: str) -> bool:
    """In its OWN session: a wrong attempt is committed (people.service._use_code), whatever happens to the callback."""
    from app.db import SessionLocal
    from app.errors import ApiError
    from app.people.models import OtpPurpose
    from app.people.service import _use_code
    async with SessionLocal() as s:
        try:
            await _use_code(s, challenge_id, code, OtpPurpose.ABDM_LINK)
        except ApiError:
            return False
        await s.commit()
        return True


@register_callback(CallbackKind.LINK_CONFIRM)
async def on_link_confirm(db: AsyncSession, row: AbdmCallback, body: dict) -> None:
    from app.abdm.abha_ids import protect_abha_address
    from app.abdm.ledger import queue_call
    from app.abdm.linking import publish_chain
    from app.abdm.publish import current_roots
    from app.orders import service as orders_service
    from app.orders.models import Order
    from app.people.models import OtpChallenge
    from app.results import abha
    lab = await _lab(db, row)
    confirmation = body.get("confirmation") or {}
    answer: dict = _reply(row)
    try:
        challenge_id = uuid.UUID(str(confirmation.get("linkRefNumber")))
    except ValueError:
        challenge_id = None
    challenge = await db.get(OtpChallenge, challenge_id) if challenge_id else None
    init = await _init_body(db, challenge_id, challenge.order_id) if challenge and challenge.order_id else None
    if init is None or not await _check_code(challenge_id, str(confirmation.get("token") or "")):
        answer["error"] = dict(LINK_REFUSED)
        await queue_call(db, Op.ON_LINK_CONFIRM, answer, facility_id=lab.hfr_id)
        return
    from app.abdm.abha_ids import normalise_abha_address
    address = normalise_abha_address(str(init.get("abhaAddress") or ""))
    ref = await patient_ref(db, lab, address)
    linked = []
    for cc in await _requested(db, lab, init):
        order = await db.get(Order, cc.order_id)
        await orders_service.lock_parties(db, order)
        order = await orders_service.lock_order(db, order.id)
        await db.refresh(cc)
        if not await _allowed(db, order) or not await current_roots(db, order.id, lab.id):
            continue
        mine = crypto.lookup_digests(address, purpose="abha_address")
        if order.abha_address_digest and order.abha_address_digest not in mine:
            continue                     # P6-14: every identifier the order carries must equal the verified one
        # Review C-10: never re-bind — an order verified to another ABHA address, or a care context already bound to
        # another address, is skipped (no verification, no answer).
        from app.abdm.verification import latest_verification
        earlier = await latest_verification(db, order.id)
        if earlier is not None and earlier.abha_address_digest not in mine:
            continue
        if cc.abha_address_digest is not None and cc.abha_address_digest not in mine:
            continue
        p = protect_abha_address(address)
        hf, ef = contacts.current_fingerprints()
        db.add(AbhaVerification(order_id=order.id, method=VerificationMethod.DISCOVERY_LINK,
                                abha_address_digest=p.digest, abha_address_encrypted=p.encrypted,
                                abha_address_mask=p.mask, callback_id=row.id, hmac_key_fp=hf, enc_key_fp=ef))
        await db.flush()
        # Review C-10: a phone OTP through discovery is never the ABHA holder's act on an adult relative's order — no
        # answer is recorded there (the gate above already required the person's own yes).
        if get_settings().ABDM_DISCOVERY_POLICY == "STRICT_UNLESS_DECLINED" and not orders_service.adult_relative(order):
            latest = await abha.latest(db, order.id)
            if latest is None or latest.decision != abha.AbhaDecision.AGREED:
                await abha.record_by_phr_link(db, order, callback_id=row.id)
        if cc.abha_address_digest is None:
            cc.abha_address_digest, cc.abha_address_encrypted = p.digest, p.encrypted
            cc.hmac_key_fp, cc.enc_key_fp = hf, ef
        if cc.patient_ref_id is None:
            cc.patient_ref_id = ref.id
        if cc.state != CareContextState.LINKED:
            cc.state = CareContextState.LINKED
            cc.linked_at = func.now()
        await db.flush()
        db.add(AbdmCareContextEvent(care_context_id=cc.id, kind=CareContextEventKind.LINKED, callback_id=row.id))
        await db.flush()
        for root in await current_roots(db, order.id, lab.id):
            await publish_chain(db, order, lab.id, root)
        linked.append(cc)
    if not linked:
        answer["error"] = dict(LINK_REFUSED)
    else:
        first = await db.get(Order, linked[0].order_id)
        answer["patient"] = [{"referenceNumber": ref.reference, "display": first.patient_name,
                              "careContexts": [{"referenceNumber": c.reference, "display": c.display} for c in linked],
                              "hiType": "DiagnosticReport", "count": len(linked)}]
    await queue_call(db, Op.ON_LINK_CONFIRM, answer, facility_id=lab.hfr_id)


def register() -> None:
    from app.abdm import dispatcher
    from app.people.models import OtpPurpose
    from app.people.service import CODE_WORDINGS
    dispatcher.PRE_SEND_GATES[Op.ON_DISCOVER] = gate_on_discover
    from app.messaging.models import MessageTemplate
    CODE_WORDINGS[OtpPurpose.ABDM_LINK] = (otp_wording, MessageTemplate.ABDM_LINK_OTP)


register()
