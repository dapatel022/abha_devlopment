"""Fixed texts of the messages sent to patients about an order (plan 04A).

★ FIXED TEMPLATES. A message carries only: the doctor's and the lab's name (each passed through the same rule as
  plan 02's member names, or replaced by a neutral word), a link, a code, a lab's address line. Never test names
  (a family member reading the phone learns nothing clinical), never a price, never the clinical note.
★ A doctor's suggestion is always said plainly — "Dr X suggests <lab>" (design §4.1 ②, §5; carry-forward: mode ②
  only). The patient's own list (mode ③) carries no doctor marks.
★ Which templates carry a live secret (a link, a code, an OTP): those bodies are redacted after delivery by a real
  provider, and after ``MESSAGE_SECRET_RETENTION_HOURS`` in local capture (ruling M-2).
"""

from __future__ import annotations

import unicodedata

from app.messaging.models import MessageTemplate

#: Bodies that hold a live link, code or OTP (plan 02's invites and claims included).
SECRET_TEMPLATES = frozenset({
    MessageTemplate.OTP, MessageTemplate.MEMBER_INVITE, MessageTemplate.STAFF_INVITE, MessageTemplate.KEY_CLAIM,
    MessageTemplate.CONTACT_CHANGE, MessageTemplate.ORDER_LINK, MessageTemplate.ORDER_SENT,
    MessageTemplate.ORDER_REMINDER, MessageTemplate.ORDER_CHOOSE_AGAIN, MessageTemplate.ORDER_CODE,
})
REDACTED_BODY = "[redacted: this message held a one-time link or code]"

#: Typographic dashes people put in names ("City Labs – Koramangala") are shown as a plain hyphen.
_DASHES = dict.fromkeys(map(ord, "‐‑‒–—−"), "-")


def _safe(name: str | None) -> str | None:
    """Plan 02's rule for names in outbound messages (letters, digits, a little punctuation; no domains, no phone-like
    digit runs), after turning typographic dashes into hyphens."""
    from app.joining.service import MESSAGE_NAME_MAX, _allowed_char, _looks_like_domain_or_number
    if not name:
        return None
    text = unicodedata.normalize("NFKC", name).translate(_DASHES).strip()
    if (not text or len(text) > MESSAGE_NAME_MAX or not all(_allowed_char(ch) for ch in text)
            or _looks_like_domain_or_number(text)):
        return None
    return text


def doctor_name(full_name: str | None) -> str:
    name = _safe(full_name)
    if name is None:
        return "Your doctor"
    return name if name.lower().startswith(("dr ", "dr.")) else f"Dr. {name}"


def lab_name(legal_name: str | None) -> str:
    return _safe(legal_name) or "the lab"


def order_link_choose(doctor: str, url: str) -> str:
    return f"{doctor} has ordered lab tests for you. Open this link to choose a lab near you: {url}"


def order_link_suggested(doctor: str, lab: str, url: str) -> str:
    return (f"{doctor} suggests {lab} for your lab tests. You decide: open this link to confirm, or to choose "
            f"another lab: {url}")


def order_sent(doctor: str, lab: str, url: str) -> str:
    return f"Your lab tests ordered by {doctor} were sent to {lab}. To see or cancel the order: {url}"


def order_reminder(url: str) -> str:
    return f"Your lab tests are still waiting for you to choose a lab. Open this link: {url}"


def order_choose_again(lab: str, url: str, *, why: str = "declined") -> str:
    """``why``: declined | not_accepted | released | did_not_respond | unavailable (plain words for each)."""
    if why == "not_accepted":
        return f"{lab} has not accepted your lab order yet. You can wait, or choose another lab: {url}"
    if why == "released":
        return f"{lab} can no longer do your tests. Please choose another lab: {url}"
    if why == "did_not_respond":
        return f"{lab} did not respond to your lab order. Please choose another lab: {url}"
    return f"{lab} cannot take your lab order. Please choose another lab: {url}"


def order_recollection(lab: str) -> str:
    return f"{lab} needs to take your sample again for your lab tests. Please visit or contact {lab} soon."


def order_stalled(lab: str) -> str:
    return (f"{lab} accepted your lab order. If you have not given your sample yet, please visit {lab} "
            "or contact your clinic.")


def india_date(moment) -> str:
    """A date as a patient reads it, in India's time zone: "2 Dec 2026"."""
    from zoneinfo import ZoneInfo
    local = moment.astimezone(ZoneInfo("Asia/Kolkata"))
    return f"{local.day} {local:%b %Y}"


def order_code(code: str, until: str) -> str:
    """``until``: the real last day (round 2), never a fixed "7 days" that a cap could make untrue."""
    return (f"Your lab order code is {code}. Show it at any lab on the network until {until}; the lab "
            "will send a code to this phone to confirm it is you. Do not share it otherwise.")


def order_cancelled(doctor: str) -> str:
    return f"Your lab order from {doctor} was cancelled by the clinic."


def order_expired(created_on: str) -> str:
    """``created_on``: the order's real date (round 2) — true whichever limit closed it."""
    return (f"Your lab order of {created_on} was closed because no lab was chosen in time. "
            "Ask your clinic if you still need the tests.")


def order_paused_not_accepted(lab: str) -> str:
    """Round 3: the order is still at the lab; the clinic cannot send now, so no "choose another lab"."""
    return f"{lab} has not accepted your lab order yet. Please contact your clinic."


def order_paused_lab_cannot(lab: str) -> str:
    """Round 3: the lab cannot take the order (suspended) and the clinic cannot send now."""
    return f"{lab} can't take your lab order right now. Please contact your clinic."


def order_paused(doctor: str) -> str:
    """Round 2 (O-3): the sender cannot send right now — never "choose another lab", no link."""
    return (f"Your lab order from {doctor} can't be sent right now. Please contact your clinic.")


def order_access_otp(code: str, minutes: int) -> str:
    return f"Your code to open your lab order is {code}. It expires in {minutes} minutes. Never share it with anyone."


def code_at_lab_otp(lab: str, code: str, minutes: int) -> str:
    return (f"{lab} is asking to take your lab order. Only if you are at {lab} now, tell them this code: {code}. "
            f"It expires in {minutes} minutes. Otherwise ignore this message.")
