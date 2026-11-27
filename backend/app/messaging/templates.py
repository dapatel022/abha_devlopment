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

import re
import unicodedata
from dataclasses import dataclass

from app.messaging.models import MessageTemplate

#: Bodies that hold a live link, code or OTP (plan 02's invites and claims included).
SECRET_TEMPLATES = frozenset({
    MessageTemplate.OTP, MessageTemplate.MEMBER_INVITE, MessageTemplate.STAFF_INVITE, MessageTemplate.KEY_CLAIM,
    MessageTemplate.CONTACT_CHANGE, MessageTemplate.ORDER_LINK, MessageTemplate.ORDER_SENT,
    MessageTemplate.ORDER_REMINDER, MessageTemplate.ORDER_CHOOSE_AGAIN, MessageTemplate.ORDER_CODE,
    MessageTemplate.RESULT_READY, MessageTemplate.RESULT_CORRECTED,
    MessageTemplate.CRITICAL_RESULT_PATIENT,      # plan 05 review round 1 (G-5): carries the order's results link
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


#: Review round 2 (security M-3): a run of digit groups joined by spaces, dashes or dots ("1800 123 4567").
_DIGIT_RUN = re.compile(r"[0-9]+(?:[ .\-]+[0-9]+)*")
#: A name never carries this many digits in one run: a phone number of any kind (mobile, landline, toll-free 1800/1860).
NAME_MAX_RUN_DIGITS = 6


def safe_name(name: str | None) -> str | None:
    """A member's name for a text: plan 02's name rule AND the order-text identifier check (review round 1, security
    M-2, NB-021, DONT-DO #60) — "Call 98765 43210 Labs" passed the name rule alone — AND (review round 2, security M-3)
    no run of 7 or more digits, however grouped by spaces, dashes or dots (toll-free "1800 123 4567", a landline). None
    when not safe to text."""
    from app.errors import ApiError
    from app.orders.service import _normalise_digits, refuse_identifiers_in_text
    text = _safe(name)
    if text is None:
        return None
    try:
        refuse_identifiers_in_text(text, "name")
    except ApiError:
        return None
    if any(sum(ch.isdigit() for ch in run) > NAME_MAX_RUN_DIGITS for run in _DIGIT_RUN.findall(_normalise_digits(text))):
        return None
    return text


def doctor_name(full_name: str | None) -> str:
    name = safe_name(full_name)
    if name is None:
        return "Your doctor"
    return name if name.lower().startswith(("dr ", "dr.")) else f"Dr. {name}"


def lab_name(legal_name: str | None) -> str:
    return safe_name(legal_name) or "the lab"


@dataclass(frozen=True)
class Orderer:
    """Plan 05 (P5-15): who the patient is told ordered the tests — the doctor ("Dr. X", or "Your doctor" when the name
    is not safe to text) for a clinic's order, the family app's name for a family order (no doctor)."""
    doctor: str | None = None
    app: str | None = None


def ordered_by(o: Orderer) -> str:
    return o.app if o.app is not None else (o.doctor or "Your doctor")


def ask_about(o: Orderer) -> str:
    """Whom the patient asks about the order: never "your clinic" when there is none."""
    return "the app you ordered through" if o.app is not None else "your clinic"


def order_link_choose(o: Orderer, url: str) -> str:
    if o.app is not None:
        return f"Your lab order through {o.app} is ready. Open this link to choose a lab near you: {url}"
    return f"{ordered_by(o)} has ordered lab tests for you. Open this link to choose a lab near you: {url}"


def order_link_suggested(doctor: str, lab: str, url: str) -> str:
    return (f"{doctor} suggests {lab} for your lab tests. You decide: open this link to confirm, or to choose "
            f"another lab: {url}")


def order_sent(o: Orderer, lab: str, url: str, *, code_voided: bool = False) -> str:
    if o.app is not None:
        # Review round 1 (G-3): the holder of the order's phone may change the lab through this link. Round 2 (spec
        # M-1): plain words for what happened and what to do, and a code it held no longer works.
        voided = " Any code sent earlier for this order no longer works." if code_voided else ""
        return (f"Your lab order through {o.app} was sent to {lab}.{voided} Open this link to see it, choose another "
                f"lab or cancel it: {url}")
    return f"Your lab tests ordered by {ordered_by(o)} were sent to {lab}. To see or cancel the order: {url}"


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


def order_stalled(lab: str, o: Orderer = Orderer()) -> str:
    return (f"{lab} accepted your lab order. If you have not given your sample yet, please visit {lab} "
            f"or contact {ask_about(o)}.")


def india_date(moment) -> str:
    """A date as a patient reads it, in India's time zone: "2 Dec 2026"."""
    from zoneinfo import ZoneInfo
    local = moment.astimezone(ZoneInfo("Asia/Kolkata"))
    return f"{local.day} {local:%b %Y}"


def order_code(code: str, until: str) -> str:
    """``until``: the real last day (round 2), never a fixed "7 days" that a cap could make untrue."""
    return (f"Your lab order code is {code}. Show it at any lab on the network until {until}; the lab "
            "will send a code to this phone to confirm it is you. Do not share it otherwise.")


def order_cancelled(o: Orderer) -> str:
    if o.app is not None:
        return f"Your lab order was cancelled through {o.app}."
    return f"Your lab order from {ordered_by(o)} was cancelled by the clinic."


def order_expired(created_on: str, o: Orderer = Orderer()) -> str:
    """``created_on``: the order's real date (round 2) — true whichever limit closed it."""
    ask = "Ask your clinic" if o.app is None else f"Ask {ask_about(o)}"
    return (f"Your lab order of {created_on} was closed because no lab was chosen in time. "
            f"{ask} if you still need the tests.")


def order_paused_not_accepted(lab: str, o: Orderer = Orderer()) -> str:
    """Round 3: the order is still at the lab; the clinic cannot send now, so no "choose another lab"."""
    return f"{lab} has not accepted your lab order yet. Please contact {ask_about(o)}."


def order_paused_lab_cannot(lab: str, o: Orderer = Orderer()) -> str:
    """Round 3: the lab cannot take the order (suspended) and the clinic cannot send now."""
    return f"{lab} can't take your lab order right now. Please contact {ask_about(o)}."


def order_paused(o: Orderer) -> str:
    """Round 2 (O-3): the sender cannot send right now — never "choose another lab", no link."""
    if o.app is not None:
        return f"Your lab order through {o.app} can't be sent right now. Please contact {ask_about(o)}."
    return (f"Your lab order from {ordered_by(o)} can't be sent right now. Please contact your clinic.")


def paused_notice(o: Orderer) -> str:
    """Round 1 (O-3), plan 05 (P5-21): the patient page's notice while the sender cannot send."""
    return f"This order can't be sent right now. Please contact {ask_about(o)}."


def order_access_otp(code: str, minutes: int) -> str:
    return f"Your code to open your lab order is {code}. It expires in {minutes} minutes. Never share it with anyone."


def code_at_lab_otp(lab: str, code: str, minutes: int) -> str:
    return (f"{lab} is asking to take your lab order. Only if you are at {lab} now, tell them this code: {code}. "
            f"It expires in {minutes} minutes. Otherwise ignore this message.")


# =========================================================================== plan 04B: results
# Never a test name, a value, a flag or a unit: a family member reading the phone learns nothing clinical, and a text to
# a doctor or an admin never names the patient (ruling R4B-9).


def result_ready(lab: str, url: str, *, complete: bool, some_not_done: bool = False) -> str:
    if complete:
        not_done = " Some tests could not be done; the page says which." if some_not_done else ""
        return (f"Your lab results from {lab} are ready.{not_done} Open this link to see and download them: {url}")
    return (f"Some of your lab results from {lab} are ready; the rest will follow. Open this link to see them: "
            f"{url}")


def result_corrected(lab: str, url: str) -> str:
    return f"{lab} has issued a corrected lab report for you. Open this link to see it: {url}"


def result_overdue(lab: str, o: Orderer = Orderer()) -> str:
    return (f"Your lab results from {lab} are taking longer than expected. Please contact {lab} or {ask_about(o)} "
            "if you have questions.")


def result_withdrawn(lab: str, *, has_doctor: bool = True) -> str:
    """Round 2 (D-3): no link, no reason text (it may name another patient). Round 3 (spec m-N8): "your doctor" only
    when the order has one (family orders, plan 05, use the R4B-15 wording)."""
    if has_doctor:
        return (f"{lab} has withdrawn a lab report on your order that was issued in error. Your doctor has been told. "
                "Please contact your clinic if you have questions.")
    return (f"{lab} has withdrawn a lab report on your order that was issued in error. Please contact {lab} or a "
            "doctor if you have questions.")


def result_not_performed(lab: str, *, has_doctor: bool = True) -> str:
    """Round 2 (D-5): none of the tests could be done."""
    if has_doctor:
        return (f"{lab} could not perform the tests on your lab order. Your doctor has been told. Please contact your "
                "doctor about what to do next.")
    return (f"{lab} could not perform the tests on your lab order. Please contact {lab} or a doctor about what to do "
            "next.")


def result_updated(lab: str) -> str:
    """Round 3 (E-5): the merged follow-up — no new link (the earlier one still opens the current results)."""
    return (f"Your lab results from {lab} have been updated. Open the link in our earlier message to see the latest "
            "version.")


def result_link(lab: str, url: str) -> str:
    """Round 3 (spec m-N5): the clinic resends the link while no result is current (a report was withdrawn)."""
    return f"Open this link to follow your lab order at {lab}: {url}"


def critical_doctor_reminder(lab: str, clinic: str, url: str) -> str:
    """Round 2 (D-1): nobody else at the clinic could be reached; the ordering doctor is reminded once."""
    return (f"URGENT REMINDER: the critical result from {lab} for an order from {clinic} is still not acknowledged. "
            f"Please open your dashboard now: {url}")


def critical_unreached_lab(clinic: str) -> str:
    """Round 2 (D-1): to the lab — no patient, test or value."""
    return (f"URGENT: a critical result you reported for {clinic} has not been acknowledged and the doctor could not "
            "be reached by text. Please phone the clinic now. Your dashboard shows the order.")


def critical_doctor(lab: str, clinic: str, url: str) -> str:
    return (f"URGENT: {lab} reported a critical result for an order from {clinic}. Please open your dashboard now "
            f"and acknowledge it: {url}")


def critical_escalation(lab: str, minutes: int, url: str, *, at_once: bool = False) -> str:
    """Round 1 (spec M-2): the at-once path (nothing could reach the doctor) says so — it never claims a wait."""
    if at_once:
        return (f"URGENT: a critical result from {lab} needs a doctor now. The ordering doctor could not be reached "
                f"directly. Please open the dashboard now: {url}")
    return (f"URGENT: a critical result from {lab} has not been acknowledged by the ordering doctor for {minutes} "
            f"minutes. Please open the dashboard now: {url}")


def critical_patient(lab: str, lab_phone: str | None, ref: str, url: str, *, corrected: bool = False,
                     complete: bool = False, some_not_done: bool = False) -> str:
    """Design §4.2a, family orders (no doctor): the lab's plain message, with the lab's phone number. Review round 1
    (G-5): the order's short reference (a family sharing one phone can tell which order) and its RESULT link — no name,
    relationship, test or value. Review round 2 (H-6): it is that report's results text, so it says what kind of report
    it is in the words the normal texts use — corrected; all ready (some tests could not be done); or some ready, the
    rest will follow."""
    call = f" You can call {lab} on {lab_phone}." if lab_phone else ""
    if corrected:
        lead = f"{lab} has corrected a lab report on lab order {ref}, and one result needs a doctor's attention soon."
    else:
        lead = f"One result from {lab} on lab order {ref} needs a doctor's attention soon."
    if complete:
        state = " All your lab results on this order are ready." + (
            " Some tests could not be done; the page says which." if some_not_done else "")
    else:
        state = " Some of your lab results on this order are ready; the rest will follow."
    see = "See the corrected report here" if corrected else "See it here"
    return f"{lead} Please contact a doctor today.{state} {see}: {url}{call} If you feel unwell, seek care now."


def phone_daily_summary(*, family: bool) -> str:
    """Plan 05 (P5-19), review round 1 (G-1/G-2, spec M-1): ONE morning text per (sender, phone) — no link (it may
    cover several orders), no order, no lab; "since our last message" (it may cover several days); the app or the
    clinic, never both. Review round 2 (H-8): no "open the latest link" promise — that link may have expired (30 days
    for results, 8 days for a choice) or never existed (an app-chosen order); it says who sends a new one."""
    if family:
        return ("Since our last message you had more updates about your lab orders than we text in one day. To see "
                "them, open the app you ordered through, or ask it to send you a new link.")
    return ("Since our last message you had more updates about your lab orders than we text in one day. To see them, "
            "ask your clinic to send you a new link.")


def critical_no_doctor_lab(app: str) -> str:
    """Plan 05 (P5-13): to the lab, at once — no patient, test or value (R4B-9)."""
    return (f"URGENT: a critical result you reported is on an order with no doctor (ordered through {app}). The "
            "patient was texted to contact a doctor today. Please phone the patient now; your dashboard or lab software "
            "shows the number.")


def critical_no_doctor_lab_reminder(app: str) -> str:
    """Plan 05 (P5-13): ONE reminder when nobody recorded "patient contacted" in time."""
    return (f"REMINDER: the critical result you reported on an order with no doctor (ordered through {app}) is not "
            "yet marked \"patient contacted\". Please phone the patient now and mark it on your dashboard or in your "
            "lab software.")
