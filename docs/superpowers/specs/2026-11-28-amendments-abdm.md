# Amendments to the lab-order design — ABDM (plan 06)

**Status: PROPOSED — for the owner to confirm.** First written 2026-11-28 with the plan
`docs/superpowers/plans/2026-11-28-plan-06-abdm.md`. **As of 2026-12-02 Plan 06 Part A is BUILT against a fake gateway
only (§6, §7); review rounds 1, 2 and 3 are fixed (§8, §9, §10) — awaiting the coordinator's final check.** The approved
design (`2026-11-23-lab-order-network-design.md`, §8) is NOT edited. This note records where the ABDM research
(`docs/research/06-abdm-hiecm-v3.md`, read 2026-11-28) corrects or adds to it, and what was built. §2, §3, §7 and §8
below are corrected to match the code after round 3.

> **THE SHORT VERSION (read this; the detail is below)**
>
> **What changes:** Design §8 is right about the main idea. ABDM's own documents now say that one connection (a
> "bridge") can serve many labs, each publishing under its own facility id, and they give that role a name: Health
> Repository Provider (HRP). But §8 missed several hard facts:
> - Linking a report needs the patient's **ABHA address** (`name@abdm`), not only the ABHA number we store today.
> - ABDM **expects** three things that rub against our rules:
>   - reports linked automatically once saved;
>   - an ABDM text message sent to the patient's phone;
>   - answering "find my records" searches by phone, name, gender and year of birth.
> - ABDM has **no way to un-link** a report once it is in someone's ABHA record.
> - Holding reports for labs brings obligations: a written data-processing agreement with every lab, long-term storage,
>   and high uptime.
> - The ABDM step that includes "verify ABHA" may also require us to build **"create an ABHA" with Aadhaar**.
>
> **How the plan handles it:** every point where ABDM and our rules disagree is a SETTING. The recommended answer is
> the default, and the other answer stays possible without new code. Nothing goes to a real patient's ABHA record until
> the sandbox has proven the flows, NHA has told us how to check that its messages are genuine, and each lab has signed
> its agreement.
>
> **Eight decisions for you (the plan builds the recommended answer in brackets):**
> 1. **OD6-1 Link automatically, or only after the patient agrees for that order?** [Only after the patient agrees.
>    When the yes comes before the report exists, the link happens automatically when the report is saved. Ask NHA
>    whether that passes their test. Setting `ABDM_LINK_POLICY`.] **Corrected (review round 1, spec M-5):** a patient can
>    only answer before the report exists if they already hold the order's link (family orders; clinic orders where the
>    patient chose the lab through the link). On most clinic orders the first link arrives WITH the results, so the yes
>    comes after the report — and a clinic can NOT give it for them: a clinic's "yes" is only the clinic's statement (§9, Q-1).
>    `AUTO_UNLESS_DECLINED` is refused outside local/test until you and a lawyer decide (§8, P-20).
> 2. **OD6-2 ABDM's text message to the patient's phone (mandatory in their tests).** On a shared family phone it
>    reveals that someone had a test at that lab. [Send it only after the patient agreed, so the phone that agreed is
>    the phone that gets it. A lawyer must agree before sending it without agreement. Setting
>    `ABDM_SMS_NOTIFY_POLICY`.]
> 3. **OD6-3 Answering "find my records" searches from ABHA apps (mandatory).** [Answer only for orders whose patient
>    agreed. Match strictly. "Not found" and "found but declined" look the same. Setting `ABDM_DISCOVERY_POLICY`.]
>    **As built after review round 2 (P-1 tightened by Q-15, 2026-12-01):** an order is found from an ABHA app when
>    EITHER the patient confirmed that exact ABHA address with ABDM's code to the ABHA's own mobile (M1) on that order,
>    OR the order is confirmed to no ABHA yet, it CARRIES an ABHA number or address, ABDM's search VERIFIED an ABHA
>    number (the order's own, when the order carries one) and ABDM's login of the person matches — name (fairly
>    compared, §9 Q-3), gender and year of birth, and ABDM's verified mobile is the order's phone. **At the defaults an
>    order sent with NO ABHA is never found from an ABHA app** (under any setting): its patient confirms their own ABHA
>    on the results page instead (§9, Q-5). Every link from an ABHA app still needs the code sent to the order's phone.
>
> **OUR PRODUCT RULE for OD6-1 and OD6-3 (as built after round 2): a report is linked only to an ABHA address that has
> been PROVEN — by an OTP to the ABHA's own mobile (M1), or by ABDM's own login of that address in the person's ABHA app
> with an ABHA NUMBER that ABDM verified, the match and the order phone's code. A code to the order's phone, with or
> without typed-in demographics, never proves whose ABHA it is. An order already confirmed to one ABHA is never linked
> to another. Only the PATIENT's own act is their agreement — never a clinic's or an EHR's "yes".** Cost: a patient
> whose ABHA name is in another word order than the order's is not found from the ABHA app and confirms their ABHA on
> the results page.
> 4. **OD6-4 There is no un-link.** [Wait 60 minutes before linking a new report, so quick mistakes never reach ABHA.
>    If a linked report is withdrawn, serve nothing for it and list it for the operator. Ask NHA for an un-link
>    process. Settings `ABDM_LINK_QUIET_MINUTES`, `ABDM_WITHDRAWN_SERVE`.]
> 5. **OD6-5 Build "create an ABHA with Aadhaar"?** [Not until NHA says it is required. If it is, it gets its own
>    small plan, because it passes an Aadhaar number through our system (never stored, never logged).]
> 6. **OD6-6 What holding reports for labs (HRP) means.** [No real lab's report is linked before that lab signs a
>    data-processing agreement drafted by a lawyer. Published reports are never deleted until the lawyer and NHA name
>    the retention period. No "public-health data feed" until a lawyer checks it. Setting `ABDM_REQUIRE_LAB_DPA`.]
> 7. **OD6-7 What happens when a patient says "no" after the report was added.** [We stop sending it to anyone from
>    that moment and tell the patient plainly that copies already fetched by an ABHA app stay there. There is no
>    setting: your rule 8 decides this. Confirm the wording.]
> 8. **OD6-8 Full structured results, or the PDF only?** ABDM wants a signing pathologist and a short conclusion for
>    structured results. The conclusion is lab text that the patient will read in their ABHA app. [The lab may send
>    them; when it does not, we send the PDF only. Require them before certification, because NHA expects structured
>    data within a year of it. Setting `ABDM_STRUCTURED_REPORTS`.]
>
> **Also yours to confirm — answers built for you as recommended unless you say otherwise:** the reviewers' questions
> answered in **§8** (round 1), the table in **§9** (round 2, 12 answers) and the table in **§10** (round 3), and ONE new
> question: **Q-R3-1** (how a clinic corrects a patient's name, gender, birth date or age — §10). Since round 3 EVERY
> ABHA check compares the person (gender, birth year, name), a wrong ABHA can be undone (the sender before linking, the
> network operator after), and a clinic's or EHR's "agree" is refused (§10).
>
> **What only NHA can answer** (draft ticket `docs/research/07-nha-support-ticket-draft.md`):
> - Q1: may one bridge serve many independent labs?
> - Q2: is "create ABHA" required?
> - Q3: how do we check that ABDM's messages are genuine?
> - Q4: which token is used for the registry look-ups?
> - Q5: is there an un-link?
> - Q6: does "agreement first" pass the auto-link and text-message tests?
> - Q9: what are the rate limits?
> - Q10: what is the retention period?
> - Q12: how do minors get an ABHA?
>
> **What only a lawyer can answer:**
> - the data-processing agreement template (lab = data fiduciary, network = processor);
> - the retention period versus DPDP erasure;
> - ABDM's text message and "find my records" on shared phones without prior agreement;
> - the aggregated public-health feed.

---

## 1. Where the research corrects design §8 (each item for you to confirm)

| # | Design says | The research found | What the plan does |
|---|---|---|---|
| A-1 | §8.1 "ABHA number / address", but the orders store only the number | Linking (`generate-token`, `link/carecontext`) and consent artefacts name the patient by **ABHA address**. | Capture the address (from the sender, and from ABDM's verified profile), protected exactly like the number. Link only with a VERIFIED address (P6-14, P6-16). |
| A-2 | §8.1 "verify it with an OTP" | ABDM's milestone M1 bundles verification with **ABHA creation by Aadhaar OTP**, listed as mandatory for private integrators, with NHA's verbatim consent text. | Verification only; creation waits for NHA's answer (OD6-5). |
| A-3 | §8.1 "the role ABDM calls a Health Repository Provider" | Confirmed by NHA's 2022 guidelines ("a hosted LIMS provider … any lab using this LIMS software can rapidly become a HIP"). But an HRP **must follow every HIP rule**: link every new record, send ABDM's text when only a mobile is known, answer discovery, keep high uptime, share structured data within a year, keep records long-term, move them if we stop, and possibly feed aggregated public-health data. **The lab is the data fiduciary; we are its processor**, so a written contract is needed with each lab. This also partly answers design §14.6. | Readiness requires a recorded DPA (P6-29); a never-delete rule for published reports (P6-36); the public-health feed is not built (OD6-6). |
| A-4 | §8.2 "Agreement is asked per order" | ABDM's test HIP_INTI_LINK_505: "Linking … should be done automatically once records have been saved". | Keep per-order agreement. **Corrected (round 1 M-5, round 2 M-5):** only a patient who already holds the order's link (family orders; a clinic order whose patient chose the lab through the link) can agree before the report exists — then linking follows the save; on most clinic orders the yes comes with the results link, after the report. Ask NHA (OD6-1). |
| A-5 | Not in §8 | Two more **mandatory** behaviours: ABDM's SMS deep link when only a mobile is known (test HIP_INIT_NOTIFY_HIECM), and answering user-initiated discovery within 10 seconds (USER_INIT_LINK_601–607). Both conflict with §7.5 ("a phone is a contact, not an identity") and with "agreement first". | Settings with strict defaults (OD6-2, OD6-3). |
| A-6 | §4.2b "if the original was published to ABHA, the corrected one is published as its replacement" | ABDM documents "care context changed" (`context/notify`) but **no call to remove a care context**. A correction is served on the next fetch; copies already fetched stay; a "wrong patient" withdrawal leaves its display name in the wrong person's ABHA app. | Corrections: notify + serve the new version. Withdrawals and a later "no": stop serving, list for the operator, a quiet period before linking, bland display names (OD6-4, OD6-7). |
| A-7 | §8.2 "a small test server or a secure tunnel" | Right, but: ABDM calls fixed paths under our base URL (`/api/v3/...`, outside our `/api/v1`); a tunnel's URL must be re-registered (`PATCH bridge/url`) after every restart; callbacks arrive out of order and more than once; another organisation's callbacks were seen on a shared sandbox bridge; discovery must be answered within **10 s** and a record transfer finished within **20 minutes**. | Its own callback router at `/abdm`, fail-closed checks, deduplication, an immediate 202, a dedicated fast worker loop (P6-3..P6-5, P6-32). Hosting needs a stable public HTTPS address in India. |
| A-8 | §7.2 "helping a lab get its HFR ID" | Heavier than that: each lab needs an Aadhaar-authenticated person with an HPR facility-manager role, an HFR registration with photos, state verification and a final "submit", then a link of the facility to our bridge with a patient-facing name of **15 characters or fewer**. Sandbox and production registries are separate. | Readiness inputs per lab (patient-facing name, bridge check, DPA). Lab onboarding stays manual for test labs (Part B, B2). |
| A-9 | §8.1 "FHIR R4 DiagnosticReport bundle" | ABDM's lab profile requires a **results interpreter** (in practice the signing pathologist) and a **conclusion**. We capture neither. A PDF-only record is allowed at first; structured data is expected within a year of certification. | Optional pathologist and conclusion on the lab's upload; a PDF-only bundle when they are missing or any value lacks a LOINC code (OD6-8). |
| A-10 | §8.1 "look up a member's facility/doctor ID during verification" | ABDM does not document which token the registry (M4) calls need. HFR's "nearby" search returns nearest-first, which must never feed our lab list. | Not built until NHA answers (Part B, B10); extra evidence only, never ranking. |
| A-11 | §8.2 "certification starts as soon as this design is approved" | Sandbox access itself is **gated by a Health Tech Committee approval**. Certification needs a paid functional-testing agency, a **CERT-In-empanelled WASA security audit** of a staging URL (any backend change needs a new audit), a GSTIN certificate and a signed undertaking sent in hard copy. | Owner actions (research §6.1); the plan's Part B waits for access. |
| A-12 | §8.3 "Verhoeff check digit, warn mode" | ABDM v3 says ABHA numbers use **Luhn** (Aadhaar uses Verhoeff). | Keep warning only; decide on the first real sandbox numbers (P6-35, B3). |
| A-13 | Not in §8 | Two specific encryption schemes: RSA-OAEP with **SHA-1** for identifiers sent to the ABHA service, and the "Fidelius" key agreement (Curve25519, HKDF, AES-GCM, a fresh key per transfer, an MD5 checksum) for records. One open contradiction: the concept page says the HIP signs the payload, but the transfer body has no signature field. | Both built and tested; Fidelius proven byte-for-byte against the reference tool before it is trusted (P6-22). The signature question goes to NHA (Q3). |
| A-14 | §7.5 "doctor-ordered results reach the family app through ABHA" (later) | ABDM fixes a product's role for life: **our network is an IMS (software acting for care providers) and must never also be a PHR app**. The family app must register and certify on its own (all four login routes, the consent screens). | No PHR features in the network; the family app's ABDM work is its own project. |
| A-15 | Design §1/§5 (neutrality) | ABDM does **not** route orders. Its order network (UHI) lists lab booking as "upcoming", not live. | No overlap today; never let any ABDM ordering (HFR nearby search) feed our lab list. |
| A-16 | Consent (§8.2) | Two layers: ABDM's consent artefact (granted in the patient's ABHA app, with a date range, an expiry and revocation; **the HIP must track expiry itself**) sits ON TOP of our per-order agreement. A request for records wider than the artefact is refused, not trimmed. | Every artefact and every state change stored append-only; requests validated strictly (P6-18, P6-19). |
| A-17 | §9.4 DHIS | The latest notice counts only **KYC-verified** ABHAs. | `kycVerified` stored with each verification for the DHIS report (P6-14). |
| A-18 | §7.5 minors | A child ABHA can be created only by government integrators. A minor's report may therefore have no ABHA path through us. | Nothing to build; NHA question Q12; worth saying in the family-app documents. |
| A-19 | §10 module `connectors/abdm` | The plan names it `app/abdm/` (as the plan-07 carry-forward already does) and puts the FHIR builder in `app/fhir/`, so that an NHCX claims module could reuse it without touching ABDM code. | Naming only. |
| A-20 | Research §6.2.1 "TIMESTAMP from the database clock" | On the dev machine the Docker VM's clock lags by up to 15 minutes (NB-020), which ABDM would refuse (`ABDM-1016`). | The header uses the host clock (NTP-synced); the operator status shows the gap (P6-10). |

## 2. Rules for the network that follow (proposed)
1. Nothing is linked to a patient's ABHA record unless ALL of these hold:
   - the latest answer allows it under the chosen policy;
   - the report is current;
   - the lab is ready (approved HFR id, linked to our bridge as HIP, agreement signed);
   - the patient's ABHA has been PROVEN: by a code to the ABHA's own mobile (M1), or by ABDM's login of that address
     in the person's own ABHA app with an ABHA number ABDM verified (the order's own when it carries one), the match
     and the order phone's code — only for an order that carries an ABHA (§8 P-1, C-13; §9 Q-15);
   - no current report is still inside the 60-minute quiet period (every path: our link, the ABHA app's link and
     serving records — §8, P-4).

   All of this is checked again at the moment of sending.
2. **Corrected in review round 2 (Q-1, Q-2).** Only the PATIENT's own act is their agreement: their answer through
   the order's link (on the order's phone), their answer on their own results route with ABDM's code, or linking from
   their own ABHA app; on a family order for the account holder or a child, the family app's answer too. A clinic's or
   an EHR's "yes" — even sent with an ABHA code — is only the clinic's statement (an audit row), never the patient's
   agreement (design §8.2 [LAW]). On an adult relative's order the app's "yes" never counts, and once the relative has
   answered themselves (by any of their own channels) the app can no longer answer (409). The relative can link from
   their own ABHA app only after saying yes through our link first (R1-35).
3. A report counts as "published to ABHA" only when ABDM confirms it. That fact is recorded once per report chain, so
   corrections never count again (plan 07's DHIS report and usage counts read it).
4. When a patient says "no" or a lab withdraws a linked report, we stop serving it at once and say so honestly.
5. ABDM being down, slow or throttling never delays an order, a result, a critical alert, a text or a webhook.
6. No real report is served to a real requester before NHA's way to check that callbacks are genuine is built
   (plan 06 Part B, B8).

## 3. Costs you should know about
- **Until NHA publishes its key** (Q3), a forged consent notice from someone who knows our callback address and a lab's
  facility id cannot be told apart from a real one. The plan blocks real use until it is fixed (B8). In the sandbox,
  the risk is accepted.
- **Discovery matching** (§9, Q-3, Q-15): a patient whose name is in another word order than the clinic's, or whose
  order carries no ABHA, or only an age, is not found by searching from an ABHA app (and ABDM is not asked to text
  them). They confirm their ABHA on the results page instead (their own, on an order sent without one — §9, Q-5).
  Discovery needs ABDM's verified copy of an ABHA number; if ABDM's real messages do not carry it (unconfirmed until the
  sandbox), unbound orders are found only after the results-page confirmation.
- **A clinic cannot say yes for its patient** (§9, Q-1): on clinic orders nothing reaches ABHA until the patient
  answers through their link.
- **ABDM cannot be switched on outside local/test at all** until Part B confirms ABDM's formats and keys (§9, Q-14).
- **One approved lab per HFR id** (§8, P-5): a chain with branches needs one HFR id per branch.
- **Multi-test reports reach ABHA as PDF only** (§8, P-7) until structured multi-test bundles are built.
- **The 60-minute quiet period** delays every report's arrival in ABHA by an hour (setting; 0 = no delay).
- **Lab onboarding to ABDM** needs real people with Aadhaar-based registry roles at each lab. That is slow, and it is
  outside our control.
- **Certification** has external costs and lead times: a testing agency, a CERT-In auditor, and a committee
  demonstration.

## 4. Owner actions with long lead times (from research §6.1)
1. Sandbox access (applied for: product APP-2026-17073; business verification under review).
2. Send the NHA ticket once the portal allows it (`docs/research/07-nha-support-ticket-draft.md`).
3. One company person with an HPR id and facility-manager rights in the sandbox, to register test labs and link them
   to our bridge.
4. A small, stable server in India with a public HTTPS address for sandbox callbacks.
5. A SNOMED CT Affiliate Licence from MLDS (free in India; 4–5 business days). The bundles use SNOMED codes.
6. A lawyer: the DPA template; retention versus DPDP; ABDM's text and discovery on shared phones; the public-health
   feed.
7. Later: a budget for the testing agency and the WASA audit; the GSTIN certificate; the signed undertaking.

## 5. Settings that carry your answers (all in `backend/.env.example` once built)
| Decision | Setting | Built default |
|---|---|---|
| OD6-1 | `ABDM_LINK_POLICY` = `PER_ORDER_AGREEMENT` / `AUTO_UNLESS_DECLINED` | `PER_ORDER_AGREEMENT` |
| OD6-2 | `ABDM_SMS_NOTIFY_POLICY` = `OFF` / `AFTER_AGREEMENT` / `ALWAYS` | `AFTER_AGREEMENT` |
| OD6-3 | `ABDM_DISCOVERY_POLICY` = `OFF` / `STRICT_AGREED_ONLY` / `STRICT_UNLESS_DECLINED` | `STRICT_AGREED_ONLY` |
| OD6-4 | `ABDM_LINK_QUIET_MINUTES`; `ABDM_WITHDRAWN_SERVE` = `NOTHING` / `ENTERED_IN_ERROR` | `60`; `NOTHING` |
| OD6-5 | `ABHA_CREATION_ENABLED` (true is refused: not built) | `false` |
| OD6-6 | `ABDM_REQUIRE_LAB_DPA` (false allowed only in local/test) | `true` |
| OD6-8 | `ABDM_STRUCTURED_REPORTS` = `WHEN_AVAILABLE` / `REQUIRED` | `WHEN_AVAILABLE` |

## 6. Tested and NOT tested (Part A, first written 2026-11-29; corrected after review round 3, 2026-12-02 — each round's own lists are in §8, §9 and §10)
**Tested — against OUR FAKE GATEWAY only** (`backend/tests/fake_abdm`, in-process in the suite and as a process on
127.0.0.1:8350 for the live check): the request ledger (one REQUEST-ID per row, 5xx retries with the same id, 1016 →
a new row, 1022 back-off and 1027 24-hour block, never-retried OTP calls), the callback receiver (202 always, repeats
dropped, foreign facility / no bearer / bad token / too large → dropped with metadata only, RS256 callback tokens
verified with the fake's TEST key), M1 ABHA verification (RSA-OAEP-SHA1, budgets per order, sender and patient, an
atomic claim of the code), HIP-initiated linking, notify after a correction, the SMS link, the gate re-checked at
sending, "no" after linking, consent artefacts (REVOKE wins over a late GRANT), record requests validated never trimmed,
Fidelius-encrypted transfers decrypted by a fake HIU (checksums, pages, deadline, private push addresses refused),
discovery and OTP linking (strict, no oracle, late answers dropped), the operator's ABDM API and CLI, isolation from
orders/results/billing, outages (an unreachable or silent gateway never slows an order, a report or an answer), leak
scans of logs and tables. Live: `scripts/verify/abdm-check.sh` — 22 steps in Part A, 27 since round 3 — PASSED (0 ERROR
lines; round 3's runs in the status entry).

**NOT tested:**
- **no call to real ABDM** (sandbox access not granted yet — Part B, B1–B11); every message shape is UNCONFIRMED
  (fixtures written from the research, each marked);
- no real PHR (ABHA) app, no real HIU;
- **Fidelius encryption byte-for-byte against `fidelius-cli`: NOT done** — it needs your permission to download the tool
  (scripts `scripts/abdm/fetch-tools.sh` and `make-fidelius-vectors.sh` refuse to run until then). Proven instead by
  round trips and independently derived known-answer vectors (RFC 7748, RFC 5869, AES-GCM test case 15);
- **FHIR bundles with the HL7 FHIR validator: NOT done** (same permission needed); our own structural check runs in the
  suite; nothing is validated by NRCeS;
- **callback authenticity against ABDM's REAL keys: NOT done** — our verifier checks RS256 tokens against configured
  keys (the fake's test key); B8 must bind it to NHA's published keys before any real report is served. Consent
  artefact signatures ARE verified (round 2, Q-14: RS256 over the signed consent detail — OUR reading of ABDM's format,
  checked against the fake's key only); an artefact that does not verify is never served; ABDM cannot start outside
  local/test until Part B confirms the formats (the B8 gate, §8 and §9);
- ABHA creation (OD6-5) and M4 registry look-ups: not built;
- the web pages (the patient's "confirm your ABHA" page, the operator's ABDM pages): not built (web plan);
- production hosting, a public HTTPS callback URL, proxy limits on `/abdm/*`.

## 7. As built
**Settings (defaults = the recommended answers):** §5's table, plus `ABDM_CALLBACK_TOKEN_VERIFY` (`JWT` required
outside local/test: the API refuses to start otherwise), `ABDM_CALLBACK_TOKEN_ISSUER/AUDIENCE/PUBLIC_KEYS/JWKS_URL`,
and the ABHA-code budgets (each a setting): per order and initiator 3 a day; per (sender, ABHA) 3; senders' backstop per
ABHA 10 (`ABHA_VERIFY_SENDER_OTP_PER_ABHA_PER_DAY`); patients' per ABHA across all orders 5
(`ABHA_VERIFY_PATIENT_OTP_PER_ABHA_PER_DAY`); patients' per (order phone, ABHA) 3
(`ABHA_VERIFY_PATIENT_OTP_PER_PHONE_PER_ABHA_PER_DAY`).

**Decisions taken while building (each in the ledger `.superpowers/sdd/2026-11-28-plan-06-abdm/progress.md`):**
- **Callbacks are verified, not trusted** (security review C-1..C-5): a bearer token must be a valid RS256 JWT from the
  configured issuer for our audience; cheap header checks and a 256 KB cap before the body is read; key fetching
  rate-limited; any malformed token → dropped. B8 still has to bind it to ABDM's real keys.
- **No Java, no child process** (C-3): the encryption runs in Python only; secrets never go on a command line.
- **ABHA codes go only to the ABHA the order carries** (C-6, C-7): never to an address typed into the request; a code is
  claimed atomically before ABDM is asked (two clicks never send two checks); "ABHA not found" looks exactly like a
  sent code; a sender must put the ABHA address on the order first.
- **Only the sender acts** (C-8): verification from the sender side follows the same rules as cancel (a doctor who may
  see a colleague's order cannot act on it; a family app names the person acting).
- **One gate, two questions** (C-9, C-10, C-11; corrected in round 1, P-1/C-13, and round 2, Q-1/Q-2/Q-15): whose
  "yes" counts (only the patient's own act — their answer through the order's link, their own results route, or their
  link from their own ABHA app; the family app's on a SELF or child order; never a clinic's or EHR's; on an adult
  relative's order never the app's, and the relative can start from their ABHA app only after their yes through our
  link) and which ABHA the record may go to (an address PROVEN by M1, or by ABDM's login with ABDM's verified ABHA
  number — see the box above). Discovery never re-binds an order already confirmed to another ABHA. The SMS link asks
  the same agreement question (P-2) and is sent only when discovery could find the order (Q-3).
- **What is possible at the DEFAULT settings (round 2, Q-4; corrected round 3, spec M-6):** an order WITH an ABHA
  (number or address): linked after the patient's own yes and ABDM's code to the ABHA's own mobile (our page) — the
  ABHA's verified details must be the patient's (round 3, S-1). From their ABHA app, only when the order has a birth
  date AND ABDM's search VERIFIED an ABHA number: for an order carrying a NUMBER, that number must be the order's; for an
  ADDRESS-only order, ABDM must verify SOME ABHA number and the address the person logged in with must be the order's. An order sent with NO ABHA: never from the ABHA app; the
  patient confirms their own ABHA on the results page (or the clinic adds it, `PATCH /orders/{id}/abha`).
- **Under `AUTO_UNLESS_DECLINED`** a never-asked order is linked but not counted as a publication until the patient
  agrees (plan 07's database rule; A9-3).
- **Withdrawn reports:** a linked report that is withdrawn is never served again and is listed for the operator (wrong
  patient first); a withdrawal that restores the previous version announces it again.
- **Transfers:** pages hold whole reports; a report larger than ABDM's (unknown) page limit goes alone in one page
  (B5 measures the limit). A crashed transfer restarts from page 1 with a fresh key.
- **Discovery answers late are dropped** (a late answer is worse than none).
- **Each ABDM call has one overall deadline** (found by the outage test).

**Questions added for you:** none beyond OD6-1..OD6-8 here; the product rule for whose ABHA and whose "yes" is the box's
(as built after round 3); the reviewers' questions are answered in §8, §9 and §10, with Q-R3-1 open.

## 8. Review round 1 (2026-11-29) — what changed, what it costs, and the answers to the reviewers' questions
Three independent reviewers (spec, security, data) found 2 Critical problems (the same one, found twice), 30 Important
ones and 31 Minor ones. The coordinator ruled on each (P-1..P-21, C-12, C-13). **Every ruling below is built and tested
against the FAKE gateway only**, and each one can be reversed. The ledger
(`.superpowers/sdd/2026-11-28-plan-06-abdm/progress.md`, rulings R1-1..R1-46, including R1-44 — 0067 lets a publication
time lie up to 5 minutes BEFORE its order, the two clocks' difference — and R1-46 — 344 dev "TEST ONLY" labs switched
off as housekeeping, their audit rows written in round 2) has the builder's detail. **Rulings P-1, P-3 and C-13 below
were changed by round 2 (§9, Q-1 and Q-15); read §9 first.**

**The Critical one first**
- **P-9 — a withdrawn or expired consent now stops every transfer at once.** Before, a patient could withdraw their
  consent in their ABHA app and we would still send the records already queued. Now the consent, the patient's
  agreement, the proof of their ABHA, the quiet period, the lab and the 20-minute deadline are re-checked under a lock
  right before EVERY page is sent, and a withdrawal notice cancels queued and half-sent transfers in its own database
  transaction (owner question Q-4: yes, stop mid-way). *Cost:* one extra database check per page. *If it went wrong:*
  an HIU would receive half a transfer and be told FAILED — never records after the withdrawal.

**Who may link, and to which ABHA**
- **P-1 — the ABHA app can find and link a lab report again (OD6-3), without weakening the "proven ABHA" rule.** An
  order confirmed to no ABHA yet can be linked from the person's ABHA app when ABDM's own login of that person matches
  strictly (name, gender, year of birth, ABDM's verified mobile = the order's phone) and they enter the code we text to
  the order's phone. That login becomes the proof (`ABDM_LOGIN_DISCOVERY`). An order already confirmed to another ABHA
  is never offered. The person linking from their own ABHA app is their own act (`ABDM_PHR_LINK`). *Cost:* names
  spelled differently are not found. *If it went wrong:* a stranger with the same name, gender, birth year AND access
  to the order's phone could add the report to their ABHA — which is why C-13 adds the number check, and round 2 (Q-15)
  requires ABDM's verified number for EVERY such link. **Corrected certification claim (round 2, Q-4):** what is shown on
  the fake gateway is the SMS deep link followed by discovery and the OTP link for an order that carries an ABHA
  number, a birth date and the patient's name (USER_INIT_LINK_601–607 shapes). HIP_INIT_NOTIFY_HIECM as NHA defines it
  ("we have a mobile, no ABHA") is NOT satisfied: an order with only a mobile is never texted and never found (Q-15);
  NHA's real tests are still to come (Part B).
- **C-13 (coordinator, mid-round) — an order that carries an ABHA number is linked from the ABHA app only when ABDM
  verified that same number.** No number, or another one, finds nothing. ~~An order sent with no ABHA at all may still
  be linked on the strict match and the phone code~~ — **reversed by round 2 (Q-15):** an order sent with no ABHA is
  never linked from an ABHA app, under any setting; its patient confirms their own ABHA on the results page.
  *Cost:* see §3 (unconfirmed whether ABDM sends the number).
- **P-2 — the ABDM text message asks the same question as linking.** On an adult relative's order, the family app's
  "yes" alone never sends ABDM's text to the relative's phone; the relative's own "yes" does.
- **P-3 — a sender's ABHA code check proves the ABHA, not the holder's agreement.** ~~A clinic's "yes" sent with the
  code counts on its own orders~~ — **reversed by round 2 (Q-1):** a clinic's or EHR's "yes" is only its statement; the
  patient's own act is needed. A family app's "yes" is the app's answer and never counts for an adult relative. Only
  the patient's own results route records the holder's own answer.
- **P-4 — the quiet period has no side doors.** A report younger than 60 minutes is neither linked (our link or the
  ABHA app's), nor announced, nor served in a transfer (it is skipped and marked "not yet available").
- **P-5 — one approved lab per HFR id** (owner question Q-2/Q-6: yes). The database refuses a second approved lab on the
  same HFR id and the operator's approval answers 409 `HFR_ID_IN_USE`. **Existing duplicates** (the dev database had 30
  test labs on one id and 22 on another, all left by live checks): the earliest-approved lab keeps the id; every later
  one loses it, with an audit row each. *Cost in a real deployment:* a lab that loses its HFR id stops ABDM linking and
  serving until the operator gives it its own. Production holds no such duplicates today.
- **P-6 — the adult relative is told the real next step:** "your answer is needed" (`WAITING_FOR_YOUR_ANSWER`) once
  their ABHA is confirmed, never "please confirm your ABHA" again.
- **P-7 — the lab knows what reaches the patient's ABHA:** the upload says the conclusion and pathologist reach the
  patient's ABHA app; the withdraw route says what a withdrawal can and cannot undo. Under `REQUIRED`, only single-test
  reports (the only ones built as structured records) must carry them; multi-test reports go as PDF only. *Carried
  forward:* structured multi-test bundles (ask NRCeS, spec Q-5).

**Records sent to requesters (HIUs)**
- **P-10 — fail closed on the patient:** a consent whose patient cannot be read, or differs from the ABHA the report was
  linked to, serves nothing.
- **P-11 — a fresh encryption key for every page, one report per page** (security question 2, built as recommended;
  Part B must confirm HIUs accept it). No key and nonce pair is ever used twice.
- **P-18 — a suspension never cuts a patient off** (data question Q-1: yes, as recommended). A suspended lab's records
  already in ABHA keep being served; only new linking stops. One missed bridge check never stops serving; only a
  confirmed removal for 72 hours does (`ABDM_BRIDGE_REMOVAL_GRACE_HOURS`). ABDM is told "declined" only when the patient
  really declined; otherwise the true reason.
- **Consent frequency** (security question 3): recorded now; enforced only when `ABDM_ENFORCE_CONSENT_FREQUENCY=true`
  (default false until Part B confirms what ABDM's "repeats" means). *Cost while off:* a requester may ask again inside
  the consent's window.
- A broken HIU key is refused once with a reason; the database ties every transfer to its consent's lab; a repeated
  request is answered again with the first answer.

**Messages from ABDM**
- **P-12 — a dropped message never uses up its request id,** so ABDM's genuine retry after a forged or broken post is
  processed.
- **C-12 (coordinator) — a message with a valid token is never rate-limited.** The per-address limit only cuts the cost
  of FAILED posts (no row, no log line, a count). The address is taken from a trusted proxy only
  (`ABDM_TRUSTED_PROXIES`); unknown → no limiting. Dropped posts are kept as at most 20 rows a minute per reason, the
  rest counted (`abdm_callback_drop_counts`, kept 30 days).
- **P-13 — tokens must be short-lived** (issued-at required, at most 10 minutes long, at most 60 s in the future).
- **P-16 — an answer that arrives while we wait to retry is kept** (the retry is cancelled); an answer of the wrong kind
  changes nothing.
- **P-14, P-17, P-19 — nothing stalls the loop:** discovery uses two indexed look-ups (20,000 unrelated orders cost the
  same as none), at most 10 searches a minute per ABHA address; the worker runs separate lanes (outgoing calls, inbox,
  discovery, transfers, clean-up) so a withdrawal never waits behind searches or a hung gateway; the 10-second answer
  budget counts from when the search ARRIVED; throttling (ABDM-1022) never uses up a row's tries but ends after 120
  minutes (`EXPIRED_THROTTLED`, listed for the operator); a clock-skew refusal (ABDM-1016) gets one replacement, then
  `CLOCK_SKEW` for the operator; a host that keeps timing out is paused. Discovery bodies of searches are purged after
  7 days.
- **P-20 — `AUTO_UNLESS_DECLINED` is refused outside local/test** (data question Q-3, OD6-1): linking unless the patient
  said no is opt-out, not consent (product rule 8). It stays possible for test labs. **Under that setting (data M-11)**
  a link that did happen has no "published to ABHA" row until the patient later says yes, so billing and DHIS skip it
  (correctly); the question "what reached ABHA" must be answered from the care-context history (LINKED events), not
  from the publication count.

**Smaller fixes (all built):** a later "yes" after a "no" resumes and the text says so (M-2); a withdrawn only report
shows "withdrawn by the lab" instead of "added" (M-3); every patient error says what to do next (M-4); every outgoing
ABDM message is written in ONE module, each field marked "named in the research" or "unconfirmed" (M-7,
`backend/app/abdm/shapes.py`); labs can read their own ABHA readiness (`GET /api/v1/lab/abdm/readiness`, M-9); an
all-digit ABHA address of 12 or more digits (Aadhaar-shaped) is refused; one code budget per ABHA across the number
and address routes; a link-init refusal looks exactly like "not found"; ABDM calls ignore proxy settings in the
environment; a restored report is announced again; a migration downgrade that would lose texted link codes is refused;
the live check uses a fresh test ABHA per run and keeps no tokens on disk (P-8). **DHIS "KYC-verified only" (spec
M-6) is NOT wired:** the KYC flag exists only for M1-confirmed ABHAs (ABDM's search messages carry none) and its
meaning is unconfirmed until the sandbox; the DHIS report keeps counting every publication and says NHA's own count
decides (carried forward).

**Required before ANY real record is sent (added to Part B, B8 — P-13; made a hard gate in code by round 2, Q-14):**
1. bind unsolicited messages (consent notices, record requests) to ABDM's SIGNED consent artefact by verifying its
   signature with NHA's key — the verifier seam is built (RS256 over the consent detail, tested with the fake's own
   key); an artefact whose signature does not verify is stored and never served;
2. a replay defence for tokens across different message bodies — built (a store of each token with its body's digest
   for the token's lifetime);
3. NO data push to any requester address until both exist. **As built in round 2:** the API REFUSES to start with ABDM
   on outside local/test unless the token verifier, the signature verifier and the replay store are configured AND
   Part B has confirmed ABDM's real formats in code (`ABDM_B8_FORMATS_CONFIRMED`, false today) — so ABDM cannot start
   in staging or production at all yet (tested). Round 1's sentence saying this was already true was wrong: a
   JWT-configured production start was accepted (security review round 2, I-2).

**Answers to the reviewers' owner questions (built as recommended unless you say otherwise)**
| Question | Answer built |
|---|---|
| Spec Q-1 (C-11 vs certification) | Resolved by P-1 + C-13: the ABHA app path works again with ABDM's login as proof; the SMS link is sent only when the shared gate allows it. Still ask NHA (ticket). |
| Spec Q-2 (the patient adds their own ABHA) | Built in round 2 (Q-5): the patient confirms their OWN ABHA on an order sent without one (the API; the page is web-plan work). |
| Spec Q-3 / security Q1 (whose yes) | Round 2 (Q-1): only the patient's own act; a clinic's yes is its statement only. |
| Spec Q-4 (quiet period everywhere) | Yes (P-4). |
| Spec Q-5 (structured multi-test) | Carried forward; ask NRCeS before `REQUIRED` is switched on. |
| Spec Q-6 / data Q-2 (duplicate HFR ids) | One approved lab per HFR id (P-5). |
| Spec Q-7 (5 codes a day per ABHA) | Kept, now shared by the number and address routes; an operator view of "budget hit" is carried forward. |
| Security Q2 (key per page) | Yes (P-11); Part B confirms HIUs accept it. |
| Security Q3 (consent frequency) | Recorded; enforced behind a setting, default off until Part B. |
| Data Q-1 (suspended lab) | Already-linked records stay served (P-18). |
| Data Q-3 (AUTO_UNLESS_DECLINED) | Test labs only (P-20). |
| Data Q-4 (stop mid-transfer) | Yes (P-9). |

**Tested for round 1 (fake gateway only):** 2060 automated tests (+1 skipped: the HL7 validator, not downloaded), two
full runs both passed with equal host, database and MinIO clocks; every fix written test-first (RED log kept); 135
mutations (both reviewers' sets adapted plus the builder's) all killed except 9 proven equivalent; `abdm-check.sh` passed
three times back to back, and the seven other live checks passed, 0 ERROR lines.
**NOT tested:** any call to real ABDM; whether ABDM's real search messages carry a verified mobile and ABHA number
(P-1 and C-13 depend on it); per-page key material at a real HIU; callback tokens against ABDM's real keys and the
three B8 must-haves; Fidelius against `fidelius-cli`; the web pages; the per-address limits with more than one worker.

## 9. Review round 2 (2026-12-01) — what changed, what it costs, and the answers to the reviewers' questions
Three reviewers found 0 Critical, 14 Important and 24 Minor problems; an automated security review of the round-2
commits found four more (Q-16..Q-19). The coordinator ruled (Q-1..Q-19); every ruling below is **built and tested
against the FAKE gateway only**, and each can be reversed. The ledger (rulings R2-1..R2-32) has the builder's detail and
the cost of each.

**Whose "yes" counts**
- **Q-1 — only the patient's own act is the patient's agreement (P-3 reversed; design §8.2 [LAW]).** A clinic's or an
  EHR's "agree", even with ABDM's code, is recorded as the clinic's statement (an audit row) and never as an agreement;
  the database refuses new clinic answers and the gate never counts the round-1 ones. The patient's own answer through
  their link, their own code check, a link from their own ABHA app, or (SELF and child family orders) the family app's
  answer, count. Every answer row now records the question it answered. *Cost:* on clinic orders nothing reaches ABHA
  until the patient answers. *If you want the clinic rule back:* it needs your decision AND a lawyer's, and a text to
  the patient each time (spec Q-1).
- **Q-2 — the family app can never overturn a person's own answer.** Once an adult relative has answered themselves
  (link, code, or their ABHA app), the app gets 409 and nothing changes. The relative reads "only you can decide" from
  the start, never "Thank you" for the app's answer (spec M-1).

**Who is texted and found**
- **Q-3 — ABDM's text goes only to patients the search can find:** orders with a birth date AND an ABHA number or
  address (an age-only order gets no text). Names are compared fairly: case, spaces, punctuation and dots ignored, an
  initial matches its word; when ABDM verified the order's own ABHA number, a middle name is allowed ("Meena Kumari
  Test" = "Meena Test"); a reversed order of names ("Test Meena") never matches. Gender and year of birth exact.
- **Q-15 — linking from the ABHA app needs ABDM's VERIFIED ABHA number, always** (security question 2: yes). Name,
  gender, birth year and the order phone's code alone never bind — whoever holds the phone could make an ABHA address
  with those details typed in. An order sent with no ABHA is never linked from an ABHA app (under any setting).
- **Q-9 — discovery offers the newest orders with a current report first** (data question 2: yes), at most 50, an order
  already linked to the same ABHA last.
- **Q-10 — a discovery reply is never sent late** — not by a clock-skew replacement, not by the operator (409).

**Correcting an ABHA (spec question 4: built as recommended)**
- **Q-5:** the clinic or app that sent the order corrects or adds its ABHA (`PATCH /api/v1/orders/{id}/abha`, audited)
  until the results are linked (then 409 — ABDM cannot un-link) or the order is confirmed to another ABHA. The patient,
  on an order sent with NO ABHA, confirms their own ABHA on their page with ABDM's code — it binds only if ABDM's
  verified details are the order's patient's (so whoever holds the phone cannot point the report at their own ABHA):
  **Q-19 —** the same name words in the same order (no middle-name allowance here), the same gender, and the ABHA's
  year of birth equal to the order's date of birth; when the order has NO date of birth, only if the ABHA's own
  verified mobile is the order's phone — otherwise 409 `ABHA_SELF_LINK_NEEDS_DOB`. **Corrected in round 3 (§10):** the
  text now tells the patient to ask the clinic or app to add their ABHA to the order (no route adds a date of birth —
  the earlier wording named a step that does not exist), and the patient's own ABHA must ALSO be KYC-backed (T-1). *Cost:* a patient with an age-only order and an ABHA on another
  mobile needs the clinic. Every error text names a step that exists.

**Records sent to requesters**
- **Q-13 — a withdrawn report is never pushed:** each page's report is checked right before its push (built, then
  checked, then pushed); a report withdrawn mid-transfer (e.g. wrong patient) is skipped and the requester is told
  REPORT_NOT_CURRENT for it.
- **Q-14 — B8 is a hard gate in code** (security question 1: yes) — see §8's B8 box: ABDM cannot start outside
  local/test until Part B; an artefact whose signature does not verify is never served; a replayed token with another
  body is dropped. *Cost if our reading of ABDM's formats is wrong:* every real artefact is refused (the safe side), or —
  if ABDM uses one token for several callbacks — genuine callbacks are dropped; Part B checks both before switching on.
- **Q-16 — a callback token is good for ONE callback only:** it is bound to the kind of message, the facility
  headers, the request id and the body; the same token used for anything else is dropped and recorded. *Cost if ABDM
  re-sends one message with other headers under the same token:* the re-send is dropped (Part B checks).
- **Q-18 — only what ABDM signed counts:** the consent's id, patient, lab, records, purpose, dates and types are all read
  from the signed part of the consent; a signed consent re-labelled with another id serves nothing.
- **Q-17 — a lab never learns another lab's HFR id:** a lab that sent an HFR id reads "pending the operator's review"
  whether or not another lab holds it; only the operator sees the conflict.
- **Security minors:** a revocation is always recorded, even while the lab's HFR id is not in force; the requester is
  told "not available", never that the patient said no (security question 4: yes); the database only lets the network
  blank day-old search bodies (never the evidence of a link) and only bind through a real discovery; non-finite token
  times are refused; a queued transfer needs its consent; trusted proxies must be exact addresses.

**Reliability**
- **Q-7:** the back-off never overflows (it used to fail after ~6 hours of outage). **Data minors:** an answer after
  our last attempt timed out is processed; an answer for a row whose worker died is processed at once; three clock-skew
  refusals in a row pause the whole host for 15 minutes (CLOCK_SKEW, data question 3: yes); a link token is kept under
  the ABHA it was asked for; the per-process limits are on the hosting checklist; one clock for orders is carried
  forward.
- **Q-6 — migration 0065 never releases a real lab's HFR id silently** (spec Q-5 / data Q-1: yes): outside local/test it
  refuses and lists the labs. **Q-8:** downgrades that would lose this round's or round 1's rows are refused before
  their first step.
- **Spec minors:** a withdrawn report's text no longer promises a replacement; labs are told who links the bridge and to
  contact the operator when their HFR id is taken; the conclusion "may" reach the ABHA app (single-test reports);
  status documents corrected; the 344 dev labs switched off in round 1 now have their audit rows.

**Answers to the round-2 reviewers' questions**
| Question | Answer built |
|---|---|
| Spec Q-1 (may a clinic record the patient's yes?) | No (Q-1). It needs you AND a lawyer, and a text to the patient, before it could return. |
| Spec Q-2 (how strict is the name?) | Fair comparison; a middle name only with ABDM's verified number (Q-3). |
| Spec Q-3 (text patients the search can't find?) | No (Q-3). |
| Spec Q-4 (who fixes a wrong ABHA?) | The sender, until linked; the patient adds their own on an order without one (Q-5). |
| Spec Q-5 / data Q-1 (0065 on real data) | Refuse and list outside local/test (Q-6). |
| Spec Q-6 (no-ABHA orders under STRICT_UNLESS_DECLINED) | Moot after Q-15: no setting links an order without an ABHA from an ABHA app. Keep the default. |
| Security Q1 (B8 as a code switch) | Yes (Q-14). |
| Security Q2 (discovery without an ABHA on the order) | No — only with ABDM's verified number (Q-15). |
| Security Q3 (clinic yes with the code) | Not counted (Q-1). |
| Security Q4 (what the HIU is told) | "Not available" (security M-6). |
| Data Q-2 (newest first) | Yes (Q-9). |
| Data Q-3 (persistent 1016) | Pause the host after 3 in a row, CLOCK_SKEW (data M-3). |

**Tested for round 2 (fake gateway only):** 2202 automated tests (+1 skipped: the HL7 validator), two full runs both
passed with equal host, database and MinIO clocks; every fix written test-first (RED log kept); 93 mutations — 91
killed, 2 proven equivalent; `abdm-check.sh` passed three times back to back and the seven other live checks passed,
0 ERROR lines.
**NOT tested in round 2:** any call to real ABDM; ABDM's real artefact signature format, token issuance and DISCOVER
`verifiedIdentifiers`; how an HIU treats a skipped page; the web pages for Q-5; more than one worker process.

## 10. Review round 3 (2026-12-02) — what changed, what it costs, and the answers to the reviewers' questions
Three reviewers found 0 Critical, 11 Important and 23 Minor problems (spec 4 + 8, security 5 + 10, data 2 + 5). The
coordinator ruled (S-1..S-4, T-1..T-4, D-1, D-2 and every minor); every ruling below is **built and tested against the
FAKE gateway only**, and each can be reversed. The ledger (rulings R3-1..R3-27) has the builder's detail and the cost of
each.

**Whose ABHA a report goes to (S-1, T-1 — the most important change)**
- **Every ABHA check now compares the PERSON** (spec question 1 and security question 2: yes). Whoever typed the ABHA — the
  clinic, the EHR, the family app or the patient — ABDM's verified details must be the order's patient's: the gender
  (not compared when the order says "other"), the year of birth (equal to the birth date's year; with only an age,
  within one year of the year the age implies), and the name (a middle name is allowed only when ABDM verified the
  order's own ABHA number; otherwise the same words in the same order). Otherwise 409 `ABHA_PERSON_MISMATCH` and nothing
  is bound. So a son's ABHA typed on his mother's order, or a family app's account holder's own ABHA on a spouse's order,
  can no longer receive her report. *Cost:* a clinic's typo in the patient's name, gender, birth date or age now blocks
  every ABHA check of that order, and there is no route to correct those fields — the clinic re-orders (question
  Q-R3-1 below).
- **A wrong ABHA can be undone.** Before anything is linked the clinic or app corrects the order's ABHA with
  `PATCH /orders/{id}/abha` even after a code check bound it (the old binding is set aside, audited). After linking the
  network operator marks it as the wrong person's (`POST /api/v1/admin/abdm/orders/{id}/wrong-abha`, a reason code, no
  free text, audited): it is never served or notified again, any record request waiting for it is cancelled, and the
  right ABHA can then be added (a new record). *Cost:* ABDM itself is not told yet — the wrong person's ABHA app keeps
  listing the bland line "Lab report, <lab>, <date>" until NHA gives an un-link (plan B12, NHA question Q5).
- **A patient naming their own ABHA must use a KYC-backed one** (security question 1: no non-KYC self-naming): their ABHA
  number, or an ABHA address ABDM marks as KYC-verified. Anyone can make an ABHA address with typed-in details on their
  own mobile. *Cost:* a patient whose only ABHA is a non-KYC address must use their number or ask the clinic to add it.
  **§9's sentence "the patient … confirms their own ABHA … it binds only if ABDM's verified details are the order's
  patient's" was not enough and is corrected here.**
- **§9 also said the patient would be told "to ask the clinic or app to add the date of birth" — no such step exists.**
  The text now says: ask the clinic or app to add your ABHA number or address to this order (`ABHA_SELF_LINK_NEEDS_DOB`).
  Every ABHA message is checked against a list of the routes it names (S-3).
- **The strict name rule's cost, stated plainly (spec M-5; spec question 4: keep the strict rule):** when the patient
  names their own ABHA, ANY extra or reordered word refuses — an Aadhaar middle name the clinic did not type ("Meena
  Kumari Test" vs "Meena Test") included. The remedy: the clinic adds the ABHA number with PATCH; then the middle name is
  allowed because ABDM verified the order's own number.

- **A "yes" given for a released ABHA no longer counts (ruling Q-R3-SR1, from the automated security review of the
  round-3 commits).** A "yes" given with an ABHA code check (the patient's verify route) or by linking from an ABHA app
  is the answer of whoever holds THAT ABHA. When that ABHA is set aside (the clinic's correction, or the operator's
  wrong-ABHA mark) and the order is moved to another ABHA, that "yes" is kept on record but no longer counts: nothing
  is linked or served on it, and the order's answer is the latest one that still counts — so a "no" the patient gave
  earlier through the results link counts again. The patient's own answer through the results link ("add this report
  to your ABHA") is not tied to one ABHA and keeps counting. Only a "yes" is ever set aside this way: a "no" always
  stays in effect, whichever ABHA it was given for, so an older "yes" can never come back over it. The old and new ABHA
  are compared by the address itself (under the current and the previous key), so a key change cannot confuse them.
  *Cost:* after a correction, a patient whose only answer was given with the old ABHA's code is asked again (one more
  step) before the report reaches the new ABHA.

**What a clinic or EHR may say and see (S-2, spec M-8)**
- **A clinic's or EHR's "agree" (or "no") is refused** (spec question 3: refuse): 422 `ABHA_DECISION_PATIENT_ONLY`, before
  the code is used — nothing recorded. The sender may send `ask_patient: true` instead: the patient is texted a new
  results link (where the ABHA question is). *Cost:* that text does not mention ABHA (spec question 2 — an ABHA line in
  the results text — waits for the lawyer with OD6-2).
- **A clinic or EHR can read its order's ABHA status** (`GET /orders/{id}/abha`): the masked ABHA, whether it is confirmed
  or linked, and whether the patient has answered — never the answer itself.
- **A family app's answer records the app's own wording** (spec M-1): `FAMILY_APP_UNSPECIFIED` or `FAMILY_APP_ABHA_Q1`
  (the app declares it showed our question), never our own question id.

**Reliability and security**
- **D-1:** an ABDM answer to our LAST attempt whose reply we never received (a timeout, a proxy's 504) is now processed —
  round 2's fix could never run; its test had set the state by hand (a lesson recorded, DONT-DO #117).
- **T-3:** the token replay store uses the database clock for expiry and keeps each token until ABDM could no longer
  present it; a host and database clock gap beyond 30 s is an operator alert (once per episode, on the status page).
- **T-2:** the signature checks are pinned by tests (another key, a field changed after signing, random bytes).
- The ABHA code routes fail fast with a true message while the ABHA service is paused (data M-3); "three clock refusals
  in a row" really means in a row (data M-5); the discovery window cannot exceed the database's one day (data M-4); a
  record request where no page went is reported FAILED, not TRANSFERRED (security M-4); `ABDM_ENVIRONMENT=production`
  only from a production service (security M-6); the patient's own answer must cite their own code check, and a key
  rotation only to a registered key (security M-2, M-3, database rules); the replay store refuses rows more than 3 hours
  out (security M-10); a downgrade below 0073–0075 that would lose rows is refused first (data M-1); the patient-named
  ABHA number's lookup value follows a key rotation (data M-2).
- **Security M-5 (wording):** a callback token is good for whoever presents it FIRST; a genuine ABDM re-delivery with a
  new request id under the same token is dropped. Two new B8 checks: does ABDM issue one token per callback, and does it
  sign request bodies?
- **Dev clean-up (spec M-4):** 22 live-check API keys left active on the dev database (12 `ehr production`, 6 `ehr`, 4
  `lis`) were revoked with an audit row each; the members-join check now revokes its own key.

**Answers to the round-3 reviewers' questions (built as recommended unless you say otherwise)**
| Question | Answer built |
|---|---|
| Spec Q-1 / security Q2 (compare the person on every ABHA check?) | Yes — gender, birth year (age ±1), name (S-1); a wrong binding is undone by the sender before linking, by the operator after. |
| Spec Q-2 (an ABHA line in the "results ready" text?) | Not built — waits for the lawyer with OD6-2; the clinic can `ask_patient`. |
| Spec Q-3 (an EHR's "agree") | Refused, 422 `ABHA_DECISION_PATIENT_ONLY` (S-2). |
| Spec Q-4 (middle names when the patient names their own ABHA) | Keep the strict rule; the clinic's PATCH is the remedy (M-5). |
| Security Q1 (non-KYC self-naming) | No (T-1). |
| Security Q3 (B8 items) | Added to B8: one token per callback; signed request bodies; and the KYC field of the ABHA-address login. |
| Data | No owner questions. |

**New question for you**
- **Q-R3-1 — correcting a patient's details.** Round 3 checks the person on every ABHA binding; a clinic's typo in the
  name, gender, birth date or age now blocks it, and no route edits those fields after the order is placed. Options:
  (a) the clinic re-orders [built: nothing new]; (b) a sender PATCH of the patient's details before any result exists,
  audited; (c) after results exist, only with the lab. *Recommend (a) for release 1*, (b) in the web plan.

**Tested for round 3 (fake gateway only):** see the status entry in CLAUDE.md (counts, clocks, mutation table, live runs).
**NOT tested in round 3:** any call to real ABDM; ABDM's real KYC flag name for an ABHA-address login; whether ABDM
issues one token per callback; how ABDM treats a care context we stopped serving (no un-link); the clock alarm reaching
a person (it records and shows; it texts nobody); the web pages; more than one worker process.
