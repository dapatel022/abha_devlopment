"""The owner's decisions OD6-1..OD6-3 as pure functions of the settings (P6-13, P6-15, P6-24, P6-25), and the care
context's bland display name (P6-11). Built with the RECOMMENDED answers as defaults; each is a setting."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def care_context_display(hip_name: str, first_report_at: datetime) -> str:
    """``Lab report, <hip_name>, <DD Mon YYYY>`` — the India date of the first report. Never a test name, a result or a
    diagnosis (ABDM's rule; the display stays in the patient's ABHA app for good)."""
    return f"Lab report, {hip_name}, {first_report_at.astimezone(IST).strftime('%d %b %Y')}"


def _s():
    from app.config import get_settings
    return get_settings()


def may_queue(decision) -> bool:
    """OD6-1 (ABDM_LINK_POLICY): PER_ORDER_AGREEMENT → only after AGREED; AUTO_UNLESS_DECLINED → unless DECLINED."""
    from app.results.models import AbhaDecision
    if _s().ABDM_LINK_POLICY == "PER_ORDER_AGREEMENT":
        return decision == AbhaDecision.AGREED
    return decision != AbhaDecision.DECLINED


#: Review round 2 (Q-1, Q-2): THE ONE SET of the patient's OWN acts — the only answers that are the patient's agreement
#: on any order, and the only answers that block the family app on an adult relative's order (``results.abha._record``
#: reads this same set, DONT-DO #105): their answer through the order's link (the phone holder, ORDER_PHONE_LINK), their
#: own verify route with an M1 code to the ABHA's own mobile (ABHA_HOLDER_OTP, only ever written from the patient's
#: route), and a link from their own ABHA app (ABDM_PHR_LINK). Never a sender's answer: a clinic's or EHR's "agree" is
#: its statement only (an audit row, no agreement row — Q-1 reverses round 1's P-3), and the family app's answer counts
#: only on a SELF or child order (plan 05, design §8.2).
OWN_ACT_CHANNELS = frozenset({"ORDER_PHONE_LINK", "ABHA_HOLDER_OTP", "ABDM_PHR_LINK"})
HOLDER_CHANNELS = OWN_ACT_CHANNELS          # the round-1 name, kept for readers of older notes


def is_own_act(channel) -> bool:
    return channel is not None and getattr(channel, "value", channel) in OWN_ACT_CHANNELS


def counting_channels(*, family: bool, adult_relative: bool) -> frozenset:
    """Q-1: whose answer is the patient's agreement on this kind of order. A clinic order: the patient's own acts only.
    A family order for the account holder or a child: the app's answer too (plan 05). An adult relative's: own acts."""
    if family and not adult_relative:
        return OWN_ACT_CHANNELS | {"FAMILY_APP"}
    return OWN_ACT_CHANNELS


def counting_for(order) -> frozenset:
    from app.orders.service import adult_relative
    return counting_channels(family=order.family_account_ref is not None, adult_relative=adult_relative(order))


def counts(channel, counting: frozenset) -> bool:
    return channel is not None and getattr(channel, "value", channel) in counting


#: The verifications that BIND an order to an ABHA address (C-11 + review round 1 P-1): an M1 OTP to the ABHA's own
#: mobile, or ABDM's own login of the address through a verified discovery. NEVER a phone OTP (DISCOVERY_LINK).
BINDING_METHODS = ("M1_ABHA_NUMBER_OTP", "M1_ABHA_ADDRESS_OTP", "ABDM_LOGIN_DISCOVERY")


def order_allows(decision, channel, *, counting: frozenset, adult_relative: bool, gate: str) -> bool:
    """THE gate shared by every path that sends or serves an order's report through ABDM (review C-9): publishing and
    serving (``gate="link"``: the link policy, OD6-1) and discovery, link init and link confirm (``gate="discovery"``:
    OD6-3). Review round 2 (Q-1): an answer counts only when it came through one of the order's COUNTING channels
    (``counting_for``) — an answer from any other channel (the family app's on an adult relative's order, an older
    CLINIC row) is not the patient's, so nothing is linked or served on it; with NO answer only the opt-out policies may
    allow it, never on an adult relative's order, where only the person's own AGREED counts (plan 05 G-3)."""
    from app.results.models import AbhaDecision
    base = may_queue(decision) if gate == "link" else discovery_allows(decision)
    if not base:
        return False
    if decision is None:
        return not adult_relative
    if not counts(channel, counting):
        return False
    return not adult_relative or decision == AbhaDecision.AGREED


class OrderGate:
    """Review C-11: the ONE gate, two separate questions.
    ``agreed`` — whose yes counts (order_allows: the policy, the answer's channel, the adult-relative rule);
    ``binding`` — WHICH ABHA the record may go to: ALWAYS the latest M1 verification (an OTP sent to the ABHA's own
    mobile) on this order, and when ``address`` is given, of exactly that address — a phone OTP (the order link or a
    discovery code) NEVER binds an order to an ABHA; ``lab_ready`` — the lab's readiness (P6-29)."""
    __slots__ = ("agreed", "binding", "lab_ready")

    def __init__(self, agreed: bool, binding, lab_ready: bool) -> None:
        self.agreed, self.binding, self.lab_ready = agreed, binding, lab_ready

    @property
    def ok(self) -> bool:
        return self.agreed and self.binding is not None and self.lab_ready


def live_binding():
    """Review round 3 (S-1): the SQL condition "this verification binds and was never released" (a sender's correction
    before linking, or the operator's wrong-ABHA mark, released it — ``abha_binding_releases``)."""
    from sqlalchemy import exists

    from app.abdm.models import AbhaBindingRelease, AbhaVerification
    return AbhaVerification.method.in_(BINDING_METHODS) & ~exists().where(
        AbhaBindingRelease.verification_id == AbhaVerification.id)


async def m1_binding(db, order_id):
    """The latest BINDING verification of the order (BINDING_METHODS: M1, or ABDM's login through discovery — never
    a DISCOVERY_LINK row: a phone OTP proves no ABHA) that was never released (review round 3, S-1)."""
    from sqlalchemy import select

    from app.abdm.models import AbhaVerification
    return (await db.execute(select(AbhaVerification).where(AbhaVerification.order_id == order_id, live_binding())
                             .order_by(AbhaVerification.seq.desc()).limit(1))).scalar_one_or_none()


async def release_bindings(db, order_id, reason_code: str) -> int:
    """Review round 3 (S-1): set aside EVERY live binding of the order (append-only rows); returns how many."""
    from sqlalchemy import select

    from app.abdm.models import AbhaBindingRelease, AbhaVerification
    ids = (await db.execute(select(AbhaVerification.id).where(AbhaVerification.order_id == order_id, live_binding())
                            )).scalars().all()
    for vid in ids:
        db.add(AbhaBindingRelease(verification_id=vid, order_id=order_id, reason_code=reason_code))
    await db.flush()
    return len(ids)


#: Push-time security review of round 3 (ruling Q-R3-SR1): the channels whose answer is the holder of ONE ABHA address —
#: an M1 code to that ABHA's mobile (ABHA_HOLDER_OTP, evidence: the verification) or a link from that ABHA's own app
#: (ABDM_PHR_LINK, evidence: the LINK_CONFIRM callback, whose verification row names the address).
ADDRESS_BOUND_CHANNELS = frozenset({"ABHA_HOLDER_OTP", "ABDM_PHR_LINK"})


async def _answer_address_digest(db, row) -> str | None:
    from sqlalchemy import select

    from app.abdm.models import AbhaVerification
    channel = getattr(row.channel, "value", row.channel)
    if channel == "ABHA_HOLDER_OTP" and row.abha_verification_id is not None:
        v = await db.get(AbhaVerification, row.abha_verification_id)
        return v.abha_address_digest if v is not None else None
    if channel == "ABDM_PHR_LINK" and row.callback_id is not None:
        return (await db.execute(select(AbhaVerification.abha_address_digest).where(
            AbhaVerification.order_id == row.order_id, AbhaVerification.callback_id == row.callback_id)
            .order_by(AbhaVerification.seq.desc()).limit(1))).scalar_one_or_none()
    return None


async def effective_answer(db, order):
    """THE order's answer for every ABDM gate (Q-R3-SR1): the latest agreement row that still counts. An answer through
    an ADDRESS_BOUND channel counts only while the order's live binding (``m1_binding``) is of that same ABHA address —
    once that binding is released (the sender's correction, the operator's wrong-ABHA mark) and the order is bound to
    another ABHA or to none, it is nobody's answer about the order's ABHA: it is skipped (kept, append-only) and an
    earlier answer that still counts (e.g. a "no" through the order's link) is the answer again. Every other channel's
    answer is unaffected (the order-phone holder's ORDER_PHONE_LINK answer is about "your ABHA", not an address).
    Only a "yes" is ever skipped: a "no" stays in effect whichever ABHA it was given for (second push-time review).
    The answer's ABHA is matched against the bound ADDRESS under every key (``crypto.lookup_digests``); a "yes" whose
    ABHA cannot be read does not count (fails closed)."""
    from sqlalchemy import select

    from app.results.models import AbhaAgreement, AbhaDecision
    from app.security import crypto
    rows = (await db.execute(select(AbhaAgreement).where(AbhaAgreement.order_id == order.id)
                             .order_by(AbhaAgreement.seq.desc()))).scalars().all()
    current: list[str] | None = None
    looked = False
    for row in rows:
        if getattr(row.channel, "value", row.channel) not in ADDRESS_BOUND_CHANNELS:
            return row
        if row.decision != AbhaDecision.AGREED:
            return row                          # a "no" is NEVER skipped, whichever ABHA it was given for
        if not looked:
            binding, looked = await m1_binding(db, order.id), True
            if binding is not None and binding.abha_address_encrypted:
                # every digest the bound ADDRESS could be stored under (current and previous key) — never one stored
                # digest against another, which differ mid key-rotation (second push-time review)
                current = crypto.lookup_digests(crypto.decrypt(binding.abha_address_encrypted), purpose="abha_address")
        digest = await _answer_address_digest(db, row)
        if current is not None and digest is not None and digest in current:
            return row
    return None


async def order_gate(db, order, *, gate: str, address: str | None = None) -> OrderGate:
    """Used by publishing, the send-time gate, serving, and discovery match / link init / link confirm (C-9, C-11)."""
    from app.abdm.readiness import lab_readiness
    from app.members.models import Member
    from app.orders.service import adult_relative
    from app.security import crypto
    row = await effective_answer(db, order)
    agreed = order_allows(row.decision if row else None, row.channel if row else None, counting=counting_for(order),
                          adult_relative=adult_relative(order), gate=gate)
    binding = await m1_binding(db, order.id)
    if binding is not None and address is not None and binding.abha_address_digest not in crypto.lookup_digests(
            address, purpose="abha_address"):
        binding = None
    lab = await db.get(Member, order.lab_member_id) if order.lab_member_id else None
    ready = lab is not None and (await lab_readiness(db, lab)).ready
    return OrderGate(agreed, binding, ready)


async def order_allowed(db, order, *, gate: str, address: str | None = None) -> bool:
    return (await order_gate(db, order, gate=gate, address=address)).ok


def sms_allowed(decision) -> bool:
    """OD6-2 (ABDM_SMS_NOTIFY_POLICY): OFF; AFTER_AGREEMENT → only after AGREED; ALWAYS → unless DECLINED."""
    from app.results.models import AbhaDecision
    policy = _s().ABDM_SMS_NOTIFY_POLICY
    if policy == "OFF":
        return False
    if policy == "AFTER_AGREEMENT":
        return decision == AbhaDecision.AGREED
    return decision != AbhaDecision.DECLINED


def sms_allowed_for(decision, channel, *, counting: frozenset, adult_relative: bool) -> bool:
    """Review round 1 (P-2) + round 2 (Q-1): the SMS link asks the SHARED gate's agreement question — the SMS policy
    (OD6-2) instead of the link policy, the answer's channel must count, and on an adult relative's order only their own
    AGREED. (Whether discovery could then FIND the order is ``publish``'s question, Q-3.)"""
    from app.results.models import AbhaDecision
    if not sms_allowed(decision):
        return False
    if decision is None:
        return not adult_relative
    if not counts(channel, counting):
        return False
    return not adult_relative or decision == AbhaDecision.AGREED


def discovery_allows(decision) -> bool:
    """OD6-3 (ABDM_DISCOVERY_POLICY): OFF; STRICT_AGREED_ONLY → AGREED; STRICT_UNLESS_DECLINED → unless DECLINED."""
    from app.results.models import AbhaDecision
    policy = _s().ABDM_DISCOVERY_POLICY
    if policy == "OFF":
        return False
    if policy == "STRICT_AGREED_ONLY":
        return decision == AbhaDecision.AGREED
    return decision != AbhaDecision.DECLINED
