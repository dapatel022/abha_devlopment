# Amendments to the lab-order design — results (plan 04B)

**Status: PROPOSED — for the owner to confirm.** Written 2026-11-26 after plan 04B's review rounds 1, 2 and 3.

> **THE SHORT VERSION (read this; the detail is below)**
>
> **Text messages (paid by the network; the patient's phone unless said):**
> - results complete: 1; each partial report: 1 (at most 5 a day per order); each correction: 1 — but completion and
>   correction texts within **10 minutes** of the last one become **one** follow-up;
> - a withdrawn report: 1 "issued in error" text, always sent on its own (never merged, F-2);
> - a new sample needed: 1 per request (at most 3 per lab); results overdue after 7 days: 1; "no test could be done": 1;
> - each new link the patient opens: 1 one-time-code text;
> - a critical result: 1 to the doctor; after 30 minutes 1 per clinic administrator; a one-doctor clinic: 1 reminder to
>   the doctor + 1 to the lab;
> - a lab may make at most **5** corrections + withdrawals per order per day — the cap is **per lab**; a wrong-patient
>   or wrong-order withdrawal is never refused (F-1).
>
> **What is billed:** nothing is charged yet (design §9.3: the ledger counts, the switch stays off until the lawyer).
> When it is on, the **lab pays the network** a flat fee per completed order; doctors, clinics and patients never pay
> the network for an order. Each order counts **once**, to the lab whose reports first completed it — if that
> completion is withdrawn and the order moves, the second lab is not billed. Never billed: cancelled, expired or
> "nothing could be done" orders, corrections, withdrawals.
>
> **Blockers before real patients and labs:** (1) the patient cannot get a fresh link themselves yet (O-5);
> (2) no daily ceiling of texts **per phone number across orders** yet — owner decision (KNOWN-BUGS NB-017);
> (3) clinical-establishment registration of the network's role; (4) a healthcare lawyer on billing, the critical-result
> wording and what labs may write.
>
> **Five decisions to confirm (my recommendation in brackets).** Confirming these five also confirms every other
> **[confirm]** item below (items 2, 4–11, 13, 15–20) as written, unless you mark one.
> 1. *Privacy of lab text* — the patient never sees the lab's free text (short values and ranges are an accepted risk,
>    F-3); a withdrawn report is a marker for everyone except the lab that wrote it (E-1, E-2, F-4). [Yes.]
> 2. *Withdrawals* — wrong patient/order withdraws the whole correction chain; wrong file/duplicate restores the
>    previous version, which can be corrected again; refused while a cumulative report still prints the value (E-3,
>    E-4). [Yes.]
> 3. *Text limits* — 5 changes per order per lab per day, 10-minute merge (not for withdrawals), per-phone ceiling
>    decided before go-live (E-5, F-1, F-2). [Yes; ceiling about 10 texts per phone per day.]
> 4. *Flags* — only a person clears them (dashboard, or the EHR naming the person); late results are flagged (E-6,
>    E-7). [Yes; EHRs make one extra call.]
> 5. *Billing* — once, first completing lab, never closed/cancelled orders; marks and new-sample counts reset when the
>    order moves lab (E-8, E-9). [Yes, subject to the lawyer.]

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
law). Section F lists every builder ruling R4B-1..R4B-50 in one line each; round 3's owner rulings are E-1..E-9, the verification's F-1..F-4.

## At a glance: the costs
- **Text messages per order, paid by the network** (local capture today; a real SMS provider later):
  - the patient: 1 text per report or correction, but partial-report texts are capped at **5 per order per day**
    (`RESULT_TEXTS_PER_ORDER_PER_DAY`). "All results ready" and "corrected" texts sent within **10 minutes** of the
    previous one are merged into ONE follow-up (a "withdrawn" text is always sent on its own, F-2) ("your results have been updated", no new link;
    `RESULT_TEXT_MERGE_MINUTES`, ruling E-5). A lab's 6th correction or withdrawal on one order in a day is refused
    (`REPORT_CHANGES_PER_ORDER_PER_DAY` = 5). Each time the patient opens a new link: **1 one-time-code text**.
    No ceiling per phone number across orders yet (owner decision before go-live, NB-017).
  - a critical result: **1** text to the ordering doctor (if they have a login); after 30 minutes **1 per clinic
    administrator** (or 1 to the clinic's phone); in a solo-doctor clinic **1 reminder** to the doctor and **1** to the
    lab instead. At most **3** texts to the doctor per critical result.
- **What is billed (plan 07, lawyer review pending; ruling E-9):** an order counts **once**, to the lab whose reports
  completed it FIRST. A completion where some tests were "not performed" counts only if at least one test was
  reported. Never counted: an order that ENDS cancelled, expired or "closed — not performed" (including completed →
  report withdrawn → closed), a second lab after the first lab's completion was withdrawn and the order moved,
  corrections, withdrawals.
- **One flag per order on the doctor's list, in this order:** critical result → corrected / withdrawn report / late
  result → "timers failing" → report overdue → new sample needed / test not performed.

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
- **When a repeated test is corrected or withdrawn later**, every current report that repeated it shows "contains a
  value corrected on <date> — see the correction" (or "withdrawn"), to the doctor, the lab and the patient. Round 3
  (E-4): this mark is **worked out each time the results are read**, from which report holds the test now — so it
  appears after a correction, disappears again if that correction is withdrawn as the wrong file, and also covers a
  correction of the cumulative report itself. A correction of a cumulative report may repeat the tests other reports
  hold (they must match; the message names the report that holds them).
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
If the lab marked a test by mistake, it can still report that test: the report clears the mark; the clinic's software
gets "not performed — cleared" and, in a completed order, the doctor's list shows **"late result"** until a person
reads it. In a completed order the late result arrives and the order
stays completed (not counted again).
Round 3 (E-8): "not performed" marks and the count of new samples **belong to the lab** — if the order moves to
another lab, that lab starts with every test pending. (E-6) A late result in a completed order raises the flag
**"late result"** until a person reads it.
- **When it fails:** once an order is "closed — not performed" nothing can be added; the clinic places a new order.

### 8. A new sample can be asked for after a partial report (R4B-7, D-7) **[confirm]**
If some results are out, the lab can still ask for a new sample for the rest. The order keeps showing "report ready";
the doctor's flag "new sample needed" stays until the lab records **"sample collected"** again, or the order completes
or closes (round 3, data I-4). "Sample collected" is accepted once per request (a second call is refused). After the
3rd new sample the lab is told to report what it can and mark the rest "not performed".
- **Cost:** 1 text to the patient per request; at most 3 per lab.

### 9. A lab can withdraw a report "entered in error" (D-3) **[confirm]**
If a report was attached to the wrong patient or order, or is the wrong file or a duplicate, the lab **withdraws** it
with a reason (and a note the patient never sees). The report stays in the doctor's, clinic's and lab's history marked
"withdrawn"; its tests go back to "pending"; the patient never sees it again and it is never sent to ABHA; the doctor
and the clinic's software get a distinct "report withdrawn" signal; the patient gets a short text with no details.
If no current report is left, the order goes back to "in testing"; a completed order with tests pending again goes back
to "report ready". **Only a withdrawal can move an order back** — the database refuses any other move from results to
testing (round 3, C-2). A critical alert raised by a withdrawn report stops and shows as **closed (withdrawn)** to the
lab and the doctor; it is never escalated or counted.
Round 3 rulings:
- **E-2 — what the clinic still sees:** for a withdrawn report the clinic, doctor and EHR see only a **marker** —
  version, test names, date and reason code. No values, no file, no note, no comment. The lab and the operator keep
  everything; the audit keeps who viewed what before. **Cost:** the clinic cannot re-read what it saw before; the
  operator can produce it on a legal request.
- **E-3 — the correction chain:** "wrong patient" or "wrong order" on a corrected report withdraws **the original and
  every correction**, and stops all their alerts. "Wrong file" or "duplicate" on a correction withdraws only that
  correction and makes the **previous version current again**; its alert (if any) stays for the doctor to acknowledge.
- **Verification rulings (after round 3):**
  - **F-4 — the writing lab keeps its own reports; no other lab sees them.** A withdrawn report's content (values,
    comment, notes, file) is visible only to the lab that WROTE it (and the operator under legal hold). Every other
    lab — including the next lab when the order moves — sees the marker only and cannot download it. The writing lab
    keeps its own reports by their id (`GET /api/v1/lab/reports/{id}`, `POST …/{id}/download-link`) even after the
    order moved away; nothing else of the order. Reading it is audited by report (`report.viewed`) and never answers
    the clinic's flags — no lab read does (final check). A link stops working if the lab is rejected. **Cost:** none
    for patients; a lab's software must keep its report ids. (Before this fix the next lab saw everything and the writing lab lost access — security NEW-1.)
  - **F-1:** a wrong-patient / wrong-order withdrawal is never refused by the daily cap; it still counts for the
    lab's other changes. **Cost:** none that matters — it removes a whole chain and cannot repeat without new reports.
  - **F-2:** a withdrawal always sends its own "issued in error" text at once (never merged). **Cost:** at most 1 more
    text per withdrawal.
  - A version made current again by a wrong-file withdrawal can be corrected again (was a server error, B-2).
- **E-4 — refused while repeated:** a withdrawal that would put a test back to pending is refused (409) while another
  current cumulative report prints that test; the message names that report: correct or withdraw it first.
- **E-5 — limits:** at most 5 corrections + withdrawals per order per lab per day (429 after; wrong patient / wrong
  order never refused, F-1); completion and correction texts merged within 10 minutes (withdrawals never, F-2).
- **What is billed:** the order counts once, to the lab that first completed it — but **not at all** if it ends "closed
  — not performed" or cancelled (E-9). A second lab never bills an order the first lab completed.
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
- texts the **lab**: "the doctor could not be reached, please phone the clinic" (no patient details) — **only when the
  lab's contact channel is a phone**; a lab whose contact is an email address gets no text (round 3, m-N10),
- puts the order on the **operator's review list** (`GET /api/v1/admin/critical-alerts`, CLI `critical-alert-status`).
Every hour it looks again only for **newly added** administrators and texts nobody twice; each critical report counts
on its own (a second alert in the same order gets its own reminder and lab text). Everything stops at acknowledgement
or when the report is withdrawn.
- **Cost:** 2 texts to the solo doctor + 1 to the lab per critical result.
- **When it fails:** a solo doctor who misses both texts depends on the lab phoning; the operator list is not pushed
  to anyone's phone.

### 12. Texts to doctors, administrators and labs carry no patient details (R4B-9) **[for information]**

### 13. Acknowledging or reading the results answers the flags (R4B-20, D-7) **[confirm]**
An order shows one flag at a time, in the order of "At a glance". Each clears when its cause is resolved: "corrected",
"withdrawn", "late result" and "not performed" when **a person** reviews the results — a doctor or staff member opening
them on the dashboard, an acknowledgement, or the clinic's software calling **"mark reviewed"** naming the person
(`POST /orders/{id}/results/mark-reviewed` with `X-Actor-Id`; ruling E-7). **Automatic reads by software never clear
a flag.** "New sample needed" clears when the sample is collected again or the order completes or closes; "overdue"
when the next result arrives; "timers failing" when the timer works again. A timer failure never hides a critical
result. A flag from the previous lab ("lab released") is never replaced by an older flag (data m-4).
- **Cost:** EHRs make one more call (E-7).
- **When it fails:** a doctor who only reads the list (never opens the results) keeps seeing "corrected".

### 14. Orders without a doctor (R4B-15) **[for information — plan 05]**
Texts for such orders never say "your doctor" (the withdrawal and "nothing could be done" texts say "contact the lab
or a doctor" instead; round 3, spec m-N8).

## C. What the patient sees

### 15. Only the current version of each report (O-2, replaces R4B-16) **[confirm]**
A corrected report shows "corrected on <date>" and **a fixed sentence for its reason** ("A value was corrected.", "A
typing error was corrected.", …). **Ruling E-1 (round 3): the patient never sees any lab free text** — no correction
note, no withdrawal note, no report comment, no comment on a value. The patient sees values, units, ranges, flags, the
PDF and the fixed sentences. Older versions and withdrawn reports are never shown or downloadable to the patient.
- **Cost:** the patient misses the lab's interpretive comment unless the lab prints it in the PDF. The lab's form and
  the documentation will warn labs that comments reach doctors (web plan, carry-forward).
- **When it fails:** the PDF itself is the lab's document — whatever the lab printed there, the patient sees.
- **Accepted risk (ruling F-3):** a written VALUE and a written RANGE are result fields the patient sees. Names
  cannot be detected reliably, so they are kept short — **40 characters** for a written value, **60** for a written
  range — and still checked for phone and Aadhaar numbers; the API documentation and the lab's form warn that they
  reach the patient. **Cost:** a lab can still type a short name into a value (KNOWN-BUGS NB-019).

### 16. The critical notice says "your doctor has been alerted" only if someone was (O-6, D-2) **[confirm]**
When a result is critical, the patient sees the lab's flags and one line. "Your doctor has been alerted about a result
that needs attention" appears **only if the doctor was texted, the clinic's software was told, or the escalation
reached someone**. Otherwise: "One result needs a doctor's attention soon. Please contact your doctor today. You can
call <lab> on <phone>." Both always end with **"If you feel unwell, seek care now."** The patient never sees the
alert's times. (Wording to be checked by a clinician and the lawyer.)

### 17. A result link is texted with each report (R4B-10, R4B-25, D-6) **[confirm]**
Each new report and correction texts a new link (it works 30 days; each opening needs a one-time code). Only the
newest link works. Completion and correction texts are merged when they come within 10 minutes of each other (one
follow-up that reuses the current link); withdrawal texts are always sent on their own (F-2); "nothing could be done" texts are always sent; partial-report
texts are capped at 5 per order per day. These automatic texts never use up the clinic's own "resend link" allowance.
After the only report is withdrawn the clinic can still resend the link; the patient then sees "no results yet" and
the pending tests (round 3, spec m-N5).
- **When it fails:** a patient whose link expired or was lost needs the clinic to resend it — **the patient cannot get
  a fresh link themselves yet (O-5); this blocks real patients and must be built before go-live (web plan).**

### 18. ABHA: the latest answer wins (R4B-11, round 1 and 2) **[confirm]**
The patient is asked, per order, "Add the results of this order to your ABHA record?", and sees which ABHA number
(masked). Withdrawn reports are never queued (round 3, security M-1); the order of answers is fixed by the database
itself, whatever the caller sends (security M-3).
They can change their mind; **the answer recorded last counts**, even if two answers arrive at the same moment. One
"yes" covers later and corrected reports of the same order. Nothing is sent while ABDM is switched off; when it is on
(plan 06), a report is sent only if the latest answer is "yes" **and the report is still current** (not corrected or
withdrawn) at the moment of sending.

## D. Timers, events and billing hooks

### 19. Results overdue after 7 days (R4B-12, R4B-27) **[confirm]**
No result for **7 days** after the sample — or after the latest partial report, "not performed" mark or new sample —
flags "report overdue", tells the lab and texts the patient "taking longer than expected". Never a cancellation.
- **Cost:** 1 text to the patient per overdue wait. **When it fails:** slow tests (cultures, biopsies) raise it.

### 20. Billing hooks (R4B-13, D-3, D-5, D-8, E-9) **[confirm — lawyer review pending]**
See "At a glance". The usage query (`results.service.completed_orders`) takes the order's FIRST completion event,
bills only the lab that made it, and drops orders whose final state is cancelled, expired or closed — not performed.
Recorded for plan 07 in the carry-forward.

### 21. Signals to the clinic's and EHR's software (R4B-14, round 1 and 2) **[for information]**
Report added, corrected, **withdrawn**; critical result, acknowledged, escalated, reached nobody; test not performed,
**not performed cleared**; **sample re-collected**; every status including **closed — not performed**. Ids, counts and
yes/no facts only — never values or names. Round 3 (C-1): the lists of statuses and reasons the signals may carry are
now taken from the network's own lists, and a test checks every value — before, the "closed — not performed" status
was missing and closing such an order failed for every clinic connected to an EHR.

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
| R4B-43 | Payload allow-lists (statuses, reasons) derived from the enums; a test enumerates every value | none |
| R4B-44 | Backward moves (results → testing) only via a withdrawal: a transaction-local setting the DB trigger checks | a future "reopen" needs its own path |
| R4B-45 | Every lab action has its own from-states (`ACTION_FROM`); property test action × state | none |
| R4B-46 | The "corrected later" mark compares the repeat's checked-against report with the current holder | none |
| R4B-47 | Merged follow-up text RESULT_UPDATED, sent by the timer when the 10-minute window ends; no new link | a patient waits up to 10 minutes for the final word |
| R4B-48 | Mark-reviewed by a key needs X-Actor-Id (422 ACTOR_REQUIRED); audited `order.results_reviewed` | EHRs must name the person |
| R4B-49 | A RESULT link also opens IN_TESTING (all reports withdrawn) and CLOSED_NOT_PERFORMED | none — nothing withdrawn is shown |
| R4B-50 | ABHA answer seq and time assigned by a BEFORE INSERT trigger (SECURITY DEFINER) | none |
