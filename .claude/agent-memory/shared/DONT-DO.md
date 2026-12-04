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

## 14. Trusting a router-level guard to cover every route under a path prefix (2026-11-24, plan 02)
- **What:** `/members/me/*` writes were made admin-only by a dependency on the `router_self` router. The
  nomination and staff-invite routes also live under `/members/me` but are declared in `joining/router.py`.
- **Why it broke:** a router-level dependency guards only that router's routes; the same URL prefix in another
  router silently bypasses it. Caught by `test_every_write_route_under_members_me_denies_staff_by_default`.
- **Instead:** add the guard to every route under the prefix, and keep a test that walks ALL app routes by path
  (FastAPI 0.165 nests included routers: walk `entry.original_router.routes`, not just `app.routes`).

## 15. A negative lookahead after `\s*` in a "no assignment of X" scan (2026-11-24, plan 02)
- **What:** `re.search(r"channel_confirmed_at\s*=\s*(?!None)")` was meant to find non-None assignments.
- **Why it broke:** `\s*` backtracks to zero characters, so `= None` matches (the lookahead sees " None").
  The guard test then flagged a legitimate `= None` (the operator's channel revocation).
  **Instead:** consume the next real character: `=(?!=)\s*(?!None\b)\S`.

## 16. Leaving the live-check API and worker running after a check (2026-11-23 → 24)
- **What:** plan 01's live-check uvicorn and worker were still running a day later, on port 8300, with plan 01
  code. The new API could not bind; the OLD worker would have claimed the new event types and failed them
  `NO_HANDLER`. **Instead:** stop both processes at the end of every live check (`pkill -TERM -f …`), and check
  `lsof -ti tcp:8300` before starting.

## 17. Counting a request's work only on the request path, then deciding what to do in it (2026-11-24, plan 02)
- **What:** the OTP request looked the number up and generated a code only for known users.
- **Why it broke:** timing and side effects (message row, outbox event) revealed which numbers have accounts.
  **Instead:** the request does identical work for every input and hands the decision to the worker.

## 18. A rolled-back request transaction undoing a security counter (2026-11-24, plan 02 — designed in, not hit)
- An OTP attempt counter incremented in the request transaction is rolled back when the request answers 401.
  Commit the attempt BEFORE raising (`people/service.verify_otp`), and test that it survives the failed request.

## 19. Letting an unconfirmed identifier authenticate (2026-11-24, plan 02 review round 1 — CRITICAL)
- **What:** a join form's admin `{phone, email}` created a person with that email; email-OTP sign-in looked the
  email up. Anyone could pre-register a victim's phone with THEIR email and later sign in as the victim.
- **Instead:** an identifier authenticates only after its holder confirmed it with a code sent to it
  (`email_confirmed_at`); uniqueness applies only to confirmed values; never attach an identifier to an existing
  person; memberships created for a phone nobody proved wait for that person's explicit acceptance.

## 20. Locking two rows in different orders in two code paths (2026-11-24, plan 02 review round 1)
- **What:** completing a link locked the invite then the member; re-issuing locked the member then the invites.
- **Why it broke:** concurrent calls deadlocked (40P01 → 500), and the link was revoked anyway.
- **Instead:** one lock order everywhere — the MEMBER row first, then its invites (`joining.service.consume`).

## 21. Scoping idempotency to the person instead of the acting membership (2026-11-24, review round 1)
- **What:** dashboard Idempotency-Keys were scoped by user id. A person who is admin of A and B, retrying as B,
  got A's stored answer. **Instead:** scope by the credential that defines the caller's authority
  (`membership:<id>` for sessions, `key:<id>` for API keys).

## 22. Treating "the machine is slow" as "the code hangs" (2026-11-24)
- A full-suite run hung for 9 minutes; even `docker exec … psql` as superuser hung. The host load average was
  336–389 (the Docker VM at ~200% CPU, other projects). Check `uptime` and a plain `SELECT 1` before debugging.

## 23. A link that outlives the contact it was sent to (2026-11-25, plan 02 review round 2)
- **What:** a contact change or channel revoke cancelled only join links; a key-claim link already sent to the OLD
  contact still produced a working API key, even after the member was suspended.
- **Instead:** every link to a member's contact is cancelled together (`joining.service.cancel_contact_links`), and
  redemption re-checks the member's standing AND that the link's destination is still the member's contact.
  The same standing gates self-service key issue.

## 24. An optimistic version that only some writes bump (2026-11-25, review round 2)
- **What:** `profile_version` was bumped by profile changes but not by decisions, so REJECT and APPROVE made on the
  same version both succeeded (one after the other, or concurrently).
- **Instead:** every write that changes what the next decision rests on bumps the version — including decisions.

## 25. Writing a secret into an operator's response (2026-11-25, review round 2)
- **What:** `POST /admin/members/{id}/api-keys` returned the member's raw key to the operator.
- **Instead:** the operator authorises; the secret goes only to the member's confirmed contact as a one-time link.

## 26. A "does this look like an IP" pattern that also matches real domain names (2026-11-25)
- **What:** `[0-9a-fx.]+` matches `face1.be`; treating a failed parse as "internal" refused real webhook domains.
- **Instead:** let `socket.inet_aton` decide; whatever it cannot parse is a DNS name (checked at delivery, plan 04).

## 27. Check-then-write against a unique index without handling the race (2026-11-25, plan 02 review round 3)
- **What:** "is this person already another doctor here?" was checked, then the link written. Two concurrent link-me
  calls both passed the check; the second hit the unique index → 500.
- **Instead:** the check is for a good message; the write runs in `begin_nested()` and the unique violation becomes a
  409 (`members.service.link_login`, the one place a doctor gets a login). Look for the same pattern on every write
  guarded by a unique index.

## 28. A safety rule that relies on every writer setting a field (2026-11-25, review round 3)
- **What:** "an admin may self-link only to a doctor that never had a login" read `first_login_linked_at`; a login
  written without it (a probe's SQL) slipped past.
- **Instead:** put the invariant in the database (`ck_doctors_login_has_first_link`).

## 29. Validating a URL host as typed instead of as the client will resolve it (2026-11-25, review round 3)
- **What:** `127。0。0。1` (ideographic dots) and `[64:ff9b::a9fe:a9fe]` passed; HTTP clients normalise the first to
  127.0.0.1, and Python calls the NAT64 range "global".
- **Instead:** IDNA-normalise first (refuse if it fails), then check; refuse IPv6 ranges that embed IPv4; refuse
  reserved private suffixes (.internal, .local, .home.arpa).

## 30. Comparing a host-clock timestamp with the database clock (2026-11-25, review round 3)
- **What:** the outbox stamped `available_at` in Python and the worker compared it with PostgreSQL `now()`. With
  Docker the database runs in a VM whose clock can trail the host: "due now" events looked future → flaky tests.
- **Instead:** a value compared with `func.now()` is written with `func.now()` (or a server default). Expiries far in
  the future (OTP 5 min, sessions, invites) tolerate sub-second skew; "due now" comparisons do not.


## 31. "Prove your own phone" when the inviter chooses which phone (2026-11-25, plan 02 follow-up)
- **What:** R3-3 said a doctor record that had a login is re-linked "through a DOCTOR staff invite to the doctor's own
  phone". The clinic admin typed that phone. An admin could unlink the real doctor, invite their own second SIM,
  accept, and sign in as the doctor.
- **Why it broke:** a link proves that the person holds the phone it was SENT to, not that the phone belongs to the
  identity in question. Whoever picks the destination picks the identity.
- **Instead:** when an identity was already bound to a person, re-binding it compares with that person
  (`doctors.previous_user_id`, digest/user-id match) or needs a party other than the requester (the operator), and
  tells the previous holder. Check at issue AND at redemption (under the row lock).

## 32. A second, looser gate for READING what a first gate protects (2026-11-25, plan 03)
- **What:** the shortlist routes resolved "whose shortlist" with `shortlist.resolve_doctor` (a doctor may name only
  themselves), but the lab list's marks had their own small rule that fell through to "any doctor of this clinic"
  when a signed-in doctor named a colleague.
- **Why it broke:** two code paths answered the same question ("may this caller see doctor X's shortlist?"), and the
  read-only one was written as a convenience.
- **Instead:** one function decides access to a resource; every route that reveals any part of it (marks, counts,
  flags) calls that function. Look for "derived" views (marks, badges, counts) of protected data.

## 33. Free text (path, query or body) that reaches PostgreSQL with a NUL in it (2026-11-25, plan 03 rounds 1–2)
- **What:** `/catalogue/tests/{code}` took `code: str`; `%00` reached PostgreSQL, which refuses NUL in text →
  CharacterNotInRepertoireError → 500. 5,000 characters also went straight to the database.
- **Instead:** every path parameter has a type with a pattern and a length (`PathCode`, UUIDs); values that are only
  hashed (link tokens) are safe but still get a test. Grep for `: str` path params when adding routes.
- **Widened in round 2:** the same 500 came back through a QUERY parameter (`name=` with `\x00`). PostgreSQL refuses
  only NUL, but any free-text field can carry it. Now an app-wide dependency (`errors.refuse_nul_bytes`) refuses NUL
  in every query value and request body, and text inputs that end up in SQL also refuse other control characters.
  Every free-text input — path, query or body — is checked before the database.
- **Exactly what is checked (round 3):** NUL in the decoded path, query values, JSON bodies (keys and strings,
  recursively) and URL-encoded form bodies — noted by `errors.note_nul_bytes`, raised right after authentication
  (`raise_if_nul`), with SQLSTATE 22021 → 422 as the backstop. Binary and multipart bodies are NOT inspected (PDFs
  contain NUL; upload routes validate their own content). Control characters other than NUL are refused only in the
  list's `name` search. Headers go through their own validators (API keys, UUIDs, actor pattern).
- **Round-2 lesson inside the lesson:** a raw-bytes check (`b"\\u0000" in body`) refused ordinary escaped text and
  every binary upload; check DECODED values of the formats you understand, and nothing else.

## 34. Trusting that only OUR loggers write log lines (2026-11-25, plan 04A live check)
- **What:** the webhook dispatcher logged ids only, and its unit test checked the `app.webhooks` logger. httpx logs
  `HTTP Request: POST <full URL>` at INFO; the worker runs `logging.basicConfig(level=INFO)`, so every webhook URL went
  into the worker log. Pytest's root level (WARNING) hid it from the unit test.
- **Instead:** `logging_setup.quiet_libraries()` holds URL-logging libraries (httpx, httpcore, urllib3) at WARNING in
  every process; a leak test runs with the root logger at the PRODUCTION level and checks ALL records, not one logger.

## 35. A "list of allowed values" written as SQL `IN (...)` with an empty list (2026-11-25, plan 04A — caught in review
of the generated SQL, before it shipped)
- **What:** the trigger guarding order transitions was generated with `IN (NULL)` for terminal states (to avoid the
  syntax error of `IN ()`). `x IN (NULL)` is NULL, and `IF NOT NULL` does not raise — a COMPLETED order could have moved.
- **Instead:** generate `false` for an empty set, wrap the whole check in `COALESCE(…, false)`, and test every pair
  against the database (`test_transition_table_matches_the_database_trigger`).

## 36. Reading ORM attributes after the session that loaded them was closed (2026-11-25, plan 04A)
- **What:** the dispatcher's "read → call → write" closed its read session, then read `secret.secret_encrypted` for the
  signature → DetachedInstanceError; every delivery "crashed" and would have retried until FAILED.
- **Instead:** copy plain values out INSIDE the read session; pass values, not ORM objects, across the HTTP call.

## 37. Access granted by a relationship, checked only when the thing was created (2026-11-25, plan 04A security review)
- **What:** an EHR app could place orders only for a clinic that authorised it — but reading, cancelling and webhooks
  used "orders this app placed", so revoking the authorisation left the app with every past order and its live events.
- **Instead:** a permission that rests on a revocable grant is re-checked on EVERY read, action and outbound message
  (`app_still_authorised_clause`, `webhooks.service.may_receive` at queue AND send time). Look for the same pattern
  wherever access derives from "you created it".

## 38. A rate-limit counter written in the request transaction, before a step that may fail (2026-11-25, plan 04A security review)
- **What:** order-code lookups were counted, then a later check raised (lab cannot take the order) and the rollback
  removed the count — and redemption returned 404 for unknown codes BEFORE counting at all. Unlimited probing.
- **Instead:** count every attempt FIRST, before branching on whether the thing exists, and COMMIT the count at once
  (DONT-DO #18 again, for rate limits); give every failure of a secret-checking step the same answer.
- **Follow-up (second review finding):** a limit keyed only on the TARGET (one code, all callers together) is a lockout
  tool — any caller can burn it for everyone. Key failure limits on (caller, target), cap the number of distinct callers
  separately (letting callers already in continue), limit the costly side effect (OTP messages) on the target, and give
  the legitimate owner a way to start over (a fresh code from the patient's link).

## 39. Writing a row that references X, then locking X FOR UPDATE, in one transaction (2026-11-26, plan 04A review round 1)
- **What:** redeeming an order code consumed the OTP (two UPDATEs of the challenge row) and THEN locked the order
  FOR UPDATE. Postgres re-checks a foreign key when a row first written in this transaction is updated again — a
  FOR KEY SHARE on the order. Two labs redeeming at once each held that share and waited for the other's: deadlock, 500.
  (An INSERT of a referencing row takes the same share.) Intermittent; a concurrency test caught it once in two runs.
- **Instead:** take the global lock order FIRST (members → doctor → order), then write the rows that reference the
  order. Prove a deadlock fix with a forced window (a pause injected after the write), RED on the old order.

## 40. A wider transition table opens every door that uses it (2026-11-26, plan 04A review round 1)
- **What:** adding IN_TESTING → ACCEPTED for "recollection needed" (with a required reason) also made the plain
  "accept" route move a tested order back — no reason, no message.
- **Instead:** each action checks its OWN source state(s) before calling `transition`; the table says what is possible,
  the route says what this action means. Re-read every caller when a move is added.

## 41. A safety valve that stops work for good, silently (2026-11-26, plan 04A review round 2; REPEATED plan 05 round 1)
- **What:** round 1's "skip an order after 5 timer failures" stopped the failures — and also, for ever, that order's
  expiry, 30-day cap, no-response return and stall alert. Nobody was told; a later status change did not reset it.
- **Instead:** a circuit breaker needs three parts: a way back (retry on a backoff, reset on the next real change),
  a flag the affected party sees (the clinic's attention), and a count the operator sees (`order-timer-status`).

## 42. One way out removes access; its sibling forgets to (2026-11-26, plan 04A review round 2)
- **What:** when the patient moved an order, the lab that had not accepted lost access (`leave_lab`). When the clinic
  CANCELLED the same order, the lab kept reading the name, birth date, clinical note and pregnancy details for ever.
- **Instead:** list every path by which an order leaves a party (move, decline, release, no response, suspension,
  cancel, expiry) and test access after EACH. Treat sensitive fields like the full phone: shown only in the states
  that need them.

## 43. A "reset" meant for one counter that also resets a ceiling above it (2026-11-26, plan 04A round 2 security review)
- **What:** to let a patient's fresh order code start a new code-at-lab allowance, the per-PHONE OTP count was filtered
  to "since this code was issued". Every fresh code then also reset the phone's daily ceiling: cycling codes = unlimited
  texts to one phone.
- **Instead:** keep ceilings that protect a person (per phone, per purpose, per day) absolute and unaffected by anything
  a caller can do; put "start again" only on the narrow counter it belongs to (here: per code digest).

## 44. A nullable JSON column that stores Python None as JSON null (2026-11-26, plan 04A review round 3)
- **What:** `members.pending_changes` was plain `JSONB`. SQLAlchemy writes Python `None` into it as the JSON value
  `null`, which is NOT SQL NULL — so `pending_changes IS NOT NULL` stayed true after a held change was approved or
  withdrawn, and the operator's review queue never emptied. The suite passed because no test cleared it and then
  queried with SQL.
- **Instead:** every NULLABLE JSON/JSONB column is `JSONB(none_as_null=True)` (a test enforces it across all models);
  a migration converts existing JSON `null` to SQL NULL. Test the CLEAR path through the same SQL filter that reads it.

## 45. A guard that checks a number only when it stands alone (2026-11-26, plan 04A review round 3)
- **What:** the identifier guard looked at each run of digits as a whole (or a fixed prefix), so "Bed 4 2345 6789 0124"
  (an Aadhaar after a bed number) or "Hb 12 9876 543 210" passed: the neighbouring number changed the run's length.
- **Instead:** check every window of CONSECUTIVE groups inside a run (bounded by the longest identifier, so it stays
  linear), and normalise first (Unicode digits, dashes, commas, tabs). Write the reviewers' bypasses as tests.

## 46. Waiting for a slow body or a slow external store inside the request's open transaction (2026-11-26, plan 04B)
- **What:** the report upload route authenticated (a SELECT — SQLAlchemy begins a transaction), then read a body of up
  to 20 MB and PUT it to MinIO, all while that transaction stayed open on a pooled connection. Caught by
  `test_upload_holds_no_database_connection_while_the_file_travels` (the pool showed 1 connection checked out during
  the storage call) before it shipped.
- **Why it breaks:** PostgreSQL ends a session idle in a transaction for 60 s (`idle_in_transaction_session_timeout`);
  a phone uploading 20 MB at 1 Mbit/s takes ~160 s, so the request dies after the file was stored. The pool is 5+5
  connections: a few slow uploads starve every other request (DONT-DO #8).
- **Instead:** commit (or roll back) the read-only work before any slow wait — reading a big body, calling storage or
  another service — and write the rows afterwards in a fresh transaction. Test it by watching
  `get_engine().pool.checkedout()` from inside the slow call.

## 47. An app-wide check that reads the body before sign-in, on a route that raised the body limit (2026-11-26, plan 04B review round 1)
- **What:** the NUL-byte check (an app-wide dependency) parsed every JSON or form body before authentication. The report
  upload route raised its body limit to 25 MiB for PDFs, so ONE unauthenticated 24 MiB JSON body made the API parse a
  list of 12 million items and grow by ~615 MB (security review C-1). Elsewhere the 1 MB limit had hidden the cost.
- **Instead:** a route that raises the limit takes files only: refuse any other content type BEFORE the body is read
  (`errors.binary_upload`), and never parse a JSON or form body above the normal limit anywhere
  (`note_nul_bytes` checks the route's limit). Test with a spy on the parser, not only the status code
  (`test_a_raised_limit_route_never_reads_a_json_or_form_body`), and keep a test listing every raised-limit route.

## 48. "Done" recorded when the action reached nobody (2026-11-26, plan 04B review round 1)
- **What:** the critical-result escalation stamped `escalated_at` even when the clinic had no admin with a phone, so an
  alert nobody was told about looked handled; it also texted the ordering doctor again (an admin who is also the doctor)
  and its failures shared the order's timer counter.
- **Instead:** count an alert as escalated only when someone was texted; fall back (clinic contact phone); when there is
  nobody, record it, show it (lab view, operator CLI) and retry. Give each safety timer its own failure counter.

## 49. One attention slot cleared instead of recomputed (2026-11-26, plan 04B review round 1)
- **What:** acknowledging a critical result set the order's single `attention` to NULL, wiping the "report overdue" flag
  the alert had been hiding (and the timer never raised it again: once per wait).
- **Instead:** recompute the flag from the order's state (`results.service.recompute_attention`) whenever something
  that can change it happens; never clear it blindly.

## 50. A status-keyed timer for work that progresses inside one status (2026-11-26, plan 04B review round 1)
- **What:** the result-stall clock ran from `status_changed_at`; a second partial report (still REPORT_READY) neither
  restarted it nor cleared the "overdue" mark, so the rest could stall unnoticed.
- **Instead:** keep a progress timestamp (`orders.result_progress_at`) for events that do not change the status, and
  key the timer on the later of the two. Same check for any future timer (the ACCEPTED stall if labs ever record
  progress without a status change).

## 51. A server-made handle built as "<prefix>:<uuid>" written to a guarded field (2026-11-26, plan 04B review round 2)
- **What:** `patient_link:<uuid>` went to the audit row's actor field, which the identifier guard scans; only a bare UUID
  was exempt, so about 1.2 % of real links (digit groups like `7838-4832-8103`) were refused with a 500 — randomly, so
  fixed test data never showed it and the suite was flaky.
- **Instead:** exempt server-made shapes by provenance (`identifiers.GENERATED_HANDLE_PREFIXES`), never in
  caller-supplied text; test with a property test over many random ids, a pinned failing id, and a test that fails when
  a new prefix appears in the code.

## 52. A notification cap that drops the most important message (2026-11-26, plan 04B review round 2; REPEATED plan 05 round 1)
- **What:** the daily cap on automatic result texts skipped whatever text came after the limit — in practice the "all
  results ready" and "corrected report" texts after a lab's partial reports.
- **Instead:** rank before capping: completion, correction and withdrawal notices are always sent; only the routine
  (partial) ones are throttled.

## 53. A granted UPDATE column is a rewrite path (2026-11-26, plan 04B review round 2; REPEATED plan 05 round 1)
- **What:** column grants stopped most silent changes, but the granted columns still let the service role rewrite who
  acknowledged a critical result, whom an escalation reached, or un-report a test without a correction.
- **Instead:** for every granted column write the LEGAL transitions as a trigger (set once from NULL; only together
  with the fact that justifies it — "not current" only when superseded by its own correction or withdrawn) and test
  each forbidden change as the service role.

## 54. Ordering by `now()` (transaction START) to decide "the latest" (2026-11-26, plan 04B review round 2)
- **What:** "the latest ABHA answer wins" ordered rows by `recorded_at = now()`, the time the transaction STARTED. Two
  near-simultaneous answers: the one that started first but committed last was stored as the older one.
- **Instead:** take the lock first and order by something taken under it — an identity/sequence column or
  `clock_timestamp()` — so the row that commits last is the latest; test with a forced interleaving.

## 55. A test that re-creates database types while the app's connection pool stays open (2026-11-26, plan 04B round 2)
- **What:** the new migration round-trip test (downgrade, upgrade) dropped and re-created enum types; the next test
  file got a 500, because pooled asyncpg connections cache type ids and still held the dropped ones. It looked like a
  flaky CLI test in two full runs.
- **Instead:** dispose every engine (`app.db.dispose_engines()`) before and after anything that re-creates types or
  tables in the test database, and run such a test where a failure is easy to attribute.

## 56. A hand-written copy of an enum in a payload allow-list (2026-11-26, plan 04B review round 3, data C-1)
- **What:** `payloads.OrderStatusCode` listed the order statuses by hand. Round 2 added `CLOSED_NOT_PERFORMED` to the
  enum but not to the copy, so the webhook payload failed validation INSIDE the order's transaction: closing an order
  returned 500 for every clinic connected to an EHR (no webhook secret, no failure — the tests had no webhook on).
- **Instead:** derive every allow-list Literal from its enum (`Literal[tuple(s.value for s in OrderStatus)]`) and keep a
  test that feeds EVERY value of every enum used in a payload allow-list through the validator, plus a check that every
  `EventKind` has a webhook type. Run new state changes once with a webhook configured.

## 57. A transition table keyed only by from/to, with an action that never checks where it starts (2026-11-26, plan 04B round 3, data C-2)
- **What:** the withdrawal path added REPORT_READY/COMPLETED → IN_TESTING to the one transition table; the lab's
  "in testing" action never checked the current state, so a late call from lab software moved a reported (even
  completed) order back. The database trigger allowed it too, because it knows only from/to.
- **Instead:** every action checks its OWN from-states (`states.ACTION_FROM`, `check_action`); moves that exist for one
  path only (backward moves: withdrawal) need that path named (`transition(via=WITHDRAWAL)`), and the database trigger
  checks the same through a transaction-local setting. Keep a property test: every action endpoint × every state —
  only the listed moves succeed, everything else is a 4xx and changes nothing.

## 58. Deleting the operator key file in the same command that revokes the other keys (2026-11-26, verification; repeat of round 1)
- **What:** the cleanup loop printed no status codes (the API was being stopped in the same command), and the key file
  was removed before anything was confirmed: four live-check keys and the operator key stayed active, and a new
  operator key had to be issued to clean up.
- **Instead:** revoke in one command, read every status code, prove the operator key gives 401, and only then delete
  its file and stop the API — in separate steps.

## 59. A settings object whose repr carries secrets (2026-11-27, plan 05 — seen in test output, not in a log)
- **What:** a test referred to a setting that did not exist yet; pytest printed the whole `Settings` object — the test
  database password, the PII keys and the storage keys — into the run's output.
- **Why it matters:** any error message, log line or debugger that prints the settings object does the same with the
  production values. **Instead:** secret settings as `SecretStr` (repr shows `**********`), and a test that
  `repr(get_settings())` contains no secret value (KNOWN-BUGS NB-021).

## 60. Re-using a "safe name" rule for a new place a name is printed (2026-11-27, plan 05)
- **What:** the family app's name goes into every patient text. The plan-02 name rule (`templates._safe`) accepted
  "Call 98765 43210": it recognises one phone shape, not a number split in two.
- **Instead:** a name that reaches a text passes the SAME identifier check as free text in orders
  (`refuse_identifiers_in_text`), with a plain fallback ("your health app"). Look for every other name printed in a
  text (labs, clinics) — NB-021.

## 61. A permission check that reads state before taking the lock its write takes (2026-11-27, plan 05 final, security review)
- **What:** "the app may not answer the ABHA question once the adult patient answered" read the latest answer BEFORE
  `_record` locked the order. A patient's answer committed while the app's request waited for the lock; the app's row
  then landed after it and became the decision — the patient's own "no" was overturned.
- **Instead:** a permission check that reads state must run under the same lock as the write it guards (here: after
  `lock_order`, inside `_record`), and should test the FACT that blocks ("any patient answer exists"), not an ordering
  ("the latest row is the patient's"). Prove it with a second session holding the lock and committing the blocking row.

## 62. A per-recipient ceiling counted across every sender is a weapon (2026-11-27, plan 05 review round 1, security C-1)
- **What:** the per-phone order and text ceilings (built as a DEFENCE against a dishonest app) counted every sender's
  orders, links and texts together. Any family-app user could type a stranger's phone into 9 orders, cancel them, and
  for 24 hours the stranger's own doctor got 429 on new orders and resends, and the stranger's routine texts were held.
- **Instead:** count per (sender, recipient): one sender's actions never block, hold back or refuse another's; never
  refuse a doctor's order with a limit aimed at apps; keep a cross-sender view only as an operator signal
  (`cancelled-order-status`). Test it with TWO senders: A filling the budget leaves B and a clinic untouched.

## 63. Evidence named for what you wish it proved (2026-11-27, plan 05 review round 1, security I-1 / spec M-5)
- **What:** an answer through the order's link + OTP was stored as `PATIENT_LINK` and treated as "the patient decided",
  but on a family order the link and OTP go to the order's phone — usually the account holder's. Plan 06 would have read
  it as the patient's own ABHA consent; and choosing another consent basis skipped the rule entirely.
- **Instead:** name evidence for what it proves (`ORDER_PHONE_LINK`: "the holder of the order's phone"), word texts and
  errors the same way, and apply a protection to every case it is meant for (here both adult-relative bases), not to the
  one the app may choose to avoid.

## 64. A boundary test that only fails at some hours of the day (2026-11-27, plan 05 review round 1, spec I-7)
- **What:** the 18th-birthday test used the database's current time; a regression using the UTC date instead of India's
  date failed only between 18:30 and 24:00 UTC — merged during the Indian working day, it passed.
- **Instead:** give the code one clock seam (`family._clock`) and test fixed moments on both sides of the boundary
  (18:29:59 and 18:30:01 UTC) on every run; prove the sabotage is caught outside the risky hours.

## Repeats found in plan 05 review round 1 (each fixed test-first; the lesson above it still stands)
- **#52 repeated:** the per-phone text ceiling held the FIRST text carrying an order's results link (a critical partial
  result on an app-chosen order left the patient told "contact a doctor today" with no way to see the value), and the
  morning summary promised "the latest link" that did not exist. Rank by what the text carries (a first link is never
  routine), and test the invariant "a visible report ⇒ a working results link was texted".
- **#53 repeated:** `phone_text_holds` got six granted UPDATE columns and no transition trigger (counts lowered, the
  summary stamp cleared → a second summary, a hold moved to another phone). Every new grant gets its trigger in the same
  migration, with a probe per forbidden change as the service role.
- **#41 repeated:** one undecryptable hold row raised inside the summary sweep's single transaction and stopped every
  phone's morning summary, forever, with only an ERROR line. Per-row try/except, stamp and list the bad row, batch.
- **#61 shape:** `lab_patient_contacted` checked "the order is at your lab" before the lock and not after — re-check after
  `lock_order`.
- **#60 follow-up:** lab, clinic and doctor names in texts now pass the same identifier check as app names
  (`templates.safe_name`).

## 65. A NOT VALID check to spare old rows (2026-11-27, plan 05 review round 1, found by the live check)
- **What:** 0047 added "every patient text names its sender" as a CHECK ... NOT VALID, meant for new rows only. PostgreSQL
  enforces a NOT VALID check on every UPDATE as well: the worker's redaction of each pre-0047 patient text (no sender)
  failed every sweep on the dev database (95 ERROR lines in one live run), and a queued old text could not have been
  delivered. The suite never saw it: it always starts from an empty database.
- **Instead:** a rule for NEW rows only is a BEFORE INSERT trigger (0048). A NOT VALID check is right only when every
  later update of an old row must also meet the rule. Run the live checks on the dev database (old rows) after a
  migration and read the worker log for ERROR lines, not only the check's verdict.

## 66. A regex that masks a secret up to the first delimiter (2026-11-27, automated push security review of plan 05)
- **What broke:** the settings repr masked a URL password with `(://[^:/@\s]+:)[^@\s]*@`. A password containing `@`
  (or `:`/`/`) left everything after its first `@` visible, and a URL with an empty user name (`://:pw@host`) was not
  masked at all.
- **Instead:** mask by structure, not by a character class the secret may contain: everything between the user name and
  the LAST `@` before the host (`config._mask_url_secret`), and over-mask when unsure. Test with secrets holding every
  delimiter (`test_a_url_password_is_masked_whatever_characters_it_holds`).

## Repeats found in plan 05 review round 2 (each fixed test-first; the lesson above it still stands)
- **#53 repeated (again):** round 1 made `outgoing_messages.sender_member_id` BUDGET-BEARING (the per-sender text ceiling
  counts it, with the template, the destination and the time) but guarded it with a BEFORE INSERT trigger only, under a
  table-level UPDATE grant: the service role could null the sender, move the time back or rename the template and reset
  a sender's budget. When a ceiling starts counting a table, every column the count reads becomes a guarded column:
  narrow the UPDATE grant to what the code writes and add the UPDATE trigger in the same migration (0049).
- **#41 repeated:** the G-9 valve's key filter (`unreadable_at IS NULL`) had no test that failed without it — the sweep
  swallows its own error, so "0 summaries" looked like success — and `phone-text-status` showed only the newest 200
  rows, so an old bad row vanished. Test a valve by asserting the GOOD work goes on and the bad item is not read again;
  give the operator every flagged row first, with a count.
- **#60 follow-up:** "no phone number in a name" recognised mobiles but not toll-free or landline numbers. The rule is now
  shape-free: no run of 7+ digits, however grouped (`templates.safe_name`, also for app names).

## 67. Telling the owner the ruling instead of what was built (2026-11-28, plan 05 review round 2, security I-3 / spec I-2)
- **What:** ruling G-3 said the app may not override what the phone holder chose, "not cancelling the code the holder
  redeemed". The build blocked re-choice but kept the app's cancel (a recorded builder ruling, with its cost) — while the
  owner note still said the holder's choice "stands". The owner would have confirmed a promise the system did not keep.
- **Instead:** when the build narrows or departs from a ruling, the owner-facing text says the NARROWER thing and its
  cost, in the box and the section; a reviewer checks the owner note against the code, not against the ruling.

## 68. One "sender" key for a member that acts for many accountable parties (2026-11-28, plan 05 review round 2, security I-1)
- **What:** per-(sender, phone) budgets fixed C-1 between apps, but an EHR app is ONE member for all its clinics: clinic
  A's links through a shared EHR used up clinic B's resends to the same patient's phone (429, even with B's own key).
- **Instead:** key a budget on the ACCOUNTABLE party — (sender, clinic, phone) for an EHR's orders — and test with two
  clinics behind one EHR, not only with two separate senders.

## 69. A gate keyed on a claim the caller restates on every request (2026-11-28, plan 05 review round 2, security I-2)
- **What:** SELF_ONLY (pregnancy tests, PSA) checked the relationship sent with THIS order. The same patient reference
  could be "child" today and "self" tomorrow, and an account could hold any number of "self" patients.
- **Instead:** freeze such a claim on the SUBJECT at first use (patients.family_relationship, a trigger, a foreign key
  from the order, a unique "one self per account" index) and refuse a different claim later.

## 70. A message that replaces another and drops what the other said (2026-11-28, plan 05 review round 2, spec I-1)
- **What:** to avoid two texts, the no-doctor critical text replaced the report's results text (G-5). It kept the link
  but dropped "corrected", "the rest will follow" and "some tests could not be done": a corrected critical report reached
  the family as an identical second alarm.
- **Instead:** when one message replaces another, list every fact the replaced one carried and carry each (here the
  report's kind and completeness), with a test per fact.

## 71. A cost told to the owner that nobody measured (2026-11-28, plan 05 review round 2, security I-4)
- **What:** the owner note said "a stranger can still receive up to 10 texts a day from each app"; the same spray
  produced 26 (orders, cancels and resends are ESSENTIAL texts, outside the routine-text ceiling), and clinic/EHR keys had
  no per-phone limit at all, which the note never said.
- **Instead:** state a worst case only after a test (or probe) that counts it, and put the number and the test's name in
  the note; every exemption (here doctor orders) gets its own cost line.

## 72. A refusal inside the one migration step that would fail (2026-11-28, plan 05 review round 2, data M-3)
- **What:** 0043's downgrade refused plainly when family orders existed — but with `transaction_per_migration` the steps
  0048..0044 had already been undone and committed by then: the refusal "worked" after the senders of texts were lost.
- **Instead:** refuse a multi-step downgrade BEFORE its first step (alembic/env.py resolves the path and checks the data);
  keep the step's own check as a backstop; test that the version is unchanged after the refusal.

## 73. A validator whose separator class differs from the shared normaliser's (2026-11-28, plan 05 round 2, automated security review S-1)
- **What:** round 2's fix for "no phone number in a texted name" counted digits in RUNS joined by spaces, dots and dashes
  — its own separator list, narrower than the order-text identifier check's. "Lab 1800,123,4567", "Lab 1800&123&4567"
  and "Lab 1800'123'4567" passed: the name rule allows those characters, the run regex did not join across them.
- **Instead:** for a short field, use a rule with NO separator list at all (here: at most 6 digits IN TOTAL); where groups
  must be joined, reuse the shared normaliser's separator set, never a second hand-written one, and test with every
  character the field allows between digits.

## 74. "Changes only to a registered key" when retired keys stay registered (2026-11-28, plan 05 round 2, automated security review S-2)
- **What:** the round-2 triggers let a protected value change only together with a key-fingerprint change to a
  REGISTERED fingerprint. Retired keys stay registered, so the service role could bounce a row between an old key and
  the current one and swap in another row's encrypted phone at each move.
- **Instead:** a rotation is one-way: TO the current key (one current per kind, unique partial index, set by the owner),
  FROM a key that is not current; a row on the current key is frozen until the next rotation. The remaining gap (a row
  still on the old key can be moved once with another row's ciphertext) needs the ciphertext bound to the row (AEAD
  associated data) — KNOWN-BUGS NB-025.

## Repeats found in plan 05 review round 3 (each fixed test-first; the lesson above it still stands)
- **#70 repeated:** the round-2 morning summary replaced five held texts with one sentence, "ask … to send you a new
  link" — but for an order already at its lab no link can be sent (409), and the "please visit <lab>" of the held
  "stalled" text was dropped. A test asserted "new link" in exactly the state where the API refuses one. Now each order
  gets an instruction for its state AT SUMMARY TIME, and a test per state FOLLOWS the instruction through the API.
- **#67 repeated:** the owner note said "the operator can act / can cancel" and "once it chose, cancel"; no operator
  cancel route exists and the app may cancel at once after the holder's lab drops the order. Check the note against
  routes, not against intentions (grep the router before writing "X can do Y").
- **#71 repeated:** "about 2 SMS segments" for the critical text — it was 3 to 4. Now `templates.sms_segments` measures
  it and a test pins at most 3 for the longest allowed lab name in every report state.
- **#72 repeated inside its own fix:** the "refuse before the first step" guard returned an empty path for
  `alembic downgrade base` (alembic passes None), and 0049's own refusal still sat inside its step. Every data-dependent
  refusal now lives in one table in `app/migration_guard.py`, checked for the whole path before anything runs, with a
  test for `base`, a revision and `-1`.
- **#41 repeated:** the round-2 valve stamped a held-text group dead for good on ANY error (a deadlock between two
  sweeps, a missing key) with no way back. Now: one sweep at a time, only true corruption is stamped, other failures are
  retried and given up after 5 attempts, and the owner can clear a stamp.

## 75. A limit that refuses the action which stops the harm (2026-11-28, plan 05 review round 3, security I-1)
- **What:** the family app's 20-text budget refused its CANCEL too. The unwanted order stayed live and kept sending
  reminders to the very phone the budget protects; on an app-chosen order no link existed, so nobody but the lab could
  stop it, and the lab took a sample.
- **Instead:** never refuse a cancel, a withdrawal of consent or a "stop" for volume. Keep the limit by dropping the
  NOTIFICATION of the stop (recorded as suppressed), not the stop itself — and test "at the limit, the stop is 200 and
  nothing more is sent".

## 76. A trigger function that reads a table without a fixed search_path (2026-11-28, plan 05 review round 3, security M-2)
- **What:** the key-fingerprint triggers queried `key_fingerprints` unqualified and set no `search_path`. PostgreSQL
  searches `pg_temp` first, so a temporary table of that name (the service role may create one on the test database)
  made a forged fingerprint "current" and the guard passed.
- **Instead:** every trigger or function that reads a table runs with `SET search_path = pg_catalog, public, pg_temp`
  (pg_temp LAST, or it is searched first) and names its tables `public.x`; test it with a shadowing temporary table.

## 77. A budget counted by template instead of by who caused the text (2026-11-28, plan 05 review round 3, security M-6)
- **What:** the app's budget counted every ORDER_CODE of the app's orders — including codes the phone HOLDER asked for
  on their own page. The holder could lock the app out of its own resends and cancels; a results-link resend counted
  nowhere.
- **Instead:** mark the cause when the text is written (`outgoing_messages.app_action`, frozen) and count the mark;
  test with a text of the same template caused by someone else.

## 78. "Set once" when the rule is "set to the one allowed value" (2026-11-28, plan 05 review round 3, security M-1)
- **What:** "a redaction replaces the body, once" let the service role write ANY new body (re-word a queued text before
  sending, rewrite any unredacted history) — the database cannot compare an encrypted body with the marker.
- **Instead:** make the allowed value checkable: a redaction sets the body to NULL (read back as the fixed marker), only
  for a template that held a secret and only once delivered; a blank body never fills again. Try every template.

## 79. A database rule whose test passes because of another rule (2026-11-28, plan 05 review round 3, data I-4)
- **What:** the "one SELF per account" index test inserted a row that wrote the GENERATED column `patient_scope`; the
  insert failed for that reason, so dropping the index broke no test — and under real concurrency the index is the only
  guard (a 6-way race made two SELF patients without it).
- **Instead:** a test of a constraint asserts the constraint's NAME in the error, and the race test is deterministic
  (two sessions: the first not yet committed, the second must WAIT and then fail). Prove it with the constraint dropped.

## 80. An ORM Python-side default in an INSERT … SELECT (2026-11-28, plan 07 — caught by the suite before commit)
- **What:** the billing models had `id = mapped_column(..., default=uuid.uuid4)`. SQLAlchemy's `insert().from_select()`
  evaluated the Python default ONCE and put that constant into the SELECT list, so every selected row got the SAME id;
  `ON CONFLICT DO NOTHING` then silently kept only the first row (4 completions → 1 ledger row, "success").
- **Instead:** a table filled by set-based `INSERT … SELECT` gets its ids from the database only (`server_default
  gen_random_uuid()`, no Python default); test a set-based insert with SEVERAL rows and count what landed — and never let
  `ON CONFLICT DO NOTHING` be the only witness.

## 81. Summing integer money in SQL and trusting the Python type (2026-11-28, plan 07)
- **What:** `coalesce(sum(amount_paise), 0)` over a BIGINT column returns NUMERIC in PostgreSQL; asyncpg hands back a
  `Decimal`, which then broke an integer-only formatter ("invalid format string") — and would silently mix types in
  arithmetic elsewhere.
- **Instead:** cast every money aggregate back to BIGINT in SQL (`.cast(BigInteger)`), and keep an AST test that the money
  module never names `Decimal`/`float` (a type that arrives from the driver is not caught by that test: test the value).

## 82. `SELECT … FOR UPDATE` on a table the role may not update (2026-11-28, plan 07)
- **What:** reversing a payment locked the payment row `FOR UPDATE`; the service role has no UPDATE grant on the
  append-only `payments` table, so PostgreSQL refused the lock (42501) → 500.
- **Instead:** on an append-only table, guard a "once only" rule with a unique index (insert in `begin_nested()`, the
  violation → 409), not with a row lock; `FOR UPDATE` needs an UPDATE privilege on at least one column.

## 83. Overruling the design with a government notice without checking for a LATER notice (2026-11-28, plan 07; REWRITTEN in review round 1)
- **What:** the build read NHA's DHIS Corrigendum 6 (20 Nov 2025: ₹20 / ₹5, Nov 2025 – Mar 2026), called it "the latest",
  coded it, and told the owner the design was out of date. The design was RIGHT: Corrigendum 7 (9 Apr 2026: ₹10 to the
  lab, ₹5 to the network, Apr – Sep 2026, plus WASA audit and ABDM v3 conditions) had superseded it — and the project's
  own research appendix already said so. Had the owner extended the window with those defaults, every lab claim would
  have been doubled; April–September 2026 showed "ended" though the scheme paid then.
- **Instead:** before overruling the design with an official document, (1) search for the NEXT notice number
  (Corrigendum N+1, N+2 …) on the issuer's site AND in state circulars that copy it (the national site may not render
  for a script), (2) read `docs/research/` and its raw search notes, (3) quote the notice and its date in the module
  docstring, keep every number a setting, and (4) tell the owner which notice you used and that a later one may exist —
  never "the design is out of date" unless (1) and (2) were done.

## Repeats found in plan 07 review round 1 (each fixed test-first; the lesson above it still stands)
- **#53 repeated, in a new shape — INSERT-shaped rewrites:** the money tables were append-only against UPDATE/DELETE,
  but INSERT stayed granted: the service role could add lines to an issued invoice, a credit note 100× its invoice or
  for another lab, a 50× "bounced" reversal, a counter starting at 500, a number no counter issued, a cross-order ledger
  reversal, a back-dated account. An append-only table still needs INSERT rules for every row that refers to another:
  the referred row's owner, amount, kind and transaction (0054: `issue_xact`, counters `next_no = n + 1`) — each probed
  as the service role with the rule's own message in the error.
- **#61 repeated:** payments took no lock while the reminder pass and the NON_PAYMENT gate read the balance under the
  billing lock: a reminder could text "past grace" for money paid a moment earlier. The writes that change what a check
  reads take the SAME lock, and the check re-reads after taking it; take it BEFORE any row lock the write's foreign keys
  take (billing lock, then the member row), or the two orders deadlock.
- **#67 repeated:** the owner note said "R-01 semantics" for a NON_PAYMENT suspension; under R-01 every patient whose
  order waited at the lab would have been texted to choose again — for a money reason. Write the patient-side effect of
  a switch in the box, in plain words.
- **#72 repeated:** the 0052 downgrade refusal counted billing records but not a lab's own GSTIN — a downgrade silently
  dropped it. Every column a member typed is data to protect, not only the tables we call records.
- **#41 shape:** a lab approved before the first price list, or a month priced with a per-order fee later switched off,
  could never be issued again (every later month waits for it). A refusal that blocks a sequence needs an operator way out
  (earliest price list; `--order-fee-zero`, audited) and a test that walks it.

## 84. A billing (or any cross-module) hook inside another module's transaction (2026-11-28, plan 07 review round 1, spec I-2 / data I-3)
- **What:** plan 06 was told to call `record_abha_publication` inside its ABHA publish transaction. That put billing's
  lock and triggers into a patient's consented push (a billing fault would fail it) and DEADLOCKED with the usage sweep:
  the publisher held the order row and waited for the billing lock; the sweep held the billing lock and waited for the
  order row (proven: "deadlock detected").
- **Instead:** a module records its OWN fact in its own table, in its own transaction, with no import of the consumer;
  the consumer (the billing sweep) derives its rows from that fact later. Write the lock order into the carry-forward and
  test the old deadlock scenario against the new path.

## 85. Eligibility read from a timestamp that every decision sets (2026-11-28, plan 07 review round 1, data I-2)
- **What:** "approved" was `status = APPROVED OR verified_at IS NOT NULL`; `decide_member` sets `verified_at` on a REJECT
  too, so a rejected lab got a billing account, a plan and statements; and `verified_at` is the LAST decision, so a
  re-approved lab started billing late and its earlier completions sat on no statement while reconcile said OK.
- **Instead:** decide eligibility from the CURRENT state, and a start date from the FIRST qualifying event's own record
  (the APPROVE audit row); grep every writer of a timestamp before giving it a meaning.

## 86. An idempotency key that outlives the reversal of what it identified (2026-11-28, plan 07 review round 1, data I-1)
- **What:** "the same payment reference is the same payment" also matched a payment that had been REVERSED: a cheque
  that bounced and was presented again answered 200 with the dead payment; the lab stayed "unpaid" and got dunning texts.
- **Instead:** idempotency matches only the LIVE record; when a reversal frees the key, the next use is a new record
  (`occurrence + 1`, enforced in the database). Test pay → reverse → pay again.

## 87. A rule tested only with one of each (2026-11-28, plan 07 review round 1, data I-5)
- **What:** every reminder test had ONE invoice per lab and the FIFO test's numbers gave the same "oldest unpaid" under
  first-in-first-out and last-in-first-out: texting every unpaid invoice, and applying money newest-first, both passed.
- **Instead:** a rule about "the oldest", "one per X" or an order needs a test with SEVERAL whose answer differs under the
  wrong rule (pay 2,500 against 1,000 + 2,000; two unpaid invoices → exactly one text) — and a killed mutation as proof.

## Repeats found in plan 07 review round 2 (each fixed test-first; the lesson above it still stands)
- **#87 repeated (again):** the "one overdue text per lab" test gave its two invoices the SAME issue day, so "everything
  unpaid" and "everything overdue" were equal and the wrong amount passed; "the FIRST approval" and "the EARLIEST price
  list" were each tested with one record. Round 2's tests use three invoices of different amounts AND due dates (a real
  monthly cycle, the dates moved by the owner in the test), two decisions in different months plus a REJECT, two price
  lists — and each is proven by a killed mutation.
- **#53 repeated (INSERT shape, round 2):** a number was checked against *some* counter (a credit note could take the
  invoice series' number), a counter could move with no document (a gap), and a ₹0 statement for 2099-12 or one linking
  another lab's usage could be inserted. Tie each row to the row that justifies it in the SAME transaction (deferred
  constraint trigger for "a counter moves only with its document"; an issue mark written only by a SECURITY DEFINER
  function the trigger checks) and to its own kind and lab.
- **#67 repeated:** the owner note said "orders patients sent stay with the lab" without the patient's side (24 h before
  an alert, 72 h before the order returns if the lab has stopped working). The box now says it.

## 88. An idempotent "already done → change nothing" that hides a stronger reason (2026-11-28, plan 07 review round 2, L-1)
- **What:** `suspend` was "idempotent: suspending a suspended member changes nothing". Harmless while the reason changed
  nothing — then K-1 made the reason decide whether patients' orders move. A COMPLAINT after a NON_PAYMENT suspension
  answered 200 and changed nothing: an unsafe lab kept, and could accept, the patients' waiting orders.
- **Instead:** when a field starts to decide behaviour, re-read every "already in that state → return" shortcut on it.
  Rank the values (a safety reason beats a money reason), let the stronger replace the weaker (audited, with its
  consequences), refuse the weaker with 409 naming the current value — and test the two orders of arrival.

## 89. A rounding shortfall that the system then chases (2026-11-28, plan 07 review round 2, L-3 / data M-7)
- **What:** equal CGST/SGST made a waiver up to 2 paise short of the amount asked. "Waive everything still unpaid" left
  ₹0.01–₹0.02 owed — which aged into "overdue" and "past grace" texts and made the lab eligible for suspension; a later
  reversal then produced a ₹0.01 credit note.
- **Instead:** an operation meant to CLOSE an amount must close it exactly (a round-off line), remainders below a useful
  minimum are folded in rather than left, and anything that chases money needs a floor below which it never chases —
  test "close exactly" with amounts the arithmetic cannot reach (odd and even), and "a 1-paisa balance never ages".

## 90. A document that names its target, pooled with everything else (2026-11-28, plan 07 review round 2, L-7)
- **What:** credit notes (each NAMES its invoice) went into the first-in-first-out pool with payments: waiving the newer
  invoice filled the older one, the older one then read "paid" (422 INVOICE_PAID) though nobody paid anything, and the
  remaining debt could never be waived; the reminders named a fully waived invoice.
- **Instead:** apply what is addressed to an item to THAT item first; pool only what is unaddressed (payments). Then
  "paid" means paid by money, and a test of "waive B fully, then A" leaves ₹0 owed.

## 91. One global lock where each entity needs its own (2026-11-28, plan 07 review round 2, data M-3)
- **What:** the reminder pass held the ONE exclusive billing lock while it scanned every lab, so every payment, reversal
  and suspension for any lab waited for the whole scan — growing with the number of labs.
- **Instead:** a hierarchy — the global lock SHARED plus the entity's own lock EXCLUSIVE for per-entity work, the global
  lock EXCLUSIVE only for work that spans entities (sweep, issue); commit per entity in a pass; and test that entity B's
  write is not blocked while entity A's is held (and that A's own write IS).

## 92. A migration that UPDATEs a guarded table, tested only on an empty database (2026-11-28, plan 07 review round 2, live migration)
- **What:** 0055 backfilled `document_counters.kind` with an UPDATE; the table's gapless trigger refuses every UPDATE that
  is not `next_no + 1`. The suite rebuilds an EMPTY database, so the UPDATE touched nothing and passed; the dev database
  (with counters) refused the migration ("a document counter only moves up by one").
- **Instead:** a migration that rewrites existing rows of a table with an UPDATE/DELETE guard lifts that guard for its own
  statement (DISABLE/ENABLE TRIGGER inside the migration), and a test downgrades, writes such a row, and upgrades again;
  run every new migration against the dev database (with older rows) before calling it done.
- **#45 shape (round 2, found by a full run):** the fake payment provider made its reference `fake_` + a random uuid
  hex, then sent it through the reference identifier check; about 1 run in 50 the hex held a 12- or 14-digit run and the
  test failed at random. A value the SERVER generates that later passes a caller-text check is generated in a shape that
  can never match (letters only), with a deterministic test that pins a uuid holding such a run.

## Repeats found in plan 07 review round 3 (each fixed test-first; the lesson above it still stands)
- **#87 / #89 repeated (a third time):** the ₹1 "never chase paise" floor was applied to the lab's TOTAL; the only test had
  ONE invoice — the one set-up where "the total" equals "the money being chased". With a newer invoice, 42 paise left on
  an older one aged into "overdue", "past grace" and a NON_PAYMENT-eligible lab. Lesson #93.
- **#79 repeated:** the issue-mark clause of the statements trigger and the "exclusive" part of the lock check could be
  deleted with the suite green — the only test held no lock, so the lock rule refused first. Now one test per rule, each
  setting up everything else legal (the owner writes a VALID mark for the shared-lock test) and naming its rule's words.
- **#30 repeated:** `decide_member` wrote `verified_at` from the API host's clock and a 0055 trigger compared it with the
  database clock ± 5 minutes: 6 minutes of skew → every approval 500. Written with `func.now()` now.
- **#71 / #67 repeated:** the owner was told a stolen service login could at worst issue "a ₹0 statement"; probes showed
  an invoice of any amount with no lines and a silent full write-off. Both are refused now, and the residual in the owner
  note was MEASURED (what the same login can still do through the code's own steps, with or without an audit row).
- **#41 repeated:** one lab whose reminder raised (a contact that no longer decrypts) ended the whole pass for every later
  lab, every pass. A per-lab savepoint, a log line (id + error class) and a FAILED count now.
- **#88 repeated (safety → safety):** a second, different safety reason answered 200 and stored nothing. Recorded now.

## 93. A floor applied to the total instead of to what is chased (2026-11-28, plan 07 review round 3, N-1)
- **What:** "a balance under ₹1 never ages" checked the sum of ALL unpaid money; once a newer invoice existed the sum
  passed ₹1 and the stage was then taken from the oldest invoice with anything left — 42 paise. The texts named "₹0.42 is
  overdue" and the suspension gate passed.
- **Instead:** every threshold applies to the quantity the decision is ABOUT: each stage (overdue, past grace) needs its
  own money ≥ the floor, and a text names an amount only when that amount reaches it. Test it with the small amount on
  an OLDER item and a full newer item at different dates — and a control showing a real ₹1.00 is still chased.

## 94. A test that migrates down and up in the middle of a module (2026-11-28, plan 07 review round 3, N-2)
- **What:** a round-2 test ran `alembic downgrade` / `upgrade` mid-file; the upgrade re-created every database function,
  silently undoing a sabotage installed at session start, so every later test ran against the healthy rules — three
  false "survivors" for the reviewer, and real survivors could hide the same way.
- **Instead:** migration round-trips live in their own module, collected LAST (`test_zz_migrations_*.py`); a mutation
  harness either deselects it or re-applies the database mutation after each test.

## 95. An operator action with no bound, no view and no undo (2026-11-28, plan 07 review round 3, N-3)
- **What:** "TDS awaited" accepted any amount up to 10¹³ paise and any year ("2099-00"): one typo switched dues
  enforcement off for a lab until 2100. No route listed holds, no summary showed them, and the append-only table had no
  way back.
- **Instead:** an action that suspends a control is bounded where it is typed AND in the database (plausible year,
  started period, at most what it can affect, only for an eligible party), visible wherever the control's result is shown
  (the stage, the summaries, a list), and reversible by an audited compensating row — never by deleting.

## 96. An idempotency key narrower than the real thing it names (2026-11-28, plan 07 review round 3, N-4)
- **What:** round 2 keyed payment references by (lab, METHOD, reference) to stop a TDS certificate colliding with a bank
  reference — and one bank transfer typed under UPI, then BANK_TRANSFER, then CHEQUE became three credits. "utr-qz-1"
  and "UTR-QZ-1" were two as well.
- **Instead:** key by what identifies the real-world event (one transfer = lab + money-vs-TDS class + the reference as
  the bank prints it, normalised), not by how the operator classified it; test the same event under every label and
  spelling, and two different events that share a label (another lab's cheque number).

## 97. Secrets or health data on a child process's command line (2026-11-29, plan 06 security review C-3)
- **What:** the optional `fidelius-cli` encryption backend ran `java -jar … <data> <nonces> <private key> <peer key>`:
  the transfer's private key and the plaintext health record sat in the process's argv, readable by any local user
  through `ps` or `/proc/<pid>/cmdline`, and in any crash or audit log that records command lines.
- **Instead:** never put a secret or personal/health data in argv or the environment of a child process. Keep the
  product path in-process (the Python implementation is the only one); a comparison with an external tool is a
  TEST-ONLY helper with throwaway keys and synthetic text, passed by stdin or a 0600 temporary file. A static test
  refuses `subprocess` in `app/abdm` and `app/fhir`.

## 98. A public receiver that trusts "a bearer token is present" and reads the body before its cheap checks (2026-11-29, plan 06 security review C-1 / C-2)
- **What:** the ABDM callback receiver accepted any non-empty bearer token (the plan's P6-6 "presence only" until NHA
  publishes its key), so anyone who knew our URL and a lab's HFR id could post a "consent granted" that became work;
  and it read (and the app-wide NUL check parsed) the whole body before checking the bearer or the facility, up to the
  1 MiB app limit, for an unauthenticated caller.
- **Instead:** a verifier seam (RS256: issuer, audience, expiry, signature against configured keys / a JWKS) used on
  every callback, with the fake gateway SIGNING its callbacks so the path runs in every test; the service refuses to
  start with ABDM on and presence-only checking outside local/test. Do the cheap header checks first, refuse a declared
  Content-Length over the cap unread, then read in chunks and stop at the cap; mark such a route so no app-wide
  dependency reads its body first (`__raw_body__`). Test with a raw ASGI request that counts the bytes handed over.

## 99. A cache or a parser on the unauthenticated path that is not fail-closed (2026-11-29, plan 06 security review C-4 / C-5)
- **What:** the callback-token verifier (#98) refetched the JWKS for every token with an unknown key id and did not
  remember FAILED fetches — a stream of forged tokens turned our server into an amplifier against the key endpoint
  (and a slow one stalled every callback) — and a `kid` that was a list or an object raised `TypeError` (a 500).
- **Instead:** every input of an unauthenticated request goes through a fail-closed path, caches included: time EVERY
  fetch attempt (success or failure), refetch at most once a minute and only for a STRING key id not yet cached, one
  fetch in flight (a lock); type-check every header and claim before use; and wrap the whole check so any unexpected
  exception is the refusal (BAD_TOKEN), logged as its class only. Test with 100 forged key ids against a working AND a
  failing endpoint, and with numeric, list and object `kid`s, a missing `alg`, `alg: none` and a non-JSON header.

## Repeats found in plan 06 security review (each fixed test-first; the lesson above it still stands)
- **#61 repeated (C-6):** ABHA verification read "is this attempt open?" and then called ABDM with the code; two
  concurrent submissions both passed the read and both reached ABDM (two single-use OTP checks, the path to ABDM's
  24-hour block). A check-then-act on a single-use value must CLAIM it atomically first (`UPDATE … WHERE … AND
  otp_submitted_at IS NULL RETURNING …`), and the database must refuse a second claim; test with two concurrent calls.
- **#38 / #17 shape (C-7):** a sender could type ANY ABHA address and have ABDM text codes to its owner, and the
  "address not found" answer told it which addresses exist. Send codes only to an identifier the order carries (a
  request-supplied one only to cross-check another), cap per IDENTIFIER across every order and sender (not only per
  order), and give "not found" exactly the "found" answer (the confirm then answers "not accepted").

## 100. A new action route that re-writes the access rule instead of calling the one its siblings use (2026-11-29, plan 06 security review C-8)
- **What:** `/orders/{id}/abha/verify/*` used `visible_order(...)` without `own_only=True` and its own "X-Actor-Id"
  check. A doctor who may SEE colleagues' orders (the clinic setting) could act on them, and the family-app error
  differed from the other sender routes.
- **Instead:** a new route that acts on an order calls exactly the helpers its siblings call (`visible_order(…,
  own_only=True)`, `require_family_actor`), and its test compares it with a sibling (same status, code and field).
- **#100 repeated (plan 06 security review C-9/C-10):** discovery, link init and link confirm checked only the latest
  ABHA decision, while the publish path also applied the answer's channel and the adult-relative rule — an adult
  relative's order with only the family APP's "yes" was discoverable and linkable, and a phone OTP could bind an order
  already verified to another ABHA address. Every path that sends or serves the same record calls ONE gate function
  (`policy.order_allows` / `order_allowed`), and a binding (verification, care-context address) is never overwritten
  by a different identity; test each sibling path with the same adversarial cases.

## 101. Guard tests that enumerate the schema run only in the FULL suite — run it after every migration task (2026-11-29, plan 06)
- **What:** migrations 0057–0060 added 14 tables and ~30 CHECK constraints in tasks A2–A8, each task running only its own
  test files. The plan-01/02/04B guards (the service role's table allow-list, model CHECK names = database CHECK names,
  the handle-prefix list, the money migration's "nothing downgraded" check) failed for six tasks unnoticed and were
  found by the first full run in A9.
- **Instead:** a task that adds a migration ends with ONE full-suite run (or at least every `test_review_round*`,
  `test_plan*_round*` and `test_zz_migrations_*` module), and the new tables/constraints are added to the guards
  deliberately in the same task.
- **#C2 repeated (plan 04A webhooks, round 1):** the ABDM client relied on httpx's per-read timeout; a gateway that
  never answered held the ABDM loop 30 s per row. Every outbound call gets ONE overall deadline (`asyncio.timeout`).

## 102. Rate-limiting BEFORE authentication on a channel where genuine traffic shares its source with attackers (2026-11-29, plan 06 review round 1, coordinator ruling C-12)
- **What:** round 1's per-address limit on ABDM callbacks dropped a post as RATE_LIMITED before its token was checked,
  keyed on `request.client.host`. Behind a proxy (one address for everyone) or with ABDM's few gateway addresses, a
  stream of junk posts would have dropped ABDM's GENUINE callbacks — a revocation among them: a denial of service on
  consent withdrawal, built as a "security" measure.
- **Instead:** authenticate first; a request that authenticates is never limited by what unauthenticated requests from
  the same source did. Let the limit only cut what FAILED requests cost (rows, log lines, work). Take the caller's
  address from a forwarded header only when the connecting hop is a configured trusted proxy; when the address cannot
  be known, fail OPEN for genuine traffic. Test with many bad requests then a valid one from the same source.

## Repeats found in plan 06 review round 1 (each fixed test-first; the lesson above it still stands)
- **#37 repeated (P-9, CRITICAL, found by two reviewers):** a record transfer checked the consent artefact ONCE, when
  the request arrived; a revocation (or expiry) after that did not stop the queued or half-sent transfer. A permission
  that can be withdrawn is re-checked under a lock immediately before EVERY outbound act (each page), on every lease
  pick-up, and the withdrawal itself cancels queued work in its own transaction. Test: revoke after queueing, between
  pages, expiry while queued, and a lapsed lease after revocation — 0 pushes each.
- **#87 sibling (data M-12):** a leak scan did `secret not in json.dumps(payload)` and failed about once in 600 runs when
  a timestamp contained `13.5`. Scan values, not serialised text: skip timestamps and ids, and match a value only when
  it is not part of a longer number or word (`tests/leak_scan.py`).
- **#92 shape (P-5):** a new unique index on live data (one approved lab per HFR id) had to RELEASE the existing
  duplicates in the same migration, with an audit row each, before the index — the suite's empty database would never
  have shown it; the dev database held 52 duplicates.
- **#38 shape (P-14):** discovery loaded every order of the lab and checked each (about 5 statements per order) inside
  ABDM's 10-second budget. Start from indexed look-ups of the identifiers the request carries; test the statement
  count with thousands of unrelated rows.

## 103. A weaker identity path that ignores a stronger identifier the record already carries (2026-11-29, plan 06 review round 1, coordinator ruling C-13)
- **What:** P-1's demographic path (name, gender, birth year, verified mobile + a phone code) bound an order to an ABHA
  address even when the order already carried an ABHA NUMBER and the request verified none — a person with the same
  demographics and the phone could take a report meant for a known ABHA.
- **Instead:** when a record carries a strong identifier, every weaker matching path must ALSO prove that identifier
  (the request's VERIFIED number equals the order's); the weak path is only for records that carry no identifier. Put
  the rule in the ONE eligibility function every step calls (match, init, confirm), and read the identifier from the
  verified message that offered the match, never from a later step that does not carry it.

## 104. A clock-skew allowance on one side only, between a host-written and a database-written time (2026-11-29, plan 06 review round 1, found by the builder)
- **What:** plan 07's rule "a publication lies between its order and now (5 minutes of clock difference allowed)"
  allowed the difference only above. The order's `created_at` is written by the HOST clock, `published_at` by the
  DATABASE clock; with the database ~2 s behind (NB-020) a report linked within 2 s of its order was refused, which
  looked like a flaky linking test (7 failures in one run, none in the next).
- **Instead:** when a rule compares a time from one clock with a time from another, allow the skew on BOTH sides (or
  write both from the same clock). Test it deterministically by moving one value a few seconds ahead — never rely on
  the machine's current drift.

## Repeats found in plan 06 review round 2 (each fixed test-first; the lesson above it still stands)
- **#72 repeated (data I-2):** round 1 added migrations 0065 (CLINIC answers) and 0066 (discovery matches, ABDM-login
  bindings) without downgrade-guard entries; `downgrade -2` left the database half-downgraded or silently dropped the
  matches. Every migration that adds rows a lower schema cannot hold gets its `DOWNGRADE_REFUSALS` entry IN THE SAME
  TASK, with a test that downgrades with such rows and finds the version unchanged (tests/test_zz_migrations_abdm_r2.py).
- **#87 repeated (data I-6, security M-11):** 12 real survivors on round-1 code, and two "kills" that were false — the
  builder's mutation plugin recompiled each function into a COPY of its module's globals, so a test that monkeypatched
  a module function no longer reached the mutant and failed for that reason (lesson #110).
- **#37 repeated (security I-1):** the per-page check re-read the consent and the agreement but not the REPORT the page
  carried; a report withdrawn as WRONG_PATIENT mid-transfer was pushed (lesson #109).
- **#67 repeated (security I-2):** the owner note said ABDM "cannot be switched on outside local/test" before B8; a
  JWT-configured production start was accepted. A safety claim in a note is a test of the code: write the test of the
  claim, then the sentence (B8 is now a startup refusal in code, `ABDM_B8_FORMATS_CONFIRMED`).
- **#30 repeated (data M-7):** 0067 widened a host-vs-database band instead of writing `orders.created_at` from the
  database clock; kept for now, carried forward (move the column to the database clock; audit the other comparisons).

## 105. A set of "own act" channels widened in one place and not in the other (2026-12-01, plan 06 review round 2, spec I-1; a repeat of plan 05's final Important 2)
- **What:** plan 06 made two more agreement channels "the person's own act" in the gate (`HOLDER_CHANNELS`), but the
  block that stops the family app overturning an adult relative's answer still tested only `ORDER_PHONE_LINK`. A
  relative who said yes with ABDM's code was silently overruled by the app — even by a redundant "yes".
- **Instead:** a rule that two places apply ("whose answer is the person's own") lives in ONE named set
  (`policy.OWN_ACT_CHANNELS`) that both import; a test asserts both read it, and a test per member of the set proves the
  behaviour (three channels, three tests).

## 106. A state change without its audit row, "because it is only housekeeping" (2026-12-01, plan 06 review round 2, spec M-6)
- **What:** round 1 switched 344 dev labs off as the owner role (ledger R1-46) without audit rows; each lab's last audit
  row still said `{"accepting": true}`, so "reversible" depended on a mismatch nobody could see.
- **Instead:** housekeeping goes through the audited route, or the owner-role script writes the audit rows in the same
  transaction and refuses to touch anything outside its intended set (scripts/dev/r1-46-audit-rows.sql).

## 107. "Proof of identity" that the person you are protecting against can manufacture (2026-12-01, plan 06 review round 2, security I-3)
- **What:** P-1 bound an order with no ABHA to an ABHA address on "ABDM's login + the strict demographic match + the
  order phone's code". Whoever holds the order's phone can create an ABHA address with the patient's name, gender and
  year of birth typed in: the demographics added nothing the phone holder could not supply, so the phone code bound.
- **Instead:** list what each piece of evidence proves and who can produce it; a binding needs at least one piece the
  adversary cannot make (here ABDM's VERIFIED, KYC-created ABHA number, checked against the identifier the order
  carries). A record with no strong identifier is bound only by the strongest channel (an OTP to the ABHA's own mobile,
  with the verified details matching the order). **Corrected in review round 3 (T-1 — this "Instead" was itself the
  repeat):** an OTP to an ABHA ADDRESS's own mobile is NOT strong when the patient names the address — the phone holder
  can make the address, with the patient's details typed in, on their own mobile. A patient-named ABHA binds only when
  it is KYC-backed (the ABHA-NUMBER route, or ABDM's kycVerified=true) AND its verified details are the order's patient's.

## 108. An exponential back-off computed in a 32-bit integer (2026-12-01, plan 06 review round 2, data I-1)
- **What:** `power(2, n)::int` overflowed after ~26 throttles or ~30 timeouts (5.7 hours of an outage): no pause was
  recorded, ABDM was hammered, every row ended FAILED, and an inline ABHA-code request returned 500.
- **Instead:** cap the exponent (or `least()` BEFORE any cast), keep the arithmetic in floating point, and test the
  counters far past the cap (30, 40, 100, 1022).

## 109. A send-time check of the permission but not of the thing being sent (2026-12-01, plan 06 review round 2, security I-1)
- **What:** the transfer re-checked the consent, the agreement and the lab before each page — and pushed a report the lab
  had just withdrawn as WRONG_PATIENT, because the page was built from rows read once.
- **Instead:** each outbound unit carries the identity of its CONTENT (the report id) and the check right before the push
  confirms that content is still current; build the unit first, then check, then send (data M-5).

## 110. A mutation harness that recompiles into a copy of the module's globals (2026-12-01, plan 06 review round 2, security M-11)
- **What:** `exec(..., dict(module.__dict__))` gave the mutant its own globals; a test that monkeypatched a module
  function (`transfer.push_page`, `_prepare`) no longer reached the mutant, so the test failed for the wrong reason and
  the mutant counted as "killed" (R-T03, R-T12 were real survivors).
- **Instead:** rebind the recompiled function to the MODULE's own globals (`types.FunctionType(code, module.__dict__,
  …)`), re-register decorated handlers, and prove the harness with a mutant known to survive.

## 111. A replay defence keyed on less than what the token authorises (2026-12-01, plan 06 review round 2, Q-16)
- **What:** the replay store compared only the BODY: the same token with the same body was accepted again on another
  callback kind, another facility header or another request id — a different action under one authorisation.
- **Instead:** bind a one-time credential to EVERYTHING that selects the action (route/kind, tenant headers, request id,
  canonical body), and record a reuse even when another dedupe would have answered first.

## 112. Verifying a signature, then reading the fields from outside what was signed (2026-12-01, plan 06 review round 2, Q-18)
- **What:** the artefact's signature covered `consentDetail`, but its consent id came from the envelope — a genuine signed
  detail could be re-labelled under another consent id and served as verified.
- **Instead:** read EVERY stored or acted-on field from the signed part, and make "verified" require the envelope to
  agree with it.

## 113. A "neutral" status that answers a question about another tenant (2026-12-01, plan 06 review round 2, Q-17)
- **What:** a lab's readiness said `hfr_id_in_use` when another approved lab held the id it sent — any lab could probe
  which HFR ids the network's other labs hold.
- **Instead:** a member's view says only what concerns its own rows (its own audit rows); cross-member conflicts go on
  the operator's view. Test: two members in different cross-tenant situations get byte-identical answers.

## 114. A relaxed rule used outside the condition that justified it (2026-12-01, plan 06 review round 2, Q-19)
- **What:** the self-named ABHA check called the name rule with `number_matches=True` (the relaxation ABDM's verified
  number earns) where no number existed, and an order with no birth date passed on the name alone.
- **Instead:** pass the condition's real value, never a constant; and when the strongest fact (birth date) is missing,
  require another fact the adversary cannot make (ABDM's verified mobile = the order's phone) or refuse with a next step.

## 115. A "kill" or a "survivor" that is about the harness, not the code (2026-12-02, plan 06 review round 2, mutation run)
- **What:** three harness effects in one run: (1) a mutant of a FastAPI ROUTE function patched the module attribute,
  but the router holds the function registered at import — a no-op "survivor"; (2) a pin test did
  `from app.abdm.discovery import strict_match` at module level and so kept calling the ORIGINAL under the mutant;
  (3) a pin with a 61-second future `iat` against a 60-second limit was flaky (the sub-second rounding of "now") and
  "killed" an unrelated mutant.
- **Instead:** mutate a helper or a constant the route reads at call time; in tests that guard against mutants, reach
  module functions through the module (`discovery.strict_match`); keep every boundary test clear of clock rounding
  (exact differences of values from ONE clock, or a margin far from the limit); and read WHICH test killed each
  mutant — an unrelated test is a flaky test, not a kill.

## 116. Checking the person only on the path that looks weakest (2026-12-02, plan 06 review round 3, spec I-1 / security I-2 — a repeat of #31)
- **What:** round 2 compared ABDM's verified name, gender and year of birth with the order's patient only when the
  PATIENT named their own ABHA. An ABHA the ORDER carried — typed by a clinic, or put there by a family app — was
  "confirmed" by the code to that ABHA's mobile alone: a son's ABHA on his mother's order, or the account holder's own
  ABHA on a spouse's order, bound and linked a woman's report into a man's record, and nothing could undo it.
- **Instead:** a binding check compares the PERSON on every path (whoever typed the identifier picks the identity);
  and every irreversible binding has an audited undo for the state in which it is still possible (here: the sender's
  correction before linking, the operator's wrong-patient mark after).

## 117. A fix whose test writes the state the fix reads (2026-12-02, plan 06 review round 3, data I-1)
- **What:** round 2 made an answer to a FAILED/NO_ANSWER row processable — and tested it with
  `UPDATE abdm_requests SET status = 'FAILED', last_error = 'NO_ANSWER'`. The dispatcher never wrote NO_ANSWER
  (`None if ex.error else "NO_ANSWER"`, and a timeout always carries an error), so the fix was unreachable and its
  mutant (D3-06) survived 444 tests.
- **Instead:** produce the state through the real path (here a transport that lets ABDM take the request and fails our
  read, or a proxy 504) — move only TIME by hand, never the state under test; and check that a mutant of the WRITER
  of that state is killed, not only one of the reader.

## 118. Two clocks for one rule, again (2026-12-02, plan 06 review round 3, security I-4 — a repeat of #30)
- **What:** callback tokens were accepted by the HOST clock but remembered (and purged) by the DATABASE clock: with the
  host 300 s behind, a used token was stored already expired, purged, and accepted again with another body.
- **Instead:** a rule that spans two systems uses ONE clock for every comparison (here the database's, read once in the
  transaction that records the token), keeps its records for the widest window either clock could still accept, and
  raises an operator alert when the clocks drift apart beyond the tolerance.

## 119. A mutation run that is "done" while its survivors are real gaps (2026-12-02, plan 06 review round 3, security I-5 / data I-2 — a repeat of #87)
- **What:** the round-2 run pinned its own survivors but five new identity guards (`report_current_ignores_superseded`,
  `patient_rebinds_bound`, `c13_off`, `same_word_prefix`, `no_answer_counts_for_relative`) and three ledger guards
  (D3-03, D3-13, D3-22) had no test that failed when they were removed.
- **Instead:** mutate EVERY guard a round adds (each condition, each branch of a classification), list the mutant per
  guard in the ledger, and for each survivor write the test or the equivalence argument before calling the round done.

## 120. Status documents updated "later" (2026-12-02, plan 06 review round 3, spec I-4 — a third-round repeat)
- **What:** `backend/README.md` and `release-1-progress.md` still said "awaiting round 2" a round later; the owner note
  said artefact signatures were not verified after they were; the plan named setting values that never existed.
- **Instead:** a status update touches CLAUDE.md, README, release-1-progress, the owner note's box and §6/§7, KNOWN-BUGS
  and the plan's rows TOGETHER, and the round's "done" includes a grep for stale phrases ("awaiting round", old setting
  names, superseded rules) with its output kept.


## 121. A cached session kept after the server said it is dead (2026-12-02, plan 06 review round 3, found by the live check)
- **What:** a 401 on a never-retried ABDM call (the M1 OTP request) went straight back without dropping the cached
  gateway session, and the verify route read the 4xx as "ABHA not found — give the same answer": after the gateway
  forgot our session, every patient was told a code was sent and then "code not accepted", until the session expired.
- **Instead:** a 401 always drops the cached credential (re-sending only what is safe to re-send); a failure of OUR
  credentials is never folded into an answer about the user's data — it is "please try again".

## 122. A "no personal data in this text" check that can match inside a random token (2026-12-02, plan 06 review round 3, live check)
- **What:** family-check searched the patient's text for `TG` (a test code) — and the text carries a random link token
  that sometimes contains "TG": a flaky failure unrelated to the code under test.
- **Instead:** remove random tokens (links, codes) from a text before searching it for content, or search for whole
  words.

## 123. A new database rule checked only against the new tests (2026-12-02, plan 06 review round 3, found by the coordinator's full run)
- **What:** 0075 made a FAMILY_APP ABHA answer name the app's own question version (spec M-1) and added the
  `abha_binding_releases` table. The builder ran only the ABDM test files (the full runs were stopped for host load),
  so 25 older tests that seed a FAMILY_APP answer with raw SQL (billing DHIS, results, family) and the app-role
  allow-list test failed in every full run (26 failed, clocks in step) — the commits looked finished without it.
- **Instead:** a migration that adds a CHECK, trigger or table is not done until the WHOLE suite has run once; grep
  the tests for raw INSERTs into the changed table (`grep -rn "INSERT INTO <table>" tests/`) and fix each seed to the
  shape the real path now writes; add every new table to `APP_ROLE_ALLOWLIST` in the same commit.

## 124. Handlers that exist only if some other module happened to import them (2026-12-02, plan 06 review round 3, found by the coordinator's full run)
- **What:** ABDM callback handlers register themselves on import, and only `app/abdm/worker.py` imported the handler
  modules. A process (here: a test run in a different order) that ran `inbox.run_once` without that import found no
  handler for ON_GENERATE_TOKEN, and because a RESPONSE kind needs none, the answer was marked DONE and the link token
  silently lost. The suite passed or failed depending on which test imported the worker first.
- **Instead:** the code that DISPATCHES to a registry loads the registry itself (`inbox.load_handlers()` at the start
  of every pass); a test that a fresh process has every handler (`test_the_inbox_loads_every_handler_itself_in_a_fresh_process`).
  Look for the same shape in every import-time registry (gates, texts, outbox handlers).

## 125. A typed or URL value put into an authenticated request path unchecked (2026-12-03, web review round 1, SEC-1)
**What happened:** the operator's payment-reversal form built `/api/v1/admin/payments/${typedId}/reverse`. A value like
`../../members/<id>/unsuspend#` made the browser send a DIFFERENT operator request with the operator's session.
**Why:** `fetch` normalises `..` and drops `#…`; the client did not check what went into the path.
**Do instead:** build every path with a helper that `encodeURIComponent`s each value and checks the shape the route
expects (UUID, `onf_…`); validate typed ids before the request; a lint rule refuses raw `${}` inside `api()` paths.
**Check elsewhere:** any page that puts a route param or a typed value into a path (operator, lab, clinic pages).

## 126. A clean-up step that removes a folder someone else created (2026-12-03, web plan, two builders in one session)
**What happened:** a builder ran `git worktree add <scratch>/wt <sha> ; …; git worktree remove --force <scratch>/wt`.
The add failed because `<scratch>/wt` already existed — another builder's registered worktree — and the unconditional
remove then deleted that builder's folder.
**Do instead:** use a folder name unique to you (`mktemp -d` or a task-specific name), chain the clean-up with `&&` only
after your own `add` succeeded, and never `--force` remove a path you did not just create.

## 127. A correlated subquery inside another subquery's EXISTS without an alias (2026-12-03, web plan B3)
**What happened:** an alert-count query nested a correlated subquery on `orders` inside an EXISTS subquery that also
referenced `orders`; SQLAlchemy auto-correlated the inner one to the wrong level and it matched nothing (a 500 in the
first green run). **Do instead:** alias the table (`aliased(Order)`) for every nested level and correlate explicitly
(`.correlate(...)`); test the count against the list's own filter on rows that should and should not match.

## 128. A wording change made without searching the tests for the old words (2026-12-03, web plan B2)
**What happened:** B2 changed the "get a new link" sentence; an older exact-wording test in `test_phone_ceilings.py`
failed in every commit until a later fix. **Do instead:** before changing any user-facing text,
`grep -rn "<a distinctive piece of the old text>" backend/tests web/src` and update every exact-string test in the same
commit; then run the whole suite once.

## 129. A start-up wait written as a count of tries (2026-12-03, web plan Part B, found by the coordinator's full run)
**What happened:** two tests that start a real worker or API process waited `for _ in range(50)` (5 s and 10 s). With
the host load average near 200 the full run took 2 h 45 m instead of 22 min, the processes had not finished starting,
and both tests failed although the code was right. **Do instead:** wait on a deadline (`time.monotonic() + 60`) and
stop early if the process has exited (`proc.poll() is not None`); a passing run costs no extra time.

## 130. A message that asks for a step the page does not offer (2026-12-03, web plan D1, found by writing the ABDM journey)
**What happened:** after a patient said "yes" on an order that CARRIES an ABHA, the API answered WAITING_FOR_ABHA_CHECK —
"please confirm your ABHA: ABDM will send a code to the mobile number registered with your ABHA" — and the results page
showed that sentence, but offered the code step only on an order sent WITHOUT an ABHA. The patient was told to do
something no button did; the results were never added. Every unit test passed: each tested its own branch, and none
followed a status the API can return to the step its message names.
**Do instead:** for every status/message the API can send to a page, a test that the page offers the step the message
names (`src/pages/patient/d1.test.tsx`), and a journey that follows it end to end (`e2e/abdm.spec.ts`). The backend's
S-3 "every ABHA text names a step that exists" rule must hold on the web too.
**Check elsewhere:** every API `message`/`notice` rendered as sent (patient, lab, clinic pages) — does a control for its
instruction exist in that state?

## 131. A test-runner pattern that never matches the file the plan names (2026-12-03, web plan D1)
**What happened:** the Playwright `mobile` project matched `/\.mobile\.spec\.ts$/`; the plan's file is
`e2e/mobile.spec.ts` (no dot before "mobile"), so it would have run in the DESKTOP project — at 1280 px, without the
phone checks — and passed. web-e2e.sh also ran `--project=main` only. **Do instead:** test the runner's own
configuration against the real file names (`web/scripts/e2e-config.test.ts`: which project picks up which file) and
run every project the plan names.

## 132. A re-read that unmounts what the person was looking at — hidden by instant test fakes (2026-12-04, web plan D1, found by the first live run)
**What happened:** after acknowledging a critical result, the clinic's order page re-read the ORDER; while that read
took real network time `StateView` showed "Loading…" and unmounted the order view, so the results the doctor had just
reviewed vanished (a second "Show results" — a second review — was needed). The lab profile lost its "Saved." the same
way. Every unit test passed: the fake server answered within the same tick, React batched the "loading" and "ready"
states, and "Loading…" was never drawn.
**Do instead:** keep what a person asked to see ABOVE the read that can be redone (the results are held by the page,
per order id), or keep the data on screen during a reload of the SAME read (`useApi(..., { keepOnReload: true })` —
never across a change of record). Unit tests of any "act, then re-read" flow give the re-read a real delay (50 ms).
**Check elsewhere:** every `onSaved={x.reload}` / `onChanged={reload}` whose child shows a message or holds a draft.

## 133. A harness step written but never run is not a harness (2026-12-04, web plan D1, found by the first live run)
**What happened:** web-e2e.sh's operator person (C4) looked for an ACTIVE OPERATOR membership right after sign-in, but
`create-operator-user` makes it PENDING (the CLI proved nothing about the phone) and sign-in never accepts one — the
first real run stopped at "no single OPERATOR membership". Seven older journeys written "type-checked, NOT run" also
failed on their first run (wrong labels, a dashed reference sliced again, `boolean || text` read as 't', links
replaced by newer texts).
**Do instead:** run every new harness step and journey once before handing it over; when a hold forbids it, say "NOT
run" next to each, and budget the first run's fixes into the next task.

## 134. A public "send" route limited per record only, when every party to the record holds its reference (2026-12-04, web review round 2, SEC2-1 / ruling Z-13)
**What happened:** `POST /patient-links/find {phone, short_ref}` texted the order's phone at most 2 times a day PER
ORDER. The 8-hex reference is not a secret from the order's parties: every clinic, lab and app that handled the order
holds it (and labs see the full phone once they accept). A lab gone bad could make the network text every patient it
ever served twice a day for 90 days, outside every per-phone and per-sender ceiling, with an audit row that named
nobody. Every test passed: each limit was tested on one order.
**Do instead:** a public route that makes the network SEND needs a ceiling per (sender's bucket, recipient) ACROSS
records, a lifetime cap per record, and an audit row naming whose bucket it used — under one advisory lock so two
presses cannot both slip under it. Keep DONT-DO #62: each sender (and each clinic behind an EHR, H-1) its own bucket.
Test it by sweeping the route across MANY records of one sender to one recipient, and across two senders.
**Check elsewhere:** every unauthenticated route that queues a text, a mail or a webhook (renew, find, OTP requests,
sign-up): what bounds the total to one recipient across records, and who can supply the record's "secret"?

## 135. Two expressions of "critical alert open", again (2026-12-04, web review round 2, API2-1 / ruling Z-8 — a repeat of #100)
**What happened:** `_open_critical` (the clinic's list row and `GET /orders/{id}`) counted every alert with
`acknowledged_at IS NULL`, while `/seq`, `?critical=true` and the counts used `open_alert_conditions()` (which also
excludes a withdrawn report's alert). A critical report withdrawn before anyone acknowledged it left a red row and an
"order changed" banner that came back every 30 seconds for ever. **Do instead:** one function per rule, called by
every reader — here `results.service.open_alert_conditions()` and, for a lab, `lab.open_alert_clause(lab_id)` (now
also the lab list's marks, its filter, its count and the clinic phone in its view). A test reads every surface after
the edge case (withdrawal) and expects one answer. **Check elsewhere:** `grep acknowledged_at.is_(None)` outside
`open_alert_conditions`; any Python copy of a SQL rule (`overdue` in `lab._result_view` is still one — guarded by the
B3 equality test).

## 136. "No flag" shown as "in range" (2026-12-04, web review round 2, UX2-1 / ruling Z-1 — supersedes the wording of Y-6)
**What happened:** the patient's results page said "Within the lab's range" under every value the lab sent WITHOUT a
flag, whenever a range was printed. The lab's form made the flag optional ("No flag" by default) and the network keeps
no thresholds, so a potassium of 7.2 with a range of 3.5–5.0 and no flag reached the patient as "within the lab's range"
— false reassurance on the page of the person least able to spot it. The words came from a ruling whose premise ("no
flag = in range") is not true of the data. **Do instead:** say only what the data says. "Within … range" only for the
lab's NORMAL flag; with no flag: "The lab did not mark this value — ask your doctor what it means". The lab's own form
asks before sending a typed value outside its typed range with no flag — a question, never a flag derived on the client.
**Check elsewhere:** every place that turns the ABSENCE of a field into a statement (no flag, no alert, no answer).

## 137. A mark designed for a shape the API never sends — passing on an impossible fixture (2026-12-04, web review round 2, UX2-2 / API2-3 / ruling Z-2)
**What happened:** round 1 moved "a value printed here was corrected/withdrawn" from the report to each VALUE, keyed by
the value's test code. But a cumulative report stores no values for the tests it repeats (`add_report` drops them), and
the mark names the ORDERED test (CBC) while values carry part codes (HB). The per-value mark could never fire; the
report-level sentence was gone; the PDF — which still prints the withdrawn value — had no warning. The test passed on a
fixture that held a CBC value AND a CBC mark, a shape the API never produces. **Do instead:** render what the API's real
shape guarantees (here: every mark at report level, by name, beside the PDF) and guard fixtures against impossible
shapes (`apiShaped` in `src/test/patient.ts`: a report's `corrected_later` tests are never among its own value codes).
**Check elsewhere:** any UI keyed by a code from one table and looked up by a code from another.

## 138. A PUT that sends only the field the person changed (2026-12-04, web review round 2, API2-5 / ruling Z-11)
**What happened:** changing one price sent `PUT /members/me/tests/{code} {price_paise}`. The route is a REPLACE: the
absent `lab_code` became null, so the lab's own code — which its software maps by — was silently erased. The test
pinned the body on a fixture whose `lab_code` was already null. **Do instead:** a PUT sends the whole row (here the
stored `lab_code` with the new price; the bulk form keeps the stored code for a line without one); test it with a
fixture where every other field has a value. **Check elsewhere:** every `api('PUT', …)` in the web — does its body
carry every field the route replaces?

## 139. A button the API always refuses, and its refusal worded as "the order changed" (2026-12-04, web review round 2, API2-2 / ruling Z-9)
**What happened:** the clinic's "Text the patient a new link" was offered in every open state, with a "choose a lab"
option on results orders; the API refuses both (ACCEPTED/SAMPLE_COLLECTED have no link; CHOICE is refused once results
exist) with 409 ORDER_STATE_CONFLICT, which the page turned into "This order changed since you opened it" — false, and
the button stayed for the next press. **Do instead:** offer an action only in the states the route serves, from ONE
table pinned to the backend's rule by a test that reads the backend (`resendStates.test.ts` reads `states.py`), and map
a 409 by its CODE and the API's own words. **Check elsewhere:** every action button whose route has state checks; every
generic "changed" message for a 409.

## 140. Enter in a one-line field sends a clinical write (2026-12-04, web review round 2, UX2-4 / UX2-18 / ruling Z-4 — a repeat of round 1's Y-1)
**What happened:** round 1 fixed implicit Enter submission on the new-order form only. The lab's report form (Enter in
the Unit field attached a half-typed report: patient and clinic texted, a "version" that only a rate-limited correction
can fix) and the clinic's ABHA form (Enter PATCHed a possibly mistyped ABHA) were left. **Do instead:** one shared guard
(`src/ui/form.ts` `noImplicitSubmit`) on every form whose submit writes, enforced by check-safety (`form without the
Enter guard`; a form where Enter is right says so with `implicit-submit: allowed — <why>`). Numbers that identify a
person (ABHA, mobile) are read back in groups before sending. **Check elsewhere:** a fix applied to one form is a rule —
make the tool enforce it on all of them.

## 141. A lost answer, an edit, and a second object under a new key (2026-12-04, web review round 2, API2-9 / API2-29 / ruling Z-15)
**What happened:** one Idempotency-Key per INTENT (Y-3) protected a retry of the SAME body. But after a time-out (the
server may have committed) a person who fixed a typo and pressed again sent a CHANGED body under a new key: a second
order and a second patient text, a second invitation, waiver or TDS hold — with no warning. **Do instead:** remember a
lost answer; hold the first CHANGED press once with "We could not confirm whether … — check … first" (`src/ui/
lostAnswer.ts`); the second press is deliberate. **Check elsewhere:** every create form; any "retry is safe" claim that
holds only while nothing is edited.

## 142. A server-wide catalogue query in a test that means "this database" (2026-12-04, web review round 2, found by the coordinator's full run)
**What happened:** `test_no_transaction_is_open_while_report_files_are_read` counted `pg_stat_activity` rows of the
service role that were idle in a transaction — on the whole PostgreSQL server. The dev API and worker (a live browser run
at the same time) use the same role on the same server, so one of their sessions failed the test although the code was
right. **Do instead:** every `pg_stat_activity` / `pg_locks` check in a test adds `datname = current_database()` (or
the database's oid); grep `pg_stat_activity` in tests after adding one.

## 143. A view kept "for the person" that outlives the data it shows (2026-12-04, web review round 3, UX3-1 / ruling AA-1)
**What happened:** round 2 held the clinic's results above the order's re-reads so an acknowledgement would not need a
second review (#132). The hold was keyed by order id only: after "Reload order" a NEW critical report raised an alert,
the panel looked for it in the held (older) results, did not find it, said "the lab ticked this report as critical
without flagging a single value" and offered "acknowledge" — the value was never on screen. A withdrawn version stayed
"Current version 1". Every test passed: the fixtures never paired the order with the results summary the API sends.
**Do instead:** a held view carries the version marker of what it shows (here the order's `results` summary: report
count, current ids, pending tests) and is dropped — said, focus moved — when a newer read of its source differs; an
action that needs something on screen (acknowledge) checks that THAT thing is in what was read. Fixtures pair the
parent and child reads as the API builds them (`orderWith` in `src/test/clinic.ts`).
**Check elsewhere:** every state "kept across re-reads" — what makes it stale, and who says so?

## 144. A pre-filled field that keeps its judgement after what it judged changed (2026-12-04, web review round 3, UX3-2 / API3-1 / ruling AA-2)
**What happened:** the correction form pre-filled the replaced version's values WITH their flags. A lab correcting 4.2
to 7.2 sent "NORMAL" (the patient read "Within the lab's usual range"); a lab correcting a CRITICAL_HIGH value and
answering "No critical result" still sent the critical flag — the API counts flags, raised a new alert and texted the
doctor against the person's explicit answer. The range question (Z-1) existed in ONE of the two lab forms.
**Do instead:** a pre-filled judgement (flag, tick, answer) is cleared when what it judges changes, and shown as "was:
…"; two answers that the server combines (tick and flags) are checked for contradiction on the page, naming the value;
one helper for every form that sends the same thing (`valueQuestions`, `criticalFlagged`).
**Check elsewhere:** any "edit starts from the old record" form — which fields are conclusions about other fields?

## 145. A draft kept across re-reads but never reconciled with them (2026-12-04, web review round 3, UX3-4 / ruling AA-3)
**What happened:** Z-3 kept the lab's typed report through every re-read; a colleague's report meanwhile took a test
off the list, so its tick disappeared — but the test stayed in the draft and was sent (a "repeat" of a report the PDF
may not contain, or a 409 the person could not resolve: no tick to remove). The identity confirmation stood for a set
of tests that had changed. **Do instead:** after every re-read, reconcile the draft with what the page now offers:
take out what the person can no longer see, SAY so, keep their typing to compare, ask the confirmation again; never
send a field that has no visible control. **Check elsewhere:** every draft kept above a read (#132) — what in it can a
re-read invalidate?

## 146. A screen change from `pagehide` queued for a render that never comes (2026-12-04, web review round 3, SEC3-1 / ruling AA-6)
**What happened:** the claim page dropped a shown API key on `pagehide` (persisted) through React state. React renders
such an update from a scheduler task after the handler — but the browser freezes the page into the back/forward cache
right after `pagehide`, so the cached page kept the key in its DOM until the first render after a restore. The test
wrapped the event in `act()`, which flushed the render synchronously and hid the gap.
**Do instead:** a handler that must change the screen before a freeze or unload uses `flushSync` (or a direct DOM step
that React does not own, like hiding `document.documentElement`); its test dispatches the event WITHOUT `act()` and
asserts at once (`src/pages/public/r3.test.tsx`). **Check elsewhere:** `beforeunload`, `visibilitychange` and
`pagehide` handlers that set state.

## 147. A limit shared by a strong door and a weak door (2026-12-04, web review round 3, SEC3-3 / SEC3-4 / ruling AA-8)
**What happened:** the patient's own "Text me a new link" from an old link (`renew` — proves possession) and `find` (a
phone and a reference — known to every clinic, lab and app on the order) drew on the same per-(sender, clinic, phone)
day bucket, so a third party could spend the patient's self-service. The operator's count was keyed on the sender only,
so a lab sweeping orders from many senders was spread thin and invisible. **Do instead:** the weaker door must not
spend the stronger door's allowance (record the door — `patient_links.self_via`); count abuse per EVERY party that holds
the secret (sender, clinic, lab, the recipient across senders). **Check elsewhere:** every limit shared by two routes of
different strength; every operator count keyed on one party.

## 148. A test that asserts which index the planner picks (2026-12-04, coordinator full run P1)
**What happened:** `test_find_uses_the_primary_key_index` asserted `orders_pkey` in the EXPLAIN of the `find` query. The
query has two indexed conditions (the id range and the phone digest); in the builder's run the planner used
`orders_pkey`, in the coordinator's full run it used `ix_orders_sender_phone_created` with the id range as a filter —
equally an index lookup, no table scan. One run of 2411 failed for a planner choice, not a bug. **Do instead:** assert
the rule the test protects (no `Seq Scan` with sequential scans off; the id compared as a UUID range, never `(id)::text`
/ `LIKE`), and check index USABILITY on the one condition alone (`EXPLAIN` of the id range by itself uses
`orders_pkey`); re-prove the test against its mutant. **Check elsewhere:** every `EXPLAIN` assertion on a query with
more than one indexed condition.
