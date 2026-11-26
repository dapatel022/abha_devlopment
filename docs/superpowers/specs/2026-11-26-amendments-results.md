# Amendments to the lab-order design — results (plan 04B)

**Status: PROPOSED — for the owner to confirm.** Written 2026-11-26 after plan 04B's review rounds 1 and 2.
**Amends:** `2026-11-23-lab-order-network-design.md`, mostly §4.2 (results), §4.2a (critical results), §4.2b
(corrected reports) and §4.3 (timers). Everything below is built and tested. Each item can be changed or reversed;
where it is a setting, the setting is named.

## Why this note exists
Building plan 04B and its two independent reviews turned up situations the approved design did not decide. A ruling
was made for each so the build could continue: R4B-1 to R4B-42 by the builder, O-1 to O-7 and D-1 to D-10 by the
coordinator on the owner's behalf. They change what doctors, clinic staff, labs and patients see, and some cost money
(text messages) or decide what is billed — so the owner should confirm them.

Each item says **what happens**, **what it costs**, and **when it fails** (the case it does not cover). Items are marked
**[confirm]** (the owner is asked to decide) or **[for information]** (technical, or follows from the design or the
law). Section F lists every builder ruling R4B-1..R4B-42 in one line each.

## At a glance: the costs
- **Text messages per order, paid by the network** (local capture today; a real SMS provider later):
  - the patient: 1 text per report or correction, but partial-report texts are capped at **5 per order per day**
    (`RESULT_TEXTS_PER_ORDER_PER_DAY`); "all results ready", "corrected", "withdrawn" and "no test could be done" texts
    are never dropped. Each time the patient opens a new link: **1 one-time-code text**.
  - a critical result: **1** text to the ordering doctor (if they have a login); after 30 minutes **1 per clinic
    administrator** (or 1 to the clinic's phone); in a solo-doctor clinic **1 reminder** to the doctor and **1** to the
    lab instead. At most **3** texts to the doctor per critical result.
- **What is billed (plan 07, lawyer review pending):** an order counts **once**, at its FIRST completion. A completion
  where some tests were "not performed" counts only if at least one test was reported. An order where no test could be
  done ("closed — not performed") never counts. Corrections and withdrawals never count.
- **One flag per order on the doctor's list, in this order:** critical result → corrected / withdrawn report →
  "timers failing" → report overdue → new sample needed / test not performed.

## A. How reports work

### 1. Report files are encrypted by the network itself (R4B-1, R4B-2, R4B-26, round 2) **[for information]**
Every report PDF is encrypted with its own random key before it is stored; that key is itself encrypted with the
network's protected-data key. Someone who gets into the file storage alone sees only scrambled bytes. The storage
account the service uses can add and read files, but cannot list or delete them, and the service never replaces a
stored file.
- **When it fails:** "never replaced" is promised by the network's own software; a stolen storage key could still
  write over a file. Two things then protect the patient: the storage keeps **every earlier version** (bucket
  versioning, on in the local setup and required of real hosting — NB-015), and a replaced file is **refused at
  download** (the encryption is tied to the file's record), never shown altered. Restoring the original needs the
  operator (the service cannot read old versions).

### 2. Downloads always go through the network, as short links (R4B-3, R4B-18, round 2) **[confirm]**
Opening a report gives a link that works for **5 minutes** (`REPORT_LINK_TTL_SECONDS`), usable more than once in that
time. **At every download the network checks again, with the same rules as the results page,** that whoever asked may
still see the order: the key not revoked, the EHR still authorised, the staff member still a member and still signed
in, a doctor's record still active and linked, the clinic's "doctors see all orders" setting still on (if that is how
the doctor saw it), the patient's link still the current one. Every download is recorded. The file cannot run
anything in a browser.
- **Cost:** a patient who is reading results when the next report arrives is signed out (the new text carries a new
  link) and needs a new one-time code (1 text).
- **When it fails:** a link forwarded within its 5 minutes by someone still allowed works for whoever holds it.

### 3. A lab uploads the PDF first, then describes it (R4B-4, R4B-25, round 2) **[for information]**
Two steps: upload the PDF (up to 20 MB, `REPORT_MAX_BYTES`), then say which tests it covers and, optionally, the
values. An upload must be attached within 24 hours. At most **10 unattached uploads per order per day**
(`REPORT_UNATTACHED_FILES_PER_ORDER_PER_DAY`), even when sent all at once. The network checks who is uploading, for
which order, and the declared size **before** it reads the file.

### 4. Reports can come in parts; a reported result changes only by a correction (R4B-5) **[confirm]**
A lab can report some tests first ("report ready") and the rest later ("completed"). Once reported, a result changes
only through a **corrected report** with a reason. The old report is kept for doctors, the clinic and the lab.

### 5. A final report may repeat earlier results, if they are identical (O-3, N-2) **[confirm]**
Many labs print one cumulative final report. It is accepted: tests already reported may appear again **if their values
are exactly the same** — value, unit, reference range, flag, comparator and LOINC code (13.5 and 13.50 count as the
same). A difference is refused with a message naming the analyte ("differs", "is missing", "was not in report v1") and
saying to send a correction. The network records which tests the cumulative report repeated.
- **When a repeated test is corrected later**, every current report that repeated it shows "contains a value corrected
  on <date> — see the correction", to the doctor, the lab and the patient; the value shown for that test always comes
  from the latest correction.
- **When it fails:** the cumulative report's PDF itself still prints the old value; only the mark warns the reader.

### 6. Lab software must send values; the web page need not (R4B-6, O-4) **[confirm]**
A lab typing into the web page may upload only the PDF. Lab software must send at least one value per newly reported
test; for narrative tests a written value is enough.

### 7. A lab can mark a test "not performed" — and still report it later (O-1, D-4, D-5) **[confirm]**
After the sample, if a test cannot be done, the lab marks it **not performed** with a reason (sample unsuitable,
recollection not possible, patient did not return, test unavailable, other) and a short note. This works whether or
not anything was reported. The order ends when every test is reported or not performed:
- **at least one test reported → "completed"**; the patient's text says some tests could not be done;
- **nothing reported → "closed — not performed"**, a final state: the doctor and the patient are told, and it is
  **not billed**. This is also the way out after the limit of 3 new samples.
If the lab marked a test by mistake, it can still report that test: the report clears the mark and the doctor and the
clinic's software are told ("not performed — cleared"). In a completed order the late result arrives and the order
stays completed (not counted again).
- **When it fails:** once an order is "closed — not performed" nothing can be added; the clinic places a new order.

### 8. A new sample can be asked for after a partial report (R4B-7, D-7) **[confirm]**
If some results are out, the lab can still ask for a new sample for the rest. The order keeps showing "report ready";
the doctor's flag "new sample needed" stays until the lab records **"sample collected"** again.
- **Cost:** 1 text to the patient per request; at most 3 per lab.

### 9. A lab can withdraw a report "entered in error" (D-3) **[confirm]**
If a report was attached to the wrong patient or order, or is the wrong file or a duplicate, the lab **withdraws** it
with a reason (and a note the patient never sees). The report stays in the doctor's, clinic's and lab's history marked
"withdrawn"; its tests go back to "pending"; the patient never sees it again and it is never sent to ABHA; the doctor
and the clinic's software get a distinct "report withdrawn" signal; the patient gets a short text with no details.
If no current report is left, the order goes back to "in testing"; a completed order with tests pending again goes back
to "report ready". A critical alert raised by a withdrawn report stops (the value belonged elsewhere).
- **What is billed:** the order still counts once, from its first completion (plan 07 must decide whether a completion
  later withdrawn should be refunded — carry-forward).
- **When it fails:** the report's PDF was already downloaded by whoever opened it before the withdrawal.

## B. Critical results

### 10. One alert per critical report, acknowledged per order (R4B-8) **[confirm]**
The lab decides what is critical (a tick, or a value it flags critical). The ordering doctor, a clinic administrator,
or the clinic's software naming the person may acknowledge. Other doctors of the clinic and staff may not. A
cumulative report that only repeats an already-alerted critical value does not raise a second alert.

### 11. Escalation after 30 minutes — and never "done" when it reached nobody (R4B-8, R4B-19, D-1) **[confirm]**
If nobody acknowledges within **30 minutes** (`CRITICAL_ESCALATE_AFTER_MINUTES`) — or **at once** when nothing could
reach the doctor — every clinic administrator is texted once (never the ordering doctor again, never a removed
administrator); with no other administrator, the **clinic's own phone**. Each text is recorded per person; one failure
does not stop the others.
**Solo-doctor clinic** (the doctor is the only administrator and the clinic's phone is the doctor's own — common in
India): the escalation reaches nobody new, so the network
- texts the ordering doctor **a reminder** (a second text; never more than 3 per alert),
- texts the **lab**: "the doctor could not be reached, please phone the clinic" (no patient details),
- puts the order on the **operator's review list** (`GET /api/v1/admin/critical-alerts`, CLI `critical-alert-status`).
Every hour it looks again only for **newly added** administrators and texts nobody twice. Everything stops at
acknowledgement.
- **Cost:** 2 texts to the solo doctor + 1 to the lab per critical result.
- **When it fails:** a solo doctor who misses both texts depends on the lab phoning; the operator list is not pushed
  to anyone's phone.

### 12. Texts to doctors, administrators and labs carry no patient details (R4B-9) **[for information]**

### 13. Acknowledging or reading the results answers the flags (R4B-20, D-7) **[confirm]**
An order shows one flag at a time, in the order of "At a glance". Each clears when its cause is resolved: "corrected",
"withdrawn" and "not performed" when the doctor or clinic opens the results (or acknowledges); "new sample needed" when
the sample is collected again; "overdue" when the next result arrives; "timers failing" when the timer works again.
A timer failure never hides a critical result.
- **When it fails:** a doctor who only reads the list (never opens the results) keeps seeing "corrected".

### 14. Orders without a doctor (R4B-15) **[for information — plan 05]**

## C. What the patient sees

### 15. Only the current version of each report (O-2, replaces R4B-16) **[confirm]**
A corrected report shows "corrected on <date>: <reason>" (the lab's short note too). Older versions and withdrawn
reports are never shown or downloadable to the patient.
- **When it fails:** the lab's free-text correction note is shown to the patient; it is checked for phone and Aadhaar
  numbers but not for names — labs must not name another patient there.

### 16. The critical notice says "your doctor has been alerted" only if someone was (O-6, D-2) **[confirm]**
When a result is critical, the patient sees the lab's flags and one line. "Your doctor has been alerted about a result
that needs attention" appears **only if the doctor was texted, the clinic's software was told, or the escalation
reached someone**. Otherwise: "One result needs a doctor's attention soon. Please contact your doctor today. You can
call <lab> on <phone>." Both always end with **"If you feel unwell, seek care now."** The patient never sees the
alert's times. (Wording to be checked by a clinician and the lawyer.)

### 17. A result link is texted with each report (R4B-10, R4B-25, D-6) **[confirm]**
Each new report and correction texts a new link (it works 30 days; each opening needs a one-time code). Only the
newest link works. Completion, correction, withdrawal and "nothing could be done" texts are **always** sent; partial-
report texts are capped at 5 per order per day. These automatic texts never use up the clinic's own "resend link"
allowance.
- **When it fails:** a patient whose link expired or was lost needs the clinic to resend it — **the patient cannot get
  a fresh link themselves yet (O-5); this blocks real patients and must be built before go-live (web plan).**

### 18. ABHA: the latest answer wins (R4B-11, round 1 and 2) **[confirm]**
The patient is asked, per order, whether to add the results to their ABHA record, and sees which ABHA number (masked).
They can change their mind; **the answer recorded last counts**, even if two answers arrive at the same moment. One
"yes" covers later and corrected reports of the same order. Nothing is sent while ABDM is switched off; when it is on
(plan 06), a report is sent only if the latest answer is "yes" **and the report is still current** (not corrected or
withdrawn) at the moment of sending.

## D. Timers, events and billing hooks

### 19. Results overdue after 7 days (R4B-12, R4B-27) **[confirm]**
No result for **7 days** after the sample — or after the latest partial report, "not performed" mark or new sample —
flags "report overdue", tells the lab and texts the patient "taking longer than expected". Never a cancellation.
- **Cost:** 1 text to the patient per overdue wait. **When it fails:** slow tests (cultures, biopsies) raise it.

### 20. Billing hooks (R4B-13, D-3, D-5, D-8) **[confirm — lawyer review pending]**
See "At a glance". Recorded for plan 07 in the carry-forward.

### 21. Signals to the clinic's and EHR's software (R4B-14, round 1 and 2) **[for information]**
Report added, corrected, **withdrawn**; critical result, acknowledged, escalated, reached nobody; test not performed,
**not performed cleared**; **sample re-collected**. Ids, counts and yes/no facts only — never values or names.

## E. Not yet done (recorded, not built)
- **O-5 the patient asks for a fresh link themselves — blocks real patients** (web plan, release-1 progress).
- O-7 a "new / reviewed" marker for doctors; a correction notice for doctors who use only the dashboard (web plan).
- Real ABHA publishing (plan 06). Refunds or credits for withdrawn completions (plan 07).

## F. Every builder ruling, in one line (cost if wrong)
| Ruling | What | Cost if wrong |
|---|---|---|
| R4B-1 | Storage client written in-house (no new library) | swap the client behind one module |
| R4B-2 | Files encrypted by the network, key wrapped by the protected-data key | a leaked key also opens files |
| R4B-3 | Downloads through the network as short links | a link forwarded within 5 minutes opens |
| R4B-4 | Upload the PDF, then attach it | two calls instead of one |
| R4B-5 | Reports add up; a result changes only by correction | labs send a correction for every change |
| R4B-6 | Values optional on the web page, required from lab software | software must send a text value at least |
| R4B-7 | New sample after a partial report, status stays | the flag shows it, not the status |
| R4B-8 | One alert per critical report, acknowledged per order, 30-minute escalation | admins paged for EHR-only clinics |
| R4B-9 | No patient details in doctor/admin texts | the doctor opens the dashboard to see whose |
| R4B-10 | Patient links have a purpose; one live link per order | an old link must be replaced |
| R4B-11 | ABHA answer per order, latest wins | nothing published until plan 06 |
| R4B-12 | Overdue after 7 days | slow tests are flagged |
| R4B-13 | Usage = first completion | none |
| R4B-14 | Result signals carry ids only | receivers fetch values with their key |
| R4B-15 | Orders without a doctor: plain text to the patient | plan 05 changes wording |
| R4B-16 | (superseded by O-2) | — |
| R4B-17 | The big-upload route takes PDFs only, checked before reading | none |
| R4B-18 | Links re-checked at download; a patient's link dies with a newer text | one more code text |
| R4B-19 | Escalation recipients and "reached nobody" (extended by D-1) | relies on the lab phoning |
| R4B-20 | One flag, recomputed by priority (order changed by D-7) | a lower flag waits |
| R4B-21 | Downgrades keep added enum values | none (local only) |
| R4B-22 | Not-performed reasons; extended by D-4/D-5 | — |
| R4B-23 | Repeats must match exactly (LOINC added in round 2) | a repeat differing only in comment is accepted |
| R4B-24 | Idempotency-Key on reports, ids only stored | none |
| R4B-25 | Upload and text caps (text cap narrowed by D-6) | see items 3 and 17 |
| R4B-26 | Stored files never replaced by the service; the bucket keeps old versions (round 2) | see item 1 |
| R4B-27 | Corrections do not restart the overdue clock | a correcting lab is still flagged |
| R4B-28 | Patient critical notice (reworded by D-2) | see item 16 |
| R4B-29 | No separate "lab lost the order" test | none |
| R4B-30 | `uv.lock` not used (requirements.lock is the pin) | switch later |
| R4B-31 | A withdrawn report's critical alert stops paging and flagging | the doctor is not re-paged for another patient's value |
| R4B-32 | "Closed — not performed" is final; no late report | clinic re-orders |
| R4B-33 | A late result for a not-performed test keeps a completed order completed | none |
| R4B-34 | "Sample collected" in "report ready" records the new sample (no status change) | labs press one more button |
| R4B-35 | Operator review flag is a list (API + CLI), not a push | the operator must look |
| R4B-36 | Solo-clinic doctor: one reminder (bound 3 per alert); the lab texted once | 2 doctor texts + 1 lab text |
| R4B-37 | Dashboard download links store the session; older links (none in use) stop | none |
| R4B-38 | "Alerted" means doctor texted, software told, escalated, or reminded | none |
| R4B-39 | A tick on a cumulative report repeating an alerted critical value: report marked critical, no new alert | none |
| R4B-40 | Bucket versioning on (local proven); hosting must keep versioning or object lock | without it a stolen key can destroy files |
| R4B-41 | Upload cap held by a per-lab-per-order lock; a refused upload leaves an unreadable object | orphan objects (NB-004) |
| R4B-42 | Withdrawal text carries no reason (it may name another patient) | the patient asks the clinic |
