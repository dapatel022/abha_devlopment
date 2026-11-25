# Design: Neutral Health Order Network — Release 1 (Labs)

- **Date:** 2026-11-23
- **Status:** APPROVED by the owner on 2026-11-23 ("yes let's start and make it solid").
- **Amendments (PROPOSED, awaiting the owner):** `2026-11-26-amendments-orders.md` — behaviour added in plan 04A's
  reviews beyond §4.3/§4.4 (lab release and recollection, 72-hour timers, 30-day cap, per-clinic patient records and
  per-order snapshots, what a lab sees when, what a doctor sees).
- **Inputs:** `docs/CONVERSATION-SUMMARY-2026-11-21.md`, `docs/research/01`–`05`, the owner's answers in the
  2026-11-21/23 conversation, and a read-only review of `../online-clinic/abha-identity-service` (2026-11-23).
- **How to read the marks:** **[OWNER]** = the owner decided it. **[CALL]** = the assistant's decision, open to
  the owner's correction. **[LAW]** = comes from Indian law or regulation. **[OPEN]** = not decided; the builder
  must not guess it.

---

## 1. What we are building, and why

A **neutral, independent order network for India**. A doctor (or the doctor's office staff, or a family from a
mobile app) places an order. It goes to the lab the patient chooses. The patient carries nothing. The lab does the
work and sends the result back to the doctor, the patient, and — when the patient agrees — into the patient's
ABHA health record through ABDM. [OWNER]

**Why it can work in India:** the government already provides the patient ID (ABHA), registries of verified
doctors and facilities, and consent-based record sharing (ABDM). What nobody provides is the **order journey**:
order out → done → status → result back to the person who ordered it. That gap is the business. [OWNER, research]

**Why a lab would join:** join once, receive orders from every connected doctor and app, and become ABDM-ready
without building anything. Canada's national e-prescribing network died because nobody had a reason to join; the
reason to join is the product. [research]

**Why neutral:** the owner's EHR and family app are the first two customers and use the same public API as any
outsider. No member can buy position. No money goes to doctors. The patient chooses. [OWNER, LAW]

**Long-term shape:** one core (members, orders, results) that carries labs first, then pharmacy, imaging and
insurance as new *kinds of receiver* — not new systems. ABDM and later UHI attach as connectors that can be
switched off. [OWNER: "connect with ABHA and ABDM so we can build on top of it, and also add more features and add
anyone easily"]

---

## 2. Goals, non-goals, anti-goals

### Goals for release 1
1. **A complete working ecosystem** with fictional test labs, the owner's EHR and the owner's family app, before any
   real lab is approached. [OWNER]
2. **Doctor-ordered lab tests**, end to end, from either the EHR (API) or the network's own doctor dashboard. [OWNER]
3. **Family-ordered lab tests** from the family app (API), with no doctor. [OWNER]
4. **Three ways to choose the lab**: patient chose in the clinic, doctor pre-selects and the patient confirms, or
   the patient is asked by link (with a "decide later" code). [OWNER]
5. **Two doors for every party**: the public API for anyone with software, or the network's own web dashboard for
   anyone without. [OWNER]
6. **Office staff can send orders** without per-order doctor approval; every order is in the doctor's name and the
   doctor sees all of them. [OWNER]
7. **Results back** to the doctor and the patient, with urgent results alerting the doctor.
8. **ABDM connection in the government test environment (sandbox)**: verify/link a patient's ABHA, verify members
   against the government registries, and put lab results into the patient's ABHA record with consent. [OWNER]
9. **The money logic exists from day one**: plans per lab, billable events counted, a monthly statement, and the
   government incentive report — even though no money is collected in release 1. [CALL, see §9]

### Non-goals for release 1 (they come later, on the same core)
- Lab-to-lab referral — **release 1b**, straight after. [CALL, agreed in conversation]
- Pharmacy, refills, imaging (ultrasound has its own law), specialist referral, home sample collection,
  employer checks, insurance.
- The UHI connector (government find-and-book network).
- Taking payments of any kind. The patient pays the lab directly, as today.
- Charging a per-order fee (needs a healthcare lawyer first).
- Live ABDM (needs certification; release 1 is sandbox only).
- Languages other than English (all text kept translatable). [CALL]
- A mobile app. Patients use SMS/WhatsApp links; families use the owner's family app, which is a separate product
  and an API customer.
- Moving the EHR's pharmacy sending onto the network (that is release 2).

### Anti-goals — failure even if it technically works
- **Any member can influence where it appears in a list.** Paid plans, volume, or ownership must never change order.
- **The owner's EHR gets anything another clinic software cannot.** No private endpoint, no special key type.
- **A doctor's choice of lab goes to the lab without the patient knowing.** [LAW: medical council commission ban]
- **Patient data used for anything except delivering care to that patient.** No selling, no "insights" on people.
- **An ABDM outage stops orders or results.**
- **A lab receives orders before it is verified.**
- **Aadhaar numbers stored anywhere.**

---

## 3. Who uses it

| Party | Member kind | Door(s) in release 1 | What they do |
|---|---|---|---|
| Doctor / clinic / hospital | `CLINIC` | Doctor dashboard **or** API (EHR) | Place orders, see all orders and results |
| Office staff | user inside a `CLINIC` | Doctor dashboard | Place orders in a doctor's name |
| Lab | `LAB` | Lab dashboard **or** API (lab software) | Accept/decline, update status, upload results |
| Software company (the family app, the EHR, any EMR vendor) | `APP` | API only | Place orders for its users; receive status and results by webhook |
| Patient | not a member | SMS/WhatsApp link + phone OTP | Choose/confirm the lab, see results, agree to ABHA sharing |
| Network operator (us) | operator | Operator dashboard | Verify members, see usage, produce statements |

**[CALL]** The owner's EHR joins as an `APP` member exactly like any EMR vendor; the clinics using it are `CLINIC`
members it acts for (see §7.2). The family app joins as an `APP` member.

---

## 4. The workflow, and how an order moves

### 4.1 Doctor-ordered test

```
 1. ORDER PLACED
    Doctor or staff, in the doctor dashboard or the EHR (API)
    patient: name, phone (required), age/date of birth, sex, ABHA (optional)
    tests: chosen from the network test catalogue (§6)
    urgency: routine | urgent;   clinical note (optional)
    recorded: ordering doctor, entered-by user, sender member

 2. CHOOSE THE LAB — one of three                                     recorded as choice_mode
    ① PATIENT_CHOSE_IN_CLINIC   staff picks the lab the patient named  → SENT immediately
    ② DOCTOR_PRESELECTED        doctor picks a lab
         a) staff ticks "patient agreed in clinic"                      → SENT immediately
         b) otherwise patient gets SMS/WhatsApp:
            "Dr. Rao suggests City Diagnostics. [Confirm] [Choose another]" → SENT when patient acts
    ③ ASK_PATIENT               patient gets a link listing nearby labs that offer ALL the tests
                                 → picks one → SENT
                                 → or "decide later" → gets an order code → shows it at any member lab,
                                   lab enters code + patient's phone OTP → SENT to that lab
                                 (choice_mode becomes PATIENT_CODE_AT_LAB)

 3. THE LAB WORKS
    SENT → ACCEPTED → SAMPLE_COLLECTED → IN_TESTING → REPORT_READY → COMPLETED
      └→ DECLINED (with reason) → back to the patient: "choose another lab"
    Cancel: doctor/staff or patient, any time before SAMPLE_COLLECTED.

 4. RESULTS COME BACK
    - Lab uploads the report: PDF (required) + values (optional for web-page labs, expected from API labs)
    - Doctor: dashboard + webhook to the EHR
    - Patient: SMS/WhatsApp link → OTP → view/download
    - Urgent: if the lab ticks "critical" or a value is flagged critical → doctor alerted at once
    - ABHA: if the patient agreed and has a linked ABHA → result goes to their ABHA record (§8)
```

### 4.2 Family-ordered test
Same flow, started by the family app over the API on behalf of a family member. No doctor. Lab choice is always ③
(the family member chooses in the app, or uses "decide later"). Results go to the family app by webhook and to the
patient by link.

### 4.2a Critical results [CALL]
- **The lab decides what is critical**, never the network. A result is critical when the lab ticks "critical" or
  sends a value flagged critical by its own reference ranges. The network makes no clinical judgement and keeps no
  danger thresholds of its own.
- **Doctor orders:** the ordering doctor is alerted at once on every channel the network has (dashboard banner, SMS,
  webhook to the EHR). If nobody acknowledges within **30 minutes** (configuration), the alert goes to the clinic's
  admin users and the lab sees "not yet acknowledged" so it can phone the clinic — the lab's own legal duty to
  communicate critical results is unchanged.
- **Family orders (no doctor):** the patient (and the family app by webhook) gets a plain message from the lab:
  "One result needs a doctor's attention soon. Please contact a doctor today", plus the lab's phone number.
- Critical alerts are **never** limited by a lab's plan (§9.2).

### 4.2b Corrected reports [CALL]
- After `REPORT_READY` or `COMPLETED`, a lab can issue a **corrected report** with a reason. It becomes the new
  current version; earlier versions are kept, marked "superseded", and stay visible to the doctor with the reason.
- The doctor, the patient and the sender's webhook are notified ("corrected report"); if the original was published
  to ABHA, the corrected one is published as its replacement.
- The usage ledger does not count a correction as a new billable event.

### 4.3 Order states

| State | Meaning | Who moves it on |
|---|---|---|
| `AWAITING_PATIENT_CHOICE` | No lab yet (③, or after a decline) | Patient picks / lab redeems code |
| `AWAITING_PATIENT_CONFIRMATION` | Doctor pre-selected, patient hasn't confirmed (②b) | Patient confirms or changes |
| `SENT` | At the chosen lab, not yet accepted | Lab |
| `ACCEPTED` | Lab will do it | Lab |
| `DECLINED` | Lab refused (reason recorded); immediately returns to `AWAITING_PATIENT_CHOICE` | — |
| `SAMPLE_COLLECTED` | Sample taken | Lab |
| `IN_TESTING` | Being processed | Lab |
| `REPORT_READY` | Report uploaded; may be partial if some tests are pending | Lab |
| `COMPLETED` | All tests reported | Lab (final report) |
| `CANCELLED` | Cancelled before sample collection | Doctor/staff/patient/sender app |
| `EXPIRED` | No lab chosen/confirmed in time | System |

- **[CALL] Timers:** reminder to the patient (and a note to the clinic) after **24 hours** without a choice or
  confirmation; `EXPIRED` after **7 days**. A `SENT` order not accepted within **24 hours** alerts the clinic and
  the patient, who can choose another lab. All three values are configuration, not code.
- **[CALL] No silent auto-send.** A doctor's pre-selection never goes to the lab without either the staff tick
  "patient agreed" (②a) or the patient's own confirmation (②b). [LAW]
- **[CALL]** States are named so they map onto UHI's steps later (select → init → confirm → status → cancel);
  the mapping is written when the UHI connector is built, not now.
- Every state change is stored with **who, when, and through which door** (dashboard user or API key).

### 4.4 Who chose the lab — always recorded
Each order stores `choice_mode` and `chosen_by` (`PATIENT`, `DOCTOR_WITH_PATIENT_AGREEMENT`,
`PATIENT_AT_LAB_WITH_CODE`), plus the time and the evidence (staff user who ticked "agreed", or the patient's link
confirmation). This is the network's answer if a medical council or a patient ever asks "who sent me there?" [LAW]

---

## 5. The lab list the patient sees — neutrality in code

- Shows only labs that are **receivable right now** (§7.3) **and** offer **every** test on the order.
- **Default order: distance** from the patient's pincode (or shared location). The patient may re-sort by price.
  **Nothing else** affects order — not plan, not volume, not who owns the clinic. [OWNER, LAW]
- Each entry shows: lab name, distance, total price for the tests (the lab's own price), whether it is accredited
  (if the lab provided NABL evidence), opening hours.
- The doctor's pre-selection list (②) is the same list; the doctor can additionally keep a **personal shortlist**
  of labs they trust, but the patient always sees that the lab was the doctor's suggestion.
- **A test asserts** that changing a lab's plan, order count or any member attribute other than location, price
  and tests offered never changes its position.

---

## 6. Test catalogue

- **[CALL]** One network catalogue of tests. Each entry has a network code, a plain name, specimen type, and a
  **LOINC** code where one exists (ABDM's data format uses LOINC/SNOMED for lab tests).
- Release 1 seeds about **50 common tests** (for example complete blood count, HbA1c, fasting glucose, lipid
  profile, thyroid profile, liver and kidney function, urine routine, vitamin D, vitamin B12) and common panels.
- Each lab marks which catalogue tests it offers and its price in rupees. Labs with their own software map their
  codes to network codes through the API.
- **Left to the builder:** the exact seed list and LOINC codes (must be checked against LOINC, never guessed).

---

## 7. Members, joining, verification and access

### 7.1 Joining — two doors [OWNER]
1. **Invite or self-sign-up by link.** The operator (or an existing member, e.g. a clinic nominating its lab) sends
   an invite by email or WhatsApp; or the member signs up on a public page (rate-limited at the proxy). The link is
   single-use, lasts 14 days, and only its hash is stored. Opening it shows the details without using it up;
   submitting the form confirms the contact channel.
2. **API.** A verified member asks for an API key (shown once, only its hash stored). The key carries the member;
   a request can never widen its own scope.

### 7.2 What each member provides — India fields, not US fields
| Member | Required | Optional |
|---|---|---|
| `CLINIC` | Legal name, address with pincode, contact phone/email; for each doctor: name and **medical council registration number + council** | ABDM facility ID (HFR), doctor's ABDM professional ID (HPR) |
| `LAB` | Legal name, address with pincode + location, contact, **clinical establishment registration** (state), opening hours, tests offered with prices | NABL accreditation number + evidence, HFR ID |
| `APP` | Company name, contact, what it is (EHR/EMR, family/PHR app), webhook address | ABDM client ID |

**[CALL] Clinics are verified too, before their first order** — lighter than labs: the operator checks each
doctor's medical council registration number (later also via HPR). Every order's sender must be **sendable at that
moment**: clinic approved and not suspended, doctor approved, and — for API orders — the app authorised by that
clinic. A doctor record **may exist without a dashboard login** (doctors who only use their EHR).

**[CALL] Labs that publish to ABHA need their own ABDM facility ID (HFR).** The network acts as the bridge (the
Health Repository Provider), but each report is published under the lab's own facility ID, so it shows the lab as
its source in the patient's ABHA app and counts toward the lab's own incentive. Helping a lab get its HFR ID is part
of onboarding. A lab without an HFR ID still works on the network; its reports simply are not published to ABHA, and
the patient is told so.

**[CALL]** An `APP` member that places orders for clinics (the EHR, any EMR) must name, on each order, a `CLINIC`
member and doctor that have **authorised that app** to act for them. The clinic grants and revokes this in its
dashboard (or the operator records it during onboarding). Without it, an app could place orders in any doctor's
name.

### 7.3 When can a lab receive orders? — computed fresh every time, never stored as a flag
All must be true at the moment of sending:
1. **Identity approved** by the operator, with evidence (registration document; later the HFR lookup).
2. **Contact channel confirmed** by the lab itself (it completed the link). An operator cannot confirm it by hand.
3. **Accepting orders** — the lab's own on/off switch (holidays, overload).
4. **Not suspended** by the operator.

(This is the pharmacy network's proven three-check pattern, with the per-client link replaced by the lab's own
on/off switch, because in a neutral network every approved lab is open to every patient.)

### 7.4 Dashboard sign-in
- **[CALL]** People sign in to dashboards with **phone OTP** (email OTP as a fallback). Each person belongs to one or
  more members with a role: `DOCTOR`, `CLINIC_STAFF`, `CLINIC_ADMIN`, `LAB_STAFF`, `LAB_ADMIN`, `OPERATOR`.
- A `CLINIC_ADMIN` / `LAB_ADMIN` invites their own staff. Roles beyond these need the owner's approval.
- Patients never have accounts. They act through a **signed, expiring link plus an OTP to the order's phone
  number**.

### 7.5 Who the patient is [CALL]
- **A link + OTP unlocks one order only**, never "everything sent to this phone". Indian families often share a
  phone; a phone number is a contact, not an identity.
- The network keeps a **patient record per sender** (the clinic's or app's own patient reference, like the ABHA
  service's per-tenant links). Records from different senders are joined into one person **only through a verified
  ABHA**, never by phone or name matching.
- **Family-app orders:** the family app is the account holder's tool and is responsible for its own users' consent;
  the order names the family member, the phone that receives OTPs (usually the account holder's), and whether the
  person is a minor. For a minor, the account holder is recorded as the consenting parent/guardian. [LAW: DPDP —
  lawyer to confirm the family app's consent wording]
- **Doctor-ordered results reaching the family app** are not in release 1 directly; they arrive through ABHA
  (the family app as a personal health record app fetching with consent) in a later release.

---

## 8. ABHA and ABDM — built on it, never dependent on it

### 8.1 What release 1 does with ABDM (sandbox only) [OWNER]
| ABDM part | What we do with it |
|---|---|
| **ABHA number / address** | Optionally attach to the patient on an order; **verify it** with an OTP to the patient through ABDM. Stored protected (§8.3). |
| **Facility and professional registries (HFR, HPR)** | Look up a member's facility/doctor ID during verification as extra evidence. |
| **Health records exchange — the network as record holder for its labs** | When a report is ready and the patient has agreed, link it to the patient's ABHA as a care context and make it available through ABDM consent (FHIR R4 DiagnosticReport bundle). The network acts on behalf of small labs — the role ABDM calls a Health Repository Provider. |
| **Data format** | Orders and results are stored so they render to ABDM's FHIR R4 profiles without translation. |

**Out of release 1 (later):** doctors and the family app *fetching* records from elsewhere through ABDM consent
(the "information user" side); live certification.

### 8.2 Rules
- **The core works with ABDM switched off** (a configuration flag). Orders and results never wait for ABDM. ABDM
  work is queued through the outbox and retried; if ABDM is down it catches up later.
- **Nothing reaches a patient's ABHA record without the patient's agreement**, given in their result link (or in
  the family app), and recorded with time and channel. [LAW, product rule 8]
- **[CALL] Agreement is asked per order** in release 1 ("Add this report to your ABHA record?"). A standing
  "always add my reports" choice can come later.
- **[CALL] Sandbox reachability:** ABDM calls the network back over the internet, so the ABDM step needs a small
  test server or a secure tunnel with a public HTTPS address. Everything else stays local.
- **Certification starts as soon as this design is approved** (one vendor estimates 6–9 months; unconfirmed).
- **[OWNER, 2026-11-23] There is no ABDM sandbox access yet.** The owner's company applies for it straight after
  approval. Building does not wait for it: steps 1–5 and 7 need no ABDM access. Step 6 is built behind its switch
  once access arrives; if it is still pending when step 7 is done, release 1's ecosystem test runs with ABDM
  switched off, and the ABDM journey is tested as soon as access is granted.

### 8.3 What we copy from `abha-identity-service` (read 2026-11-23)
That service is careful work (184 tests against real PostgreSQL, three independent reviews). It has **no ABDM
gateway connection** — that part is new work in any approach.

| Copy | Why |
|---|---|
| `app/crypto.py` — keyed digest for lookup, encrypted value for display, mask `XXXX-XXXX-XX-0123`, key **fingerprints** per row, previous-key reads, `scripts/rotate_keys.py` | Safe ABHA storage and key rotation, including the fix for the version-number data-loss bug |
| `app/verhoeff.py` with the `warn` policy | Check digit; switch to `reject` only after seeing real sandbox numbers |
| `AbhaIdentity` model (no Aadhaar column, `checksum_valid`, fingerprints) | Proven shape |
| API key model and auth (`api_clients`, hashed keys, key carries its scope, `require_caller`) | Becomes the network's member API keys |
| Append-only audit with identifier-free references (`services/audit.py`, migrations 004/007/008 lessons) | "Who looked at this patient?" without the log being a list of people |
| Per-member DPDP erasure (`services/erasure.py`) | Adapted: erasure per data fiduciary |
| Load shedding, metrics, advisory-lock migrations | Operational safety |

**Do not copy:** insurance coverage records, reconciliation, duplicate reports (EHR-specific; revisit later).
**Fix on arrival:** connect as a restricted database role from day one (not the superuser); replace the unverified
`X-Actor-Id` with the signed-in dashboard user, or for API calls the member's declared actor (recorded as
declared); upgrade pinned library versions; tenant becomes the network member.

### 8.4 What we copy from `pharmacy-network-service`
Known from research note 05. **[CALL]** The build plan's author reads both services (read only, current `main` of
the EHR repository) when writing the plan; nothing is changed there and nothing links back to it. Parts to copy:
the invite/enrol link flow, public
rate-limited sign-up, operator identity approval with evidence, channel confirmation, and the live "can receive"
query. **Fix on arrival:** US fields (`ncpdp_id`, `npi`, `state_licence`, country `US`) replaced by §7.2's India
fields; one key per member, never a shared key; real email/WhatsApp sending behind a provider adapter (local capture
in the ecosystem phase); links point at configured public URLs.

---

## 9. Business and money logic

### 9.1 Who pays — and who never pays [OWNER: "labs and pharmacy will pay"]
| Party | Pays? | Why |
|---|---|---|
| Doctors, clinics, clinic software (incl. the owner's EHR) | **Never** | They bring the orders. Paying them per order is a banned commission; charging them would slow adoption. [LAW] |
| Patients | **Never, to the network** | They pay the lab for the test, directly, as today. |
| Labs | **Yes** | They receive the orders and the ABDM work done for them. |
| Family app (owner's separate product) | Not to the network | It has its own family subscription; that is the family app's business, not this network's. |
| Government | Incentive per ABHA-linked report (bonus, not the business) | DHIS scheme, see §9.4 |

### 9.2 Lab plans — what earns from day one [CALL; prices are OPEN]
| Plan | What the lab gets |
|---|---|
| **Free** | Web-page door: receive orders, update status, upload reports, results to doctor and patient, critical-result alerts, **ABHA publishing when the patient agrees** |
| **Standard** (monthly) | Free + help getting ABDM-ready (HFR registration), staff accounts, monthly business report on its own orders, structured result entry with reference ranges |
| **API** (monthly) | Standard + API access and webhooks for the lab's own software |

- **[CALL] A plan never switches off anything a patient or doctor relies on.** Critical alerts and the patient's
  consented ABHA sharing are in every plan. Paid plans sell convenience and business tools to the lab, never safety
  or the patient's rights.

- **During the ecosystem phase every test lab is on a free trial** of any plan; nothing is charged.
- **Plan never affects the lab list** (§5). Doctors and patients never see a lab's plan.
- **[OPEN] Prices** in rupees — must be tested with real labs; none were found in research.

### 9.3 Billable events — counted from day one, charged later
- The system writes an append-only **usage ledger**: one row per billable event, per lab, per month:
  `ORDER_COMPLETED`, `REPORT_PUBLISHED_TO_ABHA`, `API_ORDER_RECEIVED`.
- **Monthly statement** per lab (operator dashboard + lab dashboard): plan, events, amount due under the plan.
  Release 1 produces the statement only; payment is collected outside the system (bank transfer/UPI) and the
  operator marks it paid.
- **[OPEN — lawyer] Flat fee per completed order.** The ledger already counts it; the switch to charge it stays off
  until a healthcare lawyer confirms it is not a referral commission in disguise. A flat technology fee looks safer
  than a percentage, but that is not legal advice. [LAW]
- **Never** a fee that depends on which doctor sent the order or on the order's value.

### 9.4 Government incentive (DHIS) report
- The network counts **ABHA-linked lab reports per facility per month** applying the scheme's rules as
  configuration: minimum 100 linked records a month before any payment; one ABHA counts once a day and at most five
  times a month. It produces a report the operator can use for the claim — for the network (software company,
  ₹5/report in Apr–Sep 2026) and for each lab (about double).
- **[OPEN]** whether the scheme continues after September 2026. Rates and rules are configuration, never code.

### 9.5 Later earnings (designed for, not built)
Per-order fee (after the lawyer), lab-to-lab referral fee paid by the reference lab (release 1b), pharmacy and
imaging plans (releases 2–3), home-collection margin, payment handling, employer contracts, insurance paperwork.
Each is a new billable event type in the same ledger.

### 9.6 Records — what "track all records" means [OWNER, confirmed 2026-11-23]
Results are kept so the patient, their family (through the family app, with the patient's agreement) and their
doctors can see their history. **The business never uses patient records for anything else**, never sells or
shares them, and any business reporting uses counts per member only (orders, completions, turnaround) — never
data about people. [LAW: DPDP; product rule 10]

---

## 10. Technical shape

- **[CALL] One backend service** — Python 3.12, FastAPI, SQLAlchemy 2 (async), Alembic, PostgreSQL 16 — organised as
  modules: `members`, `auth`, `catalogue`, `orders`, `results`, `patients`, `notifications`, `billing`, `audit`,
  `connectors/abdm`. No message broker: a **transactional outbox** table written in the same transaction as each
  change, drained by a **worker process** from the same codebase (webhooks, SMS/WhatsApp/email, ABDM calls, timers).
- **[CALL] One web app** — React + TypeScript — with role-based dashboards: doctor/staff, lab, patient link pages,
  operator. It calls the same public API as everyone else.
- **Public API** — versioned (`/api/v1`), OpenAPI published, per-member API keys, **signed webhooks** (HMAC) for
  status and results, idempotency keys on order creation.
- **Files** — report PDFs in S3-compatible object storage (MinIO locally), encrypted, served only through short-lived
  signed links after authorisation.
- **Messaging** — SMS, WhatsApp and email behind one adapter; in the ecosystem phase all messages are captured
  locally and nothing leaves the machine. **[OPEN]** provider choice before real use (Indian SMS needs DLT
  registration).
- **Hosting** — own repository, own database, own containers and ports; runs with the EHR switched off. Production
  data must be stored in India. Local development by Docker Compose.
- **Rules carried from `CLAUDE.md`** apply everywhere: UTC timezone-aware times, every query scoped to the member from
  the authenticated key, no patient data in logs, secrets never in git, literal routes before `/{id}` routes,
  rate limiting at the proxy.

---

## 11. Approaches considered

| | Approach | Trade-off | Decision |
|---|---|---|---|
| **A** | **New general order core + copy the proven parts** of the two existing services (joining, verification, keys, safe ABHA storage, audit) and clean them for India on arrival | Fastest to a working ecosystem; hardest parts start from tested code; pharmacy slots in second. Risk: US/EHR assumptions carried over unless cleaned. | **Chosen** [OWNER: "if we go with A…", "start building A"] |
| B | Everything from scratch, existing services as reading only | Cleanest; slower; re-solves solved problems | Not chosen |
| C | On a ready-made FHIR health-record server | Standard storage; new technology; joining, verification, patient choice and neutrality still custom; heavier | Not chosen. Its benefit is kept by storing orders/results in FHIR-ready shape. |

---

## 12. Order of building (release 1)

Each step is tested through the public API (and the dashboards) and checked by the independent reviewer before the
next step starts.

1. **Foundation** — repository layout, database, migrations, member + user + API key models, copied crypto/audit,
   operator dashboard skeleton.
2. **Members join** — invite/self-sign-up links, India fields, operator verification, receivable check, phone-OTP
   sign-in, staff invites, app-acts-for-clinic authorisation.
3. **Catalogue and lab list** — test catalogue, labs' tests and prices, distance-sorted list, neutrality test.
4. **Doctor order → lab → result** — all three choice modes, decide-later code, states and timers, PDF + values
   upload, critical alerts, doctor and patient result views, webhooks.
5. **Family-ordered tests** — the family-app path through the API.
6. **ABDM sandbox** — ABHA verification, registry lookups, publishing reports to ABHA with consent. **Starts when
   sandbox access is granted** (applied for after approval; see §8.2).
7. **Money** — plans, usage ledger, monthly statements, incentive report.
8. **Ecosystem test** — the owner's EHR and family app connected through the public API with fictional test labs;
   full journeys run end to end.

**Release 1 is done when:** an EHR order and a family-app order each travel patient-choice → test lab → report →
back to the sender and the patient, with the ABHA step working in the sandbox and the statement showing the
counted events — each shown with the command, the status code and the stored values.

---

## 13. What is left to the builder
- Database table design within the shapes above; API paths and payloads (OpenAPI first).
- The seed test list and LOINC codes (verified, not guessed); the fictional test labs and doctors.
- How distance is computed (pincode centroid or coordinates).
- Web app framework details, styling, page layout (using the `clinical-frontend-patterns` skill).
- Exact ABDM sandbox API calls — read ABDM's current sandbox documentation and call the real endpoints before
  writing code against them.
- Port numbers (must not collide with the EHR when both run on one machine).

## 14. Open items that only the owner (or a lawyer) can settle
1. Lab plan prices. [OWNER, after talking to labs]
2. Whether a per-order fee is allowed. [LAWYER]
3. Messaging provider for real use. [OWNER]
4. A working name for the network. [OWNER]
5. Whether DHIS continues after September 2026; real ABDM certification time. [check with ABDM]
6. **Who is the data fiduciary** under the data protection law for each record (the network, the ordering clinic or
   app, or the lab), and **how long orders and reports must be kept** before a deletion request can remove them.
   Until answered: retention periods are configuration, erasure removes access and identifiers but report files are
   kept under a legal hold flag. [LAWYER]
7. Consent wording for family-app orders, especially for minors. [LAWYER]
