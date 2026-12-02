# Web App Dashboards (plan WEB) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> Page tasks go to the `frontend` agent, Part B tasks to the `backend` agent; the `reviewer` agent checks every task
> (CLAUDE.md "How work is done here"). Read `.claude/skills/clinical-frontend-patterns/SKILL.md` before any page.
> **Revised after plan review round 1** (3 reviewers; coordinator rulings W-1..W-12 in
> `.superpowers/sdd/2026-12-03-plan-web-dashboards/fix-plan-r1.md`; the change list is at the end of this file).

**Goal:** One React + TypeScript web app in `web/` that gives every party without software of its own a door to the
network — sign-in, clinic (doctor/staff/admin), lab, patient link pages and operator dashboards — calling only the same
public API as everyone else, plus the backend reads and routes the pages cannot work without (above all O-5, the
patient's own "send me a new link", which blocks real patients today).

**Architecture:** A single-page app built by Vite, served on the SAME origin as the API (Vite's proxy locally, the
hosting proxy later), so the API needs no CORS and the browser never sends credentials to anyone else. Dashboard people
authenticate with the existing session token in an `Authorization: Bearer` header plus `X-Membership-Id`; patients with
the existing link → OTP → `X-Patient-Token` door. Every screen reads through one small typed API client whose types are
generated from the published OpenAPI schema (operator routes, kept out of that schema, get hand-written types that name
their backend source). Reading an order never reads its results: a clinic person's results read is their REVIEW (ruling
E-7 — it clears flags), so it happens only on an explicit "Show results" press; the order page learns about open flags
and changes from new patient-free reads (`open_flags`, `/seq`).

**Tech Stack:** Node 22 LTS, React 19, React Router 7, TypeScript 5 (strict), Vite 6, Vitest 3 + jsdom + Testing
Library, axe-core, Playwright (Chromium) + @axe-core/playwright, openapi-typescript. Backend additions: Python 3.12,
FastAPI, SQLAlchemy 2, Alembic, PostgreSQL 16 (as in `backend/`).

**Spec:** `docs/superpowers/specs/2026-11-23-lab-order-network-design.md` (§3, §4, §5, §7.4–7.5, §8.2, §9, §10, §12–13),
with the user-facing parts of the PROPOSED amendments notes `docs/superpowers/specs/2026-11-2*-amendments-*.md` (incl.
amendments-orders §9 "seeing is not acting"), the "web plan" obligations in
`docs/superpowers/plans/plan-01-carry-forward.md`, and rulings R-01 and R-05 in `release-1-progress.md`.

## Global Constraints

- **Separation:** never read, list, import or call anything in `../online-clinic`. The web app is a CLIENT of the public
  API exactly like the owner's EHR or any outsider: no private endpoint, no special key, no backend shortcut.
- **One origin, no CORS:** the browser talks only to its own origin; `/api/*` is proxied to `http://127.0.0.1:8300`.
  Do NOT add CORS middleware to the backend. Ports: web `5173` (`--strictPort`; `PUBLIC_WEB_BASE_URL`'s default, so the
  links in texts work), API `8300`.
- **Credentials (W-2):** the dashboard session token and the patient's link/session tokens live in `sessionStorage`
  only, each with `lastActivityAt`. `sessionStorage` is NOT "gone when the tab closes": browsers restore it with a
  restored tab or session. So on every app start the stored session is treated as live ONLY if its idle limit has not
  passed and the page was not restored from history (`performance.getEntriesByType('navigation')[0].type` is
  `back_forward`); otherwise the app calls `POST /auth/sign-out` and clears it. NEVER `localStorage`, IndexedDB or
  cookies; never an API key in the browser (a key shown once stays in component memory). The web app never sends
  `X-API-Key` or `X-Actor-Id`. Cost (stated to the owner): a tab opened by hand starts signed out — one OTP per tab.
- **No patient data** in browser storage, URLs, page titles, `console.*` or error reports. Only ids in URLs
  (`/orders/<uuid>`). Link, invite and key-claim tokens are removed from the address bar at once (`replaceState`).
- **No form drafts saved anywhere** (the skill's "auto-save drafts" pattern is NOT used); dirty forms warn before leaving.
- **Every creating write** sends an `Idempotency-Key` made once per user intent, reused on every retry of that intent;
  buttons disable while a write is pending.
- **Results are read only on a person's explicit press** ("Show results — this records that you reviewed them"),
  never on page open, window focus, timers or polling (W-1, ruling E-7). Notices about corrections, withdrawals and tests
  not performed are drawn from REPORT DATA (versions, dates, reasons, `tests_not_performed`, `corrected_later`) so they
  survive the flag being cleared; the order page learns which flags are open from `open_flags` (B7).
- **Neutrality on the client (W-8):** every lab list renders in the SERVER's order. The only re-ordering is the
  server's `sort=distance|price`; no client sort, filter, de-duplication or top-N on lab rows (design §5).
- **Caching (W-5):** every `/api/v1` answer carries `Cache-Control: no-store` (B8); HTML is `no-store`; hashed assets
  under `/assets/` are `public, max-age=31536000, immutable`.
- **Phones (W-5):** viewport meta without `maximum-scale`; code split per area (`React.lazy`); the patient pages (`/o`)
  load ≤ 150 KB of gzipped JavaScript; every request times out after 25 s as a `network` error; a `<noscript>` and an
  unsupported-browser message; `/o` works at 360×640 on Chrome's "Slow 3G" with 4× CPU slowdown, without sideways
  scrolling.
- **Clinical display:** status, urgency, flags and alerts are ALWAYS colour + icon + words; result values, units,
  ranges and codes in a monospace face, shown exactly as the lab sent them — never converted, rounded or re-unit-ed —
  beside the test's NAME; critical results are a non-dismissable `role="alert"` panel, never a toast; every results view
  carries a fixed patient header (name, age/sex, order reference).
- **Money:** integer paise from the API; on screen `₹12,34,567.89`; typed rupees parsed to integer paise by string
  arithmetic, never `parseFloat(x) * 100`.
- **Time:** the API speaks UTC; screens show India time with "IST"; date-only fields are never shifted by a time zone.
- **Text:** English only in release 1, every user-facing string in `web/src/text/` (translatable, design §2); wording
  the API sends (`notice`, `suggestion.text`, `message`, `critical_notice`, `correction.text`, the orderer texts) is
  rendered as sent, never re-worded on the client; names in any script render whole (`dir="auto"`, text nodes only).
- **Accessibility:** WCAG 2.2 AA; axe-core 0 violations in unit tests and 0 serious/critical on a crawl of every route
  per role in Playwright; keyboard-only use works; focus trapped in dialogs; `aria-live` regions announce only on change,
  `assertive` only for critical alerts.
- **Security headers** on every HTML response (dev preview now, the hosting proxy later) — the exact CSP string:
  `default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self';
  frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'`, plus
  `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`, `Cross-Origin-Opener-Policy: same-origin`,
  `Cross-Origin-Resource-Policy: same-origin`, `Permissions-Policy: geolocation=(self), camera=(), microphone=()`.
- **Dependencies:** only those listed in Task A1. Adding any other package needs the owner's OK.
- **Backend tasks** follow `CLAUDE.md` engineering rules 8–15 and `.claude/agent-memory/shared/DONT-DO.md`: migrations
  `0076` (B1a) then `0077` (B4) — check `ls backend/alembic/versions` first; every migration with its
  `app/migration_guard.py:DOWNGRADE_REFUSALS` entry (DONT-DO #72), CHECKs created VALID (#65), the FULL suite after every
  migration task (#101) and a grep for raw SQL writes the new rule would break (#123), applied to the dev database with
  its older rows (#92); ruff clean; new audit/outbox payload types in `app/payloads.py`; any new server-made handle prefix
  in `app/security/identifiers.py:GENERATED_HANDLE_PREFIXES` (#51); literal routes before `/{id}` routes (rule 11); every
  new public route in `backend/README.md` "Public endpoints and the proxy"; after each B task, `cd web && npm run
  api:types` regenerates the client types. Each new or changed test names the code change ("mutation") it kills.
- **Evidence:** "done" only with the command, status and response shown (CLAUDE.md rules 1–7). Commits only when the
  owner asks (rule 18); the "Commit" steps apply only then.

## Review Focus

1. **A screen left open past its session, or a tab restored the next morning** (idle sign-out, server idle expiry,
   12-hour expiry, sign-out elsewhere, browser session restore): no patient detail is shown; the person lands on sign-in
   with a safe return path. Tests: A5 `clears_patient_data_on_invalid_session`, A5 `restored_tab_after_idle_limit_signs_
   out`, B4 `test_second_request_after_idle_refusal_still_401`.
2. **Double click / flaky network on a creating write** (place order, attach report, record payment): exactly one
   thing is created. Tests: A2 `retry_reuses_the_same_idempotency_key`, A11 `double_click_places_one_order`, A16
   `double_click_attaches_one_report`.
3. **The order changes while someone has it open** (a withdrawal, a correction, a cancel, another person's
   acknowledgement): a non-dismissable "This order changed since HH:MM IST" banner, and 409 `ORDER_STATE_CONFLICT`
   re-reads instead of a stale button. Tests: A13 `withdrawal_while_open_shows_changed_banner`, A2
   `conflict_is_classified_reload`, A12 `conflict_rereads_the_order`, A15 `accept_after_cancel_rereads`.
4. **A clinician acts on the wrong patient or the wrong version** (a superseded value read as current; a report attached
   to the wrong order): the fixed patient header, superseded values in a collapsed "do not use" region, and the lab's
   explicit "this report is for …" confirmation. Tests: A13 `superseded_values_are_collapsed_and_marked_do_not_use`, A16
   `attach_needs_the_patient_confirmation`.
5. **The patient's phone browser reloads or restores the tab** while they switch to the SMS app (mobile browsers
   discard background tabs), on a slow network: the flow survives, and a shared family phone does not keep results open.
   Tests: A20 `reload_after_switching_to_sms_app_keeps_flow`, A21 `results_visit_ends_after_10_idle_minutes`, D1 mobile
   project.

---

## Decisions made in this plan (plain English; every one can be reversed by the owner)

| # | Decision | Why | Cost if wrong |
|---|---|---|---|
| WD-1 | **Same origin, no CORS.** | The API uses no cookies and has no CORS; no other website can read its answers. | The hosting proxy must serve both under one name. |
| WD-2 | **No CSRF tokens.** The API trusts only an `Authorization` header our code adds; a browser never adds it to another site's request. | Matches today's sessions (`app/auth/deps.py`). | If sessions ever move to cookies, CSRF protection becomes mandatory. |
| WD-3 | **Tokens in `sessionStorage` with `lastActivityAt`**, checked on every start (W-2). | Survives a reload (phones reload tabs) but a restored tab past its idle limit is signed out, server-side too. | Malicious script on our page could read them — hence the strict CSP. One OTP per hand-opened tab. |
| WD-4 | **Idle: 15 minutes in the browser (1-minute warning), 30 minutes on the server (B4)**; while a person is active the browser sends a keep-alive `GET /auth/me` at most every 5 minutes; background count routes never keep a session alive (decided by ROUTE on the server). | Carry-forward P-07; the 30-minute critical escalation runs on the server whatever the browser does, and the doctor is texted. | A doctor reading for 15 minutes without touching the screen signs in again (one OTP). |
| WD-5 | **No data library.** One `useApi` hook with five states and explicit `reload()`; one `usePoll` for background routes only. | Fewer packages; an automatic re-fetch of results would clear clinicians' flags (E-7). | A little more code per page. |
| WD-6 | **Generated API types**; hand-written only for operator routes, each naming its backend file. | Rule 15. | Operator types can drift; D1's journeys catch it. |
| WD-7 | **Report PDFs:** "Get the PDF" asks for the 5-minute link, then "Open PDF" (new tab, `noopener noreferrer`) with the minutes left; never an `<iframe>`; only URLs of the form `/api/v1/files/onf_…`. | The API answers PDFs with `CSP: sandbox`; a click-opened tab is not blocked. | Two clicks. An already-open PDF tab stays open after idle sign-out (OD-W10). |
| WD-8 | **Lab location from the pincode's centre** (B5); approximate pincodes refused for a lab location; no map pin. | Carry-forward: never typed coordinates; a map pin needs a third-party tile service. | A lab far from its pincode's centre lists a little off. |
| WD-9 | **Background reads are count-only and patient-free** (B3 counts every 60 s; B7 `/seq` every 30 s while an order is open), never audited. | Polling the audited order list would write ~720 audit rows per open screen per day. | More routes to keep in step with the list's visibility (tested by equality with the list). |
| WD-10 | **Opening an order does not read its results** (W-1). The order shows `open_flags` and a "Show results" button that says it records the review. | E-7: the clinic's results read clears flags for everyone; it must be a person's decision. | One extra press. |

## Owner decisions this plan needs (built with the recommendation; nothing here decides money or law)

- **OD-W1 Downloads:** permission for `npm install` (about 15 direct packages and their dependencies) and
  `npx playwright install chromium` (~150 MB). Task A1 stops until the owner says yes.
- **OD-W2 Idle times:** 15 minutes in the browser, 30 on the server, keep-alive every 5 minutes of activity (WD-4)?
- **OD-W3 O-5 design (B1a–B1d), updated by W-3:** a fresh link is texted ONLY to the order's own phone, through a new
  essential text `PATIENT_NEW_LINK` (needs DLT registration); at most **2 self-requested links per order per India day and
  1 per order per 10 minutes**, never shared across senders and never using up the clinic's resends or the per-phone
  routine-text ceiling; RESULT links only for orders whose latest report is under `PATIENT_SELF_LINK_RESULTS_WINDOW_DAYS`
  (default 90 days — confirm the window); the page's answer is identical for a hit and a miss, but the TIME it takes is
  not (measured and recorded in the owner note — accepted); **the proxy limit on `/patient-links/renew|find` is a
  go-live gate** (NB-022); the morning-summary sentence (B1d) waits for this answer and DLT registration.
- **OD-W4 Consent-basis wording** on the patient's page for family orders (B2; family note §12 (a)): four fixed
  sentences, or hide them? With the lawyer (OD-2).
- **OD-W5 Map pin** for lab locations later (WD-8)?
- **OD-W6 "New / reviewed" marker (O-7):** what counts as "reviewed"? Not built (ledger).
- **OD-W7 Step-up for dangerous admin acts (security I-6):** a fresh OTP before creating an API key, inviting a staff
  member with an admin role, rotating the webhook secret, or a contact change — or at least a text to all the member's
  admins when a key is created. NOT built in this plan; recorded as KNOWN-BUGS NB-034 (D1).
- **OD-W8 Operator sessions:** a shorter idle limit for operators and a step-up OTP before approve / suspend / waive /
  wrong-ABHA. Not built; recorded in NB-034.
- **OD-W9 Shared family phones:** the patient pages end the visit after 10 idle minutes once results are on screen (built
  with 10; `VITE_PATIENT_IDLE_MINUTES`). Confirm the number.
- **OD-W10 Known limitation:** a report PDF already open in another tab stays visible after an idle sign-out (the
  browser owns that tab). Documented in `web/README.md` and the owner note; accept?
- Already open elsewhere and NOT decided here: Q-R3-1, Q-R10, Q-R6, OD7-4, Q-A12, Q-7, NB-007, NB-028, member status
  texts, the ABDM publish-status wording (OD6-7).

## Routes the pages call

Auth: **S** = dashboard session (`Authorization: Bearer ons_…` + `X-Membership-Id`); **P** = patient
(`X-Patient-Token`); **N** = none (public, proxy-limited); **T** = token in the path (public). NEW = added by Part B.

| Area | Method + path | Auth |
|---|---|---|
| Sign-in | `POST /api/v1/auth/otp/request`, `POST /api/v1/auth/otp/verify` | N |
| Session | `GET /api/v1/auth/me` (also the keep-alive), `POST /auth/sign-out`, `POST /auth/email/confirmation-request`, `POST /auth/email/confirm`, `POST /auth/pending-memberships/{id}/accept\|decline` | S |
| Joining | `GET\|POST /api/v1/public/invites/{token}`, `GET\|POST /api/v1/public/api-key-claims/{token}`; NEW `GET /api/v1/public/pincodes/{pincode}` (B5) | T / N |
| Own member | `GET\|PATCH /members/me`, `/members/me/eligibility`, `/sendability`, `PUT /members/me/accepting-orders`, `PUT /members/me/order-visibility`, doctors (`GET\|POST`, `…/{id}/deactivate\|reactivate\|link-me\|unlink`), evidence, memberships (+ revoke), staff-invites (+ revoke), app-authorisations (+ revoke), `GET /directory/apps`, api-keys (`GET\|POST`, `DELETE /{id}`), `POST /members/me/webhook-secret`, `GET /members/me/webhook-deliveries`, `POST …/replay-failed`, `POST …/{id}/replay`, `POST /members/me/nominations` (all under `/api/v1`) | S |
| Catalogue / list | `GET /catalogue/tests`, `GET /lab-list`, `GET\|POST /lab-shortlist`, `POST /lab-shortlist/{lab_id}/remove`, `GET /members/me/tests`, `PUT /members/me/tests/{code}`, `POST …/{code}/withdraw`, `POST /members/me/tests/bulk` | S |
| Clinic orders | `GET\|POST /orders`, `GET /orders/{id}` (+ NEW `open_flags`, `viewer_actions` — B7), NEW `GET /orders/{id}/seq` (B7), NEW `GET /orders/alert-counts` (B3), `POST /orders/{id}/cancel`, `POST /orders/{id}/resend-link`, `GET /orders/{id}/results` (on a person's press only), `POST /orders/{id}/results/{rid}/download-link`, `POST /orders/{id}/critical-alerts/acknowledge`, `GET\|PATCH /orders/{id}/abha`, `POST /orders/{id}/abha/verify/start\|confirm` | S |
| Lab | `GET /lab/orders`, `GET /lab/orders/{id}` (+ NEW `short_ref` — B7), NEW `GET /lab/orders/{id}/seq` (B7), NEW `GET /lab/orders/alert-counts` (B3), `POST /lab/orders/{id}/accept\|decline\|release\|recollection-needed\|sample-collected\|in-testing`, `POST /lab/order-codes/otp\|redeem`, `POST /lab/orders/{id}/report-files`, `POST …/reports`, `POST …/reports/{rid}/correction\|withdraw`, `POST …/tests/{code}/not-performed`, `POST …/critical-alerts/patient-contacted`, `GET /lab/orders/{id}/results`, `POST …/results/{rid}/download-link`, `GET /lab/reports/{rid}`, `POST /lab/reports/{rid}/download-link`, `GET /lab/abdm/readiness`, `GET /lab/billing/summary\|usage\|statements\|statements/{id}\|payments`, `PUT /lab/billing/profile` | S |
| Patient | `POST /patient-links/peek\|otp\|verify` (N); NEW `POST /patient-links/renew` (B1b), `POST /patient-links/find` (B1c) (N); `GET /patient/order` (+ NEW wording fields — B2), `GET /patient/order/labs`, `POST /patient/order/choose\|confirm\|decide-later\|cancel`, `GET /patient/order/results`, `POST /patient/order/results/{rid}/download-link`, `GET\|POST /patient/order/abha`, `POST /patient/order/abha/verify/start\|confirm` (P) | N / P |
| Files | `GET /api/v1/files/{token}` — opened in a new tab only | T |
| Operator | members (`GET /admin/members` with `kind`, `needs_review`, `after`; `GET /admin/members/{id}`; `POST /admin/members`, `/admin/invites`, `/admin/members/{id}/evidence\|verification\|nabl-verification\|suspend\|unsuspend\|channel/revoke\|reissue-invite\|contact-change\|api-key-claims`, doctors `…/doctors/{did}/verification\|deactivate\|reactivate\|unlink\|login-invites`), `POST /admin/app-authorisations`, catalogue (`POST /admin/catalogue/tests`, `…/{code}/retire`), `GET /admin/critical-alerts`, `POST /admin/critical-alerts/{order_id}/patient-contacted`, ABDM (`GET /admin/abdm/status\|labs\|callbacks\|requests\|linked-then-withdrawn\|declined-after-link`, `PUT /admin/abdm/labs/{id}`, `POST /admin/abdm/bridge/check\|bridge/url`, `POST /admin/abdm/requests/{id}/retry`, `POST /admin/abdm/orders/{id}/wrong-abha`), billing (`GET /admin/billing/price-lists\|statements\|statements/{id}\|dues\|dhis\|labs/{id}/summary\|labs/{id}/tds-awaited`, `POST /admin/billing/labs/{id}/plan\|payments\|tds-awaited`, `PUT /admin/billing/labs/{id}/profile`, `POST /admin/billing/statements/issue\|statements/{id}/waive\|payments/{id}/reverse\|tds-awaited/{id}/cancel`); NEW `GET /admin/orders/{id}`, `GET /admin/texts/phone-status`, `GET /admin/texts/cancelled-orders` (B6) | S (OPERATOR) |

## File structure

```
web/
  package.json  package-lock.json  tsconfig.json  vite.config.ts  vitest.config.ts  playwright.config.ts  index.html
  .gitignore  README.md (D1)
  scripts/check-safety.mjs  scripts/check-bundle.mjs
  src/
    main.tsx  App.tsx  security-headers.ts  preview-headers-plugin.ts
    api/    client.ts errors.ts schema.d.ts (generated) admin-types.ts
    auth/   session.ts SessionProvider.tsx idle.ts IdleWarning.tsx keepAlive.ts restore.ts RequireMembership.tsx
    patient/ linkTokens.ts PatientProvider.tsx patientIdle.ts
    format/ money.ts time.ts codes.ts
    text/   en.ts attention.ts statuses.ts flags.ts reasons.ts
    ui/     useApi.ts usePoll.ts StateView.tsx ConfirmDialog.tsx Field.tsx StatusBadge.tsx UrgencyBadge.tsx FlagBadge.tsx
            ResultValue.tsx PatientResultValue.tsx TestName.tsx PersonName.tsx PatientHeader.tsx Money.tsx IndiaTime.tsx
            PdfLink.tsx CriticalPanel.tsx ChangedBanner.tsx OpeningHoursEditor.tsx
    shell/  AppShell.tsx Nav.tsx MemberStatusBanner.tsx AlertBanner.tsx
    pages/  SignIn ChooseMembership Account
            public/  Join JoinClinicForm JoinAppForm JoinLabForm StaffInviteAccept ContactConfirm ClaimKey
            settings/ ApiKeys Webhooks People
            clinic/  OrdersList NewOrder LabPicker OrderDetail ResultsPanel AbhaPanel ClinicSettings Shortlist
            lab/     LabOrders LabOrder Counter ReportForm ValuesEditor ReportActions LabAlertBox LabTests LabProfile
                     LabLocation AbhaReadiness LabBilling
            patient/ LinkPage NewLinkPage ResultLinkNeeded PatientOrder PatientLabs PatientResults PatientAbha
            operator/ ReviewQueue Members MemberDetail MemberActions Catalogue CriticalAlerts OrderSupport Texts Abdm
                      WrongAbha BillingDocuments BillingMoney BillingLab Dhis
    test/   setup.ts axe.ts server.ts sentinels.ts
  e2e/   support/{world,captured,leaks,clock}.ts  *.spec.ts  route-crawl.spec.ts
scripts/verify/web-e2e.sh
backend/ (Part B) app/orders/self_link.py, app/orders/alert_counts.py, app/orders/router_admin.py,
         app/catalogue/router_public.py, app/messaging/status.py, app/no_store.py, alembic/versions/0076_*.py, 0077_*.py,
         tests/test_web_*.py; docs/superpowers/specs/2026-12-03-amendments-web.md (owner note, PROPOSED)
```

**Execution order:** A1–A7 and B1a–B8 first (two builders in parallel; B1a before B4 for the migration numbers). Each
page task lists the B tasks it consumes and starts after them. C1–C4 after their B tasks. D1 last.

---

## Part A — the web app

### Task A1: Scaffold `web/`, security headers, phones, the owner's download permission

**Files:**
- Create: `web/package.json`, `web/tsconfig.json`, `web/vite.config.ts`, `web/vitest.config.ts`, `web/index.html`,
  `web/.gitignore`, `web/src/main.tsx`, `web/src/App.tsx`, `web/src/security-headers.ts`,
  `web/src/preview-headers-plugin.ts`, `web/src/test/setup.ts`, `web/scripts/check-safety.mjs`,
  `web/scripts/check-bundle.mjs`
- Test: `web/src/security-headers.test.ts`, `web/src/App.test.tsx`, `web/scripts/check-safety.test.ts`,
  `web/scripts/check-bundle.test.ts`

**Interfaces:**
- Produces: `SECURITY_HEADERS: Readonly<Record<string, string>>` (exact values in Global Constraints);
  `cacheControlFor(path: string): string` (`/assets/*` → `public, max-age=31536000, immutable`; everything else
  `no-store`); `previewHeadersPlugin()` (a Vite plugin whose `configurePreviewServer` middleware sets both per path);
  `API_TARGET = 'http://127.0.0.1:8300'`; npm scripts `dev`, `build`, `preview`, `test`, `typecheck`, `e2e`,
  `api:types`, `api:types:check`, `check:safety`, `check:bundle`.

- [ ] **Step 1: Ask the owner (OD-W1).** Runtime: `react@19`, `react-dom@19`, `react-router@7`. Dev: `vite@6`,
  `@vitejs/plugin-react`, `typescript@5`, `vitest@3`, `jsdom`, `@testing-library/react@16`,
  `@testing-library/user-event@14`, `@testing-library/jest-dom@6`, `axe-core@4`, `@playwright/test@1`,
  `@axe-core/playwright@4`, `openapi-typescript@7`. `package-lock.json` pins exact versions and is committed. Stop until
  "yes".
- [ ] **Step 2: Write the failing tests.**

```ts
test('csp_is_exactly_the_agreed_string', () => {
  expect(SECURITY_HEADERS['Content-Security-Policy']).toBe("default-src 'self'; script-src 'self'; style-src 'self'; " +
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-src 'none'; object-src 'none'; base-uri 'none'; " +
    "form-action 'self'; frame-ancestors 'none'");   // kills: any added source, 'unsafe-inline', a dropped directive
  expect(SECURITY_HEADERS['Cross-Origin-Opener-Policy']).toBe('same-origin');      // kills: COOP removed
  expect(SECURITY_HEADERS['Cross-Origin-Resource-Policy']).toBe('same-origin');    // kills: CORP removed
  expect(SECURITY_HEADERS['Referrer-Policy']).toBe('no-referrer');
});
test('html_is_no_store_and_hashed_assets_immutable', () => {
  expect(cacheControlFor('/orders/123')).toBe('no-store');
  expect(cacheControlFor('/assets/index-3f2a.js')).toBe('public, max-age=31536000, immutable');
});                                                                // kills: one Cache-Control for every path
test('proxy_sends_api_to_the_local_api_only', ...)  // server/preview proxy '/api' → API_TARGET; plugin registered
test('index_html_has_viewport_without_maximum_scale_and_noscript', ...) // kills: maximum-scale=1 / user-scalable=no
test('home_without_session_shows_sign_in', ...)
test('safety_check_refuses_each_forbidden_pattern', ...)  // fixtures: localStorage, indexedDB, document.cookie,
  // innerHTML, dangerouslySetInnerHTML, console.log, <iframe, ': any', window.open, eval(, new Function(,
  // target="_blank" without rel="noopener noreferrer", and `.sort(` / `.filter(` / `.slice(` / `toSorted(` in
  // LabPicker.tsx or PatientLabs.tsx (W-8) → exit 1 naming file and rule
test('bundle_check_fails_when_the_patient_chunks_exceed_150_kb_gzip', ...) // a fixture manifest over budget → exit 1
```
- [ ] **Step 3: Install and run** `cd web && npm install && npx vitest run` → Expected: FAIL (modules missing).
- [ ] **Step 4: Implement.** `vite.config.ts`: port 5173, `strictPort`, host `127.0.0.1`, proxy `/api` → `API_TARGET`
  (`changeOrigin: false`), `previewHeadersPlugin()`. `index.html`: `<meta charset="utf-8">`, `<meta name="viewport"
  content="width=device-width, initial-scale=1">`, `lang="en"`, `<noscript>` "This service needs JavaScript. Please use
  an up-to-date Chrome, Safari, Firefox or Edge." — no inline script or style. `main.tsx` shows the same text when
  `fetch`/`AbortController`/`crypto.randomUUID` are missing. `"test": "TZ=America/Los_Angeles vitest run"`.
  `check-bundle.mjs` reads Vite's `manifest.json` and sums the gzipped entry + the `patient` lazy chunk.
- [ ] **Step 5: Run** `npm test && npm run check:safety && npm run build && npm run check:bundle` → Expected: all pass,
  `✓ built`, `patient bundle: NNN KB ≤ 150 KB`. Then `npm run preview &`, `curl -sI http://127.0.0.1:5173/orders/x`
  and `curl -sI http://127.0.0.1:5173/assets/<a built file>` → Expected: `cache-control: no-store` and
  `…immutable` respectively, the CSP line on both; stop the preview by PID.
- [ ] **Step 6: Commit** (if asked): `feat(web): scaffold, security headers`.

### Task A2: The API client, errors and generated types

**Files:** Create `web/src/api/client.ts`, `errors.ts`, `schema.d.ts` (generated), `admin-types.ts`; Test
`client.test.ts`, `errors.test.ts`

**Interfaces:**
```ts
export type AuthKind = 'session' | 'patient' | 'none';
export class ApiError extends Error { readonly status: number; readonly code: string; readonly field: string | null }
export type ErrorKind = 'auth' | 'forbidden' | 'not_found' | 'gone' | 'conflict' | 'validation' | 'too_large' | 'rate'
  | 'server' | 'network';   // 401 403 404 410 409 422 413 429 5xx, fetch failure or 25-s timeout
export function kindOf(e: ApiError): ErrorKind;
export function api<T>(method: 'GET'|'POST'|'PUT'|'PATCH'|'DELETE', path: `/api/v1/${string}`, opts?: {
  auth?: AuthKind; body?: unknown; raw?: Blob; contentType?: string; idempotencyKey?: string; signal?: AbortSignal;
  timeoutMs?: number /* default 25_000 */ }): Promise<T>;
export function newIdempotencyKey(): string;
export function setCredentialSource(src: { session(): {token: string; membershipId: string | null} | null;
                                            patient(): string | null }): void;
export function onSessionInvalid(cb: () => void): () => void;          // 401 INVALID_SESSION, 403 MEMBERSHIP_NOT_YOURS
export function onPatientSessionInvalid(cb: () => void): () => void;   // 401 PATIENT_SESSION_INVALID
```
- `admin-types.ts`: one interface per operator response used later, each with `// backend/app/…py:<function>` — read
  the model or returned dict first (rule 15).

- [ ] **Step 1: Failing tests:** `sends_bearer_and_membership_for_session_calls`; `patient_calls_send_only_the_patient_
  token`; `never_sends_x_api_key_or_x_actor_id`; `public_calls_carry_no_credentials`; `fetch_never_includes_cookies`
  (`credentials: 'omit'`); `parses_the_detail_envelope` (`{"detail":{"code","message","field"}}`, `app/errors.py:_body`);
  `non_json_error_becomes_server_kind`; `timeout_after_25_s_becomes_network_kind` (fake timers; *kills:* no
  AbortController timeout); `oversized_upload_413_becomes_too_large_with_the_servers_message`; `invalid_session_fires_
  the_listener_once`; `membership_not_yours_403_fires_the_session_listener` (*kills:* treating it as an ordinary 403 and
  keeping the other membership's data on screen); `retry_reuses_the_same_idempotency_key`; `raw_upload_sends_the_blob_
  with_its_content_type`; `errors_never_reach_the_console`; `conflict_is_classified_reload`.
- [ ] **Step 2: Run** `npx vitest run src/api` → FAIL. **Step 3: Implement.** `api:types` =
  `openapi-typescript http://127.0.0.1:8300/api/v1/openapi.json -o src/api/schema.d.ts`; `api:types:check` diffs.
- [ ] **Step 4: Run** `npx vitest run src/api && npm run typecheck && npm run api:types:check` → PASS.
- [ ] **Step 5: Commit** (if asked).

### Task A3: Formatting and clinical display primitives, and the text catalogue

**Files:** Create `web/src/format/money.ts`, `time.ts`, `codes.ts`; `web/src/ui/StatusBadge.tsx`, `UrgencyBadge.tsx`,
`FlagBadge.tsx`, `ResultValue.tsx`, `PatientResultValue.tsx`, `TestName.tsx`, `PersonName.tsx`, `PatientHeader.tsx`,
`Money.tsx`, `IndiaTime.tsx`; `web/src/text/*.ts`; `web/src/test/sentinels.ts`; tests beside each

**Interfaces:**
- `formatPaise(p: number): string`; `parseRupeesToPaise(s: string): number`; `formatIST(iso): string`;
  `formatDateOnly(d): string`; `formatOrderCode(raw): string`; `normaliseOrderCode(input): string | null`.
- `ATTENTION_TEXT`, `STATUS_TEXT`, `FLAG_TEXT` (clinician short label + icon + tone), `FLAG_PLAIN` (patient words, e.g.
  HIGH → "Higher than the lab's usual range"), `URGENCY_TEXT`, reason texts — each typed `Record<generated enum, …>` so a
  new backend value fails `tsc` (DONT-DO #56).
- Labels that look alike are distinct (security minor): "Order reference" (`short_ref`) vs "Code to show at the lab"
  (decide-later `order_code`), both shown `ABCD-EFGH`.
- `<TestName code>` shows the catalogue NAME with the code in small monospace (names from `GET /catalogue/tests`,
  cached in memory per session); `<ResultValue value>` (clinicians: value, comparator, unit, range "3.5 to 5.0 mmol/L"
  or `reference_text`, flag, comment and interpretation); `<PatientResultValue value>` renders ONLY test, value,
  comparator, unit, range and `FLAG_PLAIN` — it has no prop or branch for comment, interpretation, conclusion or
  interpreter; `<PatientHeader name ageSex shortRef>` (sticky); `<UrgencyBadge urgency>`.
- `sentinels.ts`: `SENTINEL = 'ZZ-SENTINEL-NOTE-7Q'` and a fixture builder that puts it in every free-text field the
  API may carry (`comment`, `correction_note`, `withdrawal_note`, `conclusion`, `interpreter.name`, `note`).

- [ ] **Step 1: Failing tests.**

```ts
expect(formatPaise(123456789)).toBe('₹12,34,567.89'); expect(formatPaise(-2500)).toBe('−₹25.00');
expect(parseRupeesToPaise('0.29')).toBe(29);            // kills: parseFloat(x) * 100 (gives 28.999…)
expect(() => parseRupeesToPaise('12.345')).toThrow('at most 2 decimals');
expect(formatIST('2026-12-03T08:35:00Z')).toBe('3 Dec 2026, 14:05 IST');
expect(formatDateOnly('2026-12-03')).toBe('3 Dec 2026');   // TZ=America/Los_Angeles; kills: new Date('2026-12-03')
expect(normaliseOrderCode('abcd efgh')).toBe('ABCDEFGH'); expect(normaliseOrderCode('ABCD-EFG')).toBeNull();
```
  `flag_badge_always_has_words` (every `FLAG_TEXT` key; *kills:* a colour-only badge); `urgency_badge_has_words_and_
  icon` (URGENT → "Urgent" + icon); `result_value_is_verbatim_with_the_test_name` (`< 0.5 mmol/L`, name and code, range
  "3.5 to 5.0 mmol/L"); `unit_missing_says_so`; `patient_value_never_renders_free_text` (a value carrying `SENTINEL` in
  `comment` and `interpretation` → `SENTINEL` absent; *kills:* reusing `ResultValue` on patient pages);
  `patient_flags_in_plain_words`; `order_reference_and_lab_code_labels_differ`; `person_name_renders_devanagari_whole`;
  `html_like_text_is_shown_as_text`; `attention_text_for_timer_failed` (exact text "Our system could not process this
  order's reminders — support has been told."); `patient_header_is_sticky_and_names_the_reference`; axe clean for each.
- [ ] **Step 2–4:** FAIL → implement → `npx vitest run src/format src/ui src/text` PASS; `npm run typecheck` clean.
- [ ] **Step 5: Commit** (if asked).

### Task A4: Data hooks, state view, dialogs, form fields, accessibility helper

**Files:** Create `web/src/ui/useApi.ts`, `usePoll.ts`, `StateView.tsx`, `ConfirmDialog.tsx`, `Field.tsx`,
`ChangedBanner.tsx`, `web/src/test/axe.ts`; tests beside each

**Interfaces:**
- `useApi<T>(load, deps, {isEmpty?}): {state: 'loading'|'error'|'empty'|'ready'; data?; error?; reload()}` — no focus or
  interval re-fetch option exists.
- `usePoll<T>(path: BackgroundRoute, everyMs: number, {enabled}): {data?: T; stopped: boolean}` where
  `type BackgroundRoute = '/api/v1/orders/alert-counts' | '/api/v1/lab/orders/alert-counts' |
  `/api/v1/orders/${string}/seq` | `/api/v1/lab/orders/${string}/seq`` — the type admits only the patient-free
  background routes of B3/B7; paused while `document.visibilityState === 'hidden'`; doubling back-off on errors up to 5
  minutes; STOPS for good on 401/403/404 (data minor).
- `<StateView>`, `<ConfirmDialog>`, `<Field>`, `useDirtyGuard(dirty)`, `<ChangedBanner since onReload label>`
  (non-dismissable, `role="status"` announcing once on appearance), `expectNoAxeViolations(el)` (WCAG 2.2 AA rule tags).

- [ ] **Step 1: Failing tests:** `use_api_never_refetches_on_focus_or_time`; `use_poll_only_accepts_background_routes`
  (a `tsc` expect-error fixture with `/api/v1/orders/x/results`; *kills:* widening the type to `string`);
  `use_poll_pauses_when_hidden`; `use_poll_stops_on_403_and_404` (*kills:* retrying a refused poll forever);
  `state_view_offers_retry_only_for_network_and_server`; `confirm_dialog_traps_focus_and_escape_cancels`;
  `field_links_error_and_required`; `dirty_guard_warns_before_leaving`; `changed_banner_cannot_be_dismissed_and_announces_
  once` (re-render with the same `since` → no second announcement; *kills:* an aria-live region re-announcing every
  render); axe clean.
- [ ] **Step 2–4:** FAIL → implement → `npx vitest run src/ui` PASS. **Step 5: Commit** (if asked).

### Task A5: Sign-in, session (incl. restored tabs), memberships, account page, shell and role routing

**Files:** Create `web/src/auth/session.ts`, `restore.ts`, `SessionProvider.tsx`, `RequireMembership.tsx`;
`web/src/pages/SignIn.tsx`, `ChooseMembership.tsx`, `Account.tsx`; `web/src/shell/AppShell.tsx`, `Nav.tsx`; Modify
`App.tsx`; tests beside each

**Interfaces:**
- `SessionStore` over `sessionStorage['ons.session'] = {token, expiresAt, membershipId, lastActivityAt}`;
  `touchActivity()` (writes `lastActivityAt` at most every 30 s); `restoreOrDiscard(now, idleMinutes, navType):
  'live' | 'discarded'` — discards (and calls `POST /auth/sign-out`) when `now − lastActivityAt > idleMinutes`, when
  `now > expiresAt`, or when `navType === 'back_forward'`.
- `useSession()`, `<RequireMembership kinds roles>`; the router table: `/sign-in`, `/choose`, `/account`,
  `/join` + `/join/:token`, `/claim-key` + `/claim-key/:token`, `/o`, `/o/new`, `/orders`, `/orders/new`,
  `/orders/:id`, `/clinic/settings`, `/clinic/shortlist`, `/lab/orders`, `/lab/orders/:id`, `/lab/counter`,
  `/lab/tests`, `/lab/profile`, `/lab/abha`, `/lab/billing`, `/settings/api-keys`, `/settings/webhooks`,
  `/settings/people`, `/operator/review`, `/operator/members`, `/operator/members/:id`, `/operator/catalogue`,
  `/operator/critical-alerts`, `/operator/orders/:id`, `/operator/texts`, `/operator/abdm`, `/operator/billing`,
  `/operator/billing/labs/:id`, `/operator/dhis`. `/orders/:id` stays: the critical text links to `<web>/orders/<id>`.
  Each area is a `React.lazy` chunk (`clinic`, `lab`, `operator`, `patient`, `public`).

- [ ] **Step 1: Failing tests:** `sign_in_by_phone_then_code` (token only in `sessionStorage`; `localStorage.length ===
  0`); `email_sign_in_says_only_a_confirmed_email_works`; `rate_limited_request_says_try_later`;
  `one_membership_is_used_without_asking`; `several_memberships_ask_once_and_send_the_header`;
  `switching_membership_remounts_every_page` (data of membership A gone from the DOM after choosing B; *kills:* keeping
  page state across a switch); `pending_memberships_listed_and_sign_in_never_accepts`; `accept_and_decline_call_their_
  routes`; `membership_not_accepted_403_goes_to_account`; `membership_not_yours_403_clears_and_signs_out`;
  `email_confirmation_request_then_code_shows_the_mask`; `sign_out_calls_the_api_and_clears_storage`;
  `clears_patient_data_on_invalid_session` (*kills:* navigating without remounting, leaving the name in the DOM);
  `next_accepts_only_internal_paths` (`//evil.example`, `/\evil`, `%2F%2Fevil`, `https://x`, `javascript:alert(1)`,
  `/o#onp_x` → `/`; *kills:* a `startsWith('/')` check); `restored_tab_after_idle_limit_signs_out` (stored
  `lastActivityAt` 16 minutes old → `POST /auth/sign-out` + sign-in page; *kills:* trusting any stored token);
  `back_forward_restore_signs_out` (*kills:* ignoring the navigation type); `reload_within_the_limit_stays_signed_in`;
  `nav_shows_only_the_roles_pages` (DOCTOR: Orders, **New order, Shortlist** (W-9; *kills:* the old DOCTOR nav without
  them); CLINIC_STAFF: Orders, New order; CLINIC_ADMIN: + Settings, API keys, Webhooks, People; LAB_STAFF: Lab orders,
  Counter; LAB_ADMIN: + Tests and prices, Profile, ABHA, Billing; OPERATOR: operator pages only);
  `direct_url_to_another_roles_page_is_refused_by_require_membership`; `skip_link_and_landmarks_present`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → `npx vitest run src/auth src/pages src/shell` PASS. **Step 5: Commit** (if asked).

### Task A6: Idle sign-out in the browser and the keep-alive

**Files:** Create `web/src/auth/idle.ts`, `keepAlive.ts`, `IdleWarning.tsx`; Test `idle.test.tsx`, `keepAlive.test.ts`

**Interfaces:** `useIdleSignOut({minutes = 15, warnSeconds = 60, criticalOpen})`; `useKeepAlive({everyMs = 300_000})` —
on activity (pointer, key, touch, scroll), if the last keep-alive is ≥ 5 minutes old, `GET /api/v1/auth/me` (an
ordinary, NON-background request). Both call `touchActivity()` (A5).

- [ ] **Step 1: Failing tests** (fake timers): `signs_out_after_15_idle_minutes`; `activity_resets_the_clock`;
  `warning_at_14_minutes_is_an_alertdialog_with_stay_signed_in`; `warning_with_an_open_critical_alert_says_the_server_
  keeps_escalating`; `active_35_minutes_with_no_other_calls_stays_signed_in_on_the_server` (a fake server applying a
  30-minute idle rule to the requests it sees: with activity every minute and no page calls, the session is still live at
  35 minutes; *kills:* no keep-alive, or a keep-alive sent through a background route); `keep_alive_at_most_every_5_
  minutes` (*kills:* one `/auth/me` per event); `no_keep_alive_without_activity` (*kills:* a timer-driven keep-alive that
  would hold an abandoned screen open); `last_activity_stored_for_restore` (W-2); `not_used_on_patient_pages`.
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** (if asked).

### Task A7: The Playwright harness against the real API and worker, and the first journey

**Files:** Create `web/playwright.config.ts`, `web/e2e/support/world.ts`, `captured.ts`, `leaks.ts`, `clock.ts`,
`web/e2e/sign-in.spec.ts`, `scripts/verify/web-e2e.sh`

**Interfaces:**
```ts
export interface TestClinic { id: string; adminPhone: string; doctorId: string; doctorPhone: string; staffPhone: string }
export interface TestLab { id: string; adminPhone: string; staffPhone: string; pincode: '560034'; codes: string[] }
export function makeClinic(): Promise<TestClinic>;   // as members-join-check.sh; fresh phones per RUN
export function makeLab(opts?: { priced?: boolean }): Promise<TestLab>;  // as catalogue-check.sh
export function makeEhrApp(clinic: TestClinic): Promise<{ id: string }>; export function makePhrApp(): Promise<{ id: string }>;
export function apiAs(member: { id: string }): ApiCaller;
export function signIn(page: Page, phone: string): Promise<void>;
export function latestCode(phone: string, template: string): Promise<string>;   // app.cli messages-list/-show
export function latestLink(phone: string, template: string): Promise<string>;
export function ownerSql(sql: string): Promise<string>;   // psql as network_owner, credentials via PG* env (never argv)
export function expectNoPatientDataInBrowser(page: Page, secrets: string[]): Promise<void>;
export function watchNavigations(page: Page): void;  // framenavigated: no onp_/ons_/oni_/onk_/onf_ in any URL except
  // the first /o#… (before scrub) and /join/… /claim-key/… (before replaceState)
export function teardown(): Promise<void>;  // every session signed out, every key revoked (200 then 401, NB-032),
  // the run's operator user deactivated (`app.cli deactivate-operator-user`, B6)
```
- `playwright.config.ts`: `trace: 'off'`, `video: 'off'`, `screenshot: 'off'` (they would store patient data);
  projects `main` and `mobile` (D1); `webServer` = `npm run preview` with its output captured to `preview.log`.
- `web-e2e.sh`: needs `OPERATOR_KEY`; refuses busy ports 8300/5173; starts the API (`CRITICAL_ESCALATE_AFTER_MINUTES=0.5
  ORDERS_PER_PHONE_PER_DAY=4 APP_TEXTS_PER_PHONE_PER_DAY=6` + the billing settings of `backend/README.md`) and the worker
  (`TIMER_SWEEP_SECONDS=5 BILLING_SWEEP_SECONDS=5`); creates one operator user per run (`create-operator-user`, a fresh
  fictional phone); `npm run build`; Playwright; always stops API and worker by PID (DONT-DO #16); fails on any `ERROR` /
  `Traceback` in the API or worker log and on any run phone, patient name or token prefix in the API, worker OR
  `preview.log`. `--abdm` (D1) adds the fake gateway exactly as `abdm-check.sh` does.

- [ ] **Step 1: Write the journey** `sign-in.spec.ts`: a clinic doctor signs in and lands on Orders; the served page
  carries `SECURITY_HEADERS` and the per-path `Cache-Control`; an `/api/v1/*` answer carries `no-store` (after B8); the
  API gives no `access-control-allow-origin` to `Origin: https://evil.example`; only `ons.session` is in storage;
  `watchNavigations` finds nothing; axe 0 serious/critical.
- [ ] **Step 2: Run** `OPERATOR_KEY=… scripts/verify/web-e2e.sh` → first FAIL, then `passed`, "API and worker stopped",
  "0 ERROR lines", "0 leaks in api.log, worker.log, preview.log".
- [ ] **Step 3: Commit** (if asked).

### Task A8: Public pages — join by invite (clinic, app, staff, contact change) and key claim

**Files:** Create `web/src/pages/public/Join.tsx`, `JoinClinicForm.tsx`, `JoinAppForm.tsx`, `StaffInviteAccept.tsx`,
`ContactConfirm.tsx`, `ClaimKey.tsx`; tests beside each; e2e `web/e2e/join.spec.ts`

**Interfaces:** `Join` reads `:token`, moves it to `sessionStorage['oni.invite']` and `replaceState`s the address to
`/join` (security minor: the token leaves the address bar and history), then dispatches on `InvitePeek.purpose`
(`MEMBER_JOIN`, `STAFF_JOIN`, `CONTACT_CHANGE` — `app/joining/models.py:InvitePurpose`) and `member_kind` (CLINIC →
`JoinClinicForm`, APP → `JoinAppForm`; LAB is added by C3). `ClaimKey` does the same with `/claim-key`. Bodies:
`ClinicJoin`, `AppJoin`, `StaffAccept`, `ContactConfirm`, `KeyClaimCollect` (`app/joining/schemas.py`).

- [ ] **Step 1: Failing tests:** `token_leaves_the_address_bar` (*kills:* reading the path token without
  `replaceState`); `opening_the_link_only_peeks`; `clinic_form_needs_one_doctor_with_council_and_registration`;
  `admin_can_say_i_am_doctor_n`; `app_form_needs_an_https_webhook`; `used_or_expired_link_says_so_plainly`;
  `next_step_sign_in_offers_sign_in`; `await_verification_says_the_network_checks_next`; `token_goes_only_to_the_invite_
  route`; `claim_page_shows_the_key_once_with_store_it_now`; `claim_key_leaves_memory_when_leaving`;
  `used_claim_link_says_so`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Journey** `join.spec.ts` (members-join-check.sh steps 1–10): invite → link from captured messages →
  clinic form in the browser → admin signs in → operator approves (API) → Orders opens; then a staff invite accepted.
- [ ] **Step 6: Commit** (if asked).

### Task A9: Member settings — API keys, webhooks, people, own status banner

**Files:** Create `web/src/pages/settings/ApiKeys.tsx`, `Webhooks.tsx`, `People.tsx`, `web/src/shell/MemberStatusBanner.tsx`

- [ ] **Step 1: Failing tests:** `new_api_key_shown_once_then_only_its_prefix`; `key_cap_message_at_10`;
  `webhook_secret_shown_once_and_rotating_warns_no_overlap` (NB-013 text); `deliveries_list_with_status_filter`;
  `replay_failed_and_replay_one`; `replay_limit_reached_message`; `staff_invite_roles_by_member_kind`;
  `staff_invite_revoke_confirms`; `people_list_shows_masks_and_revoke`; `status_banner_texts` (PENDING, suspended with
  reason, `reverification_fields`, approved lab not accepting → nudge, `NO_PRICED_TESTS`); axe clean. (Step-up OTP for
  these acts is OD-W7 — not built.)
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** (if asked).

### Task A10: Clinic — orders list

**Files:** Create `web/src/pages/clinic/OrdersList.tsx`; Test beside it

- [ ] **Step 1: Failing tests:** `rows_show_ref_patient_doctor_status_urgency_lab_created_ist` (urgency words + icon;
  *kills:* urgency dropped from the row); `critical_rows_have_icon_and_words_not_colour`; `critical_count_shown_on_
  open` (one `GET /orders?critical=true&limit=1` on open, its `total` in a heading-level alert; *kills:* showing the count
  only after the first background poll); `attention_text_for_every_reason`; `critical_filter_uses_the_api_parameter`;
  `fetches_on_open_and_refresh_only`; `shows_total_and_pages`; `empty_list_text_and_new_order_button`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** (if asked).

### Task A11: Clinic — new order and the lab list

**Files:** Create `web/src/pages/clinic/NewOrder.tsx`, `LabPicker.tsx`; tests beside each; e2e `clinic-order.spec.ts`

**Interfaces:** `<LabPicker tests doctorId? showDoctorMarks>` renders the server's rows in the server's order (W-8); the
only ordering control is a "Nearest first / Lowest price first" switch that sets the API's `sort`. Rules from the code:
a DOCTOR session omits `doctor_id` (`app/orders/service.py` ~l.630); staff/admins pick the doctor.

- [ ] **Step 1: Failing tests:** `staff_must_pick_the_doctor`; `doctor_form_has_no_doctor_picker`; `birth_date_or_age_
  exactly_one` (both or neither → field error; *kills:* sending both, or neither); `urgency_chosen_in_words_with_icon`;
  `component_in_panel_and_panels_overlap_name_the_tests`; `retired_test_refused`; `note_identifier_in_text_shown_on_the_
  note_field`; `phone_must_be_10_indian_digits`; `three_lab_choice_modes_and_agreed_tick_only_for_preselected`;
  `lab_rows_render_in_the_servers_order` (fixture rows deliberately out of name and price order → DOM order equals input;
  *kills:* any client sort); `price_order_uses_the_server_sort_param` (*kills:* a client-side re-sort);
  `lab_row_shows_km_one_decimal_total_per_test_rupees_opening_hours_and_accredited_words`; `shortlist_mark_never_
  reorders`; `name_search_says_within_radius`; `location_approximate_notice`; `pincode_unknown_says_share_a_location`;
  `double_click_places_one_order`; `sender_not_sendable_shows_the_reasons`; `created_order_opens_its_detail`;
  `leaving_a_dirty_form_warns`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Journey** `clinic-order.spec.ts` (orders-check.sh modes ①, ②a, ③): each mode in the browser; read
  back through the API: `choice_mode`, `chosen_by`, the price snapshot, `urgency`.
- [ ] **Step 6: Commit** (if asked).

### Task A12: Clinic — order detail (flags, timeline, sends, cancel, resend, ABHA)  *(consumes B7)*

**Files:** Create `web/src/pages/clinic/OrderDetail.tsx`, `AbhaPanel.tsx`; tests beside each

**Interfaces:** Consumes `GET /orders/{id}` (`OrderOut` + `open_flags`, `viewer_actions` — B7), cancel, resend, the
ABHA routes. The page reads NO results on open (W-1). It shows every `open_flags` entry as a line with its reason
(`ATTENTION_TEXT`), and `<ResultsPanel>` (A13) collapsed behind its "Show results" button.

- [ ] **Step 1: Failing tests:** `opening_order_does_not_read_results` (*kills:* a results fetch in the page's mount
  effect); `every_open_flag_listed_not_only_the_first` (`open_flags: [CRITICAL_RESULT, REPORT_CORRECTED,
  TEST_NOT_PERFORMED]` → three lines; *kills:* rendering `attention` only); `urgency_words_and_icon_in_the_header`;
  `timeline_events_in_seq_order_with_door_actor_type_and_ist`; `each_send_shows_evidence_and_its_price_snapshot`;
  `patient_shows_masks_only`; `seeing_is_not_acting` (`viewer_actions.may_cancel/may_resend` false on a colleague's order
  → no Cancel/Resend buttons and the sentence "Only <doctor> or the clinic's staff can change this order"; *kills:*
  showing actions from the role alone — amendments-orders §9); `cancel_only_before_sample_with_reason_and_confirm`;
  `resend_link_offers_result_purpose_when_results_exist`; `resend_429_says_daily_limit`; `timer_failed_flag_text`;
  `abha_status_shows_binding_and_whether_the_patient_answered_never_the_answer`; `correct_abha_patch_uses_an_idempotency_
  key`; `sender_verify_never_offers_agree`; `abha_person_mismatch_is_explained` (Q-R3-1 option (a) wording);
  `abdm_off_hides_verify`; `conflict_rereads_the_order`; `suspended_clinic_still_opens_results_and_acknowledges`
  (R-01: a suspended membership shows "Show results" and Acknowledge; *kills:* hiding them for suspended members);
  `not_found_says_not_found`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** (if asked).

### Task A13: Clinic — results, versions, the critical result and the "order changed" banner  *(consumes B7)*

**Files:** Create `web/src/pages/clinic/ResultsPanel.tsx`, `web/src/ui/CriticalPanel.tsx`, `web/src/ui/PdfLink.tsx`;
tests beside each; e2e `web/e2e/results.spec.ts`

**Interfaces:**
- `GET /orders/{id}/results` only on the "Show results — this records that you reviewed them" press, or on
  "Reload results" in the changed banner; afterwards "Results as of HH:MM IST".
- While the order page is open and visible, `usePoll('/api/v1/orders/<id>/seq', 30_000)`; when `event_seq` or
  `critical_unacknowledged` differs from what the page showed → `<ChangedBanner>` "This order changed since HH:MM IST"
  with "Reload order" (re-reads `GET /orders/{id}`) and, if results are open, "Reload results (records your review)".
- `<CriticalPanel alert order>` (`role="alert"`, assertive, no close): names the report version, raised and escalated
  times (IST) at once; its "Show the critical result (records your review)" button reads results and then shows each
  critical value (test name, value, unit, range, flag in words); the Acknowledge button appears ONLY after that and ONLY
  when `viewer_actions.may_acknowledge` (others: "Only the ordering doctor or a clinic admin can acknowledge — tell them
  now"). An alert raised on a report that has since been superseded shows the current version's values and "The alert
  was raised on version N, since replaced by version M on <date>".
- Versions: CURRENT first; each SUPERSEDED version inside a collapsed region headed "Replaced on <date> by version N —
  do not use", values inside it struck through with the words "replaced"; WITHDRAWN → marker only (version, tests, date,
  reason code). Correction / withdrawal / not-performed notices are built from report data, not from flags.
- `<PdfLink request>` accepts only `url` matching `^/api/v1/files/onf_[A-Za-z0-9_-]{20,100}$` (else an error).

- [ ] **Step 1: Failing tests:** `results_read_only_on_the_press_never_on_focus_timer_or_poll` (*kills:* auto-reading);
  `show_results_button_says_it_records_the_review`; `correction_notice_survives_flag_cleared` (results whose version 2
  corrects version 1, `open_flags` empty → the notice "Corrected on <date>: <reason>" still shows; *kills:* deriving the
  notice from `attention`/`open_flags`); `correction_notice_shown_when_critical_outranks` (`attention =
  CRITICAL_RESULT`, a correction in the data → both notices; *kills:* one-flag display); `withdrawal_while_open_shows_
  changed_banner` (poll returns a higher `event_seq` → banner with the time; *kills:* no seq poll, or a dismissable
  banner); `results_as_of_time_shown`; `superseded_values_are_collapsed_and_marked_do_not_use` (*kills:* versions
  rendered flat, newest-last); `current_version_first`; `withdrawn_report_is_a_marker_only` (no values, no download, and
  `SENTINEL` from `withdrawal_note` absent); `values_show_test_name_flag_words_unit_and_range`; `repeated_tests_and_
  corrected_later_marks`; `tests_not_performed_with_reasons`; `late_result_flag_text`; `critical_panel_cannot_be_
  dismissed`; `acknowledge_offered_only_after_the_critical_values_are_shown` (*kills:* an Acknowledge button rendered
  before the values); `acknowledge_only_for_viewer_may_acknowledge` (*kills:* offering it by role);
  `critical_on_a_superseded_report_points_to_the_current_version`; `fixed_patient_header_on_the_results_view`;
  `acknowledge_posts_and_rereads`; `closed_reason_withdrawn_text`; `pdf_link_refuses_other_urls` (*kills:* opening
  whatever URL the API returned); `pdf_link_is_fetched_on_press_and_expires`; `no_iframe_embed_or_object_anywhere`; axe.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Journey** `results.spec.ts` (results-check.sh): the doctor opens `/orders/<id>` — the order's
  `results_reviewed_seq` is unchanged (owner SQL; *kills:* a read on open) — presses "Show the critical result", sees the
  values, acknowledges (`acknowledged_at` set, read back); a lab withdrawal through the API while the page is open →
  the changed banner within 40 s; a correction shows both versions with the old one collapsed; the PDF's SHA-256 equals
  the upload; a lab's own read never clears the clinic's flag.
- [ ] **Step 6: Commit** (if asked).

### Task A14: Clinic settings — doctor visibility, doctors, app authorisations, shortlist

**Files:** Create `web/src/pages/clinic/ClinicSettings.tsx`, `Shortlist.tsx`; tests beside each

- [ ] **Step 1: Failing tests:** `visibility_switch_is_admin_only_and_explains_seeing_is_not_acting`;
  `add_doctor_needs_council_and_registration`; `link_me_refusal_shows_the_servers_reason`; `deactivate_and_reactivate_
  confirm`; `authorise_an_app_from_the_directory_and_revoke_with_confirm`; `doctor_reaches_the_shortlist_page_and_adds_
  and_removes` (W-9, the DOCTOR route; *kills:* RequireMembership excluding DOCTOR); `shortlist_add_carries_an_
  idempotency_key`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** (if asked).

### Task A15: Lab — incoming orders, the order's actions, the counter code  *(consumes B7 for `short_ref`, `/seq`)*

**Files:** Create `web/src/pages/lab/LabOrders.tsx`, `LabOrder.tsx`, `Counter.tsx`; tests beside each; e2e
`lab-orders.spec.ts`

- [ ] **Step 1: Failing tests:** `incoming_list_filters_by_status_and_shows_urgency_words`; `full_phone_only_after_
  accept`; `fasting_pregnancy_lmp_shown_with_the_tests`; `decline_needs_a_reason`; `release_and_recollection_reasons_and_
  notes`; `recollection_count_and_limit_3_message`; `in_testing_offered_only_after_sample_collected`;
  `sample_collected_offered_again_after_a_new_sample_request_in_report_ready`; `no_doctor_order_says_phone_the_patient`;
  `ordered_through_and_minor_shown`; `order_reference_shown`; `order_no_longer_here_404_says_no_longer_at_your_lab`
  ("This order is no longer at your lab — the patient chose another lab or it was cancelled"; *kills:* the generic
  not-found text); `changed_banner_from_the_lab_seq_poll`; `counter_code_accepts_abcd_efgh_any_case`;
  `every_failed_redemption_gets_one_message`; `accept_after_cancel_rereads`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Journey** `lab-orders.spec.ts` (orders-check.sh accept / decline / release / recollection / counter).
- [ ] **Step 6: Commit** (if asked).

### Task A16: Lab — upload a report and attach it with values  *(consumes B7 for `short_ref`)*

**Files:** Create `web/src/pages/lab/ReportForm.tsx`, `ValuesEditor.tsx`; tests beside each

**Interfaces:** raw upload then `POST …/reports` (Idempotency-Key). Before the attach POST, a confirmation step: "This
report is for <name>, <age/sex>, order <ABCD-EFGH>. Confirm it is this patient's report." — a checkbox the lab must tick.
Quantities sent as the typed decimal STRING (`Quantity` is a `Decimal`, `app/results/schemas.py:17`).

- [ ] **Step 1: Failing tests:** `refuses_a_non_pdf_before_uploading`; `refuses_over_20_mib_before_uploading`;
  `server_413_shows_its_size_message` (*kills:* a generic error for the server's own limit);
  `upload_sends_the_raw_file_as_application_pdf`; `upload_button_disabled_while_uploading` (a second click does not
  start a second upload — note: an extra unattached file is harmless, capped at 10 a day by the server);
  `attach_needs_the_patient_confirmation` (no POST until the box is ticked; *kills:* attaching without it);
  `double_click_attaches_one_report`; `tests_reported_and_pending_shown_by_name`; `comment_box_says_it_reaches_the_doctor_
  never_the_patient`; `written_value_40_and_range_60_say_they_reach_the_patient`; `critical_tick_explained`;
  `value_differs_409_names_the_test`; `quantity_is_sent_as_typed`; `flag_select_has_words`; `values_optional_on_the_web_
  page`; `suspended_lab_still_reports_an_accepted_order` (R-01; *kills:* hiding the form for suspended members); axe.
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** (if asked).

### Task A17: Lab — corrections, withdrawals, not performed, the critical box, own reports

**Files:** Create `web/src/pages/lab/ReportActions.tsx`, `LabAlertBox.tsx`; tests beside each; e2e `lab-reports.spec.ts`

- [ ] **Step 1: Failing tests:** `correction_needs_a_reason_from_the_list`; `withdraw_explains_each_reason`;
  `repeated_by_current_report_409_names_the_report_to_change_first`; `too_many_changes_429_text`;
  `not_performed_for_each_pending_test_with_reasons_even_with_nothing_reported`; `alert_box_unacknowledged_says_phone_the_
  clinic_with_raised_and_escalated_times`; `escalation_reached_nobody_text`; `no_doctor_alert_offers_patient_contacted`;
  `overdue_marker`; `another_labs_withdrawn_report_is_a_marker_without_download`; `own_report_by_id_after_the_order_
  moved`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Journey** `lab-reports.spec.ts` (results-check.sh rounds 2–3): each action in the browser, read back
  through the clinic's API (marker only) and the patient's view (nothing).
- [ ] **Step 6: Commit** (if asked).

### Task A18: Lab — tests and prices, profile, opening hours, ABHA readiness

**Files:** Create `web/src/pages/lab/LabTests.tsx`, `LabProfile.tsx`, `AbhaReadiness.tsx`, `web/src/ui/OpeningHoursEditor.tsx`;
tests beside each; e2e `lab-profile.spec.ts`

**Interfaces:** `<OpeningHoursEditor value: OpeningSlot[] onChange>` (W-10, no backend change): the API's `OpeningSlot`
needs `opens < closes` and `HHMM` ≤ `23:59`, at most 14 slots (`app/members/profile.py:164–176`). The editor lets a person
type "22:00 to 06:00" for MON and stores TWO slots — `MON 22:00–23:59` and `TUE 00:00–06:00` — and re-joins such pairs
for display as "Mon 22:00 – Tue 06:00 (overnight)". `splitOvernight(rows): OpeningSlot[]`, `joinOvernight(slots): Row[]`.

- [ ] **Step 1: Failing tests:** `price_typed_in_rupees_is_sent_as_integer_paise`; `bulk_csv_all_or_nothing`;
  `bulk_retry_uses_the_same_key`; `withdraw_confirms`; `no_priced_tests_banner`; `accepting_switch_shows_eligibility_
  reasons`; `overnight_range_is_saved_as_two_slots` (*kills:* sending `opens > closes`, which the API refuses);
  `split_slots_are_shown_as_one_overnight_range` (*kills:* showing "Mon 22:00–23:59, Tue 00:00–06:00");
  `sunday_overnight_wraps_to_monday`; `more_than_14_slots_refused_before_saving`; `identity_change_warns_new_orders_
  pause`; `hfr_nabl_webhook_changes_show_pending`; `accredited_only_after_the_network_checked_nabl`; `readiness_shows_
  the_servers_explanations_verbatim`; `location_shown_read_only_with_change_in_c3`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Journey** `lab-profile.spec.ts`: save "Sat 22:00 to Sun 06:00" in the browser, read `opening_hours`
  back through `GET /members/me` (two slots), reload the page → shown as one overnight range.
- [ ] **Step 6: Commit** (if asked).

### Task A19: Lab — billing page

**Files:** Create `web/src/pages/lab/LabBilling.tsx`; Test beside it

- [ ] **Step 1: Failing tests:** `summary_shows_plan_monthly_price_fee_balance_and_stage`; `prices_before_gst_and_gst_
  rate_shown`; `next_price_list_and_next_plan_lines`; `credit_explanation_shown`; `tds_held_line`; `statement_detail_
  shows_lines_tax_heads_place_of_supply_reverse_charge_no_and_credit_notes_with_round_off`; `document_kind_labels`;
  `gstin_form_shows_state_mismatch_from_the_server`; `nothing_to_pay_online`; `lab_staff_has_no_billing_page`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** (if asked).

### Task A20: Patient — the link page, the code, the order and choosing a lab

**Files:** Create `web/src/patient/linkTokens.ts`, `PatientProvider.tsx`, `patientIdle.ts`,
`web/src/pages/patient/LinkPage.tsx`, `PatientOrder.tsx`, `PatientLabs.tsx`; tests beside each; e2e
`patient-choice.spec.ts`

**Interfaces:** `takeTokenFromFragment()` (then `replaceState`); `sessionStorage['onp.link']` and `['onp.session'] =
{token, expiresAt, lastActivityAt}` with the same restore rule as A5 (W-2); `usePatient()` with `endVisit()`. The page
renders the API's own sentences (`notice`, `suggestion.text`, `ordered_through`, later the B2 texts) as sent.

- [ ] **Step 1: Failing tests:** `reads_the_token_from_the_fragment_and_removes_it_from_the_address_bar`;
  `token_travels_only_in_the_body`; `reload_after_switching_to_sms_app_keeps_flow`; `restored_patient_tab_after_its_
  expiry_starts_again_at_the_code` (*kills:* trusting a stored patient token past `expiresAt`);
  `peek_shows_only_the_phone_mask`; `code_input_is_one_time_code_numeric`; `resend_code_button_counts_down`
  (`expires_in_seconds`; disabled until 60 s; *kills:* an always-enabled resend that burns the OTP allowance);
  `wrong_code_and_rate_limit_messages`; `uniform_not_found_page`; `cancelled_order_page`; `session_401_rechecks_the_link_
  and_shows_cancelled_on_410` (*kills:* sending a cancelled order's patient to the code step); `session_ending_warning_
  2_minutes_before`; `suggestion_text_shown_verbatim`; `actions_follow_the_can_flags`; `notice_shown_when_paused`;
  `ordered_through_shown_instead_of_a_doctor`; `order_reference_shown`; `lab_rows_render_in_the_servers_order` (W-8;
  *kills:* client sort); `price_sort_uses_the_server_param` (*kills:* client sort); `lab_rows_show_opening_hours`;
  `lab_list_has_no_doctor_marks_and_says_name_search_is_within_the_radius`; `use_my_location_uses_lat_lon`;
  `decide_later_shows_the_lab_code_labelled_distinctly`; `cancel_confirms`; `hindi_lab_name_renders_fully`;
  `only_tokens_in_storage`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Journey** `patient-choice.spec.ts` (orders-check.sh ②b and ③; family-check.sh's 410 step) on
  `devices['Pixel 7']`: link from captured messages, code, a lab chosen, read back SENT with `chosen_by` PATIENT; a
  reload mid-flow keeps going; a family app's cancel → "cancelled".
- [ ] **Step 6: Commit** (if asked).

### Task A21: Patient — results, the ABHA question and confirming one's own ABHA

**Files:** Create `web/src/pages/patient/PatientResults.tsx`, `PatientAbha.tsx`, `ResultLinkNeeded.tsx`; tests beside
each; e2e `patient-results.spec.ts`

**Interfaces:** results with `PatientResultValue` only (A3); the ABHA answer is a separate explicit choice — two radio
buttons "Yes, add these results to my ABHA record" / "No", NO default, submit disabled until one is chosen; the
verify-confirm step sends `agree` ONLY when that choice was made (else omits it). A CHOICE-link session that meets 403
`RESULT_LINK_REQUIRED` (`app/results/router_patient.py:27`) → `ResultLinkNeeded` ("Open the results link we texted you";
C1 adds "Text me a new link"). The visit ends after `VITE_PATIENT_IDLE_MINUTES` (10, OD-W9) idle minutes once results
are on screen.

- [ ] **Step 1: Failing tests:** `current_reports_only_with_the_correction_sentence`; `critical_notice_shown_verbatim`;
  `pending_tests_listed` ("Still waiting for: <test names>"); `tests_not_performed_listed_plainly`;
  `closed_not_performed_explained`; `all_withdrawn_shows_no_results_yet`; `no_free_text_reaches_the_patient` (fixtures
  with `SENTINEL` in `comment`, `correction_note`, `withdrawal_note`, `conclusion`, `interpreter.name` → absent from the
  DOM; *kills:* rendering any of them); `download_two_step`; `abha_choice_has_no_default_and_submit_waits_for_it`
  (*kills:* a pre-selected "yes"); `confirm_never_sends_agree_without_the_explicit_choice` (*kills:* `agree: true` by
  default); `answer_can_be_changed_latest_wins`; `publish_status_message_rendered_from_the_api`;
  `waiting_for_your_answer_highlights_the_question`; `withdrawn_by_lab_message`; `confirm_own_abha_offered_only_on_an_
  order_sent_without_one`; `wrong_code_message_never_says_whether_an_abha_exists`; `self_link_needs_kyc_and_needs_dob_
  messages`; `too_many_abha_codes_message` (the code-budget hit); `abdm_off_hides_confirm`; `abha_service_unavailable_
  says_try_later`; `result_link_required_page`; `results_visit_ends_after_10_idle_minutes` (*kills:* no patient idle on a
  shared phone); axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Journey** `patient-results.spec.ts` (results-check.sh patient steps): RESULT link → code → results →
  PDF (same SHA-256) → "Yes" → latest answer AGREED (read back) → "No" → DECLINED.
- [ ] **Step 6: Commit** (if asked).

### Task A22a: Operator — review queue, member detail and decisions

**Files:** Create `web/src/pages/operator/ReviewQueue.tsx`, `Members.tsx`, `MemberDetail.tsx`; tests beside each; e2e
`operator-members.spec.ts`

- [ ] **Step 1: Failing tests:** `review_queue_uses_needs_review_and_pages_with_the_after_param` (`?after=<next_after>`;
  *kills:* an offset-based pager the route does not have); `held_values_side_by_side_approved_then_pending`;
  `reverification_fields_listed`; `decision_sends_the_profile_version_shown`; `version_409_rereads_and_says_it_changed`;
  `reject_offered_only_while_pending`; `refuse_a_change_is_not_offered_and_says_suspend_is_the_only_stop` (NB-007);
  `accredited_only_from_nabl_verified`; `hfr_id_in_use_409_explained`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Journey** `operator-members.spec.ts`: the run's operator user approves a lab held in the queue with its
  held webhook shown old → new; the profile read back shows the new values.
- [ ] **Step 6: Commit** (if asked).

### Task A22b: Operator — member actions and the catalogue

**Files:** Create `web/src/pages/operator/MemberActions.tsx`, `Catalogue.tsx`; tests beside each

- [ ] **Step 1: Failing tests:** `operator_invite_and_reissue`; `suspend_reasons_and_already_suspended_409_explained`;
  `unsuspend_shows_the_labs_billing_stage_and_unpaid_money`; `channel_revoke_confirms`; `contact_change_warns_the_old_
  contact_is_told`; `key_claim_returns_only_its_expiry_and_destination_mask`; `record_an_app_authorisation`;
  `doctor_verify_deactivate_reactivate_unlink_and_login_invite`; `catalogue_add_and_retire_confirm`; axe clean.
  (Step-up OTP for these acts is OD-W8 — not built.)
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** (if asked).

### Task A23: Operator — critical alerts nobody acknowledged

**Files:** Create `web/src/pages/operator/CriticalAlerts.tsx`; Test beside it

- [ ] **Step 1: Failing tests:** `listed_prominently_with_kind_reason_and_since_in_ist`; `no_doctor_rows_offer_patient_
  contacted_with_the_three_reasons`; `doctor_rows_offer_no_close_and_explain_who_closes`; `empty_list_text`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** (if asked).

### Task A24: Operator — ABDM pages and the wrong-ABHA mark

**Files:** Create `web/src/pages/operator/Abdm.tsx`, `WrongAbha.tsx`; tests beside each (journey in D1 `--abdm`)

- [ ] **Step 1: Failing tests:** `status_shows_switch_environment_hosts_pauses_and_clock_gap`; `clock_skew_alarm_is_
  prominent`; `requests_failed_and_no_answer_offer_retry_with_an_idempotency_key`; `expired_throttled_and_clock_skew_
  rows_labelled`; `dropped_callbacks_by_reason`; `labs_show_readiness_missing_and_hfr_conflict`; `lab_profile_hip_name_
  pattern_and_dpa`; `linked_then_withdrawn_lists_wrong_patient_first`; `declined_after_link_listed`; `wrong_abha_takes_
  a_reason_code_only_and_confirms`; `nothing_bound_and_link_in_flight_409_explained`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** (if asked).

### Task A25a: Operator — billing documents (plans, issue runs, statements, waivers, DHIS)

**Files:** Create `web/src/pages/operator/BillingDocuments.tsx`, `Dhis.tsx`; tests beside each; e2e `billing.spec.ts`
(first half)

- [ ] **Step 1: Failing tests:** `price_lists_read_only`; `plan_assignment_whole_months_with_an_idempotency_key`;
  `issue_run_shows_each_result_and_skipped_billing_starts_later`; `per_order_fee_not_allowed_offers_reissue_with_order_
  fee_zero`; `statement_detail_and_waiver_with_round_off`; `dhis_shows_rate_category_conditions_and_past_claim_window`;
  axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Journey** (money-check.sh plans and issue): read back through the API; the lab's page shows the same.
- [ ] **Step 6: Commit** (if asked).

### Task A25b: Operator — money in (payments, reversals, TDS, dues, a lab's summary)

**Files:** Create `web/src/pages/operator/BillingMoney.tsx`, `BillingLab.tsx`; tests beside each; e2e `billing.spec.ts`
(second half)

- [ ] **Step 1: Failing tests:** `dues_by_stage_with_billing_stage_note`; `payment_methods_and_tds_certificate_needs_
  year_and_quarter`; `same_payment_again_200_says_already_recorded_as`; `abha_shaped_reference_refused_message`;
  `reverse_payment_with_reason_and_key`; `tds_awaited_create_list_cancel`; `tds_held_shown_in_summary`;
  `amounts_typed_in_rupees_sent_as_paise`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Journey** (money-check.sh payment, reversal, waiver, TDS): read back through the API.
- [ ] **Step 6: Commit** (if asked).

---

## Part B — backend additions the pages need (backend agent)

### Task B1a: Self-requested links — the migration, the issue path, the text and the counting (O-5, W-3)

**What it does, in plain words:** the groundwork for "Text me a new link": a link the PATIENT asked for is marked as
such, is texted through its own essential message, counts against its own per-order limits, and never uses up the
clinic's resends, the lab's result texts or the routine-text ceiling.

**Files:**
- Create: `backend/alembic/versions/0076_patient_self_links.py`, `backend/app/orders/self_link.py`,
  `backend/tests/test_web_self_link_base.py`, `docs/superpowers/specs/2026-12-03-amendments-web.md` (owner note, PROPOSED)
- Modify: `app/orders/models.py` (`PatientLink.requested_by_patient`), `app/orders/patients.py`
  (`issue_link(..., by_patient: bool = False)`), `app/messaging/models.py` (`MessageTemplate.PATIENT_NEW_LINK`),
  `app/messaging/templates.py` (`SECRET_TEMPLATES` + the text `patient_new_link(o: Orderer, url) -> str`),
  `app/messaging/ceiling.py` (`PATIENT_TEMPLATES`; `text_class` → ESSENTIAL; `texts_today` excludes it),
  `app/orders/service.py` (`_counts_for_resend` and `_automatic_result_links_today` exclude self links),
  `app/migration_guard.py` (`DOWNGRADE_REFUSALS["0076_patient_self_links"]`), `app/config.py` (+`.env.example`):
  `PATIENT_SELF_LINKS_PER_ORDER_PER_INDIA_DAY = 2`, `PATIENT_SELF_LINK_MIN_MINUTES = 10`,
  `PATIENT_SELF_LINK_RESULTS_WINDOW_DAYS = 90`; `app/payloads.py` (`order.link_self_requested`: `order_id`, `purpose`,
  `via`); `app/security/identifiers.py:GENERATED_HANDLE_PREFIXES` if a new handle prefix is used

**Interfaces:**
- `async def send_fresh_link(db, order_id: uuid.UUID, *, via: Literal["RENEW", "FIND"]) -> bool` — the lock order of
  the resend route (`app/orders/router.py:resend_link`): read the order unlocked, `service.lock_parties(db, order)`, then
  `order = await service.lock_order(db, order.id)`, then the state rules and counts (DONT-DO #20, #26, #61). Purpose:
  RESULT when a RESULT link would open the order (`patients.RESULT_STATES` with at least one report — the main case is
  REPORT_READY / COMPLETED with an expired RESULT link) AND its latest report is under
  `PATIENT_SELF_LINK_RESULTS_WINDOW_DAYS`; else CHOICE while `PATIENT_MAY_CHOOSE` and `sender_can_send`; else nothing.
  Limits, own counter on `patient_links WHERE requested_by_patient`: ≤ 2 per order per India day (database clock,
  `app.orders.family.india_today`), and none within `PATIENT_SELF_LINK_MIN_MINUTES` of the order's last self link —
  never per phone across senders (DONT-DO #62). Issue through `patients.issue_link(db, order, purpose, by_patient=True)`
  and text `PATIENT_NEW_LINK` via `message_patient(..., app_action=False)` (J-2: never the family app's budget).
- Migration 0076 (each step as its precedent): `ALTER TYPE message_template ADD VALUE 'PATIENT_NEW_LINK'` inside
  `op.get_context().autocommit_block()` (its own transaction, as 0043); `patient_links.requested_by_patient boolean NOT
  NULL DEFAULT false` and `CHECK (NOT (requested_by_patient AND requested_by_clinic))` created VALID; the redaction
  trigger's secret list extended exactly as 0061 does (load 0051's `OUTGOING_LEGAL`, replace its list); the
  `DOWNGRADE_REFUSALS` entry refuses while any `requested_by_patient` row or `PATIENT_NEW_LINK` message exists.
- Owner note `2026-12-03-amendments-web.md`: OD-W3 as built, the new text's wording (DLT), the per-order limits.

- [ ] **Step 1: Failing tests** (`tests/test_web_self_link_base.py`, each with the mutation it kills):
  `test_self_links_never_use_up_the_clinics_resends` (2 self links, then the clinic's 5th resend of the day → 202;
  *kills:* self links left inside `_counts_for_resend`); `test_partial_result_text_after_self_links_still_sent` (a lab's
  partial report after 2 self links → RESULT_READY text queued; *kills:* self links counted by
  `_automatic_result_links_today`); `test_self_link_text_never_counts_toward_the_routine_ceiling` (`texts_today` unchanged
  by a PATIENT_NEW_LINK; *kills:* the exclusion missing in `texts_today`); `test_self_link_text_is_essential_never_held`
  (at the routine ceiling it is still queued, not held or merged; *kills:* `text_class` returning ROUTINE);
  `test_self_link_never_counts_against_a_family_app_budget`; `test_two_self_links_per_order_per_india_day` (3rd → no row;
  the day boundary at 18:30 UTC; *kills:* a UTC day or a 24-hour window); `test_ten_minutes_between_self_links`;
  `test_caps_are_per_order_not_per_phone` (another order on the same phone still gets its links; *kills:* a phone-keyed
  counter, DONT-DO #62); `test_lock_order_parties_then_order` (a concurrent renew while the sender is being suspended
  finishes without deadlock and with a consistent outcome; *kills:* locking the order before the member rows);
  `test_patient_new_link_is_a_secret_template_and_redacted_after_delivery` (*kills:* the trigger list not extended);
  `test_requested_by_patient_and_clinic_never_both` (as the service role; VALID — `convalidated` true);
  `test_downgrade_refused_while_self_links_exist`; `test_no_raw_insert_into_patient_links_outside_issue_link` (grep over
  `app/` and `tests/`, DONT-DO #123); `test_self_link_audit_row_has_ids_only`; migration round trip in the last-collected
  migrations module.
- [ ] **Step 2: Run** `cd backend && .venv/bin/pytest tests/test_web_self_link_base.py -q` → FAIL.
- [ ] **Step 3: Implement** as above.
- [ ] **Step 4: Run** the file → PASS; FULL suite `.venv/bin/pytest -q` → all passed (host and MinIO clocks recorded at
  start and end, NB-020); `.venv/bin/ruff check .` clean; `alembic upgrade head` on the dev database with its rows, then
  `\d patient_links` and `SELECT enum_range(NULL::message_template)` read back; `cd ../web && npm run api:types`.
- [ ] **Step 5: Commit** (if asked).

### Task B1b: `POST /api/v1/patient-links/renew` (W-3)

**Files:** Modify `app/orders/router_patient.py`, `app/orders/self_link.py`; Test `tests/test_web_self_link_renew.py`;
`backend/README.md`; `scripts/verify/results-check.sh` (one step)

**Interfaces:** `POST /api/v1/patient-links/renew {token}` → always `202 {"status": "ACCEPTED"}` (public,
`@open_to_every_role`). The link is found by hash WITHOUT the expiry/revocation filter. If the token's own link is still
LIVE (it would open now) → nothing (the page simply continues). If ANY live link exists for the order → nothing (a
revoked old token never replaces the newest link). Otherwise `send_fresh_link(..., via="RENEW")`.

- [ ] **Step 1: Failing tests:** `test_renew_expired_result_link_texts_a_new_result_link_to_the_order_phone` (old link
  404, new link peeks 200, message to the order's phone); `test_renew_completed_order_with_expired_result_link` (the main
  O-5 case); `test_renew_live_token_does_nothing` (*kills:* renewing a link that still works, revoking it);
  `test_revoked_token_leaves_the_live_link_working` (*kills:* a renew that revokes the newest link);
  `test_renew_outside_the_results_window_sends_nothing`; `test_renew_choice_for_a_paused_sender_sends_nothing_but_a_
  result_link_still_goes` (R-01); `test_renew_answers_202_and_sends_nothing_for_unknown_malformed_cancelled_and_expired`;
  `test_renew_hit_and_miss_identical_status_body_and_headers` (all headers except `date`; *kills:* a different body or a
  header only on a hit); `test_renew_timing_measured` (median hit vs miss over 50 calls, written to the owner note — not
  asserted equal; accepted).
- [ ] **Step 2–4:** FAIL → implement → PASS; full suite; ruff; README public list gains the route with the note "proxy
  limit = go-live gate"; `npm run api:types`.
- [ ] **Step 5: Live:** results-check.sh step "patient renews an expired RESULT link" → PASS on a fresh API + worker.
- [ ] **Step 6: Commit** (if asked).

### Task B1c: `POST /api/v1/patient-links/find {phone, short_ref}` (W-3)

**Files:** Modify `app/orders/router_patient.py`, `app/orders/self_link.py`; Test `tests/test_web_self_link_find.py`;
`backend/README.md`; `scripts/verify/results-check.sh` (one step)

**Interfaces:** `short_ref` normalised to 8 hex digits `h` (`ABCD-EFGH`, any case or separator; else 202 and nothing).
Candidates by PRIMARY-KEY RANGE — `orders.id BETWEEN (h || '-0000-0000-0000-000000000000')::uuid AND
(h || '-ffff-ffff-ffff-ffffffffffff')::uuid` AND `phone_digest IN
contacts.phone_digests(phone)` — the newest candidate whose purpose rule (B1a) gives a link; then `send_fresh_link(...,
via="FIND")`. Always 202, identical answers.

- [ ] **Step 1: Failing tests:** `test_find_by_phone_and_short_ref_texts_only_the_order_phone`;
  `test_find_completed_order_with_expired_result_link_sends_a_result_link`; `test_find_wrong_phone_or_ref_same_answer_
  and_nothing_sent` (status, body and headers except `date` identical); `test_find_uses_the_primary_key_index`
  (`EXPLAIN` shows an index scan on `orders_pkey`; *kills:* a `LIKE`/text-prefix match that scans the table);
  `test_find_any_case_and_separators`; `test_find_respects_the_per_order_limits`; `test_find_timing_measured` (owner
  note); `test_find_never_texts_a_phone_typed_by_the_requester_unless_it_is_the_orders_phone` (*kills:* texting the typed
  number).
- [ ] **Step 2–4:** FAIL → implement → PASS; full suite; ruff; README; `npm run api:types`.
- [ ] **Step 5: Live:** results-check.sh step "patient finds an order by phone + reference" → PASS.
- [ ] **Step 6: Commit** (if asked).

### Task B1d: The morning summary names the new-link page (gated by OD-W3 and DLT)

**Files:** Modify `app/messaging/ceiling.py` (`_summary_body`), `app/messaging/templates.py`; Test
`tests/test_web_summary_new_link.py`

**Interfaces:** for each order the summary lists, the sentence "Lost your link? Open <web>/o/new and enter this phone
number and the order reference." is added ONLY when `find` would serve that order in its state at summary time (the same
purpose rule function, called — not copied). Built behind `PHONE_SUMMARY_NEW_LINK_LINE: bool = False` until the owner
answers OD-W3 and the text is DLT-registered.

- [ ] **Step 1: Failing tests:** `test_each_summary_kind_followed_through_find` (for every held kind — reminder, stall,
  overdue, later partial result, not accepted — put the order in that state, build the summary, and for each order whose
  line carries the sentence call `find` with its phone and reference: a link is texted; for each order without it,
  `find` sends nothing; *kills:* a sentence promising a link `find` would not send — DONT-DO #70);
  `test_summary_unchanged_while_the_switch_is_off`; `test_summary_segments_measured` (before/after counts into the owner
  note; DONT-DO #71).
- [ ] **Step 2–4:** FAIL → implement → PASS; full suite; ruff. **Step 5: Commit** (if asked).

### Task B2: The patient's page names who ordered, in the right words (J-4, family note §12 (a))

**Files:** Modify `app/orders/router_patient.py` (`PatientOrderOut`, `_view`), `app/messaging/templates.py`
(`consent_basis_plain`, `get_new_link`); Test `tests/test_web_patient_wording.py`

**Interfaces:** `GET /patient/order` gains `ordered_by_text`, `ask_about_text`, `get_new_link_text`,
`for_adult_relative`, `consent_basis_text` (family orders only; four fixed sentences — OD-W4). Once B1b is merged,
`templates.get_new_link` names the self-service ("press 'Text me a new link' on your order page, or …") for the page AND
the texts (one function).

- [ ] **Step 1: Failing tests:** `test_clinic_order_wording`; `test_account_holder_order_wording_names_the_app`;
  `test_adult_relative_wording_never_says_the_app_you_ordered_through`; `test_consent_basis_text_for_each_basis_and_none_
  for_clinic_orders`; `test_get_new_link_text_names_the_self_service_once_renew_exists` (*kills:* the page and texts
  sending people only to the clinic/app); the family wording test extended over the new fields (DONT-DO #105).
- [ ] **Step 2–4:** FAIL → implement → PASS; full suite; ruff; `npm run api:types`. **Step 5: Commit** (if asked).

### Task B3: Count-only alert routes for background checks

**Files:** Create `app/orders/alert_counts.py`; Modify `app/orders/router.py`, `app/orders/router_lab.py` (literal routes
BEFORE `/{order_id}`); Test `tests/test_web_alert_counts.py`

**Interfaces (defined against the existing code — DONT-DO #100):** `GET /api/v1/orders/alert-counts` →
`{critical_unacknowledged: total of service.list_orders(critical=True), attention: total of list_orders(attention=True)}`
for the caller (same visibility); `GET /api/v1/lab/orders/alert-counts` → `{new_orders: the lab list's total for
status SENT, critical_open: the lab's orders matching results.service.open_alert_conditions(), overdue: status in
REPORTABLE and stall_alerted_at set (the rule of app/orders/lab.py:460)}`. No ids or names; NOT audited; never touches
the session's `last_seen_at` (B4 marks them background); operator → 403.

- [ ] **Step 1: Failing tests:** `test_counts_equal_the_lists_totals_for_doctor_staff_and_visibility_on` (*kills:* a
  second visibility rule); `test_other_clinics_orders_never_counted`; `test_lab_counts_equal_its_views`;
  `test_counts_never_clear_attention` (counts read 3 times → `attention` and `results_reviewed_seq` unchanged; *kills:* a
  count route calling `record_results_view`/`mark_reviewed`); `test_no_audit_row_written`; `test_operator_refused`;
  `test_route_not_captured_by_the_id_route`.
- [ ] **Step 2–4:** FAIL → implement → PASS; full suite; ruff; `npm run api:types`. **Step 5: Commit** (if asked).

### Task B4: Dashboard sessions end after 30 idle minutes on the server (W-4)

**Files:** Create `backend/alembic/versions/0077_session_idle.py`; Modify `app/people/models.py`
(`UserSession.last_seen_at`, `server_default=text("now()")`), `app/people/service.py` (`session_live_clause()`,
`find_session`), `app/results/service.py` (`_member_caller_now` uses the same clause), `app/auth/deps.py` (touch;
`background_read` marker), `app/config.py` (`SESSION_IDLE_MINUTES: int = 30`), `app/migration_guard.py`; Test
`tests/test_web_session_idle.py`

**Interfaces:**
- `def session_live_clause() -> ColumnElement[bool]`: `revoked_at IS NULL AND expires_at > now() AND last_seen_at >
  now() - make_interval(mins => SESSION_IDLE_MINUTES)` — database clock only (DONT-DO #30); used by `find_session` AND
  `_member_caller_now` (download re-check), never re-written (DONT-DO #100).
- Touch ONCE, after the check passed, in `require_caller` (session branch) and `require_session`: `UPDATE user_sessions
  SET last_seen_at = now() WHERE id = :id AND last_seen_at < now() - interval '1 minute'` in its own short transaction on
  the bookkeeping engine (as `_touch_last_used`; a 409 rollback of the request never loses it; a busy connection skips).
  NOT for routes marked `@background_read` (the B3 count routes and the B7 `/seq` routes) — decided by the ROUTE, not by
  any header.
- Migration 0077: `last_seen_at timestamptz NOT NULL DEFAULT now()`; NO grant line (the service role already has table
  UPDATE from `0001_baseline_grants`); `DOWNGRADE_REFUSALS` entry: "loses nothing" stated (the column is derived).

- [ ] **Step 1: Failing tests:** `test_auth_me_refused_after_31_idle_minutes` (row moved back as the owner; *kills:* the
  clause missing from `find_session`); `test_download_link_refused_after_31_idle_minutes` (*kills:* `_member_caller_now`
  keeping its own clause); `test_second_request_after_idle_refusal_still_401` (*kills:* touching before the check);
  `test_activity_keeps_the_session` (a request every 10 minutes for 40 minutes → live); `test_count_and_seq_routes_do_
  not_keep_it_alive` (only background routes for 31 minutes → refused; *kills:* touching on every route);
  `test_a_header_cannot_make_a_request_background` (*kills:* trusting a client header); `test_touch_at_most_once_a_
  minute_by_the_database_clock` (*kills:* a host-clock comparison); `test_touch_survives_a_409_rollback`;
  `test_touch_failure_never_fails_the_request`; `test_sign_out_still_works`; migration round trip.
- [ ] **Step 2–4:** FAIL → implement → PASS; FULL suite (migration); ruff; 0077 on the dev database; `npm run api:types`.
- [ ] **Step 5: Commit** (if asked).

### Task B5: Public pincode look-up for lab locations

**Files:** Create `app/catalogue/router_public.py`; Modify `app/main.py`, `backend/README.md`; Test
`tests/test_web_pincode_lookup.py`

**Interfaces:** `GET /api/v1/public/pincodes/{pincode}` → `{pincode, latitude, longitude}` from the SAME centroid
function the lab list uses (`app/catalogue/geo.py`); unknown or withdrawn → 422 `PINCODE_UNKNOWN`; a pincode known only
approximately → 422 `PINCODE_APPROXIMATE` ("This pincode's location is only approximate; use the pincode of the lab's
street or ask the network") — the route serves lab locations only. Public; proxy-limited.

- [ ] **Step 1: Failing tests:** `test_seed_pincode_returns_the_lab_lists_point` (*kills:* a second centroid rule);
  `test_approximate_pincode_refused_for_a_lab_location` (*kills:* returning a placeholder point); `test_unknown_and_
  withdrawn_pincodes_422`; `test_bad_shape_422`; `test_no_credentials_needed`.
- [ ] **Step 2–4:** FAIL → implement → PASS; full suite; ruff; `npm run api:types`. **Step 5: Commit** (if asked).

### Task B6: Operator support view of an order (O-12), the text-status lists, and the e2e operator clean-up

**Files:** Create `app/orders/router_admin.py`, `app/messaging/status.py`; Modify `app/main.py`, `app/cli.py`
(`phone-text-status`, `cancelled-order-status` call `status.py`; new `deactivate-operator-user --user-id U --actor A`,
audited), `app/payloads.py`; Test `tests/test_web_operator_views.py`

**Interfaces:** `GET /api/v1/admin/orders/{order_id}` (ids, statuses, timeline only: `id, short_ref, order_kind, status, status_changed_at, created_at, door, sender_member_id,
clinic_member_id, lab_member_id, attention, critical_alert{…times, closed_reason, no_doctor,
escalation_reached_nobody}, sends[…], events[…]`), audited `order.support_viewed`; `GET /api/v1/admin/texts/phone-status`
and `GET /api/v1/admin/texts/cancelled-orders?days=1..90` — the CLI's output, each AUDITED (`texts.status_viewed`, counts
only); all three OperatorCaller, `include_in_schema=False`.

- [ ] **Step 1: Failing tests:** `test_support_view_has_no_patient_detail`; `test_support_view_audited_with_ids_only`;
  `test_text_status_routes_audited` (*kills:* an unaudited operator read); `test_member_and_lab_sessions_refused_on_all_
  three` (*kills:* MemberCaller instead of OperatorCaller); `test_operator_key_needs_x_actor_id`;
  `test_text_status_matches_the_cli_output` (one function); `test_days_bounds`; `test_deactivate_operator_user_ends_its_
  sessions_and_is_audited`.
- [ ] **Step 2–4:** FAIL → implement → PASS; full suite; ruff. **Step 5: Commit** (if asked).

### Task B7: Patient-free order reads for the pages — `open_flags`, `viewer_actions`, `/seq`, the lab's `short_ref` (W-1, W-6, W-7, W-9)

**Files:** Modify `app/results/service.py` (`open_attention`), `app/orders/schemas.py` (`OrderOut`), `app/orders/service.py`
(`order_out`), `app/orders/router.py`, `app/orders/router_lab.py` (`LabOrderOut.short_ref`; `/seq` literal-before-id),
`app/results/critical.py` (`may_acknowledge`); Test `tests/test_web_order_reads.py`

**Interfaces:**
- `async def open_attention(db, order) -> list[Attention]` — EVERY outstanding kind in D-7 priority order (at least
  CRITICAL_RESULT, REPORT_CORRECTED, REPORT_WITHDRAWN, TEST_NOT_PERFORMED, LATE_RESULT, plus TIMER_FAILED, REPORT_OVERDUE,
  RECOLLECTION_NEEDED and the stored pre-sample flag); `recompute_attention` becomes `order.attention =
  (await open_attention(db, order) or [None])[0]` — one rule, two outputs. `OrderOut.open_flags: list[Attention]`.
- `OrderOut.viewer_actions: {may_cancel, may_resend, may_acknowledge, may_correct_abha}` computed by CALLING the checks
  the action routes use: `service.visible_order(..., own_only=True)` for cancel/resend/ABHA correction and
  `critical.may_acknowledge(db, caller, order)` — factored out of the acknowledge route's role logic
  (`app/results/critical.py` ~l.314–336) and used by that route too.
- `GET /api/v1/orders/{id}/seq` → `{event_seq, critical_unacknowledged}` (the caller's visibility; NOT audited; never
  reads results); `GET /api/v1/lab/orders/{id}/seq` → `{event_seq}` (404 when the order is no longer at this lab). Both
  `@background_read` (B4).
- `LabOrderOut.short_ref` (`service.short_ref`).

- [ ] **Step 1: Failing tests:** `test_open_flags_lists_every_outstanding_kind` (critical + correction + not performed
  → all three, priority order; *kills:* returning only the priority slot); `test_attention_is_the_first_open_flag` (over
  a set of order states; *kills:* the two drifting apart); `test_order_read_never_clears_flags` (two `GET /orders/{id}`
  → `open_flags` and `results_reviewed_seq` unchanged; *kills:* `order_out` calling `mark_reviewed`);
  `test_viewer_actions_equal_what_the_routes_answer` (for doctor-own, doctor-colleague with visibility on, staff, admin,
  the clinic's key: each `may_x` true ⇔ the action route does not answer 403 — the route is called in a rolled-back
  transaction; *kills:* a copied rule); `test_seq_changes_with_every_event_and_critical`; `test_seq_routes_not_audited_
  and_patient_free`; `test_seq_never_reads_results` (`results_reviewed_seq` unchanged); `test_lab_seq_404_after_the_order_
  moved`; `test_lab_order_carries_short_ref`; `test_seq_routes_not_captured_by_the_id_route`.
- [ ] **Step 2–4:** FAIL → implement → PASS; full suite; ruff; `npm run api:types`. **Step 5: Commit** (if asked).

### Task B8: `Cache-Control: no-store` on every API answer (W-5)

**Files:** Create `app/no_store.py`; Modify `app/main.py`; Test `tests/test_web_no_store.py`

**Interfaces:** a pure-ASGI middleware adding `Cache-Control: no-store` to every response whose path starts with
`/api/v1` (incl. errors, 401s, the file downloads and the OpenAPI document), without reading or buffering bodies (the
streamed PDF downloads stay streamed).

- [ ] **Step 1: Failing tests:** `test_every_api_route_answers_no_store` (iterate `app.routes` under `/api/v1`, call each
  GET with no credentials and each POST with an empty body → every answer has the header; *kills:* a per-router
  decorator that misses routes); `test_file_download_still_streams_with_no_store`; `test_health_unaffected`.
- [ ] **Step 2–4:** FAIL → implement → PASS; full suite; ruff. **Step 5: Commit** (if asked).

---

## Part C — pages that need Part B

### Task C1: Patient — "Text me a new link", `/o/new`, and the orderer wording  *(consumes B1b, B1c, B2)*

**Files:** Create `web/src/pages/patient/NewLinkPage.tsx`; Modify `LinkPage.tsx`, `ResultLinkNeeded.tsx`,
`PatientOrder.tsx`, `PatientResults.tsx`; tests beside each; e2e `patient-new-link.spec.ts`

- [ ] **Step 1: Failing tests:** `not_found_page_offers_text_me_a_new_link`; `result_link_required_page_offers_renew`
  (W-9); `new_link_page_needs_phone_and_reference_labelled_order_reference`; `both_show_the_same_neutral_confirmation`;
  `header_uses_ordered_by_text`; `adult_relative_wording_rendered_from_the_api`; `consent_basis_line_on_order_and_
  results_pages`; `get_new_link_text_rendered_as_sent`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Journey** `patient-new-link.spec.ts`: an expired RESULT link (moved back with `ownerSql`) → "Text me a
  new link" → the new link opens the results; `/o/new` with phone + reference → a link to that phone; a wrong
  reference → the same page and no message.
- [ ] **Step 6: Commit** (if asked).

### Task C2: Background banners and the server idle limit  *(consumes B3, B4)*

**Files:** Create `web/src/shell/AlertBanner.tsx`; Modify `AppShell.tsx`, `idle.ts`; tests beside each; e2e
`alert-banner.spec.ts`

- [ ] **Step 1: Failing tests:** `poll_uses_only_the_count_routes`; `poll_stops_on_403`; `poll_pauses_when_hidden`;
  `clinic_banner_is_a_non_dismissable_alert_with_a_link_to_critical_orders`; `lab_banner_shows_new_critical_overdue_
  counts`; `banner_has_counts_only`; `banner_announces_only_when_a_count_rises` (*kills:* re-announcing every poll);
  `idle_warning_knows_a_critical_is_open`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Journey** `alert-banner.spec.ts`: a critical value reported through the API → the doctor's open
  Orders page shows the banner within 70 s; then with `page.clock` (no real waiting) the client idle limit signs out,
  and separately `last_seen_at` moved back 31 minutes with `ownerSql` while only background polls run → the next
  ordinary request lands on sign-in with no patient data; and with activity every minute for 35 simulated minutes the
  keep-alive keeps the session (A6).
- [ ] **Step 6: Commit** (if asked).

### Task C3: Lab location from the pincode — the lab's join form and profile  *(consumes B5)*

**Files:** Create `web/src/pages/public/JoinLabForm.tsx`, `web/src/pages/lab/LabLocation.tsx`; Modify `Join.tsx` (LAB
branch), `LabProfile.tsx`; tests beside each; e2e `lab-join.spec.ts`

- [ ] **Step 1: Failing tests:** `location_comes_from_the_pincode`; `approximate_pincode_refused_with_the_servers_
  message`; `no_coordinate_inputs_anywhere`; `unknown_pincode_message`; `ce_registration_and_opening_hours_required`
  (with the overnight editor of A18); `profile_location_change_warns_reverification`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Journey** `lab-join.spec.ts` (catalogue-check.sh steps 2–4): a lab joins in the browser, is approved,
  prices two tests, switches accepting on, appears in a clinic's list at the expected distance.
- [ ] **Step 6: Commit** (if asked).

### Task C4: Operator — order support view and text status pages  *(consumes B6)*

**Files:** Create `web/src/pages/operator/OrderSupport.tsx`, `Texts.tsx`; Modify `CriticalAlerts.tsx`; tests beside each

- [ ] **Step 1: Failing tests:** `support_view_shows_ids_status_timeline_and_member_links`; `support_view_renders_no_
  patient_fields`; `texts_page_shows_unreadable_and_key_not_available_first`; `cancelled_orders_days_filter`; axe clean.
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** (if asked).

---

## Part D — the whole journey and the paperwork

### Task D1: Full journeys, phones, accessibility crawl, R-01, documents

**Files:** Create `web/e2e/abdm.spec.ts`, `family-patient.spec.ts`, `suspended.spec.ts`, `mobile.spec.ts`,
`route-crawl.spec.ts`, `web/README.md`; Modify `scripts/verify/web-e2e.sh` (`--abdm`), `scripts/verify/README.md`,
`backend/README.md`, `CLAUDE.md`, `release-1-progress.md`, `plan-01-carry-forward.md`, `KNOWN-BUGS.md`, `DONT-DO.md`,
`docs/superpowers/specs/2026-12-03-amendments-web.md`

- [ ] **Step 1: ABDM journey** (`--abdm`, fake gateway only; no abdm.gov.in host): patient confirms the ABHA and chooses
  "Yes" → statuses from the API's messages; own-ABHA confirmation on an order sent without one; operator ABDM status,
  wrong-ABHA mark, linked-then-withdrawn first.
- [ ] **Step 2: Family journey** (family-check.sh): adult relative's link page wording and consent line; the app's
  cancel at its budget → "cancelled"; the lab's "No doctor — phone the patient" and "Patient contacted"; the operator list
  showed NO_DOCTOR.
- [ ] **Step 3: R-01 journey** `suspended.spec.ts`: the operator suspends the clinic → its doctor still opens results
  and acknowledges a critical; the operator suspends the lab → it still reports an order it accepted (W-9).
- [ ] **Step 4: Phones** `mobile.spec.ts` (project `mobile`: 360×640, Chrome DevTools Protocol "Slow 3G" preset and
  `Emulation.setCPUThrottlingRate {rate: 4}`): `/o` link → code step visible within 20 s, `scrollWidth ≤ 360` on every
  patient step, the full choice flow completes; `npm run check:bundle` passes.
- [ ] **Step 5: Accessibility crawl** `route-crawl.spec.ts`: every route of the router table, signed in as each role
  (and the patient pages in each state), axe WCAG 2.2 AA → 0 serious/critical.
- [ ] **Step 6: Run everything:** `cd web && npm test && npm run typecheck && npm run check:safety && npm run
  check:bundle && npm run api:types:check`, then `OPERATOR_KEY=… scripts/verify/web-e2e.sh` and `… --abdm` → every test
  passes; `expectNoPatientDataInBrowser` after every journey; 0 ERROR / 0 Traceback; no run phone, name or token prefix
  in api.log, worker.log or preview.log; teardown signed out every session, revoked every key (200 then 401) and
  deactivated the run's operator user. Then the existing live checks on a fresh API + worker (foundation, members-join,
  catalogue, orders, results, family, money, abdm) → all PASS.
- [ ] **Step 7: Documents:** `web/README.md` (run, test, headers and per-path caching the hosting proxy must send, no
  CORS, `/join/*` `/claim-key/*` never logged, OD-W10 limitation, one OTP per hand-opened tab); `backend/README.md`
  (B1–B8; the proxy list gains `/patient-links/renew|find` — a GO-LIVE GATE — and `/public/pincodes/*`); the owner note
  completed (OD-W3, the measured timing, the segment counts, OD-W4, OD-W7..W10); `scripts/verify/README.md`; CLAUDE.md
  CURRENT STATE as "Tested: … NOT tested: …" (DONT-DO #67, #120 — in this task, not later); release-1 row WEB; the
  carry-forward "Added by the web plan"; KNOWN-BUGS **NB-034** (OD-W7 step-up and OD-W8 operator step-up not built; the
  self-link timing difference; OD-W10) and **NB-035** (the journeys' dev leftovers); NB-022 updated (the new public
  routes); DONT-DO for every bug the reviews found.
- [ ] **Step 8: Commit** (if asked).

---

## Coverage — every web-plan obligation in `plan-01-carry-forward.md` (and the rulings it rests on) → task

| # | Obligation (carry-forward line) | Task |
|---|---|---|
| 1 | Acting membership, `X-Membership-Id` (l.95) | A5 |
| 2 | Pending memberships; sign-in never accepts (l.97) | A5 |
| 3 | Email confirmation; unconfirmed email cannot sign in (l.99) | A5 |
| 4 | Session idle vs the 30-minute critical alert (l.101, l.343) | A6, B4, C2 (WD-4, OD-W2) |
| 5 | Operator decisions send `profile_version`; `reverification_fields`; held change old → new (l.103) | A22a |
| 6 | Lab location by map pin or pincode, never typed coordinates (l.105) | B5, C3 (pin: ledger) |
| 7 | Key-claim page, once, used/expired (l.106) | A8 |
| 8 | "Accredited" only from `nabl_verified_at` / `accredited` (l.107, l.155) | A11, A18, A22a |
| 9 | Overnight opening hours (l.108) | A18 (split/join, W-10), C3 |
| 10 | Status messages to members; accepting nudge (l.109) | A9 (on screen); texts → ledger |
| 11 | Lab prices in rupees, bulk, withdraw, `NO_PRICED_TESTS` (l.152) | A18, A9 |
| 12 | Doctor shortlist add/remove; mark never reorders (l.154) | **A5 (DOCTOR nav), A14 (DOCTOR route), A11** |
| 13 | Distance km one decimal, total and per-test prices (l.155) | A11, A20 |
| 14 | Name search within the radius; "location approximate" (l.170) | A11, A20 |
| 15 | Patient `/o#token`, body POSTs, `X-Patient-Token`, `notice`, "Dr X suggests", code `ABCD-EFGH` (l.223) | A20 |
| 16 | Clinic attention banner, every reason (l.226) | A3, A10, A12 (`open_flags`), C2 |
| 17 | Timeline, send evidence and price snapshot; staff pick the doctor (l.229) | A11, A12 |
| 18 | Lab list, accept/decline, sample/testing, counter code with one 401 message (l.230) | A15 |
| 19 | Lab release/recollection; full phone once accepted; fasting/pregnancy/LMP (l.233) | A15 |
| 20 | Operator audited support view (O-12); pending changes in member view (l.235) | B6, C4, A22a |
| 21 | Review queue, old → new, approve (refuse after NB-007) (l.238) | A22a (refuse: ledger) |
| 22 | Visibility switch; resend (429 after 5); TIMER_FAILED text (l.241) | A14, A12, A3 |
| 23 | Lab reasons, recollection count, limit reached (l.244) | A15 |
| 24 | Lab upload then attach, reported/pending, correction reason, alert box, `overdue` (l.337) | A16, A17 |
| 25 | Doctor results, versions, flags, ranges; CRITICAL banner + Acknowledge; `<web>/orders/<id>` (l.340) | A13, A5, C2 |
| 26 | Patient RESULT page, download on press, ABHA honest messages (l.344) | A21 |
| 27 | Download `url` relative, open directly (l.346) | A13 (`PdfLink`, URL pattern) |
| 28 | **O-5 — blocks real patients** (l.348) | **B1a–B1d, C1** |
| 29 | O-7 new/reviewed marker (l.351) | ledger (OD-W6) |
| 30 | Correction notices for dashboard-only doctors, prominent (l.353) | **A13 (from report data, survives the flag), A12 (`open_flags`), B7** |
| 31 | Patient view: current only, correction line, `critical_notice`, `tests_not_performed` (l.355) | A21 |
| 32 | Lab "not performed"; `escalation_reached_nobody` (l.356) | A17 |
| 33 | `tests_not_performed`, `repeated_tests`; 409 VALUE_DIFFERS (l.358) | A13, A16 |
| 34 | ABHA question shows `abha_mask` (l.360) | A21 |
| 35 | PDFs in a new tab, never an iframe (l.361) | A13 |
| 36 | Lab withdraw; not performed with nothing reported; recollected sample (l.364) | A15, A17 |
| 37 | CURRENT/SUPERSEDED/WITHDRAWN, marks, flag order D-7 and reason (l.368) | A3, A13 (current first, superseded collapsed) |
| 38 | Patient: conditional critical notice, withdrawn never shown, CLOSED_NOT_PERFORMED (l.372) | A21 |
| 39 | Operator critical-alerts list, prominent (l.374) | A23 |
| 40 | Lab form wording; withdrawal codes; E-3; E-4; 429; "in testing" after sample (l.377) | A15, A16, A17 |
| 41 | WITHDRAWN marker, `corrected_later.change`, LATE_RESULT, `closed_reason` (l.382) | A13 |
| 42 | Flags clear only when a PERSON reviews; automatic reads never (l.385) | **A12 (no results read on open), A13 (explicit press), A4 (`usePoll` type), B3/B7 (`test_counts_never_clear_attention`, `test_order_read_never_clears_flags`)**; EHR docs → ledger |
| 43 | Patient `correction`; ABHA question text; RESULT link for all-withdrawn/closed (l.388) | A21 |
| 44 | Merged follow-up text (l.392) | backend only — ledger |
| 45 | Written value 40 / range 60 shown to the patient (l.394) | A16 |
| 46 | Lab's own reports by id after a move; other lab's withdrawn as marker (l.396) | A17 |
| 47 | Patient page `ordered_through`; family paused notice (l.427) | A20, B2, C1 |
| 48 | Lab no-doctor; "Patient contacted"; `ordered_through`, minor (l.428) | A15, A17 |
| 49 | Operator list incl. NO_DOCTOR; `phone-text-status` (l.431) | A23, B6, C4 |
| 50 | Family-app developer docs (l.433, l.477) | ledger (plan 08) |
| 51 | Operator "Patient contacted" with reason; `cancelled-order-status`; `since` (l.473) | A23, B6, C4 |
| 52 | Patient page `short_ref`; consent basis in plain words (l.481) | A20, B2, C1 |
| 53 | O-5 makes held texts recoverable; alert `kind` and H-9 reasons; Q-R6 (l.500) | B1c, B1d, A23; Q-R6 → ledger |
| 54 | 410 ORDER_CANCELLED page; adult-relative wording on the web (l.531) | A20, B2, C1 |
| 55 | Lab billing page; operator billing pages (l.552) | A19, A25a, A25b |
| 56 | Feature gating by plan (OD7-4) (l.554) | ledger |
| 57 | Printable PDF tax invoice and credit note (l.555) | ledger |
| 58 | Operator webhook replay after 3 member replays (l.559) | ledger (member replays: A9) |
| 59 | Lab billing fields; operator TDS action; 409 ALREADY_SUSPENDED (l.574) | A19, A25b, A22b |
| 60 | `tds_held_*`, `billing_stage_note`, TDS list/cancel, FY + quarter, `skipped`, unsuspend money, "already recorded as" (l.591) | A19, A25a, A25b, A22b |
| 61 | Payment-details setting (Q-7) (l.597) | ledger |
| 62 | Patient "confirm your ABHA"; publish-status texts; sender verify; operator ABDM pages (l.618) | A21, A12, A24, D1 |
| 63 | WAITING_FOR_YOUR_ANSWER, WITHDRAWN_BY_LAB; lab readiness page; EXPIRED_THROTTLED / CLOCK_SKEW rows; code-budget hit; patient adds own ABHA (l.647) | **A21 (statuses, the 429 `TOO_MANY_ABHA_CODES` message as the budget-hit view, own ABHA), A18 (readiness), A24 (rows)**; a budget VIEW (remaining codes) has no route → ledger |
| 64 | Q-5 pages: own ABHA; sender PATCH (l.669) | A21, A12 |
| 65 | Q-R3-1 sender PATCH of patient details (l.679) | ledger (owner); A12 explains option (a) |
| 66 | Operator wrong-ABHA page; clinic view of `GET /orders/{id}/abha` (l.682) | A24, A12 |
| 67 | The ABDM clock alarm reaches a person (l.686) | A24 (prominent); alerting → hosting ledger |
| 68 | **"Seeing is not acting"** (amendments-orders §9: a doctor who sees colleagues' orders cancels or resends only their own) | **B7 (`viewer_actions`), A12, A14** |
| 69 | **R-01** (suspended members continue existing work: a suspended clinic reads results and acknowledges criticals; a suspended lab reports accepted orders) | **A12, A16, D1 (`suspended.spec.ts`)** |

**Summary:** 69 rows — 54 mapped fully to tasks; 7 mapped in part with the remainder ledgered (#6 map pin, #10 member
texts, #21 refuse, #42 EHR-vendor docs, #53 Q-R6, #63 a remaining-codes view, #67 hosting alert); 8 deferred whole (#29,
#44 — backend only —, #50, #56, #57, #58, #61, #65).

## Not in this plan, because…

- **O-7 marker (#29):** what "reviewed" means is OD-W6; flags already clear only on a person's explicit read.
- **Member status texts (#10):** messaging + DLT; the A9 banner shows the same facts on screen.
- **"Refuse a held change" (#21, NB-007):** undecided what refusing an applied identity change means.
- **Merged follow-up text (#44):** backend only.
- **Family-app developer docs (#50) and EHR-vendor docs for mark-reviewed (#42):** plan 08's integrator documents.
- **Q-R6, Q-R3-1 (#65), Q-R10:** owner questions; no route is invented.
- **Feature gating (#56), printable tax invoice (#57, Q-A12), operator webhook replay (#58, DONT-DO #95), payment
  details (#61, Q-7):** owner / accountant decisions.
- **Map pin (OD-W5), a remaining-ABHA-codes view (#63, no route), the clock alarm reaching a person (#67, hosting).**
- **Step-up OTP for admin and operator acts (OD-W7, OD-W8):** owner decisions; recorded as NB-034.

## Self-review (done while writing, repeated after review round 1)

- **Spec coverage:** §3 → A5 nav; §4.1 modes → A11, A20; §4.2 family → A20, B2, C1, D1; §4.2a critical → A13, A17, A23,
  C2; §4.2b corrections → A13 (from report data), A17, A21; §4.3 states → A3, A10, A12; §4.4 → A12; §5 neutrality →
  Global Constraint W-8, A11/A20 server-order tests, check-safety rule; §7 → A5, A8, A9, C3; §7.5 one link one order →
  A20, B1a–c (texts only to the order's phone); §8.2 consent per order → A21 (explicit choice, no default); §9 → A19,
  A25a/b; §10 → Architecture. R-01 → row 69. amendments-orders §9 → row 68.
- **Code facts checked against `backend/app`:** `_counts_for_resend` and `_automatic_result_links_today`
  (`app/orders/service.py` ~l.1092–1105); `ceiling.texts_today` (`app/messaging/ceiling.py:103`, counts
  `PATIENT_TEMPLATES`); `lock_parties` / `lock_order` (`app/orders/service.py:167–184`) as the resend route uses them;
  `_member_caller_now` (`app/results/service.py:1184`, its own session clause today); `record_results_view` →
  `mark_reviewed` for any clinic session (`app/results/service.py:1064–1077`); `recompute_attention` one slot
  (`:423`); `OpeningSlot` opens < closes, `HHMM` ≤ 23:59, ≤ 14 slots (`app/members/profile.py:55, 164–176`);
  `MessageTemplate` / `SECRET_TEMPLATES` (`app/messaging/templates.py:20`) / `PATIENT_TEMPLATES` (`ceiling.py:60`);
  the redaction trigger list extended by 0061 from 0051's `OUTGOING_LEGAL`; `ALTER TYPE … ADD VALUE` in
  `autocommit_block` (0043); `DOWNGRADE_REFUSALS` (`app/migration_guard.py:53`); `GENERATED_HANDLE_PREFIXES`
  (`app/security/identifiers.py:68`); `RESULT_LINK_REQUIRED` (`app/results/router_patient.py:27`); member list paging
  `after` / `next_after` (`app/members/router.py:52`); the service role's table UPDATE from `0001_baseline_grants`; lab
  `overdue` (`app/orders/lab.py:460`); no `deactivate-operator-user` CLI exists today (added in B6); `LabOrderOut` has no
  `short_ref` today (added in B7).
- **Placeholders:** none; field lists not copied name the backend file to read first.
- **Names:** `api`, `kindOf`, `useApi`, `usePoll` (`BackgroundRoute`), `PdfLink`, `LabPicker`, `ValuesEditor`,
  `OpeningHoursEditor` (`splitOvernight`/`joinOvernight`), `PatientResultValue`, `send_fresh_link`, `open_attention`,
  `may_acknowledge`, `session_live_clause`, `background_read` — each defined once and used consistently.

## Plan review round 1 — changes (coordinator rulings → tasks)

| Ruling | What changed | Tasks |
|---|---|---|
| W-1 | Opening an order never reads results; explicit "Show results (records your review)"; `open_flags` with every outstanding kind; notices from report data | A12, A13, B7, Global Constraints, WD-10, coverage #30 #42 |
| W-2 | `sessionStorage` restore rule (`lastActivityAt`, `back_forward`), WD-3 wording corrected | A5, A6, A20, Global Constraints, Review Focus 1 |
| W-3 | O-5 split: per-order limits (2 per India day, 10-minute gap) on their own counter; excluded from `_counts_for_resend`, `_automatic_result_links_today`, `texts_today`; resend-route lock order; `PATIENT_NEW_LINK` essential text and its migration bookkeeping; renew/find rules; PK-range find; identical answers, timing recorded; proxy gate; summary sentence gated | B1a, B1b, B1c, B1d, B2, OD-W3 |
| W-4 | Keep-alive; background by route; one `session_live_clause()` (incl. downloads); touch once after the check in its own transaction, SQL "once a minute"; no grant line; e2e by owner SQL + `page.clock`; 0076 before 0077 | A6, B4, C2, Execution order |
| W-5 | API `no-store` middleware; per-path web caching; viewport, lazy chunks, 150 KB `/o` budget, 25-s timeout, noscript, Slow-3G/4×CPU 360×640 journey | B8, A1, A2, A5, D1, Global Constraints |
| W-6 | Patient-free `/seq` (clinic and lab), polled while open; non-dismissable changed banner; "Results as of" | B7, A4, A13, A15, Review Focus 3 |
| W-7 | Critical panel shows values before Acknowledge, only for `may_acknowledge`, superseded-report case; superseded collapsed "do not use"; urgency in words + icon everywhere; birth date or age exactly one; fixed patient header; lab attach confirmation; patient value component + sentinel fixtures | A3, A10, A11, A12, A13, A15, A16, A21, B7, Review Focus 4 |
| W-8 | Client neutrality constraint; server-order tests; check-safety rule; server price sort; opening hours shown | Global Constraints, A1, A11, A20 |
| W-9 | DOCTOR nav New order + Shortlist; ABHA answer explicit with no default; `RESULT_LINK_REQUIRED` page (+ renew); R-01 tests; "seeing is not acting" | A5, A14, A21, C1, A12, A16, B7, D1, coverage #12 #68 #69 |
| W-10 | Overnight hours split into two slots and re-joined; live save + read back | A18, C3 |
| W-11 | OD-W7..OD-W10 added, OD-W3 updated; NB-034 | Owner decisions, A9, A22b, A21, D1 |
| W-12 | Minors: exact CSP + COOP/CORP/frame-src; PdfLink URL pattern; check-safety extensions; invite/claim token `replaceState`; `next` cases; membership-switch remount; 403 MEMBERSHIP_NOT_YOURS clears; operator text routes audited and members refused; trace/video off, teardown sign-outs + operator deactivation, preview log scan; reference vs lab-code labels; `framenavigated` check; `after` param; upload double-click note; `GENERATED_HANDLE_PREFIXES` path; B3 counts against existing code + `test_counts_never_clear_attention` + polls stop on 403; B5 refuses approximate pincodes; B6 audited; API types regenerated after each B task; per-run phones; coverage table fixed; server wording rendered; ranges, labels, test names, plain flags; critical count on list open; resend-code countdown, patient-session warning, pending tests, 401 → 410; per-tab cost stated; WCAG 2.2 AA + route crawl + aria-live on change; lab 404 "no longer at your lab"; server size limit; A22 and A25 split | A1, A2, A3, A4, A5, A7, A8, A10, A13, A15, A16, A20, A21, A22a/b, A25a/b, B1a, B3, B5, B6, D1 |
