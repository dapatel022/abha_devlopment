# Plan 01 → plans 02–08: what carries forward

Plan 01 (foundation) was built on 2026-11-23 and reviewed in three rounds by three independent expert
reviewers each (security/privacy, data/reliability, plan/vision/tests). Everything below was deliberately
left for a later plan, or needs the owner's decision. **Read this before writing plan 02.**

## Decisions only the owner can make (bring to plan 02's design)
1. **What a SUSPENDED member may still do.** Today a suspended member's keys are refused on every route.
   Spec §7.3 only says a suspended lab cannot *receive new orders*. Should a suspended lab still upload
   results — including critical results (§4.2a) — for samples it already accepted, and should a suspended
   clinic still read past results? Decide together with the status split below.
2. **PENDING members.** They may hold a key but reach only `GET /api/v1/members/me`
   (`MemberOnboardingCaller`). Every other member route requires APPROVED by default (`MemberCaller`).
   Confirm this onboarding rule.

## Obligations for plan 02 (members join) — STATUS 2026-11-25: DONE (built, 3 review rounds fixed)
Owner decisions 1–2 above were ruled as R-01/R-02 (`release-1-progress.md`). Status split, typed payloads,
Idempotency-Key, professional/facility ids kept out of payloads, and the rotation script are built and tested.
The proxy item is documented (`backend/README.md`, "Public endpoints and the proxy") but no proxy exists yet:
it moves to "Deployment" below.
- **Split member status**: identity verification (pending/approved/rejected) separate from suspension, so
  un-suspending does not lose "was approved". One migration.
- **Typed payload schemas for audit `detail` and outbox `payload`** (allow-list of id/enum/count/timestamp
  fields per action/event type). The regex identifier guard stays as a backstop for free text only.
  Reason: a deny-list misses names and addresses and refuses some ordinary fields
  (`abha_linked`, `phone_verified`, `otp_expires_at` are refused today; HL7 14-digit timestamps too).
- **Idempotency-Key** on create endpoints (operator retries currently create duplicate members).
- **Proxy**: rate limits for public endpoints (sign-up, invite links), body-size limit, and keep `/ready`
  off the public proxy (it opens a database connection per call).
- **Professional/facility IDs** (HPR ~14 digits, HFR): store them as fields; never put them in audit or
  outbox payloads (the guard refuses 14-digit runs).
- **Key rotation conversion script** arrives with the first table that stores protected values
  (ABHA, phone) — it must convert rows whose `key_fingerprint` differs from the current key's.
- Bearer tokens (invite/result links) may sit in paths: logs already use route templates, keep it so.

## Obligations for plan 04 (orders, results, webhooks)
- **Per-order event sequence** in outbox payloads before the first webhook (the claim orders by time only;
  a retried event can overtake a later one).
- **Handlers must be idempotent on `event.id`** (delivery is at-least-once) and **fully async** (a blocking
  call defeats the timeout and SIGTERM handling). Read → call → write; the transaction stays open across
  the call, bounded by `HANDLER_IDLE_SECONDS`.
- **Worker concurrency / per-destination isolation**: one slow member endpoint currently delays all others.
- **Streaming responses** (report downloads) run after the request session closes: open their own session.
- **"Changes since cursor" feeds** must not rely on app-time `created_at` keyset pagination.
- Upload routes must raise the 1 MB body limit explicitly.
- Outbox DONE-row retention job.

## Deployment (whenever hosting is built)
- Reverse proxy with per-address rate limits and body limits on the public routes listed in
  `backend/README.md`; `/ready` off the public proxy (carried from plan 02).
- Retention jobs for otp_challenges, outgoing_messages, idempotency_keys, used invites (KNOWN-BUGS NB-004).
- Worker `stop_grace_period` ≥ `HANDLER_TIMEOUT_SECONDS` + 10 s.
- Database connections with TLS (`ssl=verify-full`) outside local; production data stored in India.
- Secrets via files/secret store, not plain environment; separate roles and passwords for test databases.
- Operator keys per person; API keys have no expiry yet (policy decision).

## Small gaps with no automated test (known)
- Migration `lock_timeout` 5 s and the migration advisory lock (manual review only).

## Obligations from plan 02 review round 1 (2026-11-24) for plans 03–04 and hosting
- **Plan 03:** the lab list uses `members.eligibility.lab_can_receive_clause()` (includes the re-verification
  marker) and shows "accredited" only when `nabl_verified_at` is set (operator-checked), never from `nabl_number`.
- **Plan 04:** Idempotency-Key MANDATORY on order creation (P-08 is optional only for plan 02's creates).
- **Plan 04:** webhooks re-check the RESOLVED IP at delivery (private/loopback/link-local/multicast refused);
  plan 02 refuses only IP-literal and `localhost` URLs outside local/test. Use the APPROVED `webhook_url`, never
  `pending_webhook_url`.
- **Plan 04:** "a doctor sees all orders in their name" uses `members.service.doctor_for_caller(db, caller)`.
- **Plan 04:** new write routes inherit the app-wide `global_write_guard` (admins/operator only for dashboard
  sessions); open a route to staff/doctors explicitly with `@write_roles(...)`.
- **Before any real messaging provider:** captured message bodies keep live tokens and OTPs (encrypted). Purge or
  redact bodies after delivery and before switching `MESSAGING_PROVIDER` from `capture`.
- **Before approving any real lab:** a stored, encrypted evidence document (P-03 metadata-only is for test labs).
- **Proxy:** OTP request flooding can exhaust one number's allowance (M-3); public sign-up can tie up the pool
  (one global lock) — both need per-address limits at the proxy.
- **Keys:** rotating `PII_HMAC_KEY` invalidates OTP codes in flight (5 minutes) — note in `app/security/rotation.py`.

### Added by plan 02 review round 2 (2026-11-25)
- **Plan 03:** the neutrality test must include `member_invites.nominated_by_member_id` (who nominated a lab must
  never affect its listing).
- **Plan 04:** what happens to orders SENT but not yet accepted when a lab is suspended or flagged for
  re-verification (finish, cancel, or re-route with the patient's choice) — decide in plan 04.
- **Plan 04:** `doctor_for_caller` returns a doctor only for a DOCTOR membership or an admin who linked themselves;
  never for CLINIC_STAFF.
- **Plan 04:** a route for doctors without a login (SMS to the doctor) is not built.
- **Later (messages):** status messages to members on approve / reject / suspend / re-verification, and a nudge to
  turn "accepting orders" on after approval (DEFER from round 2).
- **Later (rules):** whether a clinic's approval should rest on at least one approved doctor; the display name is set
  by whoever types it first at join (owner to confirm).
- **Keys:** email digests use `PII_HMAC_KEY`; the confirmed-email unique index must be rebuilt in the same rotation
  run (check `rotation.py` before the first real rotation). Migration 0017's downgrade is lossy (refused by the guard).

### Added by plan 02 review round 3 (2026-11-25, final)

#### Obligations for the web plan (dashboard and public pages)
- **Acting membership (P-06):** a person with more than one membership picks one; every request sends
  `X-Membership-Id` for it.
- **Pending memberships:** a screen to accept or decline each membership awaiting the person
  (`/auth/pending-memberships/{id}/accept|decline`); signing in never accepts.
- **Email:** the confirmation flow (`/auth/email/confirmation-request`, `/auth/email/confirm`); an unconfirmed email
  cannot sign in.
- **Session length (P-07):** sessions last a fixed 12 hours. Decide the idle timeout against the 30-minute
  critical-alert acknowledgement (a doctor must not be signed out mid-alert, nor a shared screen left open).
- **Operator decision screens:** send the `profile_version` they show; show `reverification_fields` and, for a held
  webhook/ABDM change, the approved value → the pending value side by side.
- **Lab location:** set by map pin or pincode lookup, never by typing coordinates.
- **Key-claim page** (`/claim-key/{token}`): shows the key once, with "store it now"; a used or expired link says so.
- **"Accredited"** shown only from `nabl_verified_at` (operator-checked), never from `nabl_number`.
- **Opening hours:** overnight hours (closes before opens) need a clear entry and display.
- **Status messages to members:** approve / reject / suspend / re-verification needed, and a nudge to switch
  "accepting orders" on after approval (deferred from round 2: no message is sent today).

#### Plan 03 (lab list)
- A lab with **no priced tests is incomplete and is not listed** (design §7.2).
- The neutrality test includes `member_invites.nominated_by_member_id` (who nominated a lab never affects its order).

#### Plan 04 (orders) — explicit
- Order creation opens itself to CLINIC_STAFF and DOCTOR with `@write_roles(...)` (the global guard otherwise allows
  only admins/operator for sessions) and checks **sendability at send time**, not at form load.
- **Idempotency-Key is mandatory** on order creation.
- **Doctor identity (R3-3):** an order "in the doctor's name" records the doctor id. "The doctor sees all orders in
  their name" and acknowledging a critical alert **as the doctor** must come from a DOCTOR membership, or from an
  admin self-link that passed the never-linked rule (`members.service.doctor_for_caller`). Re-linking a doctor that
  had a login: **amended 2026-11-25 (plan 02 follow-up)** — the clinic's own admin or key may send a DOCTOR staff
  invite only to the SAME phone as the record's previous login (`doctors.previous_user_id`, set at every unlink;
  checked when the invite is issued AND, under the doctor row lock, when it is accepted). Any other phone needs the
  operator's invite (`POST /admin/members/{id}/doctors/{doctor_id}/login-invites`); the previous login's phone is
  then told (fixed text, no link) and the re-link is audited (`doctor.login_relinked`, `same_person`). Records
  unlinked before migration 0021 have no previous login recorded and need the operator.
- Decide what a suspended clinic or app may still see (doctor list, existing orders).
- Decide what happens to orders SENT but not yet accepted when a lab is suspended or flagged for re-verification.

#### Before approving any real lab (owner decision)
- Clinical establishment registration differs by state: some states use other schemes, some none. Add a
  registration **type** and a "not required in my state" option (with the operator's evidence) before real labs.


### Added by plan 03 (2026-11-25, built, awaiting review)

#### Plan 04 (orders)
- **Neutrality test gains the order count:** when `orders` exists, add "many orders for some labs" to
  `tests/test_neutrality.py::test_neutrality_property_related_rows` (today audit/outbox volume stands in for it).
- **Snapshot the price** on the order (lab, test codes, price_paise each) when it is SENT; prices change daily and
  there is no price history table (ruling P-3).
- **At send time** re-check `lab_can_receive` (with `priced_test_count`) AND that the lab still offers every ordered
  test (an offer can be withdrawn between the list and the send).
- The patient's link page (ASK_PATIENT) lists labs through the same `app/catalogue/lab_list.run` — no second query.
- [SUPERSEDED by coordinator ruling round 2: only mode ② tells the patient "Dr X suggests <lab>"; mode ③ shows no
  marks] The patient must see when a lab is "the doctor's suggestion" (`doctor_shortlisted` / pre-selection), design §5.
- Ordering a RETIRED test is refused (422 `TEST_RETIRED`), like the list.

#### Web plan
- Lab screens: price list (paise in the API, rupees on screen), bulk upload, withdraw; the "no priced test → cannot
  receive" state shown on the lab's dashboard (`NO_PRICED_TESTS`).
- Doctor screens: shortlist add/remove; the list shows the mark but never reorders.
- The list shows distance (km, one decimal), total and per-test prices, "accredited" only from `accredited`.

#### Before real patients (owner)
- Load the FULL India Post directory (`load-pincodes --csv`): the seed covers 19 pincodes only. Re-check centroids that
  look wrong (560002's offices sit ~6 km from where a local would expect; the directory is the authority).
- Road distance vs straight-line distance (ruling D-1) — decide after real patient feedback.
- Review the 6 entries without a LOINC code with ABDM's profile guidance: 3 panels (THYROID, KFT, ELECTROLYTES —
  send components only?) and 3 single tests (WIDAL, STOOL_RE, PERIPHERAL_SMEAR).

### Added by plan 03 review round 1 (2026-11-25)
- **Plan 04 (coordinator ruling, round 2):** in mode ② the patient is told plainly "Dr X suggests <lab>"; in mode ③
  (ASK_PATIENT) the patient's list shows NO doctor marks (`doctor_id` is never passed for the patient page).
- **Plan 04:** order creation refuses a panel together with one of its own components (422 `COMPONENT_IN_PANEL`) and
  two panels that share a test (422 `PANELS_OVERLAP`), as the list does, and builds its lab list through
  `app.catalogue.lab_list.build_query` + `run` (one code path; it also inherits the control-character check).
- **Plan 04 / web:** name search (`name=`) is WITHIN the radius: the screen must say so, or widen the radius when a
  name is given. Show "location approximate" when `location_approximate` is true.
- **Operator checklist (before approving real labs):** refuse legal names that borrow another lab's brand (name
  search makes look-alike names an easy way to be picked by mistake).
- **Plan 07:** the lab plan and usage-ledger rows must be added to
  `tests/test_neutrality.py::test_neutrality_property_related_rows` (and any new `members` or `lab_test_offers` column
  must be classified — the guards fail until it is).
- **Release 1b (lab-to-lab referral):** reopens ruling L-1 (labs may not query the list) — a referring lab needs a list.
- **Owner note:** an approved PHR app can harvest every lab's prices by grid queries. Allowed under §5 (prices are
  public to orderers); a per-key rate limit is a hosting-phase proxy item.
- **Before real patients:** load the full directory with `load-pincodes --csv FILE` (adds/updates only); use
  `--replace-all` (with `--dry-run` first) only to withdraw pincodes India Post has removed.

### Added by plan 03 review round 3 (2026-11-25, final)
- **Plan 04 uploads:** upload routes validate their own content — PDF magic bytes (`%PDF-`), content type, and a size
  limit raised explicitly per route (the app-wide 1 MB stays). The app-wide NUL check does NOT inspect binary or
  multipart bodies (a PDF legitimately contains NUL bytes); multipart TEXT fields that reach SQL must be checked by the
  route (or rely on the SQLSTATE 22021 → 422 backstop).
- **Lock order** (DONT-DO #20, round 3): any new code that locks a doctor row locks the clinic's member row FIRST.


### Added by plan 04A (2026-11-25; DONE 2026-11-26 after 3 review rounds)
Plan 04A met these plan-04 items: per-order event sequence; idempotent async delivery with per-destination isolation;
resolved-IP SSRF check at delivery (approved URL only); Idempotency-Key mandatory on order creation; sendability at
creation and at send; `@write_roles` for DOCTOR/CLINIC_STAFF; R3-3 doctor identity; member → doctor → order lock order;
price snapshot + re-check at send; COMPONENT_IN_PANEL / PANELS_OVERLAP / TEST_RETIRED at creation; the patient page
through `build_query` + `run` without doctor marks; "Dr X suggests <lab>" in mode ② only; order-count neutrality;
SENT-not-accepted orders of SUSPENDED labs (ruling O-8 as amended in round 1: re-verification only blocks new sends); suspended clinic/app (ruling O-3); live
tokens/OTPs redacted from captured bodies (ruling M-2). Ledger: `.superpowers/sdd/2026-11-25-plan-04a-orders/progress.md`.

#### Plan 04B (results) inherits
- Drive REPORT_READY / COMPLETED only through `app.orders.service.transition` (events, sequence, webhooks, the trigger).
  SAMPLE_COLLECTED → REPORT_READY is allowed (no IN_TESTING needed); REPORT_READY → COMPLETED.
- Webhook payload types are an allow-list (`app/payloads.py` "webhook.order"): add result event types there, ids only.
- Critical-alert acknowledgement as the doctor: `members.service.doctor_for_caller` (R3-3); a de-authorised app gets no
  result webhooks (`webhooks.service.may_receive`).
- Patient result links: reuse `app/orders/patients.py` (link hash, OTP to the order's phone, `patient_sessions`); add a
  link purpose rather than a second mechanism. The ABHA "add to my record" agreement is asked per order there (R-03).
- Uploads raise the body limit per route and validate PDF magic bytes; streaming downloads open their own session.
- Usage events for plan 07: `order_events` (COMPLETED rows) and `order_sends` exist; no ledger is written yet.
- A lab sees an order only while it is at that lab (ruling O-9) — results must stay with the send that produced them.

#### Plan 05 (family orders) inherits
- `orders.sender_kind = 'APP'` with `clinic_member_id` and `doctor_id` both NULL is already allowed by the schema; the
  service refuses it today (`FAMILY_ORDERS_NOT_YET`). The order's phone is per order (the account holder's).
- Choice in the app = a new evidence kind; add it to `states.ALLOWED_CHOICES` AND the database CHECK in one migration.
- `app_still_authorised_clause` lets clinic-less orders depend on the app alone.
- (Round 3) `fk_orders_patient_owner` uses the default MATCH SIMPLE: with `clinic_member_id` NULL it is not checked,
  so a clinic-less (family) order could point at a CLINIC's patient record. Before enabling family orders, constrain
  it (MATCH FULL with a NOT NULL sentinel, or a CHECK/trigger that a clinic-less order's patient has
  `clinic_member_id IS NULL` and `owner_member_id = sender_member_id`).

#### Web plan inherits
- Patient pages: `/o#<token>` — read the token from the URL FRAGMENT (never sent to a server; round 1) and POST it to
  `/api/v1/patient-links/peek|otp|verify` in the body → `X-Patient-Token`; show the order's `notice` when present; show "Dr X suggests <lab>" for a suggestion; the lab
  list says name search is within the radius (`name_search_within_radius`); show the order code as `ABCD-EFGH`.
- Clinic: `attention` banner (AWAITING_PATIENT_TOO_LONG, NOT_ACCEPTED_IN_TIME, LAB_DECLINED, LAB_UNAVAILABLE,
  LAB_RELEASED, RECOLLECTION_NEEDED, ACCEPTED_NO_PROGRESS, LAB_DID_NOT_RESPOND) — and (review round 1, T-1) the same
  attention also reaches the clinic by SMS/email, not only the screen; the
  timeline (`events`), each send's evidence and price snapshot; staff must pick the doctor.
- Lab: incoming list, accept/decline (reason + note), sample/testing, the code-at-the-counter flow (one 401 for every
  failure: tell staff to check both codes with the patient).

- Lab: release (reason) and recollection-needed (reason) buttons; the full phone appears once accepted; fasting /
  pregnancy / LMP shown with the tests.
- Operator: an AUDITED support view of an order (ids, statuses, timeline only — no patient details) before real use
  (review round 1, O-12); pending profile changes (`pending_changes`, `pending_webhook_url`) in the member view.

- Operator: a REVIEW QUEUE screen over `GET /admin/members?needs_review=true` (round 2): every member with a
  re-verification marker or a held webhook / ABDM / HFR / NABL / address-line-2 change, old → new, approve (and, once
  NB-007 is fixed, refuse).
- Clinic: the "doctors see all the clinic's orders" switch (`PUT /members/me/order-visibility`, admin only); a
  "resend the patient's link" button (`POST /orders/{id}/resend-link`, 429 after 5 a day); the TIMER_FAILED flag says
  "our system could not process this order's reminders — support has been told".
- Lab: release/recollection reasons and notes, the recollection count (limit 3), the "limit reached" answer.

#### Plan 04B (results) inherits — added by review round 2
- An order sitting at SAMPLE_COLLECTED / IN_TESTING with no report for N days (config) needs the same treatment as
  the accepted-no-progress alert: clinic flag + patient message, never a cancel.
- The result link reuses `service.resend_link` / `issue_link` (one mechanism, one daily limit).
- A lab that had not accepted loses a cancelled order (round 2); results only ever attach to the send that accepted.
- (Round 3) Corrected reports (design §4.2b): a new version of a result, the earlier one kept and marked superseded,
  the doctor and the patient told.
- (Round 3) Critical-alert escalation: a 30-minute timer (config) reusing the sweep pattern — one order per
  transaction, SKIP LOCKED, re-check under the lock, retry on a backoff, TIMER_FAILED flag. Under the doctor-visibility
  default it reaches the ORDERING doctor and the clinic's admins (a doctor who merely can SEE all orders is not paged).
- (Round 3) Whether a lab may ask for a new sample after a PARTIAL report (some tests REPORT_READY) is a 04B decision;
  today recollection is allowed only from SAMPLE_COLLECTED / IN_TESTING (counted per lab, limit 3).
- (Round 3) Result links: widen `service.resend_link` with a link PURPOSE (choose a lab / see results), not a second
  mechanism; the per-order and per-phone daily caps (`ORDER_LINKS_PER_ORDER_PER_DAY`,
  `PATIENT_LINKS_PER_PHONE_PER_DAY`) stay shared across purposes.

#### Plan 07 inherits (review round 2/3)
- A replay for webhook deliveries that FAILED permanently (4xx refusals after 3 attempts, ruling R2-H; or the 15-attempt
  budget): the member re-queues them from its delivery log, audited.

#### Plan 05 / plan 07 inherit (review round 1)
- Plan 05: patient messages must not say "Your doctor" for a family order (no doctor): `templates.doctor_name` falls
  back to "Your doctor" today — give family orders their own wording.
- Plan 07: API_ORDER_RECEIVED is derivable from `orders.door` (kept for that); `webhook_deliveries` retention (NB-004)
  must not delete rows that are billing evidence — bill from `order_events`/`order_sends`, or keep what billing needs.

#### Before real use
- A real SMS/WhatsApp provider: redaction after delivery is already in `messaging.service.deliver`; DLT templates for
  the fixed texts in `app/messaging/templates.py`.
- Proxy rate limits for `/patient-links/*` (README). Retention jobs now include patient links/sessions, code attempts and
  webhook deliveries (NB-004). Webhook secret rotation without overlap (NB-013).


### Added by plan 04B (2026-11-26, built, awaiting review)
Plan 04B met these 04B items: REPORT_READY / COMPLETED only through `transition`; result webhook types in the
allow-list (ids, version, flags, counts); `may_receive` for result webhooks; seq ordering; R3-3 acknowledgement; the
30-minute escalation through the timer sweep (SKIP LOCKED, re-check under the lock, poison + hourly retry,
TIMER_FAILED); escalation reaches the ordering doctor + clinic admins only; RESULT link purpose with shared caps;
ABHA agreement per order (R-03, nothing pushed); stall alert for samples without a report; corrected reports;
recollection after a partial report (ruling R4B-7); upload body limit raised on one route, PDF validated, binary body
not NUL-checked; streamed downloads hold no request session; result secret-bearing texts redacted (M-2); usage
derivable (ORDER_COMPLETED once). Ledger: `.superpowers/sdd/2026-11-26-plan-04b-results/progress.md`.

#### Plan 05 (family orders) inherits
- `results.critical.notify_family` sends the lab's plain "contact a doctor today" text with the lab's phone to the
  order's phone and raises NO alert row (no clinic to escalate to). Check the wording with the family app and the
  lawyer (minors: the account holder's phone).
- The ABHA agreement channel `FAMILY_APP` exists in the enum; recording it for the app's user (with the app's own
  consent wording) is plan 05's.
- Result webhooks already go to the sender; a family app receives `order.report_added` / `order.critical_result` like
  an EHR.
- `RESULT_READY` texts say "Your lab results from <lab>" — fine for a family member; no "Your doctor" wording is used.

#### Plan 06 (ABDM) inherits
- **Corrected in round 1 (security I-1 / spec I-3): the LATEST answer wins.** `abha_agreements` is append-only and
  holds NO publish state; the order's decision is its latest row (`results.abha.latest`). `abha.publish_requested`
  events (one per current report, again for each new report and correction) are DONE no-ops while `ABDM_ENABLED` is
  false, and no-ops whenever the latest answer is not AGREED. Plan 06 must (a) publish a report **only if the latest
  decision is AGREED at the moment of sending** (`results.abha.publishable`, re-checked inside the send transaction
  with the order locked — never from a stored status; round 2: the latest answer is the row with the highest `seq`,
  written under the order lock) **and only while the report is still current** (not superseded, not withdrawn —
  `results.abha.report_still_current`), and when switched on re-queue the current reports of orders whose latest answer
  is AGREED; also decide what a "no" after publication tells the patient (spec r2 m-4), (b) publish a correction as the
  replacement of the original (design §4.2b), (c) record REPORT_PUBLISHED_TO_ABHA as its own event/row for plan 07,
  (d) refuse a lab whose HFR id is only pending (`results.abha.why_not` reads the APPROVED `hfr_id`).
- The ABHA number on an order is unverified until plan 06 (`abha_verified` false); publishing needs verification.
- Values are FHIR-shaped (`result_values`: LOINC — catalogue or lab-given —, decimal + comparator / text, unit,
  reference range, interpretation code); the DiagnosticReport bundle renderer is plan 06's. Catalogue entries without a
  LOINC code (KFT, THYROID, ELECTROLYTES, WIDAL, STOOL_RE, PERIPHERAL_SMEAR) yield values with `loinc_code` NULL unless
  the lab sends one.

#### Plan 07 (money) inherits
- ORDER_COMPLETED = `app.results.service.completed_orders(lab_id, since, until)` — round 2: the FIRST STATUS_CHANGED →
  COMPLETED event per order (a withdrawal can reopen a completed order and a later report completes it again; still
  counted once). Corrections never count. Bill from `order_events`.
- **Round 2, ruling D-8 (lawyer review pending):** a completion with tests NOT PERFORMED is billable only if at least
  one test was reported; `CLOSED_NOT_PERFORMED` (nothing could be done, D-5) is never billable.
- **Round 2, ruling D-3:** a report withdrawn AFTER the order completed (entered in error) leaves the first completion
  counted; plan 07 decides whether that is credited back (and what if every report of a completed order is withdrawn
  and the order is never completed again).
- **Round 3, ruling E-9 (supersedes the D-3 open question above):** an order is billable ONCE, to the lab whose
  reports were current at its FIRST completion (the first STATUS_CHANGED → COMPLETED event, by time then seq). Not
  billable: orders that END cancelled, expired or `CLOSED_NOT_PERFORMED` (including completed → every report withdrawn
  → closed), and the second lab when the first lab's completion was withdrawn and the order moved. `completed_orders`
  applies this; bill from it, and re-run it at invoice time (the final state can change after the first completion).
- **Critical alerts and the patient's ABHA agreement must never depend on a lab's plan** (design §9.2): nothing on
  those paths reads a plan today; keep it so, and add the plan table to the neutrality related-rows test.
- Retention (NB-004) must keep `report_files` rows and their objects under the legal hold of design §14.6; never
  delete an object whose row exists.

#### Web plan inherits
- Lab: upload the PDF (raw body) then attach it with the tests it covers (+ values, the "critical" tick); show tests
  reported / pending; corrections need a reason (enum + note); the critical alert box: "not yet acknowledged — phone
  the clinic" with raised / escalated times; `overdue`.
- Doctor/clinic: results with every version (superseded ones with the reason), values with the lab's flags and
  reference ranges; a CRITICAL banner (`critical_unacknowledged`, `?critical=true`) with an "Acknowledge" button (the
  ordering doctor or an admin); the dashboard link in the texts is `<web>/orders/<id>`; session idle time must not sign
  a doctor out mid-alert (carry-forward P-07).
- Patient: the RESULT link page (`/o#<token>`, same OTP door): results, download (the link lasts 5 minutes — fetch it
  when the button is pressed), and the ABHA question with the honest messages (`can_add`, `reason`, `message`).
- Downloads: `url` is relative to the API base; open it directly (no headers needed).
- **Added by plan 04B round 1:**
  - **O-5: the patient asks for a fresh link themselves — BLOCKS REAL PATIENTS (ruling D-9).** A result link that
    expired or was replaced (every new report replaces it) can today only be resent by the clinic. Build a
    self-service "send me a new link" on the `/o` page, by phone + OTP, under the per-phone cap, before go-live.
  - **O-7: a "new / reviewed" marker for doctors** on each result (who reviewed, when). Not built.
  - **Correction notices for dashboard-only doctors** (no login phone): today only the flag REPORT_CORRECTED and the
    webhook tell them; the dashboard must show the notice prominently. Not built.
  - Patient view (`PatientResultsOut`): current reports only, a "corrected on <date>: <reason>" line
    (`correction`), `critical_notice` (plain text) and `tests_not_performed`; never superseded files or alert times.
  - Lab: "mark not performed" per pending test (reason list + note, identifier-guarded) — `POST
    /lab/orders/{id}/tests/{code}/not-performed`; the alert box shows `escalation_reached_nobody` → "phone the clinic".
  - Doctor/clinic: `tests_not_performed` with reasons; flag TEST_NOT_PERFORMED; a cumulative final report may repeat
    identical values (`repeated_tests`), a differing one gets 409 VALUE_DIFFERS naming the test.
  - ABHA question shows `abha_mask`, so a wrong number given by the clinic is noticed.
  - PDF answers carry `Content-Security-Policy: sandbox` and `Referrer-Policy: no-referrer`: open in a new tab or
    download; never embed in an iframe of the app.
- **Added by plan 04B round 2:**
  - Lab: "withdraw — entered in error" per current report (reason list + note; `POST …/reports/{id}/withdraw`);
    "not performed" for every pending test even with nothing reported (the order may end CLOSED_NOT_PERFORMED);
    reporting a test it marked not performed clears the mark; "sample collected" in REPORT_READY after a new-sample
    request; the alert box's `escalation_reached_nobody` clears on acknowledgement.
  - Doctor/clinic: reports have status CURRENT / SUPERSEDED / WITHDRAWN (with reason and note); `repeated_tests` and
    `corrected_later` marks on cumulative reports; the flag order of ruling D-7 (critical → corrected/withdrawn → timers
    failing → overdue → new sample/not performed) — opening the results answers "corrected", "withdrawn" and
    "not performed"; show the reason a flag is there.
  - Patient: the critical notice is conditional (D-2) and always ends "If you feel unwell, seek care now."; withdrawn
    reports never shown; `corrected_later` marks; CLOSED_NOT_PERFORMED explained plainly.
  - Operator: `GET /api/v1/admin/critical-alerts` (order ids, UNREACHED/FAILING, since) — the review list for
    critical results nobody acknowledged and nobody could be reached for; show it prominently.
- **Added by plan 04B round 3 (final):**
  - Lab form and lab documentation: **"comments and notes reach the doctor and the clinic, never the patient"** (E-1);
    a withdrawal names the reason code; WRONG_PATIENT / WRONG_ORDER withdraws the whole correction chain, WRONG_FILE /
    DUPLICATE on a correction restores the previous version (E-3); a withdrawal refused with 409
    REPEATED_BY_CURRENT_REPORT names the cumulative report to correct or withdraw first (E-4); 429 TOO_MANY_CHANGES
    after 5 corrections + withdrawals per order per day (E-5); "in testing" is offered only after "sample collected".
  - Doctor/clinic: a WITHDRAWN report is a marker (version, tests, date, reason code; `file_id`, `size_bytes`, values,
    notes and comment are null/empty) (E-2); `corrected_later[].change` is CORRECTED or WITHDRAWN (E-4); the new flag
    LATE_RESULT (E-6); a critical alert of a withdrawn report has `closed_reason = "WITHDRAWN"`.
  - **Flags clear only when a PERSON reviews (E-7):** the dashboard read does it; EHRs call `POST
    /api/v1/orders/{id}/results/mark-reviewed` with `X-Actor-Id` naming the person (422 ACTOR_REQUIRED without it).
    Automatic reads never clear flags. Document this for EHR vendors.
  - Patient: `correction` is `{corrected_on, reason, text}` with a fixed sentence per reason; no `comment`, no note,
    no value comments (E-1). The ABHA question reads "Add the results of this order to your ABHA record?". The RESULT
    link also opens an order whose reports were all withdrawn (shows "no results yet") or that closed with nothing
    performed.
  - Texts: the merged follow-up RESULT_UPDATED (no new link) within 10 minutes (E-5).
- **Added by the verification after round 3:**
  - Lab form and API docs: **a written value (40 characters) and a written range (60) are SHOWN TO THE PATIENT —
    never a name** (F-3, NB-019).
  - Lab: its own reports by id — `GET /api/v1/lab/reports/{id}` and `POST /api/v1/lab/reports/{id}/download-link` —
    also after the order moved to another lab (F-4); another lab's withdrawn reports appear as markers only and
    cannot be downloaded (B-1). Lab software must keep the report ids it receives.
  - A withdrawal text is always sent at once (F-2); a wrong-patient / wrong-order withdrawal is never refused by the
    daily cap (F-1); a version restored by a wrong-file withdrawal can be corrected again (B-2).
- **Hosting (round 2, security N-3):** turn on bucket VERSIONING or OBJECT LOCK for the reports bucket — the service
  user's PUT is create-only only in our client; the storage must stop overwrite and deletion itself (KNOWN-BUGS NB-015).
  **Round 3 (security M-4):** with versioning on, the retention job must delete EVERY stored version (and delete
  markers) of an object it removes, by version id, as the operator role (NB-004); and the bucket gets a lifecycle
  rule that expires non-current versions after the legal-hold period.
- **Before go-live (round 3, E-5):** a daily ceiling of texts per phone number across orders — owner decision (NB-017).

#### Before real use
- The proxy must not log `/api/v1/files/*` paths and must raise its body limit to 25 MiB for the upload path only.
- MinIO in production: TLS, a KMS-backed or at least separately backed-up storage, versioning or object lock against
  deletion, and the bucket in India (design §10). The service keeps using a restricted user.
- A malware scan of uploaded PDFs is not done (the network only stores and serves them; viewers open them). Decide
  before real labs.


### Added by plan 05 (2026-11-27, family orders — built, awaiting review)
Plan 05 met every "plan 05" item above: clinic-less APP orders enabled (`FAMILY_ORDERS_NOT_YET` removed); the order's
phone is per order; choice in the app = `APP_RECORDED_PATIENT_CHOICE` in `ALLOWED_CHOICES` AND `ck_order_sends_choice`
(migration 0043); `app_still_authorised_clause` lets family orders depend on the app alone (tested); the MATCH SIMPLE
gap is closed (`patient_scope` in `fk_orders_patient_owner`); no "your doctor"/"your clinic" in any family text or page
(`templates.Orderer`, a test over every patient template); `notify_family` wording + seek-care line (R4B-15, P5-13);
ABHA channel `FAMILY_APP` with the key and the person; result webhooks to the family app; m-N8 proven end to end;
NB-017 per-phone ceilings. Owner note: `docs/superpowers/specs/2026-11-27-amendments-family.md` (PROPOSED, OD-1..OD-5).
Ledger: `.superpowers/sdd/2026-11-27-plan-05-family-orders/progress.md`.

#### Web plan inherits
- Patient page: show `ordered_through` ("ordered through <app>") instead of a doctor, and the family paused notice.
- Lab dashboard: on an order with `no_doctor`, "No doctor on this order — phone the patient" with the full phone once
  accepted, the critical box's `no_doctor` flag and a **"Patient contacted"** button
  (`POST /api/v1/lab/orders/{id}/critical-alerts/patient-contacted`); `ordered_through` and `patient_is_minor`.
- Operator: the critical-alerts list (`GET /api/v1/admin/critical-alerts`) now includes NO_DOCTOR alerts (UNREACHED);
  `phone-text-status` (held texts per phone digest) belongs on the operator dashboard.
- Family-app developer docs (for any PHR app): the family block, `X-Actor-Id` on every write, the three family modes,
  `/lab-choice`, `/patient-results`, `/abha`, `critical-alerts/acknowledge`, the 422/409/429 codes.

#### Plan 06 (ABDM) inherits
- A family order's ABHA number stays unverified; the app's "yes" for an ADULT relative is the account holder's word —
  the OTP to the ABHA's own mobile must be the gate before anything is published (P5-16).
- Family and clinic records of one person join ONLY through a verified ABHA (never phone or name).

#### Plan 07 (money) inherits
- Family orders are billed exactly like doctor orders (`completed_orders`, E-9; P5-17); no fee may depend on the
  sender's kind. If billing reads more tables, add them (and `phone_text_holds`) to the neutrality related-rows test.

#### Hosting / before real use
- A per-KEY rate limit for PHR apps at the proxy: the per-phone ceiling does not stop an app spraying orders to many
  phones (P5-4 limits).
- Retention of `phone_text_holds` (NB-004).
- DLT registration of the new fixed texts (family wording, the lab's "phone the patient", the reminder, the morning
  summary).
- Secret settings as `SecretStr` (NB-021, DONT-DO #59); the name identifier check for lab/clinic names in texts (#60).
- No real family order before the lawyer confirms the test list (OD-1) and the consent wording (OD-2); OD-5 checklist
  before any third-party PHR app.

#### Plan 05 final review — deferred minors (for the next review round or a later plan)
- The morning summary text says "your clinic or the app you ordered through" and "yesterday" (it may cover several days);
  add PHONE_DAILY_SUMMARY to the family wording check. One undecryptable hold row fails every summary sweep (one
  transaction, no LIMIT): one transaction per phone. No trigger on phone_text_holds' granted columns (DONT-DO #53).
- Index `orders(phone_digest, created_at)` for the order ceiling's count.
- Birthday-boundary test: factor `india_date_at(moment)` and test 19:00 UTC → the next India date.
- A FAILED lab reminder (no-doctor critical) counts as the one reminder; count only QUEUED.
- Lab-facing ORDER_CLOSED / TOO_MANY_CHANGES messages say "the clinic" on family orders.
- `ck_abha_agreements_evidence`: a PATIENT_LINK row may still carry `api_key_id` alone — tighten to "only its own".

### Added by plan 05 review round 1 (2026-11-27; rulings G-1..G-12 — plan 05 DONE 2026-11-28)
The deferred minors above are all fixed (summary wording + family wording check, one bad hold row skipped, the
`phone_text_holds` trigger, the ceiling index, the hour-proof birthday test, the lab-facing wording) except
`ck_abha_agreements_evidence` (an `ORDER_PHONE_LINK` row may still carry `api_key_id` alone — tighten later). "A FAILED
lab reminder counts as the one reminder" was wrong (data M-5: a FAILED reminder IS retried hourly); the real gap is a
QUEUED text never delivered (NB-023). Owner note §13/§14.

#### Web plan inherits (round 1)
- Operator: "Patient contacted" for a NO_DOCTOR alert (`POST /api/v1/admin/critical-alerts/{order_id}/patient-contacted`
  with a reason code; G-6) and `cancelled-order-status` (orders cancelled before any lab acted, per sender and phone
  digest; G-1) belong on the operator dashboard; the list's `since` is the alert's raise time.
- Family-app developer docs: `PHONE_HOLDER_DECIDED` (409, ABHA answer or lab choice on an adult relative's order after
  the holder of the order's phone acted through the link), `TOO_MANY_LAB_CHANGES` (3 app moves per order),
  `TEST_ONLY_FOR_SELF`, `RELATIONSHIP_NOT_POSSIBLE`, the consent-time window (30 days, not before birth), `X-Actor-Id`
  on cancel and resend too, the acknowledgement's `recorded_as: SEEN_IN_APP`, `short_ref` on orders (show it: the
  critical text names it), webhook `order.reminder_held`, the per-(app, phone) order limit.
- Patient page: `short_ref`; the consent basis in plain words (owner note §12 (a)).

#### Plan 06 (ABDM) inherits (round 1)
- `ORDER_PHONE_LINK` means "the holder of the order's phone answered" — never treat it as the patient's own consent. Only
  the OTP to the ABHA's own mobile can show that the patient decided (G-3, security Q2).

#### Hosting / before real use (round 1)
- Proxy rate limits per app key AND an alert on many cancelled orders per (sender, phone) (NB-022): per-sender ceilings
  still let each abusive app text a stranger up to the limit.
- The owner/lawyer question Q-R1 (an adult relative's order on the relative's own phone) before real family orders.
- A new secret setting must be added to `config.SECRET_SETTINGS` (masked repr; the test checks the named ones).

### Added by plan 05 review round 2 (2026-11-28; rulings H-1..H-9 — plan 05 DONE 2026-11-28)
- **Proxy (go-live):** a per-key rate limit for EVERY key kind — family apps, clinics and EHRs — plus an operator alert on
  many orders or cancellations per (sender, phone). Measured today: one family app's own actions stop at 20 texts a day
  to one phone (H-4); a clinic or EHR key has no per-phone limit (25 orders = 25 texts). NB-022, owner question Q-R9.
- **Key rotation (security M-1, NB-025):** the procedure gains a step — the OWNER registers the new keys' fingerprints
  (`python -m app.cli register-key-fingerprints`, `MIGRATION_DATABASE_URL`) before `rotate-pii-keys`; the deployment
  runbook (when written) must say so. Rows stamped unreadable are skipped and reported.
- **Web plan:** the morning summary no longer points at a link (H-8): the patient's own "send me a new link" (O-5) is
  what makes a held text recoverable without the app or the clinic. The operator dashboard should show the critical
  alert's `kind` and the H-9 reason list; an operator correction of a family member's relationship (Q-R6) needs a route,
  a reason list and an audit row if the owner says yes.
- **Any new budget or ceiling:** key it on the accountable party (DONT-DO #68 — per clinic behind an EHR), guard every
  column it counts with an UPDATE trigger and exact grants (#53), and measure its worst case with a test before telling
  the owner (#71).
- **Any new family rule gated on a caller's claim:** freeze the claim on the subject at first use (#69, H-2).
- **Bind ciphertext to its row (automated security review S-2, NB-025):** use the row identity (table + id) as AEAD
  associated data for every protected value (phones, destinations, bodies), so a ciphertext copied to another row
  cannot decrypt. Until then a compromised service role can redirect one held text or sent text that is still on the
  OLD key during a rotation window (0050 freezes rows on the current key). Needs a key-format version and a re-encrypt
  pass (the rotation command can do it).

### Added by plan 05 review round 3 (2026-11-28; rulings J-1..J-10 — round-3 fixes done, awaiting the coordinator's final check)
- **Operator cancel (J-5, owner question Q-R10):** no operator route cancels an order today. If the owner says yes: an
  audited `POST /admin/orders/{id}/cancel` with a reason list (e.g. an app's written request when the phone holder chose
  the lab, H-3), the order's normal "cancelled" text and webhooks, and the operator never reading patient data.
- **One timer worker per deployment (J-8):** the summary sweep takes `pg_try_advisory_xact_lock(0x50485355)` and is
  safe with several workers; the other timers have no leader lock — the hosting checklist must say "one timer worker"
  until one exists.
- **Owner runbook (J-8):** `python -m app.cli clear-unreadable-holds (--id … | --key-fingerprint FP) --actor A` with
  `MIGRATION_DATABASE_URL`, after fixing a missing key (`phone-text-status` shows `key_not_available` first); audited.
- **Any "stop" action (cancel, consent withdrawal, unsubscribe):** never refuse it for volume — drop its notification
  instead, recorded (DONT-DO #75, J-1).
- **Any new trigger or SQL function that reads a table:** `SET search_path = pg_catalog, public, pg_temp` and
  schema-qualified names (DONT-DO #76).
- **Any message that replaces others (summaries, merged texts):** list the facts and instructions of what it replaces,
  and test each instruction by following it through the API in each state (DONT-DO #70, J-3).
- **DLT template registration / SMS cost:** the family critical text is ≤ 3 GSM-7 segments only with a Latin-script lab
  name and a web address of about 40 characters; a Hindi lab name makes it UCS-2, 5–7 segments (measured, NB-026).
- **Web plan:** the holder's link to a CANCELLED order answers 410 `ORDER_CANCELLED` (J-1) — the page must show "this
  order was cancelled", not "link not valid"; the adult-relative wording (J-4) also on the web pages.

### Added by plan 07 (2026-11-28, money — plan 07 DONE 2026-11-29 after three review rounds)
Owner note (PROPOSED): `docs/superpowers/specs/2026-11-28-amendments-money.md` (OD7-1..OD7-11, Q-L1..Q-L6, Q-A1..Q-A12,
round-1 owner questions Q-1..Q-4 and Q-W1).

#### Plan 06 (ABDM) inherits
- **Record each publication with `app.results.abha.record_publication(db, lab_id=…, order_id=…, root_report_id=<the ROOT
  report of the correction chain>, published_at=…)`** in the publish transaction — plan 06's OWN fact (table
  `abha_publications`, once per chain, so a corrected report published as a replacement never counts again). **Never
  import `app.billing` from the publish path** (`app/results`, any `app/abdm/` module): the static test refuses it, and
  a billing fault or lock must never delay a consented ABHA push. The billing sweep turns the fact into
  REPORT_PUBLISHED_TO_ABHA later (review round 1, K-6). **Lock order:** the order row first, then this insert; never take
  the billing lock in the publish transaction (the old hook deadlocked with the sweep — K-9, DONT-DO #84). Extend the
  import scan's directory list when plan 06 adds a module.
- DHIS (Corrigendum 7, 9 Apr 2026) counts only KYC-verified ABHA addresses: record the ABHA's KYC status when known, so
  `app/billing/dhis.py` can filter on it; until then the report counts every publication. The network is paid nothing
  without a valid WASA security audit and full ABDM v3 compliance (M1–M3) — plan 06 and hosting obligations.

#### Web plan inherits
- The lab's billing page (`/api/v1/lab/billing/*`: summary, usage by month, statements, payments, GSTIN) and the
  operator's billing pages (plans, price lists, issue statements, payments and reversals, waivers, dues by stage, DHIS).
- Feature gating by plan (OD7-4) — only convenience features, never status, results, critical alerts or patient access.
- A printable PDF tax invoice and credit note (the statements are JSON documents today), with what CGST Rules 46/47/53
  still need (accountant Q-A12): the supplier's signature or digital signature, issue within 30 days of the service,
  and the credit note's own copy of the original invoice's particulars. The JSON already carries the numeric state code
  and "reverse charge: no".
- An audited operator route to replay a webhook delivery after its 3 member replays (spec M-6, NB-028).

#### Hosting / before real money
- Retention (NB-004) must NEVER delete billing records (statements, credit notes, payments, the usage ledger, reminders;
  CGST Act s.36, Q-A8) nor the `order_events`/`order_sends` rows the ledger reconciles against.
- Before any real price: the lawyer's answers (Q-L1..Q-L4) and the accountant's (Q-A1..Q-A8); `NETWORK_LEGAL_NAME`,
  `NETWORK_STATE`, `NETWORK_ADDRESS` (and `NETWORK_GSTIN` if registered) set; then `load-price-list`.
- DLT registration of the three billing texts (BILLING_STATEMENT_ISSUED, BILLING_OVERDUE, BILLING_PAST_GRACE).
- One worker per deployment runs the billing loop (it is safe with several: the billing lock serialises it).

#### Added by plan 07 review round 2 (2026-11-28; rulings L-1..L-8)
- **Plan 06:** the database now refuses an `abha_publications` row unless the order's LATEST ABHA answer is AGREED, its root
  report was never withdrawn and the order has a current report (security M-3). Call `record_publication` only after
  `publishable` passed under the order lock (as planned); a refusal there is a bug in the publish path, not a billing one.
  For DHIS: record whether the ABHA was KYC-verified (still open); the v3-compliance fact is now a month (round 3, below).
- **Web plan:** the lab's billing page shows `prices_before_gst`/`gst_rate_bp`, the next price list (`next_price_list_from`,
  `next_plan_monthly_paise`) and `credit_explanation`; credit notes carry `round_off_paise` (a round-off line); the
  operator's screens need the TDS "certificate awaited" action (`POST /admin/billing/labs/{id}/tds-awaited`) and must show
  409 ALREADY_SUSPENDED (a safety suspension is never replaced by NON_PAYMENT).
- **Hosting:** a separate database login for issuing statements (NB-029: the service login can still run the whole issue
  sequence for a ₹0 next-month statement); set `NETWORK_SUPPORT_PHONE` / `NETWORK_SUPPORT_EMAIL` before any real lab is
  texted; never create a `billing_issue_policy` row in production (it lets a database issue future months — tests only).
- **Every billing writer** takes the billing lock (exclusive, or shared + the lab's own lock) BEFORE any member/order row;
  a migration that UPDATEs a guarded table on existing rows must lift that guard for its own statement (the suite migrates
  an empty database and cannot see it — the 0055 counter backfill was found by the live migration).

#### Added by plan 07 review round 3 (2026-11-28; rulings N-1..N-6)
- **Plan 06:** call `record_publication(..., published_at=func.now())` — the DATABASE clock: the database refuses a
  `published_at` before the order's creation or more than 5 minutes after its own clock (security M-3, DONT-DO #30).
  `DHIS_NETWORK_ABDM_V3_COMPLIANT` is gone: the owner's fact is now the MONTH `DHIS_NETWORK_V3_COMPLIANT_FROM` (the
  first month at Category 1 — the month after compliance was completed; empty = not compliant: July–September 2026 pay
  nothing).
- **Web plan:** the lab's and the operator's billing pages show `tds_held_paise` / `tds_held_until` ("₹X TDS awaits its
  certificate until …"); the dues list shows `billing_stage_note` (TDS_AWAITED, BELOW_MINIMUM); the operator's TDS screen
  lists the holds (`GET /admin/billing/labs/{id}/tds-awaited`) and cancels one (`POST /admin/billing/tds-awaited/{id}/
  cancel`, Idempotency-Key); recording a TDS certificate needs `tds_financial_year` + `tds_quarter`; the issue run's
  `skipped` (BILLING_STARTS_LATER) is shown, not hidden; the unsuspend screen shows the lab's billing stage and unpaid
  money (the audit row has them — spec M-4); a same-amount payment typed under another method answers 200 with the
  EXISTING payment (show "already recorded as …"). Spec reviewer M-7 / owner Q-7: a payment-details setting (bank / UPI,
  "quote the invoice number") for the statement text and the lab's page — not built.
- **Hosting / operations:** a separate issuing login (NB-029, measured residual in the owner note §10 N-5); until then a
  "documents without an audit row" listing (statements and usage credit notes the code did not issue — the security
  reviewer's detective control) is worth adding to `billing-status`; set `NETWORK_SUPPORT_PHONE` / `NETWORK_SUPPORT_EMAIL`
  before loading a price list with prices (the loader now refuses without one).
- **Mutation testing of database rules:** the migration round-trip tests live in `tests/test_zz_migrations_money.py`
  (collected last); a database sabotage installed at session start is undone by any `alembic upgrade` — deselect that
  module or re-apply the sabotage after each test (as the data reviewer's harness does).

### Added by plan 06 Part A (2026-11-29, ABDM connector — BUILT against a fake gateway; review rounds 1–3 fixed by 2026-12-02, awaiting the coordinator's final check)
- **Part B (NEEDS SANDBOX), in order:** B1 session + bridge URL + one real callback matched; B2 a sandbox test lab as
  HIP (readiness from the real bridge list); B3 M1 on the sandbox (RSA padding, both routes, `kycVerified`, Luhn vs
  Verhoeff on real numbers); B4 HIP-initiated link seen in the PHR app; B5 consent → request → push → notify (the
  expiry field, the checksum encoding, the page limit, Fidelius with a real HIU); B6 the SMS link and discovery from the
  PHR app within 10 s; B7 negative cases; **B8 callback authenticity with NHA's real keys — required before any real
  report is served**; B9 ABHA creation only if OD6-5 says build (own mini-plan); B10 M4 look-ups only if NHA answers
  Q4; B11 the test-case dry run. Each replaces the fake's fixture with a scrubbed real exchange (rule 15).
- **Before Part B with the owner's permission:** fetch `fidelius-cli` and the HL7 FHIR validator
  (`scripts/abdm/fetch-tools.sh`, pins to fill in) and run the byte-for-byte vectors and the validator — NOT done in
  Part A. Test-only, synthetic data, keys by stdin or a 0600 file, never argv (Ruling C-3).
- **Web plan:** the patient's "confirm your ABHA" page (verify start/confirm on the order's link, the masks, the
  "code not accepted" answer that never says whether an ABHA exists) and the publish-status texts of
  `app/abdm/publish.MESSAGES` (WAITING_FOR_ABHA_CHECK, WAITING_FOR_LAB, ADDING, ADDED, STOPPED_AFTER_ADDING — exact
  wording, owner to confirm); the sender's verify screen (sender only; a family app names the person acting); the
  operator's ABDM pages over `/api/v1/admin/abdm/*` (status with host pauses and the clock gap, labs and readiness,
  dropped/failed callbacks, failed/NO_ANSWER requests with retry, linked-then-withdrawn — WRONG_PATIENT first — and
  declined-after-link).
- **Linking always needs a PROVEN ABHA address** (security review C-11, widened in review round 1 by P-1 and C-13: an
  M1 check of the exact address, or ABDM's login of it through a verified discovery with the strict match, the same
  ABHA number when the order carries one, and the order phone's code); any later path (the family app's own PHR
  integration, scan-and-share) must call `app.abdm.policy.order_gate` / `app.abdm.discovery.offer` — never
  re-implement them (C-9).
- **Retention (P6-36):** when retention jobs are built (NB-004) they must keep the ABDM ledger, inbox metadata,
  verifications, care contexts and their events, consent artefacts and events, transfers and their items — the HRP's
  audit trail — until the lawyer and NHA name the period.
- **Hosting:** a stable public HTTPS callback URL in India (`ABDM_CALLBACK_PUBLIC_BASE_URL`; re-register with
  `POST /api/v1/admin/abdm/bridge/url` after any change); proxy limits per client address on `/abdm/*` and a 256 KB body
  cap; `ABDM_CALLBACK_TOKEN_VERIFY=JWT` with NHA's keys (the API refuses to start with ABDM on and no working verifier
  outside local/test); the worker's ABDM loop needs outbound HTTPS to the ABDM hosts only.
- **Open items:** KNOWN-BUGS NB-031 (unconfirmed shapes, dev leftovers; the duplicate-HFR item closed in round 1).

#### Added by plan 06 review round 1 (2026-11-29)
- **Structured multi-test bundles (P-7, spec Q-5):** only single-test reports with a LOINC code are structured; a
  multi-test report goes PDF-only and `REQUIRED` does not demand its pathologist/conclusion. Before `REQUIRED` is ever
  switched on: one DiagnosticReportLab per test in one bundle (ask NRCeS).
- **DHIS "KYC-verified only" (spec M-6):** NOT wired. `abha_verifications.kyc_verified` exists for M1 verifications only;
  ABDM_LOGIN_DISCOVERY bindings carry no KYC flag and its meaning is unconfirmed (B3). Wire it in `app/billing/dhis.py`
  when Part B confirms the flag (count a publication only when the order's latest binding is KYC-verified), with a money
  test.
- **Web plan:** the new statuses WAITING_FOR_YOUR_ANSWER (adult relative, ABHA confirmed, their own answer missing) and
  WITHDRAWN_BY_LAB; the lab's readiness page over `GET /api/v1/lab/abdm/readiness`; the operator's EXPIRED_THROTTLED
  and CLOCK_SKEW rows; the "budget hit" view of the per-ABHA code budget (spec Q-7); the patient adding their own ABHA
  (spec Q-2, not built — needs a ruling).
- **Hosting:** the per-address limits (failed callbacks; DISCOVER per ABHA address) are per PROCESS — move them to a
  shared store with more than one API or worker; set `ABDM_TRUSTED_PROXIES` to the proxy's address (C-12) or the limit
  is keyed on the proxy and fails open.
- **Part B:** B5 confirms per-page key material, the consent-frequency meaning (then `ABDM_ENFORCE_CONSENT_FREQUENCY`),
  the page limit; B6 confirms DISCOVER carries a verified mobile and ABHA number (P-1/C-13 depend on them); B8 adds the
  three P-13 items (artefact signature binding, a token replay defence, no push before both).

## Added by plan 06 review round 2 (2026-12-01)
- **B8 is a code switch now:** `app.config.ABDM_B8_FORMATS_CONFIRMED` (False) — Part B sets it only after confirming,
  against the sandbox, ABDM's callback-token claims and keys, the consent-artefact signature format
  (`app/abdm/artefact_signature.py`, RS256 over the canonical `consentDetail` — our reading) and that a callback token
  is issued per callback (the replay store, `abdm_callback_tokens_seen`). Until then ABDM refuses to start outside
  local/test, and an artefact whose signature did not verify is never served.
- **Hosting checklist (data M-6, security M-5):** the per-process limits (failed callback posts per source address, and
  DISCOVER per ABHA address) multiply with the number of API / worker processes; the proxy must rate-limit `/abdm/*` per
  address (the real line) and pass the client address (`ABDM_TRUSTED_PROXIES`: exact addresses only).
- **One clock (data M-7):** `orders.created_at` is written by the API host; move it to the database clock (`now()`)
  and audit every other host-vs-database comparison before relaxing 0067's ±5-minute band.
- **Q-5 web pages:** the patient's "confirm your own ABHA" step on the results page (the API exists:
  `POST /patient/order/abha/verify/start` with `abha_number` / `abha_address` on an order sent without one) and the
  sender's "correct the ABHA" form (`PATCH /orders/{id}/abha`).
- **Discovery after Q-15:** only orders that carry an ABHA identifier are found from an ABHA app, and only with
  ABDM's verified number; NHA ticket: confirm DISCOVER carries `verifiedIdentifiers` ABHA_NUMBER.
- **Q-13:** a transfer page whose report stopped being current is skipped; B5 — how an HIU treats a missing page.

## Added by plan 06 review round 3 (2026-12-02; rulings S-1..S-4, T-1..T-4, D-1, D-2; builder R3-1..R3-27)
- **The person on every ABHA binding (S-1):** gender, year of birth (an age: ±1 year), name (relaxed only with ABDM's
  verified order number). A clinic's typo in the patient's details now blocks the binding and no route corrects them —
  owner question Q-R3-1 (web plan: a sender PATCH of the patient's details before any result, if the owner wants it).
- **Wrong ABHA undo:** the sender's PATCH before linking; the operator's `POST /api/v1/admin/abdm/orders/{id}/wrong-abha`
  after (WRONG_PATIENT, transfers cancelled, bindings released). **Part B, B12:** tell ABDM (un-link / withdrawal) once
  NHA answers Q5. **Web plan:** the operator's wrong-ABHA page (reason codes) and a clinic/EHR view of
  `GET /orders/{id}/abha` (`abha_binding`, `patient_answered`).
- **B8 adds three checks:** the KYC flag name of the ABHA-address login (`kycVerified`, T-1), one token per callback,
  whether ABDM signs request bodies (security M-5).
- **Hosting:** the clock alarm (`abdm.clock_skew_detected` audit rows, `clock_skew` on the status) must reach a person
  (an alert on the audit row or the status); keep host and database on one NTP source.
- **Key rotation:** the two "decide later" code digests are not re-keyed (NB-033) — retire the previous key only after
  the longest choice window.
- **Spec Q-2 (lawyer, with OD6-2):** an ABHA line in the results text; until then `ask_patient` texts the plain results
  link.


## Added by the web plan (2026-12-03; plan WEB A1–C4, D1 — rulings W-1..W-15, Y-1..Y-14 in the ledger)
- **Hosting go-live gates (`web/README.md` "What the hosting proxy must do"):** one name for the web app and the API,
  no CORS; the exact security headers on every HTML answer; `no-store` everywhere except hashed `/assets/*`
  (immutable); never log `/join/*`, `/claim-key/*`, `/api/v1/public/invites/*`, `/api/v1/public/api-key-claims/*`,
  `/api/v1/files/*`; per-address limits on every public route, above all `/api/v1/patient-links/renew|find` (NB-022)
  and `/api/v1/public/pincodes/*`; HTTPS with HSTS.
- **Before real patients:** register `PATIENT_NEW_LINK` (and the morning summary's "Lost your link?" sentence before
  switching `PHONE_SUMMARY_NEW_LINK_LINE` on) with DLT; the owner's answers to OD-W3, OD-W4 (with the lawyer, OD-2),
  OD-W9, OD-W10.
- **Not built, owner decisions:** OD-W7 (a fresh code before dangerous admin acts) and OD-W8 (operator step-up and a
  shorter operator idle limit) — NB-034; OD-W5 map pin; OD-W6 / O-7 "new / reviewed" marker; Q-R3-1 (a sender's
  correction of the patient's details); a view of the remaining ABHA codes (no route); the sex in the patient's results
  header (B9: no field).
- **Backend follow-ups:** ~~move the invite and key-claim TEXTS to the fragment form (`/join#oni_…`), then retire the
  `/public/invites/{token}` and `/public/api-key-claims/{token}` path routes (B10)~~ — DONE in web review round 2
  (API2-12) for the texts and the GET routes; ~~the POST `…/{token}` routes~~ — RETIRED in web review round 3
  (API3-5, AA-9: 405 `ROUTE_RETIRED`; every `scripts/verify/*-check.sh` and backend test moved to the body routes);
  a per-door lifetime allowance for the patient's own `renew` (NB-034 (g)); the self-link timing difference (NB-034 (c)) if the owner wants it gone (send from the worker).
- **Plan 08 (integrators):** the family-app developer documents and the EHR vendors' notes for
  `POST /orders/{id}/results/mark-reviewed` (coverage rows #42, #50).
- **Messaging:** status texts to members (#10) need the messaging templates and DLT; the screens show the same facts.
- **Money (owner / accountant):** feature gating by plan (OD7-4), a printable tax invoice and credit note (Q-A12), the
  operator's webhook replay after 3 member replays (DONT-DO #95), payment details (Q-7).
- **ABDM Part B:** the patient's "Confirm the ABHA on this order" step (D1, DONT-DO #130) follows
  WAITING_FOR_ABHA_CHECK; when the sandbox shows ABDM's real M1 answers, re-check the page's words for each ABDM refusal
  (`PatientAbha.tsx` `abhaMessage`). The ABDM journey (`web-e2e.sh --abdm`) must stay on the FAKE gateway.
- **Browsers and hosts not tested:** only the installed Google Chrome (desktop and a 360×640 phone profile with Slow 3G
  and a 4× CPU slowdown) on the developer's Mac; not Safari, Firefox, a real Android/iOS phone, Linux or the hosting.
- **The journeys' dev leftovers:** NB-035.
