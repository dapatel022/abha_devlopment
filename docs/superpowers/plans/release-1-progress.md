# Release 1 — build progress and rulings

The owner said on 2026-11-24: "keep going until it finishes … you have all permission under this folder".
So plans 02–08 are built one after another without stopping, and the decisions the owner had not yet made
are ruled here with the safest default. **Every ruling can be reversed by the owner.**
Each plan: written → built (TDD, real PostgreSQL) → reviewed by 3 independent expert reviewers → fixed,
up to 3 rounds or until a round finds no Critical/Important issue.

Branch: `release-1` (from `main` @ d1e87f7 = plan 01; ca8e3d6 before the 2026-11-27 rewrite of author names — map: `.superpowers/commit-hash-map-2026-11-27.txt`).

## Owner decisions ruled on the owner's behalf (2026-11-24)
- **R-01 Suspended members.** Suspension stops NEW business only: a suspended lab receives no new orders
  and a suspended clinic/app sends no new orders. Work already in progress continues — a suspended lab can
  still update and report orders it already accepted (including critical results), and a suspended clinic can
  still read its past results and acknowledge critical alerts. *Why:* design §9.2 "never switch off anything
  a patient or doctor relies on"; a stranded critical result is a patient-safety failure.
  *Cost if wrong:* a suspended member can still touch its own existing orders (never new ones).
- **R-02 PENDING members.** Confirmed: a PENDING member holds a key/sign-in but can only see and complete
  its own profile (and evidence) until the operator approves it. REJECTED members are refused everywhere.
  *Cost if wrong:* onboarding is slightly stricter than needed.
- **R-03 Plan 06 (ABDM sandbox) waits for sandbox access** (design §8.2). Release 1 is built with the ABDM
  switch OFF; the patient's "add to my ABHA record" agreement is still asked and recorded per order (plan 04)
  so nothing changes when the connector arrives.
- **R-04 Plan 08 (ecosystem test) cannot change the owner's EHR** (`CLAUDE.md` separation rule 1). It uses a
  small simulator client that calls the public API exactly as the EHR and the family app would. Connecting the
  real EHR is the owner's step, on the EHR side.
- **R-05 Web app** (React + TypeScript) is built as its own plan after the backend steps it needs, calling only
  the public API.

## Plans
| Plan | Step | Status |
|---|---|---|
| 01 | Foundation | DONE (committed d1e87f7, was ca8e3d6) |
| 02 | Members join | DONE — 3 review rounds (634 tests ×2 green; `members-join-check.sh` 26 steps + `foundation-check.sh` 14 steps passed 2026-11-25) |
| 03 | Catalogue and lab list | DONE — 3 review rounds (758 tests ×2 green; `catalogue-check.sh` 16 steps + `members-join-check.sh` 26 + `foundation-check.sh` 14 passed 2026-11-25). Ledger: `.superpowers/sdd/2026-11-25-plan-03-catalogue/progress.md` |
| 04 | Doctor order → lab → result | **04A DONE — 3 review rounds** (2026-11-26): 1054 tests ×2 green; mutations 47/48 killed (survivor proven equivalent); `orders-check.sh` 25 steps + catalogue 16 + members-join 26 + foundation 14 passed (fresh API + worker, migrations to 0035). Owner to confirm `docs/superpowers/specs/2026-11-26-amendments-orders.md`. Ledger: `.superpowers/sdd/2026-11-25-plan-04a-orders/progress.md`. **04B (results) DONE — 3 review rounds + verification + final check** (confirmed 2026-11-26 by the coordinator: own full run 1239 passed, ruff clean, host/MinIO clocks equal) (2026-11-26): round 3 fixed 2 Critical (webhook allow-list, backward moves) and the owner rulings E-1..E-9; verification and final-check fixes (B-1/B-2, F-1..F-4, NEW-A..F): 1239 tests, two clean full runs; round-3 mutations 43/44 killed (survivor equivalent); `results-check.sh` 28 steps + orders 25 + catalogue 16 + members-join 26 + foundation 14 passed (fresh API + worker + MinIO, migrations to 0041; NB-020: the Docker VM clock drifted 15 min during the runs). Owner to confirm `docs/superpowers/specs/2026-11-26-amendments-results.md`. **Blocks real patients (ruling D-9): the patient cannot get a fresh result link themselves (O-5, web plan) — build before go-live.** **Owner decision before real labs (round 3, E-5): a daily ceiling of texts per phone number across orders (KNOWN-BUGS NB-017).** Plan `2026-11-26-plan-04b-results.md`; ledger `.superpowers/sdd/2026-11-26-plan-04b-results/progress.md`. |
| 05 | Family-ordered tests | **DONE** (2026-11-28; coordinator's own full run at 57953e9: 1472 passed, ruff clean): round 3 (0 Critical, 8 Important, 18 Minor) fixed test-first under rulings J-1..J-10, migration 0051 — the app's cancel never refused for text volume (cancelled without its text at the budget; the link answers 410), only the app's own texts counted, a morning summary whose every instruction works, adult-relative wording, the critical text ≤ 3 SMS segments (measured), downgrade refusals before the first step (base included), failing summaries retried with an owner way back, redaction only blanks a delivered secret text, fixed trigger search_path; 1472 tests ×2 green (clocks equal); mutations 31 of 32 killed (N11 equivalent); `family-check.sh` 29 steps + results 28 + orders 25 + catalogue 16 + members-join 26 + foundation 14 passed (fresh API + worker, dev DB at 0051), 0 ERROR lines. Earlier, round 2 (0 Critical, 9 Important, 18 Minor) + automated security review S-1/S-2 fixed test-first under rulings H-1..H-9, migrations 0049–0050; 1430 tests ×2 green (clocks equal), RED/GREEN and mutation proofs in the ledger, `family-check.sh` 27 steps + results 28 + orders 25 + catalogue 16 + members-join 26 + foundation 14 passed (fresh API + worker, dev DB at 0050), 0 ERROR lines. Earlier (2026-11-27): round 1 (1 Critical, 15 Important, 19 Minor) fixed test-first under rulings G-1..G-12, migrations 0047–0048; 1358 tests ×2 green (clocks equal), RED/GREEN and mutation proofs in the ledger, `family-check.sh` 23 steps + results 28 + orders 25 + catalogue 16 + members-join 26 + foundation 14 passed (fresh API + worker, dev DB at 0048). Before round 1: 1305 tests ×2 green at the final commit (clocks equal; a fresh reviewer found 0 Critical, 2 Important — fixed —, 8 Minor deferred; a relayed security finding fixed, DONT-DO #61), ruff clean; `family-check.sh` 21 steps + results 28 + orders 25 + catalogue 16 + members-join 26 + foundation 14 passed (fresh API + worker, migrations to 0046 also on existing dev rows). Owner decisions OD-1..OD-5 built with the recommended answers, to confirm in `docs/superpowers/specs/2026-11-27-amendments-family.md` (PROPOSED). The NB-017 per-phone text ceiling (row 04's owner decision) is built (OD-4 confirms the values). Plan `2026-11-27-plan-05-family-orders.md`; ledger `.superpowers/sdd/2026-11-27-plan-05-family-orders/progress.md`. |
| 06 | ABDM sandbox | WAITING for sandbox access (R-03) |
| 07 | Money | **BUILT, round-1 fixes done, awaiting round 2** (2026-11-28): price lists (v1 ₹0), plans, usage ledger (E-9 reversals, roll-forward), monthly statements / GST invoices / credit notes / waivers, manual payments, dues and reminders, the lab's billing view, DHIS report (NHA Corrigendum 7 rules), webhook replay; migrations 0052–0054. Review round 1 (0 Critical, 11 Important, 22 Minor) fixed test-first under rulings K-1..K-10 (NON_PAYMENT keeps patients' orders, one billing lock, INSERT rules on money documents, ABHA fact swept by billing, re-presented cheques, approved labs only, guards pinned by tests); RED log 40 of 48 failed on the old code; mutations 41/41 killed; 1630 automated tests, two full runs both passed (07:20–07:30 and 07:30–07:45 UTC, clocks equal); `money-check.sh` 28 steps + family 29 + results 28 + orders 25 + catalogue 16 + members-join 26 + foundation 14 passed (fresh API + worker, dev DB at 0054), 0 ERROR lines. Owner to confirm `docs/superpowers/specs/2026-11-28-amendments-money.md` (OD7-1..OD7-11, round-1 Q-1..Q-4, Q-W1; lawyer Q-L1..Q-L6, accountant Q-A1..Q-A12). Plan `2026-11-28-plan-07-money.md`; ledger `.superpowers/sdd/2026-11-28-plan-07-money/progress.md`. |
| WEB | Web app dashboards | — |
| 08 | Ecosystem test (simulators) | — |
