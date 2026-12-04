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
from dataclasses import dataclass

from app.messaging.models import MessageTemplate

#: Bodies that hold a live link, code or OTP (plan 02's invites and claims included).
SECRET_TEMPLATES = frozenset({
    MessageTemplate.OTP, MessageTemplate.MEMBER_INVITE, MessageTemplate.STAFF_INVITE, MessageTemplate.KEY_CLAIM,
    MessageTemplate.CONTACT_CHANGE, MessageTemplate.ORDER_LINK, MessageTemplate.ORDER_SENT,
    MessageTemplate.ORDER_REMINDER, MessageTemplate.ORDER_CHOOSE_AGAIN, MessageTemplate.ORDER_CODE,
    MessageTemplate.RESULT_READY, MessageTemplate.RESULT_CORRECTED,
    MessageTemplate.CRITICAL_RESULT_PATIENT,      # plan 05 review round 1 (G-5): carries the order's results link
    MessageTemplate.ABDM_LINK_OTP,                # plan 06: the code that links a lab report to an ABHA app
    MessageTemplate.PATIENT_NEW_LINK,             # plan WEB B1a: the new link the patient asked for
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


#: Review round 2 (security M-3, then S-1): a name for a text carries at most this many digits IN TOTAL, whatever
#: separates them — a phone number of any kind (mobile, landline, toll-free 1800/1860) has 7 or more. Counting runs
#: between chosen separators let "1800,123,4567" through (DONT-DO #73).
NAME_MAX_DIGITS = 6


def safe_name(name: str | None) -> str | None:
    """A member's name for a text: plan 02's name rule AND the order-text identifier check (review round 1, security
    M-2, NB-021, DONT-DO #60) — "Call 98765 43210 Labs" passed the name rule alone — AND (review round 2, security M-3 /
    S-1) no more than 6 digits in total, whatever separates them (toll-free "1800,123,4567", a landline). None when not
    safe to text."""
    from app.errors import ApiError
    from app.orders.service import _normalise_digits, refuse_identifiers_in_text
    text = _safe(name)
    if text is None:
        return None
    try:
        refuse_identifiers_in_text(text, "name")
    except ApiError:
        return None
    if sum(ch.isdigit() for ch in _normalise_digits(text)) > NAME_MAX_DIGITS:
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
    is not safe to text) for a clinic's order, the family app's name for a family order (no doctor). Review round 3
    (J-4): ``relative`` — an ADULT relative's family order: the person reading the phone may have ordered nothing."""
    doctor: str | None = None
    app: str | None = None
    relative: bool = False


def ordered_by(o: Orderer) -> str:
    return o.app if o.app is not None else (o.doctor or "Your doctor")


def ask_about(o: Orderer) -> str:
    """Whom the patient asks about the order: never "your clinic" when there is none; never "the app you ordered
    through" to an adult relative, who ordered nothing (review round 3, J-4)."""
    if o.app is None:
        return "your clinic"
    if o.relative:
        return f"the family member who ordered this for you through {o.app}"
    return "the app you ordered through"


#: Plan WEB B1b/B2: the button on the patient's own page that texts a new link to the order's phone
#: (``POST /api/v1/patient-links/renew``; a test checks the route exists while this wording names it).
SELF_SERVICE_BUTTON = "Text me a new link"


def get_new_link(o: Orderer, what: str = "link", *, button: bool = True) -> str:
    """Review round 3 (J-3): who sends THIS person a new link — an instruction the API honours (the clinic's or the app's
    resend). "Open <app>" only for the account holder (J-3); an adult relative asks the family member who ordered.
    Plan WEB B2: first the patient's own self-service (B1b: the button on the page their earlier link opens — it works
    for an expired link too), then whoever can resend. ONE function for the page and the texts. Web review round 2
    (API2-10): a TEXT passes ``button=False`` — its reader may have lost the link that opens that page, and a live page
    has no such button; the texts' own way to a new link is ``/o/new`` (``summary_new_link``, behind its switch)."""
    if o.app is None:
        other = f"ask your clinic for a new {what}"
    elif o.relative:
        other = f"ask {ask_about(o)} for a new {what}"
    else:
        other = f"open {o.app} to get a new {what}"
    if not button:
        return other
    return f'press "{SELF_SERVICE_BUTTON}" on your order page, or {other}'


def ordered_by_line(o: Orderer) -> str:
    """Plan WEB B2 (J-4): who ordered, as the patient's page says it — never "you ordered" to an adult relative."""
    if o.app is None:
        return f"Ordered by {ordered_by(o)}"
    if o.relative:
        return f"Ordered for you by a family member through {o.app}"
    return f"Ordered through {o.app}"


#: Plan WEB B2 (family note §12 (a); owner decision OD-W4 — with the lawyer, OD-2): the four fixed sentences that say on
#: what basis a family order was placed. ``{app}`` is the app's safe display name.
CONSENT_BASIS_PLAIN = {
    "SELF": "You placed this order for yourself through {app}.",
    "PARENT_OR_GUARDIAN_OF_MINOR": "A parent or guardian placed this order for a child through {app}.",
    "ADULT_PATIENT_AGREED": "A family member placed this order for you through {app} and said that you agreed to these "
                            "tests.",
    "LAWFUL_GUARDIAN_OF_ADULT": "A family member placed this order for you through {app} and said that they are your "
                                "lawful guardian.",
}


def consent_basis_plain(basis: str | None, o: Orderer) -> str | None:
    """None for a clinic's order (no consent basis is recorded for it)."""
    if basis is None or o.app is None:
        return None
    return CONSENT_BASIS_PLAIN[basis].format(app=o.app)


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


def patient_new_link(o: Orderer, url: str, ref: str) -> str:
    """Plan WEB task B1a (O-5, W-3): the new link the patient asked for on the web page ("Text me a new link"), to the
    ORDER's phone only. Names the order's short reference (a family sharing one phone can tell which order) and who
    ordered it — never a test, a value, a name or a lab. Says what to do if the reader did not ask (DLT wording,
    owner decision OD-W3). Web review round 2 (UX2-15): never "ignore this message" — this is now the only link that
    works."""
    if o.app is not None:
        whose = f"lab order {ref} placed through {o.app}"
    else:
        whose = f"lab order {ref} from {ordered_by(o)}"
    return (f"Here is the new link you asked for to your {whose}: {url} {NEW_LINK_NOT_ASKED}")


#: Web review round 2 (UX2-15, API2-10): the coordinator's exact sentence — a person who did not ask still has a working
#: link only in this text.
NEW_LINK_NOT_ASKED = ("If you did not ask for it, you can still use this link; your earlier link no longer works. "
                      "Never share it.")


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
    rest will follow. Review round 3 (J-6): at most 3 SMS segments (GSM-7) in every state with the longest allowed lab
    name — measured by ``tests/test_plan05_round3.py``; the lab is named once and the page says which tests."""
    call = f" Call the lab on {lab_phone}." if lab_phone else ""      # round 3 (J-6): the lab is named once already
    if corrected:
        lead = f"{lab} has corrected a lab report on lab order {ref}, and one result needs a doctor's attention soon."
    else:
        lead = f"One result from {lab} on lab order {ref} needs a doctor's attention soon."
    if complete:
        state = " All your lab results on this order are ready." + (
            " Some tests could not be done." if some_not_done else "")
    else:
        state = " Some of your lab results on this order are ready; the rest will follow."
    see = "See the corrected report here" if corrected else "See it here"
    return f"{lead} Please contact a doctor today.{state} {see}: {url}{call} If you feel unwell, seek care now."


SUMMARY_HEAD = "Since our last message you had more updates about your lab orders than we text in one day."


def summary_line(kind: str, ref: str, o: Orderer, lab: str | None = None, *, live_link: bool = False) -> str:
    """Review round 3 (J-3, DONT-DO #70): ONE order of the morning summary, worded for the order's state AT SUMMARY TIME
    with an instruction the system honours in that state (each proven through the API by a test):
    ``choose`` (waiting for a lab: a new link, which the clinic or app can send), ``not_accepted`` (at a lab that has not
    accepted: a new link to choose another), ``paused`` (the sender cannot send), ``accepted`` (visit the lab — what the
    held "stalled" text said), ``testing`` (contact the lab), ``results`` / ``results_partial`` (the results link we
    sent, while it works; otherwise a new results link), ``closed``; anything else: whom to ask."""
    head = f"Lab order {ref}"
    if kind == "choose":
        return f"{head}: to choose a lab, {get_new_link(o, button=False)}."
    if kind == "not_accepted":
        return f"{head} is waiting for {lab} to accept it; to choose another lab, {get_new_link(o, button=False)}."
    if kind == "paused":
        return f"{head} can't be sent right now; please contact {ask_about(o)}."
    if kind == "accepted":
        return f"{head} is at {lab}; if you have not given your sample yet, please visit {lab}."
    if kind == "testing":
        return f"{head} is being tested at {lab}; contact {lab} if you have questions."
    if kind in ("results", "results_partial"):
        ready = ("some results from {lab} are ready, the rest will follow" if kind == "results_partial"
                 else "results from {lab} are ready").format(lab=lab)
        how = "use the results link we sent you" if live_link else get_new_link(o, "results link", button=False)
        return f"{head}: {ready}; {how}."
    if kind == "closed":
        return f"{head} is closed."
    return f"{head}: please contact {ask_about(o)}."


def summary_new_link(web_base_url: str) -> str:
    """Plan WEB B1d (behind ``PHONE_SUMMARY_NEW_LINK_LINE``, off until OD-W3 and DLT): the patient's own way to a new
    link for an order the summary names — ``/o/new`` takes this phone number and the order's reference (B1c)."""
    return f"Lost your link? Open {web_base_url}/o/new and enter this phone number and the order reference."


def summary_more(n: int, o: Orderer) -> str:
    """Orders past the ones listed by name (the text stays short)."""
    orders = f"{n} more lab order{'s' if n != 1 else ''}"
    if o.app is None:
        return f"Ask your clinic about {orders}."
    if o.relative:
        return f"Ask the family member who ordered them through {o.app} about {orders}."
    return f"Open {o.app} to see {orders}."


def phone_daily_summary(lines: list[str], *, more: str | None = None, app: str | None = None) -> str:
    """Plan 05 (P5-19), review round 1 (G-1/G-2, spec M-1): ONE morning text per (sender, clinic, phone) — no link;
    "since our last message" (it may cover several days); the app or the clinic, never both. Review round 2 (H-8): no
    "open the latest link" promise. Review round 3 (J-3): each order it covers by its short reference, with an
    instruction that works in that order's state (``summary_line``). ``lines`` empty (held texts recorded before their
    orders were): an instruction that works whatever the state — contact the lab, or whoever ordered."""
    if not lines:
        who = "your clinic" if app is None else f"the person who ordered the tests through {app}"
        return f"{SUMMARY_HEAD} To see them, contact the lab or {who}."
    return " ".join([SUMMARY_HEAD, *lines, *([more] if more else [])])


#: Review round 3 (J-6): GSM 03.38 — the basic set (one septet each) and the extension set (two septets each).
_GSM_BASIC = frozenset("@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?¡ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                       "ÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà")
_GSM_EXTENSION = frozenset("^{}\\[~]|€\f")


def sms_segments(text: str) -> tuple[str, int, int]:
    """(encoding, length in units, SMS segments): GSM-7 160 for one segment, 153 per segment when longer; UCS-2 (any
    character outside GSM-7, e.g. a Hindi lab name) 70, then 67 per segment."""
    if all(ch in _GSM_BASIC or ch in _GSM_EXTENSION for ch in text):
        units = sum(2 if ch in _GSM_EXTENSION else 1 for ch in text)
        return "GSM-7", units, 1 if units <= 160 else -(-units // 153)
    return "UCS-2", len(text), 1 if len(text) <= 70 else -(-len(text) // 67)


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


# ---- plan 07 (P7-17): to a LAB's contact about its own invoices. Amounts and dates come formatted (format_inr, D Mon
# YYYY). Review round 1: an overdue / past-grace text names everything still unpaid (one text per lab, not per
# invoice) and the month of the oldest unpaid invoice; "listing not affected" is promised only while suspension for
# non-payment is switched off (``suspension_possible`` = BILLING_NON_PAYMENT_SUSPENSION_ALLOWED; spec M-2); no text
# points at a dashboard or an API (review round 3, spec M-7).
NETWORK_FALLBACK = "The order network"


def _billing_contact(contact: str | None, *, details: bool) -> str:
    """Review round 3 (spec M-7): name the network's support phone / email when set; otherwise "contact the network
    team" — never an API (a lab without software has none). A price list with any price needs a support setting
    (``prices.load_price_list``), so money texts normally carry it."""
    who = f"contact the network on {contact}" if contact else "contact the network team"
    return f"For the details, {who}." if details else f" For questions or to pay, please {who}."


def billing_statement_issued(network: str | None, month: str, amount: str | None, due: str, *,
                             invoice_total: str | None = None, contact: str | None = None) -> str:
    """Review round 2 (data M-4): ``amount`` is what is still DUE on the invoice after its credit notes and the money
    already received; None = nothing is due (a credit covers it)."""
    head = f"{network or NETWORK_FALLBACK}: your statement for {month} is ready. "
    if amount is None:
        due_line = (f"Nothing is due: credits or payments already cover its {invoice_total}. " if invoice_total
                    else "Nothing is due: credits or payments already cover it. ")
    elif invoice_total and invoice_total != amount:
        due_line = (f"Amount due {amount} by {due} (the invoice is {invoice_total}, less what was already credited "
                    "or paid). ")
    else:
        due_line = f"Amount due {amount} by {due}. "
    return head + due_line + _billing_contact(contact, details=True)


def billing_overdue(network: str | None, amount: str, month: str, due: str, *, suspension_possible: bool,
                    contact: str | None = None) -> str:
    """Review round 2 (L-2): ``amount`` is only what is on invoices past their due date. Review round 3 (spec M-7): the
    support contact (or "the network team")."""
    effect = ("Your orders and results are not affected." if suspension_possible
              else "Your orders, results and listing are not affected.")
    return (f"{network or NETWORK_FALLBACK}: {amount} is overdue (the oldest part, for {month}, was due on {due}). "
            f"{effect}{_billing_contact(contact, details=False)}")


def billing_past_grace(network: str | None, amount: str, month: str, days: int, *, suspension_possible: bool,
                       also_overdue: str | None = None, contact: str | None = None) -> str:
    """Review round 2 (L-2): ``amount`` is only what is past its due date + grace; ``also_overdue`` the further amount
    past its due date only (one text names both)."""
    effect = ("The network may stop new orders to your lab until it is paid; orders already sent to you and your "
              "results are not affected." if suspension_possible
              else "Your orders, results and listing are not affected.")
    further = f", and a further {also_overdue} is overdue" if also_overdue else ""
    return (f"{network or NETWORK_FALLBACK}: {amount} is unpaid and more than {days} days overdue (the oldest part is "
            f"for {month}){further}. {effect}{_billing_contact(contact, details=False)}")
