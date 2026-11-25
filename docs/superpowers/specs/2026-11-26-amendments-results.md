# Amendments to the lab-order design — results (plan 04B)

**Status: PROPOSED — for the owner to confirm.** Written 2026-11-26 after plan 04B's review round 1.
**Amends:** `2026-11-23-lab-order-network-design.md`, mostly §4.2 (results), §4.2a (critical results), §4.2b
(corrected reports) and §4.3 (timers). Everything below is built and tested. Each item can be changed or reversed;
where it is a setting, the setting is named.

## Why this note exists
Building plan 04B, and its first independent review, turned up situations the approved design did not decide. A ruling
was made for each so the build could continue: R4B-1 to R4B-16 by the builder, O-1 to O-6 by the coordinator on the
owner's behalf. These change what doctors, clinic staff, labs and patients see, so the owner should confirm them.

Each item is marked **[confirm]** (the owner is asked to decide) or **[for information]** (technical, or follows from
the design or the law; no decision needed).

## A. How reports work

### 1. Report files are encrypted by the network itself (R4B-1, R4B-2) **[for information]**
Every report PDF is encrypted with its own random key before it is stored; that key is itself encrypted with the
network's protected-data key. Someone who gets into the file storage alone sees only scrambled bytes. The storage
account the service uses can add files and read them, but cannot list, replace or delete them (round 1).

### 2. Downloads always go through the network, as short links (R4B-3) **[confirm]**
Opening a report gives a link that works for **5 minutes** (`REPORT_LINK_TTL_SECONDS`). The link may be used more than
once in those 5 minutes (coordinator ruling: no single use), but **at every download the network checks again that the
person or system who asked is still allowed**: the clinic's key not revoked, the EHR still authorised by the clinic, the
staff member still a member, the patient's link still the current one (round 1). Every download is recorded.
The downloaded file cannot run anything in a browser.

### 3. A lab uploads the PDF first, then describes it (R4B-4) **[for information]**
Two steps: upload the PDF (up to 20 MB, `REPORT_MAX_BYTES`), then say which tests it covers and, optionally, the
values. An upload must be attached within 24 hours (`REPORT_FILE_ATTACH_HOURS`). At most **10 unattached uploads per
order per day** (`REPORT_UNATTACHED_FILES_PER_ORDER_PER_DAY`, round 1).

### 4. Reports can come in parts; a reported result changes only by a correction (R4B-5) **[confirm]**
A lab can report some tests first (the order shows "report ready") and the rest later ("completed"). Once a test is
reported, its result changes only through a **corrected report** with a reason (value error, transcription error, wrong
reference range, retested, added information, other). The old report is kept for doctors, the clinic and the lab.

### 5. A final report may repeat earlier results, if they are identical (O-3) **[confirm]**
Many labs print one cumulative final report. It is accepted: tests already reported may appear again **if their values
are exactly the same** (13.5 and 13.50 count as the same). If a repeated value differs, the report is refused with a
message naming the test and saying to send a correction instead. A report that only repeats earlier tests is refused
("nothing new").

### 6. Lab software must send values; the web page need not (R4B-6, O-4) **[confirm]**
A lab typing into the web page may upload only the PDF. Lab software connected by key must send at least one value per
newly reported test; for narrative tests (for example a culture or a smear) a written value is enough.

### 7. A lab can mark a test "not performed" (O-1) **[confirm]**
After a sample, if a test cannot be done, the lab marks it **not performed** with a reason (sample unsuitable,
recollection not possible, patient did not return, test unavailable, other) and may add a short note. The order
completes when every test is either reported or not performed. The doctor sees a flag ("test not performed"), and the
order's history, the doctor's results page and the sender's software say which test and why. At least one test must be
reported first; if no test at all can be done, the lab asks for a new sample or contacts the clinic.

### 8. A new sample can be asked for after a partial report (R4B-7) **[confirm]**
If some results are already out, the lab can still ask for a new sample for the rest. The order keeps showing "report
ready" (the results sent stay valid); the history records the request; the limit of 3 new samples per lab still counts.

## B. Critical results

### 9. One alert per critical report, acknowledged per order (R4B-8) **[confirm]**
The lab decides what is critical (a tick, or a value it flags critical). The network keeps no thresholds. The ordering
doctor, a clinic administrator, or the clinic's software naming the person may acknowledge. Other doctors of the clinic
and clinic staff may not.

### 10. Escalation after 30 minutes — and never "done" when it reached nobody (R4B-8, round 1) **[confirm]**
If nobody acknowledges within **30 minutes** (`CRITICAL_ESCALATE_AFTER_MINUTES`) — or **at once** when nothing could
reach the doctor directly — the clinic's administrators are texted, once. Never the ordering doctor again, never a
removed administrator. If the clinic has no other administrator, the **clinic's own contact phone** is texted. If even
that is missing, the escalation is **not** counted as done: it is recorded, the lab sees "escalation could not reach
anyone" (so it can phone the clinic), the operator sees it in a list (`critical-alert-status`), and it is tried again
every hour. The text on the at-once path says the doctor could not be reached; it never claims a 30-minute wait.

### 11. Texts to doctors and administrators carry no patient details (R4B-9) **[for information]**
Only the lab's and clinic's names and a dashboard link. The doctor signs in to see whose result it is.

### 12. Acknowledging brings back what the alert was hiding (round 1) **[for information]**
An order shows one flag at a time. A critical result takes priority; once acknowledged, the order shows the next most
important flag (for example "report overdue") instead of showing nothing.

### 13. Orders without a doctor (R4B-15) **[for information — plan 05]**
When an order has no doctor (the family app, plan 05), a critical report texts the patient the lab's plain message with
the lab's phone number. No escalation (there is no clinic).

## C. What the patient sees

### 14. The patient sees only the current version of each report (O-2, replaces R4B-16) **[confirm]**
The patient sees their values and the lab's flags for the **current** version of each report. A corrected report shows
one line: "corrected on <date>: <reason>". Older versions are never shown or downloadable to the patient. Doctors, the
clinic and the lab keep the full history.

### 15. The patient sees "your doctor has been alerted", never the clinic's alert timeline (O-6) **[confirm]**
When a result is critical, the patient sees the lab's flags and one plain line: "Your doctor has been alerted about a
result that needs attention." The patient never sees when the alert was raised, escalated or acknowledged.

### 16. A result link is texted with each report (R4B-10, round 1) **[confirm]**
Each new report and each correction texts the patient a new link (it works 30 days, `RESULT_LINK_TTL_HOURS`; each
opening still needs a one-time code). Only the newest link works. **At most 5 automatic result texts per order per day**
(`RESULT_TEXTS_PER_ORDER_PER_DAY`); past that the reports are stored and the doctor told as usual, and the patient's
earlier link keeps working. These automatic texts never use up the clinic's own "resend link" allowance.

### 17. Adding the results to the patient's ABHA record: the latest answer wins (R4B-11, round 1) **[confirm]**
The patient is asked, per order, whether to add the results to their ABHA record, and sees which ABHA number (masked,
for example XXXX-XXXX-XX-0123) the clinic gave. The patient can change their mind; **only the latest answer counts**.
Nothing is sent while ABDM is switched off. When it is switched on (plan 06), a report is sent only if the latest
answer is "yes" at the moment of sending.

## D. Timers, events and billing hooks

### 18. Results overdue after 7 days (R4B-12, round 1) **[confirm]**
If no result arrives for **7 days** (`ORDER_RESULT_STALL_AFTER_HOURS`) after the sample — or after the latest partial
report, "not performed" mark or new-sample request — the clinic sees "report overdue", the lab is told, and the patient
gets "taking longer than expected". Never a cancellation. Slow tests (cultures, biopsies) will raise this flag.

### 19. A completed order is counted once (R4B-13) **[for information — plan 07]**
For billing later, an order counts once, when it completes. Corrections never count again.

### 20. Signals to the clinic's and EHR's software (R4B-14, round 1) **[for information]**
New signals: report added, report corrected, critical result, critical acknowledged, critical escalated, escalation
reached nobody, test not performed. They carry ids, counts and yes/no facts only — never values or names.

## E. Not yet done (recorded, not built)
- A patient asking for a fresh link themselves (O-5) and a "new / reviewed" marker for doctors (O-7): the web plan.
- A notice of a corrected report for doctors who use only the dashboard (no phone): the web plan.
- Real ABHA publishing: plan 06.
