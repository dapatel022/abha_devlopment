# Amendments to the lab-order design — money (plan 07)

**Status: PROPOSED — for the owner to confirm.** Written 2026-11-28 after building plan 07
(`docs/superpowers/plans/2026-11-28-plan-07-money.md`). Plan 07 is BUILT and awaiting review round 1. Nothing in this
note charges anyone: price list v1 is ₹0 and the per-order fee is switched off.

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
>    `BILLING_NON_PAYMENT_SUSPENSION_ALLOWED=true`, and then only for a lab past its grace period with money owed].
> 6. **OD7-6 Payment terms** [15 days to pay, then 30 days' grace, one text each at issue, overdue and past grace —
>    built as settings].
> 7. **OD7-7 GST registration** [Ship unregistered until the accountant answers Q-A1..Q-A3 — built: leave
>    `NETWORK_GSTIN` empty and invoices carry no GST; set it and they become GST tax invoices].
> 8. **OD7-8 Online payments** [None in release 1 — built: no payment web page, no payment webhook; a test checks that
>    no such route exists].
> 9. **OD7-9 The government incentive (DHIS)** — **the design's numbers were out of date** (see §4): the latest NHA
>    notice found (Corrigendum 6, 20 Nov 2025) pays ₹20 per KYC-linked record to the lab and ₹5 to the software
>    company, only ABOVE the first 100 a month, and only for November 2025 – March 2026. [Keep every number a setting;
>    ask ABDM whether it continues — built with Corrigendum 6's numbers].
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
| P7-17 | Balance FIFO across invoices; due = issue + 15 days; grace 30 days; at most one text of each kind per invoice; no contact → recorded as NO_CONTACT, never as sent. **Builder addition:** the past-grace text goes only while that invoice is still unpaid. | Credit notes are not matched to their own invoice for "oldest unpaid". | A lab with no phone and no email gets no reminder (recorded). |
| P7-18 | Unpaid dues change nothing for doctors, patients or the list (tested: same list order, new order accepted, critical text at once, patient link, ABHA answer, webhooks). | The only remedy for non-payment is moving the lab to FREE from the next unbilled month. | — |
| P7-19 | NON_PAYMENT suspension OFF (422); when switched on, only past grace with money owed (409 otherwise), R-01 semantics. **Correction to the plan:** under R-01 a suspended lab cannot ACCEPT new orders (new business, since plan 02); it continues orders it already accepted (tested). | A lab that never pays stays listed. | — |
| P7-20 | Lab view for LAB_ADMIN sessions and the lab's keys; staff 403; non-labs 403 LAB_ONLY; pending 403; suspended still reads. GSTIN: checksum + must match the address state. | A lab registered for GST in another state cannot enter that GSTIN (Q-A3). | A lab with no address state cannot set a GSTIN (409 LAB_STATE_MISSING). |
| P7-21 | Billing fields have distinctive names; no other schema has any (OpenAPI walk); no billing key or invoice number in stored payloads, webhooks or patient pages (tested). | — | — |
| P7-22 | No payment to doctors: every billing link to members is a lab (trigger), none to doctors, no payout/commission/cashback names anywhere (tested). | — | — |
| P7-23 | DHIS report on demand; digests never leave the function. See §4 for the numbers. | Empty until plan 06 publishes. | KYC status of an ABHA is unknown until plan 06; the report counts every publication. |
| P7-24 | One advisory lock serialises sweep, issue, waivers, plan and price changes; numbers from a counter row locked for update. | Billing work runs one at a time. | — |
| P7-25 | Webhook replay: own FAILED rows, max 3 per delivery, audited; authorisation and URL re-checked at delivery. **Builder addition:** the database lets the replay count only go up by one, together with FAILED → PENDING. | A receiver that keeps refusing uses up 3 replays, then needs the operator. | — |
| P7-26 | Supplier details are settings; a non-zero document is refused while name, state or address is missing. | Statements stay ₹0 until the network's name is set. | — |
| P7-27 | Billing starts in the India month of the lab's first approval. **Builder addition (R7-2):** an approved lab with no approval time on record (only labs approved by direct database edits: test data) starts in the month its billing account is created. | Such a lab's first month may be later than its real approval. | — |

## 3. Other builder rulings (in the ledger `.superpowers/sdd/2026-11-28-plan-07-money/progress.md`)
- A month out of order (an earlier month not issued) is refused per lab (`MONTH_OUT_OF_ORDER`); a money-due tax invoice
  for a lab with neither a GSTIN nor an address state is refused per lab (`RECIPIENT_STATE_MISSING`).
- Manual payments refuse the PROVIDER method and a date in the future; reversing a reversal is refused.
- The plan-02 test that allowed NON_PAYMENT suspension now expects the refusal (P7-19); its name is kept.
- The operator's stored answer to a payment REVERSAL (for an idempotent retry) contains the reference the operator
  typed; the reference is in no log, audit row, outbox payload or webhook.

## 4. DHIS — the numbers changed (OD7-9)
The design (§9.4) said "₹5/report for the network, about double for labs, April–September 2026". The latest NHA notice
found and read on 2026-11-28 — **Corrigendum 6 to DHIS, 20 Nov 2025** — says:
- a facility qualifies only with **more than 100** eligible transactions in a month, and the first 100 are
  **deducted** (paid = (count − 100) × rate);
- **₹20** per KYC-verified ABHA record linked, to the health facility (the lab); **₹5** to the digital solution company
  (this network), only for facilities above 100, and only when **10 facilities** link records that month;
- at most 1 per ABHA per day and 5 per ABHA per month per facility or software company;
- only **KYC-verified** ABHA addresses count (we cannot know this until plan 06);
- payable for **November 2025 – March 2026**. No later notice was found.

Built: every one of these is a setting (`DHIS_*`), defaults = Corrigendum 6. For today's month the report says
`SCHEME_PERIOD_ENDED` and shows counts with no amounts. **Your step:** ask ABDM whether the scheme continues and at
what rates; a new notice is a settings change.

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
