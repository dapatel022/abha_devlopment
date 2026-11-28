# Amendments to the lab-order design — money (plan 07)

**Status: PROPOSED — for the owner to confirm.** Written 2026-11-28 after building plan 07
(`docs/superpowers/plans/2026-11-28-plan-07-money.md`). Plan 07 is BUILT, review round 1 fixes are done (§6), and it
awaits review round 2. Nothing in this note charges anyone: price list v1 is ₹0 and the per-order fee is switched off.

> **THE SHORT VERSION (read this; the detail is below)**
>
> **What is billed:** labs only. Each lab gets ONE statement per India month (even at ₹0): its plan's monthly fee, plus
> a flat fee per completed order IF you ever switch that on. A statement with money due is an invoice: with GST if the
> network is GST-registered, without if not. Payments are typed in by the operator (bank transfer, UPI, cheque).
> **What is never billed:** doctors, clinics, clinic software (your EHR included), family apps and patients. No money
> ever goes TO a doctor — there is no table or column that could hold such a payment (a test checks this). Nothing
> about money changes where a lab appears in the list, whether it gets orders, or anything a doctor or patient sees.
> **Today the system charges nothing:** price list v1 = ₹0 everywhere; the per-order fee needs a deployment switch that
> is OFF; suspending a lab for not paying is OFF.
>
> **Eleven decisions for you (built with the answer in brackets; each is a setting or a new price list):**
> 1. **OD7-1 Plan prices** (Standard and API per month, the per-order fee) [₹0 for the ecosystem phase — built: v1 is
>    ₹0; you load real prices later with `load-price-list`].
> 2. **OD7-2 Switch the per-order fee on?** [No, not until a healthcare lawyer answers Q-L1 in writing — built: OFF;
>    it needs BOTH `BILLING_PER_ORDER_FEE_ALLOWED=true` and a price list that enables it].
> 3. **OD7-3 Price ABHA publications or API orders?** [No — built: they are counted and shown, never priced; the
>    database refuses a price for them].
> 4. **OD7-4 Switch features on/off by plan?** [Nothing until the web dashboards exist — built: no gating at all; a
>    FREE lab uses the API fully. Later, only convenience features, never status, results, critical alerts or patient
>    access].
> 5. **OD7-5 Suspend a lab that does not pay?** [Keep it OFF — built: refused (422) unless
>    `BILLING_NON_PAYMENT_SUSPENSION_ALLOWED=true`, and then only for a lab past its grace period with money owed.
>    **If you ever switch it on** (review round 1, K-1): the lab gets no NEW orders and leaves the list, but every order
>    patients already sent it STAYS with it — no patient is texted or asked to choose again, and the lab may still
>    accept and do that work. The cost: a lab that owes money still receives the work patients already chose.]
> 6. **OD7-6 Payment terms** [15 days to pay, then 30 days' grace, one text each at issue, overdue and past grace —
>    built as settings].
> 7. **OD7-7 GST registration** [Ship unregistered until the accountant answers Q-A1..Q-A3 — built: leave
>    `NETWORK_GSTIN` empty and invoices carry no GST; set it and they become GST tax invoices].
> 8. **OD7-8 Online payments** [None in release 1 — built: no payment web page, no payment webhook; a test checks that
>    no such route exists].
> 9. **OD7-9 The government incentive (DHIS)** — the design's numbers were RIGHT (see §4; review round 1 corrected the
>    build): the latest NHA notice, **Corrigendum 7 (9 Apr 2026)**, pays per KYC-verified lab report above the first 100
>    a month (the first 100 deducted) **₹10 to the lab and ₹5 to the network**, for **April – September 2026 only**. The
>    network is paid nothing without a valid **WASA security audit** and **full ABDM v3 compliance**. **Both known
>    windows have ended (today 2026-11-28): the report shows counts only, no amounts, until a new notice is configured.**
>    [Keep every number a setting; ask ABDM whether a Corrigendum 8 covers October 2026 onwards — built with
>    Corrigendum 7's numbers].
> 10. **OD7-10 A billed order that later ends without a result** [A credit note against the original invoice — built].
> 11. **OD7-11 Billing from the approval month, whole months, no proration** [Yes — built].
>
> **Questions only a lawyer (L) or an accountant (A) can answer — nothing that charges money ships before them:**
> Q-L1 is a flat per-order fee paid by the lab a referral commission under NMC/state rules? Q-L2 may a lab be charged
> per ABHA publication (DPDP/ABDM policy)? Q-L3 may the network delist a lab for non-payment? Q-L4 what must the lab
> terms say (payment terms, no late fees, suspension, jurisdiction)? Q-L5 does a monthly business report on the lab's
> own orders fit DPDP? Q-L6 RBI payment-aggregator rules once online payment comes. Q-A1 SAC 998319 and 18 %? Q-A2
> register voluntarily below ₹20 lakh; is a plain invoice right while unregistered? Q-A3 place of supply for labs
> without a GSTIN; a lab with a GSTIN in another state? Q-A4 rounding each tax head to the paisa (1-paisa difference
> between CGST+SGST and IGST)? Q-A5 credit-note time limit (s.34), one per original invoice, GSTR-1? Q-A6 numbering
> (gapless per financial year, ≤ 16 characters, ₹0 statements unnumbered)? Q-A7 TDS deducted by labs; is the network an
> e-commerce operator for TCS/194-O? Q-A8 how long to keep billing records (s.36)?

---

## 1. What the system does (plain words)

- **Price lists** are versions loaded from a file by the operator (`python -m app.cli load-price-list --file F
  --actor A`). Loading the same file again changes nothing. A version starts in the current India month or later,
  never in a month that already has a statement. The Free plan is always ₹0.
- **Plans** are assigned by the operator per lab from a whole India month (`POST /api/v1/admin/billing/labs/{id}/plan`),
  optionally with a free trial up to a month. No proration. A lab with no plan is on FREE.
- **The usage ledger** gets one row per billable event, exactly once, written by the worker every 5 minutes
  (`BILLING_SWEEP_SECONDS`) from the order history — never inside an order or result action, so a billing fault can
  never stop a completion or a critical alert. Events: a completed order (billed to the lab that completed it FIRST);
  its reversal if the order later ends cancelled, expired or "not performed"; an order received from connected
  software; a report added to a patient's ABHA record (written by plan 06).
- **Statements**: the operator issues them after an India month ends (`billing-issue-statements` or the admin route).
  Each lab gets one per month, in month order from its approval month. The ledger is checked against the order history
  first; a lab whose ledger does not match gets no statement that run (`RECONCILIATION_FAILED`, audited) and every
  other lab carries on.
- **Credit notes**: a completion billed on an earlier invoice whose order later ended without a result is credited
  against that invoice, with the same tax treatment; the operator can also waive part of an invoice (a reason code).
- **Payments**: typed in by the operator with the bank/UPI/cheque reference; the same reference twice is the same
  payment; a bounced payment is reversed by a new row.
- **Dues**: balance and stage (CLEAR, DUE, OVERDUE, PAST_GRACE) per lab; three texts per invoice at most, to the lab.
- **The lab's own view** (`/api/v1/lab/billing/*`, lab admins and the lab's key): its plan, usage, statements,
  payments, balance, and its GSTIN (set by its admin).
- **DHIS report**: counts per lab for a month, computed on demand, nothing stored, no ABHA identifier ever shown.
- **Webhook replay** (carry-forward): a member re-queues its own FAILED webhook deliveries, up to 3 times each.

## 2. Rulings P7-1..P7-27 as BUILT — each with its cost and the case where it fails

| # | As built | Cost | When it fails / what it does not cover |
|---|---|---|---|
| P7-1 | Price lists are versions (file → `load-price-list`, audited, idempotent by content). v1 = ₹0, effective 2026-11. | A wrong price is fixed only from the next unbilled month; anything billed is fixed by a waiver. | An operator who loads a price for the CURRENT month after statements for it exist gets 409; they must start it next month. |
| P7-2 | Per-order fee: TWO locks (setting + price list flag; a database check keeps the fee 0 without the flag). Flat; no column can make it depend on the doctor, sender or order value (a test pins the columns). | Switching it on needs a deployment change AND a new price list. | Issuing under an enabled list while the setting is off is refused per lab (`PER_ORDER_FEE_NOT_ALLOWED`): no statement for that lab until fixed. |
| P7-3 | ABHA publications and API orders: counted, never priced (database check). | Two of the design's three billable events earn nothing until you and the lawyer decide. | Lifting it needs a migration. |
| P7-4 | API_ORDER_RECEIVED = one row per send of an order made through the API door; a moved order counts at each lab. | Count-only. | Dashboard orders never count (by design). |
| P7-5 | Trial months: every line ₹0, counts still shown. | A lab on trial never sees what it would have paid. | — |
| P7-6 | Plans by whole India months; ties to the later assignment (identity sequence). | A lab upgrading on the 28th pays the whole month. | A plan for a month already billed is refused (409). |
| P7-7 | No feature gating by plan. | A FREE lab uses the API without paying until gating exists. | — |
| P7-8 | The ledger is written by a worker sweep; nothing on the order/result/list/messaging/webhook paths imports billing (static test, proven by planting an import). | The ledger lags up to 5 minutes; the lab's usage view too. | If the worker is down, statements still sweep first (issue runs the sweep). |
| P7-9 | Exactly once: unique indexes + insert-or-nothing; one definition of "first completion" shared with the results code. | — | — |
| P7-10 | A billed completion whose order later ENDS without a result gets ONE reversal row (same lab, at the end time). Withdrawals/corrections/moves write nothing. | A lab completing, withdrawing and closing across months sees a charge then a credit note. | A completed order reopened by a withdrawal stays billed until it ends. |
| P7-11 | India month of the event; a row for a month already on a statement rolls forward, marked late. **Builder addition:** the insert takes the billing lock in SHARED mode, so a row can never land in a month while that month's statement is being issued. | An ABHA publication (plan 06) waits for a running sweep or issue (seconds). | — |
| P7-12 | One statement per lab per month, even at ₹0; kinds TAX_INVOICE / INVOICE / STATEMENT; five fixed lines; full snapshots. | JSON only, no PDF yet. | — |
| P7-13 | Credit notes in their own gapless series, against the original invoice, same tax treatment; waivers with a reason, never above what the invoice still carries, Idempotency-Key required. **Builder addition:** a usage credit note is also capped at what the invoice still carries (after earlier credits/waivers); if nothing is left, no note. | More documents for the accountant. | After a full waiver, a later reversal produces no second credit (the lab was already credited). |
| P7-14 | SAC from the price list (998319), 18 %; place of supply = the GSTIN's state or the lab's address state; same state → CGST+SGST, else IGST; each head rounded half-up to the paisa; numbers `NW/2627/00001`, `NWC/2627/00001`. | — | 1-paisa difference CGST+SGST vs IGST on odd amounts (Q-A4). |
| P7-15 | Integer paise only (an AST test forbids float, Decimal, `/`, `round`). | — | — |
| P7-16 | Payments through a port with ONE write path; manual provider in release 1; a fake provider only in local/test; no public payment route (tested). | The operator types each payment. | — |
| P7-17 | Balance FIFO across invoices; due = issue + 15 days; grace 30 days; one "statement ready" text per invoice; **review round 1:** ONE overdue and ONE past-grace text per lab about its oldest unpaid invoice, naming everything still unpaid (never one per invoice); no contact → recorded as NO_CONTACT, never as sent. | Credit notes are not matched to their own invoice for "oldest unpaid". A lab that pays only its oldest invoice while a newer one is already overdue gets a fresh pair of texts. | A lab with no phone and no email gets no reminder (recorded). |
| P7-18 | Unpaid dues change nothing for doctors, patients or the list (tested: same list order, new order accepted, critical text at once, patient link, ABHA answer, webhooks). | The only remedy for non-payment is moving the lab to FREE from the next unbilled month. | — |
| P7-19 | NON_PAYMENT suspension OFF (422); when switched on, only past grace with money owed (409 otherwise). **Review round 1 (K-1):** a NON_PAYMENT suspension stops only NEW orders: orders already sent to the lab stay with it (no patient is texted or moved) and it may still accept them; accepted orders, results and critical alerts continue. Any OTHER suspension reason keeps R-01 (sent orders go back to the patient with a "choose again" text). | A lab that never pays stays listed while the switch is off; with it on, an owing lab still receives the work patients already chose. | The check runs under the billing lock that payments take, so a payment being recorded is waited for and seen (K-3). |
| P7-20 | Lab view for LAB_ADMIN sessions and the lab's keys; staff 403; non-labs 403 LAB_ONLY; pending 403; suspended still reads. GSTIN: checksum + must match the address state. | A lab registered for GST in another state cannot enter that GSTIN (Q-A3). | A lab with no address state cannot set a GSTIN (409 LAB_STATE_MISSING). |
| P7-21 | Billing fields have distinctive names; no other schema has any (OpenAPI walk); no billing key or invoice number in stored payloads, webhooks or patient pages (tested). | — | — |
| P7-22 | No payment to doctors: every billing link to members is a lab (trigger), none to doctors, no payout/commission/cashback names anywhere (tested). | — | — |
| P7-23 | DHIS report on demand; digests never leave the function. See §4 for the numbers (Corrigendum 7). | Empty until plan 06 publishes. | KYC status of an ABHA is unknown until plan 06; the report counts every publication. |
| P7-24 | One advisory lock serialises sweep, issue, waivers, plan and price changes; numbers from a counter row locked for update. | Billing work runs one at a time. | — |
| P7-25 | Webhook replay: own FAILED rows, max 3 per delivery, audited; authorisation and URL re-checked at delivery. **Builder addition:** the database lets the replay count only go up by one, together with FAILED → PENDING. | A receiver that keeps refusing uses up 3 replays, then needs the operator. | — |
| P7-26 | Supplier details are settings; a non-zero document is refused while name, state or address is missing. | Statements stay ₹0 until the network's name is set. | — |
| P7-27 | Billing starts in the India month of the lab's FIRST approval decision (its audit record). **Review round 1 (K-8):** only a lab that is APPROVED now is billed (a REJECTED lab never gets an account, a plan or a statement: 409 LAB_NOT_APPROVED); completions ledgered before the start month are never billed (usage before approval is free) and are listed by `billing-status`. **Builder addition (R7-2):** an approved lab with no decision record (only labs approved by direct database edits: test data) starts in the month of its approval time, else when its account is created. | Such a lab's first month may be later than its real approval. | — |

## 3. Other builder rulings (in the ledger `.superpowers/sdd/2026-11-28-plan-07-money/progress.md`)
- A month out of order (an earlier month not issued) is refused per lab (`MONTH_OUT_OF_ORDER`); a money-due tax invoice
  for a lab with neither a GSTIN nor an address state is refused per lab (`RECIPIENT_STATE_MISSING`).
- Manual payments refuse the PROVIDER method and a date in the future; reversing a reversal is refused.
- The plan-02 test that allowed NON_PAYMENT suspension now expects the refusal (P7-19); its name is kept.
- The operator's stored answer to a payment REVERSAL (for an idempotent retry) contains the reference the operator
  typed; the reference is in no log, audit row, outbox payload or webhook.

## 4. DHIS — Corrigendum 7 (OD7-9; corrected in review round 1)
The design (§9.4) said "₹5/report for the network, about double for labs, April–September 2026". That was RIGHT: it is
**NHA Corrigendum 7 to DHIS (9 April 2026)**, the latest notice found (read in the copy the Rajasthan health department
circulated on 05.05.2026; abdm.gov.in/DHIS itself would not render for an automated reader; a search for a Corrigendum 8
found nothing). The first build used the older Corrigendum 6 (20 Nov 2025) and told you the design was out of date —
that was wrong, and is corrected. Corrigendum 7 says:
- a facility qualifies only with **more than 100** eligible transactions in a month, and the first 100 are
  **deducted** (paid = (count − 100) × rate); a lab with 500 eligible reports in a month: (500 − 100) × ₹10 = ₹4,000;
- for a diagnostic report (every lab report): **₹10** to the health facility (the lab) and **₹5** to the digital
  solution company (this network) per KYC-verified ABHA record above 100;
- at most 1 per ABHA per day and 5 per ABHA per month per facility or software company — the report applies these
  limits ACROSS the network's labs for the network's own amount (one patient seen at two labs on one day counts once);
- the network needs **10 facilities** linking records that month, a valid **WASA security audit report** and **full
  ABDM v3 compliance** (M1–M3, from July 2026): without them neither the network nor its labs are paid. These are your
  steps (hosting and plan 06), listed on every report, never checked by the code;
- payable for **April – September 2026**.

**Both known windows have ended (2026-11-28).** For any later month the report says `SCHEME_PERIOD_ENDED` and shows
counts with no amounts; for a month before April 2026 it says `SCHEME_NOT_STARTED`. Every number is a setting
(`DHIS_*`). **Your step:** ask ABDM whether a Corrigendum 8 covers October 2026 onwards; a new notice is a settings change.

## 5. Tested and NOT tested
**Tested (automated suite, real PostgreSQL + MinIO):** money arithmetic, India month boundaries (SQL = Python under two
session time zones), GSTIN checksum and state codes (against the GSTN e-invoice master), the schema's checks and
append-only rules, the roll-forward, the price-list locks, plans, the ledger (exactly once, E-9 reversals,
concurrent sweeps), statements (lines, tax, snapshots, idempotent issue, month order, refusals, reconciliation failure,
late completions, the full E-9 journey with a credit note, concurrent issue with gapless numbers, a fee independent of
sender/doctor/value), waivers, payments (manual and fake), dues stages and FIFO, reminders, the NON_PAYMENT gate, the
lab's view and GSTIN, DHIS counts and limits, neutrality (list, schemas, stored payloads, no payments to doctors,
past-grace lab changes nothing), webhook replay. Live: `scripts/verify/money-check.sh` on the dev database.
**NOT tested:** a real payment provider (none exists); OVERDUE and PAST_GRACE stages and credit notes for later months
in a live run (suite only — the database clock cannot be moved forward live); DHIS with real ABHA publications (plan 06;
the suite uses synthetic publications); a printable PDF invoice (not built); a real accountant's or lawyer's review;
production hosting; billing at thousands of labs.

## 6. Review round 1 — what changed (rulings K-1..K-10 by the coordinator, made for you and reversible)
Each item: what the system does now, its cost, and when it fails. Builder rulings R1-1..R1-33 are in the ledger.

| # | What it does now | Cost | When it fails / what it does not cover |
|---|---|---|---|
| K-1 | A suspension for NON_PAYMENT (only possible if you switch it on) stops NEW orders only. Orders patients already sent to the lab stay there — no patient is texted or asked to choose again — and the lab may still accept them; accepted orders, results and critical alerts continue. Other suspension reasons keep the old behaviour (sent orders go back to the patient). | A lab that owes money still receives and may do the work of orders patients already chose. | A "decide later" code cannot be redeemed at a suspended lab (that is a new order). Tested in the suite only (a lab past grace cannot be made live: the database clock cannot move). |
| K-2 | A lab sees only its own payments, statements, usage and balance — now pinned by a two-lab test that fails if any filter is removed (the reviewer's three sabotages are caught). | — | — |
| K-3 | Recording or reversing a payment, the non-payment check, the reminder pass, statements and waivers all take ONE billing lock, so nothing reads a balance while a payment is half-written. A reminder pass waits for a payment in progress and then sends no "overdue" text for money already paid. | A lab suspension waits a few seconds if billing work is running. | — |
| K-4 | The database refuses, even from the service's own login: adding lines or usage to an issued statement; a credit note above what its invoice still carries, for another lab, or against a ₹0 statement; a document counter that does not start at 1, or an invoice/credit-note number the counter did not just issue; a payment reversal that differs from its payment (lab, amount, method, provider, reference) or that reverses a reversal; a ledger reversal for another order or lab; a billing account for an unapproved lab or starting before its approval month. | A document written by hand must follow the same steps as the code. | A billing account may be dated LATER than approval (only the network loses). The service login can still change a lab's approval time on the members table (KNOWN-BUGS NB-028). |
| K-5 | DHIS follows Corrigendum 7 (§4). | — | Advisory: NHA's own count pays. KYC status of an ABHA is unknown until plan 06. |
| K-6 / K-9 | Plan 06 will record "this report reached the patient's ABHA record" in its OWN table, with no billing code and no billing lock; the billing sweep turns it into the ledger row later. A billing fault or a running statement issue can never delay or fail a consented ABHA push, and the two can no longer deadlock (the reviewer's deadlock scenario now completes on both sides). | A publication appears in the ledger up to one sweep (5 minutes) later. | — |
| K-7 | A cheque that bounced and is presented again (same reference) is recorded as a NEW payment; the same reference while its payment is still live is still the same payment (idempotent). | One reference can appear on several payment rows, each earlier one reversed. | — |
| K-8 | Only a lab that is APPROVED now is billed, from the month of its first approval decision; a rejected lab gets nothing (409 LAB_NOT_APPROVED). Completions ledgered before a lab's start month are never billed (usage before approval is free) and `billing-status` lists them. | The network forgoes such completions. | — |
| K-10 | The six ledger and dues guards the data reviewer could remove without a test failing are now each pinned by a test. **Behaviour change:** a lab with several unpaid invoices gets ONE "overdue" text and ONE "past grace" text about its oldest unpaid invoice, naming everything still unpaid (it used to get one past-grace text per invoice). | A lab that pays only its oldest invoice while a newer one is already overdue gets a fresh pair of texts. | — |

**Smaller changes (the minors):**
- The webhook log: the service may change only the delivery columns; a DELIVERED delivery is final, a FAILED one is never
  marked delivered, and the attempt count only goes down together with a replay.
- Payment references go through the same identifier check as order text, and a run of exactly 12 digits (Aadhaar-shaped)
  is refused: the operator types it as the bank shows it, with separators ("UPI/4123-4567-8901"). (Q-2)
- Only the lab's admin, signed in, or the operator may change a lab's GSTIN; the lab's software key may read it. (Q-4)
- A statement is refused for a lab whose GSTIN no longer belongs to its address state (`GSTIN_STATE_MISMATCH`) until the
  admin or the operator fixes one of them.
- Every lab suspension's audit record shows the lab's billing stage at that moment. (Q-3)
- Assigning a plan needs an Idempotency-Key, like every other money write.
- The lab's view shows its plan's monthly price, the per-order fee in force (0 while off), a plan change already
  scheduled for a later month, each credit note's tax heads, and a reversal's reason code and the payment it reverses.
- The texts: "statement ready" no longer points at a dashboard (it says "contact the network or read it through the lab
  API"); the overdue texts name the whole unpaid amount; "listing not affected" is promised only while suspension for
  non-payment is OFF — with it ON the past-grace text says the network may stop new orders, and that orders already sent
  and results are not affected (true under K-1).
- Invoices show the numeric state code of the place of supply ("29") and "reverse charge: no" (CGST Rule 46).
- After the 3rd replay of a webhook delivery, the message says to read the order through the API (no operator replay
  exists yet; carry-forward).
- **CGST = SGST always** (accountant Q-A11): a waiver or a capped credit note on an intra-state invoice computes both on
  the same taxable value and caps the TAXABLE value, so the note may be a paisa or two less than the amount asked
  (a ₹20.00 waiver credits ₹19.98: taxable ₹16.94 + ₹1.52 + ₹1.52).
- A capped credit note's per-order records carry their share of the capped amount.
- A statement no longer fails when a completion lands between the sweep and the check (both are repeated, up to 3
  times, while they disagree).
- Billing is never stuck for good: a month before the first price list is priced at the earliest one (v1, ₹0); if the
  per-order fee is later switched off, that lab-month is refused until the operator re-prices it at ₹0 per order with
  `--order-fee-zero` / `order_fee_zero` (one lab at a time, audited).
- A downgrade below 0052 is refused while any lab has entered its GSTIN.

**Rulings on the data reviewer's owner questions (until you decide):**
- A waiver on an invoice that is already PAID is refused (422 `INVOICE_PAID`), and a waiver never exceeds what is still
  unpaid on that invoice: the network pays no refunds through the system; record any settlement outside it. (Q-W1)
- A lab that pays net of TDS: the operator records the deducted amount as a payment of method `TDS_DEDUCTED` with the TDS
  certificate number as its reference (accountant Q-A9).
- GSTINs starting "25" (pre-2020 Daman and Diu) are still accepted as DH (accountant Q-A10).

## 7. Questions added in review round 1
**For you (owner):**
- **Q-1 (K-1):** if you ever switch on suspension for non-payment, orders patients already sent to that lab stay with it
  (as built). Agree? *Recommendation: yes — and keep the switch OFF until the lawyer answers Q-L3.*
- **Q-2 (payment references):** refuse 12-digit runs and phone numbers in references (as built), or store only a digest
  and the last 4 characters? *Recommendation: as built.*
- **Q-3 (suspensions):** the operator may still suspend an owing lab for another reason while the non-payment switch is
  off; the audit now shows the billing stage. Enough? *Recommendation: yes.*
- **Q-4 (GSTIN):** only the lab's signed-in admin or the operator changes a GSTIN (as built). *Recommendation: yes.*
- **Q-W1 (waivers):** refuse waivers on paid invoices until a refund path exists (as built)? *Recommendation: yes.*
**For the accountant:**
- **Q-A9:** TDS deducted by a lab company — is a `TDS_DEDUCTED` payment against the certificate the right record, and
  what must the network file to claim the credit?
- **Q-A10:** does any live GSTIN still start with 25 (Daman and Diu before the 2020 merger)?
- **Q-A11:** equal CGST and SGST on waivers and capped credit notes with the total a paisa or two under the amount asked
  (as built), or an exact total with heads that may differ by a paisa?
- **Q-A12 (CGST Rules 46, 47, 53):** the JSON statement now carries the numeric state code and "reverse charge: no". Still
  to settle before a printed invoice: the supplier's signature or digital signature (Rule 46(q)); invoice timing (Rule
  47: within 30 days of the service — the operator issues after the month at will); the credit-note particulars of Rule
  53 (today read from the original invoice by reference, not copied onto the note).
