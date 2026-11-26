# Amendments to the lab-order design — family-ordered tests (plan 05)

**Status: PROPOSED — for the owner to confirm.** Written 2026-11-27 after building plan 05 (built, awaiting review).

> **THE SHORT VERSION (read this; the detail is below)**
>
> **You confirm five decisions (my recommendation in brackets; each is reversible):**
> 1. **OD-1 Tests a family may order with no doctor** — every test except 15 that need a doctor (HIV, hepatitis B/C,
>    clotting/INR, malaria, dengue, typhoid, urine/stool culture, amylase, lipase, blood smear) and 3 that are for
>    adults only (pregnancy tests, PSA). [Yes for TEST labs. No real family order before a lawyer agrees the list.]
> 2. **OD-2 Consent wording** — the app records who agreed (self, parent of a child, an adult relative who agreed, a
>    lawful guardian) and which wording it showed; the network records it and does not check the relationship. [Yes;
>    the lawyer writes the wording.]
> 3. **OD-3 Critical result with no doctor** — the patient is texted to contact a doctor today and to seek care if
>    unwell; the lab is asked to phone the patient; nobody pages a doctor; the operator sees it if nobody records the
>    call. [Yes; a clinician and the lawyer check the words.]
> 4. **OD-4 Per-phone limits** — at most 10 orders and 10 routine texts per phone number per day; extra routine texts
>    wait for one summary text at 09:00 India time. [Yes.]
> 5. **OD-5 A second family app** (not yours) is approved only with its consent text, a grievance contact and a
>    data-processing agreement. [Yes, an operator checklist item.]
>
> **Texts (paid by the network):** a family order costs the same texts as a doctor's order, minus "your tests were sent"
> when the app chose the lab. A critical result adds **up to 2 texts to the lab** (one at once, one reminder). Above 10
> routine texts a day one phone gets **1 summary text** the next morning instead of the rest.
>
> **What is billed:** nothing yet. When billing starts, the **lab** pays for a completed family order exactly as for a
> doctor's order (once, to the first completing lab). The family app and the patient never pay the network.
>
> **Go-live blockers:** a healthcare lawyer on the test list (OD-1) and the consent wording (OD-2); ABHA verification
> (plan 06) before any family "yes" is sent to ABHA; a per-key rate limit for apps at the proxy; plus the 04A/04B
> blockers still open (the patient's own "send me a new link", O-5).

**Amends:** `2026-11-23-lab-order-network-design.md` §4.2 (family-ordered test), §4.2a (critical results, family
orders), §7.5 (who the patient is) and §8.2 (ABHA agreement "in the family app"). Builds on the PROPOSED
`2026-11-26-amendments-orders.md` and `2026-11-26-amendments-results.md` as if confirmed. Everything below is built and
tested (automated tests on real PostgreSQL; the live check `scripts/verify/family-check.sh`). Each item says what
happens, what it costs and when it fails. **[confirm]** = the owner decides; **[for information]** = follows from the
design or the law.

## 1. Who can order without a doctor **[confirm — P5-1]**
Only an approved family (personal health record, PHR) app, through the same public order door every clinic and EHR
uses, with its own key. No code names your family app: any other approved PHR app gets exactly the same. A patient
cannot order through the network's own pages (patients have no accounts). **Cost if wrong:** a patient without a family
app cannot order tests without a doctor; adding such a door is a new plan.

## 2. Which tests (OD-1) **[confirm — P5-2]**
Each catalogue test now says ALLOWED, ADULTS_ONLY or NOT_ALLOWED for family orders. NOT_ALLOWED: HIV screening (the
HIV/AIDS Act 2017 needs informed consent and counselling); hepatitis B and C (counselling under the national programme);
PT, INR, PT/INR (they decide drug doses); malaria, dengue NS1 and IgM, Widal, urine culture, stool routine (acute
illness — a prescriber should decide the same day); amylase, lipase (acute abdomen); peripheral smear (written for a
clinician). ADULTS_ONLY: beta-hCG, urine pregnancy test, PSA. Tests the operator adds later need a doctor until
someone decides otherwise. A panel is never looser than its parts. The rule is checked when the order is placed and
again whenever it is sent to a lab. **This is a policy list, not a clinical judgement — a lawyer must confirm it before
any real family order.** **Cost if wrong:** too strict means a family needs a doctor for a test it could have ordered;
too loose is a legal risk. Fixing it is a new seed file, no code change.

## 3. What a family order carries **[confirm — P5-3, P5-4, P5-6, P5-7, P5-8]**
- No doctor, no clinic, no clinical note, always ROUTINE (urgency is a clinical call). Fasting, pregnancy and the date
  of the last period stay allowed — the lab uses them.
- The app names its own account (`account_ref`), the patient's relationship to the account holder (self, child,
  parent, spouse, sibling, grandparent, grandchild, other family), and the consent: its basis (self; parent or
  guardian of a minor; an adult relative who agreed; a lawful guardian of an adult), when it was recorded and which
  wording version the app showed. The person using the app is named (`X-Actor-Id`) and stored as who entered it.
- **Minor = under 18 on today's date in India**, worked out by the network from the birth date or age (never taken
  from the app). A minor needs a parent's or guardian's consent and cannot order for themselves.
- **The network records, it does not verify the relationship** — the app attests, as design §7.5 says. Limits on a
  dishonest app: the audit trail, the per-phone limits (§8) and suspension by the operator. Proof of relationship
  waits for the lawyer / plan 06 (OD-2).
- A family patient record belongs to (the app, the account, the app's reference). It is never joined with a clinic's
  record of the same person, except later through a verified ABHA (plan 06). The database itself refuses an order that
  points at another account's or a clinic's record.
- These facts are copied onto the order and never change afterwards. One order is one person: "order for the whole
  family" is one call per person.
**Cost if wrong:** a person moved between accounts gets a second record; a dishonest app could order for a stranger
(see limits above).

## 4. Choosing the lab — always the patient side **[confirm — P5-9, P5-10, P5-11]**
- **Chosen in the app:** the order goes to that lab at once; recorded as the patient side's choice with the app's
  person as evidence. No "your tests were sent" text (the app shows it).
- **Ask the patient:** the usual link text, naming the app ("Your lab order through <app> is ready…").
- **Decide later:** a code is texted to the order's phone only; the app's answer says "sent to the order's phone" and
  never contains the code or any digits of the phone.
- After a decline, a release or no response (or before the lab accepts), the app may choose again; the patient's link
  still works too — the latest choice wins.
- The app sees exactly the same neutral lab list as a clinic, with no doctor marks. Family orders are part of the
  neutrality test.
**Cost if wrong:** the app cannot show the code on screen; the user reads the text.

## 5. Results for the app **[confirm — P5-12, P5-14]**
The app sees the **patient's view** (current reports, the fixed "corrected" sentences, the plain critical notice —
never the lab's comments, superseded files or the alert timeline). It downloads current reports only. Corrections,
withdrawals and "could not be done" reach the app by webhook and the patient by text, worded "contact <lab> or a
doctor". **Cost if wrong:** the app cannot show the lab's comments — neither can the patient (ruling E-1).

## 6. Critical results with no doctor (OD-3) **[confirm — P5-13]**
At once: (1) the patient is texted "One result from <lab> needs a doctor's attention soon. Please contact a doctor
today. You can call <lab> on <phone>. If you feel unwell, seek care now."; (2) the app gets the webhook; (3) the lab is
texted "please phone the patient now". The network never picks a doctor (no referral). The alert closes when the lab
records "patient contacted" or the app acknowledges, naming its user. If neither happens within the escalation window
(30 minutes), the lab gets **one** reminder and the order appears on the operator's list; it stays there until someone
records the call. A lab with no phone on file puts the order on the operator's list at once. It is never shown as
"escalated" (no clinician was reached) and never pages any clinic. The lab's own legal duty to communicate critical
results is unchanged. **Cost:** at most 2 lab texts per critical report. **When it fails:** the patient depends on
reading the text and on the lab phoning.

## 7. The ABHA question in the app **[confirm — P5-16]**
The app can answer "Add the results of this order to your ABHA record?" for its user. It is recorded with the app, its
key and the person; the latest answer (app or the patient's link) wins; nothing is sent to ABHA while ABDM is off. For
an adult relative, this records the account holder's "yes" on the patient's behalf — but once an adult relative
(basis "adult patient agreed") has answered through their own link and code — at any time, even if the app answered
later — the app can no longer answer for them (only the patient can change it). Plan 06's ABHA verification (a code to the ABHA's own mobile) is the real gate before anything is published. **The lawyer confirms (OD-2).**

## 8. Limits per phone number (OD-4, closes KNOWN-BUGS NB-017) **[confirm — P5-18, P5-19]**
- **Orders:** at most 10 per phone in any 24 hours, from all senders together (clinics, EHRs, family apps). The 11th is
  refused ("too many lab orders for this phone today"); nothing is created. Setting `ORDERS_PER_PHONE_PER_DAY`.
- **Texts:** important texts always go (links, "sent", codes, "choose another lab" after a decline/release/no
  response, cancelled, expired, new sample, paused, results complete, corrected — also when merged into one follow-up —,
  withdrawn, not done, critical). Routine ones — reminders, "accepted but no sample yet", "results overdue", partial
  results, "not accepted yet" — above 10 a day are **held**: not sent, no new link (the earlier link keeps working). The next morning from
  09:00 India time the phone gets ONE summary: "You had more updates about your lab orders yesterday than we text in one
  day. Open the latest link we sent you, or ask your clinic or the app you ordered through." Settings
  `PATIENT_TEXTS_PER_PHONE_PER_DAY`, `PHONE_SUMMARY_HOUR_IST`. Code texts (OTP) keep their own limits. Nothing a caller
  does resets these counts. The operator sees counts per phone (as a digest, never the number).
**Cost if wrong:** a household with more than 10 orders a day on one phone waits a day; a patient may learn of a
reminder or a partial result from the morning summary instead of at once.

## 9. Wording, pause, webhooks, timers, the lab's view **[for information — P5-15, P5-20..P5-23]**
- Every patient text and page of an order without a doctor names the app instead of a doctor; it never says "your
  doctor", "Dr." or "your clinic". An app name that cannot be texted safely (e.g. it contains a phone number) becomes
  "your health app". (More fixed texts to register for DLT before real SMS.)
- A suspended family app places no new orders; its existing orders continue (R-01); the patient is told "This order
  can't be sent right now. Please contact the app you ordered through."
- Webhooks to the app are the same signed ones; clinic and doctor ids are empty; the account, relationship and consent
  never leave in a payload.
- Timers are the same as for clinic orders; the "note to the clinic" becomes the app's flag and webhook.
- The lab sees "ordered through <app>", "no doctor — phone the patient" and whether the patient is a minor; never the
  account, the relationship or the consent.

## 10. Money **[for information — P5-17]**
Nothing is charged yet. A completed family order is counted exactly like a doctor's order (once, to the first lab whose
reports completed it). The family app and the patient never pay the network (design §9.1). No fee may depend on who
sent the order.

## 11. Design text to change (the owner's) **[confirm]**
§4.2 says "Lab choice is always ③". Choosing in the app is recorded as ③ (`ASK_PATIENT`, chosen by the patient) with
the app's evidence — please let the design say so.

## 12. Builder rulings (one line each; ledger `.superpowers/sdd/2026-11-27-plan-05-family-orders/progress.md`)
- Migrations renumbered 0042–0046 (plan 04B's final check took 0041).
- The decide-later answer says `code_sent_to: "ORDER_PHONE"`, not the masked phone — no patient data in the idempotency
  table (ruling O-6).
- The database also requires ROUTINE and no clinical note on a family order, and freezes the six family facts.
- Born on 29 February → adult on 1 March in a year without one.
- `consent.recorded_at` must carry a time zone and be no later than the database clock + 5 minutes.
- A family app's order detail never shows the critical-alert timeline; the app reads the patient's view.
- A lab with no phone contact: the critical alert is "unreached" at raise and the app's webhook says so.
- Held texts: `phone_text_holds` keyed by id (key rotation) with one row per phone per India day.
- A clinic-requested result link counts as important (never held).
- Final review: the merged result follow-up is important (it carries corrections); the app cannot overturn an adult
  relative's own ABHA answer.
