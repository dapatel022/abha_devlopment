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
npm run check:safety      # no innerHTML/eval/localStorage/console/raw API paths/... in src (scripts/check-safety.mjs)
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
