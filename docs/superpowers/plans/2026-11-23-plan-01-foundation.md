# Plan 01 — Foundation: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A running, tested backend skeleton for the order network: its own database with a restricted app role,
safe storage for identifiers, an append-only audit trail, member organisations with per-member API keys, and a
transactional outbox with a worker. Every later plan builds on these.

**Architecture:** One FastAPI service in `backend/`, organised by responsibility (`members/`, `auth/`, `audit/`,
`outbox/`, `security/`). PostgreSQL 16 in this project's own Docker Compose. Migrations run as an owner role; the
app runs as a restricted role that cannot change or delete audit rows. Proven parts are **copied** (never imported)
from `../online-clinic/abha-identity-service` and cleaned for this product.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2 (async) + asyncpg, Alembic, pydantic-settings, cryptography
(Fernet), pytest + pytest-asyncio + httpx, uv for the virtual environment, Docker Compose, PostgreSQL 16.

**Spec:** `docs/superpowers/specs/2026-11-23-lab-order-network-design.md` (approved 2026-11-23). This plan is
design §12 step 1. Read §2 (anti-goals), §7.1–7.3, §8.3, §10 before starting.

**This is plan 1 of 8.** Plans 02–08 follow design §12 steps 2–8 and are written one at a time, each after the
previous one passes review. **One change from design §12 step 1:** the operator dashboard skeleton moves to plan 02,
because a dashboard is only meaningful once people can sign in (phone OTP is plan 02). The **user** model (people
who sign in) moves to plan 02 with it; this plan has members and API keys only.

## Global Constraints

- Python **3.12**; PostgreSQL **16**; async SQLAlchemy 2 everywhere.
- Times: `datetime.now(timezone.utc)` only, never `datetime.utcnow()`; every time column `DateTime(timezone=True)`.
- **The app connects as `network_app` (not a superuser). Migrations run as `network_owner`.** Never the reverse.
- Every query is scoped by the member taken from the authenticated API key — never from the path, query or body.
- **No patient data or identifiers in logs or audit rows** — ids and keyed references only. Engines use
  `hide_parameters=True`.
- Error body shape everywhere: `{"detail": {"code": str, "message": str, "field": str | null}}`. Validation errors
  never echo the submitted value.
- Literal routes are declared before `/{id}` routes.
- Secrets only in `.env` (git-ignored). Only `.env.example` is committed, with no real values.
- **Never import from `../online-clinic`.** Copy files, then edit the copy. Read the source only.
- Ports: PostgreSQL **5450** on the host, API **8300**. (The EHR's ports are untouched.)
- Tests run against **real PostgreSQL built from the migrations** — never SQLite, never `metadata.create_all()`.
  If `TEST_DATABASE_URL` is missing, the test run **fails**, it does not skip.
- **Commits:** the owner commits only when asked (`CLAUDE.md` rule 18). Each task ends with a commit step that is
  run **only if the owner has said commits are allowed for this plan**; otherwise leave the changes staged and say so.

## Review Focus

1. **A member key reaching another member's data** — scope must come from the key; a member key on any `/admin`
   route gets 403, and no member route accepts a member id. (Task 6 tests.)
2. **A revoked key used immediately after revocation** — must get 401 on the very next request; no cache.
   (Task 6 test `test_revoked_key_is_refused_immediately`.)
3. **A national ID or phone number typed into a free-text field or header** (e.g. `X-Actor-Id: 91-2345-6789-0123`,
   or an API key name) — refused with 400 before it reaches the audit table. (Tasks 4 and 6.)
4. **A database error leaking stored values into the log** — a forced unique-violation must not put the value in
   any log record. (Task 2 test `test_db_error_does_not_log_bind_values`.)
5. **Two worker processes, or a worker crashing mid-event** — no event handled twice; a failed event is retried
   later, never lost. (Task 7 tests.)

---

## File structure

```
docker-compose.yml                         Postgres 16 for this project only (port 5450)
docker/postgres/init/01-roles-and-dbs.sh   creates network_owner, network_app, order_network, order_network_test
.env.example                               every variable, no real values
backend/
  pyproject.toml                           deps + pytest config
  alembic.ini
  alembic/env.py                           advisory-lock migrations, runs as network_owner
  alembic/versions/0001_baseline_grants.py default privileges for network_app
  alembic/versions/0002_audit_events.py    audit table + append-only trigger + revoke
  alembic/versions/0003_members_and_keys.py
  alembic/versions/0004_outbox.py
  app/__init__.py
  app/config.py          Settings, get_settings()
  app/db.py              engine, readiness engine, get_db
  app/errors.py          ApiError + envelope handlers
  app/main.py            create_app(), /health, /ready
  app/cli.py             create-operator-key
  app/security/crypto.py     copied + cleaned from abha-identity-service
  app/security/verhoeff.py   copied unchanged
  app/audit/models.py, app/audit/service.py
  app/auth/models.py (ApiKey), app/auth/deps.py (Caller, require_caller, require_operator, require_member)
  app/members/models.py, schemas.py, service.py, router.py
  app/outbox/models.py, service.py (enqueue), worker.py
  tests/conftest.py and tests/test_*.py
scripts/verify/foundation-check.sh         live check against the running API
```

---

### Task 1: Project skeleton, settings, database container, health

**Files:**
- Create: `docker-compose.yml`, `docker/postgres/init/01-roles-and-dbs.sh`, `.env.example`
- Create: `backend/pyproject.toml`, `backend/app/__init__.py`, `backend/app/config.py`, `backend/app/errors.py`,
  `backend/app/main.py`
- Test: `backend/tests/conftest.py`, `backend/tests/test_settings_and_health.py`

**Interfaces:**
- Produces: `app.config.Settings` with fields `ENVIRONMENT: Literal["local","test","staging","production"]`,
  `DATABASE_URL: str`, `MIGRATION_DATABASE_URL: str`, `PII_HMAC_KEY: str`, `PII_HMAC_KEY_PREVIOUS: str | None`,
  `PII_ENCRYPTION_KEY: str`, `PII_ENCRYPTION_KEY_PREVIOUS: str | None`, `ABDM_ENABLED: bool = False`,
  `SERVICE_NAME: str = "order-network"`, `DB_POOL_SIZE: int = 5`, `DB_MAX_OVERFLOW: int = 5`,
  `DB_POOL_TIMEOUT_SECONDS: int = 5`, `DB_STATEMENT_TIMEOUT_MS: int = 10000`.
  `app.config.get_settings() -> Settings` (cached).
- Produces: `app.errors.ApiError(status_code: int, code: str, message: str, field: str | None = None)` and
  `install_error_handlers(app: FastAPI) -> None`.
- Produces: `app.main.create_app() -> FastAPI`; `GET /health` → `{"status": "ok"}`.

- [ ] **Step 1: Prerequisites.** Docker Desktop must be running (`docker info` prints a server version). Create the
  venv: `uv venv backend/.venv --python 3.12`.

- [ ] **Step 2: Compose and roles.** `docker-compose.yml`: one service `postgres` (image `postgres:16`), host port
  `5450:5432`, named volume, healthcheck `pg_isready`, env from `.env`. The init script (bash, `set -euo pipefail`)
  creates `network_owner` (LOGIN, NOSUPERUSER, NOCREATEROLE) and `network_app` (LOGIN, NOSUPERUSER, NOCREATEROLE,
  NOINHERIT) with passwords from `NETWORK_OWNER_PASSWORD` / `NETWORK_APP_PASSWORD`, then databases `order_network` and
  `order_network_test` both `OWNER network_owner`, and `GRANT CONNECT` on both to `network_app`. `.env.example` lists
  `POSTGRES_PASSWORD`, `NETWORK_OWNER_PASSWORD`, `NETWORK_APP_PASSWORD`, every `Settings` field, and
  `TEST_DATABASE_URL` / `TEST_MIGRATION_DATABASE_URL` — all with placeholder values like `change-me`. Copy to `.env`
  and fill real values (generate keys with the commands in the README section of Task 8).

- [ ] **Step 3: `pyproject.toml`.** Dependencies: `fastapi`, `uvicorn[standard]`, `sqlalchemy[asyncio]>=2.0`,
  `asyncpg`, `alembic`, `pydantic>=2`, `pydantic-settings`, `cryptography`, `httpx`. Dev extra: `pytest`,
  `pytest-asyncio`, `ruff`. Use current releases; record the resolved versions with `uv pip freeze >
  backend/requirements.lock`. Pytest config: `asyncio_mode = "auto"`, `asyncio_default_fixture_loop_scope =
  "session"`, `testpaths = ["tests"]`. Install: `uv pip install -e "backend[dev]" --python backend/.venv`.

- [ ] **Step 4: Write the failing tests** in `backend/tests/test_settings_and_health.py`:

```python
def test_settings_refuse_to_load_without_keys(monkeypatch):
    for name in ("PII_HMAC_KEY", "PII_ENCRYPTION_KEY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, DATABASE_URL="postgresql+asyncpg://x/y",
                 MIGRATION_DATABASE_URL="postgresql+asyncpg://x/y")

def test_settings_reject_a_non_fernet_encryption_key(monkeypatch):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, PII_HMAC_KEY="a" * 64, PII_ENCRYPTION_KEY="not-a-fernet-key", ...)

def test_settings_reject_a_short_hmac_key():           # fewer than 32 characters → ValidationError

async def test_health_returns_ok(client):
    r = await client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}

async def test_validation_error_does_not_echo_input(client):   # written now, route added in Task 6
    ...  # marked xfail until Task 6; Task 6 removes the xfail
```

  `conftest.py` (this task's part): at import time, if `TEST_DATABASE_URL` or `TEST_MIGRATION_DATABASE_URL` is unset,
  call `pytest.exit("TEST_DATABASE_URL and TEST_MIGRATION_DATABASE_URL must be set; this suite never falls back",
  returncode=2)`. Set `DATABASE_URL`/`MIGRATION_DATABASE_URL` env from them and `ENVIRONMENT=test` before importing
  `app`. Fixture `client`: `httpx.AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test")`.

- [ ] **Step 5: Run and see them fail.** `cd backend && .venv/bin/pytest tests/test_settings_and_health.py -v` →
  FAIL (import errors).

- [ ] **Step 6: Implement** `Settings` (pydantic-settings, reads `.env` at repo root; validators: HMAC key ≥ 32 chars,
  encryption keys must construct a `Fernet`, no surrounding whitespace on any key), `get_settings()`, `ApiError`,
  `install_error_handlers` (ApiError → its status and envelope; `RequestValidationError` → 422
  `{"code": "VALIDATION_ERROR", "message": "Request is not valid", "field": "<dotted loc of first error>"}` with no
  input value; any other exception → 500 `INTERNAL_ERROR`, logged with `logger.exception` but message generic),
  `create_app()`, `/health`.

- [ ] **Step 7: Run and see them pass.** Same command → the four non-xfail tests PASS.

- [ ] **Step 8: Commit** (only if allowed): `git add docker-compose.yml docker .env.example backend && git commit -m
  "feat(foundation): project skeleton, settings, health"`.

---

### Task 2: Database, restricted role, migrations, readiness

**Files:**
- Create: `backend/app/db.py`, `backend/app/models_registry.py` (empty for now), `backend/alembic.ini`,
  `backend/alembic/env.py`, `backend/alembic/versions/0001_baseline_grants.py`
- Modify: `backend/app/main.py` (add `/ready`), `backend/tests/conftest.py` (database fixtures)
- Test: `backend/tests/test_database.py`

**Interfaces:**
- Consumes: `get_settings()` (Task 1).
- Produces: `app.db.Base` (DeclarativeBase), `app.db.engine`, `app.db.SessionLocal`, `async def get_db() ->
  AsyncIterator[AsyncSession]` (commits on success, rolls back and re-raises on error). `GET /ready` → 200
  `{"status": "ready"}` or 503 `{"status": "not_ready", "reason": "database"}`.
- Produces (tests): fixtures `db_session` (app-role session) and `owner_conn` (owner-role connection, used only for
  setup/cleanup).

- [ ] **Step 1: Write the failing tests** in `backend/tests/test_database.py`:

```python
async def test_app_connects_as_a_non_superuser(db_session):
    row = (await db_session.execute(text(
        "SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user"))).one()
    assert row.current_user == "network_app" and row.rolsuper is False

async def test_migrations_ran_as_owner(owner_conn):
    owner = (await owner_conn.execute(text(
        "SELECT tableowner FROM pg_tables WHERE tablename = 'alembic_version'"))).scalar_one()
    assert owner == "network_owner"

async def test_app_role_cannot_create_tables(db_session):
    with pytest.raises(ProgrammingError):
        await db_session.execute(text("CREATE TABLE should_fail (id int)"))

async def test_ready_reports_database(client):
    r = await client.get("/ready")
    assert r.status_code == 200 and r.json() == {"status": "ready"}

async def test_db_error_does_not_log_bind_values(db_session, caplog):
    secret = "UNIQUE-SENTINEL-7781"
    # insert into a throwaway temp table with a unique constraint twice, catch IntegrityError, then:
    assert secret not in caplog.text and secret not in str(exc_info.value)
```

  conftest database part (session-scoped): with the **owner** URL, `DROP SCHEMA public CASCADE; CREATE SCHEMA public;`
  then run `alembic upgrade head` as a subprocess with `MIGRATION_DATABASE_URL` set to the owner URL; fail the session
  if it exits non-zero. Per-test cleanup: owner connection runs `TRUNCATE` on every table except `alembic_version`,
  `CASCADE`.

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_database.py -v` → FAIL.

- [ ] **Step 3: Implement `app/db.py`** by copying `../online-clinic/abha-identity-service/app/db.py` and keeping:
  `hide_parameters=True`, `pool_pre_ping`, pool sizes from settings, `statement_timeout`,
  `idle_in_transaction_session_timeout=60000`, `application_name`, the separate `NullPool` readiness engine with a
  3-second connect timeout, and `get_db` with commit/rollback/re-raise. Rename `AsyncSessionLocal` → `SessionLocal`.
  Drop the EHR-specific comments about `pg-platform`.

- [ ] **Step 4: Implement migrations.** `alembic/env.py`: copy the source's advisory-lock pattern
  (`pg_advisory_lock`, `lock_timeout 120s`), lock key `0x4F524E54` ("ORNT"), URL from `MIGRATION_DATABASE_URL`,
  `compare_type=True`, `import app.models_registry` (a module that imports every model module, added to as later
  tasks create models). `0001_baseline_grants`: `GRANT USAGE ON SCHEMA public TO network_app`;
  `ALTER DEFAULT PRIVILEGES FOR ROLE network_owner IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO
  network_app`; same for sequences (`USAGE, SELECT`). Downgrade revokes them.

- [ ] **Step 5: Implement `/ready`** using the readiness engine (`SELECT 1`), 503 with reason on any exception.

- [ ] **Step 6: Run** the database tests and Task 1's tests → all PASS.

- [ ] **Step 7: Commit** (only if allowed): `git commit -m "feat(foundation): database roles, migrations, readiness"`.

---

### Task 3: Identifier protection (crypto + check digit)

**Files:**
- Create: `backend/app/security/__init__.py`, `backend/app/security/crypto.py`, `backend/app/security/verhoeff.py`
- Test: `backend/tests/test_crypto.py`

**Interfaces:**
- Consumes: `get_settings()`.
- Produces in `app.security.crypto`:
  `lookup_digest(value: str, *, purpose: Literal["abha", "abha_address", "phone"]) -> str` (writes; current key),
  `lookup_digests(value: str, *, purpose: ...) -> list[str]` (reads; current then previous key),
  `encrypt(plaintext: str) -> str`, `decrypt(ciphertext: str) -> str` (raises `DecryptionError`),
  `mask_abha(digits: str) -> str` (`"XXXX-XXXX-XX-0123"`), `mask_phone(digits: str) -> str` (`"******3210"`),
  `subject_ref(scope: str, local_id: str) -> str` (32 hex chars; for audit rows),
  `key_fingerprint(key: str) -> str` (12 hex chars), `hash_api_key(raw: str) -> str` (sha256 hex),
  `class DecryptionError(RuntimeError)`.
- Produces in `app.security.verhoeff`: `normalise(raw: str) -> str`, `is_valid(digits: str) -> bool`,
  `check_digit(payload: str) -> str`, `describe(raw: str) -> tuple[str, bool, str | None]`, `ABHA_DIGIT_LENGTH = 14`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_digest_is_deterministic_and_keyed(): same input → same digest; different purpose → different digest
def test_digest_refuses_empty(): pytest.raises(ValueError)
def test_encrypt_is_not_deterministic_but_round_trips(): encrypt(x) != encrypt(x); decrypt(encrypt(x)) == x
def test_decrypt_with_wrong_key_raises(): DecryptionError, never "" or a placeholder
def test_previous_key_still_reads_during_rotation(monkeypatch): encrypt under K1; set current=K2, previous=K1 → decrypt works; unset previous → DecryptionError
def test_lookup_digests_returns_current_then_previous(monkeypatch)
def test_masks(): mask_abha("91234567890123") == "XXXX-XXXX-XX-0123"; mask_phone("9876543210") == "******3210"
def test_subject_ref_is_scope_specific(): subject_ref("m1","p1") != subject_ref("m2","p1")
def test_key_fingerprint_is_12_hex_and_differs_per_key()
def test_verhoeff_accepts_valid_and_rejects_single_digit_errors(): use check_digit to build a valid 14-digit number, then change each digit → is_valid False
def test_normalise_strips_separators_and_rejects_non_ascii_digits(): "91-2345-6789-0123" → "91234567890123"; Devanagari digits are not accepted as digits
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_crypto.py -v` → FAIL.

- [ ] **Step 3: Implement** by copying `../online-clinic/abha-identity-service/app/crypto.py` and `app/verhoeff.py`.
  Changes to the crypto copy: settings names `ABHA_*` → `PII_*`; `lookup_digest` takes `purpose` and digests
  `f"{purpose}:{value}"`; `mask` → `mask_abha`; add `mask_phone`; `patient_ref(tenant_id, local_patient_id)` →
  `subject_ref(scope, local_id)` digesting `f"subject:{scope}:{local_id}"`; delete `mask_member_id` and
  `tenant_identity_ref` (not used here); fingerprint label `b"order-network-key-fingerprint-v1"`. Keep the source's
  explanatory comments on rotation and on why both digest and ciphertext exist. `verhoeff.py` unchanged.

- [ ] **Step 4: Run** → PASS.

- [ ] **Step 5: Commit** (only if allowed): `git commit -m "feat(foundation): identifier protection"`.

---

### Task 4: Append-only audit trail

**Files:**
- Create: `backend/app/audit/__init__.py`, `backend/app/audit/models.py`, `backend/app/audit/service.py`,
  `backend/alembic/versions/0002_audit_events.py`
- Modify: `backend/app/models_registry.py` (import `app.audit.models`)
- Test: `backend/tests/test_audit.py`

**Interfaces:**
- Consumes: `Base`, `get_db`.
- Produces: model `AuditEvent` (table `audit_events`: `id` UUID pk, `occurred_at` tz, `actor_key_id` UUID null,
  `actor_user_id` str(128) null, `action` str(64), `subject_type` str(64), `subject_id` str(128), `member_id` UUID
  null, `detail` JSONB default `{}`; indexes `(subject_type, subject_id)` and `(member_id, occurred_at)`).
- Produces: `class AuditPolicyError(ValueError)`; `assert_no_identifier(value: object, field: str) -> None`;
  `assert_clean_payload(payload: dict) -> None`; `class AuditService(db)` with
  `async record(*, actor_key_id: UUID | None, actor_user_id: str | None, action: str, subject_type: str,
  subject_id: str, member_id: UUID | None = None, detail: dict | None = None) -> AuditEvent` and
  `async record_read(...)` (same arguments; adds `"access": "READ"` to detail).

- [ ] **Step 1: Write the failing tests:**

```python
async def test_audit_row_cannot_be_updated_even_by_owner(db_session, owner_conn): insert via service; owner UPDATE → raises with "append-only"
async def test_audit_row_cannot_be_deleted_by_app_role(db_session): DELETE → raises (privilege or trigger)
async def test_detail_with_forbidden_key_is_refused(): detail={"phone": "x"} → AuditPolicyError, nothing written
async def test_formatted_abha_in_actor_is_refused(): actor_user_id="91-2345-6789-0123" → AuditPolicyError
async def test_spaced_aadhaar_shape_in_nested_detail_is_refused(): {"note": {"text": "1234 5678 9012"}} → AuditPolicyError
async def test_ordinary_ids_are_allowed(): uuid strings, short numeric codes → written
async def test_record_read_marks_access_read()
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_audit.py -v` → FAIL.

- [ ] **Step 3: Implement** by copying `../online-clinic/abha-identity-service/app/models/audit.py` and
  `app/services/audit.py` (including `_FORBIDDEN_KEYS`, the ASCII-only digit patterns and the formatted-number
  patterns). Rename `tenant_id` → `member_id` (UUID), `actor_client_id` → `actor_key_id` (UUID, nullable — system
  events such as the worker have no key). Rename the private `_assert_clean` to public `assert_clean_payload` (the
  outbox reuses it). Rewrite the model docstring: append-only is now enforced (it is no longer "by convention").

- [ ] **Step 4: Migration `0002_audit_events`:** create the table; create function `audit_append_only_guard()`
  that `RAISE EXCEPTION '% is append-only: % on row % was refused', TG_TABLE_NAME, TG_OP, OLD.id USING ERRCODE =
  'insufficient_privilege'`; trigger `BEFORE UPDATE OR DELETE ... FOR EACH ROW`; then `REVOKE UPDATE, DELETE ON
  audit_events FROM network_app`. (Pattern from the source's migration 004; the role is already restricted, so no
  role creation here.)

- [ ] **Step 5: Run** → PASS.

- [ ] **Step 6: Commit** (only if allowed): `git commit -m "feat(foundation): append-only audit trail"`.

---

### Task 5: Members and API keys (models + authentication)

**Files:**
- Create: `backend/app/members/__init__.py`, `backend/app/members/models.py`, `backend/app/auth/__init__.py`,
  `backend/app/auth/models.py`, `backend/app/auth/deps.py`, `backend/alembic/versions/0003_members_and_keys.py`,
  `backend/app/cli.py`
- Test: `backend/tests/test_auth.py`

**Interfaces:**
- Consumes: `Base`, `get_db`, `hash_api_key`, `assert_no_identifier`, `AuditService`.
- Produces: enums `MemberKind(CLINIC, LAB, APP)`, `MemberStatus(PENDING, APPROVED, SUSPENDED, REJECTED)`,
  `KeyRole(MEMBER, OPERATOR)`.
- Produces: model `Member` (table `members`: `id` UUID, `kind`, `legal_name` str(255), `status` default PENDING,
  `created_at`, `updated_at`). Further member fields (addresses, registrations) arrive in plan 02.
- Produces: model `ApiKey` (table `api_keys`: `id` UUID, `member_id` UUID FK null, `role`, `name` str(100),
  `key_prefix` str(12), `key_hash` str(64) unique, `is_active` bool, `created_at`, `last_used_at` null,
  `revoked_at` null; CHECK `(role = 'OPERATOR') = (member_id IS NULL)`).
- Produces: `generate_api_key() -> tuple[str, str, str]` returning `(raw, prefix, hash)`; raw format
  `"onk_" + secrets.token_urlsafe(32)`, prefix = first 12 chars of raw.
- Produces: `@dataclass(frozen=True) Caller(key_id: UUID, role: KeyRole, member_id: UUID | None, member_kind:
  MemberKind | None, actor_user_id: str | None)`; dependencies `require_caller`, `require_operator`,
  `require_member` (403 `FORBIDDEN` on wrong role). Header `X-API-Key` (required), `X-Actor-Id` (optional, checked
  with `assert_no_identifier` → 400 `ACTOR_INVALID`).
- Produces: CLI `python -m app.cli create-operator-key --name NAME` → prints the raw key once; writes an audit row
  `api_key.created` with `actor_key_id=None, actor_user_id="cli"`.

- [ ] **Step 1: Write the failing tests** (they mount a tiny test-only router on the app with one route per
  dependency):

```python
async def test_missing_key_is_401(client): code == "INVALID_API_KEY"
async def test_unknown_key_is_401(client)
async def test_operator_key_passes_require_operator(client, operator_key)
async def test_member_key_is_forbidden_on_operator_route(client, member_key): 403 "FORBIDDEN"
async def test_operator_key_is_forbidden_on_member_route(client, operator_key): 403
async def test_caller_scope_comes_from_key_not_request(client, member_key): send ?member_id=<other> and body member_id → Caller.member_id is the key's member
async def test_formatted_abha_in_actor_header_is_400(client, member_key): "91-2345-6789-0123" → 400 "ACTOR_INVALID"
async def test_raw_key_is_never_stored(db_session, owner_conn): after creating a key, no column in api_keys contains the raw key
async def test_check_constraint_operator_has_no_member(owner_conn): inserting OPERATOR with member_id → IntegrityError
async def test_cli_creates_working_operator_key(...): run `python -m app.cli create-operator-key --name t`, use the printed key → 200
```

  Fixtures `operator_key` and `member_key` (in conftest) create rows directly through the app session and return
  the raw key.

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_auth.py -v` → FAIL.

- [ ] **Step 3: Implement** models, migration `0003`, `generate_api_key`, and `require_caller` (look up active key
  by `hash_api_key(raw)` on every request — no in-process key cache; update `last_used_at` at most once per 5 minutes
  per key, as the source does). Pattern source: `../online-clinic/abha-identity-service/app/deps.py` and
  `app/models/client.py` — copy the "key carries its scope" logic; leave out its in-process rate limiter (flood
  control belongs at the proxy, which arrives with the first public endpoint in plan 02). Add each new model module
  to `app/models_registry.py`.

- [ ] **Step 4: Run** → PASS.

- [ ] **Step 5: Commit** (only if allowed): `git commit -m "feat(foundation): members, API keys, authentication"`.

---

### Task 6: Operator member management API (through the public API)

**Files:**
- Create: `backend/app/members/schemas.py`, `backend/app/members/service.py`, `backend/app/members/router.py`
- Modify: `backend/app/main.py` (include router), `backend/tests/test_settings_and_health.py` (remove the xfail)
- Test: `backend/tests/test_members_api.py`

**Interfaces:**
- Consumes: `Member`, `ApiKey`, `generate_api_key`, `require_operator`, `require_member`, `AuditService`.
- Produces routes (all under `/api/v1`; literal routes first):
  - `POST /admin/members` (operator) body `{"kind": "CLINIC"|"LAB"|"APP", "legal_name": str 2..255}` → 201
    `MemberOut {id, kind, legal_name, status, created_at}`; audit `member.created`.
  - `GET /admin/members?kind=&status=` (operator) → 200 `{"items": [MemberOut], "next_after": str | null}`
    (keyset by `created_at, id`, page size 50).
  - `POST /admin/api-keys/{key_id}/revoke` (operator) → 200 `{id, revoked_at}`; idempotent (second call 200, same
    `revoked_at`); audit `api_key.revoked`.
  - `POST /admin/members/{member_id}/api-keys` (operator) body `{"name": str 1..100}` → 201
    `{id, key, key_prefix, created_at}` — `key` appears in this response only; audit `api_key.created` (detail holds
    `key_id` and `key_prefix` only). 404 `MEMBER_NOT_FOUND` for an unknown member.
  - `GET /members/me` (member) → 200 `MemberOut` of the key's own member.

- [ ] **Step 1: Write the failing tests:**

```python
async def test_operator_creates_member_and_it_is_stored(client, operator_key, db_session):
    r = await client.post("/api/v1/admin/members", json={"kind": "LAB", "legal_name": "Sahyadri Test Diagnostics – TEST ONLY"}, headers=op)
    assert r.status_code == 201 and r.json()["status"] == "PENDING"
    row = await db_session.get(Member, UUID(r.json()["id"]))
    assert row.kind == MemberKind.LAB and row.legal_name == "Sahyadri Test Diagnostics – TEST ONLY"
async def test_member_creation_writes_one_audit_row(...): action "member.created", member_id == new id, actor_key_id == operator key id
async def test_issued_key_works_and_is_shown_once(...): POST key → use it on /members/me → 200 with that member; GET list never contains "key"
async def test_member_sees_only_itself(...): two members A, B; A's key on /members/me → A; A's key on every /admin route → 403
async def test_revoked_key_is_refused_immediately(...): revoke → very next /members/me with that key → 401
async def test_revoke_is_idempotent(...)
async def test_unknown_member_for_key_issue_is_404(...)
async def test_list_filters_and_paginates(...): 55 members → first page 50 + next_after; second page 5
async def test_validation_error_does_not_echo_input(client, operator_key): legal_name of 300 chars → 422, the 300-char value not in response text
async def test_key_name_with_phone_number_is_refused(...): name "call 9876543210 1234" style long digit run → 400
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_members_api.py -v` → FAIL.

- [ ] **Step 3: Implement** schemas (pydantic, `extra="forbid"`), service functions
  `create_member(db, caller, kind, legal_name) -> Member`, `list_members(db, kind, status, after, limit=50) ->
  tuple[list[Member], str | None]`, `issue_key(db, caller, member_id, name) -> tuple[ApiKey, str]`,
  `revoke_key(db, caller, key_id) -> ApiKey`, and the router. Audit inside the same transaction as the change.
  `flush()` before reading a new row's id.

- [ ] **Step 4: Run the whole suite:** `.venv/bin/pytest -v` → all PASS, no xfail left.

- [ ] **Step 5: Commit** (only if allowed): `git commit -m "feat(foundation): operator member and key management API"`.

---

### Task 7: Transactional outbox and worker

**Files:**
- Create: `backend/app/outbox/__init__.py`, `backend/app/outbox/models.py`, `backend/app/outbox/service.py`,
  `backend/app/outbox/worker.py`, `backend/alembic/versions/0004_outbox.py`
- Modify: `backend/app/members/service.py` (enqueue `member.created`), `backend/app/models_registry.py`
- Test: `backend/tests/test_outbox.py`

**Interfaces:**
- Consumes: `Base`, `SessionLocal`, `assert_clean_payload`.
- Produces: enum `OutboxStatus(PENDING, DONE, FAILED)`; model `OutboxEvent` (table `outbox_events`: `id` UUID,
  `event_type` str(64), `payload` JSONB, `member_id` UUID null, `status` default PENDING, `attempts` int 0,
  `available_at` tz, `last_error` str(500) null, `created_at` tz, `processed_at` tz null; index
  `(status, available_at)`).
- Produces: `async enqueue(db: AsyncSession, *, event_type: str, payload: dict, member_id: UUID | None = None) ->
  OutboxEvent` — adds and flushes, **never commits** (the caller's transaction decides); runs
  `assert_clean_payload(payload)`.
- Produces: `Handler = Callable[[AsyncSession, OutboxEvent], Awaitable[None]]`; `register(event_type: str) ->
  Callable[[Handler], Handler]`; `async run_once(batch_size: int = 20) -> int` (number processed);
  `MAX_ATTEMPTS = 10`; `python -m app.outbox.worker` loops `run_once` with a 1-second sleep when idle and stops
  cleanly on SIGTERM.
- Behaviour: claim with `SELECT ... WHERE status='PENDING' AND available_at <= now() ORDER BY available_at FOR UPDATE
  SKIP LOCKED LIMIT n`; each event handled in its own transaction; on success `DONE` + `processed_at`; on handler
  exception `attempts += 1`, `last_error` = exception class name + first 200 chars of its message, `available_at =
  now + min(2 ** attempts, 3600) seconds`; at `MAX_ATTEMPTS` → `FAILED`; no handler registered → `FAILED`
  immediately with `last_error = "NO_HANDLER"`. Register a no-op handler for `member.created` so it reaches `DONE`.

- [ ] **Step 1: Write the failing tests:**

```python
async def test_enqueue_in_rolled_back_transaction_leaves_nothing()
async def test_member_created_event_is_written_with_the_member(client, operator_key, db_session)
async def test_run_once_processes_and_marks_done()
async def test_failing_handler_is_retried_later_not_lost(): attempts == 1, status PENDING, available_at > now, last_error set
async def test_event_fails_after_max_attempts()
async def test_unknown_event_type_fails_with_no_handler()
async def test_two_workers_never_handle_the_same_event(): 30 events; asyncio.gather(run_once(), run_once()); handler call counts per event all == 1
async def test_payload_with_identifier_is_refused(): payload {"phone": "9876543210"} → AuditPolicyError
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_outbox.py -v` → FAIL.

- [ ] **Step 3: Implement** model, migration `0004`, `enqueue`, registry, `run_once`, worker entry point.

- [ ] **Step 4: Run the whole suite** → all PASS.

- [ ] **Step 5: Commit** (only if allowed): `git commit -m "feat(foundation): transactional outbox and worker"`.

---

### Task 8: Live check through the real API, and the README

**Files:**
- Create: `scripts/verify/foundation-check.sh`, `backend/README.md`
- Modify: `README.md` (status line), `CLAUDE.md` (CURRENT STATE: plan 01 done, with the date)

**Interfaces:**
- Consumes: everything above, through HTTP only (plus `psql` for read-only checks of stored values).

- [ ] **Step 1: Write `foundation-check.sh`** (bash, `set -euo pipefail`; reads `OPERATOR_KEY` and DB URLs from the
  environment, never from the script). It prints every command, status code and body, and exits non-zero on the
  first failed expectation:
  1. `GET /health` → 200; `GET /ready` → 200.
  2. `POST /api/v1/admin/members` (LAB, "Sahyadri Test Diagnostics – TEST ONLY") → 201; save id.
  3. `psql` as `network_owner`: the member row has that exact `legal_name`, `kind=LAB`, `status=PENDING`.
  4. `POST /api/v1/admin/members/{id}/api-keys` → 201; save key and key id.
  5. `GET /api/v1/members/me` with the new key → 200 and the same id.
  6. `GET /api/v1/admin/members` with the new key → 403.
  7. `psql`: `api_keys` contains no row whose any text column equals the raw key; `audit_events` has
     `member.created` and `api_key.created` rows for this id; `outbox_events` has `member.created` with status `DONE`
     (worker running).
  8. `POST /api/v1/admin/api-keys/{key_id}/revoke` → 200; `GET /members/me` with that key → 401.
  9. `psql` as `network_app`: `SELECT rolsuper FROM pg_roles WHERE rolname = current_user` → `f`; `UPDATE
     audit_events SET action = action` → error.

- [ ] **Step 2: Run it for real:** `docker compose up -d postgres`; `cd backend && .venv/bin/alembic upgrade head`;
  `.venv/bin/python -m app.cli create-operator-key --name bootstrap` (export the printed key as `OPERATOR_KEY`);
  start `.venv/bin/uvicorn app.main:create_app --factory --port 8300` and `.venv/bin/python -m app.outbox.worker` in
  the background; run `scripts/verify/foundation-check.sh`. Expected: every step prints its status and the script
  ends with `FOUNDATION CHECK PASSED`. Paste the full output into the handoff note (`tmp/handoff-plan-01.md`, from
  `tmp/HANDOFF-TEMPLATE.md`).

- [ ] **Step 3: Write `backend/README.md`:** how to create `.env` (commands to generate the two keys:
  `python -c "import secrets;print(secrets.token_hex(32))"` and the Fernet `generate_key` one-liner), start the
  database, migrate, create the first operator key, run API + worker, run tests (with the two `TEST_*` URLs), and
  how to rotate `PII_*` keys (dual-key window; the rotation script itself comes with the first table that stores
  protected values, in plan 02). State plainly what is **not** built yet.

- [ ] **Step 4: Run the full test suite one last time:** `.venv/bin/pytest -v` → all PASS. Record the count.

- [ ] **Step 5: Update `CLAUDE.md` CURRENT STATE and root `README.md`** with: plan 01 done (date), what exists, what
  the next plan is. Note "Tested: …, NOT tested: …" exactly.

- [ ] **Step 6: Commit** (only if allowed): `git commit -m "feat(foundation): live check, README, status"`.

- [ ] **Step 7: Hand off to the reviewer agent** with the handoff note. The reviewer re-runs the live check and the
  suite independently and tries each Review Focus item itself.
