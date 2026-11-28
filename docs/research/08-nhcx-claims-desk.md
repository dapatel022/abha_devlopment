# A claims desk over NHCX for small and mid-size hospitals: should we build it, and how?

> Research note, written 2026-11-28. Research only: no account was used, nothing was signed up for or submitted, and
> no code was changed.
> **The question:** should Rajipo Health Exchange offer a "claims desk" over the National Health Claims Exchange (NHCX)
> for clinics and hospitals of about 1 to 100 beds? The desk would cover policy checks, pre-authorisation, claims with
> documents, insurer queries, settlement tracking, and PM-JAY and state-scheme claims. If yes, how?
> **How it was read:** the ABDM developer portal publishes its whole content as one file (`docs.abdm.gov.in/llms-full.txt`,
> 6 MB). Its NHCX section is about 23,400 lines (portal pages `/docs/nhcx/v1/...`), and I read the overview, protocol,
> onboarding, roles, go-live, security, governance, PM-JAY and FHIR chapters. I also read the NRCeS FHIR guide's NHCX
> profile list, NHA's DHIS Corrigendum 7 (the PDF itself), a NATHEALTH/NHA report on NHCX (PDF), and news, vendor and
> law-firm pages for adoption, market and legal points.
> **Warning about sources:**
> - The ABDM portal (the same one research note 06 used) says its request and response shapes are unconfirmed unless a
>   page says it was run against the sandbox. In the NHCX section only one chapter says that: "PMJAY sandbox run".
> - Almost every adoption figure after July 2024 comes from vendors or the press, not from NHA or IRDAI.
> - PIB and IRDAI pages refused automated reading (see §10).
>
> Labels used below: **[NHA doc]** = ABDM/NHA portal or NHA PDF; **[primary]** = the regulator's or government's own
> document; **[press]** = news; **[vendor]** = a company selling in this market; **[unverified]** = not checked against
> a primary source.

---

## 1. Answer

**Yes, but as a second product line. Start it after the lab network's ABDM work (plan 06), and only once NHA, a
lawyer and the owner have each answered a short list of questions.**

1. **The need is real.**
   - Hospitals wait 20 to 46 days for claim money [NHA doc: NATHEALTH/NHA report].
   - More than half of the policyholders who claimed in the last three years report a rejection or a part-payment
     [press: LocalCircles survey].
   - Processing costs about ₹500 a claim [NHA doc].
   - NHA has said it will not build hospital screens. It expects private software to do that, the way payment apps sit
     on UPI [NHA doc].
2. **Small hospitals are the least served.** Most private hospitals in the government schemes have fewer than 100 beds
   [press: Accion], and the NHA report says smaller providers often lack the technology to connect to NHCX.
3. **The exchange already makes what payers say they lack.** Lab results go out as structured values, not scans. The
   NHCX documents say a test sent as separate values can be checked by machine and a scan cannot. Its working pattern
   also maps onto NHCX almost one to one: a request goes out, the answer comes back later on a callback, consent is
   recorded per order, and records are append-only.
4. **NHCX is not a shortcut, for three reasons.**
   - Production access first needs **ABDM Milestone 1 live in production**. That includes ABHA creation through
     Aadhaar, a WASA security audit and a committee demo.
   - **Every hospital needs its own HFR ID and its own participant code**, confirmed by a one-time passcode (OTP) sent
     to the hospital's own registered phone.
   - **Insurers have joined unevenly and nothing compels them.** In July 2024, 34 insurers and TPAs were live. No
     official later count or claims share was found.
5. **PM-JAY is the biggest prize and the hardest track.** It requires fingerprint, iris and face checks, encrypted
   Aadhaar in transit, a PM-JAY team demo, and a manual mapping by NHA for each hospital. Some of this sits uneasily
   with our rule "never store Aadhaar numbers".
6. **Charging hospitals breaks design §9.1 ("clinics never pay").** The owner must decide whether a claims-desk
   subscription that is separate from orders is acceptable. A lawyer must confirm two things: the fee model, and that
   acting for hospitals is not a role IRDAI regulates.
7. **Recommended path.**
   - Build only the parts that need no sandbox, in one self-contained module: JWE sealing, FHIR claim bundles, a local
     stand-in for NHCX, and the case tracker.
   - Send the NHA questions in §9 now.
   - Pick a pilot only after NHA confirms that one platform may run participants for many independent hospitals.

---

## 2. How NHCX works

### 2.1 The shape, in plain words

- **One road between hospitals and payers** [NHA doc]. A hospital connects once, an insurer connects once, and either
  can then reach the other. NHA runs the exchange as "the referee". The message format is FHIR with NRCeS profiles,
  agreed with IRDAI.
- **It is "data blind"** [NHA doc]. Each message is a sealed letter inside an addressed envelope:
  - The exchange reads only the envelope (sender, recipient, conversation id, workflow step, status, time) and logs it.
  - The letter (a FHIR bundle) is encrypted with the recipient's public key, so even NHCX cannot read it.
- **Every step is asynchronous.** The call answers `202 Accepted` (meaning queued, not decided). The answer arrives later
  as a POST to our callback address. NHCX retries delivery up to 5 times. After that it reports the failure on our
  `/v1/error` callback, and without that endpoint "a request that died looks exactly like one still under review"
  [NHA doc].
- **Separate from the health-records gateway (HIE-CM),** but it uses the **same ABDM client ID and secret** for its
  session token [NHA doc]. Note 06 described HIE-CM.
- **There can be several NHCX instances that relay to each other.** Addresses look like `1000004446@hcx`; the part after
  `@` names the instance [NHA doc].

### 2.2 Roles

| Role | Code | Who | What it may do |
|---|---|---|---|
| `provider` | 10001 | A hospital or clinic, vouched for by its **HFR ID** | Send eligibility, pre-auth and claims; receive answers, queries and payment notices; search **its own** cases |
| `payer` | 10002 | An insurer, vouched for by its IRDAI ID | Answer all of the above; send payment notices |
| `agency.tpa` | 10003 | A third-party administrator acting for an insurer | Behaves as a payer |
| `agency.regulator`, `research`, `member.isnp`, `agency.sponsor`, `HIE` | 10004–10008 | IRDAI, researchers, insurance marketplaces, scheme owners (e.g. NHA for PM-JAY), other exchanges | Specified, but "only four role codes are live in practice": provider, payer, TPA and patient app [NHA doc] |
| Patient app | 10009 | A PHR app | Subscribe to a patient's claim notifications (by ABHA) |

**There is no "intermediary" or "technology service provider" role** [NHA doc]. Software acts *as* the provider's
participant. One sentence in the docs matters most for us: "A hospital group creates one participant per facility,
each with its own HFR ID, using the same credentials." Whether an *independent* platform may do the same for many
*unrelated* hospitals is not stated; see §3.

### 2.3 The registries

- **Participant registry** [NHA doc]:
  - Each participant has a code (`…@hcx`), roles, a mobile number (checked against HFR), an encryption certificate, a
    callback URL and optional bank details (`payment_details`, a UPI ID or an account number with IFSC).
  - Only `Active` participants can send or receive.
  - `/fetch/participants/list` finds payers; `/fetch/certs` gets a participant's public key.
- **Policy registry** [NHA doc]:
  - `/participant/get/policies` finds a patient's policies by **ABHA number, member ID or mobile number**.
  - Each policy names the **payer** and the **processor**, which is the TPA if there is one. Every claim message is
    addressed to the processor.
  - Insurers link ABHA numbers to policies when they issue them (payer use case C1).

### 2.4 One cashless case, step by step (private insurer track)

| # | Step | Call (provider sends) | Callback (provider receives) | FHIR inside | Workflow codes |
|---|---|---|---|---|---|
| A1–A4 | Find the payer, the policy and the payer's public key; get a session token | `/fetch/participants/list`, `/participant/get/policies`, `/fetch/certs`, `/get/session` | none (synchronous) | — | — |
| B1 | **Coverage eligibility**: is the policy in force, how much cover is left, which documents are needed. One endpoint, four purposes: discovery, validation, benefits, auth-requirements | `/v1/coverageeligibility/check` | `/v1/coverageeligibility/on_check` | CoverageEligibilityRequest → CoverageEligibilityResponse (in bundles) | — |
| B2 | **Insurance plan**: covered treatments, rates, required documents, questionnaires. Cache it and keep versions | `/v1/insuranceplan/request` | `…/on_request` | Task → InsurancePlanBundle | — |
| B3 | **Pre-authorisation**, plus resubmission, enhancement and query answers (same bundle; only the workflow code differs) | `/v1/preauth/submit` | `/v1/preauth/on_submit` (acknowledgement with the payer's case number, then the decision) | Claim with `use = preauthorization` → ClaimResponse | 12, 121, 13, 131, 19 (payer replies 20–24, 231, 241) |
| B4 | **Answer an insurer query.** A private insurer asks through Communication | hosts `/v1/communication/request`, answers on `/v1/communication/on_request` | — | CommunicationRequest → Communication | 24, 241, 27 |
| B5 | **Claim** at discharge: final bill, discharge summary, itemised items. The amount may not exceed the approval | `/v1/claim/submit` | `/v1/claim/on_submit` | Claim with `use = claim` → ClaimResponse | 15, 161, 14 (payer replies 25–29, 291) |
| B7 | **Payment notice.** Up to 3 notices (initiated, processed, settled with the bank's UTR); each must be acknowledged | hosts `/v1/paymentnotice/request`, answers on `/v1/paymentnotice/on_request` | — | PaymentNotice / PaymentReconciliation (Task bundle) | 30, 31, 33; acknowledged on 17 (PM-JAY) or 30 |
| B8 | **Reprocess** (appeal a rejection, with a supporting document), **shortfall** (ask for the rest of a part-payment) or **cancel** a pre-auth | `/v1/task/submit` | `/v1/task/on_submit` | Task | 36 / 37, PC01 / PC02 |
| A5 / B6 | **Status and search** of our own cases | `/v1/status`; search endpoint **disputed** in the sources (`/claim/search` vs `/v1/search/submit`) | `/v1/on_status`, `…/on_search` | Task | — |

The provider's sandbox exit checklist has **13 use cases**: the rows above, the patient-app subscription excluded
[NHA doc].

**Documents** [NHA doc]:
- Each supporting-info entry carries one file inline (2 MB each, 20 MB per claim bundle) or a reference to a
  structured record in the same bundle.
- Categories `DIA` (diagnostic), `HDS` (discharge summary), `CD` and `INF` *take a structured record*. `POI`, `POA`,
  `DOB`, `MB` (itemised bills) and the like take an attachment.
- Insurance-plan answers can exceed 20 MB; size the system for 25 MB.

**Coding** [NHA doc, from the sample claim]:
- ICD-10 diagnoses (`http://hl7.org/fhir/sid/icd-10`).
- SNOMED CT for the care type and specialty.
- Package or procedure codes exactly as the payer's plan writes them, "character for character, including the
  plan's own misspellings".
- The practitioner by HPR ID (HPID/HPIN).
- The hospital's HFR ID, which must equal the registry ID on the sender's participant record.
- Timestamps with `+05:30`: "UTC fails validation". The FAQ contradicts this, an open point.

**The FHIR profiles** (NRCeS FHIR IG for ABDM 6.5.0, generated 2025-05-08; 17 NHCX profiles):
- Bundles: ClaimBundle, ClaimResponseBundle, CoverageEligibilityRequestBundle, CoverageEligibilityResponseBundle,
  InsurancePlanBundle, TaskBundle.
- Resources: Claim, ClaimResponse, Communication, CommunicationRequest, Coverage, CoverageEligibilityRequest,
  CoverageEligibilityResponse, InsurancePlan, PaymentNotice, PaymentReconciliation, Task.
- Everything travels as one Bundle of type `collection`.

### 2.5 What PM-JAY changes

The endpoints are the same, but the rules are stricter [NHA doc]:

- **Today, PM-JAY claims go through NHA's own portal**, TMS 2.0, whether or not the hospital has an HMIS. On NHCX, "a
  hospital running an ABDM-enabled HMIS integrated with NHCX can operate PMJAY workflows entirely within its own
  system, with no mandatory portal usage".
- **The plan is the scheme's package master** for that hospital: specialities, packages, rates, standard treatment
  guidelines (STG) and questionnaires. It is often over 20 MB.
  - Refresh it weekly (the scenario sheet says every 15 days) and keep versions.
  - "An outdated tariff version causes a rate mismatch and automatic claim rejection".
- **Biometric checks of the patient** are needed at registration, pre-auth, every repeat session and discharge.
  - All three methods must be built: fingerprint, iris and face.
  - They run through an **ABDM biometric API, not NHCX**, and send the **Aadhaar number encrypted**.
  - A check gives a 30-minute token.
  - Where a check is impossible, an "Aadhaar exemption consent" signed by the patient and a hospital representative
    stands in.
- **Supporting information must be structured.** "Sending scanned documents is not sufficient".
- **Queries come on the case itself**, not through Communication.
- **The scheme rules must be coded**: packages, never line items; fully cashless; four discharge types; leaving against
  advice before surgery is paid at a daily rate; repeat treatments 24 hours apart; and so on.
- **Going live is a switch NHA flips by hand.** The hospital raises a ticket with its PM-JAY hospital ID, its HEM ID and
  its new NHCX participant code. After the mapping, new cases go through the HMIS; cases already open finish in TMS.
- **Status in 2026:**
  - NHA named a "first cohort of NHCX–PM-JAY Early Integrators" on 6–7 March 2026 [press].
  - One vendor says no official source shows PM-JAY claims moved to NHCX in production; the two systems coexist
    [vendor, unverified].
  - The docs' "PMJAY sandbox run" chapter records a full case run against a State Health Agency payer in the sandbox
    [NHA doc, run].

### 2.6 Security: sealing and signing

- **Message sealing (JWE)** [NHA doc]:
  - Algorithms: `alg: RSA-OAEP-256`, `enc: A256GCM`.
  - The `x-hcx-*` fields are **inside the JWE protected header**, not HTTP headers: sender code, recipient code,
    `api_call_id`, `request_id`, `correlation_id`, `workflow_id`, `timestamp`, `status`, and the patient's ABHA number
    as `x-hcx-ben-abha-id`.
  - The header is authenticated data, so changing it breaks the seal.
  - Body on the wire: `{"payload": "<5-part JWE>"}`.
  - Keys: an RSA-2048 key pair with a self-signed X.509 certificate, rotated yearly.
  - Libraries the docs name for Python: `jwcrypto`.
- **API tokens** [NHA doc]:
  - Ours: HS256-signed with our client secret.
  - The exchange's calls to us: RS256, signed by NHA. **NHA's public key for checking them is not published**, so
    "every integration built from these documents has shipped with signature checking disabled". This is the same gap
    note 06 found for HIE-CM.
  - Until we get the key: allow only NHCX's three source IP addresses and require HTTPS with TLS 1.2 or newer.
  - The callback must be a domain name (no IP address, no port), **hosted in India**.
- **Audit** [NHA doc]:
  - "Every event in the claims flow must be digitally signed and logged", append-only, and the trail must be available
    to the customer.
  - Retention is "by the law of the land" (no number given).
  - Each participant must run a **nodal grievance body**, with contacts published in the registry.
- **Rate limits:** not published. Repeated bursts are grounds for involuntary removal [NHA doc].
- **NHA publishes an optional open-source "NHCX Adapter"** (Docker image `ghcr.io/nha-in/nhcx-adapter`). It does the
  token, certificates, sealing and callbacks. It does **not** build or validate bundles, queue, retry or hold any
  business logic [NHA doc]. Consequence: **the protocol layer is free and is not a moat.** The value is in the case
  work above it.

### 2.7 Onboarding and certification (provider), in order

1. **HFR ID** for the facility, with a mobile number the hospital controls [NHA doc].
2. **ABDM sandbox credentials**, then **Milestone 1** [NHA doc]:
   - M1 means ABHA creation through Aadhaar or a driving licence, plus ABHA verification.
   - NHA expects M1 to be **live in production** before NHCX production. The path: M1 functional tests, **WASA**
     security audit, **HTC demo**, M1 go-live. "The same client ID gives you NHCX production access, so the audit comes
     before NHCX production."
3. **NHCX sandbox:**
   - Register the same client ID at `sandbox.abdm.gov.in/sandbox/v3/sandbox-registration`. NHCX roles are attached to
     the client.
   - Create the participant in one call (in the sandbox, the registry ID is our client ID) and register a certificate
     and callback URL.
   - Test against the **dummy payer `1000003538@hcx`**. Approve, reject and query are triggered by an "action call".
4. **Leave the sandbox:**
   - Run all 13 checklist use cases.
   - Email sample bundles to `hcx.integration@nha.gov.in` for NRCeS validation.
   - Give an internal demo, then the **HTC demo** to NRCeS, IRDAI, TCS and NHA.
   - PM-JAY adds a **PM-JAY team demo + WASA + exit form**.
   - **STQC or CERT-In** review "can" be required ("plan for it").
   - The sandbox completion certificate is valid for an unstated period.
5. **Production:**
   - NHA adds the provider role to the M1 production client.
   - Create the participant with the **real HFR ID and the mobile number exactly as HFR holds it**. An **OTP goes to
     that phone**; confirm it.
   - Update the certificate and callback; a **second OTP**.
   - Pilot on a few real cases.
6. **Time:** "reviews have no fixed turnaround time" [NHA doc]. Note 06 cites a vendor's 6–9 months for ABDM
   certification [unverified].

---

## 3. Acting for many providers

**What the documents allow:**
- One set of ABDM credentials can create **many participants**, one per HFR ID: "A hospital group creates one
  participant per facility, each with its own HFR ID, using the same credentials" [NHA doc].
- Each participant has its own code, certificate and callback URL. Our one callback server could serve all of them
  and route by `x-hcx-recipient_code`, but that routing is our inference, not a documented pattern.
- The NHCX Adapter assumes one participant per running instance.
- The PM-JAY chapter speaks of "the integrator" sharing the participant ID, client ID and registry ID with NHA, and
  receiving production keys that "also serve for processing private insurer claims". So NHA expects software companies
  to be the ones integrating.

**What the documents do not say:**
- Whether an **independent technology company** may hold participant codes for **many unrelated hospitals** under its
  own client ID. Every example is "a hospital" or "a hospital group".
- **Who "signs".** There is no per-message signature by the hospital. The JWE is sealed with the *recipient's* key, and
  our token is signed with our client secret. The binding act is the **production OTP to the hospital's HFR-registered
  phone**, at creation and at every certificate or address change. In practice the hospital must be present and agree
  each time. That is a safeguard, and also onboarding friction.
- Whether NHA wants a **letter of authorisation** from each hospital, or a data-processing agreement.
- Whether "Every event … must be digitally signed" means an extra signature we must add, and with whose key.
- Whose ABDM M1 must be live: ours as the platform, or the hospital's. Most small hospitals have no M1 software of
  their own, so it would be ours.

**What to ask NHA:** questions 14–19 in §9. Until NHA answers, design for **one participant per hospital, each with
its own key pair, created only with the hospital's OTP**. This is also the most neutral design: each hospital's
identity on the network is its own, and it can leave and take its participant code to another vendor. Whether a code
can be moved to another vendor's client is a question for NHA (question 16).

---

## 4. Market and pain points

| Fact | Number | Source |
|---|---|---|
| Health claims handled, FY 2023-24 | about **3.26 crore**; 2.69 crore settled (**82.46%**); average paid **₹31,086** | NATHEALTH/NHA report, citing IRDAI [NHA doc, secondary to IRDAI] |
| Paid by cashless settlement | about **₹55,235 crore = 66.17%** of claims settled | same |
| FY 2024-25 | "over 32.6 million claims … payouts exceeding ₹94,000 crore" | Accion, Feb 2026 [press]. **Note:** the claim count is the same as the FY24 figure above; possibly mislabelled [unverified] |
| Settlement time for hospitals | **20–46 days** on average; "30 to 45 days" elsewhere in the same report | NATHEALTH/NHA report [NHA doc] |
| Cost to process a claim | about **₹500 per claim** | same |
| Policyholders with a rejection or part-payment | **over 50%** of those who claimed in the last 3 years (100,000+ responses) | LocalCircles, Jan 2025, via Business Today [press] |
| Rejected or unhappy claimants given no clear reason | **73%** (up from 53% in 2023) | Policybazaar consumer survey, 2026 [vendor] |
| Patients delayed at discharge by claim processing | **5 in 10** | Pristyn Care survey, 2024 [press/vendor] |
| Hospitals offering cashless | **49%** of hospitals in India | an IRDAI report, via a search summary [unverified] |
| Who serves scheme patients | private hospitals are **46%** of empanelled facilities and **54%** of hospitalisations; **most have fewer than 100 beds** | Accion, Feb 2026 [press] |
| Hospitals' working-capital gap | wait **45–270 days**; overdrafts at **14–24%** a year | a startup listing on a UP government site [unverified] |
| Hospitals vs insurers | AHPI (about 15,200 member hospitals) threatened to suspend cashless for Bajaj Allianz and Care Health (Aug 2025) and Star Health (Sep 2025) over tariffs, deductions and delays | Business Today, Aug–Sep 2025 [press] |
| Insurers' time limits | cashless decision **within 1 hour**; final discharge authorisation **within 3 hours**; extra hospital charges from a delay paid by the insurer from shareholders' funds; aim for **100% cashless**; systems by **31 July 2024** | IRDAI Master Circular on Health Insurance, 29 May 2024, via Business Today [press; primary not read] |
| Did that help? | respondents said the 1-hour rule had "very limited impact on the ground" | LocalCircles, Jan 2025 [press] |

**Hospital pain, in their own words** (NATHEALTH/NHA report, from Max, Fortis, Apollo, Jupiter, Narayana and others):
- Every insurer has its own forms and documents.
- Deductions come with no breakdown.
- Claim status is hard to track.
- Reconciling hundreds of claims a month is manual.
- Delays "can be catastrophic" for smaller hospitals' salaries and supplies.

Insurers' side of the same story: many hospital submissions are incomplete. "Fully coded claims could be settled within
48 hours" if the hospital's data is complete [NHA doc].

**NHCX adoption: what is and is not known**

- **Live since June 2024.** HDFC Ergo processed the first claim [press, via Wikipedia].
- **July 2024: 34 insurers and TPAs live, about 300 hospitals "ramping up"** [PIB, via secondary sources; PIB refused
  reading].
- **No mandate.**
  - IRDAI's 8 June 2023 circular "advised" insurers and TPAs "to test and adopt" NHCX [vendor quoting IRDAI;
    primary 404].
  - The 29 May 2024 Master Circular says insurers "may endeavor to" onboard hospitals [vendor quoting].
  - An IRDAI advisory sub-committee on 28 August 2026 "considered measures to encourage insurers and hospitals to
    on-board onto NHCX", including possible incentives. These were deliberations, not rules [press: TaxGuru, quoting
    IRDAI's release].
- **2026 claims of "160 integrators and 12,600+ hospitals onboarded"** (May 2026) come from a vendor page that no
  longer loads [unverified].
- **Claims share:** **no official figure for the share of claims that go through NHCX was found.**
  - For comparison, the private network **IHX** says it handles **over 40% of India's cashless claims** (about 10
    million transactions a year, about 30,000 hospitals, more than 30 insurers) [company claim, press, April 2025].
  - The incumbent "exchange" in practice is therefore private, now owned by Perfios.
- **Government money:** DHIS Corrigendum 7 (9 April 2026, effective **April–September 2026**) pays:
  - for every **PM-JAY claim filed in FHIR through NHCX**, linked to an ABHA address: **₹200 or 10% of the claim,
    whichever is lower, to the hospital**, and **₹10 to the software company** whose software raised it;
  - with each capped at **₹1 crore**;
  - only from the month after a valid **WASA** report, and only for software that is **ABDM v3 compliant for M1–M3**
    from July 2026 [primary, read].
  - **No later corrigendum was found**, so it is unknown whether this continues after September 2026.

**What this means for us:**
- The pain is large and mostly falls on small and mid-size hospitals.
- NHCX is the government's chosen road, but traffic on it is unproven.
- A product that only speaks NHCX depends on which payers are actually live. The desk must also **track cases that
  run outside NHCX** (payer portals, email, TMS) or it will be empty in most small hospitals.

---

## 5. Competitors and prices

No public per-claim price for Indian hospital claims work was found. Prices are quoted per bed, per month, per year, or
"on discussion".

| Type | Examples | What they do | Price seen |
|---|---|---|---|
| **HMIS with a TPA/insurance module** | Healthray, Ezovion, MocDoc, Nice HMS, Hodo, MediXcel, KareXpert (list not exhaustive) | Billing plus a TPA desk inside the hospital system; some advertise NHCX or PM-JAY integration | Insurance/TPA module **₹20,000–60,000 a year**, **+₹1–3 lakh** for "NHCX digital claims" (25–100-bed hospitals) [vendor blog: onecity]. Whole HMIS **₹5,000–20,000 a month** [vendor blog: adrine]; **₹99 per bed per month** incl. RCM [vendor: curenearme] |
| **NHCX integration services** | Nirmitee, Dreamsoft4u, Deployit, Nice HMS | Build NHCX into someone else's HMIS | Project fees, not published [vendor] |
| **Outsourced TPA desks** | I&D Hospital Solution (20–50-bed hospitals and nursing homes), TPAGenie ("AI insurance desk", 50+ beds, Chennai, Mumbai, Bengaluru, Hyderabad, Lucknow; says it is "not a TPA, insurer, or insurance intermediary") | People plus software to run pre-auth, queries, follow-up and write-off recovery | Not published. I&D lists models: monthly retainer, volume slab, hybrid, and **percentage of recovered money**, which it describes but cautions against [vendor] |
| **Claims software + hospital financing** | Care.fi ($8 M raised; AI claim checks plus NBFC lending against insurance receivables; "fees charged transparently to hospitals"), ClaimBuddy ($8 M total; 250+ hospitals, April 2024), HealthCRED ($1.2 M seed; working capital against cashless receivables), DigiSparsh (bill discounting) | Make the claim cleaner, then lend against it | Interest and fees, not published [press] |
| **Private claims network** | IHX (Perfios, since April 2025) | Hospital-to-insurer claims exchange | Not published; claims over 40% of cashless claims [company claim] |
| **TPAs (insurer side)** | Medi Assist (40,000+ hospitals, about 1 million claims a month), Heritage, Paramount, etc. | Process claims *for insurers*; may not charge hospitals or patients [IRDAI TPA rules, via search] | Paid by insurers |
| **Government portal** | PM-JAY TMS 2.0 | Free portal for empanelled hospitals | Free; NHA wants HMIS-based NHCX to replace the portal over time |
| **NHA's NHCX Adapter** | `ghcr.io/nha-in/nhcx-adapter` | Protocol plumbing only | Free, open source |

**Where we could fit:**
- **The gap:** a **cheap, web-first desk for the 1–50-bed hospital or nursing home that has no NHCX-capable HMIS.**
  It would cover cashless and scheme cases, and the claim documents would come in as structured data from the labs and
  imaging centres on our network. Nobody advertises this with lab data built in.
- **The danger:** the HMIS vendors already sell to these hospitals, the protocol is free, and IHX holds the private
  network.

---

## 6. Legal and regulatory

Every row below needs a healthcare and insurance lawyer. None of this is legal advice.

| # | Issue | What the research found | Question for the lawyer |
|---|---|---|---|
| L-1 | **Are we an "insurance intermediary"?** | The Sabka Bima Sabki Raksha (Amendment of Insurance Laws) Act 2025 (assent 20 Dec 2025; in force from a date the Government notifies) **rewrites the "insurance intermediary" definition to be "more inclusive"**. Anyone acting as one needs IRDAI registration. The new "insurance business" wording lets the Government notify "ancillary services" later [law-firm summaries; Act text not read]. TPAs are engaged *by insurers* and may not charge hospitals or patients. TPAGenie says publicly it is "not a TPA, insurer, or insurance intermediary" [vendor]. | Does software that prepares and sends claims **for a hospital**, never for an insurer, fall in the new definition, or in any notified "ancillary service"? Is the answer different if our staff (not just software) answer insurer queries? |
| L-2 | **Fee models** | Fees "expressed as a percentage of the claim" are listed among breaches of claim norms by insurers or brokers [press summary of IRDAI findings, unverified]. A percentage fee also rewards inflating claims. | **Percentage of the claim or of the recovered amount: allowed for a hospital-side software company?** (Flagged: treat as NO until the lawyer says yes.) Is a flat fee per claim, or per facility per month, safe? Is GST treatment different? |
| L-3 | **Charging hospitals vs the "no money to doctors" rule** | Design §9.1: clinics and clinic software never pay; "paying them per order is a banned commission". A claims-desk fee runs the other way (hospital pays us), but it must never be discounted or waived in return for sending orders to particular labs. | Is a hospital subscription for claims work, kept apart from order routing, free of any referral or inducement problem under the NMC rules? Can a lab-paid network also sell services to the hospitals that send it orders? |
| L-4 | **Consent to share health data with insurers (DPDP)** | DPDP Act 2023 + Rules (notified 13 Nov 2025; phased in over 12–18 months). Commentators say consent for treatment does **not** cover disclosing a report to an insurer; it needs specific, itemised consent. The hospital is the data fiduciary; vendors are data processors and the hospital stays liable [law-firm notes, unverified against the Rules text]. | Who must take the patient's consent for each claim (the hospital, as fiduciary)? What must the notice say? Can a lab report the patient agreed to send to *their doctor* be reused in the hospital's claim? What contract do we need with each hospital (data-processing agreement)? Does any "legitimate use" cover PM-JAY (a state benefit)? |
| L-5 | **Aadhaar** | PM-JAY biometrics send the **encrypted Aadhaar number** through ABDM's biometric API. The private-insurer payload expects an `ADN` (Aadhaar number) identifier on the Patient. NHCX guidelines expect provider systems to support Aadhaar eKYC [NHA doc]. Product rule 7: **never store Aadhaar numbers**. | May we pass an Aadhaar number (or its ciphertext) through our system without storing it? Do we need to be an Aadhaar authentication user (AUA/KUA) or ride on ABDM's? Can we refuse the `ADN` identifier and send ABHA only? |
| L-6 | **Neutrality and steering** | The desk would see which patient has which insurer, and which hospitals are slow or fast to be paid. | Confirm in writing that we will never sell, share or use this to rank, steer or advertise (insurers, hospitals, labs, financiers), and that aggregate statistics need per-hospital agreement. |
| L-7 | **Receivables financing tie-ups** | Care.fi, HealthCRED and DigiSparsh lend against approved claims [press]. | Would referring hospitals to a lender for a fee make us a lending agent (RBI rules)? Treat as out of scope unless the lawyer clears it. |
| L-8 | **PM-JAY empanelment rules** | Hospitals sign scheme agreements with State Health Agencies; data leaves only through NHA systems today. | Do state scheme agreements allow a hospital to use a third-party platform to raise PM-JAY claims? Are there state rules on outsourcing the "Arogya Mitra" desk? |
| L-9 | **Liability** | A wrong code or a missed deadline loses the hospital money. | Limitation of liability; who signs the clinical content (always the hospital's doctor, never us). |

---

## 7. Proposed product (for discussion; nothing here is decided)

### 7.1 What the claims desk would do

- **A case for every insured admission or day-care visit:**
  - patient (ABHA preferred, member ID or mobile as fallback), policy, payer and processor;
  - the case's state, built from NHCX callbacks: approved, part-approved, query pending, rejected, cancelled, settled.
- **Eligibility in one click** (B1), with the plan's required documents turned into a checklist (B2, versioned).
- **Pre-auth builder** (B3):
  - Fields are driven by the payer's plan.
  - Package codes are picked from the plan, never typed.
  - A completeness check runs before sending.
  - Enhancement and resubmission are on the same case.
- **Query inbox with a timer:**
  - It shows the payer's own sentence and the documents asked for.
  - It replies on the same case.
  - PM-JAY queries arrive on the case, private queries through Communication; the desk hides that difference.
- **Discharge and claim** (B5): final bill items, discharge summary, a check against the approved amount.
- **Payments:** notices 30, 31 and 33 with the UTR, deductions and tax shown item by item, acknowledged automatically,
  then a reconciliation view.
- **Appeal and shortfall** (B8) with the deadline shown. PM-JAY allows one appeal only.
- **Cases outside NHCX:** the same case screen tracks claims sent by portal, email or TMS (by hand). Most payers are not
  yet live on NHCX, so this is required, not optional.
- **PM-JAY track (later):** package master, STG questionnaires, biometric capture through ABDM (all three methods),
  exemption consent, cyclic sessions, the four discharge types.
- **Never:** clinical decisions, coding the diagnosis for the doctor, holding money, or talking to the patient about
  which insurer to choose.

### 7.2 What the exchange already has that a claim needs

| Exchange data (built) | Where it goes in a claim |
|---|---|
| Lab orders (what was asked, by which doctor, when) | ServiceRequest / supporting information; proves a test was ordered for this case |
| **Lab results as structured values with LOINC codes**, report PDFs, corrections and withdrawals | `supportingInfo` category **DIA**, as a reference to a structured DiagnosticReport (accepted as "structured"; PM-JAY *requires* structured). The PDF can go as an attachment. A withdrawn report must never go out (we already track withdrawal) |
| Imaging reports (planned) | DIA as well |
| Price snapshot per order | Line items on the bill, with diagnostics priced as the patient was told |
| Doctor's HPR ID, facility's HFR ID (members verified against registries) | `careTeam` practitioner (HPID/HPIN), provider Organization (NPI = HFR ID) |
| ABHA number, stored protected (digest + encrypted + mask) | `x-hcx-ben-abha-id`, Patient identifier, policy lookup by ABHA |
| Per-order patient agreement, recorded | Not enough: a **new, separate consent per claim** is needed for sharing with an insurer (L-4) |
| Append-only records, outbox, timers on the database clock, signed webhooks, Idempotency-Key | NHCX's own needs: append-only signed audit, callbacks that may arrive twice or out of order, and redelivery |
| Two doors (API + web pages) | Same here |

### 7.3 New data and work the exchange does not have

- **Policy data:** payer code, processor code, member ID, policy number, product, wallet.
- **Admission data:** admission and discharge dates and type, ward tier, length of stay.
- **Coding:** **ICD-10** diagnoses, procedures, and payer or PM-JAY **package codes** taken from the plan.
- **Clinical documents:** structured **discharge summary** (HDS), operation notes, implant invoices.
- **Billing documents:** the **itemised final bill** (MB).
- **Identity documents:** POI, POA, plus the PM-JAY exemption consent.
- **Payer reference data:** the **insurance plan / package master** per payer per hospital (20 MB+, versioned).
- **Hospital bank details** (participant `payment_details`; held by NHCX, not us).
- **NHCX participant records** per hospital, including key pairs: one per participant, kept in a key store and never in
  the database in clear.
- **Case state machine, correlation store, raw callback store, error inbox.**
- **The NHCX protocol layer:** our own, or NHA's adapter (one adapter per participant does not scale to hundreds of
  hospitals; ask NHA, question 15).

**Scope warning.** Everything in this list except coding and documents is what an HMIS already holds. The desk must
**import** admissions and bills (an API from the hospital's HMIS, or a short entry form for hospitals with none) and
must not grow into an HMIS.

### 7.4 Both doors

- **API door** (for HMIS and EHR vendors, including the owner's EHR as an ordinary customer):
  - "Send this case": we build, seal, send, track and call back with signed webhooks, the same pattern as orders.
  - The vendor keeps its screens; we take the protocol, the plan cache, completeness checks and PM-JAY rules.
  - **Open question (NHA and DHIS):** whose participant is it, and who is the "digital solution company" for the
    incentive?
- **Web door** (for the 1–50-bed hospital with no capable HMIS):
  - Case list, case page, query inbox, payments view.
  - Staff accounts reuse members, staff invites and roles.
  - The doctor signs clinical content in their own account.

### 7.5 Who pays: options, each with its risk (no decision)

| Option | How | Risk |
|---|---|---|
| A. Hospital subscription | Per facility per month, tiered by beds, unlimited cases | **Breaks §9.1 "clinics never pay"** (owner decision); must be fully separate from orders (L-3). Small hospitals are price-sensitive (HMIS TPA modules run ₹20k–60k a year) |
| B. Flat fee per case | Fixed ₹ per pre-auth or claim, whatever its value | Lawyer (L-2); still a hospital paying (L-3). Simple for tiny hospitals with few cases |
| C. **Percentage of claim or recovery** | % of the amount | **Lawyer question, presumed not allowed**: reported as a breach for brokers; rewards inflating claims; looks like a TPA or claims consultant (L-1) |
| D. Software vendors pay | HMIS/EHR vendors pay for API connectivity | Cleanest for neutrality; may conflict with how NHA counts the "software company" for DHIS; smaller market |
| E. Government incentive | DHIS: ₹10 per PM-JAY NHCX claim to the software company (Apr–Sep 2026), ₹200 or 10% to the hospital | Bonus only; ended or unknown after Sep 2026; needs WASA, v3 M1–M3, and a ₹1 crore cap |
| F. Insurers or TPAs pay | Payer pays per claim received cleanly | **Conflict of interest**: we would be paid by the hospital's counterparty. Not recommended |
| G. Lender referral | Fee from a receivables lender | Lawyer (L-7); conflict; not recommended |

---

## 8. What to build, in order, and what must be settled first

### 8.1 Before any building (start now; long lead times)

| Who | What |
|---|---|
| **Owner** | Decide: a separate product line, after release 1 and plan 06, or not at all. Decide: may hospitals pay (A/B/D), given §9.1? Decide: private-insurer track first, or PM-JAY first (PM-JAY has more small hospitals and DHIS money, but biometrics, Aadhaar and NHA mapping). Decide: which registered product carries NHCX (all 8 slots are used; ticket question 11). |
| **NHA** | Questions 14–25 (§9). The answers to 14 (many independent hospitals) and 17 (which payers are live) decide whether the product exists. |
| **Lawyer** | L-1 to L-9 (§6); L-1, L-2, L-4 and L-5 first. |
| **Market check** | Talk to 5–10 hospitals of 10–50 beds (owner's network): which payers, how many cases a month, what they use now, what they would pay. No figures for this segment were found. |

### 8.2 Build without sandbox access (behind a switch, like `ABDM_ENABLED`)

Build in a separate module (for example `backend/app/claims/`) that the order, result and alert paths never import,
following the plan-07 rule for billing.

1. **JWE library:**
   - Seal and open `RSA-OAEP-256 + A256GCM` with the `x-hcx-*` protected header.
   - Use `jwcrypto` or `joserfc`; never hand-rolled crypto.
   - Tests: round trip; tampered header fails; wrong key fails; double-base64 attachments detected.
2. **Envelope rules:** required fields, `+05:30` timestamps, the correlation and workflow-code table, status values,
   the 30-second receipt.
3. **FHIR claim bundle builder and validator:**
   - ClaimBundle (pre-auth and claim), CoverageEligibilityRequestBundle, TaskBundle, Communication.
   - Validate against the NRCeS 6.5.0 package with the HL7 FHIR validator in tests.
   - First feature: **our lab DiagnosticReports embedded as DIA** (our unique part).
4. **Local stand-in for NHCX:**
   - A fake exchange plus dummy payer: participant list, certificates, policy lookup, 202 then callback, approve /
     reject / query by test control, payment notices 30, 31 and 33, five redeliveries then `/v1/error`, duplicate and
     out-of-order callbacks.
   - It copies the documented sandbox behaviour (dummy payer `1000003538@hcx`), as note 06 proposed for HIE-CM.
5. **Case store and state machine:** correlation IDs, raw callbacks kept before reading, derived state, deadlines
   (1-hour and 3-hour IRDAI timers shown to staff), append-only audit log.
6. **Insurance-plan store:** versioned; 25 MB payloads; the version used is recorded on each submission.
7. **Per-claim insurer consent:** stored like the ABHA agreement. Wording waits for the lawyer.
8. **Key store:** one key pair per participant, yearly rotation, never logged.
9. **Web pages** for the case list and case page, against the stand-in.

### 8.3 After ABDM sandbox access (and after plan 06's M1)

- Register on the NHCX sandbox.
- Create a test participant.
- Run the 13 provider checklist cases against the dummy payer.
- Email bundles for NRCeS validation.
- Internal demo.

### 8.4 After M1 is live in production (WASA + HTC)

- NHCX sandbox exit: HTC demo; STQC/CERT-In if asked; PM-JAY team demo if on that track.
- Production credentials.
- **Pilot with 2–3 friendly hospitals.** Each gives its HFR ID and OTPs.
- Measure: cases, time to decision, queries per case, deductions.

### 8.5 Not before the answers

- Charging anyone.
- Any PM-JAY biometric work (L-5, question 19).
- Any staff-run desk service (L-1).
- Any lender tie-up (L-7).

---

## 9. NHA ticket questions to add (continuing from 13 in note 07)

These sharpen question 8, which asked about labs only.

14. **One platform, many independent hospitals.** Can one technology company's ABDM client ID create and operate
    NHCX provider participants for many *unrelated* hospitals, each with its own HFR ID? The docs mention only "a
    hospital group". What does NHA need from each hospital: a letter of authorisation, a data-processing agreement,
    only the production OTP to its HFR mobile?
15. **Keys and callbacks per participant.** Must each hospital's participant have its own encryption certificate? May
    many participants share one callback base URL, with routing by recipient code? Is the NHCX Adapter meant to run
    once per participant?
16. **Leaving a vendor.** If a hospital moves to another software vendor, can its participant code move to that
    vendor's client ID, or must a new one be created?
17. **Who is live.** Which insurers, TPAs and State Health Agencies are live in NHCX **production** today, and for which
    use cases (eligibility, pre-auth, claim, payment notice)? Is there a published, current list, or does
    `/fetch/participants/list` in production give it?
18. **Milestone 1 for a provider integrator.** Must our M1 be live in production before NHCX production even when we
    act only for hospitals? Is ABHA **creation** (Aadhaar or driving licence) required, or is ABHA verification
    enough? Which of our registered products should carry the NHCX provider milestone?
19. **PM-JAY through a third-party web platform.** Can a web platform (not a hospital's own HMIS) be the
    "ABDM-enabled HMIS" for small empanelled hospitals? Which states' SHAs are on NHCX? What biometric devices (RD
    service) are needed? May the encrypted Aadhaar pass through our servers without being stored? Must private-payer
    bundles carry the `ADN` (Aadhaar number) identifier, or is ABHA enough?
20. **Callback authenticity.** NHCX's public key for checking its RS256 tokens on callbacks, the header they arrive on,
    and the three source IP addresses for production.
21. **Limits and logs.** Rate limits per participant; the audit-log query API; the archival policy; the grievance
    policy and the nodal contact we must publish; the `/v1/error` body schema.
22. **Certification.** Does STQC or CERT-In review apply to a provider integrator? How long is the sandbox completion
    certificate valid?
23. **Incentive.** Does the DHIS NHCX claim incentive (₹200 or 10% to the facility, ₹10 to the software company)
    continue after September 2026? Will it extend to private-insurer claims? How is the software company identified
    when one platform serves many hospitals?
24. **Diagnostics as providers.** Can a diagnostic lab with its own HFR ID submit outpatient diagnostic pre-auths or
    claims through NHCX? Do any payers accept OPD diagnostic claims today?
25. **Search and time limits.** Which endpoint does the sandbox accept for a provider's search of its own claims
    (`/claim/search` or `/v1/search/submit`)? Will NHA publish turnaround-time windows for pre-auth and claim on NHCX?

---

## 10. Sources (all read 2026-11-28 unless marked)

**NHA / ABDM developer portal, NHCX section.** Read from the full export, `https://docs.abdm.gov.in/llms-full.txt`
(6 MB); the page list is from `https://docs.abdm.gov.in/llms.txt`. Chapters relied on:
- Introduction: `https://docs.abdm.gov.in/docs/nhcx/v1/concepts` (and the intro page it opens)
- JWE secure messaging: `https://docs.abdm.gov.in/docs/nhcx/v1/concepts/jwe-status-and-errors`
- `https://docs.abdm.gov.in/docs/nhcx/v1/concepts/nhcx-use-cases`
- `https://docs.abdm.gov.in/docs/nhcx/v1/concepts/pmjay-on-nhcx`
- `https://docs.abdm.gov.in/docs/nhcx/v1/concepts/pmjay-use-cases`
- `https://docs.abdm.gov.in/docs/nhcx/v1/getting-started/get-your-sandbox-credentials`
- `https://docs.abdm.gov.in/docs/nhcx/v1/getting-started/creating-and-updating-a-participant`
- `https://docs.abdm.gov.in/docs/nhcx/v1/getting-started/building-and-sending-a-jwe`
- `https://docs.abdm.gov.in/docs/nhcx/v1/getting-started/nhcx-adapter`
- `https://docs.abdm.gov.in/docs/nhcx/v1/go-live`
- `https://docs.abdm.gov.in/docs/nhcx/v1/go-live/security-audit`
- `https://docs.abdm.gov.in/docs/nhcx/v1/reference/access-control-and-roles`
- `https://docs.abdm.gov.in/docs/nhcx/v1/reference/governance-and-audit`
- `https://docs.abdm.gov.in/docs/nhcx/v1/reference/fhir` (bundles and conventions)
- `https://docs.abdm.gov.in/docs/nhcx/v1/reference/fhir/claim-request`
- `https://docs.abdm.gov.in/docs/nhcx/v1/api/onboarding` (incl. the HEM-entity participant create)
- `https://docs.abdm.gov.in/docs/nhcx/v1/roles/provider`
- `https://docs.abdm.gov.in/docs/nhcx/v1/roles/provider/provider-checklist`
- `https://docs.abdm.gov.in/docs/nhcx/v1/roles/provider/pmjay-sandbox-run` (the only chapter run against the sandbox)
- `https://docs.abdm.gov.in/docs/nhcx/v1/roles/payer/private-insurers-and-tpas`

**Other NHA and government documents:**
- NRCeS, *FHIR IG for ABDM 6.5.0*, NHCX profiles: `https://nrces.in/ndhm/fhir/r4/hcx-profile.html`; index
  `https://nrces.in/ndhm/fhir/r4/profiles.html`
- NHA, *DHIS Corrigendum 7*, 9 April 2026 (PDF read in full):
  `https://abdm.gov.in/strapicms/uploads/Corrigendum_7_f456cb207a.pdf`
- NATHEALTH with NHA contributors, *National Health Claims Exchange: The Next Step in Digital Health
  Interoperability* (PDF read in full; undated, about 2025; NHCX workshop 3 Sep 2024):
  `https://nathealthindia.org/wp-content/uploads/2025/06/National-Health-Claims-Exchange_Latest.pdf`
- HCX protocol origin (Swasth fork of hcx-specs, v0.7 draft, Jan 2022):
  `https://github.com/Swasth-Digital-Health-Foundation/hcx-specs`

**News and press:**
- ThePrint/PTI, NHA CEO on NHCX, 7 Mar 2026:
  `https://theprint.in/india/complexity-of-health-claims-one-of-the-most-persistent-pain-points-in-indias-health-insurance-ecosystem-nha-ceo/2872751`
- Telangana Today, NHCX Innovation Meet, 7 Mar 2026:
  `https://telanganatoday.com/national-health-claims-exchange-will-simplify-health-insurance-claims-processing-across-india-says-nha-ceo`
- Digital Health News, NHCX expansion (updated 13 Aug 2026):
  `https://www.digitalhealthnews.com/nha-strengthens-digital-health-claim-ecosystem-with-nhcx-expansion`
- TaxGuru, IRDAI IAC sub-committee, 30 Aug 2026 (on IRDAI's 28 Aug 2026 release):
  `https://taxguru.in/corporate-law/irdai-health-insurance-panel-pushes-simpler-policies-faster-claims-nhcx-adoption.html`
- Business Today, IRDAI Master Circular time limits, 29 May 2024:
  `https://www.businesstoday.in/personal-finance/insurance/story/health-insurance-irdai-sets-3-hour-time-limit-for-insurers-to-clear-cashless-claims-details-here-431354-2024-05-29`
- Wikipedia, NHCX (launch June 2024): `https://en.wikipedia.org/wiki/National_Health_Claims_Exchange`
- Accion on Care.fi, 11 Feb 2026: `https://www.accion.org/article/building-the-financial-rails-for-cashless-healthcare-in-india/`
- Inc42 on ClaimBuddy, 15 Apr 2024: `https://inc42.com/?p=452168`

**Vendor pages** (treat as marketing):
- Nirmitee, "Is NHCX mandatory?" (checked 8 Nov 2026 per the page):
  `https://nirmitee.io/blog/is-nhcx-mandatory-hospitals-hmis-2026/`. It quotes the IRDAI 8 Jun 2023 circular, the
  29 May 2024 Master Circular, PIB July 2024 (34 insurers/TPAs, about 300 hospitals) and DHIS Corrigenda 6 and 7.
- I&D Hospital Solution, TPA desk pricing models:
  `https://indhospitalsolution.com/services/cashless-tpa-desk-management/tpa-desk-outsourcing-cost`
- TPAGenie: `https://tpagenie.com/`

**Seen in search results only, not opened** (named here because §§4–6 rely on them):
- LocalCircles via Business Today (Jan 2025, rejection or part-payment survey):
  `https://www.businesstoday.in/amp/personal-finance/insurance/story/insurance-claims-over-50-health-cover-claims-faced-rejection-or-partial-approval-says-survey-459394-2025-01-02`
- Policybazaar consumer survey: `https://www.policybazaar.com/consumerinsights/is-india-happy-with-health-insurance-claims-2/`
- Pristyn Care survey via Zee Business:
  `https://zeebiz.com/personal-finance/insurance/news-five-out-of-10-patients-face-delay-in-discharge-due-to-time-taken-to-process-mediclaim-study-287099`
- HMIS price guides: `https://onecity.co.in/blog/hospital-management-software-cost-india/`,
  `https://www.adrine.in/blog/hospital-billing-complete-guide`,
  `https://curenearme.com/products/hospital-billing-software-india`
- AHPI disputes (Aug–Sep 2025):
  `https://www.businesstoday.in/personal-finance/insurance/story/healthcare-providers-body-calls-for-suspension-of-cashless-treatment-for-bajaj-allianz-policyholders-490905-2025-08-25`,
  `https://www.businesstoday.in/latest/corporate/story/hospitals-may-withdraw-star-health-cashless-services-amid-ongoing-disputes-warns-ahpi-493807-2025-09-12`
- Perfios acquires IHX (Apr 2025): `https://inc42.com/buzz/perfios-buys-healthcare-information-exchange-firm-ihx-in-third-bet-this-year`
- Medi Assist scale: `https://www.valueresearchonline.com/stories/230216/medi-assist-tpa-business-retail-health-insurance-claims/`
- Insurance Laws Amendment Act 2025: `https://prsindia.org/billtrack/the-sabka-bima-sabki-raksha-amendment-of-insurance-laws-bill-2025`,
  `https://www.khaitanco.com/sites/default/files/2025-12/ERGO%20-%20Insurance%202.0%20-%20Parliament%20passes%20Insurance%20Amendment%20Bill,%202025%20-%2018%20December%202025.pdf`
- TPA rules 2016: `https://financialservices.gov.in/beta/sites/default/files/2024-11/IRDAI (Third Party Administrators - Health Services) Regulations, 2016.pdf`
- DPDP and health data: `https://kpmg.com/in/en/insights/2025/12/the-privacy-prescription-impact-of-dpdp-act-and-rules-in-healthcare-and-life-sciences-sector.html`
- HealthCRED and DigiSparsh financing: `https://impactalpha.com/?p=110510`,
  `https://cxotoday.com/daily-news/6-innovative-financing-models-revolutionizing-healthcare-in-india/`
- PIB, NHCX hackathon via mirror: `https://pubt.io/view/37B5CABE90873D3FFF84042C2AAEC9D60194EBC6`

**Repository files read:**
- `docs/superpowers/specs/2026-11-23-lab-order-network-design.md` (§1, §2, §9)
- `CLAUDE.md`
- `docs/research/06-abdm-hiecm-v3.md` (format, gateway facts)
- `docs/research/README.md`
- `docs/research/07-nha-support-ticket-draft.md`
- the head of `docs/superpowers/plans/2026-11-28-plan-07-money.md`
- grep of earlier research notes for NHCX

### Pages I could not read, or claims I could not verify

- **PIB** (`pib.gov.in/PressReleasePage.aspx?PRID=2236366`, `…2179797`) returned **403**. The July 2024 count (34
  insurers and TPAs, about 300 hospitals) and the March 2026 "early integrators" news are taken from secondary sources.
- **IRDAI circular of 8 June 2023** (the irdai.gov.in PDF link) returned **404**. The quotes come from a vendor page.
- **IRDAI Master Circular on Health Insurance, 29 May 2024:** the primary text was not read; the time limits come from
  press reports.
- **hodo.in** NHCX page returned **410 Gone**. The "160 integrators, 12,600+ hospitals (May 2026)" figure is
  unverified.
- **Not read in their own text:** the Insurance Laws Amendment Act 2025 (only law-firm and PRS summaries) and the DPDP
  Rules 2025 (only commentary).
- **Unverified:**
  - "Cashless in 49% of hospitals".
  - The FY25 "32.6 million claims" (matches FY24's count; possibly mislabelled).
  - The 45–270-day hospital payment delay.
  - IHX's "over 40% of cashless claims".
  - Whether any 2026 IRDAI committee *recommended making NHCX mandatory* (claimed by a vendor; the IRDAI release seen
    via TaxGuru shows only "measures to encourage").
  - Whether DHIS continued after September 2026.
  - Whether an independent platform may hold participants for unrelated hospitals.
  - Which payers are live in production.
  - The share of India's claims that flow through NHCX: **no figure found anywhere**.
- **NHCX portal caveat:** its chapters are written from NHA's documents and say where sources disagree. Examples: the
  provider search endpoint, timestamps (`+05:30` vs `Z`), the ABHA header format, and the `/v1/error` schema. All
  request and response shapes, except the PM-JAY sandbox-run chapter, must be confirmed against the real sandbox
  (engineering rule 15).
