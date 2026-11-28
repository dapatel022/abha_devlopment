# Amendments to the lab-order design — ABDM (plan 06)

**Status: PROPOSED — for the owner to confirm.** Written 2026-11-28 with the plan
`docs/superpowers/plans/2026-11-28-plan-06-abdm.md`, BEFORE anything was built. Nothing in this note is built or tested
yet. The approved design (`2026-11-23-lab-order-network-design.md`, §8) is NOT edited. This note records where the
ABDM research (`docs/research/06-abdm-hiecm-v3.md`, read 2026-11-28) corrects or adds to it. §7 will be filled in
"as built" when plan 06 Part A is done.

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
>    The patient can already agree before the report exists, and the link then happens automatically when the report
>    is saved. Ask NHA whether that passes their test. Setting `ABDM_LINK_POLICY`.]
> 2. **OD6-2 ABDM's text message to the patient's phone (mandatory in their tests).** On a shared family phone it
>    reveals that someone had a test at that lab. [Send it only after the patient agreed, so the phone that agreed is
>    the phone that gets it. A lawyer must agree before sending it without agreement. Setting
>    `ABDM_SMS_NOTIFY_POLICY`.]
> 3. **OD6-3 Answering "find my records" searches from ABHA apps (mandatory).** [Answer only for orders whose patient
>    agreed. Match strictly: the verified ABHA address, OR the phone AND the exact name AND the gender AND the year of
>    birth. Every link still needs a code sent to the order's phone. "Not found" and "found but declined" look the
>    same. Setting `ABDM_DISCOVERY_POLICY`.]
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
| A-4 | §8.2 "Agreement is asked per order" | ABDM's test HIP_INTI_LINK_505: "Linking … should be done automatically once records have been saved". | Keep per-order agreement. It can be given before the report exists, so linking follows the save. Ask NHA (OD6-1). |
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
   - the patient's ABHA has been verified, by a code to the ABHA's own mobile or by the patient linking from their
     ABHA app.

   All of this is checked again at the moment of sending.
2. On a family order for an adult relative, only the ABHA holder's own act counts as their agreement (a verification
   with "agree", or a link from their own ABHA app). The account holder's word or the order phone's answer is not
   enough (plan 05 carry-forward, P5-16 and G-3).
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
- **Strict discovery matching** means that a patient whose clinic typed their name differently is not found by
  searching from an ABHA app. They can still confirm their ABHA on the results page.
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

## 6. Tested and NOT tested
Nothing yet: this note was written with the plan, before building. When Part A is done, this section will say exactly
what was proven against the fake gateway. Until Part B runs, the honest wording is: "works against our fake gateway;
NOT tested on the ABDM sandbox".

## 7. As built
(Filled in by plan 06 Task A13.)
