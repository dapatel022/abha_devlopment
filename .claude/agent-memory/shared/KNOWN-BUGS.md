# KNOWN-BUGS — open bugs in THIS project

Number entries `NB-001`, `NB-002`, … Delete an entry when it is fixed.
Design obligations for later plans are in `docs/superpowers/plans/plan-01-carry-forward.md`.

## NB-003 — Dev database leftovers (2026-11-23)
One FAILED `member.created` event from before the worker fix (`outbox-requeue --actor …` clears it) and
PENDING probe members created by reviewers ("… – TEST ONLY", "… REVIEW PROBE"); members cannot be deleted.
Harmless test data; reset the dev volume before any real data goes in.

## NB-004 — No retention jobs yet for short-lived rows (2026-11-24; plan 04A adds tables)
`otp_challenges` (5-minute codes), `outgoing_messages` (captured bodies, encrypted; since plan 04A secret-bearing bodies
are redacted after 24 h, the rows stay), `idempotency_keys` (stored answers), used/expired `member_invites`, and since
plan 04A `patient_links`, `patient_sessions`, `order_code_attempts` and DELIVERED `webhook_deliveries`, and since plan 04B
`file_links` (expired download links) and `report_files` never attached to a report (with their encrypted objects in
MinIO) grow without bound; the service role cannot delete them (by design). Report files themselves are records under
the legal hold of design §14.6: never delete one whose report exists.
Plan 04B round 1 adds: **storage objects with no row** — the upload stores the encrypted object, then writes its
`report_files` row in a fresh transaction; if that commit fails (database down at that moment) the object stays in
MinIO with no row pointing at it. Harmless (encrypted, its data key was never stored, so nobody can open it), but the
retention job must also list objects under `report-files/` with no row older than a day and remove them (as the owner
role, since the service user cannot delete).
Plan 04B round 3 (security M-4): MinIO buckets are VERSIONED (NB-015), so deleting an object leaves its earlier
versions. When a report file may be deleted at all (orphans above; the end of the legal hold), the job must delete
**every stored version** of the object (and any delete marker), or the encrypted bytes stay in storage.
Needs an owner-run retention job (with the outbox DONE-row job, plan-01 carry-forward) before real traffic.

## NB-005 — Dev database leftovers from plan 02's live check (2026-11-24, updated 2026-11-25)
Each run of `members-join-check.sh` leaves an approved test lab, a test clinic with one doctor, a test EHR app with
its claimed key and authorisation, their users, and a revoked operator key (all "… – TEST ONLY"). Seven runs so far (rounds 1–3).
Since 2026-11-25 `foundation-check.sh` also leaves an approved test app ("Foundation Check EHR – TEST ONLY") with a
revoked key, and the live check revokes its app's contact channel (step 21).
Harmless test data; reset the dev volume before real data (as NB-003).

## NB-006 — Shared host overload stalls the database (2026-11-24)
With other projects' containers running, host load reached 336–500 and even `SELECT 1` hung for over 30 minutes.
Not a code fault, but suite and live-check timings from this machine are not performance evidence.
- **2026-12-02 (plan 06 round 3):** load average 296 → 864 from software outside this project stopped the round-3
  mutation run and both full-suite runs: the Docker VM's database / MinIO clocks jumped by up to 944 s inside single
  mutants (the runner repeats any mutant whose clocks differ by > 2 s; one was repeated three times in two hours).

## NB-007 — The operator cannot refuse a held change except by suspending (2026-11-25, plan 02 review round 3)
An identity change sets the re-verification marker; since plan 04A round 1 a held webhook / ABDM client id / HFR id /
NABL number / address line 2 change sets NO marker but waits as a pending value (round 2: the operator finds both with
`GET /admin/members?needs_review=true`). The operator can APPROVE (applies the pending values) but cannot REJECT them:
REJECT works only from PENDING. Today the only way to stop a bad change is to suspend the member. Still needs a "refuse
the change" decision (clear the pending values and the marker, audited) before real members.

## NB-008 — Accepted insider risk: one trusted operator acting alone (2026-11-25, review round 3, ruling R3-2)
An operator can move a member's contact to a number they hold, confirm it, re-approve, and — after the 72-hour
cooling-off (`KEY_CLAIM_COOLDOWN_AFTER_CONTACT_CHANGE_HOURS`) — collect a new API key. The real member is warned at
its old contact twice (when the change is requested and when it completes) with "call the network if this was not
you". Accepted for the ecosystem phase (the operator is the owner). Fix in the hosting phase: a **two-person rule**
for contact changes and re-approvals.


## NB-009 — Flaky sign-in tests: the outbox mixed two clocks (2026-11-25, plan 02 review round 3) — FIXED
Runs failed nondeterministically (5, then 20 tests, all inside the `sign_in` test helper: no OTP message yet). Cause:
`outbox_events.available_at` was stamped by the Python (host) clock while the worker asks
`available_at <= now()` on the DATABASE clock (Docker VM). When the VM clock trails the host, a new event is "not yet
due"; the live worker catches up a moment later, but the tests' one-shot `run_once()` found nothing. Fixed: the
database stamps `available_at` (server default only); test `test_outbox_due_time_comes_from_the_database_clock`.
Separate from NB-006 (overload timeouts), which also struck the same evening (load 198).

## NB-010 — Pincode centroids cover only the seed area (2026-11-25, plan 03)
`pincode_centroids` holds 19 pincodes from the committed seed (real Department of Posts rows). Since review round 1
each office is judged against its own pincode (not the district). Since round 2 a load never withdraws pincodes unless
`--replace-all` is given (with a 90% guard and `--dry-run`). **Known limit:** a pincode with 1 good office and 2 bad
offices that agree with each other keeps the bad pair (the median follows the majority); a pincode known only by a
placeholder point shared with other pincodes is kept as `approximate`. Any other pincode answers
422 `PINCODE_UNKNOWN` until the full directory CSV is loaded with `load-pincodes --csv`. The data.gov.in sample API key
allows 10 rows per call and rate-limits; the full file needs a registered data.gov.in key or a manual download.

## NB-011 — Dev database leftovers from plan 03's live check (2026-11-25)
Each run of `catalogue-check.sh` leaves two approved, priced test labs near Koramangala (one key-holding, key revoked),
an approved clinic with a doctor and a shortlist entry (all "… – TEST ONLY"). Five runs on 2026-11-25 (three failed part
way while the script was being fixed; their lab B keys were revoked by hand). They appear in later lab lists for
560034; the check filters to its own labs. Reset the dev volume before real data (as NB-003/NB-005).
**2026-11-26:** the leftovers (23 labs at 560034 by then) pushed this run's lab B onto the list's second page and the
check failed at step 7; the check now asks for the list's largest page (50). Past ~50 leftover labs it will need the
dev volume reset (or a pincode per run).


## NB-012 — Dev database leftovers from plan 04A's live check (2026-11-25)
Each run of `orders-check.sh` leaves two approved, priced labs (lab B with a revoked key and a webhook URL to a port on
127.0.0.1 that is no longer listening), an approved clinic with its doctor, a staff member, an EHR app (revoked key,
webhook URL), five orders with fictional patients ("… Livecheck"), their sends, events and webhook deliveries (all
"… – TEST ONLY"). Four runs on 2026-11-25: the first stopped at step 6 (doctor not yet approved — script fixed; its two
member keys were revoked by hand through the API afterwards), the second at step 21 (the httpx log leak, since fixed),
the third and fourth passed. 2026-11-26 (review round 1): one more passing run, which also leaves a second doctor
with a DOCTOR login. Migration 0033 back-filled these orders' patient snapshots from their patient records. Round 2
(2026-11-26): three more passing runs (one stopped at step 10: 40 leftover labs at 560034 pushed lab B off the
patient's first page — the check now asks for the largest page, 50). Past ~50 labs at that pincode, reset the volume. Reset the dev
volume before real data (as NB-003/NB-005/NB-011).

## NB-013 — Webhook signing secrets rotate without overlap (2026-11-25, plan 04A ruling W-4)
A new secret replaces the old one at once; events signed in between fail the receiver's check until it stores the new
secret (they are retried, so nothing is lost, but they arrive late). A grace period with two valid signatures is a later
improvement.

## NB-014 — Dev database and MinIO leftovers from plan 04B's live check (2026-11-26)
Each run of `results-check.sh` leaves two approved labs (lab A priced, with HFR id `IN2900000017`), an approved clinic
with two doctors (one with a DOCTOR login), an EHR app (revoked key, webhook URL to a closed port on 127.0.0.1), one
COMPLETED order for a fictional patient ("Tara Resultcheck"), three reports (one superseded), their values, a critical
alert (escalated, acknowledged), an ABHA agreement WAITING_FOR_ABDM and its DONE no-op publish events, and three
encrypted objects in the `order-network-reports` bucket (plus one `storage-check` probe object per run). Three runs on
2026-11-26: the first stopped at step 2 (two helper functions missing from the script — nothing created), the second at
step 16 (a false "leak": the marker value `20711` occurred inside an event's microsecond timestamp; the markers are now
values that cannot occur in a timestamp or UUID — its EHR key was revoked through the API afterwards), the third passed.
Plan 04B review round 1: the three reviewers' own live runs against the dev stack left more of the same kind (labs,
clinics, EHR apps, orders for fictional patients, reports, encrypted objects, and a test object written twice by the
overwrite probe), plus the round-1 re-run of `results-check.sh`. None holds real data.
Plan 04B review round 2: the reviewers' live runs (a private API on 8311 and 8313, private databases they dropped) left
more test objects in the TEST bucket and one more set of "Results Check … – TEST ONLY" rows in the dev database; the
round-2 re-run of `results-check.sh` adds another. None holds real data.
Reset the dev volume and the MinIO volume before real data (as NB-003/NB-005/NB-011/NB-012).

## NB-015 — Report storage stops overwrite only in our client (2026-11-26, plan 04B review round 2, security N-3)
The service's storage user may `PutObject`; our client sends `If-None-Match: *`, so the service never replaces a file,
but the same credential used by someone else can overwrite (proven by the reviewer on the test bucket). A replaced file
is refused at download (the authenticated encryption is bound to the file's row) — a LOST file, never a silently changed
one. **Local:** `docker/minio/init.sh` now turns on bucket versioning (proven on the test bucket 2026-11-26: an
unconditional PUT by the test user answered 200, and `mc ls --versions` showed v1 "original" kept beside v2). **Open:**
the dev volume's existing objects were written before versioning (they gain versions from now on); **hosting
requirement:** keep versioning (or object lock) on the reports bucket, and a restore procedure for the operator.

## NB-016 — About 1 in 85 patient result links failed with a 500 (2026-11-26, plan 04B review round 2, data N-1) — FIXED
The patient's audit handle `patient_link:<uuid>` was scanned by the identifier guard (only a BARE uuid was exempt);
the digit groups of about 1.2 % of random UUIDs look like an Aadhaar or a mobile number. Every results view, download
and ABHA answer through such a link failed for the link's whole life, and the suite was flaky. Fixed by exempting the
server-made handle shapes by provenance (`GENERATED_HANDLE_PREFIXES`), with a property test over 20,000 UUIDs per
prefix, a pinned bad id through the real routes, and a test that lists every prefixed handle in the code.

## NB-018 — Plan 04B round 3 leftovers (2026-11-26)
- A withdrawal of a CORRECTION as WRONG_FILE/DUPLICATE restores the previous version; that version's earlier patient
  link texts are not re-sent (the patient sees it on the current link). By design (E-3); noted.
- The merged follow-up text (E-5) is sent by the worker's timer sweep (every `TIMER_SWEEP_SECONDS`), so it can arrive
  up to the sweep interval after the 10-minute window ends.
- E-2 masks withdrawn reports for the clinic side; the OPERATOR's access to a withdrawn report on a legal request is
  through the owner role and the audit (no operator results route yet — plan 07/ops).

## NB-019 — A short name can still be typed into a result value (2026-11-26, verification after round 3, ruling F-3) — ACCEPTED RISK
The patient never sees lab comments or notes (E-1), but sees result VALUES and RANGES, which may be written text.
Names cannot be detected reliably, so a written value is capped at 40 characters and a written range at 60, both still
checked for phone and Aadhaar numbers, and the API documentation and the lab's form warn that they reach the patient.
A lab can still type a short name ("Ramesh K sample") into a value. Owner accepted the risk (reversible); revisit if a
lab is seen doing it (the operator can read values under legal hold).

## NB-020 — The Docker Desktop VM clock falls up to 15 minutes behind the host (2026-11-26, verification after round 3)
Seen during the verification runs on a heavily loaded host (load average 9–44; a 20-second sleep took about 2
minutes): `docker exec order-network-minio-1 date` was 15 min 1 s behind the host (the host was right, checked against
a public server's Date header). MinIO then refuses the API's signed requests (allowed skew 15 min): downloads 503
FILE_UNAVAILABLE, uploads 503 FILE_STORAGE_UNAVAILABLE, 37 storage tests failed in one full run, and the next full run
hung (no database activity; killed). A smaller skew (2–3 min) made one live webhook check fail (the receiver accepts
signatures within 300 s). The VM clock caught up on its own within about an hour; the runs were repeated with the
clocks equal (recorded at the start and end of each run). Resyncing the VM clock by hand (a privileged container) was
refused by the permission system and was not done. NB-009 class (two clocks). Before trusting a storage or webhook
failure on this machine, compare `date -u` with `docker exec order-network-minio-1 date -u`. Hosting: NTP on every
host. Open question: storage calls under such a skew hung a test run instead of failing — a client timeout on every
storage call should be checked (not proven which call hung).
Final check (NEW-F): the storage client already times out every call (30 s, `STORAGE_TIMEOUT_SECONDS`) and fails
fast on a skew 403; the likely hang was a TEST wait with no limit (`test_plan04b_round2.py`, an `asyncio.Event`
wait). That wait and the dispatcher waits in `test_webhooks.py` are now bounded by `asyncio.wait_for`, and every
test has a hard limit (`tests/conftest.py` `_hang_guard`, standard-library faulthandler, `TEST_HANG_SECONDS`
default 300): a hang prints every stack and ends the run instead of stalling it.

## NB-017 — CLOSED 2026-11-27 by plan 05 (plan 05 DONE 2026-11-28)
Per-phone ceilings exist — per (SENDER, phone) since review round 1 (ruling G-1, DONT-DO #62):
`ORDERS_PER_PHONE_PER_DAY` (10 orders from one family app to one phone; a doctor's order is never refused; 429) and
`PATIENT_TEXTS_PER_PHONE_PER_DAY` (once one sender sent 10 texts of any kind to a phone, its routine ones are held and
summed up in one morning text per sender at 09:00 India time; essential ones always go). The owner still confirms the
values (OD-4, `docs/superpowers/specs/2026-11-27-amendments-family.md` §8).

## NB-021 — Plan 05 leftovers (2026-11-27)
- **Settings print their secrets in a traceback — FIXED in review round 1 (security M-3).** `Settings.__repr_args__`
  masks the secret settings (`config.SECRET_SETTINGS`) and any password in a URL; values are unchanged.
  `test_the_settings_repr_never_shows_a_secret`. A NEW secret setting must be added to `SECRET_SETTINGS`.
- **A member name can carry a phone number into a text — FIXED in review round 1 (security M-2).** Lab, clinic and doctor
  names in texts pass `templates.safe_name` (the plan-02 name rule AND the order-text identifier check), like app names.
- **Key rotation and a held-text row on the same day — CORRECTED (data M-6): it cannot happen from one rotation.**
  `allow_routine` updates today's row under EITHER digest (current or previous key) before inserting, so a second
  same-day row under the new key is never created while the previous key is configured. It could only happen if the
  previous key were removed before rotation reached `phone_text_holds`. (Rows are per (sender, phone, day) since G-1.)
- **The order ceiling's 24-hour window uses `orders.created_at`, which the ORM stamps from the HOST clock** (the column
  has a database default, but the model's Python default wins). A Docker VM clock minutes behind the host (NB-020)
  shifts the window by those minutes. Harmless at a 24-hour scale; make `created_at` database-stamped if it matters.
- **The morning summary in the live worker** is tested in the suite only (the live check cannot wait for 09:00 India
  time).
- **Ledger correction (data M-5):** "a FAILED lab reminder counts as the one reminder (never retried)" was wrong — a
  FAILED reminder is retried hourly (`_contacted` counts only QUEUED rows). See NB-023 for the real gap.
- **Dev database leftovers from plan 05's live checks:** members "Family Check App/Lab A/Lab B – TEST ONLY" from five
  `family-check.sh` runs (three stopped early on script issues — global counts, list paging past 20 labs, an OTP read
  race — fixed in the script), their family orders and patients. Every key the runs created
  was revoked through the API (200, then 401; the operator keys last). Reset the dev volume before real data.

## NB-022 — Per-sender ceilings still let each abusive app, and any clinic/EHR key, text a stranger (2026-11-27, plan 05 review round 1, G-1 cost; MEASURED in round 2)
Ceilings are per (sender, phone) — per (EHR, clinic, phone) for an EHR's orders (round 2, H-1) — so one sender never
blocks another (security C-1). **Measured in round 2 (security I-4):** round 1's text "up to 10 texts a day per app" was
wrong (a spray of orders, resends and cancels caused 26). Since round 2 (H-4) one family app's OWN actions may cause at
most `APP_TEXTS_PER_PHONE_PER_DAY` = 20 texts a day to one phone — measured 20 (14 links and resends + 6 "cancelled")
by `test_a_family_app_cannot_cause_more_than_20_non_result_texts_to_one_phone_a_day` and a probe — plus the texts labs,
timers or results cause on those orders; every other approved app can do as much. **Round 3 (J-1, J-2):** the 20 stays
absolute, but a CANCEL is never refused — at the budget it goes through without its "cancelled" text (order event
TEXT_SUPPRESSED); only texts MARKED as the app's own action count (`outgoing_messages.app_action`): a code the phone
holder asks for and a results-link resend never count; measured again by
`test_a_family_app_causes_at_most_20_texts_to_one_phone_whatever_it_does` (exactly 20). A clinic or EHR key has NO per-phone
limit (G-1: doctor orders are never refused): 25 orders to one phone = 25 texts (measured). The operator sees
cancellations per (sender, phone digest) (`cancelled-order-status`) but nothing alerts. **Before real use:** a per-key
rate limit at the proxy for EVERY key kind (apps, clinics, EHRs), an operator alert on many orders or cancellations per
(sender, phone), and the owner/lawyer question Q-R1 (an adult relative's order on the relative's own phone).
**Plan WEB (2026-12-03) adds public routes that text a phone or answer anyone:** `POST /api/v1/patient-links/renew` and
`/find` ("Text me a new link" — a link goes only to the order's own phone, at most 2 per order per India day and 10
minutes apart, the answer always `202 ACCEPTED`; anyone who knows a phone number and an order reference can make the
network text that phone that often) and `GET /api/v1/public/pincodes/{pincode}` (no credentials). **Go-live gate:** a
per-address proxy limit on all three, and on `/patient-links/peek|otp|verify` as before; the timing difference of
renew/find is NB-034 (c).

## NB-023 — A critical alert never learns that a QUEUED text was not delivered (2026-11-27, plan 05 review round 1, data M-5/M-6)
Critical-alert contacts record QUEUED (the outbox row was written) or FAILED (queuing raised). A text that was queued
but then never delivered by the SMS provider (rejected number, DLT block, provider outage) still counts as "the lab was
texted" / "the doctor was texted": the NO_DOCTOR lab reminder is not repeated and a doctor alert is not re-escalated for
it. Today only local capture exists, so nothing fails after queuing. **Before a real SMS provider:** delivery receipts
(or the outbox's own FAILED events) must flow back to `critical_alert_contacts`, and an undelivered critical text must
count as not reached (DONT-DO #48).

## NB-024 — Older rows the round-1 checks do not cover (2026-11-27, plan 05 review round 1; updated round 2)
Migration 0047 added two CHECKs as NOT VALID (enforced on new AND UPDATED rows): only the LAB or the OPERATOR closes a
NO_DOCTOR alert (`ck_critical_alerts_role_kind`), and every patient order/result text names its sender. The second one
broke the worker on the dev database (the redaction of pre-0047 patient texts failed every sweep, found by the live
check): migration 0048 replaced it with a BEFORE INSERT trigger — only NEW patient texts must name their sender.
**Round 2 (data M-5):** 0049 VALIDATES `ck_critical_alerts_role_kind` (0 violating rows on dev and test; the migration
refuses with "reset the dev volume" if one exists). **Round 2 (H-5):** older patient texts without a sender stay as
they are and can still be delivered and redacted under the new UPDATE trigger, but can no longer be given a sender,
another time or another template. **Round 2 (H-1, H-2):** 0049 fills in the clinic on older texts of CLINIC senders
(older EHR texts keep NULL: for 24 hours after the migration they count in the EHR's no-clinic bucket) and each family
patient's relationship from its first order (it refuses if a patient had two relationships or an account two SELF
patients: 0 on dev). Older unsent `phone_text_holds` rows (no sender is known) were stamped as summarised by 0047. Reset
the dev volume before real data (as NB-021 already says).

## NB-025 — Plan 05 review round 2 leftovers (2026-11-28)
- **Key rotation has one more step (security M-1, S-2).** The database accepts a rotated held text or sent text only to
  the key fingerprint the OWNER registered as CURRENT (and only from one that is not): before `rotate-pii-keys`, run
  `python -m app.cli register-key-fingerprints` with the owner credentials (`MIGRATION_DATABASE_URL`) — it registers the
  previous keys and marks the current ones current. `rotate-pii-keys` refuses to start until both target fingerprints
  are registered as current (nothing converted). Not yet written into an operator runbook (no runbook exists; the procedure is in
  `app/security/rotation.py`).
- **Unreadable held texts stay on the old key (data M-2).** Rotation skips and reports rows the summary sweep stamped
  unreadable; `--verify` lists them apart. Retiring the old key makes them unreadable for good — they already are (never
  summed up, never sent). Delete them with the owner role if a clean table matters (no retention job, NB-004).
- **No operator route to correct a family member's relationship (H-2).** An app that mislabelled someone must use a new
  patient reference; owner question Q-R6 (recommended: yes, audited).
- **A row still on the OLD key during a rotation window can be redirected by a compromised service role (S-2, residual).**
  Since 0050 a protected value changes only TO the current key fingerprint and only FROM one that is not current, so a
  row on the current key is frozen. But a held text or sent text still on the previous key (after the keys changed,
  before `rotate-pii-keys` reached it) can be moved ONCE to the current key with another row's encrypted phone and
  digest. **Full fix (carry-forward):** bind each ciphertext to its row (AEAD associated data = table + row id), so a
  ciphertext copied to another row does not decrypt. Keep rotation windows short.
- **The unreadable-hold mark (`app.unreadable_hold`, data M-6) and the key-fingerprint rule (security M-1) are guards
  against ACCIDENTS, not against a compromised service role** (round 3, spec M-4 / security M-3 / data M-5: earlier text
  wrongly called it the "seen in the app" mark): the service role can set the transaction-local mark itself, and a
  fingerprint the owner registered can be used by any process holding the new key — the database cannot verify a
  decryption failed or which key encrypted a value. A compromised service role could silence a phone's morning summary;
  since round 3 (J-8) the owner can clear such stamps (`clear-unreadable-holds`, audited).
- **Dev database leftovers from round 2's live checks:** more "Family Check App/App B/Lab A/Lab B/Clinic – TEST ONLY"
  members, their family orders, patients, holds and texts (every key revoked through the API, 200 then 401).

## NB-026 — Plan 05 review round 3 leftovers (2026-11-28)
- **Spelled-out phone numbers in names (security M-4, accepted, no code).** `safe_name` counts digits, not words: "Lab
  nine eight seven six…" or "Lab 98765 OlOlZ" is texted. Lab, clinic and app names come from joining and are approved
  by the operator, who sees the name; doctor names come from the clinic (its own patients only). **Operator duty:**
  refuse a name that spells or disguises a number (owner note §13, round-3 minors).
- **A fresh account reference makes anyone "SELF" (security M-5, residual).** H-2 freezes the relationship within one
  (app, account); a user who opens a second account in the app can order a pregnancy test or PSA "for themself" in a
  relative's name (the sample still needs that person at the lab). The real protection is the lawyer's answer to
  Q-R1/OD-2.
- **Several timer workers (J-8).** The summary sweep is safe with several workers (one sweep at a time, an advisory
  lock), but the other timers have no leader lock: run ONE timer worker per deployment until one exists.
- **A summary may be one sweep interval late per retry (J-8):** a group whose summary failed is retried by the next
  sweeps (given up and stamped after 5 failed attempts, reported); a row on a key the worker has not loaded is never
  stamped, logged at ERROR each sweep ("key not available") and counted by `phone-text-status` until the key is set.
- **The critical text in UCS-2 (J-6):** measured at most 3 SMS segments (GSM-7) for every report state with the longest
  allowed lab name and a 40-character web address; a lab name with any non-GSM character (e.g. Hindi) makes the whole
  text UCS-2 (67 characters a segment): measured 5 to 7 segments (an 8- or 60-character Hindi name). No fix planned before DLT template registration.
- **No operator cancel (J-5, Q-R10):** the operator cannot cancel an order today (no route); owner question Q-R10,
  carry-forward item.
- **Unlimited back-and-forth on SELF and child orders (data M-4, accepted):** the app and the link may change the lab
  without limit on the account holder's own or a child's order (no texts; one family); each move costs the labs a
  webhook/event.
- **A link to a CANCELLED order now says so (J-1):** a still-valid CHOICE link of a cancelled order answers 410
  `ORDER_CANCELLED` at peek (no order detail) instead of the uniform 404 — the holder learns the order was cancelled
  even when the app's cancel sent no text. Unknown, expired and revoked links keep the uniform answer.

## NB-027 — Plan 07 leftovers (2026-11-28)
- **DHIS report is empty until plan 06 publishes**, and it cannot tell KYC-verified ABHAs (the only ones Corrigendum 7
  pays for) from others: it counts every publication. Advisory only — NHA's own count pays. Review round 1: the rules
  are Corrigendum 7 (9 Apr 2026, Apr – Sep 2026, ₹10 lab / ₹5 network); both known windows have ENDED, so every month
  from October 2026 shows counts only until a new notice is configured; the network's WASA-audit and ABDM-v3 conditions
  are listed on the report, never checked.
- **Dev database leftovers from `money-check.sh`:** "Money Check Lab A/Lab B/Clinic/EHR – TEST ONLY" members, their
  orders, a price list v2 with TEST ONLY prices (effective the month of the run), plans, statements and invoices numbered
  in the dev `NW/…` series, a payment and its reversal, a waiver credit note, billing reminders. Harmless test data; the
  billing rows block a downgrade below 0052 (by design) — reset the dev volume before real data (as NB-003).
- **No operator route to change a lab's billing start month** (an approval time corrected later does not move it): a
  new plan assignment or a waiver is the remedy.

## NB-028 — Plan 07 review round 1 leftovers (2026-11-28; the `verified_at` item CLOSED in review round 2)
- ~~The service role can UPDATE `members.verified_at`~~ — **closed (review round 2, security M-1):** billing starts only
  from the APPROVE decision record (migration 0055 wrote one for every approved lab without it, dated by its approval
  time), and a trigger lets the service role set `verified_at` only to the present (never moved or cleared).
- **A capped USAGE_REVERSAL credit note on an invoice that was already PAID** still credits the lab (waivers cannot:
  `INVOICE_PAID` / the lab-debt cap): the lab's balance goes below zero and nothing refunds it. Rare (a completion
  billed, paid, then reversed); the balance is used against later invoices and the lab's summary now explains it
  ("credit from credit note …", spec M-7). Owner decision with Q-W1.
- **No operator route to replay a webhook delivery** after its 3 member replays (spec M-6): the message tells the member
  to read the order through the API. Carry-forward for plan WEB / operations.
- **K-1 is tested in the suite only**: a lab past grace cannot be produced live (the database clock cannot move).
- **Dev database leftovers from the round-1 money-check run:** a second payment row with the run's reference
  (`occurrence` 2) — harmless test data; it blocks a downgrade below 0054 (by design).
- **`members-join-check.sh` leaves the EHR app key it creates ACTIVE** (it never revokes it; seen in the round-1 live
  run, revoked by hand: 200, confirmed inactive by SQL — the raw key is never printed, so no 401 probe). Pre-existing;
  the script should revoke it in its last step as money-check does.

## NB-029 — Plan 07 review round 2 leftovers (2026-11-28)
- **What a compromised service login can still do (MEASURED in review round 3 — the round-2 line "a ₹0 statement for
  the next month" understated it; security I-4):** by running the code's own steps with plausible arguments it can
  (1) issue a statement for a lab's NEXT unbilled month with invented lines — any quantity, any unit price, tax rates
  of its choosing (each head computed correctly) — so ANY total, with NO audit row; (2) in that same transaction a
  USAGE_REVERSAL credit note on any invoice of that lab up to what the invoice still carries, with NO audit row; (3) a
  WAIVER credit note on any invoice up to what it still carries — always WITH an audit row (written by the database's
  `billing_mark_waiver`), naming whatever actor it typed; (4) payments, reversals, TDS holds and cancels as the operator.
  Refused since round 3: an invoice whose lines do not add up to its taxable value or whose heads are not their rates on
  it (probe M10, checked at commit), and a waiver credit note written without the waiver step (probe F9). Refused since
  round 2: a bare INSERT, a later month, a month after the current one, another lab's usage. Remedy: a separate issuing
  login when hosting is designed (owner Q-S2); a "documents without an audit row" listing is not built (carry-forward).
- **The database does not know the configured webhook attempt limit** (`WEBHOOK_MAX_ATTEMPTS` is a setting; the suite
  lowers it to 2): it lets PENDING → FAILED only after one recorded failed attempt. A compromised service login could mark
  such a row FAILED early, which unlocks the member's own replays (at most 3; security M-4 ruling R2-10).
- ~~TDS certificates are matched to "certificate awaited" records by time~~ — **closed (review round 3, data M-1):** a
  certificate names its financial year and quarter and settles that quarter's holds only; TDS payments recorded before
  0056 carry no quarter and settle nothing (dev data).
- **One suspension reason at a time:** after a complaint replaced non-payment and is lifted, the lab is active again even
  if it still owes (L-1 ruling R2-1; owner Q-5).
- ~~A 12-digit UPI / bank reference that is also a +91 mobile number shape is refused~~ — **closed (review round 3, spec
  M-6):** a glued 12-digit "91…" bank reference is accepted; and since N-4 one reference typed with different
  separators, case or method is ONE payment for a lab. Still open: the same transfer recorded under two DIFFERENT
  references (its UTR once, its RRN once) is two payments (Q-2's digest alternative is open).
- **Dev database leftovers from the round-2 money-check run:** lab B's UPI payment `412345678902`, a ₹200.00 waiver
  credit note, a COMPLAINT suspension and its lifting; the decision records written by migration 0055 for approved dev
  labs without one (`actor_user_id` `migration:0055`). Harmless test data.

## NB-030 — Plan 07 review round 3 leftovers (2026-11-28)
- **Two TDS holds can together exceed the lab's debt:** each "TDS awaited" is checked against the whole debt on its own
  (API and database); both are listed and cancellable. The accountant may want a tighter cap (Q-A13 / Q-S4).
- **Rupee-rounding shortfalls that build up past ₹1 are chased** (they are real debt; N-1 floors each stage at ₹1): the
  data reviewer measured a punctual round-rupee payer past grace for ₹3.28 by day 136 — owner Q-6 (a larger minimum
  before a non-payment suspension) and accountant Q-A16 (round invoice totals).
- **No payment-details setting:** the statement text and the lab's view name whom to contact, not the network's bank /
  UPI details (spec reviewer M-7, owner Q-7; carry-forward).
- **Older TDS certificates carry no quarter:** `TDS_DEDUCTED` payments recorded before migration 0056 settle no hold.
- **The waiver's audit row is written by the database function** (`billing_mark_waiver`), not by `record_for`: the
  Python audit validation runs first (same schema), but a future change to the audit row's shape must change both.
- **Dev database leftovers from the round-3 money-check run:** a TDS hold and its cancel row on "Money Check Lab A", a
  third occurrence of the run's payment reference, lab B's 2029-shaped UPI payment and a ₹9.9-crore payment, each
  reversed, an OPERATOR_REVIEW → COMPLAINT suspension change and its lifting. Harmless test data; the cancel row blocks a
  downgrade below 0056 (by design).

## NB-031 — Plan 06 Part A leftovers (2026-11-29; BUILT against a fake gateway only) — the duplicate-HFR item CLOSED in review round 1; the rest stays open (each is Part B work or an owner step)
- **Forged-callback residual until B8 (P6-6):** callback tokens are verified as RS256 JWTs against CONFIGURED keys; ABDM's
  real issuer, audience and keys (or JWKS) are unknown until NHA answers Q3. Consent-artefact signatures ARE verified
  (round 2, Q-14) against configured keys, in OUR reading of the format (RS256 over the canonical consentDetail) —
  unconfirmed until B8. No real report may be served before B8 (a code gate: `ABDM_B8_FORMATS_CONFIRMED`).
- **Every ABDM message shape is UNCONFIRMED** until Part B: the fixtures under `backend/tests/fake_abdm/fixtures/` were
  written from the research (each carries `_source`); error codes ABDM-1010 / ABDM-1011 (no match / link refused) and
  our own refusal codes on `hip/on-request` are guesses; the checksum encoding (MD5 hex), the page limit (4 MB),
  `dataEraseAt` as the expiry, the `T-token` header name, the production ABHA host — all B1–B7.
- **Fidelius byte-for-byte and the HL7 FHIR validator: NOT run** (need the owner's permission to download the tools).
- ~~**Duplicate HFR ids across labs**~~ **CLOSED 2026-11-29 (review round 1, P-5):** `uq_members_lab_hfr_id` (0065) —
  one approved LAB per HFR id; approval answers 409 `HFR_ID_IN_USE`; the dev duplicates (30 + 22 live-check labs) were
  released by the migration, the earliest-approved lab keeping each id, one audit row per release; `served_facility`
  is unique (`scalar_one_or_none`, no LIMIT 1).
- **Dev leftovers:** every `abdm-check.sh` run leaves its test labs, clinic, app, orders, ABDM ledger rows, care
  contexts, consent artefacts and transfers in the dev database (like the other live checks); the 0057 downgrade is
  refused while they exist (reset the dev volume to go below 0057).
- **Restart of a transfer** re-pushes from page 1 with a fresh key: an HIU may receive a page twice (B5).
- **AUTO_UNLESS_DECLINED** links never-asked orders without a publication row (plan 07's rule needs an AGREED answer):
  usage/DHIS undercount under that setting (ledger A9-3).
- **Review round 1 additions (2026-11-29):** (a) the per-address limits (failed callbacks, DISCOVER per ABHA address)
  live in each worker/API PROCESS — two processes double them (a shared store belongs with hosting); (b) the strict
  discovery match and C-13 rely on ABDM sending a verified mobile and, for orders carrying a number, a verified ABHA
  number in DISCOVER — UNCONFIRMED until the sandbox (B6); (c) consent frequency is recorded but enforced only behind
  `ABDM_ENFORCE_CONSENT_FREQUENCY` (default off, B5); (d) one report per page with a fresh key: B5 must confirm HIUs
  accept per-page key material; (e) the DHIS report does not filter KYC-verified ABHAs (spec M-6, carried forward);
  (f) orders' `created_at` is the HOST clock while ABDM/billing facts use the DATABASE clock: the publication rule now
  allows 5 minutes of skew both ways (0067, DONT-DO #104); other host-vs-database comparisons were not audited;
  (g) ~~an order re-verified to a DIFFERENT ABHA address asks ABDM for a link token on every later publish~~ **CLOSED
  2026-12-01 (review round 2, data M-2):** the token is stored under the address it was requested for; whether a
  re-bound order should re-link or stay put is still Part B's question.
- **Review round 2 additions (2026-12-01):** (h) **ABDM cannot start outside local/test at all** until Part B sets
  `app.config.ABDM_B8_FORMATS_CONFIRMED` after confirming ABDM's token claims, the consent-artefact signature format
  (ours: RS256 over the canonical `consentDetail` JSON — a guess) and whether a token is issued PER CALLBACK (the replay
  store assumes so; a token shared by several callbacks would drop genuine ones as TOKEN_REPLAYED); (i) a transfer page
  whose report was withdrawn mid-transfer is skipped — the HIU holds pages announced with a higher pageCount (B5: how
  HIUs treat a missing page); (j) discovery binds an unbound order only with ABDM's VERIFIED ABHA number in the DISCOVER
  (Q-15) — if ABDM's real DISCOVER carries none, no unbound order is ever found from an ABHA app (patients use the
  results page); (k) the per-process limits (failed callback posts per address, DISCOVER per ABHA address) multiply
  with API / worker processes — the proxy's limit is the real line (hosting checklist); (l) `orders.created_at` is the
  HOST clock (0067's ±5-minute band stays; carry-forward: write it from the database clock and audit the other
  host-vs-database comparisons); (m) the name rule for ABHA-app discovery (R2-7) never matches a surname-first spelling;
  (n) the patient's own ABHA on an order sent without one binds only when ABDM's verified name, gender and year of birth
  are the order's (R2-11) — the STRICT rule (R2-32): ANY extra or reordered name word refuses (an Aadhaar middle name
  the clinic did not type, "Meena Kumari Test" vs "Meena Test"); the clinic's PATCH adding the ABHA number is the remedy
  (then the relaxed rule applies) — spec M-5, round 3. (o) (Q-18 residual) a forged GRANTED with a valid ABDM token, sent BEFORE
  ABDM's genuine GRANTED for the same consent id, is stored unverified and the genuine one then does nothing (the insert
  keeps the first) — nothing is served either way; B8 decides whether an unverified artefact should be replaced by a
  verified one; (p) (Q-19) if ABDM's real profile masks the mobile, every self-named ABHA on an age-only order is
  refused (409 ABHA_SELF_LINK_NEEDS_DOB; the sender adds the ABHA).
- **Review round 3 additions (2026-12-02):** (q) S-1: every binding compares ABDM's verified details with the order's
  patient — a clinic's typo in the patient's NAME, GENDER, BIRTH DATE or AGE blocks every ABHA binding of that order,
  and no route corrects those fields (only the ABHA): the clinic cancels and re-orders (an owner question, §10 of the
  owner note); (r) T-1: the KYC flag of the PHR (ABHA-address) login profile is read as `kycVerified` — UNCONFIRMED (B8
  item e); if the real field differs, every patient-named ABHA ADDRESS is refused (the safe side; the number route
  works); (s) S-1: the operator's wrong-ABHA mark changes OUR side only — ABDM is not told (B12; the wrong person's ABHA
  app keeps listing the bland display); (t) security M-5: a callback token is single-use for whoever presents it first
  — a genuine ABDM re-delivery under a NEW request id is dropped TOKEN_REPLAYED (B8 item f); (u) security M-10 first
  half: a stolen SERVICE login could still insert a discovery match the 0069 trigger cannot tie to the DISCOVER's
  offered address, and seed replay-store rows within the 3-hour window (rows further out are refused, 0075) — both
  need the service role's password; (v) the clock alarm writes audit rows (one per episode) but texts nobody: the
  operator must watch `GET /api/v1/admin/abdm/status` (`clock_skew`) until hosting wires an alert.

## NB-032 — Live checks left member API keys active on dev (found 2026-12-02, plan 06 review round 2 cleanup) — CLOSED in review round 3 (spec M-4, security M-8)
- **What (corrected, spec M-4):** the owner SQL counted **22** active member keys left by earlier live checks
  (2026-11-25..28), not 12: `ehr production` 12 (members-join, which never revoked its key), `ehr` 6 and `lis` 4 (older
  runs of orders/results/money/abdm and catalogue/orders that stopped before their clean-up step). The keys are stored
  hashed and nobody holds the raw values — but an active credential is a door (DONT-DO #58).
- **Done (round 3):** `members-join-check.sh` now revokes its EHR key as its last step (200, then 401);
  `scripts/dev/revoke-stale-live-check-keys.sql` (owner, dev only, refuses any non-TEST-ONLY member, skips keys younger
  than an hour) revoked the stale keys with one `api_key.revoked` audit row each (actor SYSTEM
  `owner:housekeeping-NB-032`) — run and counts in the plan-06 ledger (round 3).
- **Still true (2026-12-02):** a live check that FAILS before its own clean-up step leaves its keys active (this
  round's first live pass left 4: three abdm-check `ehr` keys and one family-check `family` key). The builder revoked
  them and its own operator key through the API (5 × 200, the operator key then 401, 5 `api_key.revoked` audit rows);
  only the owner's `bootstrap` key is active. Anyone re-running a failed check: run the owner SQL afterwards.

## NB-033 — Keyed "decide later" code digests are not re-keyed by the key rotation (found 2026-12-02, plan 06 review round 3, data M-2 coverage test)
- **What:** `orders.code_digest` and `order_code_attempts.code_digest` are HMAC digests with no ciphertext beside them;
  `rotate-pii-keys` moves the row's fingerprint but cannot re-key the digest. Look-ups try every configured key, so a
  live code keeps working until the PREVIOUS key is retired; after that, a code issued before the rotation stops
  matching at the lab counter (the patient's link still works and can issue a new code).
- **Listed** in `app/security/rotation.py` `DIGESTS_NOT_ROTATED` (the coverage test fails on any NEW unlisted keyed
  digest). **Open:** retire the previous key only after the longest choice window (or store the code encrypted).

## NB-034 — Web plan: what is NOT protected yet (2026-12-03, plan WEB; owner decisions OD-W7, OD-W8, OD-W10, W-3)
- **(a) OD-W7 — no step-up for dangerous admin acts:** a signed-in clinic or lab ADMIN creates an API key, invites an
  admin, rotates the webhook secret or asks for a contact change with no fresh code and no text to the other admins. A
  stolen admin session (an unlocked shared computer within 15 idle minutes) can do all of it. Not built — owner decision.
- **(b) OD-W8 — operator sessions:** the operator has the same 15/30-minute idle limits as everyone, and no fresh code
  before approve, suspend, waive or the wrong-ABHA mark. Not built — owner decision.
- **(c) Self-link timing (W-3, measured in Part B):** `renew` and `find` answer the same bytes for a hit and a miss,
  but a hit takes about 8 ms longer (median 11.3 ms against 2.9–3.1 ms locally), so a caller who times them can tell
  whether a phone number and order reference can get a link now. Accepted; the proxy's per-address limit (NB-022)
  keeps probing slow; moving the send to the worker would remove it (not built).
- **(d) OD-W10:** a report PDF already open in another tab stays visible after an idle sign-out (the browser owns
  that tab; its download link expires after 5 minutes). Documented in `web/README.md`; accept or not.
- **(e) A new patient link opened in the SAME tab (found by the first live run, 2026-12-04):** a tab already on `/o`
  that is sent to `/o#onp_<new>` changes only the fragment — the browser does not load the page again and the app keeps
  showing what it showed (it reads the link only when the page loads). A link tapped in an SMS app opens a new tab
  (as the journey now does) or reloads; a reload of the tab also works. Fix (not built): react to `hashchange` on `/o`
  like a fresh arrival.

- **(f) SEC2-2 (web review round 2), ACCEPTED as ruled for B1c:** `find` issues a new link even while the order's link
  is live, which ends the patient's open visit on the old link. Since round 2 (Z-13) it is bounded: 2 per order per India
  day, 6 per order in all, 4 per (sender, clinic, phone) per India day across orders, each audited with the order's
  sender, and counted per sender per day on the operator's text-status page. Anyone holding the phone and the reference
  can still do it within those limits.
- **(g) Web review round 3 (AA-8, SEC3-3/SEC3-4) — residual:** `renew` (the patient's own old link) no longer draws on
  the per-(sender, clinic, phone) day bucket, but an order's party can still use up the ORDER's own limits with `find`
  (2 per India day, 6 in all): after 6 `find` calls on an order, the patient's `renew` sends nothing for that order (the
  clinic or app can still resend; a suspended family app cannot — the patient must ask the operator). A per-door lifetime
  count (RENEW's own allowance) would close it; not built (the ruling kept the per-order limits shared). The operator now
  sees `find` per sender, clinic and lab and phones swept across senders (counts only) — but nothing ALARMS: a person
  must look at the texts page. A network-wide daily ceiling on `PATIENT_NEW_LINK` with an alert is not built.
- **(h) Web review round 3 (AA-6) — what jsdom cannot prove:** the page is hidden synchronously on `pagehide`
  (persisted) and a shown key is dropped with `flushSync`; a real browser's back/forward cache was NOT exercised (the
  journeys never press Back). Chrome's back-gesture preview and tab thumbnails were not checked.

## NB-035 — Dev database leftovers from the web journeys (2026-12-03, plan WEB D1)
Each `web-e2e.sh` run leaves on the dev database (and MinIO): its test clinics, labs (with HFR ids), family and EHR
apps (keys revoked, sessions signed out — teardown checks 200 then 401), orders, reports and their encrypted PDFs, texts
in the local capture, audit and outbox rows, and the run's operator person (deactivated: memberships revoked, sessions
ended, checked 401). `suspended.spec.ts` lifts both suspensions it made. **`--abdm` adds:** ABDM lab profiles (HIP
name, DPA), care contexts and publications, one WRONG_PATIENT withdrawal and one wrong-ABHA mark, abdm_requests rows,
and the operator's bridge check marks EARLIER runs' labs as not linked to the bridge (the fake lists only this run's
lab) — harmless on dev (they are test labs), never run against a real environment. Names, phones and ABHA numbers are
fictional and fresh per run. Clean with the rest of the dev volume before real data (NB-021).

