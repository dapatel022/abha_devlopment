# Plan 03 — Catalogue and Lab List: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (inline) or
> superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** One network test catalogue (seeded with ~65 common Indian tests and panels, LOINC codes verified, never
guessed); labs set which tests they offer and their own prices (dashboard or API, single or bulk, with their own
codes mapped to network codes); a clinic, an authorised app or a family app asks "which labs, near this pincode or
location, can do ALL of these tests right now?" and gets a list ordered by distance (or by total price) where
**nothing else can change a lab's position**; a doctor keeps a personal shortlist that is marked in the list but
never reorders it. A property-style neutrality test proves it.

**Architecture:** Same single FastAPI service (`backend/`). New module `app/catalogue/`:
`models.py` (catalogue tests, panel items, lab offers, pincode centroids, doctor shortlist), `seed.py` +
`data/catalogue_v1.json` (versioned seed, idempotent loader), `geo.py` (pincode centroid loader from the India Post
directory, haversine in Python and SQL), `service.py`, `lab_list.py` (the one ordered query), `router.py`
(public routes), `router_admin.py` (operator routes). `members.eligibility` gains the "priced tests" check in both its
Python and SQL forms. CLI: `load-catalogue`, `load-pincodes`.

**Tech Stack:** unchanged (Python 3.12, FastAPI 0.165, SQLAlchemy 2 async, Alembic, pydantic 2, pytest on real
PostgreSQL 16). No PostGIS, no new dependencies.

**Spec:** design §12 step 3; read §2 (anti-goals), §5, §6, §7.2–7.3, §9.2, §10, §13. Binding: rulings R-01..R-05
(`release-1-progress.md`); "Plan 03" obligations in `plan-01-carry-forward.md` (lab list uses
`lab_can_receive_clause()`; "accredited" only from `nabl_verified_at`; a lab with no priced tests is incomplete and
never listed; the neutrality test covers `nominated_by_member_id`).

## Global Constraints

- Everything in plans 01–02 still holds (UTC-aware times, `network_app` role, `DbSession` alias only, scope from the
  credential only, error envelope, literal routes before `/{id}`, typed audit/outbox payloads, `describe_exception()`
  only, route templates in logs, deny-by-default dashboard writes with `@write_roles` to open a route).
- Migrations continue from `0021` (0021 is the plan-02 follow-up). Least privilege: `network_app` gets no DELETE on any
  new table; catalogue entries and offers are retired/withdrawn, never deleted.
- **Money is integer paise** (`price_paise`, 1 ≤ p ≤ 10,000,000 = ₹1,00,000), never float; responses also carry a
  display string `"450.00"`.
- **Order of the lab list:** `distance` (default) = rounded distance (0.1 km), then total price, then the neutral
  tie-break; `price` = total price, then rounded distance, then the tie-break. **Neutral tie-break** =
  `md5(lab_id || ':' || query_fingerprint)` — deterministic for the same query (stable pages), not a fixed rank any
  lab holds across queries, and nothing a lab can set or buy.
- **Location, price and the tests offered are the only inputs to position.** Eligibility (§7.3 + priced tests) decides
  presence only.
- LOINC: a code is stored only if verified against a LOINC source in this plan (ledger names the source); otherwise
  `null`.

## Review Focus

1. **Neutrality** — any member attribute other than location, price and tests offered changes a position →
   `test_neutrality_property_*` (Task 6), including a guard that fails when a new `members` column is added without
   being classified.
2. **Presence** — suspended / not accepting / re-verification / unconfirmed channel / not approved / no priced tests /
   missing one test / withdrawn offer / retired test → absent (Task 6 `test_ineligible_labs_are_absent`).
3. **Scope** — a lab cannot change another lab's prices; an EHR app must name a clinic that authorised it; a lab cannot
   query the list (Task 4 `test_who_may_query_the_list`).
4. **Money** — floats refused; totals exact in paise (Task 2 `test_prices_are_integer_paise`).
5. **Distance** — haversine matches known city pairs; SQL and Python agree (Task 3).

---

## File structure

```
backend/app/catalogue/__init__.py
backend/app/catalogue/models.py        CatalogueTest, CataloguePanelItem, LabTestOffer, PincodeCentroid, DoctorLabShortlist
backend/app/catalogue/data/catalogue_v1.json        versioned seed (codes, names, specimens, LOINC, panel members)
backend/app/catalogue/data/pincode_offices_seed.csv real India Post rows for the ecosystem area (data.gov.in)
backend/app/catalogue/seed.py          load_catalogue(): idempotent upsert of the seed, audited
backend/app/catalogue/geo.py           haversine_km(), haversine_sql(), centroids_from_offices(), load_pincodes()
backend/app/catalogue/schemas.py       request/response models
backend/app/catalogue/service.py       catalogue reads, operator add/retire, lab offers (single, bulk, withdraw), shortlist
backend/app/catalogue/lab_list.py      THE ordered query + access rules
backend/app/catalogue/router.py        /api/v1/catalogue/*, /api/v1/members/me/tests*, /api/v1/lab-list, /api/v1/lab-shortlist*
backend/app/catalogue/router_admin.py  /api/v1/admin/catalogue/*
backend/app/members/eligibility.py     + priced-tests check (Python + SQL)
backend/app/payloads.py                + catalogue.* / lab_offers.* / shortlist.* audit schemas
backend/app/cli.py                     + load-catalogue, load-pincodes
backend/alembic/versions/0022_catalogue.py, 0023_lab_offers.py, 0024_pincode_centroids.py, 0025_doctor_shortlist.py
backend/tests/test_catalogue.py, test_lab_offers.py, test_geo.py, test_lab_list.py, test_shortlist.py, test_neutrality.py
scripts/verify/catalogue-check.sh      live check through the running API + worker
```

---

### Task 1: Network test catalogue (seed + loader + read + operator add/retire)

**Interfaces:**
- Tables: `catalogue_tests(id, code UNIQUE [A-Z0-9_]{2,20}, name, specimen enum, loinc_code NULL CHECK
  '^[0-9]{1,7}-[0-9]$', is_panel, source SEED|OPERATOR, seed_version, retired_at, retired_by, created_at, updated_at)`;
  `catalogue_panel_items(panel_id, test_id, PK both)` (components are never panels; a panel is priced by the lab as
  one item; offering every component does NOT imply offering the panel).
- `seed.load_catalogue(db, actor) -> {"created": n, "updated": n, "unchanged": n}` — inserts missing codes, updates
  name/specimen/LOINC/panel items of SEED entries whose data changed, never touches OPERATOR entries, never un-retires.
- Routes: `GET /api/v1/catalogue/tests` (any authenticated member incl. PENDING, or operator; `include_retired`),
  `GET /api/v1/catalogue/tests/{code}`; operator `POST /api/v1/admin/catalogue/tests` (Idempotency-Key),
  `POST /api/v1/admin/catalogue/tests/{code}/retire`.
- Audit: `catalogue.seed_loaded {created, updated, unchanged, seed_version}`, `catalogue.test_added {test_id,
  is_panel}`, `catalogue.test_retired {test_id}`.
- [ ] RED: `test_seed_loads_and_is_idempotent`, `test_seed_loinc_codes_are_the_verified_set`,
  `test_panels_list_their_components`, `test_operator_adds_and_retires`, `test_retired_entries_are_never_deleted`
  (service role has no DELETE), `test_members_cannot_add_catalogue_entries`, `test_pending_member_can_read_catalogue`.
- [ ] GREEN; full suite + ruff; commit.

### Task 2: Labs' tests and prices

**Interfaces:**
- Table `lab_test_offers(id, lab_member_id, test_id, price_paise CHECK 1..10_000_000, lab_code NULL [A-Za-z0-9._/-]{1,40},
  withdrawn_at, created_at, updated_at)`, UNIQUE(lab, test), UNIQUE(lab, lab_code) WHERE lab_code IS NOT NULL.
- Routes (LAB members only; `MemberOnboardingCaller` — R-02 a PENDING lab completes its tests, R-01 a suspended lab
  still reads and maintains its own): `GET /api/v1/members/me/tests`, `PUT /api/v1/members/me/tests/{code}`
  `{price_paise, lab_code?}`, `POST /api/v1/members/me/tests/{code}/withdraw`, `POST /api/v1/members/me/tests/bulk`
  `{items:[{code, price_paise, lab_code?}] (1..500), withdraw_missing: false}` (all-or-nothing, Idempotency-Key).
  Writes: LAB_ADMIN session or the lab's key (global guard default).
- Eligibility: `lab_can_receive(member, *, priced_tests: int)` adds `NO_PRICED_TESTS`; `lab_can_receive_clause()` adds
  an EXISTS on an active offer of a non-retired test; `summary()` counts them. `missing_fields` unchanged (ruling).
- Audit `lab_tests.updated {created, updated, withdrawn, reinstated}` (counts only: prices are not identifiers but
  the trail needs no amounts; the offer row has them).
- [ ] RED: `test_lab_sets_and_reads_prices`, `test_prices_are_integer_paise` (float/str/0/negative/huge → 422),
  `test_bulk_upsert_maps_lab_codes`, `test_bulk_is_all_or_nothing`, `test_bulk_withdraw_missing`,
  `test_lab_codes_unique_per_lab`, `test_staff_cannot_change_prices`, `test_only_labs_have_tests`,
  `test_retired_test_cannot_be_priced`, `test_no_priced_tests_means_not_receivable` (Python and SQL agree),
  `test_suspended_lab_reads_its_own_tests`.
- [ ] GREEN; suite; commit.

### Task 3: Pincode centroids and distance

**Interfaces:**
- Table `pincode_centroids(pincode PK, latitude, longitude, office_count, source, loaded_at)`.
- `geo.centroids_from_offices(rows) -> dict[pincode, (lat, lon, n)]`: rows with numeric coordinates inside India;
  discard an office > 25 km from its district's median; centroid = median lat, median lon of what remains.
- `geo.load_pincodes(db, rows, source)`; CLI `load-pincodes [--csv FILE]` (no file → the committed seed).
- `geo.haversine_km(lat1, lon1, lat2, lon2, radius=6371.0088)` and `geo.haversine_sql(lat_col, lon_col, lat, lon)`.
- [ ] RED: `test_haversine_known_pairs` (Rosetta Code BNA–LAX 2887.26 km at R=6372.8; Delhi–Mumbai, Bengaluru–Chennai
  within 0.5 % of published great-circle values), `test_sql_and_python_agree`, `test_outlier_offices_are_discarded`,
  `test_seed_centroids_come_from_the_committed_rows`, `test_loader_is_idempotent`.
- [ ] GREEN; suite; commit.

### Task 4: The lab list

**Interfaces:** `GET /api/v1/lab-list?tests=CBC,HBA1C&pincode=560034|lat=&lon=&sort=distance|price&radius_km=25
&limit=20&offset=0[&clinic_id=][&doctor_id=]` → `{items:[{lab_id, name, address{line1,line2,city,pincode},
distance_km, total_price_paise, total_price_rupees, prices:[{code, price_paise}], accredited, opening_hours,
doctor_shortlisted}], total, limit, offset, sort}`.
- Caller rules: CLINIC (any clinic role, or key) approved; APP: PHR alone, EHR/EMR only with `clinic_id` of a clinic
  that authorised it; operator (support); LAB → 403 (ruling); PENDING/REJECTED → 403.
- 1–20 distinct active codes; unknown → 422 `TEST_UNKNOWN`; retired → 422 `TEST_RETIRED`; exactly one location;
  unknown pincode → 422 `PINCODE_UNKNOWN`; `radius_km` 1–100 (default 25); `limit` 1–50; `offset + limit ≤ 200`.
- [ ] RED: `test_list_orders_by_distance_then_price`, `test_list_orders_by_price`, `test_lab_missing_one_test_absent`,
  `test_totals_are_exact`, `test_accredited_only_from_nabl_verified_at`, `test_radius_and_pagination_caps`,
  `test_who_may_query_the_list`, `test_location_rules`, `test_ties_are_deterministic`.
- [ ] GREEN; suite; commit.

### Task 5: Doctor's personal shortlist

**Interfaces:** table `doctor_lab_shortlist(id, clinic_member_id, doctor_id, lab_member_id, added_at, added_by,
removed_at)`, unique active (doctor, lab). Routes: `GET /api/v1/lab-shortlist`, `POST /api/v1/lab-shortlist`
`{lab_id}` (Idempotency-Key), `POST /api/v1/lab-shortlist/{lab_id}/remove`. The doctor is: the session's
`doctor_for_caller` (DOCTOR or self-linked admin, `@write_roles("DOCTOR")`); the clinic's key naming `doctor_id`;
an authorised EHR/EMR app naming `clinic_id` + `doctor_id`. CLINIC_STAFF cannot edit a doctor's shortlist.
- [ ] RED: `test_doctor_shortlists_a_lab`, `test_shortlist_marks_but_never_reorders`, `test_staff_cannot_edit`,
  `test_app_needs_authorisation`, `test_shortlist_is_per_doctor_and_clinic`, `test_only_approved_labs`.
- [ ] GREEN; suite; commit.

### Task 6: Neutrality

- [ ] `test_neutrality_property_members_columns` — seeds × 40 generated labs; for every `members` column not in
  {location, eligibility facts, id}, mutate it on random labs and assert the id order (both sorts) is unchanged.
- [ ] `test_neutrality_property_related_rows` — nominations (`members.nominated_by_member_id`,
  `member_invites.nominated_by_member_id`), API keys, memberships, evidence, audit/outbox volume, app authorisations,
  doctor shortlists, offer `lab_code`/timestamps, offers for OTHER tests.
- [ ] `test_members_columns_are_all_classified` — fails when a new column appears (forces a neutrality decision, e.g.
  plan 07's plan column).
- [ ] `test_order_by_uses_only_location_price_and_tiebreak` — the compiled statement's ORDER BY.
- [ ] `test_ineligible_labs_are_absent` — every presence rule.
- [ ] suite; commit.

### Task 7: Live check and documents

- [ ] `scripts/verify/catalogue-check.sh` (needs `OPERATOR_KEY`, `API_LOG`, `WORKER_LOG`): catalogue present; two
  approved labs (joined by link, approved with evidence) set prices — one by session, one by key bulk upsert; a clinic
  lists a 3-test order from a pincode (distance order, then price order); accepting-orders off removes a lab; a lab
  missing one test is absent; stored prices read back from the DB; no identifiers in the logs.
- [ ] Run with `members-join-check.sh` and `foundation-check.sh`; stop processes; revoke check keys.
- [ ] README, CLAUDE.md CURRENT STATE, KNOWN-BUGS, DONT-DO (real bugs only), carry-forward, progress row; commit.
