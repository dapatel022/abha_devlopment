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
HOLDER_CHANNELS = frozenset({"ORDER_PHONE_LINK", "ABHA_HOLDER_OTP"})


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


async def order_allowed(db, order, *, gate: str) -> bool:
    """``order_allows`` for an order's LATEST answer (the caller holds the order lock where it matters)."""
    from app.orders.service import adult_relative
    from app.results.abha import latest
    row = await latest(db, order.id)
    return order_allows(row.decision if row else None, row.channel if row else None,
                        adult_relative=adult_relative(order), gate=gate)


def sms_allowed(decision) -> bool:
    """OD6-2 (ABDM_SMS_NOTIFY_POLICY): OFF; AFTER_AGREEMENT → only after AGREED; ALWAYS → unless DECLINED."""
    from app.results.models import AbhaDecision
    policy = _s().ABDM_SMS_NOTIFY_POLICY
    if policy == "OFF":
        return False
    if policy == "AFTER_AGREEMENT":
        return decision == AbhaDecision.AGREED
    return decision != AbhaDecision.DECLINED


def discovery_allows(decision) -> bool:
    """OD6-3 (ABDM_DISCOVERY_POLICY): OFF; STRICT_AGREED_ONLY → AGREED; STRICT_UNLESS_DECLINED → unless DECLINED."""
    from app.results.models import AbhaDecision
    policy = _s().ABDM_DISCOVERY_POLICY
    if policy == "OFF":
        return False
    if policy == "STRICT_AGREED_ONLY":
        return decision == AbhaDecision.AGREED
    return decision != AbhaDecision.DECLINED
