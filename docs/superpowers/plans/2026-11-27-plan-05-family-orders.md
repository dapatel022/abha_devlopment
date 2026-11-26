# Plan 05 — Family-ordered tests: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task, test-first (RED observed before GREEN). Steps use
> checkbox (`- [ ]`) syntax for tracking.

**Goal:** A family (PHR) app — the owner's family app or any other approved one, through the same public API door —
places a lab order with no doctor for its account holder or a family member. The patient side chooses the lab (in the
app, by link, or "decide later" with a code). The lab works it as it works any order. Results go to the app (patient
view) and to the patient by link. A critical result tells the patient at once to contact a doctor today and asks the lab
to phone the patient. The ABHA question can be answered in the app. Texts to one phone are capped per day (NB-017).

**Architecture:** The same single FastAPI service. No new module tree. A new `app/orders/family.py` holds the family
rules: who may order, the minor rule, the consent check, the app's display name. A new `app/messaging/ceiling.py` holds
the per-phone ceilings. All other changes are small edits to the existing paths: `create_order`, `send_to_lab`,
`message_patient`, `results.critical`, `results.abha`, the timer sweep. Five migrations, one per task that needs a
schema change.

**Tech Stack:** Unchanged: Python 3.12, FastAPI, SQLAlchemy 2 async, Alembic, httpx, pytest on real PostgreSQL 16,
MinIO. No new dependency.

**Spec:** `docs/superpowers/specs/2026-11-23-lab-order-network-design.md`: §2 goal 3, §3 (APP member), §4.2, §4.2a
(family orders), §4.2b, §4.4, §5, §7.2 (APP), §7.5 (family-app orders, minors), §8.2, §9.1, §9.3, §9.6, §14.6–14.7.
Amendments `2026-11-26-amendments-orders.md` and `2026-11-26-amendments-results.md` are treated as current. Binding:
R-01..R-05 (`release-1-progress.md`) and every "plan 05" item in `plan-01-carry-forward.md` (table below).

---

## Rulings (P5-n) — each one can be reversed by the owner

The design leaves most of the family path to the builder. Each ruling below states what is built and what it costs if
the ruling turns out wrong.

| # | Ruling | Cost if wrong |
|---|---|---|
| P5-1 | **Who places a family order:** only an APPROVED, channel-confirmed, not-suspended `APP` member of kind `PHR`, with its own key, through `POST /api/v1/orders` (`NewBusinessCaller`, Idempotency-Key required). The patient cannot order through the network's own pages: patients have no accounts (§7.4), and release 1 has no consumer front door (§2 non-goals). No code names a particular app: the owner's family app gets nothing another PHR app cannot (separation rule 2; a test checks it). | A patient without a PHR app cannot order without a doctor. Adding a door later is a new plan. |
| P5-2 | **Which tests need no doctor:** each catalogue entry gets a `family_rule`: `ALLOWED`, `ADULTS_ONLY` or `NOT_ALLOWED`. Catalogue seed v3 sets them. Entries added by the operator default to `NOT_ALLOWED`. A panel is never looser than any of its components (the seed loader refuses one that is). The rule is checked at creation (422 `TEST_NEEDS_A_DOCTOR` / `TEST_NOT_FOR_MINORS`, naming the codes) and again at every send. Seed v3 marks every code `ALLOWED` except these. **NOT_ALLOWED:** `HIV_SCREEN` (HIV/AIDS Act 2017: informed consent and counselling); `HBSAG` and `HCV_AB` (counselling under the national viral hepatitis programme); `PT`, `INR` and `PT_INR` (drug-dose decisions); `MALARIA_AG`, `DENGUE_NS1`, `DENGUE_IGM`, `WIDAL`, `URINE_CS` and `STOOL_RE` (acute illness: a prescriber's decision is needed the same day); `AMYLASE` and `LIPASE` (acute abdomen); `PERIPHERAL_SMEAR` (the pathologist's narrative is written for a clinician). **ADULTS_ONLY:** `BHCG`, `URINE_PREG` and `PSA`. This is a policy list, not a clinical judgement. Owner decision OD-1. | Too strict: families must see a doctor for tests they could have ordered. Too loose: legal risk. Either way, the fix is seed v4 and no code changes. |
| P5-3 | **A family order carries no doctor, no clinic, no clinical note and no urgency other than `ROUTINE`.** `URGENT` is a clinical call. Fasting, pregnancy and LMP stay allowed (the lab uses them). Anything else gets a 422 `NOT_FOR_FAMILY_ORDERS` that names the field. | The app cannot mark an order urgent. A patient who is unwell is told to see a doctor anyway (P5-13). |
| P5-4 | **The person ordering vs the patient.** Every family order names `family.account_ref` (the app's own account id), `family.relationship` (patient to account holder: `SELF`, `CHILD`, `PARENT`, `SPOUSE`, `SIBLING`, `GRANDPARENT`, `GRANDCHILD`, `OTHER_FAMILY`) and `family.consent` = {`basis`, `recorded_at`, `text_version`}. The basis is one of `SELF`, `PARENT_OR_GUARDIAN_OF_MINOR`, `ADULT_PATIENT_AGREED` or `LAWFUL_GUARDIAN_OF_ADULT` (DPDP s.9). `X-Actor-Id` (the account holder's id in the app) is REQUIRED and is stored as the order's `entered_by`. **Minor** = under 18 on today's date in India, worked out from the birth date or age. It is never taken from the app. A minor needs `PARENT_OR_GUARDIAN_OF_MINOR`. `SELF` needs an adult and relationship `SELF`; a minor cannot order for themselves (422 `MINOR_NEEDS_GUARDIAN`). `recorded_at` may not be in the future (database clock + 5 minutes). The network does **not** verify the relationship. The app attests, as design §7.5 says ("the family app … is responsible for its own users' consent"). | A dishonest app could order for a stranger. Limits on that: the audit (declared actor and consent basis), the per-phone ceilings (P5-18) and operator suspension. Proof of relationship waits for plan 06 / the lawyer (OD-2). |
| P5-5 | **What waits for ABHA linking (plan 06).** The ABHA number on a family order stays unverified (`abha_verified` false), and nothing is published. A family record joins a clinic's record of the same person **only** through a verified ABHA (§7.5), never by phone or name. There is no proof-of-relationship document in release 1. | None now. Plan 06 adds the verification OTP, which goes to the ABHA's own mobile. |
| P5-6 | **Keying, by analogy with (app, clinic, ref):** a family patient record is keyed by (app, `account_ref`, member `ref`). The member `patient.ref` is REQUIRED for family orders (422 `PATIENT_REF_REQUIRED`). Both `patients` and `orders` get a stored generated column, `patient_scope` = `clinic_member_id::text`, or `'acct:' \|\| family_account_ref` when there is no clinic. That column is NOT NULL (a CHECK makes sure exactly one source is set). `fk_orders_patient_owner` becomes (`patient_id`, `sender_member_id`, `patient_scope`) → `patients(id, owner_member_id, patient_scope)`, so a clinic-less order can never point at a clinic's record or at another account's record. This closes the MATCH SIMPLE gap from the carry-forward. The patients' unique index becomes (`owner_member_id`, `patient_scope`, `sender_ref`). | An app that moves a person between accounts creates a second record (each order keeps its own snapshot). |
| P5-7 | **Per-order snapshot:** the same `_snapshot` as clinic orders, plus the family facts stored on the order (`family_account_ref`, relationship, `patient_is_minor`, consent basis/time/version). None of them is ever updated later. | None. |
| P5-8 | **One order = one person.** The owner's "order labs in one shot" means one call per family member, each with its own Idempotency-Key. There is no batch endpoint. | The app makes N calls. A batch endpoint can be added later without schema change. |
| P5-9 | **Lab choice for family orders (§4.2: always the patient side, ③).** `lab_choice.mode`: **`CHOSEN_IN_APP`** (with `lab_id`): the order is SENT at once. The send records `choice_mode = ASK_PATIENT`, `chosen_by = PATIENT` and the new evidence `APP_RECORDED_PATIENT_CHOICE` (`evidence_actor` = declared actor, `evidence_ref` NULL), added to `states.ALLOWED_CHOICES` and `ck_order_sends_choice` in one migration (carry-forward). **No** `ORDER_SENT` text: the app shows it, and a webhook goes out. **`ASK_PATIENT`**: the link is texted to the order's phone (family wording). **`DECIDE_LATER`**: a code is issued and texted to the order's phone **only**. The API answer gives `code_sent_to` (the masked phone), never the code. The clinic modes (`PATIENT_CHOSE_IN_CLINIC`, `DOCTOR_PRESELECTED`) are refused for PHR apps, and the family modes are refused for clinics and EHR apps (422 `MODE_NOT_FOR_THIS_SENDER`). | The app cannot show the code on screen. The user reads the text (the code is a secret paired with an OTP). |
| P5-10 | **Choosing again from the app:** `POST /api/v1/orders/{id}/lab-choice` `{lab_id}`. Only the PHR app that sent the order may call it, and `X-Actor-Id` is required. It is allowed in `PATIENT_MAY_CHOOSE` (after a decline, a release or no response, or while SENT and not yet accepted), and only through `send_to_lab`. The patient's link keeps working as well. | Two patient-side ways to choose (app and link). Both are the patient's; the latest send wins. |
| P5-11 | **Neutral list:** the app reads the same `lab_list.build_query` + `run` (PHR is already allowed with no clinic, plan 03). The list shows no doctor marks. There is no app-level preference, sort or boost. Family orders join the neutrality property test as "many orders at some labs". | None. |
| P5-12 | **Who sees family results:** (a) the sending PHR app, through the **patient's view** (`PatientResultsOut`, ruling E-1: current reports only, fixed correction sentences, critical notice, no lab free text, no superseded files, no alert times) at `GET /api/v1/orders/{id}/patient-results`; (b) the patient, through the RESULT link + OTP; (c) the lab, as for any order. The clinic view `GET /orders/{id}/results` answers 403 `FAMILY_APP_PATIENT_VIEW` to PHR apps. The order detail hides `critical_alert` (the alert timeline) for PHR apps. Download links are for current reports only. `mark-reviewed` works for the app with `X-Actor-Id` (E-7). | The app cannot show the lab's comments. Neither can the patient (E-1). |
| P5-13 | **Critical result with no doctor — no escalation to any doctor.** The network never picks a doctor for the patient (no referral, product rule 3). At once: (1) the patient is texted the lab's plain message with the lab's phone and **"If you feel unwell, seek care now."**; (2) the app gets `order.critical_result`; (3) **the lab is texted at once** (if its contact is a phone): "phone the patient now". The lab's own legal duty to communicate critical results stays with the lab (§4.2a). A `critical_alerts` row with `kind = NO_DOCTOR` is written. It closes when the lab records "patient contacted" (`POST /lab/orders/{id}/critical-alerts/patient-contacted`) or when the app acknowledges, naming the person. If it is still open after `CRITICAL_ESCALATE_AFTER_MINUTES`, the lab gets **one** reminder text and the order goes on the operator's list (`unreached_at`). If the lab has no phone contact, the order goes on the operator's list at once. A NO_DOCTOR alert never pages clinic admins and is never marked "escalated": it stays open, and on the operator's list once due, until the lab or the app acknowledges (DONT-DO #48). Owner decision OD-3. | At most 2 lab texts per critical report. The patient depends on reading the text and on the lab phoning. |
| P5-14 | **Corrections, withdrawals, "not performed" on family orders:** same rules as 04B. The texts use the no-doctor wording that already exists (`has_doctor` false, m-N8). The app gets the webhooks and sees the patient view. Now proven end to end. | None. |
| P5-15 | **Family wording everywhere:** for an order with no doctor, every patient text and the patient page name the app ("ordered through <app>") instead of a doctor. They say "contact <lab> or a doctor" or "the app you ordered through" instead of "your clinic"/"your doctor". The fallback for an unsafe app name is "your health app". A property test runs every patient template for a family order and refuses "doctor has", "your doctor", "Dr." and "your clinic". | More fixed texts to register for DLT before real SMS. |
| P5-16 | **ABHA question from the app:** `GET|POST /api/v1/orders/{id}/abha` for the sending PHR app (`X-Actor-Id` required). It is recorded with channel `FAMILY_APP`, the key id and the declared actor (new columns; a CHECK makes each channel carry its own evidence). The rules are the same as the link's: per order, the latest answer wins across link and app, and nothing is pushed while ABDM is off (R-03). It is allowed for every consent basis; the order's consent basis is shown in `AbhaOut`. | For an adult relative, the account holder's "yes" is recorded on the patient's behalf. Plan 06's ABHA verification (an OTP to the ABHA's own mobile) is the real gate before anything is published. The lawyer confirms (OD-2). |
| P5-17 | **Money (record only, nothing built):** a family order is billed exactly like a doctor's order. `ORDER_COMPLETED` counts once, to the first completing lab (E-9). `API_ORDER_RECEIVED` comes from `orders.door = API`. The family app and the patient never pay the network (§9.1). No fee may depend on the sender's kind, in the spirit of §9.3 ("never a fee that depends on which doctor sent the order"). One test proves `completed_orders` counts a family order. | None now. Plan 07 reads it. |
| P5-18 | **Orders per phone:** `ORDERS_PER_PHONE_PER_DAY` = 10, across ALL senders (clinics, EHRs, family apps), over a rolling 24 hours on the database clock, counted under a transaction advisory lock on the phone digest. Above it: 429 `TOO_MANY_ORDERS_FOR_PHONE` at creation, with nothing created. It is absolute: no code, link or new order resets it (DONT-DO #43). | A household with more than 10 orders a day on one phone waits a day. |
| P5-19 | **NB-017 is built here** (family orders put more orders on one account holder's phone). `PATIENT_TEXTS_PER_PHONE_PER_DAY` = 10, rolling 24 hours. Every patient-facing order/result text to the phone counts; OTP texts keep their own caps. **ESSENTIAL** texts are always sent: order link, order sent, code, choose-again (declined, released, did not respond, unavailable), cancelled, expired, recollection, paused, results complete, corrected, withdrawn, not performed, critical, the summary itself. **ROUTINE** texts above the ceiling are **held**: reminder, stall, overdue, partial results, merged update, not-accepted-yet. A held text is not queued and **issues no new link**, so the earlier link keeps working. It is counted in `phone_text_holds`. The next morning (09:00 India time) the timer sends ONE summary per phone per day. The operator sees counts (CLI `phone-text-status`, digests only). The ranking comes before the cap (DONT-DO #52). Owner decision OD-4 (values). | A patient may learn of a reminder or a partial result from the summary the next morning instead of at once. |
| P5-20 | **Webhooks for the family app:** the same signed webhooks and allow-list. `clinic_id` and `doctor_id` are null. `may_receive` is true for clinic-less orders. Under R-01 a suspended app still receives events of its existing orders. `OrderCreatedDetail.choice_mode` / `door` become Literals derived from the enums (DONT-DO #56), and the detail gains `family: bool`. The account ref, relationship and consent never leave in a payload. | None. |
| P5-21 | **A paused family app (R-01):** no new orders; existing orders continue. Patients are told "This order can't be sent right now. Please contact the app you ordered through." instead of "your clinic". | None. |
| P5-22 | **What the lab sees on a family order:** `ordered_through` {app id, app name}, `no_doctor: true`, `patient_is_minor`. It never sees the relationship, the account ref or the consent. Before accepting, the lab sees the same snapshot rules as plan 04A (masked phone). | The lab cannot tell who the account holder is. It phones the order's phone. |
| P5-23 | **Timers:** the same values as clinic orders. The "note to the clinic" in a timer becomes the `attention` flag plus the app's webhook. | None. |

## Owner decisions (recommendation in brackets)
- **OD-1 Tests a family may order without a doctor.** No single Indian law found governs direct-to-consumer lab tests:
  - health is a state subject;
  - clinical-establishment rules differ by state;
  - big chains openly sell health-check packages.
  
  HIV testing needs informed consent and counselling under the HIV/AIDS (Prevention and Control) Act 2017. A
  healthcare lawyer must confirm the list. [Ship seed v3 as in P5-2 for the test ecosystem. No real family order before
  the lawyer agrees.]
- **OD-2 Consent wording** (design §14.7) for minors and for adult relatives (`ADULT_PATIENT_AGREED`, and the app
  answering the ABHA question for them). [The app attests and the network records the basis and the text version. The
  lawyer writes the wording, and the minimum the app must show its user.]
- **OD-3 Critical results with no doctor:** the patient is texted to contact a doctor today and to seek care if unwell;
  the lab is asked to phone the patient; no doctor is paged. [Yes. A clinician and the lawyer check the wording.]
- **OD-4 Per-phone ceilings (NB-017):** 10 orders and 10 routine-capped texts per phone per day, summary at 09:00 India
  time. [Yes.]
- **OD-5 Approving a PHR app other than the owner's:** an operator checklist item. Require its consent text,
  grievance contact and a data-processing agreement before approval. [Yes, before any third-party PHR app.]

## Global Constraints
- Everything from plans 01–04B holds:
  - UTC-aware times, and the database clock for timers;
  - the `network_app` role with no DELETE;
  - scope from the credential, never the body;
  - the error envelope;
  - literal routes before `/{id}`;
  - typed audit/outbox/webhook payloads with Literals DERIVED from enums;
  - no names, phones, values, tokens, account refs or consent details in logs, audit details, outbox or webhook
    payloads;
  - the lock order member → doctor → order, then rows that reference the order;
  - statuses only through `service.transition`, and lab sends only through `send_to_lab`;
  - each action checks its own from-states (`ACTION_FROM`);
  - deny-by-default dashboard writes;
  - `JSONB(none_as_null=True)` for nullable JSON;
  - new protected columns are covered by key rotation.
- Migrations continue after the plan-04B verification migration. **First run `.venv/bin/alembic heads`.** Expected
  numbers are `0041`–`0045`; renumber all of them if 04B took one. Each migration's downgrade either restores the previous shape or
  is refused by `refuse_destructive_downgrade()`.
- **Separation rule 2:** no code path checks a particular member id or name. Family behaviour keys on
  `app_kind == PHR` and `clinic_member_id IS NULL` only.
- The configuration names are new: `ORDERS_PER_PHONE_PER_DAY` (10), `PATIENT_TEXTS_PER_PHONE_PER_DAY` (10) and
  `PHONE_SUMMARY_HOUR_IST` (9). Everything else reuses existing settings.
- Test commands run from `backend/`: `.venv/bin/pytest <file> -q` and `.venv/bin/ruff check .`. The full suite runs on
  the shared test database. Coordinate with any other builder before running it.

## Review Focus
1. **A clinic-less order reaching someone else's record.** This covers a family order whose patient row belongs to a
   clinic or to another account of the same app, and an app reading another app's family orders. Expected: the database
   refuses the first (FK on `patient_scope`) even for a direct INSERT as the service role; the second gets 404. Tests:
   `test_family_order_cannot_point_at_a_clinic_or_other_account_record`, `test_apps_never_see_each_others_family_orders`
   (Task 2).
2. **The 18th birthday in India's date.** A patient born exactly 18 years ago, when the UTC date is still yesterday
   (after 18:30 UTC). Expected: the minor rule uses `Asia/Kolkata`. An adult-only test is allowed on the birthday and
   refused the day before. Test: `test_minor_is_decided_on_india_date_at_the_birthday_boundary` (Task 2).
3. **A family critical result that reaches nobody, silently.** A lab with an email contact and an app with no webhook.
   Expected: the patient is texted, the operator's list shows the order at once, and `escalated_at` stays NULL. Test:
   `test_no_doctor_critical_with_unreachable_lab_goes_to_the_operator_at_once` (Task 6).
4. **"Your doctor" / "your clinic" leaking into a family order** through a less-used path: timer reminder, stall,
   pause, resend by the app, expiry, release, the patient page notice. Expected: none of the forbidden phrases in any
   text or page of an order without a doctor. Test: `test_no_doctor_wording_on_every_patient_path` (Task 4), which
   drives each `MessageTemplate` used by `message_patient` and `notify_family`.
5. **A held routine text that still breaks the patient's link, or a summary sent twice or never.** Expected: a held text
   issues no link (the previous link still opens). Exactly one summary per phone per India day, sent after 09:00 IST,
   is safe under two concurrent sweeps (SKIP LOCKED). Nothing resets the count. Tests:
   `test_held_routine_text_keeps_the_previous_link`, `test_one_summary_per_phone_per_day_under_concurrent_sweeps`,
   `test_nothing_resets_the_phone_ceiling` (Task 7).

## Obligations from `plan-01-carry-forward.md` (plan 05)
| Obligation | Where |
|---|---|
| `sender_kind = APP` with clinic and doctor NULL: remove `FAMILY_ORDERS_NOT_YET` | Task 2 |
| Order phone per order (the account holder's) | Task 2 (unchanged column; P5-4) |
| Choice in the app = new evidence kind in `ALLOWED_CHOICES` AND the DB CHECK, one migration | Task 2 (0042) |
| `app_still_authorised_clause` lets clinic-less orders depend on the app alone | Task 2 (test) |
| `fk_orders_patient_owner` MATCH SIMPLE gap for clinic-less orders | Task 2 (P5-6, `patient_scope` FK) |
| No "Your doctor" in patient messages for family orders (`templates.doctor_name` fallback) | Task 4 |
| `critical.notify_family` wording ("contact a doctor today", R4B-15) + seek-care line | Task 6 |
| ABHA channel `FAMILY_APP` recorded for the app's user with its own consent wording | Task 5 |
| Result webhooks reach the family app like an EHR | Task 5 (test) |
| m-N8: withdrawal / not-performed texts by `order.doctor_id` — prove end to end | Task 5 |
| R4B-15: plain text to the patient, no escalation timer — now ruled (P5-13) | Task 6 |
| NB-017 per-phone ceiling (recommended in this plan) | Task 7 |

## File structure
```
backend/app/catalogue/{models,seed,schemas,service}.py, data/catalogue_v3.json, family.py (new)
backend/app/orders/{states,schemas,models,service,router,router_patient,lab,timers}.py, family.py (new)
backend/app/results/{models,critical,abha,router,router_lab,service,schemas}.py
backend/app/messaging/{models,templates,service}.py, ceiling.py (new)
backend/app/payloads.py, app/config.py, app/cli.py, app/security/rotation.py (new protected column)
backend/alembic/versions/0041_family_catalogue.py, 0042_family_orders.py, 0043_family_results.py,
                         0044_family_critical.py, 0045_phone_ceilings.py
backend/tests/{test_family_catalogue,test_family_orders,test_family_choice,test_family_wording,
               test_family_results,test_family_critical,test_phone_ceilings}.py, family_helpers.py
scripts/verify/family-check.sh
```

---

### Task 1: Which tests a family may order (catalogue `family_rule`, seed v3)

**Files:**
- Create: `backend/app/catalogue/family.py`, `backend/app/catalogue/data/catalogue_v3.json`,
  `backend/alembic/versions/0041_family_catalogue.py`, `backend/tests/test_family_catalogue.py`
- Modify: `backend/app/catalogue/models.py` (`FamilyRule`, column), `seed.py` (`SEED_FILE` → v3, reads and updates
  `family_rule` of SEED entries, panel check), `schemas.py` (catalogue entry output `family_rule`)

**Interfaces:**
- Produces:
  - `class FamilyRule(enum.StrEnum): ALLOWED, ADULTS_ONLY, NOT_ALLOWED`;
  - `CatalogueTest.family_rule: Mapped[FamilyRule]` (enum type `family_order_rule`, NOT NULL, server default
    `NOT_ALLOWED`);
  - `catalogue.family.check_family_tests(tests: list[CatalogueTest], *, minor: bool) -> None`. It raises
    `ApiError(422, "TEST_NEEDS_A_DOCTOR", …, "tests")` or `ApiError(422, "TEST_NOT_FOR_MINORS", …, "tests")`, and the
    message names the codes.

- [ ] **Step 1: Write the failing tests** in `tests/test_family_catalogue.py`:
  - `test_seed_v3_family_rules`: after `load_seed()`, these hold. `{c for c, r in rules if r == "NOT_ALLOWED"} ==
    {"HIV_SCREEN","HBSAG","HCV_AB","PT","INR","PT_INR","MALARIA_AG","DENGUE_NS1","DENGUE_IGM","WIDAL","URINE_CS",
    "STOOL_RE","AMYLASE","LIPASE","PERIPHERAL_SMEAR"}`. `ADULTS_ONLY == {"BHCG","URINE_PREG","PSA"}`. Every other of the
    72 codes is `ALLOWED`.
  - `test_a_panel_is_never_looser_than_its_components`: for every panel P and every component C,
    `rank(P) >= rank(C)` with NOT_ALLOWED > ADULTS_ONLY > ALLOWED. A seed file where `PT_INR` is ALLOWED raises
    `SeedError`.
  - `test_operator_entries_default_to_not_allowed`: inserting a catalogue row without the column gives `NOT_ALLOWED`
    (database default).
  - `test_seed_reload_updates_rule_of_seed_entries_only`: an OPERATOR-sourced entry keeps its rule when the seed is
    re-run.
  - `test_check_family_tests`: NOT_ALLOWED → 422 `TEST_NEEDS_A_DOCTOR`; ADULTS_ONLY with `minor=True` → 422
    `TEST_NOT_FOR_MINORS`; ADULTS_ONLY with `minor=False` passes.
  - `test_catalogue_output_shows_family_rule`: `GET /api/v1/catalogue/tests` items carry `family_rule`.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_family_catalogue.py -q`. Expected: FAIL (`family_rule` unknown).
- [ ] **Step 3: Implement.** Migration 0041: the enum type and the column. Back-fill seed entries from the v3 file
  (`UPDATE … WHERE source='SEED'`). The downgrade drops both. Seed v3 = v2 plus `family_rule` on every entry
  (`seed_version: 3`, with a `family_rule_source` note citing P5-2 and OD-1). `read_seed` refuses a missing rule and a
  panel looser than a component. `check_family_tests` lives in `catalogue/family.py`.
- [ ] **Step 4: Run** the same file, then `tests/test_catalogue.py tests/test_lab_list.py -q`. Expected: PASS (the
  catalogue pin test is updated to v3).
- [ ] **Step 5: Commit** — `git add backend/app/catalogue backend/alembic/versions/0041_family_catalogue.py
  backend/tests/test_family_catalogue.py && git commit -m "feat(plan-05): catalogue family_rule and seed v3"`

### Task 2: Placing a family order (shape, keying, consent, modes at creation)

**Files:**
- Create: `backend/app/orders/family.py`, `backend/alembic/versions/0042_family_orders.py`,
  `backend/tests/family_helpers.py`, `backend/tests/test_family_orders.py`
- Modify: `backend/app/orders/states.py` (`ChoiceEvidence.APP_RECORDED_PATIENT_CHOICE`, `ALLOWED_CHOICES`,
  `Relationship`, `ConsentBasis`), `orders/schemas.py` (`FamilyIn`, `ConsentIn`, `LabChoiceIn` modes,
  `OrderCreated.code_sent_to`), `orders/models.py` (family columns, `patient_scope`, new FK and index),
  `orders/service.py` (`_sender_context`, `require_sendable`, `_patient_for`, `create_order`, `send_to_lab` family
  re-check, `issue_code`), `orders/router_patient.py` (`decide_later` uses `service.issue_code`), `payloads.py`
  (`OrderCreatedDetail` derived Literals + `family`); update `tests/test_orders.py`,
  `tests/test_order_states.py` and `tests/test_critical_alerts.py` (family-shaped rows written directly must carry the
  new columns)

**Interfaces:**
- Consumes: `catalogue.family.check_family_tests` (Task 1).
- Produces:
  - Enums: `Relationship` (8 values, P5-4); `ConsentBasis(SELF, PARENT_OR_GUARDIAN_OF_MINOR, ADULT_PATIENT_AGREED,
    LAWFUL_GUARDIAN_OF_ADULT)`.
  - `class ConsentIn(_In): basis: ConsentBasis; recorded_at: datetime; text_version: str` (1–32 characters,
    `^[A-Za-z0-9._-]+$`).
  - `class FamilyIn(_In): account_ref: PatientRef; relationship: Relationship; consent: ConsentIn`.
  - `OrderCreate.family: FamilyIn | None = None`; `LabChoiceIn.mode` adds `"CHOSEN_IN_APP"` (needs `lab_id`) and
    `"DECIDE_LATER"` (no `lab_id`).
  - `orders.family.is_minor(birth_date: date | None, age_years: int | None, *, today_ist: date) -> bool`.
  - `async orders.family.india_today(db) -> date`: the database's `now() AT TIME ZONE 'Asia/Kolkata'`, cast to a date.
  - `orders.family.check_family_order(body: OrderCreate, *, minor: bool) -> None`: P5-3 and P5-4 checks.
  - `orders.family.app_display(app: Member) -> str`: `templates._safe(legal_name)`, or "your health app".
  - `service.issue_code(db, order: Order, actor: OrderActor) -> None`: the code logic moved out of
    `router_patient.decide_later` (event `CODE_ISSUED`, the `ORDER_CODE` text). It returns nothing; the code exists
    only in the text.
  - `Order` columns: `family_account_ref String(64)`, `family_relationship`, `patient_is_minor Boolean`,
    `consent_basis`, `consent_recorded_at timestamptz`, `consent_text_version String(32)` (all NULL for clinic orders),
    `patient_scope` (generated). `Patient` columns: `family_account_ref String(64) NULL`, `patient_scope` (generated).
  - `OrderCreated.code_sent_to: str | None` (the masked phone, DECIDE_LATER only).

- [ ] **Step 1: Write the failing tests** in `tests/test_family_orders.py`. The helpers `family_app(...)` (an approved
  PHR app + key) and `family_body(...)` go in `family_helpers.py`.
  - `test_family_order_chosen_in_app_is_sent_at_once`: 201 and `status == "SENT"`. The send row has
    `(choice_mode, chosen_by, evidence) == ("ASK_PATIENT", "PATIENT", "APP_RECORDED_PATIENT_CHOICE")`, and
    `evidence_actor == "acct-holder-7"` (the X-Actor-Id). No `ORDER_SENT` message reaches the phone.
  - `test_family_order_ask_patient_texts_a_link` and `test_family_order_decide_later_texts_a_code_only`. The answer has
    `code_sent_to` (masked) and no code-shaped field. One `ORDER_CODE` message. The order is `AWAITING_PATIENT_CHOICE`
    with `code_digest` set.
  - `test_family_order_refusals` (parametrised, each 422 with nothing stored):
    - `clinic_id` given → `NOT_FOR_FAMILY_ORDERS`; `doctor_id` → same; `clinical_note` → same; `urgency=URGENT` → same;
    - no `family` block → `FAMILY_REQUIRED`;
    - no `patient.ref` → `PATIENT_REF_REQUIRED`;
    - no X-Actor-Id → `ACTOR_REQUIRED`;
    - mode `DOCTOR_PRESELECTED` → `MODE_NOT_FOR_THIS_SENDER`;
    - `HIV_SCREEN` → `TEST_NEEDS_A_DOCTOR`;
    - minor + `URINE_PREG` → `TEST_NOT_FOR_MINORS`;
    - minor + basis `SELF` → `MINOR_NEEDS_GUARDIAN`;
    - adult + `PARENT_OR_GUARDIAN_OF_MINOR` → `CONSENT_BASIS_MISMATCH`;
    - `relationship=CHILD` + basis `SELF` → `CONSENT_BASIS_MISMATCH`;
    - `consent.recorded_at` an hour in the future → `CONSENT_TIME_INVALID`;
    - `account_ref` shaped like a mobile number → `PATIENT_REF_LOOKS_LIKE_IDENTIFIER`.

    Count `orders`, `patients` and `outgoing_messages` before and after: equal.
  - `test_clinic_and_ehr_cannot_use_family_modes`: `CHOSEN_IN_APP` from a clinic key → 422
    `MODE_NOT_FOR_THIS_SENDER`. An EHR app with no clinic → 403 (existing `CLINIC_REQUIRED` path).
  - `test_minor_is_decided_on_india_date_at_the_birthday_boundary`: birth dates are computed from `india_today(db)`
    (the database clock in India's time zone, never the host's UTC date). Born `india_today − 18 years` → adult
    (URINE_PREG allowed). Born one day later → minor (refused).
  - `test_family_patient_keyed_by_app_account_and_ref`: the same (account, ref) twice → one `patients` row; the same
    ref under another account → a second row. Each order keeps its own snapshot (rename on order 2; order 1 still shows
    the old name).
  - `test_family_order_cannot_point_at_a_clinic_or_other_account_record`: as `network_app`, an INSERT into `orders` of
    a clinic-less order whose `patient_id` is a clinic's record → `IntegrityError` (FK
    `fk_orders_patient_owner`). The same for another account's record of the same app.
  - `test_family_shape_check`: a clinic-less APP order without consent fields → `IntegrityError`
    (`ck_orders_family_shape`). A clinic order WITH `family_account_ref` → `IntegrityError`.
  - `test_apps_never_see_each_others_family_orders`: app B's key, GET `/orders/{id}` of app A's order → 404, and it is
    not in B's list.
  - `test_family_orders_depend_on_the_app_alone`: there is no authorisation row and reads work. After the app is
    suspended: new order → 403, read → 200 (R-01).
  - `test_idempotent_family_order_replays`: same key, same body → same id. Same key, different body → 422
    (existing rule).
  - `test_order_created_audit_is_typed_and_identifier_free`: the detail is exactly `{order_id, choice_mode, test_count,
    urgency, door, family: true}`. A test feeds every `ChoiceMode` and `Door` value through the validator
    (DONT-DO #56).
  - `test_family_rule_rechecked_at_send`: an order created ASK_PATIENT; the seed rule of one of its tests is flipped to
    NOT_ALLOWED in the database; the patient chooses a lab → 409 `TEST_NEEDS_A_DOCTOR`.
  - `test_no_code_names_a_particular_member`: a static scan of `app/` finds no literal member UUID and no comparison of
    `legal_name` to a constant (separation rule 2).
- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_family_orders.py -q`. Expected: FAIL (403
  `FAMILY_ORDERS_NOT_YET`).
- [ ] **Step 3: Migration 0042.**
  - Enum types `order_family_relationship` and `order_consent_basis`; enum value `APP_RECORDED_PATIENT_CHOICE` on
    `order_choice_evidence`.
  - The columns above. `patient_scope text GENERATED ALWAYS AS (COALESCE(clinic_member_id::text, 'acct:' ||
    family_account_ref)) STORED NOT NULL` on both tables.
  - `ck_patients_scope_source`: `(clinic_member_id IS NULL) <> (family_account_ref IS NULL)`.
  - `ck_orders_family_shape`: `(sender_kind = 'APP' AND clinic_member_id IS NULL) = (family_account_ref IS NOT NULL)`,
    and the family columns all set or all NULL. A minor implies basis `PARENT_OR_GUARDIAN_OF_MINOR`; basis `SELF`
    implies relationship `SELF`.
  - The patients' unique (`id`, `owner_member_id`, `patient_scope`) replaces `uq_patients_id_owner_clinic`. Re-create
    `fk_orders_patient_owner` on (`patient_id`, `sender_member_id`, `patient_scope`). Re-create
    `uq_patients_owner_clinic_ref` as (`owner_member_id`, `patient_scope`, `sender_ref`) WHERE `sender_ref IS NOT
    NULL`.
  - Re-create `ck_order_sends_choice` from `choice_check_sql()`.
  - **Before** altering: if any clinic-less `patients` or `orders` row exists, raise with "reset the dev volume" (only
    tests ever wrote such rows directly). Downgrade: refused (`refuse_destructive_downgrade`).
- [ ] **Step 4: Service.**
  - `_sender_context` PHR branch: the family checks, then returns `_Sender(None, None)`.
  - Delete both `FAMILY_ORDERS_NOT_YET` raises.
  - `_patient_for(db, owner_id, clinic_id, data, account_ref=None)`: looks up by `patient_scope`.
  - `create_order`, in this order:
    1. `check_family_tests` after `resolve_codes`;
    2. the minor rule from `india_today`;
    3. `CHOSEN_IN_APP` → `send_to_lab` with `Choice(ASK_PATIENT, PATIENT, APP_RECORDED_PATIENT_CHOICE, caller.actor_type,
       actor_handle(caller))`;
    4. `DECIDE_LATER` → `issue_code`;
    5. `ASK_PATIENT` → `ORDER_LINK`.
  - `send_to_lab` re-runs `check_family_tests` for clinic-less orders. `send_to_lab`'s "tell the patient" branch skips
    `APP_RECORDED_PATIENT_CHOICE`.
- [ ] **Step 5: Run** `.venv/bin/pytest tests/test_family_orders.py tests/test_orders.py tests/test_order_states.py
  tests/test_patient_links.py tests/test_payloads.py -q`. Expected: PASS.
- [ ] **Step 6: Commit** — `git commit -m "feat(plan-05): family orders — shape, keying, consent, lab choice at
  creation"` (the files above).

### Task 3: After creation — choosing again, cancel, the patient link, pause, timers, the lab's view, neutrality

**Files:**
- Create: `backend/tests/test_family_choice.py`
- Modify: `backend/app/orders/router.py` (`POST /orders/{order_id}/lab-choice`), `orders/schemas.py`
  (`LabChoiceLaterIn{lab_id: uuid}`), `orders/service.py` (`choose_lab_for_family`), `orders/lab.py` (`lab_view`
  family fields), `orders/service.py` `order_out` (`family` block for the sender: relationship, minor, consent basis
  and version; `critical_alert` None for PHR), `tests/test_neutrality.py`

**Interfaces:**
- Consumes: `service.send_to_lab`, `service.lock_parties`, `service.lock_order`, `ChoiceEvidence.APP_RECORDED_PATIENT_
  CHOICE` (Task 2), `family.app_display`.
- Produces:
  - `service.choose_lab_for_family(db, caller, order_id: uuid.UUID, lab_id: uuid.UUID) -> Order`: PHR sender only,
    else 403 `FAMILY_APPS_ONLY`; X-Actor-Id required; state in `PATIENT_MAY_CHOOSE`.
  - The lab view gains `ordered_through: {id, name} | None`, `no_doctor: bool`, `patient_is_minor: bool | None`.
  - `OrderOut.family: FamilyOut | None`.

- [ ] **Step 1: Write the failing tests:**
  - `test_app_chooses_again_after_a_decline`: lab A declines → AWAITING_PATIENT_CHOICE. The app calls `POST
    /lab-choice {lab_B}` → SENT to B with app evidence (send seq 2). Lab A no longer sees the order.
  - `test_app_moves_a_sent_order_before_acceptance` → the old lab loses the order (`leave_lab` path). After lab B
    accepts, `/lab-choice` → 409 `ORDER_STATE_CONFLICT`.
  - `test_lab_choice_refusals`: no X-Actor-Id → 422 `ACTOR_REQUIRED`; a clinic order → 403 `FAMILY_APPS_ONLY`; another
    app → 404; a lab that cannot receive → 409 `LAB_CANNOT_RECEIVE`; a live code cleared by a choice
    (`code_digest IS NULL`).
  - `test_patient_link_still_works_on_a_family_order`: ASK_PATIENT link → OTP → choose → SENT with `PATIENT_LINK_OTP`.
  - `test_app_and_patient_cancel_family_orders`: the app's `/cancel` → CANCELLED (the patient is texted in family
    wording, checked in Task 4). The patient cancel via link works.
  - `test_lab_sees_ordered_through_and_no_doctor`: `ordered_through.name` is the app's name, `no_doctor` is true,
    `patient_is_minor` matches. The keys `family_account_ref`, `relationship` and `consent` are absent from the JSON.
  - `test_family_timers_flag_and_webhook_without_a_clinic`: rows moved into the past. The reminder sets `attention`,
    texts the phone and queues the app's `order.reminder_sent`. Expiry → EXPIRED. Nothing is addressed to a clinic.
  - `test_order_out_hides_the_alert_timeline_from_family_apps`: `critical_alert` is null for the PHR caller.
  - `tests/test_neutrality.py::test_neutrality_property_related_rows`: gains "many FAMILY orders at some labs" (from a
    PHR app). `test_family_app_list_equals_clinic_list`: the same pincode and tests → the same lab ids in the same
    order for a PHR key and a clinic key, with no `doctor_shortlisted` marks for the PHR key.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_family_choice.py tests/test_neutrality.py -q`. Expected: FAIL (404
  route, missing fields).
- [ ] **Step 3: Implement** the route (literal `lab-choice` under `/orders/{order_id}/`; Idempotency-Key optional, as
  for cancel), the service function (locks: `lock_parties(db, order, lab_id)` — sender, lab, doctor — then
  `lock_order`, then `send_to_lab`), and the view fields.
- [ ] **Step 4: Run** the same files plus `tests/test_lab_orders.py tests/test_order_timers.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(plan-05): family app re-chooses lab; lab view; timers; neutrality"`

### Task 4: Family wording in every patient text and page

**Files:**
- Create: `backend/tests/test_family_wording.py`
- Modify: `backend/app/messaging/templates.py`, `orders/service.py` (`message_patient`, `PAUSED_NOTICE` →
  `paused_notice(order, app_name)`), `orders/router_patient.py` (`_view`: `ordered_through`, notice, the
  too-old-for-code message), `orders/schemas.py` (`PatientOrderOut.ordered_through: str | None`)

**Interfaces:**
- Produces:
  - `templates.Orderer` (frozen dataclass: `doctor: str | None`, `app: str | None`), with `templates.ordered_by(o) ->
    str` ("Dr. X" / "<app>") and `templates.ask_about(o) -> str` ("your clinic" / "the app you ordered through").
  - Every template that names the orderer or the clinic takes an `Orderer`: `order_link_choose`, `order_sent`,
    `order_cancelled` ("was cancelled through <app>"), `order_expired` ("Ask <ask_about> if you still need the tests"),
    `order_paused`, `order_paused_not_accepted`, `order_paused_lab_cannot`, `order_stalled`, `result_overdue`.
  - `service.orderer_for(db, order) -> templates.Orderer`.
  - `service.paused_notice(orderer) -> str`.
  - Family texts, copy fixed:
    - `order_link_choose` for an app: "Your lab order through <app> is ready. Open this link to choose a lab near you:
      <url>";
    - `order_sent` for an app: "Your lab order through <app> was sent to <lab>. To see or cancel it: <url>".

- [ ] **Step 1: Write the failing test** `test_no_doctor_wording_on_every_patient_path`. For one family order, drive
  each path:
  - creation (ASK_PATIENT, DECIDE_LATER);
  - reminder, expiry, not-accepted, did-not-respond;
  - decline, release, recollection, stall, cancel;
  - pause (app suspended), resend by the app;
  - results partial and complete, correction, withdrawal, not performed, overdue, merged update.

  Collect every message to the phone plus `GET /patient/order` (`notice`, `ordered_through`) and the decide-later
  refusal text. Assert that none contains `"doctor has"`, `"your doctor"`, `"Your doctor"`, `"Dr."` or `"your
  clinic"`, and that every ordering text names the app. Also `test_every_patient_template_is_covered`: the set of
  `MessageTemplate` values sent by `message_patient`/`notify_family` equals the set this test drove (it fails when a
  new template is added without a family check). And `test_unsafe_app_name_falls_back`: an app named
  `"Call 98765 43210"` → "your health app".
- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_family_wording.py -q`. Expected: FAIL ("Your doctor has ordered…").
- [ ] **Step 3: Implement** the `Orderer` and thread it through `message_patient`. Clinic orders keep today's exact
  texts: the existing template tests must stay green unchanged.
- [ ] **Step 4: Run** `.venv/bin/pytest tests/test_family_wording.py tests/test_patient_links.py tests/test_orders.py
  tests/test_order_timers.py tests/test_results_views.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(plan-05): no-doctor wording on every patient text and page"`

### Task 5: Results for family orders — the app's patient view, downloads, ABHA answer, corrections, billing hook

**Files:**
- Create: `backend/alembic/versions/0043_family_results.py`, `backend/tests/test_family_results.py`
- Modify: `backend/app/results/router.py` (`GET /orders/{order_id}/patient-results`, `GET|POST
  /orders/{order_id}/abha`, 403 on `/results` for PHR), `results/service.py` (`_critical_notice` family text;
  `report_of(..., current_only=True)` for PHR download links), `results/abha.py` (`record_by_app`), `results/models.py`
  (`AbhaAgreement.api_key_id`, `declared_actor`), `results/schemas.py` (`AbhaOut.consent_basis: str | None`),
  `payloads.py` (`AbhaAgreementDetail.channel` derived Literal)

**Interfaces:**
- Consumes: `results.service.patient_results_out(db, order)`, `results.abha.view`, `abha.why_not`, `abha._queue`
  (04B); `service.visible_order` (APP clause).
- Produces:
  - `abha.record_by_app(db, caller, order: Order, agree: bool) -> AbhaOut`: channel `FAMILY_APP`, `api_key_id =
    caller.key_id`, `declared_actor = caller.actor_user_id`; the lock order, `why_not` and queueing are as `record`.
  - Migration 0043: the columns plus `ck_abha_agreements_evidence`: `(channel = 'PATIENT_LINK') = (patient_link_id IS
    NOT NULL AND patient_session_id IS NOT NULL)` AND `(channel = 'FAMILY_APP') = (api_key_id IS NOT NULL AND
    declared_actor IS NOT NULL)`. Rows written before the migration are all `PATIENT_LINK` (checked in the migration).
    The append-only trigger is unchanged.

- [ ] **Step 1: Write the failing tests:**
  - `test_family_app_gets_the_patient_view`: after a partial report with a lab `comment` and a value comment, `GET
    /orders/{id}/patient-results` has no `comment`/`note` anywhere and shows current reports only. After a correction,
    `correction.text` is the fixed sentence and the superseded report is absent.
  - `test_family_app_cannot_read_the_clinic_view`: `GET /orders/{id}/results` → 403 `FAMILY_APP_PATIENT_VIEW`.
  - `test_family_app_downloads_current_reports_only`: the current report → link → PDF with the same SHA-256; the
    superseded report → 404.
  - `test_family_app_mark_reviewed_needs_actor`: without X-Actor-Id → 422 `ACTOR_REQUIRED`; with it → 200 and the
    `REPORT_CORRECTED` flag clears.
  - `test_family_app_records_abha_answer`: an order with an ABHA number at a lab with an HFR id. The app POST
    `{agree: true}` → stored row `channel FAMILY_APP`, `api_key_id`, `declared_actor`; one
    `abha.publish_requested` per current report, a no-op while ABDM is off. The patient link answer `DECLINED` after it
    → `latest().decision == DECLINED` (seq). An app answer without X-Actor-Id → 422. Another app → 404. A lab without
    HFR → 409 `ABHA_NOT_POSSIBLE`.
  - `test_abha_evidence_check`: as `network_app`, a `FAMILY_APP` row without `api_key_id` → `IntegrityError`.
  - `test_family_withdrawal_and_not_performed_texts_say_lab_or_doctor` (m-N8 end to end): the withdrawal text contains
    "contact <lab> or a doctor"; the app receives `order.report_withdrawn`; the patient view no longer shows the
    report.
  - `test_family_app_receives_result_webhooks`: `order.report_added`, `order.report_corrected` and
    `order.status_changed` (COMPLETED), all signed, with `clinic_id` and `doctor_id` null and no name/value keys.
  - `test_completed_family_order_is_billable_once`: `results.service.completed_orders(lab_id)` includes the family
    order exactly once after a correction (P5-17).
- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_family_results.py -q`. Expected: FAIL (404 `/patient-results`).
- [ ] **Step 3: Implement** the routes (literal `patient-results` and `abha` under `/orders/{order_id}/`, after
  `results`), the migration, `record_by_app`, and the PHR branch on the download link and `/results`.
- [ ] **Step 4: Run** `.venv/bin/pytest tests/test_family_results.py tests/test_results_views.py
  tests/test_patient_results.py tests/test_plan04b_round3.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(plan-05): family results — patient view for the app, ABHA answer,
  billing hook"`

### Task 6: Critical results with no doctor

**Files:**
- Create: `backend/alembic/versions/0044_family_critical.py`, `backend/tests/test_family_critical.py`
- Modify:
  - `backend/app/results/models.py`: `CriticalAlertKind`, `CriticalAlert.kind`, `ContactKind.PATIENT`,
    `ContactKind.LAB_REMINDER`.
  - `results/critical.py`: `raise_alert`, `notify_family`, `escalate` → `_escalate_no_doctor`, `acknowledge` (PHR
    branch), `lab_patient_contacted`.
  - `results/router_lab.py`: `POST /lab/orders/{order_id}/critical-alerts/patient-contacted`.
  - `messaging/models.py` + `templates.py`: `CRITICAL_NO_DOCTOR_LAB`, `CRITICAL_NO_DOCTOR_LAB_REMINDER`;
    `critical_patient` gains the seek-care line.
  - `orders/lab.py`: the alert box `no_doctor`.
  - `payloads.py`: `CriticalAcknowledgedDetail.role` derived.

**Interfaces:**
- Consumes: `results.critical` 04B machinery (`_due_conditions`, `_contacted`, `_text`, `needing_operator`).
- Produces:
  - `class CriticalAlertKind(StrEnum): DOCTOR_ORDER, NO_DOCTOR`.
  - Column `critical_alerts.kind` (NOT NULL, back-filled `DOCTOR_ORDER`); CHECK `(kind = 'NO_DOCTOR') = (doctor_id IS
    NULL)`; `ck_critical_alerts_role` adds `'LAB'`, `'APP_USER'`.
  - The legal-transition trigger on the acknowledgement columns (DONT-DO #53) accepts the new roles unchanged in shape
    (set once from NULL).
  - `critical.lab_patient_contacted(db, caller, order_id) -> tuple[int, datetime | None]`: only the lab the order is
    at, X-Actor-Id for keys, role `LAB`.
  - `templates.critical_no_doctor_lab(app: str) -> str`: "URGENT: a critical result you reported is on an order with
    no doctor (ordered through <app>). The patient was texted to contact a doctor today. Please phone the patient now;
    your dashboard shows the number."
  - `templates.critical_no_doctor_lab_reminder(app)`.
  - `templates.critical_patient(lab, lab_phone)` now ends with " If you feel unwell, seek care now."

- [ ] **Step 1: Write the failing tests:**
  - `test_no_doctor_critical_tells_patient_app_and_lab_at_once`:
    - one `CRITICAL_RESULT_PATIENT` to the order's phone, ending "If you feel unwell, seek care now.";
    - one `CRITICAL_NO_DOCTOR_LAB` to the lab's phone, carrying no patient name, test or value;
    - the app gets `order.critical_result`;
    - an alert row with `kind NO_DOCTOR`, `doctor_id` NULL;
    - attention `CRITICAL_RESULT`;
    - no message to any clinic admin.
  - `test_lab_records_patient_contacted`: lab A → 200, `acknowledged_role == "LAB"`, attention recomputed. Lab B → 404.
    A lab key without X-Actor-Id → 422. A second call → 409 `ALREADY_ACKNOWLEDGED`.
  - `test_app_acknowledges_naming_the_person`: the PHR app with X-Actor-Id → `acknowledged_role == "APP_USER"`; without
    it → 422.
  - `test_no_doctor_alert_reminds_the_lab_once_then_operator`: the alert is moved past due. Sweep → one
    `CRITICAL_NO_DOCTOR_LAB_REMINDER`, the order in `needing_operator()` unreached. Sweep again (an hour moved) → no
    second text. `escalated_at` stays NULL. After `patient-contacted` the operator list is empty.
  - `test_no_doctor_critical_with_unreachable_lab_goes_to_the_operator_at_once`: a lab with an email contact and an app
    without a webhook → `unreached_at` set at raise, `escalated_at` NULL, on the operator list.
  - `test_no_doctor_alert_never_pages_clinic_admins`: the existing admin path is never called (a spy on
    `admin_phones`).
  - `test_withdrawn_report_closes_the_no_doctor_alert`: `closed_reason == "WITHDRAWN"`; no reminder afterwards.
  - `test_patient_notice_for_family_critical`: `critical_notice` == "One result needs a doctor's attention soon. Please
    contact a doctor today. You can call <lab> on <phone>. If you feel unwell, seek care now." It never contains "your
    doctor".
  - `test_critical_text_is_never_held_by_the_ceiling` (runs once Task 7 exists; written here as `xfail(strict=True)`,
    switched on in Task 7).
  - Update the 04B test `test_a_family_order_gets_the_plain_message_with_the_labs_phone` to the new shape.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_family_critical.py tests/test_critical_alerts.py -q`. Expected:
  FAIL.
- [ ] **Step 3: Implement.**
  - Migration 0044.
  - `raise_alert` with `doctor_id is None`: `notify_family`, `CriticalAlert(kind=NO_DOCTOR, escalate_due_at = now +
    window, webhook_notified=hears)`, the lab text (`ContactKind.LAB`) or `unreached_at = now()` when the lab has no
    phone; an attention flag.
  - `escalate` dispatches NO_DOCTOR alerts to `_escalate_no_doctor`: one `LAB_REMINDER` per alert, ever. `unreached_at`
    is stamped and a `CRITICAL_UNREACHED` event recorded. `escalated_at` is NEVER set for a NO_DOCTOR alert (no
    clinician was reached), so the alert stays on the operator's list until the lab or the app acknowledges. The hourly
    retry of `_due_conditions` finds the `LAB_REMINDER` contact already recorded and texts nobody again.
- [ ] **Step 4: Run** `.venv/bin/pytest tests/test_family_critical.py tests/test_critical_alerts.py
  tests/test_plan04b_round2.py tests/test_results_cli.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(plan-05): critical results with no doctor — patient, app, lab,
  operator"`

### Task 7: Per-phone ceilings (NB-017)

**Files:**
- Create: `backend/app/messaging/ceiling.py`, `backend/alembic/versions/0045_phone_ceilings.py` (renumber to the next
  free), `backend/tests/test_phone_ceilings.py`
- Modify: `backend/app/config.py` (three settings), `messaging/models.py` (`PhoneTextHold`, template
  `PHONE_DAILY_SUMMARY`), `messaging/templates.py` (`phone_daily_summary()`), `orders/service.py` (`create_order`
  ceiling; `message_patient` asks the ceiling BEFORE `issue_link`), `results/critical.py` (`notify_family` counted,
  never held), `orders/timers.py` (`_phone_summaries` in `sweep`), `app/cli.py` (`phone-text-status`),
  `app/security/rotation.py` (`phone_text_holds.phone_encrypted`/digest covered)

**Interfaces:**
- Produces:
  - `class TextClass(StrEnum): ESSENTIAL, ROUTINE`.
  - `ceiling.text_class(template: MessageTemplate, *, complete: bool = True, why: str | None = None) -> TextClass`:
    ROUTINE = `ORDER_REMINDER`, `ORDER_STALLED`, `RESULT_OVERDUE`, `RESULT_UPDATED`, `RESULT_READY` with `complete`
    False, `ORDER_CHOOSE_AGAIN` with `why == "not_accepted"`; every other patient template is ESSENTIAL.
  - `ceiling.PATIENT_TEMPLATES: frozenset[MessageTemplate]`: every patient-facing order/result template (not OTP, not
    doctor/admin/lab/member templates).
  - `ceiling.texts_today(db, phone: str) -> int`: counts `outgoing_messages` with `template IN PATIENT_TEMPLATES` and
    `destination_digest IN contacts digests (current + previous key)` over the last 24 hours on the database clock.
  - `ceiling.allow_routine(db, phone: str) -> bool`: on False, it upserts `phone_text_holds(phone_digest, held_on
    (India date), held_count += 1, phone_encrypted, phone_mask, hmac_key_fp, enc_key_fp)`.
  - `ceiling.check_order_ceiling(db, phone: str) -> None`: `pg_advisory_xact_lock(hashtextextended(digest, 0))`, then
    counts `orders` by `phone_digest IN digests` in the last 24 hours; at or above `ORDERS_PER_PHONE_PER_DAY` → 429
    `TOO_MANY_ORDERS_FOR_PHONE`.
  - `ceiling.send_morning_summaries(session) -> int`: only when the India hour is ≥ `PHONE_SUMMARY_HOUR_IST`; rows
    with `held_on < india_today` and `summary_sent_at IS NULL`, `FOR UPDATE SKIP LOCKED`; one `PHONE_DAILY_SUMMARY`
    each (ESSENTIAL, never held), then `summary_sent_at` stamped.
  - The `phone_daily_summary()` copy: "You had more updates about your lab orders yesterday than we text in one day.
    Open the latest link we sent you, or ask your clinic or the app you ordered through."
  - `PhoneTextHold` primary key (`phone_digest`, `held_on`); no DELETE grant.

- [ ] **Step 1: Write the failing tests:**
  - `test_orders_per_phone_ceiling_across_senders`: with `ORDERS_PER_PHONE_PER_DAY=3`, two clinic orders + one family
    order to one phone, then a 4th from either sender → 429 `TOO_MANY_ORDERS_FOR_PHONE`. Nothing stored. Another phone
    is unaffected.
  - `test_order_ceiling_holds_under_concurrency`: 5 parallel creations at limit 3 → exactly 3 created.
  - `test_routine_texts_held_above_ceiling_essential_never`: with `PATIENT_TEXTS_PER_PHONE_PER_DAY=2` and the phone at
    2, a reminder is held (no message, hold count 1); a withdrawal, a correction, a completion and a critical text are
    each sent (and counted).
  - `test_held_routine_text_keeps_the_previous_link`: the order's latest link still opens (peek 200) after a held
    partial-result text; no new `patient_links` row.
  - `test_one_summary_per_phone_per_day_under_concurrent_sweeps`: holds on yesterday's India date; two `sweep()` calls
    run concurrently → exactly one `PHONE_DAILY_SUMMARY`, `summary_sent_at` set. Today's holds before 09:00 India time
    → none sent.
  - `test_nothing_resets_the_phone_ceiling`: a new order, a resend, a fresh code and a new link do not lower
    `texts_today`.
  - `test_every_patient_template_is_classified`: `PATIENT_TEMPLATES` ⊇ every template `message_patient` or
    `notify_family` can send, and `OTP` ∉ it.
  - `test_phone_text_hold_columns_are_covered_by_rotation` (extends `test_every_encrypted_column_is_covered`).
  - `test_phone_text_status_cli_shows_digests_only`.
  - In Task 6: the `xfail` on `test_critical_text_is_never_held_by_the_ceiling` is removed.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_phone_ceilings.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** the migration (table, enum value `PHONE_DAILY_SUMMARY`, grants: INSERT/SELECT/UPDATE of
  `held_count`, `summary_sent_at` only) and the module. Then wire it in: `create_order` calls
  `check_order_ceiling` after the locks and before the patient is written. `message_patient` computes the class first
  and, for ROUTINE, returns before any `issue_link` when `allow_routine` is False. The timer adds
  `send_morning_summaries` to `sweep()`.
- [ ] **Step 4: Run** `.venv/bin/pytest tests/test_phone_ceilings.py tests/test_family_critical.py tests/test_orders.py
  tests/test_order_timers.py tests/test_patient_results.py tests/test_rotation.py -q`, then `.venv/bin/ruff check .`.
  Expected: PASS, ruff clean.
- [ ] **Step 5: Commit** — `git commit -m "feat(plan-05): per-phone ceilings for orders and routine texts (NB-017)"`

### Task 8: Live check and documents

**Files:**
- Create: `scripts/verify/family-check.sh`,
  `docs/superpowers/specs/2026-11-27-amendments-family-orders.md` (PROPOSED: P5-1..P5-23 in owner language, costs,
  OD-1..OD-5)
- Modify: `backend/README.md` (family orders, the PHR door, the new settings, `FAMILY_ORDERS_NOT_YET` removed),
  `backend/.env.example` (new settings), `CLAUDE.md` CURRENT STATE, `release-1-progress.md` row 05,
  `plan-01-carry-forward.md` (plan-05 items marked met; new items for web, 06, 07, hosting), `KNOWN-BUGS.md` (close
  NB-017; leftovers entry for this check), `DONT-DO.md` (real bugs only)

- [ ] **Step 1: Write `family-check.sh`.** It follows `results-check.sh`'s conventions: OPERATOR_KEY, API_LOG and
  WORKER_LOG are required; secrets are never printed; every step prints the command, the status and the stored values.
  Run the API with `CRITICAL_ESCALATE_AFTER_MINUTES=0.5` and `ORDERS_PER_PHONE_PER_DAY=4`, and the worker with
  `TIMER_SWEEP_SECONDS=5`. Steps:
  1. Health; the operator key works.
  2. Lab A (dashboard, HFR id, phone contact) and lab B join, are approved and priced (CBC, HBA1C, LIPID, TSH,
     URINE_PREG, HIV_SCREEN).
  3. A PHR app ("Family Check App – TEST ONLY") joins by invite, is approved, claims its key, and sets a webhook (local
     receiver) and a secret.
  4. `GET /catalogue/tests` shows `family_rule`. The app's lab list for 560034 [CBC, HBA1C] has no doctor marks.
  5. Refusals: HIV_SCREEN → 422 `TEST_NEEDS_A_DOCTOR`; URINE_PREG for an 8-year-old → 422 `TEST_NOT_FOR_MINORS`;
     `clinic_id` → 422; no X-Actor-Id → 422; no Idempotency-Key → 422; URGENT → 422. Row counts are unchanged.
  6. Order 1 (adult SELF, `CHOSEN_IN_APP` lab A) → 201 SENT. The send row has evidence `APP_RECORDED_PATIENT_CHOICE`
     and `choice_mode` ASK_PATIENT. No ORDER_SENT text. A replay with the same Idempotency-Key → same id.
  7. Order 2 (child 8, `PARENT_OR_GUARDIAN_OF_MINOR`, ASK_PATIENT) → the link text names the app and has no "doctor".
     The OTP comes from the capture; the patient chooses lab B → SENT. Stored: minor true, relationship CHILD, basis,
     text version.
  8. Order 3 (parent, `ADULT_PATIENT_AGREED`, DECIDE_LATER) → the answer has `code_sent_to` and no code. Lab A redeems
     code + OTP → SENT (`PATIENT_CODE_AT_LAB`).
  9. Read back: the same (account, ref) on a second order → the same `patients` row. The same ref under another account
     → a new row. A direct INSERT of a clinic-less order pointing at another account's record → refused by the FK.
  10. Lab B declines order 2 → the family "choose another lab" text. The app re-chooses lab A via `/lab-choice` → SENT
      (send seq 2).
  11. Lab A accepts order 1, collects the sample and uploads a partial report (PDF + values + comment) →
      REPORT_READY. The patient RESULT text. The app's `order.report_added`. The app's `/patient-results` has no
      comment. The app's `/results` → 403.
  12. A final report with a value the lab flags critical → COMPLETED. The patient is texted (lab phone + "seek care
      now"). The lab is texted "phone the patient". The app gets `order.critical_result`. No admin text. The lab view
      shows `no_doctor` and "not yet acknowledged".
  13. Nobody acknowledges. After the shortened window (asserted: waited ≥ 30 s) the lab is reminded ONCE and the
      operator's `GET /admin/critical-alerts` lists the order. The lab records `patient-contacted` → the alert is
      closed and the list is empty for it.
  14. Lab A corrects the final report → the correction text has no "doctor"; the app's `order.report_corrected`. A
      partial report on order 2 is withdrawn → "contact <lab> or a doctor".
  15. The app answers ABHA "yes" on order 1 (ABHA number given) → a `FAMILY_APP` row with key + actor; publish no-op.
      Then the patient's link answers "no" → latest = DECLINED.
  16. The app's download link for the current report → same SHA-256. The superseded report → 404.
  17. `completed_orders(lab A)` (SQL read as owner) counts order 1 once.
  18. Orders per phone: the 5th order to the shared phone within the day → 429 `TOO_MANY_ORDERS_FOR_PHONE`; nothing
      created.
  19. The operator suspends the app → a new order → 403. Order 3 is still readable. Its webhook is still delivered. The
      patient page notice says "contact the app you ordered through".
  20. Every webhook signature is verified. Payloads have `clinic_id`/`doctor_id` null. No name, phone, value, OTP,
      token, account ref or consent field in the API/worker logs, audit details, outbox payloads, order events,
      webhook payloads or idempotency answers.
  21. Stop the API and worker; revoke the check's keys.
- [ ] **Step 2: Run** `family-check.sh`, then `results-check.sh`, `orders-check.sh`, `catalogue-check.sh`,
  `members-join-check.sh`, `foundation-check.sh` against a fresh API + worker + MinIO. Expected: every step PASS. Then
  run the full suite twice (`.venv/bin/pytest -q`) and `.venv/bin/ruff check .`. Expected: all pass both times, ruff
  clean. Record the counts.
- [ ] **Step 3: Write the documents** listed above, with "Tested / NOT tested" exactly. NOT tested: a real SMS
  provider; the real family app; the morning summary in the live worker (suite only); the lawyer's list (OD-1); ABHA
  verification (plan 06).
- [ ] **Step 4: Commit** — `git commit -m "docs(plan-05): family-check live check, amendments note (PROPOSED),
  carry-forward, progress"`

---

## Changes needed elsewhere (not made by the plan author; listed for the coordinator)
- `docs/superpowers/plans/release-1-progress.md`: row 05 status when plan 05 is built and reviewed. The "NB-017 owner
  decision before real labs" text in row 04 is answered by P5-19 / OD-4 once confirmed.
- `CLAUDE.md` CURRENT STATE: a plan-05 entry when it is done.
- `docs/superpowers/plans/plan-01-carry-forward.md`:
  - mark the plan-05 items met;
  - **web plan**: the patient page shows `ordered_through` and the family notice wording; the lab dashboard shows "No
    doctor on this order — phone the patient" with a "Patient contacted" button; the operator list now includes
    NO_DOCTOR alerts;
  - **plan 06**: verify ABHA on family orders (the OTP to the ABHA's mobile is the gate for adult relatives, P5-16);
    join family and clinic records only through a verified ABHA;
  - **plan 07**: family orders billed identically (P5-17); add the family orders and `phone_text_holds` to the
    neutrality related-rows test if billing reads them;
  - **hosting**: a per-key rate limit for PHR apps at the proxy (an app could spray orders to many phones; the
    per-phone ceiling does not stop that); retention of `phone_text_holds` (NB-004).
- `.claude/agent-memory/shared/KNOWN-BUGS.md`: close NB-017 when Task 7 is built (the owner still confirms the values,
  OD-4).
- `docs/superpowers/specs/2026-11-23-lab-order-network-design.md` §4.2 says "Lab choice is always ③". P5-9's
  `CHOSEN_IN_APP` is recorded as ③ (`ASK_PATIENT`) with app evidence. The new amendments note says so; the design text
  itself is the owner's to change.
- `backend/README.md` mentions `FAMILY_ORDERS_NOT_YET`; it is updated in Task 8.
- Found while reading, now inside plan 05's tasks:
  - `payloads.OrderCreatedDetail.choice_mode` and `door` are hand-written Literals (DONT-DO #56), fixed in Task 2;
  - `templates.critical_patient` has no seek-care line, fixed in Task 6;
  - `results.service._critical_notice` says "contact your doctor today" for orders with no doctor, fixed in Task 5/6.
- `docs/CONVERSATION-SUMMARY-2026-11-21.md` open question 3 ("Where is the family app …") is still open. Connecting the
  real family app is the owner's step on the app side (R-04, plan 08).
- The owner has not yet confirmed `2026-11-26-amendments-orders.md` and `2026-11-26-amendments-results.md`. Plan 05
  builds on them as current.
