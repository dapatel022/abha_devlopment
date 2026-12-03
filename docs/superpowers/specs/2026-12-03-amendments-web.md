# Amendments to the lab-order design — the web app's backend additions (plan WEB, Part B)

**Status: PROPOSED — for the owner to confirm.** Written 2026-12-03 with plan
`docs/superpowers/plans/2026-12-03-plan-web-dashboards.md` (Part B). The approved design
(`2026-11-23-lab-order-network-design.md`) is NOT edited. This note records what the backend builder added for the web
pages, with the cost and the failure cases of each, and the questions only the owner can answer. Every number below was
measured by a test named beside it (DONT-DO #71).

> **THE SHORT VERSION**
>
> - **"Text me a new link" (O-5) is built (B1a–B1c)**: a patient whose link expired, or who lost the text, can get a
>   new one — texted ONLY to the phone the order was placed with. Built with the recommended answers to **OD-W3**:
>   at most **2 per order per India day, 10 minutes apart**; a results link only while the latest report is younger
>   than **90 days** (`PATIENT_SELF_LINK_RESULTS_WINDOW_DAYS`). It never uses up the clinic's resends, the lab's result
>   texts, the routine-text ceiling or a family app's budget.
> - **It needs a new text registered with DLT before real patients** (`PATIENT_NEW_LINK`, wording in §1.2).
> - **Go-live gate (NB-022):** the hosting proxy MUST rate-limit `/api/v1/patient-links/renew` and `/find` per IP.
>   Without it, anyone can make the network text a known phone up to 2 links per order per day.
> - Decisions for you: **OD-W3** (limits, the 90-day window, the wording), the DLT text, and the questions in §9.

## 1. "Text me a new link" — the groundwork (task B1a)

### 1.1 What was built
- A link the PATIENT asked for is marked (`patient_links.requested_by_patient`; the database refuses a link marked as
  asked for by both the patient and the clinic).
- It is texted through its own message, `PATIENT_NEW_LINK`, to the order's own phone. The message is **essential**:
  never held above the per-phone ceiling, never merged, never throttled.
- **Its own limits, per ORDER** (never per phone across senders — DONT-DO #62): at most
  `PATIENT_SELF_LINKS_PER_ORDER_PER_INDIA_DAY` = 2 per India day (the database's clock), and none within
  `PATIENT_SELF_LINK_MIN_MINUTES` = 10 minutes of the order's last one. Above a limit, nothing is sent and the page's
  answer is the same as when something was sent.
- **Never anyone else's budget:** the clinic's 5 links per order per day (`_counts_for_resend`), the lab's automatic
  result texts (`_automatic_result_links_today`), the per-phone routine-text ceiling (`texts_today`) and a family app's
  20-texts-a-day budget (`app_action` false) all ignore it. Tests: `tests/test_web_self_link_base.py`.
- **Which link:** a RESULTS link when the order has results (a report exists and the order is REPORT_READY, COMPLETED,
  IN_TESTING after a withdrawal, or CLOSED_NOT_PERFORMED) and its latest report is younger than 90 days; otherwise a
  CHOICE link while the patient may still choose a lab (waiting for a choice, a confirmation, or at a lab that has not
  accepted) and the sender can send; otherwise nothing.
- Every link sent is audited (`order.link_self_requested`: the order id, CHOICE or RESULT, and RENEW or FIND — no
  phone, no name, no token).

### 1.2 The new text (needs DLT registration)
"Here is the new link you asked for to your lab order ABCD-EFGH from Dr. Rao: <link> If you did not ask for it, ignore
this message; your earlier link no longer works." (A family order: "… lab order ABCD-EFGH placed through <app>: …".)

- It names the order's short reference (a family sharing one phone can tell which order) and who ordered it. It never
  names a test, a value, the patient or a lab.
- **Measured length:** 236–306 characters, **2 SMS segments** (GSM-7) with the longest allowed doctor or app name (60
  characters) and a 40-character web address. A Hindi app or doctor name makes the text UCS-2: about 5 segments.

### 1.3 Costs and failure cases
- **No link for an order that is at a lab after it accepted** (ACCEPTED, SAMPLE_COLLECTED, IN_TESTING without a report):
  the plan's rule sends nothing there — the patient has nothing to choose and no results yet. The page tells them whom
  to ask. Cost if wrong: a patient who wants to cancel or see the lab's address cannot get a link themselves.
- **After 90 days** a results link is not sent; the patient asks the clinic or app (which can still resend).
- A stranger who knows a phone number and an order reference can make the network text that phone (at most 2 a day per
  order). The text says "if you did not ask for it, ignore this message". The proxy limit is the go-live gate.
- Every new link replaces the previous one (one live link per order): a stranger's press means the patient must use
  the newest text.

## 9. Questions for the owner (added by Part B)
- **OD-W3:** confirm 2 per order per India day, 10 minutes apart, and the 90-day results window.
- **DLT:** register the `PATIENT_NEW_LINK` wording above (or give us the registered wording).
