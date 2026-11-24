# What already exists inside the EHR: Pharmacy Network and ABHA Identity services

> Research note, written 2026-11-19 (web research done the same week).
> **Question asked:** How do the current pharmacy and ABHA identity services work, and are they production-ready?
> Copied word for word from the research conversation. Items marked as unconfirmed there are still unconfirmed.

---

## Part 1 — How they work

Both services run, but only one is connected to the platform. Pharmacy Network is live and handles real e-prescription sends. ABHA Identity is running but nothing uses it.

## 1. Pharmacy Network (port 8024, live and in use)

It's a separate service with its own database and its own API keys. It doesn't use the platform's login system.

**When can a prescription go to a pharmacy?** Only when three things are all true at the moment of sending:

| Check | Who sets it |
|---|---|
| Identity is `APPROVED` | An operator. Evidence is required, and identity can also be suspended across the whole network. |
| Email channel is `CONFIRMED` | Only the pharmacy itself, by completing the emailed link. An operator can't mark it confirmed by hand; they can only revoke or mark it bounced. |
| Our link to the pharmacy is `ACTIVE` | The calling client: opt in, suspend, reactivate. |

There's deliberately no stored "can send" yes/no column. It's worked out fresh in one database query each time (`pharmacy-network-service/app/repositories/pharmacy.py:38`).

**Getting a pharmacy enrolled:**
1. A hospital nominates the pharmacy (`/clients/me/nominations`), or the pharmacy signs itself up through the public `/enrol` endpoint (rate-limited, no key needed).
2. The service emails a single-use link that lasts 14 days. Opening it shows the pharmacy's current details without using up the link (`/pharmacy-enrol` page).
3. Submitting the form confirms the email channel.
4. An operator approves the identity.
5. The hospital's link becomes active, and the pharmacy can now receive prescriptions.

**How the platform uses it:** `medication-service/app/services/dispatch_service.py`
- `create_draft` only accepts signed prescriptions, all for the same patient.
- `send` asks the network live, every time, for the pharmacy's delivery address (`GET /pharmacies/{id}/delivery`). A 404 means "do not send". It never falls back to an address it saw earlier.
- If the send goes ahead, it writes these in one database transaction: status changes to SENT, a local copy of the pharmacy details, a single-use link for the pharmacist portal, and a `dispatch.sent` event.
- The pharmacist then works in `/pharmacy-dispatch?token=…`, where they can edit, message, and decline.

**Live state (checked just now, read-only):**
- There's one pharmacy: "Lotus Care Pharmacy – TEST ONLY", Bengaluru, India, approved and confirmed.
- There are two API keys: `network-operator` and `mount-sinai`.
- Through Kong, the list of pharmacies we can send to returns 200 with that one pharmacy when called with medication-service's key, and 401 without a key.
- `prescription_dispatches` has 14 COMPLETED, 2 OPENED and 1 DECLINED.

**Things worth knowing:**
- **There's only one key for the whole platform.** medication-service sends the `mount-sinai` key for every request, whichever organisation is prescribing. So the per-client check is really per-platform, even though a comment in the code says it answers per organisation. That's harmless with one organisation, but with several they would all share Mount Sinai's pharmacy list. I haven't filed this or fixed it.
- **The data fields are US-shaped** (`ncpdp_id`, `npi`, `state_licence`, `country` defaulting to `US`), but the only pharmacy is in India. There's no field for an Indian drug licence number.
- **Some steps are manual.** Bounced emails aren't detected automatically (KB-080). Expired invites need someone to call `reissue-invite`, because nothing runs on a schedule.

## 2. ABHA Identity (port 8028, built but not connected)

**What it does:** it's the first two phases of an ABHA (India's national health ID) integration, without the connection to the national ABDM gateway:
- **Storing the number safely.** It keeps a keyed fingerprint of the ABHA number for lookups, an encrypted copy for display, and a masked copy (`XXXX-XXXX-XX-0123`). It never stores the plain number, and has no Aadhaar column at all.
- **Linking to patient records.** Each hospital (tenant) links the ABHA to its own patient ID. Links are retired, never deleted.
- **Finding duplicates.** The same ABHA at the same hospital under two patient IDs is flagged as a duplicate. The same ABHA at a different hospital is treated as normal, not a duplicate.
- **Other features:**
  - insurance coverage records (PM-JAY and ESIC), with encrypted member IDs
  - a reconciliation report against local patient IDs
  - per-hospital erasure under India's data protection law (DPDP)
  - an audit log that can't be edited and doesn't contain patient identifiers
  - a check-digit test on ABHA numbers that only warns, because it has never been run against a real issued number
- **Access control.** It has its own API keys (TENANT and OPERATOR roles). Every write must include `X-Actor-Id`, but that value is recorded, not verified.

**How it's connected:** it isn't.
- The Kong route is commented out in `api-gateway/kong.yml:2314`; through Kong it returns 404.
- The frontend has no ABHA code, and no service calls it. It only answers locally on `127.0.0.1:8028` (`/health` and `/ready` are green).
- This matches your earlier decision that ABHA is out of scope.

**Live data is load-test data:** 2,099 identities, 2,104 links across 138 tenants, and 892 API keys (812 of them inactive). 11 numbers failed the check digit, and there are no coverage records.

**Before it carries real traffic** (from its README, still true):
- It connects to the database as the `postgres` superuser. The restricted `abha_app` role exists but isn't used, so hospital-to-hospital isolation relies only on the filters in its database queries.
- The Kong rate-limit plugin has to be switched on together with the route, never the route alone.
- Its rate limiter only counts within each running copy of the service.
- The only signal that it's overloaded is the `abha_shed_total` metric, and nothing collects it.

I read the code and probed both services live, but didn't run either test suite or test anything in a browser.

---

## Part 2 — Are they production-ready?

No. Neither one is production-ready yet, but they're at different stages.

## Pharmacy Network: works end to end, but only as a local test setup

**What's already production-ready:**
- The code is committed: `pharmacy-network-service` and `medication-service/app` have 0 uncommitted files.
- It's included in `docker/docker-compose.production.yml`.
- It connects to the database as the restricted `app_user`, not the superuser.
- Sending checks the pharmacy live through Kong every time, and real dispatches have gone through (14 completed).

**What's still set up for testing:**

| Item | Current value | What production needs |
|---|---|---|
| Email | `SMTP_LOCAL_CAPTURE=true`, host `clinic-test-mail` | A real mail server. Today no email leaves the machine; invites and pharmacist emails go to a local test inbox. |
| Links in emails | `PORTAL_BASE_URL=http://127.0.0.1:3100` | The real public web address. Today a pharmacist outside this machine couldn't open the link. |
| Pharmacies | One, named "TEST ONLY" | Real pharmacies enrolled and approved with real licence evidence. |
| API keys | One `mount-sinai` key used for every organisation | One key per organisation, or the per-client check doesn't mean anything with more than one organisation. |
| Indian licence data | Only US fields (NPI, NCPDP, state licence) | A field for the Indian drug licence number, if India is the target. |
| Bounced emails | Detected by hand only (KB-080) | Automatic bounce handling, or a written process for handling them. |

Three of your open checklist items also block it:
- **R22:** real secrets management plus a security and privacy review.
- **R23:** deploying to a real staging environment. It has only been rehearsed locally.
- **R26:** a pharmacist reviewing the formulary, plus usability testing with Indian staff.

## ABHA Identity: not connected, and not production-ready

It runs, and its own code is careful, but:
- **Not connected to anything.** There's no Kong route, no frontend screen, and no service calls it. It isn't in the production compose file either.
- **Connects as the database superuser** (`postgres`), so the restricted role and the hospital-to-hospital isolation in the database aren't enforced.
- **The data is all load-test data**: 138 fake hospitals and 892 API keys.
- **No real ABHA verification.** It doesn't talk to the national ABDM gateway, so it stores and de-duplicates numbers but can't check that one belongs to the patient. That needs ABDM sandbox access and certification.
- You marked it out of scope earlier.

So Pharmacy Network is close: the work left is mostly configuration, operations and real-world sign-offs, not new code. ABHA would need the Kong route, frontend work and the database role switch before it's even usable.
