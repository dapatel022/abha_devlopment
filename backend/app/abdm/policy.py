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


#: P6-15 + plan 05 G-3/H-3 (security review C-9): on an adult relative's family order only the person's OWN act
#: counts — their answer through the order's link (the phone holder) or with an M1 code sent to the ABHA's own mobile.
#: Never the app's answer, and never a discovery code (a phone OTP is not the ABHA holder's act, C-10).
HOLDER_CHANNELS = frozenset({"ORDER_PHONE_LINK", "ABHA_HOLDER_OTP", "ABDM_PHR_LINK"})
#: Review round 1 (P-1): ABDM_PHR_LINK joins — the person logged in to their OWN ABHA app (ABDM's login, verified
#: callbacks) and linked with the order phone's code: their own act. Discovery still offers an adult relative's order
#: only once their agreement already counts (C-9: the app's yes alone never does).

#: The verifications that BIND an order to an ABHA address (C-11 + review round 1 P-1): an M1 OTP to the ABHA's own
#: mobile, or ABDM's own login of the address through a verified discovery. NEVER a phone OTP (DISCOVERY_LINK).
BINDING_METHODS = ("M1_ABHA_NUMBER_OTP", "M1_ABHA_ADDRESS_OTP", "ABDM_LOGIN_DISCOVERY")


def order_allows(decision, channel, *, adult_relative: bool, gate: str) -> bool:
    """THE gate shared by every path that sends or serves an order's report through ABDM (review C-9): publishing and
    serving (``gate="link"``: the link policy, OD6-1) and discovery, link init and link confirm (``gate="discovery"``:
    OD6-3) — plus, on an adult relative's order, an AGREED answer through a holder's channel."""
    from app.results.models import AbhaDecision
    base = may_queue(decision) if gate == "link" else discovery_allows(decision)
    if not base:
        return False
    return not adult_relative or (decision == AbhaDecision.AGREED and channel is not None
                                  and getattr(channel, "value", channel) in HOLDER_CHANNELS)


def allows_link(decision, channel, *, adult_relative: bool) -> bool:
    return order_allows(decision, channel, adult_relative=adult_relative, gate="link")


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


async def m1_binding(db, order_id):
    """The latest BINDING verification of the order (BINDING_METHODS: M1, or ABDM's login through discovery — never
    a DISCOVERY_LINK row: a phone OTP proves no ABHA)."""
    from sqlalchemy import select

    from app.abdm.models import AbhaVerification
    return (await db.execute(select(AbhaVerification).where(
        AbhaVerification.order_id == order_id, AbhaVerification.method.in_(BINDING_METHODS))
        .order_by(AbhaVerification.seq.desc()).limit(1))).scalar_one_or_none()


async def order_gate(db, order, *, gate: str, address: str | None = None) -> OrderGate:
    """Used by publishing, the send-time gate, serving, and discovery match / link init / link confirm (C-9, C-11)."""
    from app.abdm.readiness import lab_readiness
    from app.members.models import Member
    from app.orders.service import adult_relative
    from app.results.abha import latest
    from app.security import crypto
    row = await latest(db, order.id)
    agreed = order_allows(row.decision if row else None, row.channel if row else None,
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


def sms_allowed_for(decision, channel, *, adult_relative: bool) -> bool:
    """Review round 1 (P-2): the SMS link asks the SHARED gate's agreement question — the SMS policy (OD6-2), and on an
    adult relative's order an AGREED answer through a holder's channel. The app's "yes" alone never texts the
    relative's phone."""
    from app.results.models import AbhaDecision
    if not sms_allowed(decision):
        return False
    return not adult_relative or (decision == AbhaDecision.AGREED and channel is not None
                                  and getattr(channel, "value", channel) in HOLDER_CHANNELS)


def discovery_allows(decision) -> bool:
    """OD6-3 (ABDM_DISCOVERY_POLICY): OFF; STRICT_AGREED_ONLY → AGREED; STRICT_UNLESS_DECLINED → unless DECLINED."""
    from app.results.models import AbhaDecision
    policy = _s().ABDM_DISCOVERY_POLICY
    if policy == "OFF":
        return False
    if policy == "STRICT_AGREED_ONLY":
        return decision == AbhaDecision.AGREED
    return decision != AbhaDecision.DECLINED
