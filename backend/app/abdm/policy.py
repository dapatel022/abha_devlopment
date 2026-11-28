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


#: P6-15: on an adult relative's family order only the ABHA holder's own act counts.
HOLDER_CHANNELS = frozenset({"ABHA_HOLDER_OTP", "ABDM_PHR_LINK"})


def allows_link(decision, channel, *, adult_relative: bool) -> bool:
    if not may_queue(decision):
        return False
    return not adult_relative or (channel is not None and getattr(channel, "value", channel) in HOLDER_CHANNELS)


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
