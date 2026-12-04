# Neutral Health Order Network (working folder name: `abha_connection`)

A neutral middle layer for India. A doctor or clinic sends a lab, pharmacy or imaging order through the
network to the place the patient chooses; the patient carries nothing; status and results come back to the
doctor and the patient, and — if the patient agrees — into the patient's ABHA health record through ABDM.

**This is a separate business and a separate codebase from the EHR in `../online-clinic`.**

---

## CURRENT STATE (update this section as it changes)

- **2026-11-19:** Folder created. Research is written up in `docs/research/`. **Nothing is built.**
- **2026-11-21:** The owner confirmed **labs as the first release** and that the goal is to **build a complete
  working ecosystem first** (test labs + the owner's EHR + the owner's family app) before approaching real labs.
- **2026-11-23:** **Design APPROVED:** `docs/superpowers/specs/2026-11-23-lab-order-network-design.md`
  (release 1 = labs, build approach A, FastAPI + PostgreSQL backend, React web app). Building follows the
  build plan in `docs/superpowers/plans/`, one step at a time, each checked by the reviewer agent.
- **2026-11-23: Plan 01 (foundation) built, reviewed (3 rounds × 3 independent expert reviewers) and
  live-checked** — `backend/`, see `backend/README.md`. **Tested:** 295 automated tests against real
  PostgreSQL; ruff clean; live check `scripts/verify/foundation-check.sh` (12 steps) passed against the
  running API + worker; API proven to refuse to start as the owner role. **NOT tested:** anything in plans
  02–08 (not built); behaviour on Linux/production hosting; a fresh-volume run of the Docker init script.
  Committed as d1e87f7 (ca8e3d6 before the 2026-11-27 rewrite of author names; map: `.superpowers/commit-hash-map-2026-11-27.txt`). **Before each new plan, read `docs/superpowers/plans/plan-01-carry-forward.md`**
  (obligations, incl. those added by plan 02) and `.claude/agent-memory/shared/KNOWN-BUGS.md`. Secrets are split
  by folder (`.env`, `backend/.env`, `backend/alembic/.env`, `backend/tests/.env`).
- **2026-11-25: Plan 02 (members join) DONE — built, 3 review rounds fixed** —
  `docs/superpowers/plans/2026-11-24-plan-02-members-join.md` (rulings P-01..P-21, superseded ones marked; round 1–3
  rulings in the ledger `.superpowers/sdd/2026-11-24-plan-02-members-join/progress.md`; R-01/R-02 in
  `release-1-progress.md`). **Before plan 03, read the round-3 sections of `plan-01-carry-forward.md`** (web-plan,
  plan 03 and plan 04 obligations) and KNOWN-BUGS NB-007/NB-008.
  **Tested:** 634 automated tests against real PostgreSQL, run twice (both 634 passed), ruff clean: status split,
  typed payloads, Idempotency-Key, India profiles, doctors (one per person per clinic; self-link only on a never-linked
  record, enforced by a DB constraint; concurrent links → 409; every link/unlink audited), version-checked decisions,
  invites/sign-up/staff invites, contact change (old contact warned twice, re-verification, 72-hour key cooling-off),
  key-claim links (operator never sees a key), phone-OTP and confirmed-email-OTP sign-in, explicit acceptance of
  pending memberships, held webhook changes, webhook host checks (IDNA, embedded IPv4, reserved names), sendability
  negatives through the API, app authorisations and the app's doctor list, key cap, key rotation, write guard, outbox due times on the database clock (fixed flaky runs, NB-009). Live
  checks `scripts/verify/members-join-check.sh` (26 steps) and `foundation-check.sh` (14 steps) both PASSED against a
  fresh API + worker on 2026-11-25.
  **NOT tested:** the web app (not built); a real SMS, WhatsApp or email provider (local capture only; the WhatsApp
  channel is never exercised); proxy rate limits (no proxy); email OTP in the LIVE check (API tests only); retention
  jobs (not built, NB-004); Linux/hosting; webhook DNS names that resolve to internal addresses (plan 04 delivery-time
  check); behaviour under host overload (NB-006).
- **2026-11-25: Plan 03 (catalogue and lab list) DONE** — 3 review rounds × 3 reviewers, no Critical left.
  Plan: `docs/superpowers/plans/2026-11-25-plan-03-catalogue-and-lab-list.md`; ledger
  `.superpowers/sdd/2026-11-25-plan-03-catalogue/progress.md`.
  **Tested:** 758 automated tests against real PostgreSQL (run twice), ruff clean; live checks `catalogue-check.sh`
  (16 steps), `members-join-check.sh` (26) and `foundation-check.sh` (14) passed against the running API + worker.
  Catalogue seed v2: 72 entries, 66 LOINC codes verified (LOINC 2.83 via the HL7 terminology server + NLM table;
  loinc.org itself refused automated access), 6 without a code on purpose. Neutrality: property tests over generated
  labs + column guards + a static ORDER BY check; deliberate sabotage (sort by name, join date) is caught — before
  round 1 the join-date sabotage was missed by 1 of 3 seeds; now all seeds and the static check catch both.
  Plan-02 follow-up fixed (doctor re-link to another phone needs the operator).
  **NOT tested:** the web app (not built); orders (plan 04 — the neutrality test has no real order count yet); the full
  India Post pincode file (only the 19-pincode seed is loaded); performance at thousands of labs on real hosting; Linux.
  **Before plan 04, read** the plan-03 sections of `plan-01-carry-forward.md` (one list code path, COMPONENT_IN_PANEL /
  PANELS_OVERLAP at order creation, price snapshot, upload content checks, lock order, mode ②/③ marks).
- **2026-11-26: Plan 04A (orders and lab choice) DONE — 3 review rounds (3 reviewers each)** — plan
  `docs/superpowers/plans/2026-11-25-plan-04a-orders-and-lab-choice.md`. Orders by clinics and authorised EHR apps
  (Idempotency-Key required), the three lab-choice modes with recorded chooser + evidence + price snapshot, the
  patient's link + OTP door for one order, lab accept/decline/release/sample/testing/recollection, "decide later" codes
  redeemed at a lab with the patient's OTP, signed webhooks, worker timers on the database clock, migrations to 0035.
  **Behaviour added beyond the approved design is listed for the owner in
  `docs/superpowers/specs/2026-11-26-amendments-orders.md` (PROPOSED — needs the owner's confirmation).**
  **Tested:** 1054 automated tests (run twice) on real PostgreSQL, ruff clean; the reviewers' mutation set: 47 of
  48 killed (the survivor is a proven-equivalent change). Live `orders-check.sh` (25 steps: all modes, a real DOCTOR
  session, the doctor-visibility setting, resend-link, the operator's review queue, recollection, release, decline,
  cancel, code redemption, signed webhooks, no leaks) plus catalogue 16, members-join 26, foundation 14 — all passed
  against a fresh API + worker (0034/0035 also applied to existing dev rows). **NOT tested:** results (plan 04B, not
  built), family orders (plan 05), a real SMS provider, real HTTPS webhook receivers on the internet, timers firing in
  the live worker (tested in the suite with rows moved into the past), load beyond the suite's race tests. **Before
  plan 04B, read** the "Added by plan 04A" section of `plan-01-carry-forward.md`.
- **2026-11-26: Plan 04B (results) DONE — 3 review rounds (3 reviewers each), a focused verification and a final check, all fixed; confirmed by the coordinator's own full run (1239 passed, ruff clean)** — plan
  `docs/superpowers/plans/2026-11-26-plan-04b-results.md` (rulings R4B-1..R4B-50 and owner rulings O/D/E in the ledger
  `.superpowers/sdd/2026-11-26-plan-04b-results/progress.md`, ALL also listed for the owner in the amendments note).
  Report PDFs in MinIO (own container, 127.0.0.1:9450/9451, restricted users, buckets VERSIONED; `docker compose up -d
  minio` + `run --rm minio-init`), encrypted per file by the API; labs upload a PDF + values (partial → REPORT_READY,
  all → COMPLETED; cumulative final reports with identical values, marked at READ time when a repeated value is later
  corrected or withdrawn; tests NOT PERFORMED, ending CLOSED_NOT_PERFORMED when nothing could be done; marks belong to
  the lab; reports WITHDRAWN as entered in error — the whole correction chain for wrong patient/order, the previous
  version restored for wrong file/duplicate), corrections with a reason supersede; the clinic sees a withdrawn report
  as a marker only; the patient never sees lab free text; every lab action checks its own from-states and only a
  withdrawal moves an order back (also enforced by the database); 5 changes per order per day; result texts within 10
  minutes merged; flags clear only when a PERSON reviews (dashboard or `POST /orders/{id}/results/mark-reviewed`);
  5-minute download links re-checked at download; RESULT patient links; the ABHA agreement per order (the answer
  recorded last wins, nothing sent — ABDM off); critical alerts (doctor texted at once, admins after 30 min, else the
  clinic's phone; a solo-doctor clinic gets one doctor reminder + one lab text + the operator's list); usage billed once
  to the first completing lab, never closed/cancelled orders. Migrations to 0041.
  **Behaviour beyond the approved design, with costs and failure cases, is listed for the owner in
  `docs/superpowers/specs/2026-11-26-amendments-results.md` (PROPOSED — a short box at the top lists five decisions).**
  **Blocks real patients: the patient cannot get a fresh result link themselves (O-5, web plan). Owner decision before
  real labs: a daily text ceiling per phone across orders (NB-017).**
  **Tested:** 1239 automated tests (real PostgreSQL + real MinIO), two clean full runs (every test has a hang limit), ruff clean; round-3 mutations
  43 of 44 killed (the survivor proven equivalent); a migration round trip through 0041 in the suite; live
  `results-check.sh` (28 steps: incl. lab reads never clearing the clinic's flags, an order moved to lab B that sees lab A's withdrawn report as a marker only while
  lab A keeps it by id, incl. merged texts, a wrong-patient chain withdrawal seen as a marker by the clinic and not at all by the
  patient, "in testing" refused on a reported order, an EHR order closed NOT PERFORMED with its webhook delivered and
  not billable) + orders 25 + catalogue 16 + members-join 26 + foundation 14 PASSED on a fresh API + worker (0041 also
  applied to existing dev rows; results re-run alone after the final check). **Suite-only (no live step):** the EHR's mark-reviewed call, the 429 change cap,
  the WRONG_FILE restore of a correction (and correcting it again), the E-4 refusal, the reset of marks when the order
  moves lab. **NOT tested:** the result-stall timer, the AT-ONCE escalation path and late results in
  a live worker (suite only, rows moved into the past); MinIO versioning proven by hand once (not in the suite); real
  SMS delivery; uploads over a slow network; MinIO with TLS or a KMS; production hosting/proxy; ABDM publishing (plan
  06); family orders end to end (plan 05); the web pages; the per-phone text ceiling (not built, NB-017). Before plan 05
  read the 04B section of `plan-01-carry-forward.md` and KNOWN-BUGS NB-004/NB-014/NB-015/NB-017/NB-018.
- **2026-11-27: Plan 05 (family-ordered tests) DONE — 3 review rounds (3 reviewers each), all fixed; confirmed 2026-11-28** by the coordinator's own full run at 57953e9: 1472 passed, ruff clean (pytest 520 s; host, PostgreSQL and MinIO clocks equal at start and when rechecked after the run — one end reading showed MinIO 6 min behind during a Docker VM stall under host load, equal again 15 s later, NB-006). Plan
  `docs/superpowers/plans/2026-11-27-plan-05-family-orders.md` (rulings P5-1..P5-23; builder rulings in the ledger
  `.superpowers/sdd/2026-11-27-plan-05-family-orders/progress.md`). An approved family (PHR) app orders through the same
  public door with no doctor and no clinic: family block (account, relationship, consent basis/time/wording version),
  `X-Actor-Id`, the minor rule on India's date (database clock), catalogue `family_rule` (seed v4 since review round 1), the three family
  lab-choice modes (chosen in the app / ask the patient / decide later — code texted only), re-choosing from the app,
  records keyed per (app, account, ref) with the database refusing cross-account or clinic records, family wording in
  every patient text and page, the patient's view of results for the app, the app's ABHA answer, critical results with
  no doctor (patient + app + "phone the patient" text to the lab; one lab reminder and the operator's list; never a
  clinic admin), and per-phone ceilings for orders and routine texts (NB-017 closed). Migrations 0042–0046.
  **Owner decisions OD-1..OD-5 pending — built with the recommended answers, listed in
  `docs/superpowers/specs/2026-11-27-amendments-family.md` (PROPOSED, short box at the top). The seed v4 family-test
  list is for TEST labs only; no real family order before a lawyer agrees it.**
  A fresh whole-branch reviewer found 0 Critical, 2 Important (both fixed test-first: a merged correction notice could be
  held overnight by the ceiling; the app could overturn an adult relative's own ABHA "no"), 8 Minor (deferred, listed in
  the carry-forward). A security-review finding relayed by the coordinator (the "patient decided" ABHA check ran before
  the order lock) was fixed test-first (DONT-DO #61). **Tested:** 1305 automated tests (real PostgreSQL + MinIO), two
  full runs at the final commit both 1305 passed with host and MinIO clocks equal at start and end (earlier pairs: 1300
  ×2 before the review fixes, 1303 ×2 between them), ruff clean; a migration round trip through 0046 in the suite; live `family-check.sh` (21 steps,
  incl. the database refusing a cross-account order as the service role, a critical result reminding the lab once after
  ≥ 30 s and listing it for the operator, 28 signed app webhooks verified, the 5th order to a phone refused, a suspended
  app's existing order still delivered) + results 28 + orders 25 + catalogue 16 + members-join 26 + foundation 14 PASSED
  on fresh API + worker processes (0042–0046 also applied to existing dev rows; the live checks ran at commit 473003b (20ad040 before the rewrite),
  the three review fixes after them are suite-tested). **Suite-only:** the morning summary (09:00
  India time) and holding routine texts above the ceiling, the birthday boundary, the patient-link cancel of a family
  order, the app's cancel/resend, timers on family orders. **NOT tested:** a real SMS provider; the real family app
  (R-04: the owner's step); the lawyer's test list (OD-1) and consent wording (OD-2); ABHA verification (plan 06); the
  web pages; production proxy rate limits per app key. **Before plan 06/07/WEB read** the plan-05 section of
  `plan-01-carry-forward.md` and KNOWN-BUGS NB-021.
  **Review round 1 (3 reviewers: 1 Critical, 15 Important, 19 Minor) — all fixed test-first** under the coordinator's
  rulings G-1..G-12 (`.superpowers/sdd/2026-11-27-plan-05-family-orders/fix-r1.md`; builder rulings in the ledger; every
  behaviour change with its cost in the owner note §13, owner questions §14): ceilings per (sender, phone) — one sender
  never blocks another, a doctor's order is never refused (the Critical); an order's first results link and a critical
  partial result are never held; an answer through the link is "the holder of the order's phone" (`ORDER_PHONE_LINK`,
  409 `PHONE_HOLDER_DECIDED` on adult relatives' orders, the holder texted on app lab choices); pregnancy tests and PSA
  SELF_ONLY (seed v4); the critical text carries the order's `short_ref` and its results link; a no-doctor critical
  alert closes only by the lab or the operator (new audited operator route; the app's acknowledgement is "seen in the
  app"); `phone_text_holds` guarded by a trigger; the ceiling index; one bad hold row never stops the summaries; an
  hour-proof birthday test; and every Minor. Migrations 0047–0048 (0048 fixes a bug the live check found: a NOT VALID
  check also blocked redacting older texts — DONT-DO #65). **Tested:** RED against the old code (47 of 52 new tests
  failed; the 5 that passed were missing-test findings, each proven by a killed mutation), GREEN, the G-11 UTC-date
  sabotage caught at 16:32 UTC; two full runs at the final code, 1358 passed both, host and MinIO clocks equal at start
  and end; ruff clean; live `family-check.sh` (23 steps) + results 28 + orders 25 + catalogue 16 + members-join 26 +
  foundation 14 PASSED on fresh API + worker (dev database at 0048), 0 ERROR lines. **NOT tested:** the morning summary
  in a live worker; a real SMS provider (NB-023: an undelivered critical text still counts as reached); proxy and per-app
  rate limits (NB-022); the lawyer's answer to Q-R1 (an adult relative's own phone); the web pages.
  **Review round 2 (3 reviewers: 0 Critical, 9 Important, 18 Minor) + 2 findings of an automated security review of the
  round-2 commits (S-1, S-2) — all fixed test-first** under the coordinator's rulings H-1..H-9
  (`.superpowers/sdd/2026-11-27-plan-05-family-orders/fix-r2.md`; builder rulings in the ledger; owner note §13 H-n,
  questions Q-R6..Q-R9 in §14): budgets per (EHR, clinic, phone) — two clinics behind one EHR never block each other;
  a patient ref keeps its first relationship and an account holds one SELF (database-enforced); the app can neither move
  nor cancel an adult relative's order while it is at the lab the phone holder chose (the block lifts when that lab
  declines, releases or does not respond); a family app's own actions cause at most 20 texts a day to one phone (the
  21st action refused — measured: 20; a clinic/EHR key: 25 orders = 25 texts, no per-phone limit until the proxy, NB-022);
  the record of sent texts append-only except delivery, redaction and rotation (trigger + exact grants); the critical
  text says corrected / complete / the rest will follow; the 3-move cap counts real moves; the morning summary makes no
  link promise; truthful operator reason codes and the alert kind on the operator list; registered key fingerprints with
  ONE current key per kind (a rotation goes only to it — S-2; residual gap NB-025: a row still on the old key can be
  moved once, full fix AEAD bound to the row id, carry-forward); no name with more than 6 digits in a text (S-1);
  every app acknowledgement audited; one bad hold row or failing summary group never stops the others; rotation skips
  unreadable holds; a downgrade below 0043 with family rows refused before its first step; the role/kind check
  validated. Migrations 0049–0050. **Tested:** RED against the old code (round2-red.log: 49 failed of the first run;
  every pass explained), GREEN; mutations N12, N17, N29, T5 killed, plus 10 builder mutations of the new lines (all
  killed after two tests were strengthened); two full runs at 8685c45 — 1430 passed both, host and MinIO clocks equal at
  start and end (an earlier run during a host load average of 171 was void, NB-006); ruff clean; live `family-check.sh`
  (27 steps) + results 28 + orders 25 + catalogue 16 + members-join 26 + foundation 14 PASSED on a fresh API + worker
  (dev database at 0050, with older rows), 0 ERROR lines in either log; keys revoked (200, then 401). **NOT tested:** the
  morning summary in a live worker; the redaction of an older dev text under the new trigger in a live worker (none was
  24 hours old; suite-tested); a real key rotation on the dev database (suite and CLI tests only); a real SMS provider;
  proxy rate limits; the lawyer's answers (Q-R1, Q-R8).
  **Review round 3 (3 reviewers: 0 Critical, 8 Important, 18 Minor) — all fixed test-first** under the coordinator's
  rulings J-1..J-10 (`.superpowers/sdd/2026-11-27-plan-05-family-orders/fix-r3.md`; builder rulings in the ledger; owner
  note §13 J-n, questions Q-R10/Q-R11 in §14): the family app's CANCEL is never refused for text volume (at its 20-text
  budget it cancels without the text, recorded as `TEXT_SUPPRESSED`; the order's link then answers 410
  `ORDER_CANCELLED`); the budget counts only texts the app's own action caused (`outgoing_messages.app_action`: a code
  the phone holder asks for and a results-link resend never count); the morning summary names each order with an
  instruction that works in its state (followed through the API per state); adult relatives are told "the family member
  who ordered this for you through <app>"; the owner note no longer promises an operator cancel (none exists); the
  critical text measured at ≤ 3 SMS segments (UCS-2 Hindi lab name: 5–7, NB-026); every downgrade refusal checked
  before the first step, `base` included; one summary sweep at a time, only true corruption stamped, other failures
  retried (stamped after 5), an owner CLI to clear stamps; a redaction can only blank a delivered secret text; trigger
  functions with a fixed `search_path`; the one-SELF index really tested. Migration 0051. **Tested:** RED on the old code
  (34 of 46 failed; the 12 passes were missing tests, each proven by a killed mutation); the data reviewer's mutations
  re-targeted plus 17 builder mutations: 31 of 32 killed, N11 equivalent (as ruled in round 2); two full runs at the
  final code, 1472 passed both (run E 00:52:12–01:15:28 UTC, run F 01:15:28–02:14:06 UTC; host and MinIO clocks equal at start and end of both; pytest reported 507 s and 505 s — the longer wall time was a Docker VM shared with another project's containers); ruff clean; live `family-check.sh` (29 steps) + results 28 + orders 25 + catalogue 16 +
  members-join 26 + foundation 14 PASSED on a fresh API + worker (dev database at 0051 with older rows; results passed on
  a rerun alone — its first run, under concurrent mutation load, failed the verifier's 300-second signature-freshness
  window), 0 ERROR lines; 182 older no-sender texts redacted live under the new trigger. **NOT tested:** the morning
  summary in a live worker (suite only, 8 state tests); the owner `clear-unreadable-holds` against the dev database (suite
  only); several real workers at once (suite: concurrent sweeps); a real SMS provider; proxy rate limits; the lawyer's
  answers (Q-R1, Q-R8, Q-R11).
- **2026-11-28: Plan 07 (money) DONE — 3 review rounds (3 reviewers each), all fixed; confirmed 2026-11-29 by the coordinator's own full run at 54d5b08: 1731 passed, ruff clean (pytest 742 s; host and MinIO clocks equal at start and end).** Plan `docs/superpowers/plans/2026-11-28-plan-07-money.md`
  (rulings P7-1..P7-27; builder rulings in the ledger `.superpowers/sdd/2026-11-28-plan-07-money/progress.md`). Module
  `backend/app/billing/` (nothing on the order/result/list/messaging/webhook paths imports it — static test): versioned
  price lists (v1 = ₹0; `load-price-list`), plan assignments by whole India month, an append-only usage ledger written by
  a worker sweep (exactly once; the first completion only; a reversal when a billed order later ends without a result,
  E-9; late rows roll forward), one statement per lab per India month (TAX_INVOICE / INVOICE / STATEMENT, gapless
  numbers per financial year, GST split by place of supply), credit notes and waivers, manual payments through a
  provider port, dues with grace and reminder texts (one "statement ready" per invoice, at most one overdue / past-grace
  text per lab per pass), the lab's own billing view and GSTIN, the DHIS report, and webhook replay of FAILED deliveries
  (carry-forward). Migrations 0052–0056. **Nothing is charged:** the per-order fee
  and NON_PAYMENT suspension are switched OFF. **DHIS follows NHA Corrigendum 7 (9 Apr 2026) — the design's numbers
  were right** (above 100 a month, baseline deducted, ₹10 lab / ₹5 network, Apr – Sep 2026: ENDED, so later months show
  counts only; the network also needs a WASA audit and ABDM v3 compliance).
  **Owner decisions OD7-1..OD7-11, the reviews' owner questions Q-1..Q-7, Q-W1, Q-S1..Q-S4, and lawyer/accountant
  questions Q-L1..Q-L6, Q-A1..Q-A16 in `docs/superpowers/specs/2026-11-28-amendments-money.md` (PROPOSED; its short box
  points to every one). No fee may ship before the lawyer (Q-L1).**
  **Tested:** 1578 automated tests (real PostgreSQL + MinIO), two full runs at 161e471 both 1578 passed (04:52–05:01 and 05:01–05:11 UTC; host and MinIO clocks equal at start and end of each); ruff clean; live `money-check.sh` (25 steps) + family 29 + results 28 + orders 25 + catalogue 16
  + members-join 26 + foundation 14 PASSED on a fresh API + worker against the dev database migrated to 0053 (its 217
  older ledger rows swept, 0 unreconciled labs), 0 ERROR and 0 WARNING lines in the API and worker logs. **NOT tested:**
  a real payment provider (none exists); OVERDUE/PAST_GRACE stages and credit notes for later months in a live run (suite
  only); DHIS with real ABHA publications (plan 06; synthetic in the suite); a printable PDF invoice (not built); a
  lawyer's or accountant's review; production hosting. Before plan 06/WEB read the plan-07 section of
  `plan-01-carry-forward.md` and KNOWN-BUGS NB-027.
  **Review round 1 (3 reviewers: 0 Critical, 11 Important, 22 Minor) — all fixed test-first** under the coordinator's
  rulings K-1..K-10 (`.superpowers/sdd/2026-11-28-plan-07-money/fix-r1.md`; builder rulings R1-1..R1-34 in the ledger;
  owner note §6–§7): a NON_PAYMENT suspension never moves a patient's order (K-1); one billing lock for payments, the gate
  and reminders (K-3); INSERT rules on every money document as the service role (K-4); DHIS = Corrigendum 7 (K-5); plan
  06 records ABHA publications in its own table, swept by billing — no deadlock (K-6/K-9); a re-presented cheque is a new
  payment (K-7); only approved labs, from their first approval (K-8); the six untested guards pinned (K-10); and every
  minor (equal CGST/SGST, one overdue text per lab, GSTIN admin-only, billing never stuck, …). Migration 0054.
  **Tested:** RED first (`round1-red.log`: 48 new tests on the old code, 40 failed, 8 passed — each explained); 52 round-1
  tests; mutations 41 of 41 killed (the data reviewer's 6 survivors, the security reviewer's 3 sabotages, 32 of mine); two
  full runs at the final code, 1630 passed both (07:20–07:30 and 07:30–07:45 UTC, host = MinIO clock at each start and
  end); ruff clean; live `money-check.sh` (28 steps, incl. the service role refused a line on an issued invoice) + family
  29 + results 28 + orders 25 + catalogue 16 + members-join 26 + foundation 14 PASSED on a fresh API + worker (dev DB
  migrated to 0054), 0 ERROR / 0 WARNING lines. **NOT tested:** K-1 live (a lab past grace cannot be made live — suite
  only); a real payment provider; real ABHA publications (plan 06); a PDF invoice; the accountant's and lawyer's answers
  (Q-A9..Q-A12, Q-L1..Q-L6); production hosting. KNOWN-BUGS NB-028 lists the round-1 leftovers.
  **Review round 2 (3 reviewers: 0 Critical, 9 Important, 18 Minor) — all fixed test-first** under the coordinator's
  rulings L-1..L-8 (`.superpowers/sdd/2026-11-28-plan-07-money/fix-r2.md`; builder rulings R2-1..R2-24 in the ledger;
  owner note §8–§9): a safety suspension replaces NON_PAYMENT and returns the waiting orders, never the reverse (409
  ALREADY_SUSPENDED, L-1); the overdue texts name only what is overdue, one text per lab per pass (L-2); a write-off of
  everything owed leaves ₹0 (a round-off line) and under ₹1 never ages (L-3); numbers from their own kind's counter and a
  counter moves only with its document (L-4); statements only from the issue path with the month rules in the database
  (L-5); bank/UPI/cheque references accept 12-digit runs, ABHA shapes refused (L-6); a credit note reduces the invoice it
  names (L-7); the surviving mutations pinned (L-8); plus TDS "certificate awaited", DHIS Category 2 + claim window, the
  lab view's prices/credit/contact, the net amount in the statement text, per-lab billing locks, billing start only from
  the decision record (NB-028 closed), ABHA facts only with the patient's yes. Migration 0055.
  **Tested:** RED first (`round2-red.log`: on the old code every new behaviour test failed for its reason; 12
  missing-test items passed and are each proven by a killed mutation); mutations at the final code: 80 — 77 killed, 3 proven equivalent (C01, D17, E16; the data reviewer's 16 survivors and the security reviewer's 1 are all killed or equivalent); two full runs at the final code, 1687 passed both (12:06–12:21 and 12:21–12:33 UTC; host = MinIO clock at each start and end; an earlier pair found one flaky test — the fake provider's random reference — fixed test-first); ruff clean; live
  `money-check.sh` (31 steps) + family 29 + results 28 + orders 25 + catalogue 16 + members-join 26 + foundation 14
  PASSED on a fresh API + worker (dev DB migrated 0054 → 0055 — the live migration found a backfill bug the suite could
  not, DONT-DO #92), 0 ERROR / 0 WARNING lines, 0 unreconciled labs. **NOT tested:** L-1's NON_PAYMENT → COMPLAINT and
  the overdue texts across due dates live (the database clock cannot move — suite only); TDS awaited and the round-off of
  an intra-state invoice live (suite only); a real payment provider; real ABHA publications (plan 06); a PDF invoice; the
  accountant's and lawyer's answers (Q-A13..Q-A15 added); production hosting. KNOWN-BUGS NB-029 lists the round-2
  leftovers (a compromised service login can still issue a ₹0 next-month statement through the full issue sequence —
  understated: measured in round 3).
  **Review round 3 (3 reviewers: 0 Critical, 7 Important, 18 Minor) — all fixed test-first** under the coordinator's
  rulings N-1..N-6 (`.superpowers/sdd/2026-11-28-plan-07-money/fix-r3.md`; builder rulings R3-1..R3-23 in the ledger;
  owner note §10–§11): the ₹1 floor is on the money each stage chases — paise left by round-rupee payments never age
  (N-1); the issue path's two database rules each pinned, migration round-trips moved to a module that runs last (N-2);
  "TDS awaited" bounded (approved lab, current/previous FY, started quarter without a certificate, ≤ what is owed — API and
  database), listed, shown in both summaries and the dues list, cancellable by an audited cancel row; a certificate names
  its quarter (N-3, data M-1); one transfer is one payment per lab whatever the method or spelling (N-4); invoices must
  add up at commit and a waiver credit note only through `billing_mark_waiver`, which writes its audit row — the residual
  of a stolen service login MEASURED in the owner note and NB-029 (N-5); approvals on the database clock (N-6); and every
  minor (support contact in every text and no price without one, DHIS v3 compliance as a month, the unsuspend audit, a
  safety reason replacing another recorded, 2029 UPI references, skipped labs reported, amounts never scanned,
  `published_at`/`delivered_at` rules, one failing lab never stops the reminder pass, the 0055 backfill tested). Migration
  0056. **Tested:** RED first (`round3-red.log`: 33 failed, 11 passed on 15a95d1 — each pass explained); mutations 52 of 52
  killed (the security reviewer's 2 survivors and the data reviewer's 10, re-expressed where the code changed, and 40 of
  mine; two needed a new test, one a source edit — ledger); two full runs at 9bfa575: runA 17:53:31–18:07:07 UTC 1731
  passed, runB 18:07:07–18:19:58 UTC 1731 passed; host = MinIO clock at each start and end; ruff clean; live `money-check.sh` (35 steps) + family
  29 + results 28 + orders 25 + catalogue 16 + members-join 26 + foundation 14 PASSED on a fresh API + worker (dev DB with
  its older rows migrated 0055 → 0056), 0 ERROR / 0 WARNING / 0 Traceback lines. **NOT tested:** the ₹1 floor across
  invoices, TDS windows and the clock-skew approval live (the database clock cannot move; suite only); an invoice with
  invented lines refused at commit live (suite only); a real payment provider; real ABHA publications (plan 06); the
  accountant's and lawyer's answers (Q-A16, Q-6, Q-7 added); production hosting. KNOWN-BUGS NB-030 lists the round-3
  leftovers.
- **2026-11-29: Plan 06 Part A (ABDM connector) BUILT against a FAKE gateway, awaiting review round 1; Part B needs
  sandbox access.** Plan `docs/superpowers/plans/2026-11-28-plan-06-abdm.md`; ledger
  `.superpowers/sdd/2026-11-28-plan-06-abdm/progress.md` (every builder ruling, incl. the security review's C-1..C-11);
  owner note `docs/superpowers/specs/2026-11-28-amendments-abdm.md` (PROPOSED: OD6-1..OD6-8 built with the recommended
  answers, each a setting; §6 tested / NOT tested; §7 as built). Code in `backend/app/abdm/` (+ `app/fhir/`), off by
  default (`ABDM_ENABLED=false`), migrations 0057–0061. ~~Product rule (C-11): linking always needs an ABHA check by an
  OTP to the ABHA's own mobile, of the exact ABHA address linked, on every order.~~ (superseded by round 1's P-1 and
  round 2's Q-15: an M1 check, or ABDM's login with ABDM's VERIFIED ABHA number — see the round-2 entry.) **Tested:** 1946 automated tests,
  two full runs both passed (host, database and MinIO clocks equal), ruff clean; live `abdm-check.sh` (22 steps,
  against the fake gateway as a process) + money 35 + family 29 + results 28 + orders 25 + catalogue 16 + members-join
  26 + foundation 14 PASSED on fresh API + worker processes (dev DB migrated 0056 → 0061), 0 ERROR lines. **NOT
  tested:** any call to real ABDM; a real PHR app or HIU; Fidelius byte-for-byte against `fidelius-cli` and FHIR
  through the HL7 validator (both need the owner's permission to download the tools); callback tokens against ABDM's
  REAL keys (B8 — required before any real report is served); ABHA creation and M4 (not built); the web pages.
  **Before review round 1 / Part B read** the plan-06 section of `plan-01-carry-forward.md` and KNOWN-BUGS NB-031.
- **2026-11-29: Plan 06 Part A BUILT, round-1 fixes done** (then: awaiting round 2 — superseded by the 2026-12-02 entry). Review round 1 (3 reviewers: 2 Critical —
  the same one found twice — 30 Important, 31 Minor) fixed test-first under the coordinator's rulings P-1..P-21, C-12
  and C-13 (fix list `.superpowers/sdd/2026-11-28-plan-06-abdm/fix-r1.md`; builder rulings R1-1..R1-46 in the ledger;
  every behaviour change, its cost and the answers to the reviewers' questions in the owner note §8). The Critical: a
  withdrawn or expired consent now stops every transfer at once (re-checked under a lock before every page; a
  withdrawal cancels queued work in its own transaction). The ABHA app can link a report again (P-1: ABDM's own login +
  a strict match + the order phone's code; C-13: an order carrying an ABHA number needs the same ABDM-verified number);
  one approved lab per HFR id (the dev database's 52 duplicates released with audit rows); a found bug: the
  publication rule allowed clock skew only one way (0067). Migrations 0062–0067. **Tested:** 2060 automated tests (+1 skipped), two full runs both passed (09:06–09:26 and 09:26–09:46 UTC 2026-11-29; host, database and MinIO clocks equal at each start and end); ruff clean;
  RED log `round1-red.log`; mutations: 135 (the security reviewer's 23 and the data reviewer's 51 adapted, plus 61 of
  the builder's) — all killed except 9 proven equivalent; live `abdm-check.sh` (22 steps) passed three times back to back, then money 35 + family 29 + results 28 + orders 25 + catalogue 16 + members-join 26 + foundation 14 on a fresh API + worker (dev DB migrated 0061 → 0067; older rows kept, 52 duplicate-HFR labs released with audit rows), 0 ERROR lines. The 1 skipped test is the HL7 FHIR validator run
  (needs the owner's permission to download the tool). **NOT tested:** any call to real ABDM; whether real DISCOVER
  messages carry a verified mobile and ABHA number (P-1 and C-13 depend on it — Part B, B6); per-page key material at a
  real HIU (B5); callback tokens against ABDM's real keys and the B8 must-haves (artefact signatures, token replay
  defence); Fidelius against `fidelius-cli`; the web pages; per-process limits with more than one worker. **Before
  round 2 read** the owner note §8, the "Added by plan 06 review round 1" section of `plan-01-carry-forward.md` and
  KNOWN-BUGS NB-031.
- **2026-12-01: Plan 06 Part A BUILT, round-2 fixes done** (then: awaiting round 3 — superseded by the 2026-12-02 entry). Review round 2 (3 reviewers: 0 Critical,
  14 Important, 24 Minor) plus four findings of an automated security review of the round-2 commits — all fixed
  test-first under the coordinator's rulings Q-1..Q-19 (fix list `.superpowers/sdd/2026-11-28-plan-06-abdm/fix-r2.md`;
  builder rulings R2-1..R2-32 in the ledger; owner note §9). **Only the patient's own act is their agreement** (Q-1
  reverses round 1's P-3: a clinic's or EHR's "yes" is its statement only); the family app never overturns an adult
  relative's own answer (Q-2); **linking from the ABHA app needs ABDM's VERIFIED ABHA number** and an ABHA on the order
  (Q-15; ABDM's text only for orders the search could find, Q-3); the sender corrects an order's ABHA
  (`PATCH /orders/{id}/abha`) and the patient may confirm their OWN ABHA on an order sent without one — strict name,
  gender, year of birth, or ABDM's verified mobile = the order's phone (Q-5, Q-19); **B8 is a hard startup gate**: ABDM
  cannot start outside local/test until Part B confirms ABDM's formats (`ABDM_B8_FORMATS_CONFIRMED`), consent
  artefacts are signature-checked and only their SIGNED fields used (Q-14, Q-18), a callback token is bound to the one
  callback it came with (Q-16); a withdrawn report is never pushed mid-transfer (Q-13); a lab never learns another
  lab's HFR id (Q-17); the back-off never overflows (Q-7); 0065 refuses duplicate HFR ids outside local/test (Q-6);
  downgrades that would lose rows are refused first (Q-8). Migrations 0068–0073. **Tested:** 2202 automated tests (+1 skipped: the HL7 validator, not downloaded), two full runs at 1f70713 both
  passed (19:12:50–19:37:59 and 19:38:00–20:02:59 UTC 2026-12-01; host, database and MinIO clocks equal at each start and
  end), ruff clean; RED first for every batch (`round2-red.log`, batches A–G); mutations: 93 (the security reviewer's
  survivors incl. R-T03 and R-T12, the data reviewer's E1–E3 and D2-01..D2-27 re-expressed, and the builder's own) —
  first pass 76 killed, every survivor then pinned (`tests/test_abdm_r2_pins.py`): 91 killed, 2 proven equivalent; live
  `abdm-check.sh` (22 steps, consent artefacts signature-verified with the fake's TEST key, the replay store on) passed
  three times back to back, then money 35 + family 29 + results 28 + orders 25 + catalogue 16 + members-join 26 +
  foundation 14 on a fresh API + worker (dev DB migrated 0067 → 0073 with its older rows; the 344 R1-46 labs given their
  audit rows), 0 ERROR / 0 WARNING / 0 Traceback lines; every key revoked (200, then 401; NB-032). **NOT tested:**
  any call to real ABDM (ABDM's artefact signature format, callback-token issuance per callback and DISCOVER's
  verified ABHA number are OUR readings until the sandbox); a real PHR app or HIU (how an HIU treats a skipped page);
  Fidelius against `fidelius-cli`, FHIR through the HL7 validator (the owner's permission is needed to download them);
  the web pages for Q-5; more than one worker process. **Before round 3 read** the owner note §9, the "Added by plan 06
  review round 2" section of `plan-01-carry-forward.md` and KNOWN-BUGS NB-031 (h)–(p).
- **2026-12-02: Plan 06 Part A BUILT, round-3 fixes done** (then: awaiting the coordinator's final check — DONE, see the 2026-12-03 entry).
  Review round 3 (3 reviewers: 0 Critical, 11 Important, 23 Minor) fixed test-first under the coordinator's rulings
  S-1..S-4, T-1..T-4, D-1, D-2 and every minor (fix list `.superpowers/sdd/2026-11-28-plan-06-abdm/fix-r3.md`; builder
  rulings R3-1..R3-27 in the ledger; owner note §10 with ONE new owner question, Q-R3-1). **Every ABHA binding now checks
  the PERSON** (gender, year of birth — an age ±1 year — and name) whoever typed the ABHA (S-1); a wrong ABHA is undone
  by the sender's PATCH before linking and by the operator's audited `POST /api/v1/admin/abdm/orders/{id}/wrong-abha`
  after (WRONG_PATIENT: never served again, transfers cancelled; ABDM is not told until Part B, B12); a patient naming
  their own ABHA needs a KYC-backed one (T-1); a clinic's or EHR's "agree" is refused 422 (S-2; `ask_patient` texts the
  results link instead; clinics read `GET /orders/{id}/abha` without the answer); every ABHA text names a step that
  exists (S-3, a static route map); a late ABDM answer to a last attempt is processed on the real path (D-1); the replay
  store uses the database clock and a clock-skew alarm exists (T-3); a 401 drops the cached gateway session (found by
  the live check). Migrations 0074–0075. **Tested:** the round-3 test modules and every older test file their changes touched passed at the code before the final pins; **the two full-suite runs at the final code are NOT done yet** — stopped 2026-12-02 ~07:30 UTC because other software on the host pushed the load average to 300–860 and the Docker VM's database and MinIO clocks jumped by up to 944 s (NB-006; a skewed run never counts); ruff clean; RED first (`round3-red.log`: batch 1, 44 of
  69 failed on the old code, every pass a missing test proven by a killed mutant; batch 2 the live-found session bug);
  mutations: **INCOMPLETE** — the builder's own 38: 34 killed in the run, B3-15 and B3-16 survived and were then pinned (`tests/test_r3_late_pins.py`; each pin passes on the real code and fails under its mutant), B3-11 and B3-12 to be re-run (re-targeted mid-run after the route logic moved into `correction.mark_wrong_abha`); the security reviewer's 44: 3 run, 3 killed, 41 NOT run; the data reviewer's 51: NOT run (same host-load stop); live `abdm-check.sh` (27 steps — five new: Q-15 discovery binding, S-1 refusal + the EHR's PATCH,
  S-2 refusal + status view, T-1 refusal + self-naming, the operator's wrong-ABHA mark) PASSED three times back to back,
  then money 35 + results 28 + orders 25 + catalogue 16 + members-join 27 (now revoking its EHR key) + foundation 14
  PASSED on a fresh API + worker, family 29 PASSED on a fresh API + worker re-run (its first try failed at step 2, a
  sign-in code refused — not reproduced); 0 ERROR / 0 WARNING / 0 Traceback lines; dev DB migrated 0073 → 0075 with its
  older rows (0 NOT VALID constraints; 26 older FAMILY_APP/ABHA_Q1 answers kept); 22 stale dev live-check keys revoked
  with audit rows (NB-032 closed). **NOT tested:** any call to real ABDM; ABDM's real KYC field for an ABHA-address
  login, one-token-per-callback and signed bodies (B8 e–g); an un-link at ABDM (B12); the clock alarm reaching a person;
  more than one worker; the web pages; Fidelius / HL7 validator (not downloaded). **Before the final check / Part B
  read** the owner note §10, the "Added by plan 06 review round 3" carry-forward section and KNOWN-BUGS NB-031 (q)–(v),
  NB-033.
- **2026-12-03: Plan 06 Part A (ABDM connector, against a FAKE gateway) DONE — 3 review rounds (3 reviewers each), all
  fixed; confirmed by the coordinator's final check.** Two full runs at 1d15be8 + the coordinator's pins: **2289 passed,
  1 skipped, both** (J1 09:18–09:43, J2 09:46–10:11 UTC; host, database and MinIO clocks equal at each start and end),
  ruff clean. Round-3 mutations ALL run, clocks in step: **130 — 121 killed by the suite, 4 killed by new pins
  (`tests/test_r3_late_pins.py`, `tests/test_r3_mutant_pins.py`), 5 proven equivalent, 0 open** (builder 38, security
  reviewer 41, data reviewer 51; rulings in the ledger). Coordinator fixes found by its own full runs: the inbox loads
  every handler itself (DONT-DO #124), the outbox lease measured on the database clock, a retry-wait test's deadline.
  **Still NOT tested:** any call to real ABDM (Part B, needs sandbox access); Fidelius against `fidelius-cli` and FHIR
  through the HL7 validator (need the owner's permission to download them); more than one worker; ABDM's real KYC field,
  one-token-per-callback, signed bodies (B8 e–g); un-linking at ABDM (B12).
- **2026-12-03: Web app (plan `docs/superpowers/plans/2026-12-03-plan-web-dashboards.md`, 43 tasks, plan reviewed by 3
  reviewers, rulings W-1..W-15) IN PROGRESS** (superseded by the 2026-12-04 entry) — `web/` (React + TypeScript + Vite). Built: A1–A11, A14, A20–A25b
  (scaffold + security headers, API client, display primitives, sign-in/roles/idle sign-out, Playwright harness
  `scripts/verify/web-e2e.sh` with the installed Chrome, join/claim, member settings, clinic orders/new order/settings,
  patient link/results/ABHA, operator queue/members/catalogue/critical/ABDM/billing). At 1d15be8: 397 unit tests,
  `web-e2e.sh` 17 journeys passed (4 waiting on Part B), 0 ERROR lines, 0 leaks. Code review round 1 (1 Critical, 25
  Important, 54 Minor) — fixes in progress under rulings Y-1..Y-14
  (`.superpowers/sdd/2026-12-03-plan-web-dashboards/fix-r1-code.md`). **NOT built:** lab pages (A12, A13, A15–A19),
  backend additions B1–B10, C1–C4, D1; review rounds 2–3.
- **2026-12-04: Web app — every task built (A1–A25b, B1–B10, C1–C4, D1); code review rounds 1 and 2 fixed; round 3
  found 2 Critical** (superseded by the next entry: round 3 DONE) **(fixes then in progress, rulings AA-1..AA-9 in `.superpowers/sdd/2026-12-03-plan-web-dashboards/
  fix-r3-code.md`).** Round 1 (1 C / 25 I / 54 M, rulings Y-1..Y-14) and round 2 (2 C / 15 I / 37 M, rulings Z-1..Z-16 in
  `fix-r2-code.md`: an unflagged value never says "within range", the PDF names a withdrawn or corrected value it still
  prints, re-reads keep typing and messages, Enter never sends clinical data, the lab list marks and filters critical
  and overdue orders and shows the clinic's contact number while an alert is open, one rule for "critical
  unacknowledged", self-requested link texts capped per (sender, clinic, phone) per India day and per order, invite and
  key-claim tokens only after `#`) all fixed test-first. Backend migrations 0076–0077. Owner note
  `docs/superpowers/specs/2026-12-03-amendments-web.md` (OD-W2..OD-W11; §12 tested / NOT tested).
  **Tested (at c3801e0):** backend 2402 passed + 1 skipped in two full runs (N1 14:01–14:27, N3 15:20–15:45 UTC; host,
  database and MinIO clocks equal at each start and end; a run between them under host load ~55 had 8 database
  timeouts in one file, which passed 17/17 twice alone — not counted), ruff clean; web 916 unit tests, typecheck,
  safety scan, build, patient bundle 139.1 KB ≤ 150 KB; `web-e2e.sh` 48 journeys (47 desktop + 1 phone) and `--abdm` 4
  journeys (FAKE gateway only) passed in the installed Chrome, 0 ERROR lines, 0 leaks (520 run secrets checked), every
  key revoked (200 → 401), the run's operator person deactivated; the 8 live checks (foundation 14, members-join 27,
  catalogue 16, orders 25, results 28, family 29, money 35, abdm 27) passed on a fresh API + worker at D1 (members-join
  re-run after round 2); accessibility crawl of every route as all six roles: 0 serious/critical (axe, WCAG 2.2 AA);
  phone (360×640, Slow 3G, 4× CPU): texted link → code step in 11.4 s / 11.5 s (limit 20 s).
  **NOT tested:** browsers other than Chrome, a real phone, a screen reader, a real SMS provider, the hosting proxy and
  its headers, Linux/hosting, real ABDM; a new patient link opened in the SAME tab as an old one is not read (NB-034
  (e)); round-3 fixes (in progress).
- **2026-12-04: Web app (plan `2026-12-03-plan-web-dashboards.md`) DONE — 3 code review rounds (3 reviewers each), all
  fixed.** Round 3 (0 C / 0 I / 4 M security, 2 C / 4 I / 7 M UX, 0 C / 1 I / 7 M API; rulings AA-1..AA-9 in
  `fix-r3-code.md`; builder rulings `Task R3:` in the ledger; owner note §13 corrected and §14): results held on screen are
  dropped when the order's results change, and "Acknowledge" is offered only with the critical value (or "no typed
  values — open its PDF") on screen; flags must agree with the numbers and with the critical answer (a changed value
  clears its flag, a contradicting flag is questioned, "No critical" with a critical flag refused naming the value); a
  kept draft drops tests a colleague reported meanwhile and names them; a correction confirms patient, order and
  version; typed reports guarded on leaving; a shown API key leaves the page on `pagehide`; the clinic's number labelled
  "the clinic's registered contact number" (OD-W11 reworded); `renew` no longer spends the `find` budget and the operator
  sees sweeps per sender, clinic, lab and phone (migration 0078); the path-form POST token routes answer 405.
  **Tested:** RED first (web new tests on c3801e0; backend 9 of 9 failed), mutations 46 run — all killed (web 36, backend
  10, plus the reviewers' R3-M1 and R3-M4's replacement); backend two full runs at 12707ed: **2411 passed + 1 skipped,
  both** (Q1 17:26–17:56, Q2 17:59–18:27 UTC; host, database and MinIO clocks within 1 s at each start and end; an
  earlier run P1 failed one EXPLAIN test that asserted the planner's index choice — fixed to assert the rule, re-proved
  against its mutant, DONT-DO #148), ruff clean; web 968 unit tests, lint, build, patient bundle 139.3 KB,
  `api:types:check`; `web-e2e.sh` 48 journeys + `--abdm` 4 (FAKE gateway) in the installed Chrome, 0 ERROR lines, 0
  leaks; the 8 live checks (foundation 14, members-join 27 incl. the 405 step, catalogue 16, orders 25, results 28,
  family 29, money 35, abdm 27) on fresh API + worker processes, dev DB at 0078, 0 ERROR / 0 Traceback lines; every key
  revoked (200 → 401). **NOT tested:** a real browser's back/forward cache (jsdom only); browsers other than Chrome, a
  real phone, a screen reader; a real SMS provider; the hosting proxy; real ABDM; outside clients of the retired path
  routes; the operator's new counts against real traffic; NB-034 (e) and (g) remain open.
- **No ABDM sandbox access yet** — the owner's company applies for it. Part B (B1–B11) waits for it.
- Copying from `../online-clinic/abha-identity-service` and `pharmacy-network-service` is now allowed **as the
  approved design lists** (read only there; copy, never link).

**Start every session by reading the approved design, then `docs/CONVERSATION-SUMMARY-2026-11-21.md`, then the
current build plan.**

---

## SEPARATION FROM THE EHR (non-negotiable)

1. **Never import, call into, or edit anything in `../online-clinic`** from this project.
2. **The EHR is a customer, not a parent.** It reaches this network only through the public API — the
   same door every other clinic software and the family app use. No private shortcut, ever. A private
   shortcut is the end of "neutral".
3. **Own everything:** own git repository, own database, own keys, own containers, own ports. This must
   run with the EHR switched off.
4. **Code that will move here later** (copy, do not link): `pharmacy-network-service` and
   `abha-identity-service` in the EHR folder. Copy them only when the approved design calls for it.
   Known gaps to fix on arrival are listed in `docs/research/05-existing-pharmacy-and-abha-services.md`
   (US-shaped pharmacy fields, no Indian drug licence field, one shared API key, no ABDM gateway).
5. **EHR rules are reference only.** `docs/reference/from-ehr/` holds the EHR's `CLAUDE.md` and its
   anti-pattern list for the lessons in them. Its service table, ports, logins, keys and Kong routes
   describe a different system.

---

## PRODUCT RULES (these come from Indian law and from being neutral)

1. **The patient chooses** the lab, pharmacy or imaging centre. The doctor may suggest; the patient decides.
2. **No paid ranking.** Search and listing order can never be bought.
3. **No money to doctors per order.** The medical council bans referral commissions.
4. **Explicit patient consent before a prescription goes to a pharmacy**, and the consent is recorded.
5. **Never sell medicines.** Route to licensed pharmacies only; online pharmacy rules are unsettled.
6. **Ultrasound is not a normal order.** It falls under a separate law (PCPNDT) with a mandatory form.
7. **Never store Aadhaar numbers.** Store the ABHA number only protected (keyed digest + encrypted value
   + mask), the way `abha-identity-service` already does.
8. **Consent decides what flows into ABHA.** Nothing is pushed to a patient's record without it.
9. **The core must work with ABDM and UHI switched off.** They are connectors, not foundations.
10. **Never sell or share patient data.**

Anything touching fees, commissions or pharmacy sales needs a healthcare lawyer's view before it ships.

---

## ENGINEERING RULES (carried over from the EHR because they are general)

**Evidence before "done"**
1. Never say "done" without testing. If it was not run, say "built but NOT tested".
2. Test the write path, not just the display. Fill → save → read the stored value back.
3. Test through the real path (the public API, as a member would call it), not a private back door.
4. Show the command, the status code and the response for every claim.
5. Be exact about coverage: "Tested: X, Y. NOT tested: Z."
6. HTTP 200 is not proof. Inspect the stored values: is each field *correct*, or merely non-null?
7. An empty table usually means the write path is broken, not that there is no data.

**Code**
8. `datetime.now(timezone.utc)` always; never `datetime.utcnow()`. Columns are `DateTime(timezone=True)`.
9. Every query is scoped to the calling member/tenant, taken from the authenticated key — never from the request body.
10. Events are published through a transactional outbox, in the same transaction as the change. `flush()` before reading a new record's id.
11. Literal routes before `/{id}` routes.
12. No patient data in logs — record ids only.
13. Secrets never go in git. `.env` files are ignored and blocked by the commit hook; only `.env.example` is allowed.
14. A public, unauthenticated endpoint must be rate-limited at the proxy, not by trusting a forwarded header.
15. Curl the real endpoint before writing code against it. Never guess a field name.

**Process**
16. One design document, approved by the owner, before any building (`docs/superpowers/specs/`).
17. Ask the owner before granting any permission, role or access that was not explicitly approved.
18. Commit only when asked. Never commit on the owner's behalf by default.
19. After every bug fix: write down why it broke, look for the same pattern elsewhere, and add it to
    `.claude/agent-memory/shared/DONT-DO.md` or `KNOWN-BUGS.md`.
20. Write for a non-specialist owner: plain language, the answer first, numbers with their units.

---

## WHAT IS IN THIS FOLDER

| Path | What it is |
|------|------------|
| `docs/CONVERSATION-SUMMARY-2026-11-21.md` | Everything decided so far, marked as owner-confirmed, proposed, fact or unconfirmed. **Read first.** |
| `docs/research/` | All research so far. Start with its `README.md`. |
| `docs/superpowers/specs/` | Design documents (approved: `2026-11-23-lab-order-network-design.md`). |
| `docs/superpowers/plans/` | Build plans, one per design step (plan 01 = foundation). |
| `backend/` | The order network service (FastAPI + PostgreSQL). Start with `backend/README.md`. |
| `docs/reference/from-ehr/` | The EHR's rules and anti-pattern list. Reference only. |
| `.claude/agents/` | Five working agents (backend, frontend, devops, reviewer, test-suite), copied from the EHR with a project-context note at the top of each. |
| `.claude/skills/clinical-frontend-patterns/` | Healthcare UI safety patterns. |
| `.claude/agent-memory/shared/` | This project's own `DONT-DO.md` (lessons from real bugs) and `KNOWN-BUGS.md` (open items, NB-xxx). |
| `scripts/verify/` | `foundation-check.sh`, `members-join-check.sh`, `catalogue-check.sh`, `orders-check.sh`, `results-check.sh`, `family-check.sh`, `money-check.sh` (working live checks) plus EHR templates not yet adapted. See its `README.md`. |
| `scripts/git-hooks/pre-commit` | Blocks committing `.env` secrets and `datetime.utcnow()`. Installed into `.git/hooks`. |
| `tmp/HANDOFF-TEMPLATE.md` | The form a builder agent fills in for the reviewer agent. |

## HOW WORK IS DONE HERE

```
Research → Design document (owner approves) → Plan → Build one piece at a time
→ Reviewer agent checks it independently → Fix → Record what was learned
```

Builder agents (backend, frontend, devops) implement and hand off. The reviewer agent tests
independently and never takes the builder's word for it.
