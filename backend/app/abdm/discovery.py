"""User-initiated discovery and OTP linking (P6-24, OD6-3; Task A11; review round 1 P-1, P-4, P-14, P-17).

★ CANDIDATES FROM INDEXED LOOKUPS ONLY (P-14): this lab's orders with an M1 (or ABDM-login) verification of the
  requested ABHA address, and this lab's orders on the phone ABDM verified — never a scan of the lab's orders.
★ THE SHARED GATE (policy.order_gate; review C-9/C-11) for every candidate, at match, link init and link confirm: the
  discovery policy, the answer's channel and the adult-relative rule, the lab's readiness, a current report and no
  current report inside the quiet period (P-4).
★ IDENTITY (review round 1, P-1; TIGHTENED by review round 2, Q-15): an order is offered for an ABHA address when (a)
  its latest binding (an M1 OTP to the ABHA's own mobile, or an earlier ABDM login) is EXACTLY that address; or (b) it
  is bound to NO address yet, it CARRIES an ABHA identifier, ABDM's request carries a VERIFIED ABHA number (KYC-created
  — the number must be the order's when the order has one, C-13; an address on the order must be the logged-in one)
  and the strict match holds — ABDM's name (Q-3's fair rule), gender and year of birth for the address equal the
  order's patient, and ABDM's verified mobile is the order phone. Case (b) binds only at link confirm, after the order
  phone's code, as ``ABDM_LOGIN_DISCOVERY`` recording ABDM's verified number. Demographics plus the order phone's code
  NEVER bind on their own, under any policy (a phone holder can make an ABHA address with typed-in details); an order
  sent with no ABHA identifier is linked by the patient's own M1 check on their results page (Q-5), never by discovery.
  An order bound to ANOTHER address is never offered (C-10).
★ NO ORACLE: "no such patient", "matched but not allowed" and "refused at link init" give the SAME no-match answer
  (security minor M-10; the reply leaves through the dispatcher, so its timing is the dispatcher's).
★ LATE IS WORSE THAN NONE: a DISCOVER processed after ABDM_DISCOVERY_BUDGET_SECONDS is dropped LATE, and its reply is
  never sent after the budget counted from the DISCOVER's RECEIPT (P-17, ``answers_callback_id``). At most
  ABDM_DISCOVER_PER_ADDRESS_PER_MINUTE discoveries per ABHA address (P-14; the rest dropped RATE_LIMITED).
★ Link init texts an OTP to the ORDER's phone (``OtpPurpose.ABDM_LINK``); link confirm with the right code links — the
  PHR-initiated link IS the link (no LINK_CARE_CONTEXT call) — then a publication per current chain. The code is
  consumed IN the confirm's own transaction (data M-5): a confirm that fails afterwards can be retried.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm import policy, shapes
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


def _abha_digits(value: str) -> str:
    return "".join(ch for ch in value if ch.isdigit())


SEX = {"FEMALE": "F", "MALE": "M", "OTHER": "O"}
#: P-14: at most this many candidate orders per lookup (a person rarely has more at one lab).
MAX_CANDIDATES = 50


def name_tokens(value: str | None) -> list[str]:
    """Review round 2 (Q-3): a name's words — case, spacing, punctuation and dots ignored ("Meena Test." = "meena
    test")."""
    import re
    return [t for t in re.split(r"[^\w]+", (value or "").casefold()) if t and t != "_"]


def _same_word(a: str, b: str) -> bool:
    """A word equals another, or is its initial ("t" for "test")."""
    return a == b or (len(a) == 1 and b.startswith(a)) or (len(b) == 1 and a.startswith(b))


def names_match(order_name: str | None, abdm_name: str | None, *, number_matches: bool) -> bool:
    """Review round 2 (Q-3, spec Q-2). Without a matching ABHA number: the same words in the same order, an initial
    matching its full word, and at least one full word in common ("Meena T" = "Meena Test"; "Test Meena" ≠). When ABDM
    verified the order's OWN ABHA number: the first given name agrees (fully), and every other word of one name appears
    in the other ("Meena Kumari Test" = "Meena Test", the middle name an Aadhaar name often carries)."""
    a, b = name_tokens(order_name), name_tokens(abdm_name)
    if not a or not b:
        return False
    if not number_matches:
        return (len(a) == len(b) and all(_same_word(x, y) for x, y in zip(a, b, strict=True))
                and any(x == y and len(x) > 1 for x, y in zip(a, b, strict=True)))
    if a[0] != b[0] or len(a[0]) < 2:
        return False
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    return all(any(_same_word(word, other) for other in longer[1:]) for word in shorter[1:])


def number_matches(order, req: DiscoverRequest) -> bool:
    """ABDM VERIFIED the order's own ABHA number in this request (C-13)."""
    return bool(order.abha_digest is not None and req.abha_number and order.abha_digest in crypto.lookup_digests(
        _abha_digits(req.abha_number), purpose="abha"))


def could_be_discovered(order) -> bool:
    """Review round 2 (Q-3 + Q-15): could the patient's ABHA app ever FIND this order (it is bound to no ABHA yet)? Only
    on the strict match — a year of birth to compare (a birth date, not an age) — and only when the order carries an
    ABHA identifier (Q-15). ABDM's SMS is sent only then (``publish``)."""
    return order.patient_birth_date is not None and (order.abha_digest is not None
                                                     or order.abha_address_digest is not None)


def strict_match(order, req: DiscoverRequest) -> bool:
    """P-1 (+ Q-3): ABDM's demographics for the logged-in address equal the order's patient — the name by Q-3's rule,
    gender, year of birth — and ABDM's VERIFIED mobile is the order phone. An age-only order never matches."""
    if not req.verified_mobile or not req.name or not req.gender or req.year_of_birth is None:
        return False
    if order.patient_birth_date is None or order.patient_birth_date.year != req.year_of_birth:
        return False
    if not names_match(order.patient_name, req.name, number_matches=number_matches(order, req)):
        return False
    if SEX.get(order.patient_sex.value) != req.gender[:1]:
        return False
    phone = "".join(ch for ch in crypto.decrypt(order.phone_encrypted) if ch.isdigit())
    return phone[-10:] == "".join(ch for ch in req.verified_mobile if ch.isdigit())[-10:]


async def _quiet(db: AsyncSession, roots: dict) -> bool:
    """P-4: any current report still inside ABDM_LINK_QUIET_MINUTES."""
    from app.abdm.publish import _quiet_left
    for rid in roots.values():
        if await _quiet_left(db, rid) > 0:
            return True
    return False


async def offer(db: AsyncSession, order, address: str, *, strict: bool, number: str | None = None) -> str | None:
    """THE eligibility of one order for one ABHA address (match, link init, link confirm): None, or how it matched —
    ``M1_BINDING`` (bound to exactly this address) or ``ABDM_DEMOGRAPHICS`` (bound to nothing yet and ``strict``: at
    discovery the strict match itself, at init/confirm "a verified discovery offered it to this address").
    Coordinator ruling C-13: ``number`` is the ABHA number ABDM VERIFIED on the discovery (its verifiedIdentifiers); an
    order that carries an ABHA number is bound by discovery only when that number is the order's — no number, or
    another, refuses the demographic path. Review round 2 (Q-15): an order with NO ABHA identifier is never bound
    here (the patient's own M1 check on their results page binds it) — and (round 3, spec M-2) this docstring says so."""
    from app.abdm.publish import current_roots
    mine = crypto.lookup_digests(address, purpose="abha_address")
    if order.abha_address_digest and order.abha_address_digest not in mine:
        return None                                    # every identifier the order carries must equal the verified one
    roots = await current_roots(db, order.id, order.lab_member_id) if order.lab_member_id else {}
    if not roots or await _quiet(db, roots):
        return None
    g = await policy.order_gate(db, order, gate="discovery")
    if not g.agreed or not g.lab_ready:
        return None
    binding = await policy.m1_binding(db, order.id)
    if binding is not None:
        return "M1_BINDING" if binding.abha_address_digest in mine else None      # C-10: never re-bind
    if not strict:
        return None
    if not number or not _abha_digits(number):
        return None                     # Q-15: demographics + the phone code never bind without ABDM's verified number
    if order.abha_digest is None and order.abha_address_digest is None:
        return None                     # Q-15: an order sent with no ABHA is linked by the patient's own M1 check
    if order.abha_digest is not None and order.abha_digest not in crypto.lookup_digests(
            _abha_digits(number), purpose="abha"):
        return None                                    # C-13: the order's ABHA number must be the verified one
    return "ABDM_DEMOGRAPHICS"


async def _candidates(db: AsyncSession, lab: Member, req: DiscoverRequest) -> list:
    """P-14: two indexed lookups — orders verified (M1 / ABDM login) to the requested address, and orders on the phone
    ABDM verified — never every order of the lab. Review round 2 (Q-9, data I-3): only orders with a CURRENT report at
    this lab, at most MAX_CANDIDATES each, those NOT yet linked to the requesting address first and then the NEWEST —
    a patient tested weekly finds this week's report, never only the oldest 50 orders (ledger Ruling R2-9: an order
    already linked to the address is ranked last rather than left out, so a re-discovery still lists it)."""
    from sqlalchemy import case, exists

    from app.orders.models import Order
    from app.results.models import OrderReport
    found: dict = {}
    digests = crypto.lookup_digests(req.abha_address, purpose="abha_address")
    current = exists().where(OrderReport.order_id == Order.id, OrderReport.lab_member_id == lab.id,
                             OrderReport.superseded_at.is_(None), OrderReport.withdrawn_at.is_(None))
    linked_here = case((exists().where(AbdmCareContext.order_id == Order.id, AbdmCareContext.lab_member_id == lab.id,
                                       AbdmCareContext.state == CareContextState.LINKED,
                                       AbdmCareContext.abha_address_digest.in_(digests)), 1), else_=0)
    rank = (linked_here, Order.created_at.desc())
    verified = select(AbhaVerification.order_id).where(AbhaVerification.abha_address_digest.in_(digests),
                                                        policy.live_binding())
    for order in (await db.execute(select(Order).where(Order.lab_member_id == lab.id, Order.id.in_(verified), current)
                                   .order_by(*rank).limit(MAX_CANDIDATES))).scalars():
        found[order.id] = order
    if req.verified_mobile:
        try:
            phone = contacts.normalise_phone(req.verified_mobile)
        except ValueError:
            phone = None
        if phone is not None:
            for order in (await db.execute(select(Order).where(
                    Order.lab_member_id == lab.id, Order.phone_digest.in_(contacts.phone_digests(phone)), current)
                    .order_by(*rank).limit(MAX_CANDIDATES))).scalars():
                found.setdefault(order.id, order)
    return sorted(found.values(), key=lambda o: o.created_at, reverse=True)


async def match(db: AsyncSession, lab: Member, req: DiscoverRequest, *, callback_id=None) -> list[AbdmCareContext]:
    """P6-24 / P-1. Creates a care context (unlinked, no address yet) for each matched order that has none, and records
    what this discovery offered (``abdm_discovery_matches``)."""
    from app.abdm.models import AbdmDiscoveryMatch, LabAbdmProfile
    from app.abdm.policy import care_context_display
    from app.abdm.publish import opaque_reference
    if get_settings().ABDM_DISCOVERY_POLICY == "OFF" or not req.abha_address:
        return []
    number_digests = set(crypto.lookup_digests(_abha_digits(req.abha_number), purpose="abha")) \
        if req.abha_number else set()
    matched = []
    for order in await _candidates(db, lab, req):
        if number_digests and order.abha_digest and order.abha_digest not in number_digests:
            continue
        how = await offer(db, order, req.abha_address, strict=strict_match(order, req), number=req.abha_number)
        if how is not None:
            matched.append((order, how))
    out = []
    profile = await db.get(LabAbdmProfile, lab.id)
    for order, how in matched:
        cc = (await db.execute(select(AbdmCareContext).where(
            AbdmCareContext.order_id == order.id, AbdmCareContext.lab_member_id == lab.id,
            AbdmCareContext.state != CareContextState.WRONG_PATIENT))).scalar_one_or_none()
        if cc is None:
            from app.results.models import OrderReport
            first = (await db.execute(select(func.min(OrderReport.created_at)).where(
                OrderReport.order_id == order.id, OrderReport.lab_member_id == lab.id))).scalar_one()
            cc = AbdmCareContext(order_id=order.id, lab_member_id=lab.id, reference=opaque_reference(),
                                 display=care_context_display(profile.hip_name if profile else "Lab", first),
                                 state=CareContextState.PENDING_LINK)    # no address yet (the database's rule)
            db.add(cc)
            await db.flush()
        if callback_id is not None:
            db.add(AbdmDiscoveryMatch(callback_id=callback_id, care_context_id=cc.id, matched_by=how))
            await db.flush()
        out.append(cc)
    return out


async def _offered(db: AsyncSession, cc: AbdmCareContext, address: str) -> tuple[bool, str | None]:
    """P-1: did a VERIFIED discovery offer this care context to exactly this address within
    ABDM_DISCOVERY_LINK_WINDOW_MINUTES — and with which ABDM-verified ABHA number (C-13)? Both are read from that
    DISCOVER's own encrypted body; a link init never supplies them."""
    from app.abdm.abha_ids import normalise_abha_address
    from app.abdm.models import AbdmDiscoveryMatch
    rows = (await db.execute(select(AbdmCallback.body_encrypted).join(
        AbdmDiscoveryMatch, AbdmDiscoveryMatch.callback_id == AbdmCallback.id).where(
        AbdmDiscoveryMatch.care_context_id == cc.id, AbdmCallback.body_encrypted.is_not(None),
        AbdmDiscoveryMatch.created_at > func.now() - text(
            f"make_interval(mins => {int(get_settings().ABDM_DISCOVERY_LINK_WINDOW_MINUTES)})"))
        .order_by(AbdmDiscoveryMatch.created_at.desc()))).scalars().all()
    for body in rows:
        try:
            parsed = json.loads(crypto.decrypt(body))
            said = normalise_abha_address(str((parsed.get("patient") or {}).get("id") or ""))
        except (ValueError, TypeError):
            continue
        if said == address:
            return True, DiscoverRequest.parse(parsed).abha_number
    return False, None


async def eligible(db: AsyncSession, order, cc: AbdmCareContext, address: str) -> str | None:
    """Link init and link confirm: the same offer as discovery; an order bound to nothing yet needs a VERIFIED
    discovery that offered this care context to exactly this address (``_offered``), with that discovery's verified
    ABHA number (C-13)."""
    unbound = await policy.m1_binding(db, order.id) is None
    offered, number = await _offered(db, cc, address) if unbound else (False, None)
    return await offer(db, order, address, strict=offered, number=number)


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


# ------------------------------------------------------------------------------------------------ discover
#: P-14: discoveries per ABHA address digest in the current minute (this process): {digest: (minute, count)}.
_discoveries: dict[str, tuple[int, int]] = {}


def _over_discovery_limit(address: str) -> bool:
    import time
    minute = int(time.time() // 60)
    key = crypto.lookup_digest(address, purpose="abha_address")
    seen_minute, count = _discoveries.get(key, (0, 0))
    count = count + 1 if seen_minute == minute else 1
    if len(_discoveries) > 10_000:
        for k in [k for k, (m, _c) in _discoveries.items() if m != minute]:
            _discoveries.pop(k, None)
    _discoveries[key] = (minute, count)
    return count > get_settings().ABDM_DISCOVER_PER_ADDRESS_PER_MINUTE


def reset_limits_for_tests() -> None:
    _discoveries.clear()


@register_callback(CallbackKind.DISCOVER)
async def on_discover(db: AsyncSession, row: AbdmCallback, body: dict) -> None:
    from app.abdm.ledger import queue_call
    from app.orders.models import Order
    if await _late(db, row.received_at):
        raise Drop(AbdmDropReason.LATE)                # a late answer is worse than none
    lab = await _lab(db, row)
    req = DiscoverRequest.parse(body)
    if req.abha_address and _over_discovery_limit(req.abha_address):
        raise Drop(AbdmDropReason.RATE_LIMITED)         # P-14: no answer at all past the per-address limit
    txn = str(body.get("transactionId") or "")[:64]
    found = await match(db, lab, req, callback_id=row.id)
    patient = None
    if found:
        ref = await patient_ref(db, lab, req.abha_address)
        first = await db.get(Order, found[0].order_id)
        patient = shapes.care_context_list(patient_reference=ref.reference, patient_display=first.patient_name,
                                           care_contexts=[(c.reference, c.display) for c in found])
    answer = shapes.on_discover(row.request_id, transaction_id=txn, patient=patient, error=NO_MATCH)
    # P-17: the reply names the DISCOVER it answers — its budget counts from THAT callback's receipt.
    await queue_call(db, Op.ON_DISCOVER, answer, facility_id=lab.hfr_id, answers_callback_id=row.id)


async def gate_on_discover(db: AsyncSession, req: AbdmRequest) -> bool:
    """P-17: never sent after ABDM_DISCOVERY_BUDGET_SECONDS from the DISCOVER's database receipt. Review round 2 (Q-10,
    D2-19): a reply that names no DISCOVER (or one we no longer hold) has no budget to measure — it is never sent."""
    if req.answers_callback_id is None:
        return False
    received = (await db.execute(select(AbdmCallback.received_at).where(
        AbdmCallback.id == req.answers_callback_id))).scalar_one_or_none()
    return received is not None and not await _late(db, received)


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
        AbdmCareContext.reference.in_(refs), AbdmCareContext.lab_member_id == lab.id,
        AbdmCareContext.state != CareContextState.WRONG_PATIENT)               # round 3 (S-1): never linked again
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
    from app.abdm.abha_ids import normalise_abha_address
    try:
        address = normalise_abha_address(str(body.get("abhaAddress") or ""))
    except ValueError:
        address = ""
    allowed = bool(address) and bool(ccs) and len(phones) == 1 and all(
        [await eligible(db, o, c, address) is not None for o, c in zip(orders, ccs, strict=True)])
    if not allowed:
        await queue_call(db, Op.ON_LINK_INIT, shapes.on_link_init(row.request_id, transaction_id=txn, error=NO_MATCH),
                         facility_id=lab.hfr_id)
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
        # security minor M-10: a refusal looks exactly like "no match"
        await queue_call(db, Op.ON_LINK_INIT, shapes.on_link_init(row.request_id, transaction_id=txn, error=NO_MATCH),
                         facility_id=lab.hfr_id)
        return
    from datetime import datetime, timedelta, timezone

    from app.abdm.headers import format_timestamp
    answer = shapes.on_link_init(row.request_id, transaction_id=txn, link_reference=str(challenge_id),
                                 expiry=format_timestamp(datetime.now(timezone.utc) + timedelta(seconds=ttl)))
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
    """A WRONG attempt is counted in its OWN committed session (people.service._use_code), whatever happens to the
    callback. A RIGHT code is not consumed here (that session is rolled back): ``_consume`` uses it up in the confirm's
    own transaction, so a confirm that fails afterwards can be retried (data M-5)."""
    from app.db import SessionLocal
    from app.errors import ApiError
    from app.people.models import OtpPurpose
    from app.people.service import _use_code
    async with SessionLocal() as s:
        try:
            await _use_code(s, challenge_id, code, OtpPurpose.ABDM_LINK)
        except ApiError:
            return False
        await s.rollback()
        return True


async def _consume(db: AsyncSession, challenge_id: uuid.UUID) -> bool:
    """In the confirm's transaction: the code is used up exactly once (a concurrent confirm finds it consumed)."""
    from sqlalchemy import update

    from app.people.models import OtpChallenge
    done = await db.execute(update(OtpChallenge).where(
        OtpChallenge.id == challenge_id, OtpChallenge.consumed_at.is_(None), OtpChallenge.expires_at > func.now())
        .values(consumed_at=func.now(), attempts=OtpChallenge.attempts + 1))
    return done.rowcount == 1


@register_callback(CallbackKind.LINK_CONFIRM)
async def on_link_confirm(db: AsyncSession, row: AbdmCallback, body: dict) -> None:
    from app.abdm import linking
    from app.abdm.abha_ids import protect_abha_address
    from app.abdm.ledger import queue_call
    from app.abdm.publish import current_roots
    from app.orders import service as orders_service
    from app.orders.models import Order
    from app.people.models import OtpChallenge
    from app.results import abha
    lab = await _lab(db, row)
    confirmation = body.get("confirmation") or {}
    try:
        challenge_id = uuid.UUID(str(confirmation.get("linkRefNumber")))
    except ValueError:
        challenge_id = None
    challenge = await db.get(OtpChallenge, challenge_id) if challenge_id else None
    init = await _init_body(db, challenge_id, challenge.order_id) if challenge and challenge.order_id else None
    if (init is None or not await _check_code(challenge_id, str(confirmation.get("token") or ""))
            or not await _consume(db, challenge_id)):
        await queue_call(db, Op.ON_LINK_CONFIRM, shapes.on_link_confirm(row.request_id, patient=None,
                                                                         error=LINK_REFUSED), facility_id=lab.hfr_id)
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
        how = await eligible(db, order, cc, address)       # THE gate, the quiet period, identity (P-1, C-10, P-4)
        if how is None:
            continue
        mine = crypto.lookup_digests(address, purpose="abha_address")
        if cc.abha_address_digest is not None and cc.abha_address_digest not in mine:
            continue                                       # C-10: a care context bound elsewhere is never re-bound
        p = protect_abha_address(address)
        hf, ef = contacts.current_fingerprints()
        # P-1: an order bound to nothing yet is bound by ABDM's own login of this address (verified callbacks) + the
        # order phone's code; an M1-bound order records the link only (DISCOVERY_LINK never binds, C-11).
        method = (VerificationMethod.ABDM_LOGIN_DISCOVERY if how == "ABDM_DEMOGRAPHICS"
                  else VerificationMethod.DISCOVERY_LINK)
        v = AbhaVerification(order_id=order.id, method=method, abha_address_digest=p.digest,
                             abha_address_encrypted=p.encrypted, abha_address_mask=p.mask, callback_id=row.id,
                             hmac_key_fp=hf, enc_key_fp=ef)
        if how == "ABDM_DEMOGRAPHICS":
            # Q-15 (security I-3 fix): the binding records the ABHA number ABDM VERIFIED in the offering discovery.
            _offered_too, number = await _offered(db, cc, address)
            digits = _abha_digits(number or "")
            v.abha_digest = crypto.lookup_digest(digits, purpose="abha")
            v.abha_encrypted, v.abha_mask = crypto.encrypt(digits), crypto.mask_abha(digits)
        db.add(v)
        await db.flush()
        # P-1: the ABHA holder logged in to their OWN ABHA app — under STRICT_UNLESS_DECLINED their link is their yes
        # (ABDM_PHR_LINK, a holder channel); the gate above already required any agreement the policy needs.
        if get_settings().ABDM_DISCOVERY_POLICY == "STRICT_UNLESS_DECLINED":
            latest = await policy.effective_answer(db, order)      # Q-R3-SR1: the answer that still counts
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
            await linking.publish_chain(db, order, lab.id, root)
        linked.append(cc)
    patient = None
    if linked:
        first = await db.get(Order, linked[0].order_id)
        patient = shapes.care_context_list(patient_reference=ref.reference, patient_display=first.patient_name,
                                           care_contexts=[(c.reference, c.display) for c in linked])
    await queue_call(db, Op.ON_LINK_CONFIRM, shapes.on_link_confirm(row.request_id, patient=patient,
                                                                     error=LINK_REFUSED), facility_id=lab.hfr_id)


def register() -> None:
    from app.abdm import dispatcher
    from app.people.models import OtpPurpose
    from app.people.service import CODE_WORDINGS
    dispatcher.PRE_SEND_GATES[Op.ON_DISCOVER] = gate_on_discover
    from app.messaging.models import MessageTemplate
    CODE_WORDINGS[OtpPurpose.ABDM_LINK] = (otp_wording, MessageTemplate.ABDM_LINK_OTP)


register()
