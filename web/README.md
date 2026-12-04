# Order network — web app

One React + TypeScript app (Vite) for everyone who has no software of their own: sign-in, clinics (doctor, staff,
admin), labs, the patient's link pages (`/o`) and the network team's (operator's) pages. It calls ONLY the network's
public API, exactly like an EHR or a family app would — no private endpoint, no API key in the browser.
Plan: `docs/superpowers/plans/2026-12-03-plan-web-dashboards.md`; the owner note:
`docs/superpowers/specs/2026-12-03-amendments-web.md`.

## Run

```bash
cd web
PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci   # the packages in package-lock.json; never a browser download
npm run dev                      # http://127.0.0.1:5173, /api/* forwarded to the API on http://127.0.0.1:8300
npm run build && npm run preview # the built app with the security headers below (what the journeys use)
```

The API (`backend/README.md`) must run on `127.0.0.1:8300`. Links in texts point at `PUBLIC_WEB_BASE_URL`
(the backend setting; default `http://127.0.0.1:5173`).

| Setting (build time) | Default | Meaning |
|---|---|---|
| `VITE_PATIENT_IDLE_MINUTES` | 10 | A patient's visit ends after this many idle minutes once results are on screen (shared family phones, OD-W9). |

Fixed in code (owner decisions OD-W2): a dashboard person is signed out after **15 idle minutes in the browser**
(a warning one minute before), the server ends a session after **30 minutes** without a request, and the page sends a
keep-alive at most every 5 minutes while the person is active. Background counts and the open order's change check
never keep a session alive.

## Test

```bash
npm test                  # unit tests (Vitest + jsdom + Testing Library + axe-core); TZ is set to a non-India zone on purpose
npm run typecheck         # TypeScript, strict (src, scripts, e2e, the configs)
npm run check:safety      # no innerHTML/eval/localStorage/console/raw API paths/... in src (scripts/check-safety.mjs);
                          # every <form onSubmit> carries the Enter guard (src/ui/form.ts noImplicitSubmit) or an
                          # "implicit-submit: allowed — <why>" comment right above it (single-field search/code forms)
npm run build && npm run check:bundle   # the patient pages (/o) load ≤ 150 KB of gzipped JavaScript
npm run api:types:check   # src/api/schema.d.ts and admin-schema.d.ts match the backend's OpenAPI
```

Journeys in a real browser (the INSTALLED Google Chrome — Playwright never downloads one) against a real API and worker
on the dev database: `OPERATOR_KEY=… ../scripts/verify/web-e2e.sh` (every journey, ABDM off; the desktop project
`main` and the phone project `mobile`), and `OPERATOR_KEY=… ../scripts/verify/web-e2e.sh --abdm` (the ABDM journey,
against the FAKE gateway the script starts — never a real ABDM host). The script builds the app, starts and stops the
API, worker (and fake), creates one operator person for the run and deactivates it at the end, then fails on any
ERROR/Traceback line or any of the run's phones, names, codes, tokens or keys in the API, worker, preview (or fake) log.
Traces, videos and screenshots are off (they would store patient data). See `scripts/verify/README.md`.

- `e2e/*.spec.ts` — one journey per area (sign-in, joining, clinic orders, results, the lab, the patient, the
  operator, billing, family orders, R-01 suspensions, ABDM).
- `e2e/mobile.spec.ts` — 360×640, Chrome's "Slow 3G" and a 4× CPU slowdown through the DevTools protocol: the code
  step within 20 s, no sideways scrolling, the whole choice flow.
- `e2e/route-crawl.spec.ts` — every route of the router table (`src/auth/roles.ts` `PAGES`) as each role, and the
  patient and public pages in each state, through axe (WCAG 2.2 A/AA): 0 serious or critical violations.

## Rules every page follows (web review round 2)

- **A re-read never wipes what a person typed or was told.** `useApi` keeps the data on screen while the SAME read is
  redone (`keepOnReload`, default on; never across a change of record). Drafts that must survive any re-read live above
  it (the lab's report draft, per order id; the clinic's shown results). Unit tests of "act, then re-read" answer the
  re-read after a real delay (DONT-DO #132).
- **Enter never sends clinical data** (above). Writes that cannot be undone ask first and name whom they affect.
- **The patient's page never claims a range status the lab did not give:** "within … range" only for the lab's NORMAL
  flag; an unflagged value says "The lab did not mark this value — ask your doctor what it means".
- **A report PDF that still prints a withdrawn or corrected value says so beside its download button**, by the test's
  name (patient, clinic and lab).
- **The clinic is offered only what the API will do:** "Text the patient a new link" follows
  `src/pages/clinic/resendStates.ts`, pinned to `backend/app/orders/states.py` by `resendStates.test.ts` (it reads the
  Python).
- **A lost answer followed by an edit never makes a second object silently** (`src/ui/lostAnswer.ts`): the changed
  press is held once with "We could not confirm whether … — check … first". Round 3 (API3-6): a body whose answer was
  lost keeps its Idempotency-Key until a known answer for THAT body, so restoring it after a refused edit is replayed,
  never made twice (`src/ui/intent.ts`).

## Rules added by web review round 3 (rulings AA-1..AA-9)

- **What the clinic sees is never older than what the order says (AA-1).** Results held by the order page are kept
  only while the order's results marker (`results`: report count, current report ids, tests pending) matches the
  marker when they were read or the read's own; otherwise they are dropped and the page says "The results were updated
  — read them again." (never re-read by itself: a clinic person's read is their review). The critical panel offers
  "acknowledge" only with the alert's report CURRENT in the read, its values (or "This report has no typed values — open
  its PDF before acknowledging") in the panel.
- **Flags agree with the numbers and the critical answer (AA-2).** A changed pre-filled value or range clears its flag
  ("Choose the flag again … (was: High)"); a flag that contradicts the typed range is questioned (NORMAL outside it, a
  low flag above it, a high flag below it), each value named by its row, "go back" focusing its flag; "not critical"
  with a critical flag is refused, naming the value. Never a flag derived on the client.
- **The lab's typing lives above every read and is guarded (AA-3, AA-5).** The report draft and every open correction
  are kept by `LabOrder` per order (memory only); after each re-read a test reported meanwhile leaves the draft, named,
  its values shown to compare and never sent, and the identity tick is asked again; leaving with typed work asks first
  (`useDirtyGuard`, also for the banner's links). A correction refused because its report changed keeps its typing.
- **A correction confirms its target (AA-4):** "Send the correction for <name>, order <ref>, replacing report version
  N?". Confirmations that close or change something name the order and the patient (UX3-10).
- **The back/forward cache (AA-6):** `src/ui/bfcacheCurtain.ts` hides the page synchronously in `pagehide` (persisted)
  in the public, dashboard and patient areas; a shown API key is dropped with `flushSync` in the handler. Tests of such
  handlers dispatch the event WITHOUT `act()` and assert at once.
- **A re-read on its way is said:** `useApi` reports `refreshing`; the lab's changed banner stays with "Reading the order
  again…" until the answer comes (UX3-8).
- **A list's page belongs to its filter (API3-4):** a new filter — the select or a banner link — starts on page 1.

## What the hosting proxy must do (go-live gates)

The web app and the API are served under ONE name (WD-1): the proxy serves the built files and forwards `/api/*` to the
API. **Do not add CORS** anywhere — the browser only ever talks to its own origin; the API has no CORS on purpose.

**Headers on every HTML answer** (the values `vite preview` sends today, `src/security-headers.ts`):

```
Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'
Referrer-Policy: no-referrer
X-Content-Type-Options: nosniff
Cross-Origin-Opener-Policy: same-origin
Cross-Origin-Resource-Policy: same-origin
Permissions-Policy: geolocation=(self), camera=(), microphone=()
```

**Caching per path:** `/assets/*` (hashed file names) → `Cache-Control: public, max-age=31536000, immutable`;
everything else, HTML above all → `Cache-Control: no-store`. Every `/api/v1` answer already says `no-store` (B8).
Every unknown path answers the app's `index.html` (the app shows its own "Page not found").

**Never log these paths** (a token can be in them): `/join/*`, `/claim-key/*` (older texted links carry the invite or
key-claim token in the path), `/api/v1/public/invites/*`, `/api/v1/public/api-key-claims/*`, `/api/v1/files/*`. The
patient's link carries its token after `#`, which the browser never sends.

**Rate limits** per client address as the proxy sees it (never a client-supplied `X-Forwarded-For`) on the public API
routes listed in `backend/README.md` "Public endpoints and the proxy" — above all `POST /api/v1/patient-links/renew`
and `/find` ("Text me a new link": without a limit anyone can make the network text a known phone; NB-022) and
`GET /api/v1/public/pincodes/*`.

Use HTTPS only (HSTS) on the real name.

## Known limits (said to the owner)

- **One code per hand-opened tab:** sessions live in the tab's `sessionStorage` only (never `localStorage`, cookies
  or IndexedDB). A new tab opened by hand starts signed out; a tab restored from history after its idle limit is
  signed out (on the server too). A person who opens three tabs signs in three times (3 codes per phone per 15 minutes).
- **OD-W10:** a report PDF already opened in ANOTHER tab (the 5-minute download link) stays visible after an idle
  sign-out — the browser owns that tab. The link itself stops working after 5 minutes.
- **Not built:** a fresh code before dangerous admin or operator acts (OD-W7, OD-W8 — KNOWN-BUGS NB-034); a map pin
  for a lab's location (OD-W5: the pincode's centre is used); the "new / reviewed" marker (OD-W6).
- English only in release 1; every word the pages say is in `src/text/` (translatable).
