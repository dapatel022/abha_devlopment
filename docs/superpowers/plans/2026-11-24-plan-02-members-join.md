# Plan 02 — Members Join: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Clinics, labs and apps can join the network through an invite link, a nomination by another member, or a
public sign-up; complete their India-specific profile; be verified by the operator with evidence; and staff can sign
in to dashboards by phone OTP. The live "can receive orders" (labs) and "sendable" (clinics, doctors, apps) answers
are computed fresh from the stored facts, ready for plans 03–04.

**Architecture:** Same single FastAPI service (`backend/`). New modules: `app/payloads.py` (typed audit/outbox
payloads), `app/idempotency.py`, `app/security/contacts.py` (protected phone/email values), `app/messaging/`
(local-capture adapter behind the outbox), `app/joining/` (invite links, sign-up, nominations, staff invites),
`app/people/` (users, memberships, OTP, sessions), `app/members/eligibility.py` (can-receive / sendable),
`app/members/authorisations.py` (app acts for clinic). Dashboard sessions become a second door in
`app/auth/deps.py`, next to API keys. Copy, never import, from `../online-clinic/pharmacy-network-service`
(invite/peek/consume token flow, two independent verification gates, evidence-required approval) and
`../online-clinic/abha-identity-service/scripts/rotate_keys.py`.

**Tech Stack:** unchanged from plan 01 (Python 3.12, FastAPI 0.165, SQLAlchemy 2 async + asyncpg, Alembic,
pydantic 2, cryptography, pytest against real PostgreSQL 16). No new dependencies.

**Spec:** `docs/superpowers/specs/2026-11-23-lab-order-network-design.md` §12 step 2 (read §2, §4.3–4.4, §7, §8.3–8.4,
§9.2, §10). Binding rulings: `docs/superpowers/plans/release-1-progress.md` R-01, R-02. Binding obligations:
`docs/superpowers/plans/plan-01-carry-forward.md` "Obligations for plan 02".

## Global Constraints

- Everything in plan 01's Global Constraints still holds (UTC-aware times, app role `network_app`, migrations as
  `network_owner`, scope from the authenticated credential only, error envelope, literal routes before `/{id}`,
  real PostgreSQL in tests, `DbSession` alias only, `describe_exception()` only, route templates in logs).
- Migrations continue from `0007`; one migration per task that needs one (`0008`…).
- **Status split:** `verification_status` ∈ {PENDING, APPROVED, REJECTED}; suspension is separate
  (`suspended_at`); the old `members.status` column is removed.
- **R-01:** suspension stops NEW business only. **R-02:** PENDING members see and complete only their own profile and
  evidence. REJECTED members are refused everywhere.
- Invite links: single-use, **14 days**, only the SHA-256 of the token stored; GET shows details without consuming;
  submitting confirms the contact channel. **An operator can never confirm a channel** (no route sets it; the token
  never appears in any API response — only in the captured message).
- Phone numbers and email addresses are stored **protected**: keyed digest (lookups) + Fernet ciphertext (display)
  + mask + `hmac_key_fp`/`enc_key_fp` per row. Never plain. Never in logs, audit rows or outbox payloads.
- Audit `detail` and outbox `payload` are validated against a **registered typed schema** per action/event type
  (`extra="forbid"`); an unregistered action/type is refused. The regex guard remains a backstop on values.
- Professional/facility identifiers (HPR, HFR, council registration, NABL) are stored as fields and **never** appear in
  audit or outbox payloads.
- OTPs: 6 digits, stored only as an HMAC, **5 minutes**, **5 attempts**, single use; sessions: opaque `ons_` tokens,
  SHA-256 at rest, **12 hours**, revocable. OTPs, tokens, phone numbers never logged.
- Messages (OTP, invites) leave only through the messaging adapter; in this phase it **captures locally** (table
  `outgoing_messages`, body encrypted); nothing leaves the machine.
- Public (unauthenticated) endpoints need proxy rate limits; the app adds only database-backed limits keyed on the
  protected destination digest (never a forwarded header).
- Commits are allowed for this plan (owner, 2026-11-24). Messages end with the two attribution lines.

## Review Focus

1. **Replaying or racing a single-use secret** (invite token submitted twice concurrently; OTP verified twice) —
   exactly one succeeds. Task 5 `test_invite_submit_is_single_use_under_concurrency`, Task 6
   `test_otp_is_single_use`.
2. **Brute-forcing an OTP** — a wrong code still counts an attempt even though the request fails (the request
   transaction rolls back on error). Task 6 `test_wrong_code_attempts_survive_the_failed_request`.
3. **A dashboard user acting for a member they do not belong to** (forged `X-Membership-Id`, revoked membership,
   staff using an admin action) — 403, immediately. Task 6 `test_membership_header_cannot_widen_scope`,
   `test_revoked_membership_is_refused_immediately`; Task 7 `test_staff_cannot_toggle_accepting_orders`.
4. **A suspended lab mid-work** (R-01) — not receivable, but can still read its profile; a suspended clinic is not
   sendable but can still read. Task 2 `test_suspended_member_can_continue_existing_work`, Task 7
   `test_suspension_flips_can_receive_and_back`.
5. **Identity-bearing details edited after approval** (address, registration number) — verification returns to
   PENDING, so the lab stops being receivable until re-approved. Task 4
   `test_identity_change_after_approval_resets_verification`.

---

## File structure

```
backend/app/payloads.py                       typed audit-detail + outbox-payload registry (Task 1)
backend/app/idempotency.py                    Idempotency-Key reserve/replay/store + model (Task 3)
backend/app/security/contacts.py              normalise_phone/email, protect(), fingerprints (Task 4)
backend/app/security/rotation.py              PROTECTED_TABLES spec + rotate/verify (Task 10)
backend/app/members/models.py                 Member (extended), Doctor, Evidence, AppAuthorisation
backend/app/members/profile.py                India profile schemas, missing_fields(), identity fields (Task 4)
backend/app/members/eligibility.py            can_receive / sendable / may_start_new_business (Task 7)
backend/app/members/router_self.py            /members/me/* routes (Tasks 4, 7, 8)
backend/app/members/router.py                 /admin/* member routes (extended)
backend/app/messaging/{models,service,adapter}.py   outgoing_messages, queue_message(), CaptureAdapter (Task 5)
backend/app/joining/{models,service,router}.py      invites, sign-up, nominations, staff invites (Tasks 5, 6)
backend/app/people/{models,service,router}.py       users, memberships, OTP, sessions, /auth/* (Task 6)
backend/app/auth/deps.py                      second door (sessions), R-01/R-02 dependencies, role gates
backend/app/cli.py                            + create-operator-user, messages-list/show, rotate-pii-keys
backend/alembic/versions/0008…0013            one per task
backend/tests/test_payloads.py, test_status_split.py, test_idempotency.py, test_profiles.py, test_joining.py,
             test_people.py, test_verification_eligibility.py, test_app_authorisations.py, test_rotation.py
scripts/verify/members-join-check.sh          live check through the running API + worker (Task 11)
```

---

### Task 1: Typed payload schemas for audit and outbox (fixes NB-001, NB-002)

**Files:** Create `backend/app/payloads.py`, `backend/tests/test_payloads.py`. Modify `app/audit/service.py`,
`app/outbox/service.py`, `tests/conftest.py` (test-only schemas for `test.event`, `nobody.listens`, `x.y`,
`probe.row`, `member.viewed`).

**Interfaces:**
- Produces: `class Payload(BaseModel)` (`extra="forbid"`, frozen); `class OpenTestPayload(Payload)` (`extra="allow"`,
  test-only; its extras go through the full `assert_clean_payload`); `register_audit(action: str, schema)`;
  `register_event(event_type: str, schema)`; `validate_audit_detail(action, detail: dict | Payload) -> dict` and
  `validate_event_payload(event_type, payload) -> dict` — both raise `AuditPolicyError` for an unregistered name or
  an invalid/extra field, return `model_dump(mode="json", exclude_none=True)`, then run the value-only backstop
  `assert_clean_values(dumped)` (regex guard on string values, NOT on key names).
- Field types to use in schemas: `uuid.UUID`, `enum`/`Literal`, `bool`, `Count = Annotated[int, Field(ge=0, le=1_000_000)]`,
  `datetime`, `KeyPrefix = Annotated[str, Field(pattern=r"^onk_[A-Za-z0-9_-]{8}$")]`, `FieldCode` (a `Literal` of
  known profile field names). **No free-text field in any production schema.**
- `AuditService.record(..., action, detail)` and `enqueue(..., event_type, payload)` call the validators;
  `record_read` adds `access="READ"` after validation.
- Registered now: `member.created {kind}`, `api_key.created {key_id, key_prefix, role}`, `api_key.revoked {key_id,
  key_prefix}`, `outbox.requeued {count}`; event `member.created {member_id, kind}`. Later tasks register their own.

- [ ] **Step 1: Failing tests** in `test_payloads.py`:
  `test_unregistered_action_is_refused` (AuditPolicyError, nothing written);
  `test_extra_field_is_refused` (`{"kind": "LAB", "note": "x"}`);
  `test_formerly_refused_fields_are_accepted` (NB-001: a schema with `phone_verified: bool`, `otp_expires_at: datetime`,
  `abha_linked: bool` registered under `probe.nb001` validates and stores);
  `test_person_name_under_innocent_key_is_refused` (NB-002: `{"kind": "LAB", "label": "Asha Rao"}` → refused because
  `label` is not declared);
  `test_unregistered_event_type_is_refused`; `test_event_payload_is_typed` (`member.created` with a non-UUID
  `member_id` → refused);
  `test_backstop_still_catches_identifier_in_open_test_payload`.
- [ ] **Step 2:** `.venv/bin/pytest tests/test_payloads.py -v` → FAIL (module missing).
- [ ] **Step 3:** Implement; register the test-only schemas in `conftest.py` with `OpenTestPayload`.
- [ ] **Step 4:** Full suite + `ruff check .` → green.
- [ ] **Step 5:** Commit `feat(plan-02): typed audit and outbox payload schemas (NB-001, NB-002)`.

---

### Task 2: Member status split and the R-01 / R-02 dependencies

**Files:** Migration `0008_member_status_split.py`; modify `app/members/models.py`, `schemas.py`, `service.py`,
`router.py`, `app/auth/deps.py`; update plan-01 tests that set `members.status`; create `tests/test_status_split.py`.

**Interfaces:**
- `VerificationStatus(PENDING, APPROVED, REJECTED)` (DB enum `verification_status`); `Member.verification_status`,
  `verified_at`, `verified_by` (str ≤128, actor handle), `verification_note` (str ≤500, nullable),
  `suspended_at` (nullable), `suspension_reason` (`SuspensionReason` enum: `REGISTRATION_LAPSED`, `COMPLAINT`,
  `NON_PAYMENT`, `OPERATOR_REVIEW`, `OTHER`), `channel_confirmed_at` (nullable). `MemberStatus` is removed.
- Migration data mapping: `PENDING→PENDING`, `APPROVED→APPROVED`, `REJECTED→REJECTED`, `SUSPENDED→APPROVED +
  suspended_at=now() + suspension_reason=OPERATOR_REVIEW`; drop `status` and the `member_status` type.
- `Caller` gains `verification_status`, `suspended: bool`, `user_id`, `membership_id`, `user_role` (defaults None/False).
- Dependencies (annotated aliases): `MemberOnboardingCaller` (any non-rejected member; PENDING allowed — R-02),
  `MemberCaller` (APPROVED; suspended allowed — "continue existing work", R-01),
  `NewBusinessCaller` (APPROVED and not suspended — 403 `MEMBER_SUSPENDED`). `require_caller` refuses REJECTED
  (403 `MEMBER_REJECTED`) and no longer refuses SUSPENDED.
- `MemberOut`: `id, kind, legal_name, verification_status, suspended, channel_confirmed, created_at`.
  `GET /admin/members` filters `kind`, `verification_status`, `suspended: bool`, `awaiting_verification: bool`
  (PENDING + channel confirmed).
- Issuing keys to a suspended or rejected member stays 409 `MEMBER_NOT_ACTIVE`.

- [ ] **Step 1: Failing tests:** `test_status_column_is_gone_and_split_columns_exist` (owner introspection);
  `test_suspended_member_can_continue_existing_work` (suspended APPROVED key → `GET /members/me` 200, a probe route on
  `MemberCaller` 200, a probe route on `NewBusinessCaller` 403 `MEMBER_SUSPENDED`);
  `test_pending_member_only_reaches_onboarding_routes` (probe `MemberCaller` → 403 `MEMBER_NOT_APPROVED`);
  `test_rejected_member_is_refused_everywhere`; `test_unsuspending_keeps_approval` (APPROVED → suspend → unsuspend
  via SQL → still APPROVED); `test_admin_list_filters_by_split_status`.
- [ ] **Step 2:** run → FAIL. **Step 3:** implement; rewrite the plan-01 tests that asserted "suspended refused
  everywhere" to the R-01 rule (note the ruling in the test docstring). **Step 4:** suite + ruff green.
- [ ] **Step 5:** Commit `feat(plan-02): split verification from suspension; R-01/R-02 dependencies`.

---

### Task 3: Idempotency-Key on create endpoints

**Files:** Create `app/idempotency.py`, migration `0009_idempotency_keys.py`, `tests/test_idempotency.py`; modify
`app/members/router.py` (`POST /admin/members`, `POST /admin/members/{member_id}/api-keys`).

**Interfaces:**
- Table `idempotency_keys`: `id`, `scope` (str 80: `key:<uuid>` or `user:<uuid>`), `idem_key` (str 100), `route`
  (str 200, route template + method), `request_hash` (sha256 hex), `status_code` (int null), `response_body` (JSONB
  null), `has_secret` (bool), `created_at`; UNIQUE (`scope`, `idem_key`).
- `class Idempotency` dependency (`IdempotencyDep`): header `Idempotency-Key` optional, `fullmatch
  [A-Za-z0-9_.:-]{8,100}` else 422 `IDEMPOTENCY_KEY_INVALID`.
  `async begin(caller: Caller, route: str, request: dict) -> JSONResponse | None` — `INSERT … ON CONFLICT DO NOTHING
  RETURNING id` in the request transaction (a concurrent duplicate waits for the first to commit); on conflict, same
  hash → stored response replayed; different hash/route → 422 `IDEMPOTENCY_KEY_REUSED`; stored `has_secret` → 409
  `IDEMPOTENT_REPLAY_HAS_SECRET`. `async finish(status_code: int, body: BaseModel, secret_fields: tuple[str, ...] = ())
  -> BaseModel` stores the body with secret fields removed.
- Every later create endpoint uses it (invites, nominations, doctors, evidence, staff invites, app authorisations).

- [ ] **Step 1: Failing tests:** `test_same_key_same_body_replays_and_creates_once` (two POSTs → same id, 1 member row,
  1 audit row); `test_same_key_different_body_is_422`; `test_keys_are_scoped_per_caller` (two operator keys, same
  Idempotency-Key → two members); `test_concurrent_duplicates_create_once` (`asyncio.gather` of two requests);
  `test_failed_request_does_not_burn_the_key` (first 400, retry with valid body 201);
  `test_key_issue_replay_never_returns_the_secret` (409, raw key not in body, not in `idempotency_keys` rows);
  `test_no_header_means_no_idempotency`.
- [ ] **Step 2–4:** run → FAIL; implement; suite + ruff green.
- [ ] **Step 5:** Commit `feat(plan-02): Idempotency-Key on create endpoints`.

---

### Task 4: Protected contacts, India member profiles, doctors, evidence

**Files:** Create `app/security/contacts.py`, `app/members/profile.py`, `app/members/router_self.py`, migration
`0010_member_profiles.py`, `tests/test_profiles.py`; modify `app/members/models.py`, `app/security/crypto.py`
(purpose `email`), `app/main.py`.

**Interfaces:**
- `normalise_phone(raw: str) -> str` → `+91XXXXXXXXXX` (Indian mobiles only: 10 digits starting 6–9, optional
  `+91`/`91`/`0`, separators allowed; else `ValueError`); `normalise_email(raw) -> str` (lower-case, one `@`, ≤254).
  `@dataclass Protected(digest, encrypted, mask)`; `protect_phone(normalised)`, `protect_email(normalised)`,
  `mask_email("asha@x.in") == "a***@x.in"`; `current_fingerprints() -> tuple[str, str]` (hmac, enc).
  `phone_digests(normalised) -> list[str]` (current + previous key, for reads).
- `Member` new columns: `contact_channel` (`Channel`: SMS, WHATSAPP, EMAIL; null), `contact_phone_digest/_encrypted/
  _mask`, `contact_email_digest/_encrypted/_mask`, `hmac_key_fp`, `enc_key_fp`; address `address_line1`,
  `address_line2`, `city`, `district`, `state` (`IndianState` code, ISO 3166-2:IN), `pincode` (`^[1-9][0-9]{5}$`);
  CLINIC/LAB `hfr_id` (`^IN[0-9]{10}$`); LAB `ce_registration_number` (`^[A-Za-z0-9/._ -]{2,50}$`),
  `ce_registration_state`, `latitude`/`longitude` (Numeric 9,6; India bounds lat 6–37.5, lng 68–97.5),
  `opening_hours` (JSONB list of `{day: MON..SUN, opens: "HH:MM", closes: "HH:MM"}`, opens < closes, ≤14),
  `nabl_number` (`^[A-Za-z0-9/-]{2,30}$`), `accepting_orders` (bool, default false), `accepting_orders_changed_at`;
  APP `app_kind` (EHR, EMR, PHR), `webhook_url` (https; http only to localhost in local/test), `abdm_client_id`;
  `nominated_by_member_id` (FK null). CHECKs: lab-only columns null unless `kind='LAB'`; app-only unless `kind='APP'`.
- `Doctor` (`doctors`): `id, member_id (CLINIC), full_name, council (^NMC$|^SMC-<state>$), registration_number,
  hpr_id (14 digits, null), verification_status, verified_at, verified_by, verification_note, user_id (null, Task 6),
  is_active, created_at`; UNIQUE (`member_id`, `council`, `registration_number`).
- `Evidence` (`member_evidence`): `id, member_id, doctor_id (null), kind (EvidenceKind: CE_REGISTRATION,
  NABL_CERTIFICATE, MEDICAL_COUNCIL_REGISTRATION, HFR_LOOKUP, HPR_LOOKUP, COMPANY_REGISTRATION, OTHER),
  document_name (≤200, guarded), content_type (pdf/jpeg/png), size_bytes (1..20 MB), sha256 (null),
  added_by_actor_type, added_by (handle), created_at`. **Metadata only; files arrive with object storage (plan 04).**
- `missing_fields(member, active_doctor_count) -> list[FieldCode]` per §7.2: CLINIC address+pincode+state+≥1 doctor;
  LAB address+pincode+state+location+CE registration+state+opening_hours; APP app_kind+webhook_url.
  `IDENTITY_FIELDS` = legal_name, address_*, city, district, state, pincode, ce_registration_*, hfr_id, nabl_number,
  app_kind.
- Routes (`router_self.py`, all `MemberOnboardingCaller`; Task 6 adds role gates): `GET /members/me` →
  `MemberProfileOut` (kind fields, masks only, `missing_fields`, verification, suspended, channel_confirmed);
  `PATCH /members/me` (`ProfileUpdate` per kind, partial; changing an IDENTITY field of an APPROVED member resets it
  to PENDING with audit `member.verification_reset {changed_fields}`); `POST/GET /members/me/doctors`;
  `POST/GET /members/me/evidence`. Operator: `GET /admin/members/{member_id}` (profile + doctors + evidence),
  `POST /admin/members/{member_id}/evidence`.
- Audit: `member.profile_updated {changed_fields}`, `member.verification_reset {changed_fields}`,
  `doctor.added {doctor_id}`, `evidence.added {evidence_id, kind, doctor_id?}`.

- [ ] **Step 1: Failing tests:** `test_normalise_phone_accepts_indian_mobiles_only` (`"+91 98765 43210"`, `"098765-43210"`
  → `"+919876543210"`; `"12345"`, `"5876543210"`, `"+1 415 555 0100"` → ValueError);
  `test_protected_phone_has_no_plaintext` (digest 64 hex, ciphertext decrypts, mask `******3210`);
  `test_lab_profile_round_trip` (PATCH all lab fields → GET returns them → DB row has exact values);
  `test_missing_fields_per_kind`; `test_lab_fields_refused_for_clinic` (422); `test_location_outside_india_is_422`;
  `test_doctor_add_and_duplicate_registration_is_409`; `test_pending_member_can_complete_profile` (R-02);
  `test_evidence_metadata_is_stored_and_name_with_phone_is_400`;
  `test_identity_change_after_approval_resets_verification`; `test_non_identity_change_keeps_approval`
  (opening hours); `test_member_sees_only_its_own_doctors`; `test_audit_never_holds_registration_numbers`.
- [ ] **Step 2–4:** run → FAIL; implement; suite + ruff green.
- [ ] **Step 5:** Commit `feat(plan-02): India member profiles, doctors, evidence metadata, protected contacts`.

---

### Task 5: Messaging adapter, people, memberships, phone-OTP sign-in, sessions — the second door

**Files:** Create `app/messaging/{__init__,models,service,adapter}.py`, `app/people/{__init__,models,service,router}.py`,
migration `0011_messages_people_sessions.py`, `tests/test_people.py`; modify `app/auth/deps.py`, `app/cli.py`,
`app/config.py`, `app/outbox/handlers.py`, `app/main.py`.

**Interfaces:**
- Settings: `PUBLIC_WEB_BASE_URL: str = "http://localhost:5173"`, `MESSAGING_PROVIDER: Literal["capture"] = "capture"`.
- `OutgoingMessage` (`outgoing_messages`): `id, template (MEMBER_INVITE, STAFF_INVITE, OTP), channel,
  destination_digest/_encrypted/_mask, body_encrypted, hmac_key_fp, enc_key_fp, status (QUEUED, DELIVERED),
  provider (null), delivered_at, created_at`.
  `queue_message(db, *, template, channel, destination: str (normalised), body: str) -> OutgoingMessage` — writes the
  row and enqueues `message.requested {message_id}` in the caller's transaction. Handler `message.requested` →
  `get_adapter().send(message)`; `CaptureAdapter.send` marks DELIVERED, `provider="local-capture"` (no network).
  CLI: `messages-list [--to PHONE|EMAIL] [--limit N]` (masks only) and `messages-show ID` (decrypted body; refuses
  outside ENVIRONMENT local/test).
- `User` (`users`): `id, full_name (≤120), phone_digest (unique)/_encrypted/_mask, email_digest (unique, null)/
  _encrypted/_mask, hmac_key_fp, enc_key_fp, phone_confirmed_at, is_active, last_sign_in_at, created_at`.
  `Membership` (`memberships`): `id, user_id, member_id (null only for OPERATOR), role (UserRole: DOCTOR,
  CLINIC_STAFF, CLINIC_ADMIN, LAB_STAFF, LAB_ADMIN, OPERATOR), created_at, revoked_at`; CHECK `(role='OPERATOR') =
  (member_id IS NULL)`; partial UNIQUE (`user_id`, `member_id`, `role`) WHERE `revoked_at IS NULL`.
  `ROLES_BY_KIND = {CLINIC: {DOCTOR, CLINIC_STAFF, CLINIC_ADMIN}, LAB: {LAB_STAFF, LAB_ADMIN}, APP: set()}`.
- `OtpChallenge` (`otp_challenges`): `id, destination_digest, hmac_key_fp, user_id (null for unknown destinations),
  channel (SMS, EMAIL), code_hash (null for unknown), expires_at, attempts, consumed_at, created_at`.
  `UserSession` (`user_sessions`): `id, user_id, token_hash (unique), created_at, expires_at, revoked_at`.
- Settings: `OTP_TTL_SECONDS = 300`, `OTP_MAX_ATTEMPTS = 5`, `OTP_MAX_PER_DESTINATION_15MIN = 3`,
  `OTP_MAX_PER_DESTINATION_DAY = 10`, `SESSION_TTL_HOURS = 12`.
- Service: `ensure_user(db, *, full_name, phone, email=None) -> User` (finds by `phone_digests`); `add_membership(db,
  user, member, role) -> Membership` (role must fit the member's kind); `otp_code_hash(challenge_id, code)` =
  HMAC(PII_HMAC_KEY, `"otp:<id>:<code>"`).
- Routes: `POST /auth/otp/request` `{phone}` or `{email}` → 202 `{challenge_id, expires_in_seconds}` for known and
  unknown destinations alike; over the limit → 429 `TOO_MANY_OTP_REQUESTS` (counted per destination digest,
  identical for unknown ones). `POST /auth/otp/verify` `{challenge_id, code}` → 200 `{session_token, expires_at, user,
  memberships[]}` or 401 `OTP_INVALID` (identical for unknown/expired/used/exhausted/wrong); the attempt is counted
  and **committed before** the 401 is raised. `GET /auth/me`; `POST /auth/sign-out` (revokes; next request 401).
  `GET /members/me/memberships`; `POST /members/me/memberships/{membership_id}/revoke`.
- `require_caller`: `Authorization: Bearer ons_…` → session door (`actor_type="DASHBOARD_USER"`,
  `actor_user_id=str(user_id)`, `key_id=None`, X-Actor-Id ignored); `X-API-Key` → key door; both → 400
  `AMBIGUOUS_CREDENTIALS`; bad/expired/revoked session → 401 `INVALID_SESSION`. Membership: header
  `X-Membership-Id` selects among the user's active memberships (required when >1, else 400 `MEMBERSHIP_REQUIRED`;
  not the user's → 403). OPERATOR membership → `role=KeyRole.OPERATOR` (no X-Actor-Id needed).
  `require_roles(*roles)` dependency factory: API-key callers pass (the key is the member), session callers need a
  role in the set → else 403 `ROLE_NOT_ALLOWED`. `ADMIN_ROLES = {CLINIC_ADMIN, LAB_ADMIN}`.
- CLI `create-operator-user --full-name --phone --actor` (prints the masked phone only).
- Audit: `user.created {user_id}`, `membership.created {membership_id, user_id, role}`, `membership.revoked
  {membership_id, role}`, `user.signed_in {session_id, channel}`,
  `user.signed_out {session_id}`.

- [ ] **Step 1: Failing tests:** `test_otp_sign_in_round_trip` (request → read the captured message → verify → `/auth/me`);
  `test_otp_is_single_use`; `test_wrong_code_attempts_survive_the_failed_request` (5 wrong → right code also 401;
  `attempts == 5` in DB); `test_expired_otp_is_401`; `test_unknown_phone_looks_identical` (same status and body keys,
  no message row); `test_otp_rate_limit_per_destination`; `test_otp_and_session_stored_only_as_hashes`;
  `test_session_door_audits_dashboard_user` (a dashboard action writes `actor_type=DASHBOARD_USER`,
  `actor_user_id=<user id>`, `actor_key_id NULL`); `test_membership_header_cannot_widen_scope`;
  `test_revoked_membership_is_refused_immediately`; `test_sign_out_revokes`; `test_both_doors_at_once_is_400`;
  `test_person_in_two_members_must_choose`; `test_operator_user_can_use_admin_routes`;
  `test_captured_message_is_delivered_by_the_worker_and_encrypted_at_rest`. (Users are created by
  `ensure_user` directly in these tests and by the CLI; invites arrive in Task 6.)
- [ ] **Step 2–4:** run → FAIL; implement; suite + ruff green.
- [ ] **Step 5:** Commit `feat(plan-02): message capture, users, memberships, phone-OTP sign-in, dashboard sessions`.

---

### Task 6: Invite links, nominations, public sign-up, staff invites

**Files:** Create `app/joining/{__init__,models,service,router}.py`,
migration `0012_invites.py`, `tests/test_joining.py`; modify `app/config.py`, `app/main.py`.

**Interfaces:**
- Settings: `INVITE_TTL_DAYS = 14`, `SIGNUP_MAX_PER_DESTINATION_PER_DAY = 3`, `SIGNUP_MAX_PER_HOUR = 100`.
- `Invite` (`member_invites`): `id, purpose (MEMBER_JOIN, STAFF_JOIN), member_id, token_hash (unique), channel,
  destination_digest/_encrypted/_mask, hmac_key_fp, enc_key_fp, role (null), invitee_name (null), doctor_id (null),
  invited_by_actor_type, invited_by, nominated_by_member_id (null), expires_at, used_at, created_at`.
  `issue_invite(...) -> tuple[Invite, str raw]` (raw `oni_` + `token_urlsafe(32)`), `peek(raw, purpose=None)`,
  `consume(raw) -> Invite | None` (one `UPDATE … WHERE used_at IS NULL AND expires_at > now() RETURNING`, copied from
  the pharmacy `TokenRepository.consume`), `invalidate_outstanding(member_id, purpose)`.
- Routes:
  `POST /admin/invites` (operator; `{kind, legal_name, channel, destination}`) → 201
  `{member_id, invite_id, expires_at, destination_mask}` (never the token); member PENDING with contact set,
  channel unconfirmed; audit `member.invited {kind, channel, invite_id}`; event `member.created`.
  `POST /members/me/nominations` (`NewBusinessCaller`; kind LAB or CLINIC) → same shape; `nominated_by_member_id`
  recorded; nomination creates no preference of any kind (§5 neutrality).
  `POST /public/sign-up` (no auth) → always 202 `{"status": "accepted"}`; per-destination limit silently drops
  (no enumeration); global hourly cap → 429 `SIGN_UP_BUSY`.
  `POST /admin/members/{member_id}/reissue-invite` (operator; only while channel unconfirmed; burns outstanding,
  sends to the destination on record) → 200.
  `GET /public/invites/{token}` → 200 `{purpose, member_kind, legal_name, destination_mask, expires_at, role}`,
  does not consume; invalid/expired/used → 404 `INVITE_NOT_FOUND` (identical).
  `POST /public/invites/{token}` with `JoinSubmission` (discriminated by `kind`, must equal the member's kind):
  common `legal_name`, `address`; CLINIC `doctors` (≥1) + `admin {full_name, phone}` + `hfr_id?`; LAB lab fields +
  `admin`; APP app fields (no admin user: APP door is API only). Consumes, sets `channel_confirmed_at`, writes the
  profile, creates the first admin user + membership (Task 6 provides `ensure_user`, `add_membership`; until then
  Task 5's `ensure_user` / `add_membership`). Audit `member.joined {invite_id, channel}`.
- Staff invites (moved here from Task 5): `POST /members/me/staff-invites` (`MemberCaller` + admin role; `{role,
  full_name, phone, doctor_id?}`) → 201; accepting via `POST /public/invites/{token}` `{"accept": true}` → user +
  membership (+ `doctors.user_id` for DOCTOR). Audit `staff.invited {invite_id, role}`.

- [ ] **Step 1: Failing tests:** `test_operator_invite_creates_pending_member_and_captured_message` (token not in the
  response; message row QUEUED → `run_once()` → DELIVERED; decrypted body contains `/join/oni_`);
  `test_peek_does_not_consume`; `test_submit_confirms_channel_and_stores_profile` (exact stored values; admin user
  created; contact digest equals the invite's);
  `test_invite_submit_is_single_use_under_concurrency` (two concurrent POSTs → one 200, one 404);
  `test_expired_invite_is_404`; `test_kind_mismatch_is_422`; `test_nomination_records_nominator`;
  `test_pending_member_cannot_nominate` (R-02); `test_public_sign_up_is_generic_and_limited` (4th for the same
  phone in 24 h → 202 but no new member); `test_reissue_burns_the_old_link`;
  `test_no_plaintext_phone_or_token_in_any_table` (row_to_json scan of every table);
  `test_operator_has_no_route_to_confirm_a_channel` (OpenAPI + admin routes scan for `channel` setters);
  `test_staff_invite_accept_and_sign_in`; `test_staff_cannot_invite_staff` (LAB_STAFF → 403).
- [ ] **Step 2–4:** run → FAIL; implement; suite + ruff green.
- [ ] **Step 5:** Commit `feat(plan-02): invite links, nominations, public sign-up, staff invites`.

---

### Task 7: Operator verification, suspension, accepting switch, can-receive and sendable

**Files:** Create `app/members/eligibility.py`, `tests/test_verification_eligibility.py`; modify
`app/members/router.py`, `router_self.py`, `service.py`.

**Interfaces:**
- `@dataclass(frozen=True) Eligibility(ok: bool, reasons: tuple[str, ...])`. Reason codes: `NOT_A_LAB`,
  `NOT_APPROVED`, `CHANNEL_NOT_CONFIRMED`, `NOT_ACCEPTING_ORDERS`, `SUSPENDED`, `DOCTOR_NOT_APPROVED`,
  `DOCTOR_NOT_IN_CLINIC`, `APP_NOT_AUTHORISED`, `NOT_A_CLINIC`.
- `lab_can_receive(member) -> Eligibility` (§7.3: approved, channel confirmed, accepting, not suspended — computed,
  never stored); `lab_can_receive_clause() -> ColumnElement[bool]` (the same checks as SQL — the spec's four plus no re-verification pending — for plan 03's list);
  `member_may_start_new_business(member) -> Eligibility`; `async sendability(db, *, sender: Member, clinic_id: UUID |
  None, doctor_id: UUID | None) -> Eligibility` (§7.2: clinic approved, not suspended, channel confirmed; doctor
  approved, active, in that clinic; APP sender approved + not suspended + active authorisation from the clinic —
  Task 8; APP with no clinic (family orders, plan 05) → app checks only).
- Routes: `POST /admin/members/{member_id}/verification` `{decision: APPROVE|REJECT, note (≤500, guarded),
  evidence_ids: [uuid]}` — APPROVE needs `missing_fields == []` and ≥1 evidence of this member (409
  `PROFILE_INCOMPLETE` / `EVIDENCE_REQUIRED`); `POST /admin/members/{member_id}/doctors/{doctor_id}/verification`
  (same body; evidence of that doctor); `POST /admin/members/{member_id}/suspend` `{reason}`;
  `POST …/unsuspend`; `POST …/channel/revoke` (revocation direction only). Member: `PUT /members/me/accepting-orders`
  `{accepting: bool}` (LAB only, `LAB_ADMIN` or key); `GET /members/me/eligibility` →
  `{can_receive_orders, can_send_orders, reasons}`; `GET /members/me/sendability?doctor_id=&clinic_id=`
  (`MemberOnboardingCaller`; never reveals another clinic's details, only ok/reasons).
  `GET /admin/members/{member_id}` includes the eligibility block.
- Audit: `member.verification_decided {decision, evidence_count}`, `doctor.verification_decided {doctor_id, decision,
  evidence_count}`, `member.suspended {reason}`, `member.unsuspended {}`, `member.channel_revoked {}`,
  `member.accepting_orders_changed {accepting}`.

- [ ] **Step 1: Failing tests:** `test_approval_requires_evidence_and_complete_profile`;
  `test_can_receive_needs_all_four` (parametrised: drop each gate → false with that reason);
  `test_suspension_flips_can_receive_and_back`; `test_can_receive_clause_matches_function` (SQL count == Python
  over a mix of labs); `test_channel_cannot_be_confirmed_by_operator` (no route; revoke works);
  `test_staff_cannot_toggle_accepting_orders`; `test_clinic_sendability_rules`
  (unapproved doctor / suspended clinic / doctor of another clinic); `test_rejected_member_never_receives`;
  `test_verification_note_never_in_audit`.
- [ ] **Step 2–4:** run → FAIL; implement; suite + ruff green.
- [ ] **Step 5:** Commit `feat(plan-02): operator verification with evidence; live can-receive and sendable`.

---

### Task 8: App-acts-for-clinic authorisation

**Files:** Create `app/members/authorisations.py`, migration `0013_app_authorisations.py`,
`tests/test_app_authorisations.py`; modify `router_self.py`, `router.py`, `eligibility.py`.

**Interfaces:**
- `AppAuthorisation` (`app_authorisations`): `id, clinic_member_id, app_member_id, granted_at, granted_by_actor_type,
  granted_by, revoked_at, revoked_by`; partial UNIQUE (clinic, app) WHERE `revoked_at IS NULL`; CHECK clinic ≠ app.
- `async active_authorisation(db, clinic_id, app_id) -> AppAuthorisation | None` (used by `sendability` and plan 04).
- Routes: `GET /directory/apps` (any member caller: approved APP members `{id, legal_name, app_kind}`, ordered by
  name — no ranking); `POST /members/me/app-authorisations` `{app_member_id}` (CLINIC, `NewBusinessCaller`,
  CLINIC_ADMIN or key; app must be an APPROVED APP) → 201; duplicate active → 409; `GET /members/me/app-authorisations`
  (clinic: its grants; app: clinics that authorised it); `POST /members/me/app-authorisations/{authorisation_id}/revoke`
  (clinic; `MemberOnboardingCaller` — revoking is always allowed); `POST /admin/app-authorisations`
  `{clinic_member_id, app_member_id}` (operator records it during onboarding).
- Audit: `app_authorisation.granted {authorisation_id, clinic_member_id, app_member_id}`,
  `app_authorisation.revoked {authorisation_id}`.

- [ ] **Step 1: Failing tests:** `test_clinic_grants_and_app_sees_it`; `test_app_sendable_only_with_authorisation`
  (before grant → `APP_NOT_AUTHORISED`; after → ok; after revoke → `APP_NOT_AUTHORISED`);
  `test_lab_cannot_grant`; `test_cannot_authorise_a_non_app_or_unapproved_app`; `test_duplicate_active_grant_is_409`;
  `test_clinic_cannot_revoke_another_clinics_grant` (404).
- [ ] **Step 2–4:** run → FAIL; implement; suite + ruff green.
- [ ] **Step 5:** Commit `feat(plan-02): app-acts-for-clinic authorisation`.

---

### Task 9: Key rotation for protected values

**Files:** Create `app/security/rotation.py`, `tests/test_rotation.py`; modify `app/cli.py`.

**Interfaces:**
- `PROTECTED_TABLES: tuple[ProtectedTable, ...]` — `ProtectedTable(table, values=(ProtectedValue(prefix, purpose,
  digest: bool), …), extra_encrypted=("body_encrypted",))` covering `users` (phone, email), `members`
  (contact_phone, contact_email), `member_invites` (destination), `outgoing_messages` (destination + body).
  `otp_challenges` are excluded (5-minute life, no plaintext to re-digest).
- `async rotate(batch_size=500, dry_run=False) -> int`; `async remaining() -> dict[str, int]`. Copied from
  `abha-identity-service/scripts/rotate_keys.py`: refuses without a `*_PREVIOUS` key; batches `ORDER BY id … FOR
  UPDATE SKIP LOCKED`; converts rows whose `hmac_key_fp`/`enc_key_fp` differ from the current keys; stall guard.
- CLI `rotate-pii-keys [--dry-run] [--verify] [--batch-size N]`; `--verify` exits 1 while any row remains.

- [ ] **Step 1: Failing tests:** `test_every_encrypted_column_is_covered` (introspect the models: each
  `*_encrypted` column belongs to an entry); `test_rotation_converts_and_lookups_still_work` (real subprocess:
  write under K1, rotate with K2+previous K1, `--verify` exits 0, then without previous: OTP request finds the user,
  messages decrypt); `test_verify_fails_while_rows_remain`; `test_refuses_without_previous_key`.
- [ ] **Step 2–4:** run → FAIL; implement; suite + ruff green.
- [ ] **Step 5:** Commit `feat(plan-02): key rotation conversion for protected phone and email values`.

---

### Task 10: Live check, documentation, status

**Files:** Create `scripts/verify/members-join-check.sh`; modify `backend/README.md`, `CLAUDE.md` (CURRENT STATE),
`.claude/agent-memory/shared/KNOWN-BUGS.md`, `DONT-DO.md` (real bugs only), `docs/superpowers/plans/
release-1-progress.md` (plan 02 → "built, awaiting review"), `plan-01-carry-forward.md` (obligations met / moved).

- [ ] **Step 1: Write the script** (bash, `set -euo pipefail`, keys/tokens/OTPs only in private files, masked in
  output, same `pg`/`call` helpers as `foundation-check.sh`). Steps: health → operator invites a LAB by SMS →
  worker delivers → token read via `python -m app.cli messages-show` → GET link twice (not consumed) → submit
  (profile + admin) → re-submit 404 → `channel_confirmed_at` set → admin OTP sign-in → evidence added by the
  dashboard user → operator approves → admin turns accepting on → eligibility `can_receive_orders=true` → operator
  suspends → false (`SUSPENDED`) while `GET /members/me` still 200 → unsuspend → true → staff invite → accept →
  staff OTP sign-in → staff toggle 403 → sign-out → 401 → database: no plaintext phone/OTP/token in any table, masks
  and 64-hex digests present, audit rows `DASHBOARD_USER` with the user id → API and worker logs contain no phone
  digits, OTP or token. Ends `MEMBERS JOIN CHECK PASSED`.
- [ ] **Step 2: Run it for real** against `uvicorn … --port 8300` and `python -m app.outbox.worker` (logs to files),
  then stop both processes.
- [ ] **Step 3: Docs and status** as listed above; README gains "Public endpoints and the proxy" (limits per route,
  never trust `X-Forwarded-For`, `/ready` off the public proxy).
- [ ] **Step 4:** Full suite + ruff one last time; commit `docs(plan-02): live check, README, status`.

---

## Rulings made while building (copied from the git-ignored ledger
`.superpowers/sdd/2026-11-24-plan-02-members-join/progress.md`)

- **P-01 SUSPENDED rows migrate to APPROVED + suspended_at=now (reason OPERATOR_REVIEW).** — "suspended" meant
  "approved, then withdrawn" (pharmacy model); plan 01 had no route that could suspend an unapproved member.
  — Cost if wrong: a member that was suspended while still unverified would show as approved-but-suspended;
  it stays unable to start new business either way.
- **P-02 Sendability also requires the clinic's contact channel to be confirmed.** — critical results (§4.2a) must
  be able to reach the clinic; §7.2 lists approval and suspension only. — Cost if wrong: a clinic approved without
  completing its link cannot send until it does (stricter than the spec).
- **P-03 Evidence is document METADATA only** (name, type, size, optional sha256) until object storage arrives in
  plan 04. — §10 puts files in encrypted object storage, which is plan 04 work. — Cost if wrong: operator approvals
  in the ecosystem phase rest on a described document, not a stored file.
- [SUPERSEDED by round-1 V-I4 (operator contact change, confirmed by the NEW destination) and round-2/3 R2-I1/R3-2 (old contact warned, key cooling-off)] **P-04 No secondary contact and no contact-change flow in plan 02.** The confirmed channel is the member's only
  contact; re-invites go to the destination on record (pharmacy rule). — avoids an unconfirmed second channel and an
  operator-redirectable link. — Cost if wrong: a member that changes phone number needs a new invite by the operator.
- [SUPERSEDED in part by round-1 V-I3 and round-2 R2-I1: still no APP dashboard users, but keys come through one-time claim links to the member's contact, never through the operator] **P-05 APP members get no dashboard users.** — §3: the APP door is "API only"; no APP role exists in §7.4.
  — Cost if wrong: an app company manages its key only through the operator.
- **P-06 `X-Membership-Id` selects which of a person's memberships a dashboard request acts as**; it can only pick
  among the signed-in user's own active memberships (never widens scope). Required only when the person has >1.
  — Cost if wrong: the web app must send one extra header.
- **P-07 Sessions last a fixed 12 hours, no sliding renewal.** — simplest honest expiry. — Cost if wrong: staff sign
  in again each shift.
- **P-08 Idempotency-Key is optional on create endpoints; public sign-up has none** (its answer is a generic 202 and
  duplicates are bounded by the per-destination limit). Replay of a key-issue request returns 409, never the key.
  — Cost if wrong: a client that never sends the header can still create duplicates by retrying.
- **P-09 OTP request limits are counted per protected destination digest, identically for known and unknown
  numbers** (unknown numbers get a challenge row that can never verify). — no user enumeration, no forwarded-header
  trust. — Cost if wrong: an attacker can exhaust one person's OTP allowance for 15 minutes.
- [SUPERSEDED by round-1 V-C1: a re-verification marker, not a return to PENDING] **P-10 Changing identity-bearing details after approval returns the member (or doctor) to PENDING.** — copied from
  the pharmacy service: an approval must describe the details that exist. — Cost if wrong: a lab that fixes an
  address typo stops receiving orders until the operator re-approves.
- **P-11 Phone numbers: Indian mobiles only** (10 digits starting 6–9, stored as +91…). — release 1 is India-only;
  landlines cannot receive SMS OTPs. — Cost if wrong: a member with only a landline cannot be the channel.
- **P-12 Email addresses are protected exactly like phone numbers** (digest + ciphertext + mask). — they are personal
  data of staff; one rule is easier to keep. — Cost if wrong: a little more code.
- **P-13 Nominations may name a LAB or a CLINIC only and create no preference of any kind.** — §7.1 example; §5
  neutrality. — Cost if wrong: an app cannot nominate another app.
- [SUPERSEDED by round-1 V-C1 and round-2 R2-I5: the new value is held as pending, sets the re-verification marker, and is applied only by the operator's approval] **P-14 (security review 2026-11-24) Changing `webhook_url` or `abdm_client_id` resets an APPROVED member to
  PENDING**, like every other identity-bearing field. — webhooks will carry order and result data; a new destination
  must be re-approved before any data goes there. Chosen over "pending URL awaiting approval" because it reuses the
  one identity-change rule (P-10). — Cost if wrong: an app that rotates its webhook host stops being sendable until
  the operator re-approves it.
- **P-15 (security review 2026-11-24) Evidence records its `source` (MEMBER or OPERATOR); registry lookups
  (HFR_LOOKUP, HPR_LOOKUP) are OPERATOR-only** — a member gets 403 `EVIDENCE_KIND_OPERATOR_ONLY`. Rows from before
  migration 0011 are marked MEMBER (claims nothing about an operator check). — Cost if wrong: a member cannot attach
  its own screenshot of a registry page as a "lookup"; it can still attach it as OTHER.
- Migration numbering shifted by one from the plan: 0011 = evidence source (review fix), 0012 = messages/people/
  sessions, 0013 = invites, 0014 = app authorisations.
- **P-16 (security review finding 3) Dashboard sessions are deny-by-default on every write under
  `/members/me`**: only CLINIC_ADMIN / LAB_ADMIN (or the member's API key) may write, unless a route opts in to more
  roles with `@write_roles(...)`. A router-level guard enforces it; a test walks every write route. Staff and doctors
  can read their member's profile but change nothing in plan 02. — Cost if wrong: staff need an admin for routine
  profile edits (none are routine yet; orders in plan 04 will opt in explicitly).
- **P-17 (security review finding 4) The OTP request does identical work for every number** (one challenge row with
  the protected destination, one `otp.requested` outbox event); the WORKER looks the number up and only then
  generates and sends a code. — no timing or side-effect difference reveals who has an account. — Cost if wrong:
  sign-in needs the worker running (as all messaging does); the code arrives ~1 s later; `otp_challenges` now holds
  an encrypted destination, so the rotation script must cover it.
- Migration numbering now: 0013 = OTP issued by worker (review fix), 0014 = invites, 0015 = app authorisations.
- Order change: task 8 (app authorisations) was built before task 7, because task 7's sendability needs it.
- **P-18 (security review finding 5) A public sign-up's message carries no caller text at all; other messages carry
  the member name cut to 60 characters; and `LegalName` refuses web addresses, domains and email addresses
  everywhere (create, invite, sign-up, PATCH).** — legal names reach patients (the lab list) as well as messages.
  Chose refusal (422) over silently dropping the name, so a URL never gets stored. — Cost if wrong: a member whose
  real legal name contains something domain-like (e.g. "xyz.in Pvt Ltd") must register without it.
- **P-19 (security review finding 6) All public sign-ups are serialised by one fixed advisory lock** held to commit,
  so the hourly cap holds exactly. — sign-ups are rare. — Cost if wrong: under a flood, sign-up requests queue
  behind each other (each takes milliseconds; the proxy limit is the first line anyway).
- **P-20 (security review finding 7) A staff invite is only as good as the credential that issued it**: redemption
  re-checks the issuing admin membership (still active, still an admin of that member, person active) or API key
  (still active, same member); revoking a membership or key withdraws its unused staff invites; admins can list and
  withdraw pending staff invites. Withdrawal is recorded as `revoked_at`, distinct from `used_at`. — Cost if wrong:
  when an admin leaves, the people they invited but who had not yet accepted must be invited again.
- Migration 0016 = invite inviter + revocation (review fix).
- **P-21 (coordinator ruling on the follow-up to finding 5) A member's name appears in an outbound message only
  when the member is APPROVED** (an operator checked that legal name) and the NFKC-normalised name passes an
  allow-list (letters/marks of any script incl. Indic, digits, space, & . , ' - ( ); at most 60 characters; no
  `label.label`; no run of 7+ digits). Otherwise the fixed template with no member text — the send never fails.
  Invitee names typed by an admin are never in the message. Consequence: every MEMBER_JOIN message to a new
  (PENDING) member is the fixed template. — Cost if wrong: invitees see "A member of the health order network"
  instead of a name until the member is approved, or when its name has unusual characters.
