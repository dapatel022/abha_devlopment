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
  app for a clinic that authorised it (`clinic_id` + `doctor_id`). Family (PHR) apps order too since plan 05 (below).
  Sendability is checked at creation AND at every send. Tests go through the lab list's own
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

## What exists (plan 04B, results — DONE: 3 review rounds, verification, final check)
- **Report files** live in MinIO (S3-compatible; container `order-network-minio`, S3 API on `127.0.0.1:9450`, console
  `127.0.0.1:9451`). The API encrypts every PDF before it leaves the process (a random 256-bit key per file,
  AES-256-GCM in 64 KiB segments, the key wrapped with `PII_ENCRYPTION_KEY` and re-wrapped by `rotate-pii-keys`); MinIO
  holds ciphertext only, its buckets are private, and the service uses a restricted MinIO user (GetObject/PutObject on
  its own bucket), never MinIO's root credentials (refused in `backend/.env`). No client filename is stored.
- **The lab reports** (LAB_STAFF / LAB_ADMIN sessions, the lab's key; a SUSPENDED lab still reports orders it holds):
  `POST /lab/orders/{id}/report-files` — the PDF as the raw body (`Content-Type: application/pdf`; this route alone
  accepts up to 25 MiB, the configured cap is `REPORT_MAX_BYTES` = 20 MiB; `%PDF-` start and `%%EOF` end checked) →
  `file_id`; then `POST /lab/orders/{id}/reports {file_id, tests, values?, critical, comment?}`. Some tests →
  `REPORT_READY`; every test → `COMPLETED` (one report covering everything does both). A test already reported changes
  only by `POST /lab/orders/{id}/reports/{report_id}/correction {file_id, values?, critical, reason, note?}` — same tests,
  a reason; the old report is kept as SUPERSEDED. Values (optional on the web page, at least one per test from lab
  software): catalogue code (an ordered test or a component of an ordered panel), optional analyte + LOINC, a decimal
  (+ comparator) or a text, unit, reference range, the lab's flag (NORMAL, LOW, HIGH, ABNORMAL, CRITICAL, CRITICAL_LOW,
  CRITICAL_HIGH → FHIR N/L/H/A/AA/LL/HH). A report is critical when the lab ticks it or flags a value critical; the
  network keeps no thresholds. After a PARTIAL report the lab may still ask for a new sample for the pending tests
  (`recollection-needed`; the status stays REPORT_READY). The lab's order view shows `tests_reported`,
  `tests_pending`, its reports, the critical alert (raised / acknowledged / escalated) and `overdue`.
  Review round 1: a cumulative final report may repeat tests already reported **with identical values** (`repeated_tests`
  in the answer; a different value → 409 `VALUE_DIFFERS` naming the test: send a correction); a pending test the lab
  cannot do is marked `POST /lab/orders/{id}/tests/{code}/not-performed {reason, note?}` (reasons SAMPLE_UNSUITABLE,
  RECOLLECTION_NOT_POSSIBLE, PATIENT_DID_NOT_RETURN, TEST_UNAVAILABLE, OTHER; at least one test reported first) — the
  order completes when every test is reported or not performed. `Idempotency-Key` is accepted on reports and
  corrections. At most `REPORT_UNATTACHED_FILES_PER_ORDER_PER_DAY` (10) unattached uploads per order per day. Any
  other content type on the upload route is refused before the body is read; stored objects are create-only.
  Review round 2: `POST /lab/orders/{id}/reports/{report_id}/withdraw {reason, note?}` withdraws a report entered in
  error (WRONG_PATIENT, WRONG_ORDER, WRONG_FILE, DUPLICATE, OTHER): its tests go back to pending (REPORT_READY or
  IN_TESTING), the patient never sees it, it is never published, `order.report_withdrawn` goes out. "Not performed" is
  allowed with nothing reported; when every test is not performed and none reported the order ends
  `CLOSED_NOT_PERFORMED` (terminal, not billable). A test marked not performed may still be reported (the mark is
  cleared, `order.test_not_performed_cleared`). After a new-sample request in REPORT_READY, `sample-collected` records
  `SAMPLE_RECOLLECTED`. A cumulative report's repeated tests are recorded; a later correction marks it
  (`corrected_later`). The upload checks lab, order, declared size and the cap BEFORE reading the body.
- **Reading results:** `GET /orders/{id}/results` (senders, with 04A's visibility; audited `order.results_viewed`),
  `GET /lab/orders/{id}/results`, `GET /patient/order/results` (a RESULT link session). Every version is listed with its
  values; superseded ones with the correction's reason (the PATIENT sees only current versions with a "corrected on"
  line and a plain critical notice — its own response model). Downloads: `POST …/results/{report_id}/download-link` (senders,
  labs) or `POST /patient/order/results/{report_id}/download-link` → `{url, expires_at}`; `GET /api/v1/files/onf_…`
  streams the decrypted PDF for `REPORT_LINK_TTL_SECONDS` (300) — and at each download re-checks that whoever asked is
  still allowed (key active, app authorised, membership live, patient link current). Issuing and each download are
  audited (ids only). PDF answers carry `Content-Security-Policy: sandbox` and `Referrer-Policy: no-referrer`.
  `GET /orders` gains `critical_unacknowledged` and `?critical=true`; `GET /orders/{id}` gains `results` and
  `critical_alert`.
- **The patient** gets a RESULT link by text on the first report, every further report and every correction (`/o#…`,
  the same OTP door as 04A; a link has a purpose — a CHOICE link never shows results, a RESULT link opens only orders
  with results and lives `RESULT_LINK_TTL_HOURS` = 720). The clinic's `POST /orders/{id}/resend-link` takes an optional
  `{"purpose": "CHOICE"|"RESULT"}` (default from the state; the daily caps are shared, but automatic result texts do not
  use them up — those have their own cap, `RESULT_TEXTS_PER_ORDER_PER_DAY` = 5; a suspended clinic can still resend a
  RESULT link). `GET|POST /patient/order/abha` asks "Add this report to your ABHA record?" per order and records
  the answer (time, channel, link + session; the masked ABHA number is shown). The LATEST answer wins; with ABDM off
  nothing is sent (`publish_status` WAITING_FOR_ABDM is derived, never stored; an `abha.publish_requested` event does
  nothing until plan 06, and nothing if the latest answer is no longer AGREED). If the lab has no HFR id or the order no ABHA number,
  the patient is told plainly that the report cannot be added.
- **Critical results** (design §4.2a): at once — the order is flagged, the ORDERING doctor is texted if they have a
  login (no patient name, test or value in the text), the sender/clinic get `order.critical_result`, the lab sees "not
  yet acknowledged". `POST /orders/{id}/critical-alerts/acknowledge` by the ordering doctor, a clinic admin, or the
  clinic's key / an authorised EHR with `X-Actor-Id`. Not acknowledged within `CRITICAL_ESCALATE_AFTER_MINUTES` (30) —
  or at once when nothing could reach the doctor — the worker texts every active clinic admin once, never the ordering
  doctor again (`order.critical_escalated`); with no other admin, the clinic's contact phone; with nobody, the
  escalation is NOT done: `order.critical_unreached`, the lab sees `escalation_reached_nobody`, the operator lists it
  with `python -m app.cli critical-alert-status` or `GET /api/v1/admin/critical-alerts`, retried hourly for newly added
  admins only. Round 2 (solo-doctor clinic): when nobody but the ordering doctor exists, the doctor gets ONE reminder
  (at most 3 texts per alert) and the lab one text "please phone the clinic"; every text is recorded per recipient
  (`critical_alert_contacts`). Acknowledging (or the clinic reading the results) recomputes the order's flag: critical
  → corrected/withdrawn → timers failing → overdue → new sample/not performed. Orders without a doctor (plan 05) get the lab's plain "contact a doctor today" text with
  the lab's phone instead.
- **Webhooks** gain `order.report_added`, `order.report_corrected`, `order.critical_result`,
  `order.critical_acknowledged`, `order.critical_escalated`, `order.recollection_requested`, `order.test_not_performed`,
  `order.critical_unreached` with `report_id`,
  `report_version`, `report_final`, `report_critical`, `corrects_report_id`, `tests_reported`, `tests_total` — never a
  value, unit, flag of a test, or name.
- **Timers:** escalation (above; its own failure counter); a sample with no complete report for
  `ORDER_RESULT_STALL_AFTER_HOURS` (168, restarted by a later partial report, a not-performed mark or a new sample) → clinic
  flag `REPORT_OVERDUE`, a `STALL_ALERT` event (reason `NO_REPORT_IN_TIME`, to the lab too), the patient told; never a
  cancel.
- **Usage for plan 07:** ORDER_COMPLETED = the one STATUS_CHANGED event to COMPLETED per order
  (`app.results.service.completed_orders`); corrections never count.
- **Operator checks:** `python -m app.cli storage-check` (reachable, ciphertext at rest, anonymous read and listing
  refused) and `python -m app.cli report-object-check FILE_ID` (the stored object is not the PDF and decrypts to it).

**Not built yet (at plan 04B; the web app, ABDM and billing were built later — see their sections):** the web app dashboards (plan WEB), ABDM publishing (plan 06; agreements wait as `WAITING_FOR_ABDM`), billing (plan 07); a real
SMS/WhatsApp/email provider; retention jobs (KNOWN-BUGS NB-004); editing a doctor's registration (add a new record and
deactivate the old one).

## What exists (plan 05, family orders — DONE: 3 review rounds, all fixed; 1472 tests)
Owner note (PROPOSED, decisions OD-1..OD-5 pending): `docs/superpowers/specs/2026-11-27-amendments-family.md`.
- **Who:** an APPROVED, channel-confirmed, not-suspended `APP` member with `app_kind = PHR`, through the same
  `POST /api/v1/orders` (Idempotency-Key required). No code names a particular app (separation rule 2; a test scans
  for it). A family order has NO clinic, NO doctor, NO clinical note and urgency ROUTINE (422 `NOT_FOR_FAMILY_ORDERS`
  naming the field); fasting/pregnancy/LMP stay allowed.
- **Shape:** `family: {account_ref, relationship, consent: {basis, recorded_at, text_version}}` (422 `FAMILY_REQUIRED`),
  `patient.ref` (422 `PATIENT_REF_REQUIRED`) and `X-Actor-Id` (the account holder; 422 `ACTOR_REQUIRED`). Relationship:
  SELF, CHILD, PARENT, SPOUSE, SIBLING, GRANDPARENT, GRANDCHILD, OTHER_FAMILY. Basis: SELF,
  PARENT_OR_GUARDIAN_OF_MINOR, ADULT_PATIENT_AGREED, LAWFUL_GUARDIAN_OF_ADULT. A MINOR (under 18 on India's date, by
  the database clock — never taken from the app) needs PARENT_OR_GUARDIAN_OF_MINOR (`MINOR_NEEDS_GUARDIAN`,
  `CONSENT_BASIS_MISMATCH`); SELF ⇔ relationship SELF; consent time not in the future (`CONSENT_TIME_INVALID`). The app
  attests; the network records (the facts are frozen on the order). Only clinics/EHRs send a family block
  (`FAMILY_ONLY_FOR_FAMILY_APPS`).
- **Tests a family may order:** catalogue `family_rule` (seed v4): ALLOWED / ADULTS_ONLY / SELF_ONLY / NOT_ALLOWED
  (operator entries default to NOT_ALLOWED; a panel is never looser than a component). SELF_ONLY (round 1, G-4: BHCG,
  URINE_PREG, PSA) only with relationship SELF. 422 `TEST_NEEDS_A_DOCTOR` / `TEST_ONLY_FOR_SELF` /
  `TEST_NOT_FOR_MINORS` at creation, 409 at a later send. A POLICY list for the test ecosystem; a lawyer confirms it
  before real use (OD-1). Round 1 also: consent time within 30 days and not before birth; a minor cannot be the
  account holder's PARENT/SPOUSE/GRANDPARENT (`RELATIONSHIP_NOT_POSSIBLE`). Round 2 (H-2): a patient reference keeps
  the relationship of its first order (422 `RELATIONSHIP_CHANGED`; stored on the patient, frozen, checked by a foreign
  key from every order) and an account holds one SELF patient (422 `SELF_ALREADY_RECORDED`, a unique index).
- **Lab choice (always ③):** `CHOSEN_IN_APP` (+ `lab_id`) → SENT at once, evidence `APP_RECORDED_PATIENT_CHOICE`, no
  ORDER_SENT text for the account holder or a child (an adult relative's phone IS texted, G-3); `ASK_PATIENT` → the link text names the app; `DECIDE_LATER` → the code is texted to the order's phone
  only (`code_sent_to: "ORDER_PHONE"`, never the code). Clinic modes are refused for apps and family modes for clinics
  (`MODE_NOT_FOR_THIS_SENDER`). `POST /orders/{id}/lab-choice {lab_id}` (the app that placed it, `X-Actor-Id`) while
  the order waits for a lab or sits unaccepted (403 `FAMILY_APPS_ONLY` for others), at most 3 MOVES away from a lab the
  app chose (409 `TOO_MANY_LAB_CHANGES`; round 2, H-7: first choices and choices after a decline do not count). The
  patient's link works too. Rounds 1–2 (G-3, H-3): on an ADULT relative's order (ADULT_PATIENT_AGREED or
  LAWFUL_GUARDIAN_OF_ADULT), while the order is at the lab the holder of the order's phone chose or redeemed through the
  link, the app can neither move nor CANCEL it (409 `PHONE_HOLDER_DECIDED`); when that lab declines, releases or does
  not respond, the block lifts. An app choice texts the order's phone (ORDER_SENT with a link; "any code sent earlier
  no longer works" when one was voided). `X-Actor-Id` is required on the family app's cancel and resend too. Orders
  carry `short_ref` (G-5).
- **Keying:** a family patient record is per (app, `account_ref`, `ref`); `patient_scope` (clinic id or
  `acct:<ref>`) is on patients and orders, and `fk_orders_patient_owner` checks (patient, sender, scope) — a family
  order can never point at a clinic's or another account's record.
- **Reading:** the order detail shows `family` (relationship, minor, basis, text version) and never the critical-alert
  timeline. Results: `GET /orders/{id}/patient-results` (the patient's view, E-1); `/results` → 403
  `FAMILY_APP_PATIENT_VIEW`; downloads are current reports only; `mark-reviewed` with `X-Actor-Id`. The lab sees
  `ordered_through`, `no_doctor`, `patient_is_minor` — never the account, relationship or consent.
- **ABHA:** `GET|POST /orders/{id}/abha` for the app (`X-Actor-Id`); channel FAMILY_APP with the key and the person; the
  latest answer wins across app and link — except that on an adult relative's order, once the holder of the order's
  phone answered through the link (channel `ORDER_PHONE_LINK`, renamed from PATIENT_LINK in round 1: it proves the
  phone, not the patient), the app gets 409 `PHONE_HOLDER_DECIDED`; nothing is pushed while ABDM is off.
- **Critical results with no doctor:** the order's phone is texted the lab's message with the order's `short_ref`, a
  RESULT link (round 1, G-5: this IS the report's results text — round 2, H-6: so it says "corrected" for a correction,
  else "all your results are ready" (+ "some tests could not be done") or "some are ready; the rest will follow"), the
  lab's phone and "If you feel unwell, seek care now."; the app gets `order.critical_result`; the LAB is texted "phone the patient now". Round 1 (G-6): the NO_DOCTOR
  alert closes ONLY when the lab calls `POST /lab/orders/{id}/critical-alerts/patient-contacted` or the operator calls
  `POST /api/v1/admin/critical-alerts/{order_id}/patient-contacted {"reason": …}` (audited; round 2, H-9 reasons
  `OPERATOR_CONFIRMED_LAB_REACHED_PATIENT`, `OPERATOR_REACHED_ACCOUNT_HOLDER`, `PATIENT_CONFIRMED_CARE`; the operator
  list shows `kind`); the app's acknowledgement is `recorded_as: SEEN_IN_APP`, audited for every person, and closes
  nothing. Past `CRITICAL_ESCALATE_AFTER_MINUTES`: ONE reminder to the lab and the
  operator's list (`since` = the raise time); never "escalated", never a clinic admin. A lab without a phone contact →
  the operator's list at once.
- **Wording:** no patient text or page of an order without a doctor says "your doctor", "Dr." or "your clinic"; it
  names the app ("your health app" when the name is not safe to text).
- **Per-phone ceilings, per SENDER (NB-017, OD-4; round 1 G-1; per clinic behind an EHR, round 2 H-1):**
  `ORDERS_PER_PHONE_PER_DAY` (10 orders from one family app to one phone, cancelled ones included; 429
  `TOO_MANY_ORDERS_FOR_PHONE`; a doctor's order is never refused); `APP_TEXTS_PER_PHONE_PER_DAY` (round 2, H-4: 20 texts
  a family app's OWN actions — order link/code/"sent to", resend, lab choice, cancel — may cause to one phone; the action
  that would exceed it gets 429 `TOO_MANY_TEXTS_FOR_PHONE` before anything is stored); `PATIENT_TEXTS_PER_PHONE_PER_DAY`
  (10 texts of any kind from one sender — per clinic for an EHR — to one phone): ESSENTIAL texts always go (incl. an
  order's first results link and a critical partial result); ROUTINE ones (reminder, stall, overdue, later partial
  results, "not accepted yet") above it are held without a new link (a held reminder is event `REMINDER_HELD`, webhook
  `order.reminder_held`) and summed up in ONE morning text per (sender, clinic, phone) and India day from
  `PHONE_SUMMARY_HOUR_IST` (9, India time) — no link; each order the held texts were about by its short reference, with
  an instruction that works in its state at summary time (round 3, J-3). One summary sweep at a time; a row is stamped
  "unreadable" only when its key IS loaded and it still cannot be read; a row on a key the worker has not loaded is left
  and counted ("key not available"); any other failure is retried and stamped only after 5 attempts (J-8). Operator:
  `python -m app.cli phone-text-status` (unreadable and key-not-available counts first, then rows),
  `python -m app.cli clear-unreadable-holds (--id ID … | --key-fingerprint FP) --actor A` (OWNER credentials, audited)
  and `python -m app.cli cancelled-order-status` (digests and counts only).
- **The app's text budget (round 2 H-4, round 3 J-1/J-2):** a family app's OWN actions cause at most
  `APP_TEXTS_PER_PHONE_PER_DAY` (20) texts a day to one phone (`outgoing_messages.app_action`); an order, resend or lab
  choice above it is refused (429), a cancel never is — at the budget it goes through without its text (order event
  `TEXT_SUPPRESSED`), and the order's link then answers 410 `ORDER_CANCELLED`. A code the phone holder asks for and a
  results-link resend never count.
- **Records that cannot be rewritten (round 2, H-5, security M-1):** the service role may change a sent text only by
  delivering it, redacting it once — round 3 (security M-1): only BLANKING the body (NULL, read back as the fixed
  marker) of a delivered text that held a link, code or OTP — or re-encrypting it under the CURRENT key, from one that
  is not current (trigger + exact grants); a held-text row likewise. Every plan-05 trigger function runs with a fixed
  `search_path` (round 3, security M-2). Before `rotate-pii-keys`, the owner runs `python -m app.cli register-key-fingerprints` with
  `MIGRATION_DATABASE_URL` (the rotation refuses to start otherwise; rows stamped unreadable are skipped and reported).
- Migrations 0042–0051; a downgrade that would lose rows (family orders, texts naming their sender or clinic, key
  fingerprints, round-3 data) is refused before its first step, whatever the target — `base` included (round 3, J-7).

## What exists (plan 07, money — DONE: 3 review rounds, all fixed; 1731 tests)
Review round 3 (rulings N-1..N-6, migration 0056): the ₹1 floor (`BILLING_MIN_DUE_PAISE`) applies to the money EACH
stage chases (OVERDUE needs ≥ ₹1 past its due date, PAST_GRACE ≥ ₹1 past due + grace; texts never name less); "TDS
awaited" only for an approved lab, the current or previous India FY, a started quarter without a certificate, at most
what the lab owes (API and database), listed (`GET …/labs/{id}/tds-awaited`), cancellable by an audited cancel row
(`POST /api/v1/admin/billing/tds-awaited/{id}/cancel`, Idempotency-Key), shown as `tds_held_paise`/`tds_held_until` in
both summaries and the dues list (`billing_stage_note`); a TDS certificate names `tds_financial_year` + `tds_quarter`
and settles that quarter's hold; a payment reference is unique per (lab, MONEY/TDS class, normalised reference) — one
transfer typed under two methods or spellings is one payment; invoices must add up (lines = taxable, each tax head its
rate on it, checked at commit) and a WAIVER credit note needs `billing_mark_waiver` (which writes its audit row); an
account never starts after the current India month and the issue run reports `skipped BILLING_STARTS_LATER`; ABHA
`published_at` lies between the order's creation and now + 5 min; DELIVERED needs `delivered_at`; approvals store the
database's time; DHIS `DHIS_NETWORK_V3_COMPLIANT_FROM` (a month) replaces the yes/no; every billing text names the
support contact or "the network team" and a price list with any price needs `NETWORK_SUPPORT_PHONE` or
`NETWORK_SUPPORT_EMAIL` (409 `SUPPORT_CONTACT_MISSING`); a lab whose reminders fail is skipped and counted (`FAILED`).
Review round 2 (rulings L-1..L-8, migration 0055): a safety suspension replaces NON_PAYMENT (never the reverse: 409
`ALREADY_SUSPENDED`); overdue texts name only overdue money, one text per lab per pass; credit notes carry a
`round_off_paise` line so a write-off of everything owed leaves ₹0, and an unpaid total under `BILLING_MIN_DUE_PAISE`
never ages; invoice and credit-note numbers come from their own kind's counter (`document_counters.kind`) and a counter
moves only with its document (deferred trigger); statements are inserted only after `billing_mark_issue` (exclusive
billing lock + the month rules in the database; `billing_issue_policy` is an OWNER-only switch for test databases — never
create a row in production); a credit note reduces the invoice it names and a waiver may name any invoice of the lab,
capped by what the lab owes; UPI / bank / cheque references accept 12-digit runs (ABHA shapes refused for every method);
references were unique per lab and method (revised in round 3); per-lab billing locks; "TDS deducted, certificate awaited"
(`POST /api/v1/admin/billing/labs/{id}/tds-awaited`, Idempotency-Key; held until the quarter's TDS return is due + 30
days); DHIS `rate_category` (Category 2 for April–June 2026 while not v3 compliant; round 3: a month setting) and
`past_claim_window`; the lab summary's `prices_before_gst`, next price list and `credit_explanation`; the billing texts
name `NETWORK_SUPPORT_PHONE` / `NETWORK_SUPPORT_EMAIL` when set; billing starts only from the APPROVE decision record.
Builder rulings: R1-1..R1-34, R2-1..R2-24, R3-1..R3-23 in `.superpowers/sdd/2026-11-28-plan-07-money/progress.md`.
Owner note (PROPOSED, decisions OD7-1..OD7-11 pending; lawyer and accountant questions):
`docs/superpowers/specs/2026-11-28-amendments-money.md`. Module `app/billing/`; nothing on the order, result, list,
messaging or webhook paths imports it (a static test). **Nothing is charged:** price list v1 is ₹0 and the per-order fee
is off.
- **Who pays:** labs only. Every billing row's `lab_member_id` is a LAB (trigger); nothing points at a doctor.
- **Price lists** (`billing_price_lists`, append-only versions): `python -m app.cli load-price-list --file F --actor A
  [--dry-run]` (idempotent by content; from the current India month on; never into a billed month). The per-order fee
  needs `BILLING_PER_ORDER_FEE_ALLOWED=true` AND a list with `per_order_fee_enabled` (a database check keeps it 0
  otherwise). ABHA publications and API orders are counted, never priced. `GET /api/v1/admin/billing/price-lists`.
- **Plans:** `POST /api/v1/admin/billing/labs/{lab_id}/plan` `{plan, effective_from, trial_until, reason}` (operator,
  X-Actor-Id, **Idempotency-Key required**; whole India months; FREE when none; only an APPROVED lab — 409
  LAB_NOT_APPROVED). No feature is gated by plan in release 1. Billing starts in the India month of the lab's FIRST
  approval decision (`lab_billing_start` in SQL).
- **The usage ledger** (`usage_events`, append-only, exactly once): written by the worker's billing loop every
  `BILLING_SWEEP_SECONDS` (300) from `order_events`/`order_sends`/`orders` — ORDER_COMPLETED (the first completion,
  `results.service.first_completions`), ORDER_COMPLETED_REVERSED (that order later ended cancelled/expired/closed),
  API_ORDER_RECEIVED (API-door sends), REPORT_PUBLISHED_TO_ABHA (from plan 06's own fact `abha_publications`, written by
  `app.results.abha.record_publication` with no billing import or lock). A row for a month already on a statement rolls
  forward to the next unbilled month, `late = true`. `python -m app.cli billing-sweep`, `billing-status` (labs that do
  not reconcile, or have completions before their start month — never billed — listed with counts).
- **Statements:** `python -m app.cli billing-issue-statements --through YYYY-MM --actor A [--lab ID]
  [--allow-open-month] [--order-fee-zero]` or `POST /api/v1/admin/billing/statements/issue` — one per lab per India
  month (₹0 included), in month order from the approval month, after the month ends (`--allow-open-month` only in
  local/test); the lab is swept fully and reconciled first (repeated up to 3 times while they disagree). TAX_INVOICE
  (network GST-registered) / INVOICE (not) / STATEMENT (₹0); `NW/2627/00001`; credit notes `NWC/…`; the invoice shows
  the numeric place-of-supply code and "reverse charge: no". Refused per lab: LAB_NOT_APPROVED, GSTIN_STATE_MISMATCH,
  PRICE_LIST_MISSING (only when no price list exists at all — earlier months use the earliest list),
  PER_ORDER_FEE_NOT_ALLOWED (the operator can re-issue that lab with `--order-fee-zero` / `order_fee_zero`, audited).
  `GET …/statements`, `GET …/statements/{id}`, `POST …/statements/{id}/waive` (Idempotency-Key required; any invoice of
  the lab with money on it, capped by what it still carries AND what the lab owes; INVOICE_PAID only when the lab owes
  nothing; CGST = SGST, and a note that closes what is owed carries the missing paise on a `round_off_paise` line — a
  remainder under ₹1 is folded in; a note under ₹1 that closes nothing → WAIVER_TOO_SMALL; at most ₹100 crore typed).
- **Payments and dues:** `POST /api/v1/admin/billing/labs/{lab_id}/payments` (bank transfer/UPI/cheque/TDS_DEDUCTED +
  reference — never a phone or ABHA number; UPI/bank/cheque references as the bank shows them, 12 digits included, a
  glued "91…" one too; TDS references keep the Aadhaar check; a TDS certificate also `tds_financial_year` + `tds_quarter`;
  at most ₹100 crore; 201 new, 200 the same payment again — same lab, MONEY/TDS class and reference without spaces,
  dashes, dots, slashes or case, whatever the method — 409 that reference with another amount; a reference whose payment
  was REVERSED is free again: a re-presented cheque is a new payment); "TDS awaited" `POST|GET …/labs/{id}/tds-awaited`,
  `POST …/tds-awaited/{id}/cancel`;
  `POST …/payments/{id}/reverse` (Idempotency-Key); `GET …/dues?stage=`; `GET …/labs/{lab_id}/summary`. Payments,
  reversals, the reminder pass and the NON_PAYMENT check share one billing lock. Due after
  `BILLING_PAYMENT_TERMS_DAYS` (15), grace `BILLING_GRACE_DAYS` (30); one "statement ready" text per invoice (what is
  still due on it) and at most ONE overdue / past-grace text per lab per reminder pass, when an invoice newly reaches a
  stage, naming only the money past its due date / past due + grace (each stage needs ≥ ₹1 of its own money); every text
  names the support contact or "the network team". No online payments, no payment webhook. NON_PAYMENT suspension is refused unless `BILLING_NON_PAYMENT_SUSPENSION_ALLOWED`; even then it stops
  only NEW orders — orders already sent to the lab stay with it.
- **The lab's own view:** `/api/v1/lab/billing/summary|usage|statements|statements/{id}|payments` (LAB_ADMIN sessions
  and the lab's keys; the summary shows the plan's monthly price, the per-order fee in force and a scheduled plan change;
  credit notes carry their tax heads; reversals their reason) and `PUT …/profile` `{gstin}` (a LAB_ADMIN SESSION only —
  a key gets 403; or the operator's `PUT /api/v1/admin/billing/labs/{lab_id}/profile`; GSTIN checksum + must match the
  lab's address state, re-checked at issue).
- **DHIS report:** `GET /api/v1/admin/billing/dhis?month=YYYY-MM`, `python -m app.cli dhis-report --month YYYY-MM`
  (counts per lab and network; rules and rates are `DHIS_*` settings, defaults = NHA Corrigendum 7 of 9 Apr 2026: above
  100 a month, April – September 2026 — ENDED, so later months show counts only; ₹10 lab / ₹5 network (Category 1) from
  the month `DHIS_NETWORK_V3_COMPLIANT_FROM` (YYYY-MM, empty = not compliant); before it April–June 2026 at the Category
  2 rate (₹5 / ₹2.50, `DHIS_CATEGORY2_*`) and July–September 2026 nothing (note `NETWORK_NOT_V3_COMPLIANT`,
  `rate_category` NONE); `past_claim_window` for months over `DHIS_CLAIM_WINDOW_MONTHS` (3) back; the network's
  WASA-audit and ABDM-v3 conditions are listed on the report).
- **Supplier details:** `NETWORK_LEGAL_NAME`, `NETWORK_GSTIN` (empty = unregistered), `NETWORK_STATE`,
  `NETWORK_ADDRESS` — a non-zero document is refused while the name, state or address is missing;
  `NETWORK_SUPPORT_PHONE` / `NETWORK_SUPPORT_EMAIL` — named in every billing text, and a price list with any price is
  refused while both are empty.
- **Webhook replay (P7-25):** `POST /api/v1/members/me/webhook-deliveries/replay-failed` and
  `…/{id}/replay` (admins or the member's key; at most `WEBHOOK_MAX_REPLAYS` = 3 per delivery; audited).
- Migrations 0052 (billing), 0053 (webhook replay), 0054 (review round 1: INSERT rules on the money documents, the
  re-presented payment, `abha_publications`, TDS_DEDUCTED, webhook delivery column grants), 0055 (review round 2: counter
  kinds, the issue mark, round-off, `verified_at`, ABHA and webhook rules, `tds_awaited`) and 0056 (review round 3: the
  TDS rules and cancel rows, certificates' quarter, the reference key, invoice totals at commit, the waiver mark, account
  start, `published_at`, `delivered_at`); a downgrade below any is refused while billing records, a lab's GSTIN,
  replayed deliveries, ABHA publications, re-presented payments, round-off notes, TDS holds, shared references, TDS
  cancel rows or certificates with a quarter exist.

## What exists (plan 06 Part A, ABDM connector — DONE against a FAKE gateway: 3 review rounds, final check 2026-12-03 — 2289 passed ×2, 130 mutations all killed or proven equivalent)
Plan `docs/superpowers/plans/2026-11-28-plan-06-abdm.md`; ledger `.superpowers/sdd/2026-11-28-plan-06-abdm/progress.md`;
owner note `docs/superpowers/specs/2026-11-28-amendments-abdm.md` (§6 tested / NOT tested, §7 as built, §8–§10 the
three review rounds). All code in `app/abdm/` (FHIR builders in `app/fhir/`, which never import `app/abdm`); migrations
0057–0075. **Part B needs ABDM sandbox access — nothing here has ever talked to real ABDM; ABDM cannot start outside
local/test until Part B sets `app.config.ABDM_B8_FORMATS_CONFIRMED` (the B8 gate).**
- **Switch:** `ABDM_ENABLED=false` by default; while false nothing is queued or sent, callbacks answer 404 `ABDM_OFF`,
  the ABHA verify routes 409 `ABDM_OFF`. The worker's fifth loop (ABDM) sleeps.
- **Settings** (all in `.env.example`): `ABDM_ENVIRONMENT` (sandbox), `ABDM_GATEWAY_BASE_URL` / `ABDM_ABHA_BASE_URL`
  (overrides allowed in local/test only — the fake), `ABDM_CLIENT_ID` / `ABDM_CLIENT_SECRET`,
  `ABDM_CALLBACK_PUBLIC_BASE_URL` (https outside local/test), the callback-token settings, the owner decisions
  `ABDM_LINK_POLICY`, `ABDM_SMS_NOTIFY_POLICY`, `ABDM_DISCOVERY_POLICY`, `ABDM_LINK_QUIET_MINUTES`,
  `ABDM_WITHDRAWN_SERVE`, `ABDM_REQUIRE_LAB_DPA`, `ABDM_STRUCTURED_REPORTS`, `ABHA_CREATION_ENABLED` (true refused),
  and the ABHA-code budgets `ABHA_VERIFY_*`.
- **Linking needs a PROVEN ABHA address of the RIGHT PERSON** (C-11, tightened by rounds 1–3): an M1 check (an OTP sent
  by ABDM to the ABHA's own mobile) of the exact address, or ABDM's own login of the address in the person's ABHA app
  WITH an ABHA number ABDM verified (the order's own when it carries one; an order sent with NO ABHA is never found from
  an ABHA app — round 2, Q-15) plus the strict match and the order phone's code. Round 3 (S-1): EVERY binding compares
  ABDM's verified gender, year of birth (an age: ±1 year) and name with the order's patient (409
  `ABHA_PERSON_MISMATCH`); a patient naming their own ABHA on an order sent without one needs a KYC-backed ABHA (T-1:
  their number, or an address ABDM marks KYC-verified; else 409 `ABHA_SELF_LINK_NEEDS_KYC`). A phone code alone never
  binds. A clinic's or EHR's ABHA decision is refused (422 `ABHA_DECISION_PATIENT_ONLY`, S-2); only the patient decides.
- **Correcting an ABHA:** `PATCH /api/v1/orders/{id}/abha` (the sender; Idempotency-Key; audited) — also replaces a bound
  ABHA while nothing is linked (round 3, the old binding released); once linked, the operator's
  `POST /api/v1/admin/abdm/orders/{id}/wrong-abha` (a reason code) marks it WRONG_PATIENT: never served again, queued
  transfers cancelled, the order's ABHA free again (ABDM is not told — Part B, B12). A clinic or EHR reads its order's
  ABHA status with `GET /api/v1/orders/{id}/abha` (never the patient's answer).
- **Round 3 reliability:** a late answer to a last attempt that timed out is processed (NO_ANSWER); the callback-token
  replay store uses the database clock and a worker `clock` lane raises an operator alert on host/database clock skew;
  the inline ABHA calls share the host pause (503 `ABHA_SERVICE_UNAVAILABLE` while paused); migrations 0074–0075.
- **Review round 1 (migrations 0062–0067):** every page of a transfer re-checks the consent, agreement, binding, quiet
  period, lab and deadline under a lock, and a withdrawal cancels queued transfers; one approved lab per HFR id (409
  `HFR_ID_IN_USE`); `GET /api/v1/lab/abdm/readiness` (the lab's own view); every outgoing body in
  `app/abdm/shapes.py`; the ABDM worker runs lanes (outgoing, inbox, discovery, transfers, retention); the new
  settings are in `.env.example` ("plan 06 review round 1"). Owner note §8 lists every change and its cost.
- **Operator API** (`X-Actor-Id` required, not in the public schema): `GET /api/v1/admin/abdm/status|labs|callbacks|
  requests|linked-then-withdrawn|declined-after-link`, `PUT /api/v1/admin/abdm/labs/{id}` (hip name, DPA — audited),
  `POST /api/v1/admin/abdm/bridge/check|bridge/url`, `POST /api/v1/admin/abdm/requests/{id}/retry` (Idempotency-Key).
  Metadata only: never a name, phone, ABHA value, OTP, token or body.
- **CLI:** `python -m app.cli abdm-status` (switch, hosts, ledger counts) and `abdm-requeue-waiting --actor A` (after
  switching ABDM on: queues the waiting reports; audited; idempotent).
- **Patient / sender routes:** `POST /api/v1/patient/order/abha/verify/start|confirm`, `POST
  /api/v1/orders/{id}/abha/verify/start|confirm` (the sender only, like cancel).
- **The fake gateway** (tests only, `tests/fake_abdm`): in-process in the suite (`fake_gateway` fixture); as a
  process for the live check — `.venv/bin/python -m tests.fake_abdm.server --port 8350 --our-base-url
  http://127.0.0.1:8300/abdm --key-file <0600 file>` (127.0.0.1 only; it never contacts anything else). Live check:
  `OPERATOR_KEY=… scripts/verify/abdm-check.sh` starts the fake, an API on 8300 and a worker with ABDM on against the
  fake, and stops them (27 steps since review round 3).
- **NOT done:** Fidelius byte-for-byte against `fidelius-cli` and FHIR through the HL7 validator (both need the
  owner's permission to download the tools); anything on the ABDM sandbox.

## What exists (plan WEB — the backend additions B1–B10 the web pages need)
The web app is in `web/` (`web/README.md`); it calls only the public API. Its backend additions (owner note
`docs/superpowers/specs/2026-12-03-amendments-web.md`, PROPOSED):
- **B1a–B1d — "Text me a new link" (O-5):** `POST /api/v1/patient-links/renew {token}` (from an old link) and
  `POST /api/v1/patient-links/find {phone, short_ref}` (`/o/new`). Always `202 {"status":"ACCEPTED"}`; a link goes ONLY
  to the order's own phone through the essential text `PATIENT_NEW_LINK`, at most 2 per order per India day and 10
  minutes apart (`PATIENT_SELF_LINKS_PER_ORDER_PER_INDIA_DAY`, `PATIENT_SELF_LINK_MIN_MINUTES`), a results link only
  within 90 days of the latest report (`PATIENT_SELF_LINK_RESULTS_WINDOW_DAYS`); never anyone else's budget. Migration
  0076. The morning summary's "Lost your link?" sentence is built and switched OFF (`PHONE_SUMMARY_NEW_LINK_LINE`).
- **B2:** `GET /patient/order` names who ordered and on what basis (`ordered_by_text`, `ask_about_text`,
  `get_new_link_text`, `for_adult_relative`, `consent_basis_text`).
- **B3, B7:** count-only background routes `GET /orders/alert-counts`, `GET /lab/orders/alert-counts`,
  `GET /orders/{id}/seq`, `GET /lab/orders/{id}/seq`; the order answer gains `open_flags` and `viewer_actions`.
- **B4:** a dashboard session ends after `SESSION_IDLE_MINUTES` (30) without an ordinary request (database clock;
  migration 0077); the background routes never keep it alive.
- **B5:** `GET /api/v1/public/pincodes/{pincode}` — a lab's location from its pincode's centre (no credentials).
- **B6:** the operator's audited support view `GET /api/v1/admin/orders/{id}`, `GET /admin/texts/phone-status`,
  `GET /admin/texts/cancelled-orders?days=`, and the CLI `deactivate-operator-user`.
- **B8:** every `/api/v1` answer carries `Cache-Control: no-store`.
- **B9, B10:** the patient's results name each value's test and carry a "whose results" header; invite and key-claim
  tokens in a POST body (`/public/invites/peek|complete`, `/public/api-key-claims/peek|collect`).
- **Web code review round 2 (rulings Z-5, Z-8, Z-13, API2-10, API2-12, UX2-15; owner note "Round 2 changes"):**
  - `GET /lab/orders` rows gain `short_ref`, `critical_open`, `overdue` and `no_doctor`; the list gains `critical=true`
    and `overdue=true` filters (`false` for the opposite) — the SAME clauses as `GET /lab/orders/alert-counts`
    (`lab.open_alert_clause`, `lab.overdue_clause`), so a filter's total equals its count.
  - `GET /lab/orders/{id}` (and every lab action's answer) gains `clinic_phone`: the clinic's registered contact phone,
    ONLY while a critical alert on this lab's reports of the order is open; null otherwise and for family orders. It is
    the clinic's ONE contact given at joining — also its security contact, and for a one-doctor clinic often the
    doctor's own mobile (round 3, AA-7: the earlier "business number" wording was wrong). The doctor's LOGIN phone is
    never read (owner question OD-W11, reworded in the owner note).
  - `critical_unacknowledged` in `GET /orders` and `GET /orders/{id}` now uses the one open-alert rule: a withdrawn
    report's alert is not "unacknowledged" (as `/seq`, `?critical=true` and the counts already said). EHRs see this.
  - Self-requested links ("Text me a new link"): at most 4 per (order's sender, clinic, phone) per India day across
    orders (`PATIENT_SELF_LINKS_PER_SENDER_PHONE_PER_INDIA_DAY`; one sender never blocks another) and 6 per order in all
    (`PATIENT_SELF_LINKS_PER_ORDER_LIFETIME`); beyond them the same 202 and nothing sent. The audit row
    `order.link_self_requested` names the order's sender and clinic; `GET /admin/texts/phone-status` (and the CLI
    `phone-text-status`) gains `self_links` per (sender, India day) for the last 7 India days — counts only.
  - `PATIENT_NEW_LINK` ends "If you did not ask for it, you can still use this link; your earlier link no longer works.
    Never share it."; the morning summary no longer sends the reader to a button on a page they may not reach.
  - Invite and key-claim links are texted as `<web>/join#<token>` and `<web>/claim-key#<token>` (the fragment never
    reaches a server); `GET /api/v1/public/invites/{token}` and `GET /api/v1/public/api-key-claims/{token}` are RETIRED
    (405) — read with `POST …/peek {token}`. The POST-by-path routes stayed until round 3 (below).
- **Web code review round 3 (rulings AA-7, AA-8, AA-9; owner note §14):**
  - **Retired (API3-5):** `POST /api/v1/public/invites/{token}` and `POST /api/v1/public/api-key-claims/{token}` answer
    `405 ROUTE_RETIRED` naming the body route; the token is never read or used up. Use `POST /public/invites/complete
    {token, data}` and `POST /public/api-key-claims/collect {token, claim: true}`. Every live check and test moved.
  - **"Text me a new link" (AA-8, SEC3-3):** `renew` (the holder of an earlier link of the order) never draws on the
    per-(sender, clinic, phone) day bucket — only the per-order limits; `find` keeps every limit. Migration 0078:
    `patient_links.self_via` (RENEW / FIND) and `self_lab_member_id` (the order's lab when asked; ids only), both only on
    a self-requested link (two VALID CHECKs), a partial index for the operator's counts. The audit row
    `order.link_self_requested` also names the order's lab.
  - **Operator counts (AA-8, SEC3-4, API3-7):** `GET /admin/texts/phone-status` (and the CLI `phone-text-status`):
    `self_links` per (sender, CLINIC, India day) with `found` (through `find`); `self_link_labs` — links asked through
    `find` per (the order's lab then, India day); `self_link_phones` — phones with more self links on one India day than
    one sender's budget, across all senders (the phone's MASK, the count, how many senders). Counts and ids only.
  - **`results` in IN_TESTING (API3-3):** `GET /orders/{id}` carries the results summary also in IN_TESTING once any
    report exists (all withdrawn) — the state in which `resend-link` sends a RESULT link. EHRs see this.
- **Tested:** the backend suite (Part B modules) and the web journeys `scripts/verify/web-e2e.sh` (with `--abdm` for the
  ABDM journey against the fake gateway) — see `scripts/verify/README.md`. **NOT tested:** a real SMS provider, the
  hosting proxy and its limits, any browser other than the installed Chrome.

## Public endpoints and the proxy
These routes have no authentication and **must** be rate-limited by the reverse proxy, per client address as
the proxy itself sees it (never `X-Forwarded-For` supplied by the client), with a body-size limit:
`POST /api/v1/public/sign-up`, `POST /api/v1/public/invites/peek|complete` and
`POST /api/v1/public/api-key-claims/peek|collect` (the token in the body; the `…/{token}` path routes are retired —
GET in web review round 2, POST in round 3), `POST /api/v1/auth/otp/request`, `POST /api/v1/auth/otp/verify`,
and since plan 04A `POST /api/v1/patient-links/peek|otp|verify` (the
`/api/v1/patient/*` routes need a patient token), and since plan 04B `GET /api/v1/files/{token}` (a report download:
the short-lived token IS the credential — the proxy must also **not log the path** of `/api/v1/files/*`).
The upload route `POST /api/v1/lab/orders/{id}/report-files` needs the proxy's body limit raised to 25 MiB for that path
only. Keep `/ready` off the public proxy. The app's own limits are database-backed
and keyed on the protected destination (3 OTP requests per number per 15 minutes, 10 per day; 3 sign-ups per
destination per day; 100 public sign-ups per hour overall). No proxy exists yet (no hosting).

**Plan WEB (Part B) adds:** `POST /api/v1/patient-links/renew` and `POST /api/v1/patient-links/find` (the patient's own
"Text me a new link": always `202 {"status":"ACCEPTED"}`; a link goes only to the order's own phone, at most 2 per order
per India day, 10 minutes apart, 6 per order in all, and 4 per (sender, clinic, phone) per India day across orders —
**the proxy limit on these two is a go-live gate**, NB-022: without it anyone can make the network text a known phone), `GET /api/v1/public/pincodes/{pincode}` (a lab's location from its pincode's centre),
and `POST /api/v1/public/invites/peek|complete` and `POST /api/v1/public/api-key-claims/peek|collect` (the token in the
BODY, web review SEC-2; since web review round 2 the links are texted with the token in the URL fragment and the GET
`…/{token}` routes are retired, and since round 3 the POST `…/{token}` routes too (405); the proxy must still **not log the path** of
`/join/*`, `/claim-key/*`, `/api/v1/public/invites/*` and `/api/v1/public/api-key-claims/*` — links texted before the
change carry the path form — a go-live gate like NB-022). Every `/api/v1` answer carries `Cache-Control: no-store` (B8). Dashboard sessions end after
`SESSION_IDLE_MINUTES` (30) without a request (B4); the count-only routes `GET /api/v1/orders/alert-counts`,
`GET /api/v1/lab/orders/alert-counts` and the `…/orders/{id}/seq` routes never keep a session alive.
**Go-live gates for the web app** (plan WEB D1): the per-address limits on `POST /api/v1/patient-links/renew`,
`POST /api/v1/patient-links/find` and `GET /api/v1/public/pincodes/*`, the never-logged paths above, and the headers
and caching per path in `web/README.md` "What the hosting proxy must do".

**Plan 06 — ABDM callbacks** `POST /abdm/api/v3/*` (the nine paths in `app/abdm/operations.py` `CALLBACK_PATHS`) are
public too: ABDM's gateway posts to them. The proxy must rate-limit them per client address and cap their bodies at
**256 KB** (the app drops anything larger, `TOO_LARGE`). They answer 202 with an empty body to everything — drops and
repeats included — and 404 `ABDM_OFF` while ABDM is switched off. Callback tokens are checked as RS256 JWTs against
the configured keys (`ABDM_CALLBACK_TOKEN_VERIFY=JWT`, required outside local/test — the API refuses to start
otherwise), but binding them to ABDM's REAL keys is Part B task B8: no real report may be served before B8. Hosting
needs a stable public HTTPS address in India for them.

## Where secrets live (one folder each; every `.env` is git-ignored)
| File | Read by | Holds |
|---|---|---|
| `.env` (repository root) | docker compose → PostgreSQL, MinIO | the database's own three passwords; MinIO's root credentials and the two restricted users' keys (plan 04B) |
| `backend/.env` | API, worker, CLI | `ENVIRONMENT`, the **app-role** URL, the PII and audit-reference keys, the **restricted** MinIO user (`STORAGE_*`) |
| `backend/alembic/.env` | migrations only | the **owner-role** URL |
| `backend/tests/.env` | test suite only | the two `*_test` database URLs; the test bucket and its restricted user (`TEST_STORAGE_*`) |

Each has a `.env.example` next to it. The API and worker never see the owner URL or the database
passwords; outside local/test they refuse to start if those are in their environment.
Back up `PII_ENCRYPTION_KEY`, `PII_HMAC_KEY` and `AUDIT_REF_KEY` separately from the database.

## First-time setup
Prerequisites on the host: Docker, Python 3.12, `uv`, and for the live check `psql`, `jq` and `curl`.
```bash
for f in .env backend/.env backend/alembic/.env backend/tests/.env; do cp "$f.example" "$f"; done
# fill in every value (key commands are in backend/.env.example)
docker compose up -d postgres              # first start creates both roles and both databases
docker compose up -d minio && docker compose run --rm minio-init   # private buckets + restricted users (re-runnable)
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
.venv/bin/python -m app.cli storage-check  # MinIO reachable, ciphertext at rest, anonymous read + listing refused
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
# results: start the API with CRITICAL_ESCALATE_AFTER_MINUTES=0.5 and the worker with TIMER_SWEEP_SECONDS=5
# (environment variables of those two processes only) so the escalation step completes within a minute:
OPERATOR_KEY=... API_LOG=api.log WORKER_LOG=worker.log ../scripts/verify/results-check.sh
# family orders: the API also with ORDERS_PER_PHONE_PER_DAY=4 and APP_TEXTS_PER_PHONE_PER_DAY=6, the worker also with
# CRITICAL_ESCALATE_AFTER_MINUTES=0.5:
OPERATOR_KEY=... API_LOG=api.log WORKER_LOG=worker.log ../scripts/verify/family-check.sh
# money (plan 07): the API AND the worker also with BILLING_PER_ORDER_FEE_ALLOWED=true NETWORK_LEGAL_NAME="Order
# Network – TEST ONLY" NETWORK_GSTIN=29AAACN1234Q1Z6 NETWORK_STATE=KA NETWORK_ADDRESS="1 Test Road, Bengaluru 560034"
# NETWORK_SUPPORT_PHONE="080 4000 1234" NETWORK_SUPPORT_EMAIL=billing@example.org, the worker also with BILLING_SWEEP_SECONDS=5 (the script sets the same billing settings for its own CLI calls):
OPERATOR_KEY=... API_LOG=api.log WORKER_LOG=worker.log ../scripts/verify/money-check.sh
# ABDM (plan 06 Part A): the script starts its OWN fake gateway (8350), API (8300) and worker with ABDM on against the
# fake and stops them — run it with NO API on 8300; LOG_DIR keeps api.log/worker.log/fake.log:
OPERATOR_KEY=... LOG_DIR=/tmp/abdm-logs ../scripts/verify/abdm-check.sh
# the web app's journeys (plan WEB): the script starts its OWN API (8300), worker and web preview (5173) — with
# --abdm also the fake gateway (8350), ABDM on against it — and stops them; run it with nothing on those ports:
OPERATOR_KEY=... ../scripts/verify/web-e2e.sh
OPERATOR_KEY=... ../scripts/verify/web-e2e.sh --abdm
```
The suite also needs the local MinIO (`docker compose up -d minio` + `minio-init`): report files go to the real test
bucket, never to mocks.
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
