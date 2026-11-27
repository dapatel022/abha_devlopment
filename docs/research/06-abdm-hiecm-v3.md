# ABDM HIE-CM v3: what it offers us, and what plan 06 must do

> Research note, written 2026-11-28. Read-only research, no ABDM account used, nothing signed up for.
> **Question asked:** How strongly can we build on ABDM's HIE-CM v3? What does it offer, how does it map onto the
> order network, where does it contradict the approved design (§8), does ABDM itself route orders, and what should
> plan 06 build, in what order?
> **How it was read:** the ABDM developer portal (docs.abdm.gov.in) publishes its whole content as one markdown file
> (`/llms-full.txt`, about 6 MB, 779 pages) plus per-module indexes and OpenAPI files. I read that export rather than
> clicking page by page, and checked key endpoints against their own `.md` pages and the M2 OpenAPI file. Older NHA
> PDFs (2022 guidelines, HFR pathways, data policy) and the NRCeS FHIR guide were read separately.
> **One warning about the source:** the portal is new (last updated 2 October 2026 to 7 November 2026, written partly
> with AI tooling) and says on its own index page: *"Nothing here has been run against the ABDM sandbox unless a page
> says so, so treat request and response shapes as unconfirmed."* Its OpenAPI files say they were rebuilt from NHA's
> own files fetched on 16 September 2026. So: paths and flows below are what ABDM publishes; exact field shapes must
> still be checked by calling the real sandbox (engineering rule 15).

---

## 1. Answer

We can build on ABDM v3 firmly for the part the design actually needs: putting a lab's report into the patient's
ABHA record with consent. ABDM's own documentation now says, in plain words, that **one integration (a "bridge") can
serve many facilities**, that each facility keeps its own facility ID, and that every callback names which facility it
is for. That is exactly the "network acts for small labs, each report published under the lab's own HFR ID" model in
§7.2 and §8.1, and NHA's guidelines name it: a **Health Repository Provider (HRP)**, with a hosted lab system as their
own example. ABDM does **not** route orders: the records exchange is data-blind and order-free, and its order network
(UHI) does not yet offer lab booking (it is announced as "upcoming"), so our neutral order journey does not overlap
with anything live. The weak points are not the APIs but the obligations that come with them: becoming a
record-holder for labs means long-term storage, a written data-processing contract with every lab, mandatory
"discovery" and SMS notifications that sit uneasily with our "phone is not identity" and "agreement first" rules, no
documented way to un-link a wrong report, and a certification path (sandbox approval by a committee, functional
testing by an empanelled agency, a CERT-In security audit) that we cannot shorten. The design also missed two hard
facts: linking needs the patient's **ABHA address** (we store only the ABHA number), and the ABDM milestone that
includes "verify ABHA" (M1) also expects an **ABHA creation flow using Aadhaar**. None of this blocks plan 06; most
of the code (fake gateway, FHIR bundles, consent-artefact storage, the encryption library, callback handling) can be
built and tested now without sandbox access.

---

## 2. What ABDM v3 offers

### 2.1 The shape of it, in plain words

- **Three gateways run by NHA.** HIE-CM (health records and consent: the subject of this note), UHI (finding and
  booking services), NHCX (insurance claims). They share no API surface.
- **HIE-CM is "data blind".** It never holds a health record. It holds identifiers, a map of which ABHA address has
  record groups ("care contexts") at which facility, and consent artefacts. Records travel point to point, encrypted,
  from the holder to the requester.
- **Two integrator roles, fixed for the life of a product:** an **IMS** (software acting for care providers: hospital
  system, clinic EMR, lab system, pharmacy system) builds milestones **M1–M4**; a **PHR app** (acting for the
  citizen) builds **P1–P4**. "HIP" (record publisher) and "HIU" (record requester) are not roles you register as;
  they are the two ends of one record moving, and change call by call. **Our network is an IMS. It must never also
  try to be a PHR app** — that is the family app's job.
- **Registries:** ABHA (patients: 14-digit number + `name@abdm` address), HPR (professionals: 14-digit HPID +
  `name@hpr.abdm`), HFR (facilities: facility ID, 12 characters starting `IN`).
- **One bridge, many facilities.** Our integration registers once (one client ID + secret, one callback base URL).
  Each lab registers in HFR and links its facility ID to our bridge as type HIP. Every callback for every lab arrives
  at our one URL with `X-HIP-ID` (or `X-HIU-ID`) naming the facility. "A callback URL kept in a facility's settings is
  a design error, and so is a client secret."

### 2.2 The gateway, sessions, headers, callbacks

| Item | What the docs say |
|---|---|
| Session | `POST /api/hiecm/gateway/v3/sessions` with `clientId`, `clientSecret`, `grantType: client_credentials`; no `Authorization` header. Returns `accessToken`, `expiresIn` (example 1200 s), `refreshToken`. Send `Authorization: Bearer <token>` on every other call. Renew from `expiresIn`, never a fixed timer. |
| Hosts | Gateway sandbox `https://dev.abdm.gov.in` (`X-CM-ID: sbx`), production `https://apis.abdm.gov.in` (`X-CM-ID: abdm`). ABHA service sandbox `https://abhasbx.abdm.gov.in/abha/api/v3/`. HPR/HFR sandbox `https://apihspsbx.abdm.gov.in/v4/int/`. |
| Headers on every call | `REQUEST-ID` (fresh UUID — it is the idempotency key), `TIMESTAMP` (ISO 8601 UTC with milliseconds and `Z`, from a synchronised clock), `X-CM-ID`. M2 calls add `X-HIP-ID`; M3 calls add `X-HIU-ID`; linking adds `X-LINK-TOKEN`. |
| Bridge | `GET /api/hiecm/gateway/v3/bridge-services` (our bridge and the facility "services" linked to it, with `isHip`/`isHiu`/`isHealthLocker`/`isPhr`); `GET /api/hiecm/gateway/v3/bridge-service/serviceId/{service-id}`; `PATCH /api/hiecm/gateway/v3/bridge/url` (register or change our callback base URL). |
| Callback model | A call answers **202 = accepted, not done**. The answer arrives later as a POST to `<our base URL>/api/v3/...`. Match it by `response.requestId` = the `REQUEST-ID` we sent. Callbacks can arrive **out of order and more than once**; a repeat must change nothing. Answer fast, process in the background. |
| Callback authenticity | Callbacks carry a bearer token, but **the key to verify its signature is not published** ("confirm at onboarding"). Meanwhile check, failing closed: a bearer token is present; `response.requestId` matches a request we sent and have not yet handled; `X-HIP-ID`/`X-HIU-ID` names a facility we serve. The docs report that on a shared sandbox bridge, *another organisation's* consent notifications and link callbacks arrived at an integrator's URL — drop those, never store or answer them. |
| Rate limits | Thresholds **not published**. Two codes: `ABDM-1022 Too many requests` and `ABDM-1027 You are blocked. Please try again after 24 hours.` OTP requests, OTP verification and ABHA enrolment **must never be retried automatically** (single-use values; a retry loop causes the lockout). |
| Errors | Several body shapes; read the code in the body before the HTTP status (a 404 can carry `ABDM-1016` invalid timestamp). Codes may arrive as `ABDM-1016` or `ABDM-1016: `. Some codes are reused with different messages (`ABDM-1061/1062/1063`), so read code + message. Each code in the reference has an action column (fix request / fix auth / new request id / retry / cannot proceed / ask support). |
| Request signing | The gateway request itself is not signed. |

### 2.3 M1 Identity — create and verify ABHA

What it does: find, log in to, or create a patient's ABHA; read the verified profile.

| Capability | Calls (as documented) |
|---|---|
| Encryption key | `GET /abha/api/v3/profile/public/certificate`. Aadhaar, ABHA number, mobile, email, OTP and password are **RSA-encrypted in our own process** with `RSA/ECB/OAEPWithSHA-1AndMGF1Padding` (SHA-1 for digest and MGF — most libraries default to SHA-256 and fail silently as "wrong number"). PHR calls use a different key (`/abha/api/v3/phr/app/login/public/certificate`); HPR/HFR use `RSA/ECB/PKCS1Padding`. Plaintext shapes: ABHA number **with dashes** `91-1234-5678-9015`; Aadhaar 12 digits; mobile 10 digits; OTP 6 digits. |
| Log in / verify by ABHA number, mobile, Aadhaar | `POST /abha/api/v3/profile/login/request/otp` (`loginHint`: `abha-number`, `mobile`, `aadhaar`, `index`; scope e.g. `["abha-login","mobile-verify"]`; `otpSystem` `abdm` or `aadhaar`) → `POST /abha/api/v3/profile/login/verify` (returns a short-lived T-token and `accounts`) → **always** `POST /abha/api/v3/profile/login/verify/user` with the chosen `ABHANumber` → returns the **X-token** (user token, ~30 min) → `GET /abha/api/v3/profile/account` (name parts, DOB parts, gender, mobile, address + LGD codes, `kycVerified`, `authMethods`, `ABHANumber`, `preferredAbhaAddress`, photo, status). |
| Log in / verify by ABHA address | `POST /abha/api/v3/phr/web/login/abha/search` (which auth methods the address has) → `.../phr/web/login/abha/request/otp` (`loginHint: abha-address`; mobile OTP, Aadhaar OTP, fingerprint, iris) → `.../phr/web/login/abha/verify` → profile, PHR card, QR code. |
| Find ABHA by mobile | `POST /abha/api/v3/profile/account/abha/search` (scope `search-abha`) → masked list → OTP with `loginHint: index`. Never skip the OTP: the search alone is a lookup of somebody's identity. |
| Create ABHA | Aadhaar OTP (**mandatory for private integrators**): `POST /abha/api/v3/enrollment/request/otp` (scope `abha-enrol`, encrypted Aadhaar) → `POST /abha/api/v3/enrollment/enrol/byAadhaar` (with a `consent` block `code: abha-enrollment`, `version: 1.4`, after showing NHA's terms **verbatim** and recording "I agree" — test case CRT_ABHA_102) → address suggestions → `POST /abha/api/v3/enrollment/enrol/abha-address`. Face auth, fingerprint/iris optional; demographic auth and child ABHA are for government integrators only. |
| Scan and Register (M1 use case) | Counter QR `https://phrsbx.abdm.gov.in/share-profile?hip-id=<HFR ID>&counter-id=<1–20 chars>`. The patient scans it in their PHR app; ABDM posts the profile to our `/api/v3/hip/patient/share` (with `X-HIP-ID`); we answer 200 at once and reply on `POST /api/hiecm/patient-share/v3/on-share` with a token number **within 30 seconds**. |

Who can call: any integrator with a gateway session (IMS or PHR). Preconditions: sandbox credentials; the person
present (OTP goes to the **mobile registered with the ABHA or Aadhaar**, which may not be the phone in the room).
Rules worth noting: "look before you create" (never make a second ABHA); "never block care on an ABHA"; M1 test cases
expect a **Create ABHA option beside verification** (CRT_ABHA_101).

### 2.4 M2 Health Information Provider — link records and serve them under consent

Prerequisites (verbatim in substance): the facility is in HFR with a valid facility ID; that facility ID is **mapped to
our client ID** (through the NHPR portal or the M4 bridge-linkage API); a callback URL is set with the bridge PATCH.

| Flow | We call (on the gateway) | ABDM calls us (on our bridge) |
|---|---|---|
| **HIP-initiated linking** (we know the patient's ABHA address) | `POST /api/hiecm/v3/token/generate-token` — body `abhaNumber` (optional), **`abhaAddress` (required)**, `name`, `gender`, `yearOfBirth`; header `X-HIP-ID` = the lab's facility ID. No OTP: it is "demographic auth". | `POST /api/v3/hip/token/on-generate-token` → the **link token**, valid **6 months**; store it per (facility, patient) and reuse. |
| | `POST /api/hiecm/hip/v3/link/carecontext` — headers `X-HIP-ID`, `X-LINK-TOKEN`; body `abhaAddress`, `patient[]` with `referenceNumber`, `display`, `careContexts[]` (`referenceNumber`, `display`), `hiType` (one of `DiagnosticReport`, `DischargeSummary`, `HealthDocumentRecord`, `ImmunizationRecord`, `OPConsultation`, `Prescription`, `WellnessRecord`, `Invoice`), `count` (= number of care contexts). | `POST /api/v3/link/on_carecontext` → linking status. ABDM then notifies the patient's PHR app(s). |
| Care context changed (new report, correction) | `POST /api/hiecm/hip/v3/link/context/notify` — patient ABHA address, `careContextReference`, `hiTypes`, `date`, `hip.id`. | `POST /api/v3/links/context/on-notify` |
| **SMS deep-link notify** (we have a mobile, no ABHA address) | `POST /api/hiecm/hip/v3/link/patient/links/sms/notify2` — `phoneNo`, `hip.id`, `hip.name`. ABDM texts the patient a link to a PHR app, which then runs discovery against us. | `POST /api/v3/patients/sms/on-notify` (`SUCCESS`/`ERRORED`) |
| **User-initiated discovery and linking** (patient searches from a PHR app) — **mandatory for every HIP** | `POST /api/hiecm/user-initiated-linking/v3/patient/care-context/on-discover` (matched care contexts, no clinical content) **within 10 seconds**; `.../link/care-context/on-init` (we start an OTP to the patient's mobile: `authenticationType DIRECT`, `communicationMedium MOBILE`); `.../link/care-context/on-confirm` | `POST /api/v3/hip/patient/care-context/discover` (patient id, name, gender, DOB, verified identifiers — ABHA address, mobile — plus unverified ones such as a facility patient ID); `/api/v3/hip/link/care-context/init`; `/api/v3/hip/link/care-context/confirm` (link ref + OTP token) |
| **Consent to the HIP** | `POST /api/hiecm/consent/v3/request/hip/on-notify` (acknowledge `status OK`, `consentId`) | `POST /api/v3/consent/request/hip/notify` — only `GRANTED`, `REVOKED`, `EXPIRED` reach a HIP. On GRANTED it carries the **consent artefact** and a `signature`. "It is also the responsibility of the HIP to keep track of consent expiry." |
| **Health information request and transfer** | `POST /api/hiecm/data-flow/v3/health-information/hip/on-request` (`sessionStatus ACKNOWLEDGED`); then **we POST directly to the HIU's `dataPushUrl`** (not through the gateway) per page: `pageNumber`, `pageCount`, `transactionId`, `entries[]` (`content` = encrypted FHIR JSON, `media application/fhir+json`, `checksum` = **MD5 of the content before encryption**, `careContextReference`), `keyMaterial` (ECDH, Curve25519, our public key, expiry, nonce); then `POST /api/hiecm/data-flow/v3/health-information/notify` (`sessionStatus TRANSFERRED`, `hiStatus` per care context). | `POST /api/v3/hip/health-information/request` — `transactionId`, consent id, date range, `dataPushUrl`, HIU `keyMaterial`. |

Rules: validate the artefact is active and the requested date range lies **inside** the artefact's range (wider is
refused, not trimmed: `ABDM-1063`); whole job inside **20 minutes**; split and stream large files. One care context
per visit is the recommendation; display names must carry **no test names, results or diagnoses**. Test case
HIP_INTI_LINK_505 says: *"Linking of health records should be done automatically once records have been saved at HIP
end."*

**M2 test cases (13, all mandatory):** record creation (FHIR, SNOMED/LOINC coded), link token, linking, pull records
via PHR app, the user-initiated linking set (601–607), **HIP_INIT_NOTIFY_HIECM** (SMS deep link when only a mobile is
known) and **HIP_INIT_SHARE_CARECONTEXT** (encrypt, push, notify).

### 2.5 Consent — what an artefact is

- Two objects: the **consent request** (made by the HIU) and the **consent artefact** (made by HIE-CM when the patient
  grants; one request can make several artefacts, one per HIP).
- States: Requested, Granted, Denied, Expired, Revoked. Two clocks: the request window (set by the HIU) and the
  validity period (set by the patient). Neither is the **date range** (which records are in scope).
- The patient can narrow the request (duration, date range, record types) before granting — "read the artefact".
- Revocation is immediate; "what to do with what you already received is not documented yet".
- Purpose codes: `CAREMGT`, `BTG`, `PUBHLTH`, `HPAYMT`, `DSRCH`, `PATRQT`. HI types: the eight above (consent docs list
  seven; M2 adds `Invoice`).
- **Artefact fields a HIP receives** (from `/api/v3/consent/request/hip/notify`): `status`, `consentId`,
  `consentDetail.schemaVersion`, `consentId`, `createdAt`, `patient.id` (ABHA address), `careContexts[]`
  (`patientReference`, `careContextReference`), `purpose` (`text`, `code`, `refUri`), `hip` (`id`, `name`, `type`),
  `hiu` (`id`, `name`, `type`), `consentManager.id`, `requester` (`name`, `identifier`), `hiTypes[]`, `permission`
  (`accessMode` one of `VIEW`/`STORE`/`STREAM`/`QUERY`, `dateRange` `from`/`to`, `dataEraseAt`, `frequency`),
  `signature`, `grantAcknowledgement`.
- Error codes: `ABDM-1061` artefact expired, `ABDM-1062` consent not granted, `ABDM-1112` invalid or expired artefact.
- Auto-approval policies exist (PHR side); they change who taps "approve", not the model.

### 2.6 Data transfer encryption ("Fidelius")

- ECDH key agreement on **Curve25519**, a **fresh key pair and 32-byte nonce per transfer** (forward secrecy).
- XOR the two nonces: first **20 bytes = HKDF salt**, last **12 bytes = AES-GCM IV**.
- Session key: **HKDF-SHA256** over the **x coordinate** of the shared secret, empty `info`, 32 bytes.
- **AES-256-GCM**, no additional data, 16-byte tag appended, base64.
- Public keys travel Base64 "in X.509 SubjectPublicKeyInfo form".
- ABDM says: "Do not write this yourself" — reference implementations are Fidelius (`github.com/sukreet/fidelius`) and
  the Fidelius CLI (Java, with Python/Node/Ruby/PHP subprocess examples, `github.com/mgrmtech/fidelius-cli`).
- The concept page says the HIP also **signs with its long-term private key**, but the transfer body in both the page
  and the M2 OpenAPI file has **no signature field**. (Contradiction: ask NHA.)

### 2.7 M3 Health Information User — fetch records from elsewhere

`POST /api/hiecm/consent/v3/request/init` (ABHA address, HI types, date range, purpose, request expiry) →
callback `/api/v3/hiu/consent/request/on-init` (consent request id) → `/api/v3/hiu/consent/request/notify` (GRANTED +
artefact ids, or DENIED/EXPIRED/REVOKED) → acknowledge `POST /api/hiecm/consent/v3/request/hiu/on-notify` →
`POST /api/hiecm/consent/v3/fetch` (callback `/api/v3/hiu/consent/on-fetch`) →
`POST /api/hiecm/data-flow/v3/health-information/request` (our `dataPushUrl` + our key material; callback
`/api/v3/hiu/health-information/on-request`) → records arrive at our push URL (`POST /health-information/transfer`) →
we decrypt and `POST /api/hiecm/data-flow/v3/health-information/notify`. Status:
`POST /api/hiecm/consent/v3/request/status`, `GET /api/hiecm/data-flow/v3/health-information/request/status/{transaction-id}`.
Preconditions: M1 done; the requesting entity registered in NHPR for the HIU role (a facility ID linked to our bridge
with type HIU). M3 use case **Patient record share**: the patient scans a facility's HIU QR and pushes records with no
consent request (`/api/v3/patient-record/share` → `POST /api/hiecm/patient-record/v3/on-share` …); "erase the records
by `consent.dataEraseAt`".

### 2.8 M4 Registry integration — HPR and HFR

- **HPR:** a professional creates an HPID by Aadhaar authentication (nine calls), then registers council
  registration, qualification and work (degree and registration certificates mandatory). Categories today: doctor,
  nurse, pharmacist. Role code 1 professional, 2 facility manager, 3 both. **Nobody can register a facility without a
  person holding role 2 or 3.**
- **HFR:** deduplicate search → basic information (two mandatory photos, LGD address codes, hours) → additional
  information (flags incl. diagnostic lab) → detailed information (labs need no bed counts) → **submit**; a facility
  never submitted stays in Draft and does not exist for ABDM. Facility managers' HPR token is required in headers.
- **Bridge linkage:** `POST /v1/bridges/MutipleHRPAddUpdateServices` with `facilityId`, `facilityName`,
  `HRP: [{bridgeId, hipName, type: HIP|HIU, active}]`. "A single facility can be linked to multiple bridges. A single
  bridge can be linked to multiple facilities." `hipName` is what patients see in their app: **15 characters or fewer,
  no special characters, unique per bridge on that facility**. Can also be done by hand on the NHPR portal
  ("Software linkage → Add HRP bridge ID").
- **Lookups we could use at joining:** `POST /v1.0/facility/search-facilities` (by facility ID or name+state+ownership),
  nearby search by coordinates (results nearest first), `GET /v1/search/searchByHprId/{hprId}`,
  `GET /v1/search/existsByHprId/{hprid}`, `POST /v1/doctors/fetch-professional-info`;
  `POST /v1.5/facility/sendOtpToContact` + `validateOtp` "proves control of a facility record you did not create"
  (the `source` values listed are government programmes only).
- **Unresolved in the docs:** "The published M4 specifications name no call that issues the token" for M4 calls.
- The milestone table says M4 is "Required" for facility software, while the M2 and M4 pages say a facility ID can be
  obtained by hand on the NHPR portal and "many products … never build M4". Treat the **facility registration and
  bridge link** as required and the **M4 API integration** as optional until NHA confirms.

### 2.9 PHR milestones (P1–P4) — the family app's world, not ours

P1 ABHA address creation (mobile, ABHA number, Aadhaar) and **all four login routes mandatory**; P2 scan-and-register,
profile/card/QR, discovery and linking; P3 subscriptions (to hear about new care contexts), auto-approval, the five
consent capabilities (see, modify, allow/deny, list live consents, revoke), fetching records as HIU; P4 health locker
(subscribes to LINK/DATA notifications, fetches with consent, stores). Uploading user documents needs certification
as a Health Locker (an HRP) which requires M2. A PHR app "must be listed in the ABDM Application Directory after
Sandbox exit". Tokens: gateway 20 min, user 30 min, refresh 15 days.

### 2.10 FHIR

- Every record is an R4 `Bundle` of `type: document`, first entry a `Composition`, conforming to the NRCeS ABDM
  implementation guide **v6.5.0** (package `ndhm.in#6.5.0`, published 8 May 2025).
- **DiagnosticReportRecord** (Composition, type SNOMED `721981007`): required `status`, `type`, `subject` (Patient),
  `author`, `date`, `title`; one section with 1–2 entries: a `DiagnosticReportLab`/`DiagnosticReportImaging` and/or a
  `DocumentReference` (PDF or image). A PDF-only report appears structurally allowed.
- **DiagnosticReportLab:** `status`, `code` (**LOINC**), **`result` 1..* Observations**, **`conclusion` 1..1**,
  **`resultsInterpreter` 1..*** (Practitioner/Organization …) are required; `basedOn` may reference **ServiceRequest**;
  `specimen` optional; `presentedForm` optional.
- **ServiceRequest profile exists** (required `status`, `intent`, `subject`, `requester`; `code` bound to SNOMED by
  example; `specimen`, `reasonCode`, `orderDetail`), used by OPConsultRecord and as `basedOn` in diagnostic reports.
  There is **no exchange flow that carries a ServiceRequest as an order**.
- Validation rules that trip people: `entry.fullUrl` relative (`Resource/id`); `meta.versionId` set; `Composition.attester.party`
  → an `Organization` whose `identifier.value` is the **facility's HIP ID** with an identifier system that **differs
  between sandbox (`hspsbx.abdm.gov.in`) and production (`nhpr.abdm.gov.in`)**; take code systems from the profile, not
  from samples. Validate with the HAPI validator CLI 6.2.1: `java -jar validator_cli.jar bundle.json -ig ndhm.in#6.5.0`.
- Terminology: LOINC for lab results (NRCeS's **Common Lab Codes for India**, 1,473 common tests, is the suggested
  starting subset); SNOMED CT for record types and specimens — **free in India but needs an Affiliate Licence from
  MLDS** (4–5 business days); BHTS terminology server is public and rate-limited, production use needs NRCeS
  permission.
- NHA's 2022 guidelines: records may start as PDF, but **HIPs must share fully structured FHIR within one year of
  certification**.

### 2.11 Sandbox, certification, going live

Six stages: (1) request sandbox access at `sbxai.abdm.gov.in` (organisation, product, contacts, integration category,
callback URL); (2) **access is granted after approval by the Health Tech Committee**; (3) build the milestones;
(4) **functional testing by an empanelled agency**, an NHA internal review and demo, and a **WASA security audit by a
CERT-In-empanelled or STQC-approved auditor on our staging URL** (producing a "Safe to Host" certificate; one audit
per platform — web, Android, iOS; any backend change needs a new audit); then the **exit form** with the functional
test report, Safe to Host certificate, **GSTIN certificate** and a **signed undertaking** (hard copy by Speed Post or
courier); (5) Health Tech Committee demonstration; (6) production client ID and secret, emailed to the registered
address only. There is one exit for the whole integration, not per milestone. Support: `sandboxsupport.abdm.gov.in`,
`integration.support@nha.gov.in`.

---

## 3. Mapping to our platform

Effort is rough, for one developer: **S** ≤ 1 week, **M** 1–3 weeks, **L** 3–6 weeks. "Release 1" = plan 06 in the
sandbox; "Later" = after release 1.

| ABDM capability | Our use | Release | Effort | Risk / precondition |
|---|---|---|---|---|
| **M1 login / verify ABHA** (number, address or mobile + OTP; profile with X-token) | Verify the ABHA given on an order, on the patient's result-link page (or the family app sends the patient there): OTP goes to **the ABHA's own mobile**, which is the gate the plan-05 carry-forward already demands (P5-16, G-3). Store the verified ABHA number **and ABHA address** protected, plus `kycVerified`. | 1 | M | RSA-OAEP-SHA1 in process; never auto-retry OTP calls (24-hour block); OTP may go to a phone the patient is not holding; ABHA address must be captured (linking needs it). M1 certification may also require the **Aadhaar-OTP creation flow** with NHA's verbatim consent text — confirm with NHA whether an HRP-only bridge must build it. |
| **M1 ABHA creation (Aadhaar OTP)** | Offer "create an ABHA" beside "verify" on the patient page, if NHA says M1 needs it. | 1 if required, else later | M | Aadhaar passes through our process encrypted with ABDM's key; never stored or logged (product rule 7); our identifier guard refuses Aadhaar-like strings, so this needs one deliberate, audited path. Child ABHA is government-only, so minors' reports may have no ABHA path. |
| **HIP-initiated linking** (generate-token, link/carecontext, context/notify) | When a report is ready and the latest answer is AGREED: one care context per order, `hiType DiagnosticReport`, display like "Lab report, <lab>, 03 Dec 2026" (no test names), `X-HIP-ID` = the lab's HFR ID. New partial reports and corrections → `context/notify`. | 1 | M | Needs the lab's HFR ID **linked to our bridge as HIP**; the patient's **ABHA address**; link token stored per (lab, patient) for 6 months. ABDM's test expects linking "automatically once records have been saved" — compatible only if our agreement is asked before the report exists or the tester accepts the agreement step. **No documented un-link.** |
| **Consent + data transfer, serving reports on each lab's behalf** (hip/notify, HI request, encrypt, push, notify) | The network as **HRP**: store every artefact, validate status/date range/HI type per request, build the FHIR bundle for the requested care contexts, encrypt per transfer, push to the HIU's URL, notify. | 1 | L | **Are we an HRP? Yes, in ABDM's own words** (2022 guidelines: "software service providers who offer ABDM compliant software and long-term record storage to hospitals, diagnostic centers and clinics … a hosted LIMS provider … any lab using this LIMS software can rapidly become a HIP"). What ABDM requires of an HRP: comply with all HIP guidelines; long-term storage per the (still "forthcoming") Health Data Retention guidelines; high uptime (ABDM measures HIP heartbeats); migrate data if we stop; the lab remains the data fiduciary and we are its processor, which the Health Data Management Policy says needs **a written contract with each lab** (and no sub-processor without its consent). Answer within 20 minutes; push to arbitrary internet URLs (needs a safe egress client). |
| **User-initiated discovery + OTP linking** (mandatory for every HIP) | Answer discovery for each lab within 10 s from that lab's orders; on link init, text an OTP through our own messaging adapter; confirm. | 1 (needed to pass certification) | M | Matching on mobile + name + gender + year of birth **conflicts with design §7.5 "a phone is a contact, not an identity"** unless the match is strict and every link still needs the OTP; must never return orders whose latest answer is "no"; display names reach someone who has not yet proved who they are. |
| **SMS deep-link notify** (`sms/notify2`, mandatory test HIP_INIT_NOTIFY_HIECM) | When a report is ready, the patient agreed, but no ABHA address is known: ask ABDM to text the patient a link to a PHR app. | 1 | S | Tension with "agreement first" if sent without an AGREED answer (ABDM's guideline says the HIP "must" notify whenever a record exists and a mobile is known); on shared family phones it reveals that someone had a test at "<lab>". Owner + lawyer decision. Counts against DLT texts? No — ABDM sends it. |
| **Family app as PHR app** (P1–P3, maybe P4) | Not our build. The family app's company registers its own sandbox account; once we link a report, the family app (as HIU via P3) can fetch it with the patient's consent. Matches §7.5 "doctor-ordered results reach the family app through ABHA". | Later (the family app's milestone) | — for us; L for the app | ABDM fixes a product's role for life: our network stays an IMS. The family app must build all four P1 login routes and the P3 consent screens; ABDM says a third-party PHR app sees consent requests only through an approved subscription. |
| **Doctors fetching history as HIU** (M3) | A clinic member with its own HFR ID linked to our bridge as HIU raises a consent request (`CAREMGT`); we receive, decrypt and show the records in the doctor dashboard or forward to the EHR. | Later | L | We would then hold records from other providers: store-and-erase by `dataEraseAt`, revocation mid-flow, a much bigger privacy surface and audit scope. Each clinic needs an HFR ID and an HPR facility manager. |
| **HFR/HPR verification at joining** (M4 search) | Operator dashboard: look up a lab's facility ID (`search-facilities`) and a doctor's HPID (`searchByHprId`) as extra evidence; never as the only check. | 1 (sandbox) | S–M | **The token for M4 calls is not documented**; HPR covers doctors/nurses/pharmacists only; HPR carries council registration but our council-number check stays primary; nearby search is "nearest first" — never feed it into our lab list. |
| **Lab onboarding to HFR + bridge link** | Part of lab onboarding (design §7.2: "helping a lab get its HFR ID"): the lab's facility manager (HPR role 2/3) registers in HFR and adds our bridge ID as HIP, or we drive M4 for them. | 1 (manual, test labs) / later (M4 API) | S manual / L API | Each real lab needs an Aadhaar-authenticated HPR facility manager, building photos and state verification; `hipName` ≤ 15 characters ("<Lab> NET"); an older NHA deck said one facility could link to only one HRP — the v3 API now says many; unverified in sandbox, and matters for labs that already have a LIMS vendor linked. |
| **FHIR bundle shapes for orders and results** | Build DiagnosticReportRecord bundles: Composition → DiagnosticReportLab (LOINC code, Observations from `result_values`, conclusion, results interpreter) and/or DocumentReference (the PDF); Patient, Practitioner (ordering doctor, pathologist), Organization (lab, identifier = HFR ID); the order rendered as a **ServiceRequest** referenced by `basedOn`. Validate in CI. | 1 (build now) | M | We do **not** capture a results interpreter (pathologist) or a conclusion text today; 6 catalogue entries have no LOINC code; SNOMED licence needed; identifier system differs sandbox/production. PDF-only is an allowed start but structured data is expected within one year of certification. |
| **Scan and Register at the lab counter** | Optional: when a patient redeems a "decide later" code at a lab, they scan that lab's counter QR and share a verified ABHA profile, which we attach to the order. | Later | M | Must answer in 30 s; arrives with `X-HIP-ID` = the lab; a nice way to get a KYC-verified ABHA address without typing. |
| **Patient record share** (M3 use case) | Not needed for labs. | Later / no | — | — |
| **Scan and Pay** (M2 use case) | Not for us: we take no payments. Labs could use it in their own systems. | No | — | — |
| **Health locker** (P4) | Not ours. | No | — | — |
| **UHI lab discovery and booking** (announced, not live) | Future connector for the family app or our labs as provider platform. | Later | L | Watch for neutrality overlap (§5). An app needs M2 before any UHI onboarding. |

---

## 4. Gaps and conflicts with the current design (§8)

1. **Callback reachability (design §8.2) — right, but incomplete.** ABDM agrees a public HTTPS URL is needed and that
   a tunnel is fine for development, but a tunnel's URL changes on restart and must be re-registered each time with
   `PATCH /api/hiecm/gateway/v3/bridge/url`. ABDM posts to fixed paths under our base URL (`/api/v3/hip/...`,
   `/api/v3/consent/...`, `/health-information/transfer`) that do not fit our `/api/v1` layout, so the callback
   receiver needs its own router (e.g. base URL `https://<host>/abdm`). These endpoints are public and must be
   rate-limited at the proxy (rule 14), fail closed, deduplicate on the request id, answer at once and do the work
   through the outbox. Discovery must be answered within **10 seconds**, so the worker's outbox polling interval must
   be short enough (or discovery answered inline).

2. **One bridge serving many labs' HFR IDs — confirmed, with one open doubt.** The v3 docs say it directly and route
   every callback by `X-HIP-ID`. NHA's 2022 guidelines name this role (HRP). Doubt: an older NHA HFR deck says "the
   existing construct allows linkage of one facility to a single HRP" and that NHA "will work on revision"; the v3
   bridge-linkage call is named `MutipleHRPAddUpdateServices` and says many bridges per facility are allowed. Ask NHA,
   and test in the sandbox with a facility that has two bridges.

3. **We store the ABHA number; ABDM links by ABHA address.** `generate-token` and `link/carecontext` require
   `abhaAddress`; the consent artefact names the patient by ABHA address. The design §8.1 said "ABHA number /
   address" but the orders model holds only the number (`abha_digest`, `abha_encrypted`, `abha_mask`). Plan 06 must
   capture the address (from the M1 profile after verification) and protect it like the number (the crypto module
   already has an `abha_address` digest purpose).

4. **"Verify ABHA" is not a stand-alone milestone.** M1 includes ABHA creation by Aadhaar OTP as **mandatory for
   private integrators**, with NHA's verbatim consent text (`abha-enrollment` v1.4), and M1 is listed as required for
   facility software. The design only planned verification. Ask NHA whether an HRP that only publishes lab reports
   must build creation; if yes, it is an Aadhaar-in-transit path that must be designed carefully (never stored, never
   logged, refused by our identifier guard everywhere else).

5. **Encryption requirements are specific.** Two different schemes: RSA-OAEP with SHA-1 for M1 identifiers (PKCS#1
   v1.5 for HPR/HFR), and Fidelius ECDH/HKDF/AES-GCM for records, with a fresh key pair per transfer and an MD5
   checksum of the plaintext. Two unknowns: (a) the docs say the HIP signs the payload with a long-term key but the
   transfer schema has no signature field; (b) *(from my own knowledge, not verified in the docs)* the Fidelius
   reference uses BouncyCastle's "curve25519" in a form whose keys may not interoperate with plain X25519 libraries —
   which fits the docs' talk of an "x coordinate" and X.509-wrapped keys. Any home-grown Python version must be proven
   byte-for-byte against the Fidelius CLI before it is trusted.

6. **Consent-artefact fields we must store** (none of this exists yet): the full list in §2.5, plus the raw signed
   JSON, our acknowledgement, every REVOKED/EXPIRED notice, and per transfer the `transactionId`, requested date range,
   `dataPushUrl` (host only in logs), HIU key expiry, pages sent, `hiStatus` per care context and the notify result.
   ABDM puts tracking of **expiry on the HIP**. The keys that verify the artefact `signature` are not documented.

7. **Retention and erasure.** As an HRP we "must provide long-term storage … in compliance with the applicable Health
   Data Retention Policy/Guidelines" (still "forthcoming" in the 2022 text) and migrate records if we stop. That pulls
   against DPDP erasure; the design's legal-hold flag (§14.6) is the right shape, but the period is still unknown.
   ABDM's data policy gives part of the answer to §14.6: **the lab (the HIP) is the data fiduciary, the HRP assists
   it** — so we need a data-processing contract with every lab before any real report is published.

8. **ABDM allows a network to hold reports for labs** — yes (HRP). But it also says an HRP "must comply with all the
   guidelines issued for HIPs": collect and validate ABHA at registration where offered, link every new record,
   notify by SMS when only a mobile is known, answer discovery, keep high uptime, share structured data within a year,
   and (2022 guidelines §4.1.7) contribute an aggregated public-health data feed. The last one needs a lawyer's view
   against product rule 10 (it is described as aggregated and privacy-preserving).

9. **Corrections and withdrawals have no ABDM "un-link".** The design (§4.2b, carry-forward "publish a correction as
   the replacement") assumed we can replace or retract. ABDM documents `link/context/notify` (the care context
   changed) but **no call to remove a care context** from a patient's ABHA. So: a corrected report can be served on
   the next fetch, but copies already fetched by a PHR app or health locker stay there, and a report withdrawn as
   "wrong patient" leaves its display name visible in the wrong person's app. Options: delay linking until the order
   is COMPLETED and a short quiet period has passed; keep display names bland; on withdrawal, serve nothing (or an
   entered-in-error record) and record it for the operator. Owner decision.

10. **Three ABDM obligations rub against our rules.** (a) Automatic linking once the record is saved (test 505) vs.
    "agreement per order" (§8.2); (b) the mandatory SMS deep link vs. agreement first and shared phones; (c) mandatory
    discovery by phone + demographics vs. "phone is a contact, not an identity". Each can probably be met (ask for the
    agreement at order time or on the result page before linking; send the SMS only after AGREED; strict matching plus
    OTP), but the certification tester's expectations must be confirmed.

11. **The lab report data model is short of the FHIR profile.** `DiagnosticReportLab` requires a conclusion and at
    least one results interpreter (in practice the signing pathologist, with registration). The results module stores
    values, units, ranges and flags but no interpreter or conclusion. Either add them to the lab's upload (preferred)
    or start with PDF-only DocumentReference bundles.

12. **Lab onboarding is heavier than "help the lab get an HFR ID".** Each lab needs an Aadhaar-authenticated person
    with an HPR facility-manager role, HFR registration with photos and state verification, then a link of the facility
    to our bridge with a 15-character patient-facing name. Sandbox and production registries are separate (and the
    FHIR identifier system differs between them).

13. **Sandbox access itself is gated** by Health Tech Committee approval, not just a sign-up — the lead time may be
    longer than the design assumed. Certification needs paid third parties (functional testing agency, CERT-In
    auditor) and a staging environment the auditor can reach.

14. **ABHA check digit.** The v3 docs say to check an ABHA number with **Luhn** and an Aadhaar number with Verhoeff.
    Our code (copied from the EHR's ABHA service) checks ABHA numbers with **Verhoeff**, in "warn" mode. No harm while it
    only warns, but verify against the first real sandbox numbers before switching to "reject" (already planned in
    §8.3).

15. **Undocumented limits.** Rate-limit thresholds, `txnId` lifetime, how long a request stays live, how to validate
    a link token, how to verify callback tokens, how to get the M4 token — all "not documented yet". Code must back off
    on `ABDM-1022`/`1027`, never loop on OTP calls, and treat these as configuration.

---

## 5. Neutrality check

**Does ABDM route orders? No — not today.**

- **HIE-CM** carries identities, care-context pointers, consent and encrypted records. Its own pharmacy page says:
  *"Ordering and fulfilment are not on this gateway: they run on UHI."* The FHIR guide has a `ServiceRequest`
  profile, but no HIE-CM flow carries one as an order; it appears only as `basedOn` inside reports and, on NHCX, as a
  referral number on claims.
- **UHI v1** (live since 29 June 2026) documents six services: physical consultation (full booking), ambulance
  (discovery + quote), and discovery-only PM-JAY hospitals, blood banks, Jan Aushadhi Kendras and NOTTO transplant
  hospitals. **Lab diagnostics discovery and booking is announced as "upcoming"** (launch press coverage; the UHI site
  lists "Lab Bookings"), with no date. *Correction to research note 03:* note 03 read the launch release as listing
  diagnostic-test booking as a UHI service; the current UHI documentation shows it is not live. UHI's stages are now
  named **Discovery, Order, Fulfilment, Post-fulfilment (DOFP)**.
- **Scan and Pay** lets a patient pay a facility's "open orders" (billable services) from a PHR app. That is payment
  at one facility, not routing between a doctor and a lab, and we take no payments.

**If UHI adds lab booking**, it will be a patient-initiated "find and book a test" network: the UHI gateway forwards a
search to every provider platform and passes answers back; booking then happens directly between app and provider.
That overlaps our "patient chooses the lab" step for **family orders**, but not the doctor's order, the status back to
the doctor, critical-result alerts or the result back to the sender — which is the business (design §1). Two moves keep
us safe: keep our order states translatable to DOFP (so we can act as a UHI provider platform for our labs), and never
let any ABDM ordering (for example HFR "nearby search, nearest first") feed our lab list.

**ABDM rules that constrain us:**
- Consent is decided in the patient's PHR app; we validate the artefact and never build consent screens for ABDM
  sharing. Our own per-order "add to ABHA?" agreement stays ours, on top.
- Our product role on ABDM is IMS for life; the family app must integrate separately (it cannot ride on our bridge as
  a PHR app).
- The name patients see for a lab in their ABHA app is ours to choose but capped at 15 characters — no room or reason
  for anything promotional.
- HRP obligations (§4.7–4.8): long-term retention, migration, uptime, structured data, possibly an aggregated feed.
- UHI rule for later: an app must complete M2 before onboarding to any UHI service.
- Nothing found in ABDM documents that forbids a neutral order network, paid lab plans or our ranking rules. ABDM is
  silent on commissions and ranking; the medical-council and lawyer questions stand as before.

---

## 6. Concrete next steps for plan 06, in order

### 6.1 What the owner must do (start now — these have the longest lead times)

1. **Apply for sandbox access** at `https://sbxai.abdm.gov.in` (eligible entity: health-tech / HIP software;
   organisation, product and contact details; a callback URL). Expect a Health Tech Committee approval step.
2. **Send NHA support these questions** (`sandboxsupport.abdm.gov.in` or `integration.support@nha.gov.in`), because the
   answers change plan 06's scope:
   a. Can one bridge act as HRP for many independent labs' HFR IDs, including a lab that already has a LIMS bridge?
   b. Must an HRP-only integration build M1 ABHA **creation**, or is verification enough? Is M4 API integration needed
      or is the NHPR portal enough?
   c. How do we verify the bearer token on callbacks and the consent-artefact `signature`? Is the transfer payload
      signed, and where?
   d. Which call issues the M4 (HPR/HFR) bearer token?
   e. Is there any way to un-link or retract a care context linked in error?
   f. Is the auto-link test (HIP_INTI_LINK_505) satisfied if linking waits for the patient's explicit agreement?
3. **Give one company person an HPR ID** with facility-manager rights (role 2 or 3) in the sandbox, so fictional
   **test labs can be registered in the sandbox HFR** and **linked to our bridge as HIP**. Pick lab names that fit
   15 characters with our suffix.
4. **Rent a small stable server with a public HTTPS address in India** for the sandbox callbacks (a tunnel only for
   quick trials, re-registering the URL each restart).
5. **Register for a SNOMED CT Affiliate Licence** on MLDS (free in India; 4–5 business days).
6. **Lawyer:** a data-processing contract template between us (processor/HRP) and each lab (fiduciary/HIP); the
   retention period and erasure under DPDP; whether the mandatory ABDM SMS and discovery are acceptable on shared
   phones without the patient's prior agreement; the aggregated public-health feed.
7. **Decisions for the owner:** (a) ask "add to ABHA?" at order time, at the result link, or both; (b) what happens
   when a linked report is withdrawn as "wrong patient"; (c) build ABHA creation or not (after NHA's answer);
   (d) PDF-only bundles first, or require labs to send a pathologist and conclusion from day one.
8. **Budget and documents for the exit (later):** an empanelled functional-testing agency, a CERT-In-empanelled WASA
   auditor working on our staging URL (one audit for the web app; any backend change means a new audit), the GSTIN
   certificate, the signed undertaking (posted in hard copy).

### 6.2 What we can build now, without sandbox access (all behind `ABDM_ENABLED`, tested against a fake gateway)

1. **ABDM client core:** host and `X-CM-ID` from configuration; session token cache driven by `expiresIn`; header
   builder (`REQUEST-ID` UUID, `TIMESTAMP` UTC with milliseconds and `Z` from the database clock); error parser
   (codes with or without `": "`, all body shapes); retry policy keyed on the action column; a hard **no-retry list**
   (OTP request/verify, enrolment); back-off on `ABDM-1022`/`1027`.
2. **Callback receiver:** its own router under the bridge base path; proxy rate limit; fail-closed checks (bearer
   present, `response.requestId` known and unhandled, `X-HIP-ID`/`X-HIU-ID` is one of our approved labs' HFR IDs —
   anything else logged by request id and dropped); deduplication on request id; immediate 202; work through the
   outbox. Tests that post a valid body without `Authorization`, a foreign facility header, a repeat and an
   out-of-order callback.
3. **A fake gateway** (local test double) implementing the documented M2 sequences: token → link → on_carecontext;
   hip/notify GRANTED/REVOKED/EXPIRED; HI request → our push → notify; discovery → init → confirm; sms/notify2. It must
   also send repeats, reordered callbacks and other organisations' callbacks.
4. **Tables:** request ledger (every `REQUEST-ID` sent, its call, facility, status); link tokens per (lab, patient)
   with expiry; care contexts per order (reference, display, linked state); consent artefacts (all fields in §2.5 +
   raw JSON + acknowledgement + state changes); health-information transfers (transaction, pages, per-care-context
   status, notify result). Append-only where the audit needs it.
5. **FHIR bundle builder** for DiagnosticReportRecord: Composition, DiagnosticReportLab with Observations from
   `result_values`, DocumentReference for the PDF, Patient, Practitioner, Organization (HFR identifier with the
   environment's system), ServiceRequest via `basedOn`, corrections as new versions (`meta.versionId`). Run the HAPI
   validator against `ndhm.in#6.5.0` in the test suite (offline package). Add the missing inputs to the lab upload: the
   results interpreter (pathologist name and registration) and a conclusion line.
6. **Fidelius-compatible encryption module** with test vectors generated by the Fidelius CLI run locally (Java), both
   directions, plus MD5 checksum and paging. Do not ship it until it round-trips byte-for-byte.
7. **ABHA handling:** capture and protect the ABHA address next to the number; RSA-OAEP-SHA1 helper with certificate
   caching (PEM armour added, validity window); ABHA number formatted with dashes before encryption; a deliberate
   check of Luhn vs Verhoeff once real numbers are seen.
8. **Discovery matcher:** strict match (mobile + name + gender + year of birth, verified identifiers weighted above
   declared ones), never returns orders whose latest answer is "no", OTP through our messaging adapter, answer within
   10 seconds.
9. **Egress client for `dataPushUrl`** with the same host checks as webhook delivery (no internal addresses), time
   limits that fit the 20-minute window, no patient data in logs.
10. **Operator screens:** a lab's ABDM readiness (HFR ID approved, bridge linked as HIP — read from
    `bridge-services` once we have access), and a list of failed or dropped callbacks.

### 6.3 Once sandbox access arrives, in this order

1. Session call; `PATCH` the bridge URL; prove a callback round trip (`bridge-services`).
2. Confirm a test lab appears as a HIP service on our bridge.
3. Prove RSA padding with the documented first call (mobile login OTP request returns a `txnId`).
4. ABHA verify on the patient page (number and address routes); store number + address + `kycVerified`.
5. HIP-initiated linking for one completed order; see it in the sandbox PHR app.
6. Consent from the sandbox PHR app → hip/notify → HI request → encrypted push → notify; the record opens in the PHR
   app.
7. SMS deep-link notify; user-initiated discovery and OTP linking.
8. Revocation, expiry, wider-than-allowed date range, repeated callbacks, a callback for a facility we do not serve.
9. M4 look-ups for the operator (if the token question is answered).
10. Walk the M1 and M2 test-case IDs (CRT_ABHA_*, HIP_INTI_LINK_504–506, USER_INIT_LINK_601–607,
    HIP_INIT_NOTIFY_HIECM, HIP_INIT_SHARE_CARECONTEXT) as a dry run before booking a testing agency.

---

## 7. Sources (all read 2026-11-28)

**ABDM developer portal** (read through its official markdown export and per-page `.md` routes):
- https://docs.abdm.gov.in/docs/hiecm/v3 — get started
- https://docs.abdm.gov.in/llms.txt and https://docs.abdm.gov.in/llms-full.txt — index and full export of every page
- Module indexes: https://docs.abdm.gov.in/docs/hiecm/v3/api/{gateway,m1,m2,m3,m4,p1,p2,p3,p4,record-share,scan-and-pay,scan-and-register}/llms.txt
- https://docs.abdm.gov.in/specs/hiecm-m2.yaml — M2 OpenAPI (rebuilt from NHA files fetched 2026-09-16)
- Concepts: /docs/hiecm/v3/concepts/gateway, /how-it-fits, /hip-hiu, /care-context, /linking, /consent, /data-flow,
  /encryption, /fhir, /callback-authenticity, /api-specifications, /abha-journey, /participants (citizen, doctor,
  hospital, lab, pharmacy, insurer, NHA, PHR)
- Getting started: /getting-started/sandbox, /first-fifteen-minutes, /build-it-well, /going-live, /security-audit,
  /glossary
- Milestones: /milestones, /milestones/m1, /m2, /m3, /m4, /p1, /p2, /p3, /p4
- Use cases: /use-cases, /use-cases/scan-and-register, /patient-record-share, /scan-and-pay
- Registries: /registries/abha, /registries/nhpr, /registries/nhpr/hfr, /registries/nhpr/hpr
- Reference: /reference/authentication, /reference/error-codes; module error pages /api/m1/errors, /api/m2/errors
- Resources: /resources/standards/fhir, /fhir/bundles, /fhir/nrces, /standards/loinc, /snomed-ct, /indian-code-sets,
  /bhts, /dicom; test cases /resources/test-cases/m1, /m2
- Troubleshooting: /troubleshooting, /callback-never-arrives, /accepted-then-nothing, /consent-stuck-requested,
  /everything-returns-401, /otp-never-arrives
- API endpoint pages (`.md`) for: gateway sessions and bridge calls; M2 link/carecontext, link/context/notify,
  sms/notify2, generate-token, the three user-initiated-linking replies, all ten M2 callbacks, the three HIP data-flow
  calls; all M3 calls and callbacks; record-share, scan-and-pay, scan-and-register, P3 and P4 calls; M4
  `MutipleHRPAddUpdateServices`, `search-facilities`, `searchByHprId`, `sendOtpToContact`, `validateOtp`, M4 overview
- UHI: /docs/uhi/v1 (get started), /docs/uhi/v1/services
- https://docs.abdm.gov.in/docs/whats-new (and dated entries 2026-10-05 to 2026-11-07), https://docs.abdm.gov.in/docs/support
- https://sbxai.abdm.gov.in — public landing text only (not signed up, no form opened)

**NHA documents:**
- ABDM, *Guidelines for HIPs, HRPs, HIUs and PHR Apps*, version 24 October 2022 —
  https://abdm.gov.in/strapicms/uploads/HIP_HIU_Guidelines_f85df336ec.pdf
- ABDM, *State Adoption: Overview and Pathways for HFR Registration* (undated deck) —
  https://abdm.gov.in/strapicms/uploads/HFR_Pathways_cbd50f5183.pdf
- NDHM, *Health Data Management Policy* — https://abdm.gov.in/strapicms/uploads/health_management_policy_bac9429a79.pdf

**NRCeS FHIR implementation guide v6.5.0** (pages partly read; each over 100,000 characters, first part read):
- https://nrces.in/ndhm/fhir/r4/profiles.html
- https://nrces.in/ndhm/fhir/r4/StructureDefinition-DiagnosticReportRecord.html
- https://nrces.in/ndhm/fhir/r4/StructureDefinition-DiagnosticReportLab.html
- https://nrces.in/ndhm/fhir/r4/StructureDefinition-ServiceRequest.html

**Other:**
- DevDiscourse, "JP Nadda launches Unified Health Interface for digital care", 29 June 2026 —
  https://www.devdiscourse.com/article/health/3942408-jp-nadda-launches-unified-health-interface-for-digital-care
  (live vs upcoming UHI services)
- Web searches (results only, not relied on unless listed above): ABDM HRP guidelines; UHI lab booking 2026; DHIS
  extension after September 2026.

**Repository files read:** `docs/superpowers/specs/2026-11-23-lab-order-network-design.md` (§1–3, §7, §8, §10–14),
`docs/research/03-order-network-abdm-uhi-and-incentive.md`, `docs/research/05-existing-pharmacy-and-abha-services.md`,
the plan-06 sections of `docs/superpowers/plans/plan-01-carry-forward.md`, and (to check gaps) `backend/app/orders`,
`backend/app/results/abha.py`, `backend/app/security/{crypto,verhoeff,identifiers}.py`.

### Pages I could not read, or claims I could not verify

- `abdm.gov.in:8081/uploads/...` refused connections; the same PDFs were read from the `abdm.gov.in/strapicms/uploads/`
  copies.
- Interactive pages (Quickstart runner, "Build a FHIR record") render in the browser and have no readable content.
- The NRCeS profile pages were cut off after 100,000 characters each; the elements quoted are from the readable part.
- HFR and HPR request/response shapes: the portal says to take them from "the health facility registry sandbox
  documentation", which I did not reach. The M4 token source is undocumented.
- Not opened on purpose: the sandbox sign-up form, the agent-setup prompt and the downloadable "skills" (not needed,
  and not to be run).
- **Unverified:** whether DHIS continues after September 2026 (no notice found); the 6–9 month certification estimate
  (still a vendor's figure); whether Fidelius keys interoperate with plain X25519 (my own knowledge, flagged in §4.5);
  whether the HIP signs the transfer payload; whether a facility may link two HRP bridges in practice; when UHI lab
  booking will launch. All request and response shapes are unconfirmed until called on the sandbox, as the portal
  itself warns.
