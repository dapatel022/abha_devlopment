# DONT-DO — anti-patterns found in THIS project

Empty at creation (2026-11-19). Add an entry each time a bug teaches something reusable:
what was done, why it broke, what to do instead.

The EHR's list is kept for reference at `docs/reference/from-ehr/DONT-DO-ehr.md`. Those entries
describe a different system; copy one here only when it has actually applied to this project.

---

## 1. Running a statement after the migration commit in `alembic/env.py` (2026-11-23)
- **What:** `env.py` committed after taking the advisory lock, then ran `SELECT current_user`.
- **Why it broke:** that SELECT auto-began a transaction; Alembic saw an open transaction, assumed
  someone else owned it, and never committed. Migrations "ran" and were rolled back on close.
- **Instead:** do every check BEFORE `connection.commit()`; nothing may run between the commit and
  `context.begin_transaction()`. Caught by `test_migrations_ran_as_owner`.

## 2. Registering handlers into a module that is also run with `python -m` (2026-11-23)
- **What:** `python -m app.outbox.worker` with handlers doing `from app.outbox.worker import register`.
- **Why it broke:** the file loads twice — as `__main__` and as `app.outbox.worker`. Handlers
  registered on one copy; the running loop read the other (empty). Every event failed `NO_HANDLER`.
  Unit tests imported the module normally, so they passed. Only the live run showed it.
- **Instead:** the `__main__` block must call `main()` from the imported module
  (`from app.outbox.worker import main`), and every entry point needs a test that starts the REAL
  process (`test_real_worker_process_delivers_registered_events`).

## 3. Printing an API response that contains a raw key (2026-11-23)
- **What:** `foundation-check.sh` echoed the key-issue response body, which holds the raw key.
- **Why it broke:** the "hide it" line ran after the body had already been printed.
- **Instead:** mask secrets inside the print function itself, so no call site can forget. The
  exposed test key was revoked immediately.

## 4. A `yield` session dependency with the default scope (2026-11-23)
- **What:** `Depends(get_db)` where `get_db` commits after `yield`.
- **Why it broke:** FastAPI (0.165) runs that cleanup AFTER the response is sent. A failed commit
  still produced a 201; a raw API key was handed out before it was stored. `httpx.ASGITransport`
  tests cannot see the ordering.
- **Instead:** use the `DbSession` alias (`Depends(get_db, scope="function")`) — never `Depends(get_db)`.

## 5. `logger.exception` / `str(exc)` on database errors (2026-11-23)
- **Why it broke:** `hide_parameters` hides only the parameter list. asyncpg and PostgreSQL put
  values in their own messages ("invalid input for query argument $1: '98765…'", "Key (x)=(…)").
  Starlette also re-raises after `exception_handler(Exception)`, so uvicorn logged it all again.
- **Instead:** `describe_exception()` (class names, SQLSTATE, code location) everywhere; the catch-all
  is `SafeErrorMiddleware`; uvicorn runs with `--no-access-log`.

## 6. Exempting identifier-guard checks by KEY NAME (2026-11-23)
- **Why it broke:** `local_patient_id` was exempt, but members choose its value — often the
  patient's mobile number — which then sat forever in an append-only table.
- **Instead:** exempt by VALUE SHAPE only (UUID, long hex with a letter). Never by key name.

## 7. Running an outbox handler inside the claim transaction (2026-11-23)
- **Why it broke:** a slow handler hit the idle-in-transaction timeout before its attempt was
  counted; the event was re-sent every minute forever.
- **Instead:** claim + count the attempt in a short transaction (lease), run the handler under a
  timeout, finish with a fencing check on `attempts`.

## 8. Taking a second pooled connection while the request holds one (2026-11-23, round 2)
- **What:** `last_used_at` was written via `engine.begin()` (same pool) inside `require_caller`.
- **Why it broke:** with the pool full, every request waited for a connection only another waiting
  request could release → 5 s stalls and 500s. Reproduced live with 14 concurrent requests.
- **Instead:** best-effort writes use their own one-connection pool with a ~50 ms timeout and skip.

## 9. "The service has no owner credentials" checked by the process environment only (2026-11-23)
- **Why it was false:** pydantic-settings read the repository `.env` (which held everything), and the
  README sourced it into the shell. The check grepped the environment and passed.
- **Instead:** one `.env` per consumer folder; the owner URL is not a service setting at all; the service
  refuses to start outside local/test if owner/superuser values are present; check the files AND env.

## 10. Claiming a fix works because its unit test passes (2026-11-23)
- Three round-1 "fixes" did not hold in the running system (pool deadlock, owner creds, access log never
  emitted). Each passed its unit test. Every guarantee now has a live or real-process check as well.

## 11. Validating a key with `^…$` (2026-11-23, round 3)
- **Why it broke:** in Python `$` matches before a trailing newline, so `"<hex>\n"` passed and two
  processes reading the same key from different sources computed different digests — silent lookup misses.
- **Instead:** `re.fullmatch` (or `\Z`) for every secret/format check.

## 12. Guarding the service role by variable NAMES (2026-11-23, round 3)
- **Why it broke:** a `DATABASE_URL` pointing at the owner role started fine; values in the env file were
  ignored. **Instead:** ask the database who you are (`verify_database_role`) at startup and in `/ready`.

## 13. Exempting "generated-looking" values in caller input (2026-11-23, round 3)
- `X-Actor-Id: sr_<digits>` passed because the exemption was by shape. Caller-supplied text gets no
  generated-value exemption (`caller_supplied=True`).
