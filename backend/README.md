# Order network — backend

One FastAPI service with its own PostgreSQL. Runs with the EHR switched off.
Design: `docs/superpowers/specs/2026-11-23-lab-order-network-design.md`.

## What exists (plan 01, foundation)
- Settings that refuse to start without valid identifier-protection keys.
- PostgreSQL 16 in this project's own container (host port **5450**). Two roles: `network_owner`
  runs migrations; the service runs as `network_app`, which cannot change the schema and cannot
  update or delete audit rows.
- Identifier protection (`app/security/crypto.py`): keyed digest for lookups, encrypted copy for
  display, masks, key fingerprints, previous-key reads for rotation.
- Append-only audit trail (no UPDATE/DELETE/TRUNCATE, database clock) with a guard that refuses
  ABHA numbers/addresses, Aadhaar and phone-shaped values; people appear only as keyed references
  under their own `AUDIT_REF_KEY`.
- Members (clinic, lab, app) and per-member API keys; the key decides what a caller can see.
- Operator API: create/list members, authorise a key (sent as a one-time claim link to the member, never shown
  to the operator, since plan 02 round 2), revoke keys. Member API: `GET /api/v1/members/me`.
- Transactional outbox and a worker process with leases, handler timeouts and retry with backoff.
- Unexpected errors are logged by class name, SQLSTATE and code location only — never messages or values.

## What exists (plan 02, members join)
- **Status split:** `verification_status` (PENDING/APPROVED/REJECTED) is separate from suspension
  (`suspended_at` + reason) and from the member's own channel confirmation (`channel_confirmed_at`).
  Dependencies: `MemberOnboardingCaller` (own profile; PENDING allowed — R-02), `MemberCaller` (approved;
  suspended may continue existing work — R-01), `NewBusinessCaller` (approved and not suspended).
- **India profiles** (design §7.2): address + pincode + state (ISO 3166-2:IN), HFR id; labs: clinical
  establishment registration, location, opening hours, NABL, the "accepting orders" switch; apps: kind,
  webhook (https), ABDM client id; clinics: doctors with council registration (+ optional HPR). Changing an
  identity-bearing field (legal name, address line 1, city, district, state, pincode, location, clinical
  establishment registration, app kind) after approval sets a re-verification marker: existing work continues, new
  SENDS wait for the operator (plan 04A round 1). A new webhook URL, ABDM client id, HFR id, NABL number or address
  line 2 is HELD as pending (`pending_webhook_url`, `pending_abdm_client_id`, `pending_changes`) without pausing
  anything; the approved values stay in force until the operator approves. The operator finds every member with
  something waiting at `GET /api/v1/admin/members?needs_review=true`. Clinics:
  `PUT /members/me/order-visibility {"doctors_see_all_clinic_orders": true}` lets every doctor see all the clinic's
  orders (off by default; audited).
  Operator decisions name the `profile_version` they saw (409 if it changed). REJECT only from PENDING.
- **Evidence** is metadata only (files arrive with object storage, plan 04) and records its source
  (MEMBER/OPERATOR); registry lookups (HFR/HPR) are operator-only.
- **Joining:** operator invites, nominations by approved members, public sign-up; single-use 14-day links
  (only the SHA-256 stored, never in an API response); opening does not use them up; submitting confirms the
  channel and creates the first admin. Staff invites by admins; they die if the inviting admin/key is revoked.
- **People and sign-in:** users (phone/email protected: digest + ciphertext + mask), memberships with roles
  DOCTOR, CLINIC_STAFF, CLINIC_ADMIN, LAB_STAFF, LAB_ADMIN, OPERATOR; phone-OTP sign-in (6 digits, HMAC only,
  5 minutes from issue, 5 attempts, single use; the worker issues the code so the request reveals nothing);
  email-OTP sign-in only for an email its owner CONFIRMED by code; sessions (`ons_…`, SHA-256 only, 12 hours,
  sign-out). A membership created for a phone the creating link did not prove (or by the CLI) waits until that
  person signs in and explicitly accepts it. Dashboard sessions are the second door (`Authorization: Bearer`,
  `X-Membership-Id` to pick a membership), audited as `DASHBOARD_USER`. App-wide, dashboard writes are
  admin/operator-only unless a route opts in to more roles; staff and doctors read.
- **Operator:** member detail view (with `profile_version`), evidence, verification with evidence (member and
  doctor), NABL check, suspend / unsuspend, channel revoke (never confirm), invite re-issue, contact change (a link
  to the NEW destination; only its holder confirms), doctor deactivate/reactivate, app authorisations, API-key
  claim links. NON_PAYMENT suspension applies to labs only. A contact change warns the old contact
  and, for an approved member, sets the re-verification marker.
- **API keys:** admins of approved members in good standing (contact confirmed, not suspended, no re-verification
  pending) issue/list/revoke their own keys (`/members/me/api-keys`, at most `MAX_ACTIVE_KEYS_PER_MEMBER` = 10
  active). The operator NEVER sees a member key: `POST /admin/members/{id}/api-keys` (and `/api-key-claims`)
  sends a one-time 48-hour claim link to the member's confirmed contact and returns only the claim id and expiry.
  Claim links die when the contact changes or is revoked; no new key (claim or self-service) for 72 hours after a
  contact change (`KEY_CLAIM_COOLDOWN_AFTER_CONTACT_CHANGE_HOURS`), and the old contact is told. Operator keys are
  made only by the CLI.
- **Doctors and logins:** one person is at most one doctor per clinic; a join form's "I am this doctor" waits for
  the person's acceptance; admins and the operator can unlink (`…/doctors/{id}/unlink`). An admin can link THEMSELVES
  only to a doctor record that never had a login; re-linking goes through a DOCTOR staff invite to the doctor's phone.
  Every link and unlink is audited with how it happened (`via`). Authorised apps list a
  clinic's active approved doctors (`GET /members/me/authorised-clinics/{clinic_id}/doctors`, no phones).
- **Live answers, never stored flags:** lab "can receive orders" (§7.3) and "sendable" for clinics, doctors
  and apps (§7.2), as functions and as a SQL clause for plan 03's lab list.
- **App-acts-for-clinic** authorisations (grant, list, revoke) and a directory of verified apps.
- **Messages** (OTP, invites) go through the messaging adapter; the only provider is local capture: the
  `outgoing_messages` table (body encrypted). Nothing leaves the machine.
- **Typed audit/outbox payloads** (`app/payloads.py`): one declared schema per action/event type.
- **Idempotency-Key** (optional) on create endpoints; a replay never returns a secret.
- **Key rotation** for protected values: `python -m app.cli rotate-pii-keys`.

## What exists (plan 03, catalogue and lab list)
- **Network test catalogue** (`app/catalogue/`): 72 entries (64 tests, 8 panels) from the versioned seed
  `app/catalogue/data/catalogue_v2.json`; 66 LOINC codes verified against LOINC 2.83 (HL7 terminology server,
  cross-checked on the NLM LOINC table), 6 without a code on purpose (THYROID, KFT, ELECTROLYTES, WIDAL, STOOL_RE,
  PERIPHERAL_SMEAR). The database keeps codes and retirement permanent; an older seed is refused.
  `python -m app.cli load-catalogue --actor …` loads or corrects it (idempotent). The operator adds and retires
  entries (`/api/v1/admin/catalogue/tests`); nothing is ever deleted. Any member (PENDING too) reads
  `/api/v1/catalogue/tests`.
- **Labs' tests and prices** in integer paise: `GET /members/me/tests`, `PUT /members/me/tests/{code}`,
  `POST /members/me/tests/{code}/withdraw`, `POST /members/me/tests/bulk` (≤ 500 items, all or nothing,
  Idempotency-Key, optional `withdraw_missing`), each with the lab's own code. LAB_ADMIN session or the lab's key.
  A lab with no priced test cannot receive (`NO_PRICED_TESTS` in its eligibility, and in `lab_can_receive_clause()`).
- **Distance:** straight-line (haversine) in SQL. A pincode becomes a point from the Department of Posts directory:
  the median of its own post offices, after ignoring placeholder points and offices > 15 km from the pincode's own
  median (rules in `app/catalogue/geo.py`). A `--csv` load only adds, updates and reinstates; the built-in seed only
  adds. Withdrawing pincodes missing from a file needs `--replace-all` (refused when it would withdraw more than 10% of
  the active pincodes unless `--force`; try `--dry-run` first). The committed seed is 84 real office rows for 19
  pincodes (Bengaluru, Delhi, Mumbai, Chennai); load the full directory CSV from data.gov.in with
  `python -m app.cli load-pincodes --actor … --csv FILE`. Unknown pincode → 422 `PINCODE_UNKNOWN` (share a location).
- **The lab list** `GET /api/v1/lab-list?tests=CBC,HBA1C&pincode=560034` (or `lat`/`lon`; `sort=distance|price`,
  `radius_km` ≤ 100, `limit` ≤ 50, offset + limit ≤ 200): labs that can receive RIGHT NOW and offer EVERY test, ordered
  by distance (0.1 km) → total price → a neutral per-query hash. Nothing else moves a lab (`tests/test_neutrality.py`).
  `name=` (2+ characters) finds the lab a patient named; it only filters. A panel with one of its own components in
  one request is refused (`COMPONENT_IN_PANEL`), and so are two panels that share a test (`PANELS_OVERLAP`). Control
  characters in `name` → 422 `CONTROL_CHARACTERS`. When the pincode is known only by a placeholder point, the answer
  says `location_approximate: true`.
- **NUL characters** in the path, query, JSON or form body → 422 `NUL_NOT_ALLOWED` (after authentication; binary and
  multipart bodies are not inspected); a NUL that reaches PostgreSQL (SQLSTATE 22021) is also answered 422. Inputs are checked in one place: `lab_list.build_query`.
  Clinics, PHR apps, EHR/EMR apps for a clinic that authorised them, and the operator may ask; labs may not.
- **Doctor's shortlist** `GET|POST /api/v1/lab-shortlist`, `POST /api/v1/lab-shortlist/{lab_id}/remove`: per doctor and
  clinic; marks list entries (`doctor_shortlisted`), never reorders them.
- **Plan 02 follow-up:** a clinic can re-invite a previously linked doctor only to the same phone as that doctor's
  last login; any other phone needs the operator's `POST /admin/members/{id}/doctors/{doctor_id}/login-invites`.

## What exists (plan 04A, orders and lab choice — DONE after 3 review rounds)
- **Orders** `POST /api/v1/orders` (**Idempotency-Key required**; the answer holds ids and states only) by a clinic
  (DOCTOR — own name only —, CLINIC_STAFF and CLINIC_ADMIN sessions naming `doctor_id`, the clinic's key) or an EHR/EMR
  app for a clinic that authorised it (`clinic_id` + `doctor_id`). Family (PHR) orders: plan 05 (403
  `FAMILY_ORDERS_NOT_YET`). Sendability is checked at creation AND at every send. Tests go through the lab list's own
  checks (`TEST_UNKNOWN`, `TEST_RETIRED`, `COMPONENT_IN_PANEL`, `PANELS_OVERLAP`); urgency; a clinical note (line
  breaks allowed, 2,000 characters; phone and Aadhaar-shaped numbers refused with `IDENTIFIER_IN_TEXT`), optional
  `fasting` (YES/NO/UNKNOWN), `pregnancy` (YES/NO/UNKNOWN/NOT_APPLICABLE), `lmp_date`; `order_kind` ("LAB", the only kind
  in release 1). The patient record belongs to the sender and, for an EHR app, to the clinic it ordered for
  (`patient.ref` = its own number; never matched by phone or name); a different ABHA for a known reference → 409
  `ABHA_MISMATCH`. **Each order keeps its own snapshot** of the patient (name, birth date/age, sex, ABHA) — a later order
  never rewrites an earlier one. The ABHA number and the order's phone are stored protected.
  `GET /orders` (audited `orders.listed`), `GET /orders/{id}` (audited `order.viewed`), `POST /orders/{id}/cancel`
  (before the sample; a lab that had not accepted loses the order), `POST /orders/{id}/resend-link` (a new patient
  link, the old one stops working; at most `ORDER_LINKS_PER_ORDER_PER_DAY` = 5 links a day per order and
  `PATIENT_LINKS_PER_PHONE_PER_DAY` = 10 per phone; audited). With `doctors_see_all_clinic_orders` on, a doctor SEES
  colleagues' orders but cancels or resends links only for orders in their own name. An Idempotency-Key replay answers only the same declared actor (`X-Actor-Id`).
  A doctor sees orders in their name; staff and the clinic's key the clinic's; an app only those it placed AND only
  while the clinic still authorises it; the operator none.
- **Three ways to choose the lab** (`lab_choice.mode`): `PATIENT_CHOSE_IN_CLINIC` → SENT at once;
  `DOCTOR_PRESELECTED` with `patient_agreed: true` → SENT (the staff user is the evidence), otherwise the patient is
  messaged "Dr X suggests <lab>"; `ASK_PATIENT` → the patient chooses. Every send records `choice_mode`, `chosen_by`,
  the evidence and the lab's prices at that moment (`order_sends`, `order_send_prices`). The database refuses any other
  combination (no silent auto-send).
- **The patient's door** (public, needs the proxy's rate limits). The SMS link is `<web>/o#<token>` (the token in the
  URL fragment never reaches a server); the page posts it in the BODY: `POST /patient-links/peek {token}` (only the
  phone mask), `POST /patient-links/otp {token}` (code to the ORDER'S phone; its own allowance, which a lab cannot use
  up), `POST /patient-links/verify {token, challenge_id, code}` → `X-Patient-Token` for that ONE order, 30 minutes, and
  only while the link is the current one and the order is open (not cancelled, expired or completed). If the clinic is
  suspended the page carries `notice` ("This order can't be sent right now. Please contact your clinic.").
  `GET /patient/order`, `GET /patient/order/labs` (the same list as clinics, no doctor marks), `POST /patient/order/
  choose|confirm|decide-later|cancel`. "Decide later" gives an 8-character code (stored as a hash only).
- **Labs** `GET /lab/orders`, `GET /lab/orders/{id}`, `POST /lab/orders/{id}/accept|decline|sample-collected|in-testing`,
  `POST /lab/orders/{id}/release {reason, note?}` (an accepted order before the sample → back to the patient) and
  `POST /lab/orders/{id}/recollection-needed {reason, note?}` (the sample must be taken again → ACCEPTED; patient and
  clinic told) (LAB_STAFF and LAB_ADMIN sessions, the lab's key); a decline returns the order to the patient at once.
  The lab sees the patient's full phone, pregnancy and LMP only once it has accepted (not before, not after a
  cancel); every answer carrying patient details is audited. At most `ORDER_MAX_RECOLLECTIONS` (3) new samples per
  order; every recollection's reason and note are kept on its own event.
  `POST /lab/order-codes/otp {code}` + `POST /lab/order-codes/redeem {code, challenge_id, otp}`: the patient's code at
  the counter, confirmed by an OTP to the patient naming the lab. Per hour: 120 lookups and 120 redemptions per lab;
  per code 5 OTP messages, 5 redemptions per lab, 3 different labs (labs already trying continue); a fresh code from
  the patient's link starts again. Codes are stored as keyed digests. One 401 for every failed redemption. A
  SUSPENDED lab's not-yet-accepted orders return to the patients (worker, `lab.unavailable`); a lab waiting for
  re-verification receives no new sends but keeps the orders it has; accepted work continues (R-01).
- **States** (design §4.3) in one table (`app/orders/states.py`) enforced again by a database trigger; every change is
  an append-only `order_events` row with a per-order sequence number, who, and the door.
- **Webhooks**: `webhook_url` for any member kind (held for the operator when changed after approval);
  `POST /members/me/webhook-secret` (shown once; calling again rotates), `GET /members/me/webhook-deliveries`.
  `X-Network-Signature: t=<unix>,v1=hex(HMAC-SHA256(secret, "<t>." + body))` — reject `t` older than 5 minutes;
  de-duplicate on `X-Network-Event-Id`; order events by `seq`. Payloads carry ids and statuses only. The worker delivers
  at most one per member at a time, 8 in parallel, checks the RESOLVED address (no private/loopback/metadata targets),
  never follows redirects, retries with backoff. One deadline (`WEBHOOK_TIMEOUT_SECONDS`, always under the lease)
  covers DNS, connect and the answer, so a receiver that trickles bytes holds one slot only; after a failure that
  member's other deliveries pause too. A 4xx answer other than 408/429 is given up after 3 attempts. Events may
  arrive out of order: apply an event only when its `seq` is higher than the last one applied for that order. The
  delivery log is for admins (or the member's key).
- **Timers** (worker, database clock, configuration, one order per transaction; an order failing
  `TIMER_MAX_FAILURES` (5) times is skipped and visible by `orders.timer_failures`): reminder after
  `ORDER_REMINDER_AFTER_HOURS` (24, not while a "decide later" code is live or the sender is suspended), EXPIRED after
  `ORDER_EXPIRE_AFTER_HOURS` (168; with a code, 168 h from the code) and in any case `ORDER_MAX_LIFETIME_HOURS` (720) after
  creation; SENT-not-accepted alert after `ORDER_ACCEPT_ALERT_AFTER_HOURS` (24) and back to the patient after
  `ORDER_SENT_RETURN_AFTER_HOURS` (72); ACCEPTED with no progress → clinic flag + patient message after
  `ORDER_ACCEPTED_STALL_AFTER_HOURS` (72), never a cancel. An order whose timer keeps failing is flagged
  `TIMER_FAILED` for the clinic, listed by `python -m app.cli order-timer-status` and retried hourly. While the sender
  cannot send, the patient is told "contact your clinic" instead of "choose another lab". Orders needing
  the clinic's attention: `GET /orders?attention=true`. Captured message bodies with a live link/code/OTP are redacted
  after 24 h (and at once by any real provider).

**Not built yet:** the web app dashboards (plan WEB), results (plan 04B: report PDFs and values, result views,
critical alerts, corrected reports, the ABHA agreement), family orders (plan 05), ABDM, billing; a real SMS/WhatsApp/email provider; retention jobs (KNOWN-BUGS NB-004); editing a
doctor's registration (add a new record and deactivate the old one).

## Public endpoints and the proxy
These routes have no authentication and **must** be rate-limited by the reverse proxy, per client address as
the proxy itself sees it (never `X-Forwarded-For` supplied by the client), with a body-size limit:
`POST /api/v1/public/sign-up`, `GET|POST /api/v1/public/invites/{token}`,
`GET|POST /api/v1/public/api-key-claims/{token}`, `POST /api/v1/auth/otp/request`, `POST /api/v1/auth/otp/verify`,
and since plan 04A `POST /api/v1/patient-links/peek|otp|verify` (the
`/api/v1/patient/*` routes need a patient token). Keep `/ready` off the public proxy. The app's own limits are database-backed
and keyed on the protected destination (3 OTP requests per number per 15 minutes, 10 per day; 3 sign-ups per
destination per day; 100 public sign-ups per hour overall). No proxy exists yet (no hosting).

## Where secrets live (one folder each; every `.env` is git-ignored)
| File | Read by | Holds |
|---|---|---|
| `.env` (repository root) | docker compose → PostgreSQL | the database's own three passwords |
| `backend/.env` | API, worker, CLI | `ENVIRONMENT`, the **app-role** URL, the PII and audit-reference keys |
| `backend/alembic/.env` | migrations only | the **owner-role** URL |
| `backend/tests/.env` | test suite only | the two `*_test` database URLs |

Each has a `.env.example` next to it. The API and worker never see the owner URL or the database
passwords; outside local/test they refuse to start if those are in their environment.
Back up `PII_ENCRYPTION_KEY`, `PII_HMAC_KEY` and `AUDIT_REF_KEY` separately from the database.

## First-time setup
Prerequisites on the host: Docker, Python 3.12, `uv`, and for the live check `psql`, `jq` and `curl`.
```bash
for f in .env backend/.env backend/alembic/.env backend/tests/.env; do cp "$f.example" "$f"; done
# fill in every value (key commands are in backend/.env.example)
docker compose up -d postgres              # first start creates both roles and both databases
cd backend
uv venv .venv --python 3.12 && uv pip install -e ".[dev]" --python .venv/bin/python
.venv/bin/alembic upgrade head             # reads backend/alembic/.env; runs as network_owner
.venv/bin/python -m app.cli create-operator-key --name bootstrap --actor ops:yourname   # prints the key ONCE
```

## Run
Do not `source` any `.env` into your shell. Uvicorn's own access log is off (it prints query
strings); the app writes timestamped access lines with route templates only.
```bash
.venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8300 --no-access-log 2>&1 | tee api.log
.venv/bin/python -m app.outbox.worker      # second terminal: outbox, webhook dispatcher and order timers
```
On startup the API checks which database role it is connected as and refuses to run as the owner,
a superuser, or any role that can create objects or owns tables. Request bodies over 1 MB are refused (413).
```
Every operator (admin) request made with an operator API key must send `X-Actor-Id` naming the person, e.g.
`ops:asha`. Operator dashboard users (`python -m app.cli create-operator-user --full-name … --phone … --actor …`)
sign in by phone OTP instead and are recorded by their user id.
PENDING members may only see and complete their own profile (R-02); SUSPENDED members may continue
existing work but start nothing new (R-01); REJECTED members are refused everywhere.
OpenAPI (public routes only): `/api/v1/openapi.json`. Interactive `/docs` only in local/test.

## Operating the outbox
Delivery is at-least-once. Failed events are retried with backoff for more than a day, then marked FAILED.
```bash
.venv/bin/python -m app.cli outbox-status                 # FAILED > 0 needs attention
.venv/bin/python -m app.cli outbox-requeue [--event-type member.created]
```

## Local message capture
```bash
.venv/bin/python -m app.cli messages-list [--to PHONE|EMAIL]   # captured messages, masks only
.venv/bin/python -m app.cli messages-show MESSAGE_ID           # one message's text (local/test only)
```

## Test
```bash
.venv/bin/pytest            # needs all four .env files; rebuilds order_network_test from the migrations;
                            # refuses to start while another test session holds the test database
# live checks; API (logging to api.log) and worker (logging to worker.log) running:
OPERATOR_KEY=... API_LOG=api.log ../scripts/verify/foundation-check.sh
OPERATOR_KEY=... API_LOG=api.log WORKER_LOG=worker.log ../scripts/verify/members-join-check.sh
OPERATOR_KEY=... API_LOG=api.log WORKER_LOG=worker.log ../scripts/verify/catalogue-check.sh
OPERATOR_KEY=... API_LOG=api.log WORKER_LOG=worker.log ../scripts/verify/orders-check.sh   # starts its own receiver
```
Stop the API and worker after a live check (DONT-DO #16). Their command lines use RELATIVE paths
(`.venv/bin/python .venv/bin/uvicorn …`), so stop them by PID (`lsof -ti tcp:8300`, and the worker's PID after checking
its working directory is this `backend/`), not by an absolute-path pattern.
The suite refuses to run unless the test database names end in `_test` and differ from the real one.

## Rotating keys
- `PII_HMAC_KEY` / `PII_ENCRYPTION_KEY`: put the old value in `*_PREVIOUS`, the new one in the live
  variable, restart API and worker. Reads try both; writes use only the new key. Then
  `python -m app.cli rotate-pii-keys --dry-run`, `rotate-pii-keys`, and `rotate-pii-keys --verify` until it
  exits 0; only then remove `*_PREVIOUS` and restart. Procedure and reasons: `app/security/rotation.py`.
- `AUDIT_REF_KEY`: audit rows can never be rewritten, so move the old key into
  `AUDIT_REF_KEYS_RETIRED` (comma-separated) and keep it there for as long as any audit row made
  with it must stay findable. `subject_refs()` checks the current key and every retired one.
- Keys are 64+ lowercase hex characters (32+ random bytes), with no surrounding whitespace or newline.
