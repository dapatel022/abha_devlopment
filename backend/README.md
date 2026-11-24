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
- Operator API: create/list members, issue/revoke keys. Member API: `GET /api/v1/members/me`.
- Transactional outbox and a worker process with leases, handler timeouts and retry with backoff.
- Unexpected errors are logged by class name, SQLSTATE and code location only — never messages or values.

**Not built yet:** user sign-in and dashboards, member details and verification (plan 02), orders,
results, ABDM, billing. There is no rate limiting yet because there is no public endpoint yet; it
arrives at the proxy with the first one (plan 02).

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
.venv/bin/python -m app.outbox.worker      # second terminal
```
On startup the API checks which database role it is connected as and refuses to run as the owner,
a superuser, or any role that can create objects or owns tables. Request bodies over 1 MB are refused (413).
```
Every operator (admin) request must send `X-Actor-Id` naming the person, e.g. `ops:asha`.
Members whose status is PENDING can only call `GET /api/v1/members/me`; every other member route
requires APPROVED. Keys of SUSPENDED or REJECTED members are refused everywhere.
OpenAPI (public routes only): `/api/v1/openapi.json`. Interactive `/docs` only in local/test.

## Operating the outbox
Delivery is at-least-once. Failed events are retried with backoff for more than a day, then marked FAILED.
```bash
.venv/bin/python -m app.cli outbox-status                 # FAILED > 0 needs attention
.venv/bin/python -m app.cli outbox-requeue [--event-type member.created]
```

## Test
```bash
.venv/bin/pytest            # needs all four .env files; rebuilds order_network_test from the migrations
OPERATOR_KEY=... API_LOG=api.log ../scripts/verify/foundation-check.sh   # live check; API + worker running
```
The suite refuses to run unless the test database names end in `_test` and differ from the real one.

## Rotating keys
- `PII_HMAC_KEY` / `PII_ENCRYPTION_KEY`: put the old value in `*_PREVIOUS`, the new one in the live
  variable, restart. Reads try both; writes use only the new key. The conversion script for stored
  rows arrives with the first table that stores protected values (plan 02).
- `AUDIT_REF_KEY`: audit rows can never be rewritten, so move the old key into
  `AUDIT_REF_KEYS_RETIRED` (comma-separated) and keep it there for as long as any audit row made
  with it must stay findable. `subject_refs()` checks the current key and every retired one.
- Keys are 64+ lowercase hex characters (32+ random bytes), with no surrounding whitespace or newline.
