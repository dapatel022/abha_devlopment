# Plan 04A — Orders and Lab Choice: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (inline) to implement this plan
> task-by-task, test-first. Steps use checkbox (`- [ ]`) syntax.

**Goal:** A clinic (doctor, staff, admin, or its key) or an EHR/EMR app acting for an authorising clinic places a lab
order in a doctor's name for a patient of its own. The lab is chosen in one of the three ways of design §4.1, and the
choice is recorded with who chose, when and the evidence (§4.4). The patient has no account: a signed, expiring link
plus an OTP to the order's phone unlocks that ONE order (view, choose/confirm a lab, decide later, cancel). Labs
accept, decline (back to the patient), collect the sample and start testing; a "decide later" code is redeemed at any
member lab with the patient's OTP. Every change is an append-only order event with a per-order sequence number, sent as
a signed webhook to the sender and to API labs. Timers (reminder, expiry, not-accepted alert) run in the worker on the
database clock. **Results (plan 04B) attach to this without reshaping it.**

**Architecture:** same single FastAPI service. New module `app/orders/`:
`states.py` (status enum + THE transition table), `models.py` (patients, orders, order items, sends + price snapshot,
order events, patient links/sessions, order codes), `schemas.py`, `service.py` (create, transition, send, cancel,
views), `patients.py` (link + OTP + patient session), `lab.py` (lab actions, code redemption), `timers.py` (worker
sweep), `router.py` (members), `router_lab.py`, `router_patient.py`. New module `app/webhooks/`: `models.py`
(per-member secret, deliveries), `service.py` (enqueue, sign), `dispatcher.py` (per-destination claim, SSRF check on
the resolved IP, retries), `router.py`. The worker runs three loops: outbox, webhooks, timers.

**Tech stack:** unchanged (Python 3.12, FastAPI 0.165, SQLAlchemy 2 async, Alembic, httpx, pytest on real PostgreSQL 16).
No new dependencies.

**Spec:** design §2, §3, §4.1, §4.3, §4.4, §5, §7.2, §7.4–7.5, §9.1/9.3, §10. Binding: R-01..R-05
(`release-1-progress.md`); every "plan 04" item in `plan-01-carry-forward.md` (table below).

## Global constraints
- Everything from plans 01–03 still holds (UTC-aware times; `network_app` role; `DbSession` alias only; scope from the
  credential only; error envelope; literal routes before `/{id}`; typed audit/outbox payloads; `describe_exception()`;
  route templates in logs; deny-by-default dashboard writes, opened with `@write_roles`; NUL check after auth).
- Migrations continue from `0028`. `network_app` gets **no DELETE/TRUNCATE** on any new table; `order_events` is
  append-only (no UPDATE either; trigger like `audit_events`).
- **No patient data in logs, audit details, outbox payloads or webhook payloads:** ids, statuses, enums, counts only.
  Patient name stays in `patients`; phone and ABHA are protected (digest + Fernet + mask + key fingerprints) and covered
  by the key-rotation script.
- **Database clock** for every timer comparison (`status_changed_at` written by `now()`; DONT-DO #30).
- **Lock order:** member rows (sender/clinic, then lab) → doctor row → order row. Member rows `FOR SHARE` (blocks a
  concurrent suspension or offer change), order row `FOR UPDATE`. Never the reverse.
- **No silent auto-send:** a doctor's pre-selection reaches a lab only with the staff tick "patient agreed" (②a) or the
  patient's own confirmation through the link + OTP (②b). Enforced in one function (`service.send_to_lab`) and by a
  database check (`order_sends` evidence columns).

## Review focus
1. **Who chose the lab** — every SENT has `choice_mode`, `chosen_by`, time and evidence; a pre-selection never sends
   by itself → `test_no_silent_auto_send`, `test_choice_is_recorded_for_every_mode` (Task 3–4).
2. **One link, one order** — a link + OTP opens only its own order; another order on the same phone stays closed;
   OTP attempts survive the failed request → `test_link_unlocks_one_order_only` (Task 3).
3. **Scope** — doctor sees orders in their name only; staff the clinic's; an app only those it created; a lab only those
   at it; the operator none → `test_who_sees_which_orders` (Task 2, 4).
4. **Transitions** — the Python table and the database trigger agree on all 11×11 pairs → `test_transition_table`.
5. **Webhooks** — signature verifies; a slow member does not delay another; resolved private IPs refused at delivery →
   `test_webhook_*` (Task 5).
6. **Neutrality** — order counts never move a lab → `test_neutrality_property_related_rows` (Task 6).

## Obligations from `plan-01-carry-forward.md`
| Obligation | Where |
|---|---|
| Per-order event sequence in webhook/outbox payloads | Task 1 (`orders.event_seq`, `order_events.seq`), Task 5 |
| Handlers idempotent on event id, fully async, read → call → write | Task 5 (delivery rows unique per member+event; fenced) |
| Worker per-destination isolation | Task 5 (≤ 1 in flight per member, N concurrent) |
| Webhook SSRF check on the RESOLVED IP at delivery; APPROVED `webhook_url` only | Task 5 |
| Idempotency-Key MANDATORY on order creation | Task 2 |
| Sendability at creation AND at send | Task 2, 3, 4 |
| `@write_roles("DOCTOR","CLINIC_STAFF")` for order creation; doctor identity R3-3 via `doctor_for_caller` | Task 2 |
| Member lock before doctor lock (DONT-DO #20) | all tasks (global constraint) |
| Price snapshot at SENT; re-check `lab_can_receive` + offers every test at send | Task 3 (`send_to_lab`) |
| `COMPONENT_IN_PANEL` / `PANELS_OVERLAP` / `TEST_RETIRED` at order creation (`lab_list.resolve_codes`) | Task 2 |
| Patient page lists labs through `lab_list.build_query` + `run`; mode ③ no doctor marks | Task 3 |
| Mode ② patient told "Dr X suggests <lab>" | Task 2 (message), Task 3 (view) |
| Name search is within the radius (say so) | Task 3 (response note `name_search_within_radius`) |
| Order-count neutrality test | Task 6 |
| SENT-not-accepted orders when a lab is suspended / flagged for re-verification | Task 4 (ruling O-8; **superseded by review round 1, I1: only suspension moves them**) |
| What a suspended clinic/app may still see | Task 2 (ruling O-3) |
| Captured message bodies with live tokens/OTPs purged | Task 6 (ruling M-2) |
| A route for doctors without a login (SMS to the doctor) | not built (orders are placed by staff/EHR; ruling O-4) |
| Streaming report downloads with their own session; upload routes raise body limit + validate PDFs | **04B** |
| "Changes since cursor" feeds not on app-time keyset | 04A lists use offset pages; a change feed is **04B/web** |
| Outbox DONE-row retention job | hosting (NB-004) |
| Critical-alert acknowledgement as the doctor (R3-3) | **04B** |

## File structure
```
backend/app/orders/{__init__,states,models,schemas,service,patients,lab,timers,router,router_lab,router_patient}.py
backend/app/webhooks/{__init__,models,service,dispatcher,router}.py
backend/app/messaging/templates.py   fixed patient message texts (+ which carry a live secret)
backend/alembic/versions/0029_orders.py, 0030_webhooks.py
backend/tests/test_order_states.py, test_orders.py, test_patient_links.py, test_lab_orders.py, test_webhooks.py,
              test_order_timers.py, orders_helpers.py
scripts/verify/orders-check.sh (+ scripts/verify/webhook_receiver.py)
```

---

### Task 1: States, tables, transition trigger
- `OrderStatus` (11 values of §4.3), `TRANSITIONS`, `CANCELLABLE` (before SAMPLE_COLLECTED), `TERMINAL`.
- Tables: `patients` (per sender: `owner_member_id`, optional `sender_ref` unique per owner, name, birth date or age,
  sex, protected ABHA + `abha_checksum_valid`), `orders` (sender, clinic, doctor — nullable with a CHECK by sender kind
  for plan 05 —, patient, door, entered-by, urgency, note, protected phone, status, `status_changed_at` (DB),
  `event_seq`, `choice_mode`, `chosen_by`, suggested lab, current send/lab, attention, code digest, timer stamps),
  `order_items`, `order_sends` (lab, choice mode, chosen_by, evidence kind/actor/ref, total paise, ended reason) +
  `order_send_prices`, `order_events` (seq, kind, from/to, reason, actor type/handle/member, door, DB time),
  `patient_links`, `patient_sessions`; `otp_challenges` gains `order_id`, `patient_link_id`, `requested_by_member_id`
  and purposes ORDER_ACCESS / ORDER_CODE_AT_LAB; message templates.
- Trigger `orders_status_guard`: refuses any status change not in the table; `order_events` append-only.
- [ ] RED `test_transition_table` (Python == DB for every pair), `test_order_events_are_append_only`,
  `test_doctor_required_for_clinic_orders` (CHECK), `test_new_protected_columns_rotate`.
- [ ] GREEN; suite + ruff; commit.

### Task 2: Placing an order; reading orders
- `POST /api/v1/orders` (Idempotency-Key REQUIRED → 422 `IDEMPOTENCY_KEY_REQUIRED`), `NewBusinessCaller`,
  `@write_roles("DOCTOR","CLINIC_STAFF")`. Doctor: a DOCTOR session = its own record (`doctor_for_caller`); staff,
  admins and the clinic key name `doctor_id` of their clinic; an EHR/EMR app names `clinic_id` + `doctor_id` of a clinic
  that authorised it; a PHR app → 403 `FAMILY_ORDERS_NOT_YET` (plan 05). `sendability()` under member→doctor locks.
- Body: `patient {ref?, full_name, phone, birth_date | age_years, sex, abha_number?}`, `tests [codes]`, `urgency`,
  `clinical_note?`, `lab_choice {mode, lab_id?, patient_agreed?}`. Modes ① and ②a send at once (Task 3's
  `send_to_lab`); ②b → AWAITING_PATIENT_CONFIRMATION + link "Dr X suggests <lab>"; ③ → AWAITING_PATIENT_CHOICE + link.
- `GET /api/v1/orders` (status, attention, limit/offset), `GET /api/v1/orders/{id}` (timeline), `POST
  /api/v1/orders/{id}/cancel`.
- [ ] RED `test_create_order_each_mode`, `test_idempotency_key_required_and_replayed`,
  `test_order_tests_validated`, `test_patient_per_sender`, `test_abha_stored_protected`, `test_who_may_create`,
  `test_who_sees_which_orders`, `test_unsendable_sender_refused`.
- [ ] GREEN; suite; commit.

### Task 3: Patient link, OTP, patient actions; `send_to_lab`
- `send_to_lab(order, lab, choice)`: sender still sendable; lab `lab_can_receive` + offers every test (locked);
  price snapshot; send row with evidence; event; messages; webhooks.
- Public: `GET /patient-links/{token}`, `POST …/otp`, `POST …/verify` → patient token (`X-Patient-Token`, 30 min,
  one order). **Superseded by review round 1: `POST /patient-links/peek|otp|verify` with the token in the body; SMS
  links carry it in the URL fragment.** Patient: `GET /patient/order`, `GET /patient/order/labs` (build_query + run, no marks),
  `POST /patient/order/choose|confirm|decide-later|cancel`.
- [ ] RED `test_link_unlocks_one_order_only`, `test_patient_confirms_suggestion`, `test_patient_chooses_another`,
  `test_patient_picks_from_list_without_marks`, `test_decide_later_issues_code`, `test_patient_cancels`,
  `test_send_rechecks_lab_and_offers`, `test_price_snapshot`, `test_no_silent_auto_send`.
- [ ] GREEN; suite; commit.

### Task 4: Lab work, code redemption, unavailable labs
- `GET /lab/orders`, `GET /lab/orders/{id}`, `POST /lab/orders/{id}/accept|decline|sample-collected|in-testing`
  (`@write_roles("LAB_STAFF")`); decline → DECLINED → AWAITING_PATIENT_CHOICE + "choose another lab" message.
- `POST /lab/order-codes/otp {code}`, `POST /lab/order-codes/redeem {challenge_id, code, otp}` → SENT to this lab,
  `PATIENT_CODE_AT_LAB` / `PATIENT_AT_LAB_WITH_CODE`.
- Suspension / re-verification of a lab enqueues `lab.unavailable`; its handler returns SENT-not-accepted orders to
  the patient's choice (reason `LAB_UNAVAILABLE`). ACCEPTED and later continue (R-01). **Superseded by review round 1
  (I1): suspension only; re-verification blocks new sends. Round 1/2 added release, recollection-needed and the
  72-hour timers — see `docs/superpowers/specs/2026-11-26-amendments-orders.md`.**
- [ ] RED `test_lab_accepts_and_progresses`, `test_decline_returns_to_patient`, `test_lab_sees_only_its_orders`,
  `test_code_redeemed_with_otp`, `test_suspended_lab_orders_return_to_patient`, `test_suspended_lab_continues_accepted`.
- [ ] GREEN; suite; commit.

### Task 5: Signed webhooks
- `webhook_url` allowed for every member kind (held for the operator's approval as in plan 02);
  `POST /members/me/webhook-secret` (shown once; replaces the previous one), `GET /members/me/webhook-deliveries`.
- Deliveries written in the order's transaction; dispatcher in the worker: ≤ 1 in flight per member,
  `WEBHOOK_CONCURRENCY` in parallel, timeout, backoff, FAILED after the attempt budget; resolved-IP check; no redirects.
- [ ] RED `test_webhook_signature_verifies`, `test_webhook_isolation`, `test_webhook_ssrf_resolved_ip`,
  `test_webhook_retries_and_log`, `test_webhook_payload_has_no_patient_data`.
- [ ] GREEN; suite; commit.

### Task 6: Timers, message purge, neutrality
- Worker sweep: reminder after `ORDER_REMINDER_AFTER_HOURS`; EXPIRED after `ORDER_EXPIRE_AFTER_HOURS`; SENT not
  accepted after `ORDER_ACCEPT_ALERT_AFTER_HOURS`; each idempotent under a row lock; bodies of captured secret-bearing
  messages redacted after `MESSAGE_SECRET_RETENTION_HOURS`.
- [ ] RED `test_reminder_once`, `test_expiry`, `test_not_accepted_alert`, `test_secret_bodies_redacted`,
  neutrality with orders.
- [ ] GREEN; suite; commit.

### Task 7: Live check and documents
- [ ] `scripts/verify/orders-check.sh`: all three modes end to end, decline, cancel, code redemption, EHR app with
  Idempotency-Key replay, local webhook receiver verifying HMAC, stored rows read back, no leaks in logs/audit/outbox.
- [ ] Run with `catalogue-check.sh`, `members-join-check.sh`, `foundation-check.sh`; stop processes; revoke keys.
- [ ] README, CLAUDE.md, KNOWN-BUGS, DONT-DO (real bugs only), carry-forward (04B, plan 05, web), progress row; commit.
