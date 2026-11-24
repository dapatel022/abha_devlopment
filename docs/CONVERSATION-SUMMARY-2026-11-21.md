# Conversation summary — everything decided so far (as of 2026-11-21)

> Written so a new conversation can pick up with no access to the original one.
> The original conversation happened inside the EHR project (`../online-clinic`) between 2026-11-19 and 2026-11-21.
> Read this first, then `CLAUDE.md`, then `docs/research/README.md`.
>
> **How to read it:** every item is marked as one of
> **[OWNER]** = the owner said or confirmed it, **[PROPOSAL]** = the assistant suggested it and the owner has not
> confirmed it, **[FACT]** = found in research or read from the running system, **[UNCONFIRMED]** = could not be verified.

---

## 1. The one-paragraph version

The owner is starting a **new, separate business**: a neutral middle layer for India that connects doctors, clinics
and hospitals with labs, pharmacies and imaging centres, with the patient in the middle. A doctor (or a family, from
a mobile app) places an order; it goes to the provider the patient chooses; the patient carries nothing; status and
results come back to the doctor and the patient, and into the patient's ABHA health record if the patient agrees.
It is built on top of India's ABHA/ABDM. **The first release is labs.** The goal right now is to **build a complete
working ecosystem first** using test labs, the owner's own EHR and the owner's family health app, and only then take
it to real labs. **Nothing has been built yet.** The next step is to confirm the build approach and write the design
document for the owner's approval.

---

## 2. The owner's vision, in their words

- **[OWNER]** "Develop middle layer or bridge platform between Hospital or clinic or doctor and Patient and Labs,
  pharmacy, imaging center… all hospitals, clinic, doctor, labs, pharmacies and imaging center join or work as middle layer."
- **[OWNER]** "When doctor send order for labs or for medication then it goes to that labs what patient ask or what
  doctor wants. After send that order, patient no need to carry anything… Order will be finish and all related
  results send to patient and doctors or clinic."
- **[OWNER]** "I want to connect this with ABHA so if patient wants then it can upload it too."
- **[OWNER]** It is for the **Indian** system.
- **[OWNER]** "It's part of new business so it can work with neutral network." It is an **independent service**.
- **[OWNER]** "I am also already building mobile app for family where they can track whole family health and can
  also pull or order labs in one shot."
- **[OWNER]** Test it by integrating with the owner's **own EHR** and the **family app**.
- **[OWNER]** Make it "one solid platform on top of" ABHA and ABDM.
- **[OWNER]** Wants **multiple workflows** solved and a **business on top**.
- **[OWNER]** Money picture: "labs and pharmacy will pay and also we can track all records."
- **[OWNER]** "I need to invest to build network first" — concerned about earning while the network is still small.
- **[OWNER]** No labs or clinics in India have been approached yet: "we are just building working ecosystem first."
- **[OWNER]** The new business must live in a **separate folder, not related to the EHR**, so the two do not mix.

### The three products the owner has (the "ecosystem")
| Product | State | Role in the ecosystem |
|---|---|---|
| **EHR** (`../online-clinic`) | Running locally, private-beta quality, not production-ready, no Indian clinic using it | Sends doctor orders into the network. A **test client for now**, not something the network depends on. |
| **Family health app** (mobile) | In progress. **Its location, technology and state are unknown to the assistant — ask the owner.** | Sends family-placed orders; shows the family their records. |
| **The network** (this folder) | Research done, nothing built | The neutral middle. This is the new business. |

---

## 3. Decisions

### Confirmed by the owner
1. **[OWNER]** It is a neutral, independent network — not a feature of the EHR.
2. **[OWNER]** It lives in its own folder, `abha_connection`, separate from the EHR.
3. **[OWNER]** It is built on ABHA/ABDM; results reach the patient's ABHA record when the patient wants.
4. **[OWNER]** The owner's EHR and family app are the first two clients and the test bed.
5. **[OWNER]** **First release = labs.** ("Okay we can go with Lab.")
6. **[OWNER]** Labs and pharmacies are the main payers.
7. **[OWNER]** Build the working ecosystem first; no real labs or clinics lined up yet.
8. **[OWNER]** Interested in combining the order network, the ABDM records connection and the government's
   service network (UHI) — "platform or bridge between all 3".
9. **[OWNER, 2026-11-21, second conversation]** Labs join the first release **both ways**: an invite by
   email/WhatsApp link that opens a web page, **and** API integration for labs with their own software.
   ("Lets start with lab and go with both approach web page link or invite and also API integration.")
   - **[PROPOSAL]** The small-lab web page is a simple signed-in page (phone OTP) listing open orders, not only
     one link per order; a fuller dashboard (reports, billing, staff accounts) comes later.
10. **[OWNER, 2026-11-21, second conversation]** Restated vision: "a central place where doctor can place order
    base on patient's choice or doctor choice. Order receiver like pharmacies, labs, imaging center and other in
    future like insurance get the information, they fulfil, finish order and send back result to doctor or patient
    or related parties." And: "we can integrate with EHR or EMR platform via API, or doctor, patient, labs,
    imaging and pharmacies can have their own dashboard as web link."
    - Meaning: **every party has two doors** — API (for their own software) or the network's own web dashboard.
      This includes a **doctor dashboard** (order without any EHR) and a **patient page**.
    - **Insurance** is named as a future order receiver.
    - **Open:** "doctor's choice" sits against product rule 1 (the patient chooses). See the question asked.
    - **[PROPOSAL]** Doctor may pre-select a lab; the patient sees it and can change it; the network records who
      chose; if the patient does not respond in a set time the order goes to the doctor's pick. Not yet answered.
11. **[OWNER, 2026-11-21, second conversation]** "Connect with ABHA and ABDM so we can build on top of it, and also
    add more features and also add anyone easily." → ABDM is the base the network builds on, and the platform must
    make it easy to add new features and new kinds of members (receivers, senders) later.
12. **[OWNER, 2026-11-21, second conversation]** "Doctor or doctor office can select or preselect or ask patient."
    → Three ways to choose the lab, and **office staff** (not only the doctor) can place the order. The assistant
    then proposed the workflow (patient chose in clinic / doctor pre-selects and patient confirms / ask the patient
    by link, with "decide later" code) — awaiting the owner's reaction.
13. **[OWNER, 2026-11-21, second conversation]** "Yes staff can send, doctor sees all orders." → Office staff send
    orders without per-order doctor approval; every order is in the doctor's name, records who entered it, and
    appears in the doctor's list. The owner accepted the proposed workflow (three ways to choose the lab; lab
    accepts/declines → sample collected → testing → report ready; results to doctor, patient, and ABHA with consent).
14. **[OWNER, 2026-11-23]** Build approach **A** chosen ("start building A"). Design draft written:
    `docs/superpowers/specs/2026-11-23-lab-order-network-design.md` — awaiting approval.
15. **[OWNER, 2026-11-23]** **No ABDM sandbox access yet**; the company applies after approval. "Track all records"
    confirmed = patient, family and their doctors see their history; the business never uses records otherwise.

### Proposed by the assistant, NOT yet confirmed — do not treat as decided
1. **[PROPOSAL] Build approach A** (copy the working pharmacy network and reshape it). The last message of the
   original conversation asked "Shall I go with A and this first-release list?" — **the owner has not answered.**
2. **[PROPOSAL] The first-release list** in section 6.
3. **[PROPOSAL]** Lab-to-lab referral moved out of the first release to "next".
4. **[PROPOSAL]** Build the network as **one service**, not many small ones.
5. **[PROPOSAL]** The whole business model detail in section 5 beyond "labs and pharmacies pay".
6. **[PROPOSAL]** "Track all records" = records kept so the **family can see their own history**. The owner's reply
   ("Yes I mean for that") was ambiguous between that and "for the business to learn from the data". The assistant
   assumed the family reading and said so. **Worth re-confirming once.**
7. **[PROPOSAL]** Run the network under its own name with published neutrality rules.
8. **[PROPOSAL]** Show the idea to about ten labs in the first city before heavy spending. The owner chose to build
   first; do not re-argue it, but keep it as the first step after the working ecosystem exists.

---

## 4. Platform shape (agreed direction)

**"One core + two connectors."**

```
 Owner's EHR    Other clinic software    Family app
      \              |                   /
       ---- one public API (same door for everyone) ----
      |  ORDER NETWORK (the core)                        |
      |  verified members · patient choice ·             |
      |  order → accepted → done → result back           |
       --------------------------------------------------
        /            |             \             \
     Labs       Pharmacies      Imaging     Connector 1: ABDM records (ABHA, registries, consent)
   (web link, dashboard or API)             Connector 2: UHI (government find-and-book network)
```

- **[PROPOSAL, direction accepted]** The core carries orders, status and results and **must work with both
  connectors switched off**.
- **Connector 1 — ABDM records.** The network does the ABDM work on behalf of small labs and pharmacies (the
  official role is "Health Repository Provider"): registers them, links each result to the patient's ABHA, shares
  it with consent. The family app takes the official "personal health record app" role.
- **Connector 2 — UHI.** The network represents its members on the government's service network (role: Health
  Service Provider Application); the family app is an End User Application. Order states in the core should mirror
  the UHI steps (search → select → init → confirm → status → cancel) so the connector is a thin translation.
- **One door for everyone.** The owner's EHR and family app use the same public API as any outsider. No private shortcut.
- **Three ways for a lab/pharmacy/imaging centre to join:** an emailed or WhatsApp link that opens a web page (no
  software), a dashboard, or a full API for bigger members.
- **Speak ABDM's data format (FHIR R4) inside the network** so results flow to ABHA without translation.
- **Verify every member** against the government registries plus their licence. The pharmacy network's three
  checks (identity approved + channel confirmed + client link active) are the template.

### The three platform options that were compared (the owner leaned to B and C together)
| Option | What it is | Verdict |
|---|---|---|
| Platform A — order network only | Members handle ABDM themselves | Weak reason for a small lab to join |
| Platform B — order network + ABDM on-ramp | The network does ABDM for its members | **Chosen direction** |
| Platform C — build on UHI | Orders travel over the government network | Add as a connector, not as the foundation |

*(Do not confuse these with the three BUILD approaches in section 7.)*

---

## 5. Business model

### What the owner said
- **[OWNER]** Labs and pharmacies pay. Records are kept so they can be tracked.

### What the assistant proposed
- **[PROPOSAL] Free for doctors and clinic software.** They bring the orders; paying them is banned.
- **[PROPOSAL] Pitch to a small lab:** join once, get orders from every connected doctor and family app, and become
  ABDM-ready without building anything.
- **[PROPOSAL] The first money should come from things one lab will pay for on day one**, because a network is
  worth little until both sides have joined.

| When it starts paying | Way to earn | Who pays |
|---|---|---|
| **Day one** (works with one lab) | Lab software subscription: order inbox, digital reports to the patient, ABDM-ready | Lab, monthly |
| | ABDM onboarding fee + the government incentive | Lab once; government per report |
| | Family app paid plan: family records, reminders, booking | Family, monthly |
| **Once orders flow** | Flat fee per completed order | Lab, later pharmacy |
| | Lab-to-lab referral (small lab sends special tests to a big lab) | The big lab |
| | Home sample collection margin | Patient, through the lab |
| | Payment handling | Small fee per payment |
| **At scale** | Premium API tier for lab chains and hospitals | Lab chain / hospital |
| | Employer and school group health checks | Employer, by contract |
| | Insurance paperwork from orders and results (claims exchange, NHCX) | Hospital or insurer |

- **[PROPOSAL]** Start with the three day-one items; add the per-order fee once orders flow.
- **Records as a product:** families pay to keep everything in one place; labs pay for storage and sharing into
  ABHA; each lab can pay for reports on its own business. **Never sell or share patient records.** Anonymous market
  statistics are a legal grey area under the data protection rules.
- **[FACT]** Government incentive (DHIS), April–September 2026: software company ₹5 per lab report or discharge
  summary linked to an ABHA, ₹2.5 per prescription or consultation; the facility earns about double. Only above 100
  linked records a month; one ABHA counts once a day and five times a month; ₹5 crore cap per company. At 10,000
  lab reports a month that is roughly ₹50,000 for the platform. **Treat it as a bonus, not the business.**
- **[UNCONFIRMED]** Whether the incentive continues after September 2026.
- **[UNCONFIRMED]** Real market prices. No reliable figures were found for lab or pharmacy platform fees or
  aggregator commissions; prices must be tested with real labs.
- **Non-software costs to budget for (no figures found):** ABDM certification and its security audit, a healthcare
  lawyer, and people on the ground signing up labs.

### Lines not to cross
1. No money to doctors per order (medical council bans referral commissions).
2. No paid ranking that steers patients.
3. No selling patient data.
4. Do not sell medicines; route to licensed pharmacies only.
5. Get a healthcare lawyer's view on the per-order fee before charging it (a flat technology fee looks safer than
   a percentage — the assistant's reading, not legal advice).

---

## 6. Workflows and rollout

| # | Workflow | Who would pay | Rollout step |
|---|---|---|---|
| 1 | Doctor-ordered lab test, result back to doctor, patient and ABHA | Lab | **1 (first release)** |
| 2 | Family-ordered tests from the app | Lab + app plan | **1 (first release)** |
| 6 | Lab-to-lab referral | Small lab or reference lab | 1b (straight after) |
| 3 | Prescription to the patient's chosen pharmacy | Pharmacy | 2 |
| 4 | Refills and repeat tests for long-term conditions | Family app plan | 2 |
| 5 | Imaging (ultrasound has its own law) | Imaging centre | 3 |
| 7 | Referral to a specialist or hospital | Hospital | 3 |
| 8 | Home sample collection | Margin on the fee | 3 |
| 9 | Employer and group health checks | Employer | 4 |
| 10 | Insurance paperwork (NHCX) | Hospital or insurer | 4 |

### First release — [PROPOSAL], awaiting the owner's yes
```
Doctor orders tests in the EHR ──┐
                                 ├─► NETWORK ─► Lab gets the order (web link or dashboard)
Family orders from the app ──────┘      │        accepts → sample taken → uploads result
                                        │
        Result back to the doctor, the patient, and the patient's ABHA record
```
- **In:** doctor-ordered tests; family-ordered tests; the patient picks the lab; the lab accepts and uploads the
  result; the result returns to the doctor and the patient.
- **ABHA:** connected to the government's **test environment (sandbox) only**. The real connection needs certification.
- **Labs:** fictional test labs until real ones join.
- **Out, for later:** lab-to-lab referral (next), pharmacy, imaging, payments, home collection, UHI.
- **Both ways of choosing a lab were recommended earlier:** the patient picks up front, or the order is held and
  any enrolled lab pulls it when the patient shows a code or phone OTP. Which of these goes in the first release is
  **not yet decided**.

---

## 7. How to build it — three approaches laid out, none confirmed

| | What it is | Trade-off |
|---|---|---|
| **Build A — copy the pharmacy network and reshape it** | Take the working member sign-up, verification and access keys, reshape for India and for labs, add orders and results beside them. | Fastest; the already-tested part is reused; pharmacy slots in second almost for free. Risk: US-shaped assumptions carry over unless cleaned at copy time. |
| **Build B — blank page** | Write everything new, pharmacy network as reference only. | Cleanest; slower; everything re-tested. |
| **Build C — on a ready-made health records server** | Use an open-source server that already speaks FHIR, add network logic on top. | Most standard; a different technology from everything the owner has; sign-up, verification and patient choice still custom. |

- **[PROPOSAL]** The assistant recommends **Build A**: nothing is live with real members, so the copy can be cleaned
  now with no data to migrate, and it reaches a working ecosystem soonest. New order and result parts would still
  use FHIR, keeping C's main benefit.
- **[PROPOSAL]** One service, not many. The EHR's 25 services cost a lot of effort to keep wired together.
- **[PROPOSAL]** Likely stack: Python/FastAPI + PostgreSQL with the network's own API keys (what the two reusable
  services already use). The design document decides.

---

## 8. What already exists that this business can start from

Full detail: `docs/research/05-existing-pharmacy-and-abha-services.md`. Both live in the EHR folder today.

### Pharmacy Network service (`../online-clinic/pharmacy-network-service`)
- **[FACT]** Standalone: its own API keys (client and operator roles), its own database, no dependency on the EHR's
  login library. Works end to end today, in a test configuration.
- **[FACT]** A pharmacy is "sendable" only when three things are true at the moment of asking: identity approved,
  delivery channel confirmed, and the client's link active. Nothing is stored as a flag.
- **[FACT]** Joining is by a tokenised emailed link (14 days, single use, only a hash stored). A public sign-up
  form exists and is rate-limited.
- **[FACT] Gaps to fix when it moves here:** US-shaped fields (`ncpdp_id`, `npi`, `state_licence`, country default
  "US"); no Indian drug licence field; email is captured locally rather than really sent; links point at localhost;
  one test pharmacy; the EHR uses **one shared API key for every organisation**, so "per client" is really
  "per platform"; bounced emails are handled by hand.
- **[FACT]** The actual "send a prescription to a pharmacy" logic and the pharmacist's web page live in the EHR's
  medication service, not in the network. For a neutral network that logic has to move into the network.

### ABHA Identity service (`../online-clinic/abha-identity-service`)
- **[FACT]** Built but connected to nothing: no gateway route, no screen, **no connection to ABDM itself**.
- **[FACT]** Stores the ABHA number safely (keyed digest + encrypted value + mask); has **no Aadhaar field**;
  links are per tenant; detects duplicates; has consent-related coverage records, reconciliation, data-erasure per
  tenant, and an append-only audit trail; its own API keys.
- **[FACT]** Holds load-test data only. Connects to its database as a superuser (must change).

### The EHR itself (read from its status script on 2026-11-19)
- **[FACT]** Five of six AI features built but switched off; 78 clearly open bugs and 172 more to classify; one
  wiring check failing; 210 uncommitted files, mostly documents. It has a labs service (orders, results,
  critical-value detection) that the network's lab flow can learn from.
- It is a **different project**. Do not read or change it from the new project, other than copying the two services
  above when the approved design calls for it.

---

## 9. Research in one page

Full notes with sources: `docs/research/01` to `04`, raw search output in the appendix.

**Other countries**
- **USA:** a private network (Surescripts) carries prescriptions; labs connect to each doctor's software one by one;
  a national record-sharing framework (TEFCA) sits on top.
- **England:** the health service runs it; the patient nominates a pharmacy, or takes a token anywhere.
- **Germany:** the prescription is held centrally; the patient redeems a token at any pharmacy.
- **Canada:** the national e-prescribing service (PrescribeIT) **shut down on 29 May 2026** after more than
  $250 million because under 5% of prescriptions used it. Ontario runs one province-wide lab store (OLIS).
- **EU:** a 2025 law (European Health Data Space) sets common rules; prescriptions and patient summaries first,
  labs and imaging later.
- **Lessons:** a middle layer nobody has a strong reason to join dies; labs are the hard part everywhere; every
  working system is built around the patient choosing.

**India**
- The government already provides the patient ID (ABHA), registries of verified doctors and facilities, and
  consent-based record sharing (ABDM).
- Its service network (UHI) launched **29 June 2026**; the first phase looked limited to finding clinics and
  vaccination centres. **[UNCONFIRMED]** whether lab or pharmacy ordering is live on it.
- **The gap is the order journey:** order out → fulfilled → status → result back to the ordering doctor.
- The claims exchange (NHCX) has been live since June 2024; hospital adoption reportedly lags.

**Rules that shape the design**
- Doctors cannot take commissions from labs or pharmacies.
- Sending a prescription to a pharmacy needs the patient's explicit, recorded consent (2020 telemedicine guidelines).
- Online pharmacy rules have been an un-notified draft since 2018; chemists struck nationwide in May 2026.
- Ultrasound has its own law (PCPNDT) with a mandatory form.
- Data protection rules were notified 13 November 2025 with a phased 12–18 month window.
- Connecting to ABDM means sandbox milestones, functional testing and a security audit.
  **[UNCONFIRMED]** one vendor estimates 6–9 months.

---

## 10. Risks the assistant raised (the owner heard them and chose to build first)

1. **Three unfinished products at once.** If the EHR has no clinics, it sends no real orders.
2. **Signing up labs is field work, not software.** Canada is the warning.
3. **Owning the EHR and the network can look non-neutral** unless rules are public and the EHR gets no special treatment.
4. **Rules can shift:** certification time, the incentive, and whether the fee model is acceptable.
5. **The government may extend UHI to lab ordering itself.** Being its on-ramp is the hedge.

Suggested success test for a pilot: labs completing orders every week, and families ordering a second time.

---

## 11. What has been done to this folder

- Created 2026-11-19 with its own git repository on branch `main`. **Nothing is committed.**
- `CLAUDE.md` — rules for this project (separation, product rules, engineering rules).
- `.claude/agents/` — backend, frontend, devops, reviewer, test-suite, copied from the EHR with a project note on top.
- `.claude/skills/clinical-frontend-patterns/` — healthcare UI safety patterns.
- `docs/research/` — five research notes, an index, raw search output.
- `docs/reference/from-ehr/` — the EHR's rules and anti-pattern list, reference only, **kept out of git** because
  they contain EHR development logins.
- `scripts/verify/` — nine check scripts as **templates** (EHR ids, keys and logins removed); they need adapting.
- `scripts/git-hooks/pre-commit` — blocks committing secret files and `datetime.utcnow()`; installed and tested.
- `.claude/settings.local.json` — Claude Code permissions (allows all shell commands, auto mode), kept out of git.
- **No product code, no services, no dependencies.**

---

## 12. Open questions, most important first

1. **Build approach A, and the first-release list in section 6 — yes or no?** (asked, unanswered)
2. How the patient chooses a lab in the first release: pick up front, show a code at any enrolled lab, or both?
3. Where is the family app, what is it built with, and how far along is it?
4. Re-confirm "track all records" = the family seeing their own history.
5. Which city first? (Needed before talking to labs; not needed to build.)
6. A working name for the network (the folder name `abha_connection` is a placeholder).
7. Lawyer's view on the per-order fee.
8. Whether the incentive runs past September 2026 (check abdm.gov.in/DHIS).
9. Whether lab ordering is on UHI yet, and the real ABDM certification timeline.

---

## 13. What happens next

1. The owner answers question 1 (and ideally 2).
2. The assistant sizes the work and writes the design document in
   `docs/superpowers/specs/YYYY-MM-DD-lab-order-network-design.md`: intent, goals, non-goals, constraints, the
   approaches considered and the one chosen, what the owner decided, what is left to the builder.
3. A fresh reviewer reads the design as a builder would; the owner gets one round of questions at most.
4. **The owner approves the design.** Nothing is built before that.
5. A build plan is written, then building starts, one piece at a time, each checked independently.

---

## 14. How the owner likes to work

- Plain language, answer first, short. Not a specialist in Indian health regulation; explain terms in a few words.
- Wants the assistant's **opinion and a recommendation**, not a menu.
- One question at a time. Decides quickly.
- Thinks in terms of the business and the ecosystem first, the software second.
- Wants evidence before "done": tested, with the command and the result shown.
- Commit only when asked. Ask before granting any permission or access that was not explicitly approved.
- Use realistic fictional people and organisations in tests. Never real patient data.
