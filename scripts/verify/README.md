# Verify scripts

## Working check for this project
| Script | What it proves |
|---|---|
| `foundation-check.sh` | Plan 01 foundation, live, 14 steps: health/ready, member + key lifecycle through the public API (since plan 02 round 2 the member key arrives through an app's one-time claim link, so the outbox worker must run), stored values, audit and outbox rows, revocation, database roles and append-only triggers, no values in the PostgreSQL log, no owner/superuser credentials in the API or worker, timestamped route-template access lines. Usage in `backend/README.md`. |
| `members-join-check.sh` | Plan 02 members join, live, 26 steps: operator invite → worker delivers the locally captured message → link opened twice (not used up) → submitted (channel confirmed) → admin phone-OTP sign-in → evidence → operator approval → accepting switch → can-receive true → suspend (false, profile still readable) → unsuspend → staff invite → staff sign-in → staff refused on writes → sign-out → clinic sign-up with its admin as doctor → doctor and clinic approval → app invite with an Idempotency-Key retry → key through a one-time claim link (operator never sees it) → clinic authorises the app (sendable, doctor list) → a claim link dies on channel revoke → a contact change warns the old contact and holds new keys (72 h); then reads stored rows back (phones protected, no phone/OTP/token in any table, audit doors) and checks the API and worker logs for leaks. Needs `OPERATOR_KEY`, `API_LOG`, `WORKER_LOG`. |
| `catalogue-check.sh` | Plan 03 catalogue and lab list, live, 16 steps (incl. a name search; its seed pincode load is create-only and never alters a loaded environment): catalogue + pincode centroids loaded (CLI) → lab A joins by link, approved with evidence, switched on, not receivable until priced → prices in its session (a float price refused) → lab B joins and collects a key by one-time link → bulk price upload with its own codes (Idempotency-Key retry = same answer) → an approved clinic (admin = doctor) lists a 3-test order near 560034: distance order, then price order → staff find the lab by part of its name → doctor shortlists the dearer lab (marked, order unchanged) → accepting off removes a lab → a withdrawn test removes a lab from that order only → a lab is refused the list → stored prices read back → lab B's key revoked → logs checked for leaks. Judges only its own labs (earlier runs leave test labs nearby). Needs `OPERATOR_KEY`, `API_LOG`, `WORKER_LOG`. |

## EHR templates (not yet adapted)
These nine scripts came from the EHR project on 2026-11-19. They are **starting templates, not working
checks for this project**: they assume the EHR's setup
(Kong gateway, `X-Service-API-Key` headers, a login endpoint, the EHR's container names).

EHR tenant ids, service keys and test logins were removed. Placeholders to fill in when adapting:
`00000000-0000-0000-0000-000000000000` (tenant id), `<service-api-key>`, `CANONICAL_AUTH_KEY`,
`VERIFY_LOGIN_EMAIL` / `VERIFY_LOGIN_PASSWORD`.

| Script | Purpose | Adapting needed |
|--------|---------|-----------------|
| `service-health.sh` | Is a service up and configured? | Low |
| `schema-match.sh` | Do database tables match the code's models? | Low |
| `deep-validate.sh` | Field-by-field data check, beyond "it returned 200" | Medium |
| `wiring.sh` | Is an endpoint reachable through the gateway? | Medium |
| `auth-test.sh` | Does an endpoint reject bad or missing credentials? | High (this network uses its own API keys) |
| `research.sh` | Gathers facts about an area before work starts | Medium |
| `all-services.sh` | Health sweep of every service | High |
| `frontend-check.sh`, `visual-check.sh` | Frontend build and rendered-page checks | When a frontend exists |

Not copied: the other 35 EHR scripts, which test EHR-only features.
