# Amendments to the lab-order design — family-ordered tests (plan 05)

**Status: PROPOSED — for the owner to confirm.** Written 2026-11-27 after building plan 05; updated after review round 1
(plan 05 is built, round-1 fixes done, awaiting round 2). Round 1's rulings G-1..G-12 are in §13, the questions for you
in §14.

> **THE SHORT VERSION (read this; the detail is below)**
>
> **You confirm five decisions (my recommendation in brackets; each is reversible):**
> 1. **OD-1 Tests a family may order with no doctor** — every test except 15 that need a doctor (HIV, hepatitis B/C,
>    clotting/INR, malaria, dengue, typhoid, urine/stool culture, amylase, lipase, blood smear) and 3 sensitive ones
>    (two pregnancy tests, PSA) that the account holder may order only FOR THEMSELF, never for a relative (round 1,
>    G-4). [Yes for TEST labs. No real family order before a lawyer agrees the list.]
> 2. **OD-2 Consent wording** — the app records who agreed (self, parent of a child, an adult relative who agreed, a
>    lawful guardian) and which wording it showed; the network records it and does not check the relationship. [Yes;
>    the lawyer writes the wording.]
> 3. **OD-3 Critical result with no doctor** — the patient is texted to contact a doctor today and to seek care if
>    unwell; the lab is asked to phone the patient; nobody pages a doctor; the operator sees it if nobody records the
>    call. [Yes; a clinician and the lawyer check the words.]
> 4. **OD-4 Per-phone limits, counted per SENDER (round 1, G-1)** — one family app may send at most 10 orders a day to
>    one phone number; a doctor's order is never refused. Once one sender (an app or a clinic) has sent 10 texts of ANY
>    kind to a phone in 24 hours, its routine texts (reminders, partial results…) wait for one summary text from 09:00
>    India time; important texts always go. One sender's orders or texts never block another sender's. [Yes.]
> 5. **OD-5 A second family app** (not yours) is approved only with its consent text, a grievance contact and a
>    data-processing agreement. [Yes, an operator checklist item.]
>
> **Round 1 changed what the app may do (§13):** what the person holding the order's phone does through the order's link
> (answer the ABHA question, choose a lab, redeem the code at a lab) stands on an adult relative's order — the app
> cannot override it; the app's "acknowledge" of a critical result no longer closes it (only the lab or the operator,
> having reached the patient, can); pregnancy tests and PSA are for the account holder themself only.
>
> **Texts (paid by the network):** a family order costs the same texts as a doctor's order, minus "your tests were sent"
> when the app chose the lab for the account holder or a child (for an ADULT relative the order's phone IS told, round 1).
> A critical result adds **up to 2 texts to the lab** (one at once, one reminder). Above 10 texts a day from one sender
> to one phone, that phone gets **1 summary text per sender** the next morning instead of that sender's routine texts.
>
> **What is billed:** nothing yet. When billing starts, the **lab** pays for a completed family order exactly as for a
> doctor's order (once, to the first completing lab). The family app and the patient never pay the network.
>
> **Go-live blockers:** a healthcare lawyer on the test list (OD-1) and the consent wording (OD-2) — and on question
> Q-R1 (must an adult relative's order use the relative's own phone?); ABHA verification (plan 06) before any family
> "yes" is sent to ABHA; a per-key rate limit for apps at the proxy (round 1: per-sender ceilings still let each abusive
> app text a stranger up to the limit, KNOWN-BUGS NB-022); plus the 04A/04B blockers still open (the patient's own "send
> me a new link", O-5).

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
clinician). SELF_ONLY (seed v4, round 1 G-4 — was "adults only"): beta-hCG, urine pregnancy test, PSA — the account
holder may order them only for themself (relationship SELF, an adult), never for a child or an adult relative; the
relative orders them in their own account. (ADULTS_ONLY still exists as a rule for later tests; no seed test uses it
now.) Tests the operator adds later need a doctor until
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
  from the app). A minor needs a parent's or guardian's consent and cannot order for themselves; a minor cannot be the
  account holder's parent, spouse or grandparent (round 1, spec M-4: refused as an app mistake).
- **The consent time** must be in the last 30 days and not before the patient's birth date (round 1, security M-1).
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
- After a decline, a release or no response (or before the lab accepts), the app may choose again — at most 3 times
  per order (round 1, security M-5); the link still works too. **Round 1 (G-3):** on an ADULT relative's order (basis
  "adult patient agreed" or "lawful guardian"), once the person holding the order's phone chose a lab through the link or
  redeemed the code at a lab, the app can no longer move that order (409 `PHONE_HOLDER_DECIDED`) — later changes go
  through the link. When the app chooses or re-chooses a lab on such an order, the order's phone is texted ("Your lab
  order through <app> was sent to <lab>. To see it, choose another lab or cancel it: <link>").
- The app sees exactly the same neutral lab list as a clinic, with no doctor marks. Family orders are part of the
  neutrality test.
**Cost if wrong:** the app cannot show the code on screen; the user reads the text. Round 1: a guardian who uses both
the app and the link must make later changes through the link; an adult relative's phone gets one more text per app
choice (counted against that app's own budget). **When it fails:** the order's phone is the account holder's own (§14,
Q-R1) — then the "holder" is the account holder and the rule protects nobody else.

## 5. Results for the app **[confirm — P5-12, P5-14]**
The app sees the **patient's view** (current reports, the fixed "corrected" sentences, the plain critical notice —
never the lab's comments, superseded files or the alert timeline). It downloads current reports only. Corrections,
withdrawals and "could not be done" reach the app by webhook and the patient by text, worded "contact <lab> or a
doctor". **Cost if wrong:** the app cannot show the lab's comments — neither can the patient (ruling E-1).

## 6. Critical results with no doctor (OD-3) **[confirm — P5-13]**
At once: (1) the order's phone is texted "One result from <lab> on lab order <ref> needs a doctor's attention soon.
Please contact a doctor today. See it here: <link> You can call <lab> on <phone>. If you feel unwell, seek care now." —
round 1 (G-5): `<ref>` is the order's short reference (the same one the app shows, e.g. `1A2B-3C4D`) so a family sharing
one phone can tell which order it is; the link opens that order's results (no name, relationship, test or value); this
text is never held and replaces the usual "your results are ready" text for that report; (2) the app gets the webhook;
(3) the lab is texted "please phone the patient now; your dashboard or lab software shows the number". The network never
picks a doctor (no referral). **Round 1 (G-6):** the alert closes ONLY when a person reached the patient — the lab
records "patient contacted", or the operator does (`POST /api/v1/admin/critical-alerts/{order}/patient-contacted` with
a reason: the operator phoned the patient, the lab confirmed by phone, or the patient confirmed care; audited, the
operator named). The app's "acknowledge" is recorded as "seen in the app" (who, when) and closes nothing. If nobody
records the call within the escalation window (30 minutes), the lab gets **one** reminder and the order appears on the
operator's list, "since" the time the alert was raised (never reset by hourly retries); it stays there until the lab or
the operator records the call. A lab with no phone on file puts the order on the operator's list at once. It is never shown as
"escalated" (no clinician was reached) and never pages any clinic. The lab's own legal duty to communicate critical
results is unchanged. **Cost:** at most 2 lab texts per critical report. **When it fails:** the patient depends on
reading the text and on the lab phoning.

## 7. The ABHA question in the app **[confirm — P5-16]**
The app can answer "Add the results of this order to your ABHA record?" for its user. It is recorded with the app, its
key and the person; the latest answer (app or the order's link) wins; nothing is sent to ABHA while ABDM is off.
**Round 1 (G-3): an answer through the order's link + code is recorded as what it proves — "the person holding the
order's phone answered" (`ORDER_PHONE_LINK`), not "the patient answered".** On a family order that phone is often the
account holder's own. On an ADULT relative's order (basis "adult patient agreed" or "lawful guardian"), once the holder
of the order's phone answered through the link — at any time, even if the app answered later — the app can no longer
answer (409 `PHONE_HOLDER_DECIDED`); the holder can still change it through the link. Only plan 06's ABHA verification
(a code to the ABHA's own mobile) can show that the PATIENT decided; it is the real gate before anything is published.
**The lawyer confirms (OD-2).**

## 8. Limits per phone number, per sender (OD-4, closes KNOWN-BUGS NB-017; round 1 G-1, G-2) **[confirm — P5-18, P5-19]**
**Corrected in round 1 (spec I-6):** the first version of this note said "10 routine texts per phone per day" and that
the order limit counted all senders together. Both were wrong or are changed. As built now:
- **Orders:** at most 10 orders from ONE family app to one phone in any 24 hours, cancelled ones included (creating and
  cancelling cannot reset it). The 11th from that app is refused ("too many lab orders from your app for this phone
  today"); nothing is created. **A doctor's order (a clinic, or an EHR on a clinic's behalf) is never refused by this
  limit**, and one app's orders never count against another app's. The operator sees, per (sender, phone digest), how
  many orders were cancelled before any lab acted (CLI `cancelled-order-status`) — an app spraying orders at a phone
  shows up there. Setting `ORDERS_PER_PHONE_PER_DAY`.
- **Texts:** counted per (sender, phone): every patient text an order of that sender caused (important ones included).
  Important texts always go (links, "sent", codes, "choose another lab" after a decline/release/no response, cancelled,
  expired, new sample, paused, results complete, corrected — also when merged into one follow-up —, withdrawn, not done,
  critical, and — round 1 G-2 — the FIRST text that carries an order's results link and any partial result with a
  critical value). Once a sender has sent 10 texts to a phone in 24 hours, its routine ones — reminders, "accepted but no
  sample yet", "results overdue", later partial results, "not accepted yet" — are **held**: not sent, no new link (the
  earlier link keeps working). From 09:00 India time the next day the phone gets ONE summary per sender: "Since our last
  message you had more updates about your lab orders than we text in one day. Open the latest link we sent you for each
  order, or ask the app you ordered through." (a clinic's: "…or ask your clinic."). It carries no link (it may cover
  several orders; one link opens one order) and makes no "see your results" promise; because an order's first results
  link is never held, "the latest link" exists. A held reminder is recorded as held (event `REMINDER_HELD`, webhook
  `order.reminder_held`), never as "reminder sent". Settings `PATIENT_TEXTS_PER_PHONE_PER_DAY`, `PHONE_SUMMARY_HOUR_IST`.
  Code texts (OTP) keep their own limits. Nothing a caller does resets these counts. The operator sees counts per
  (sender, phone digest), never the number; a held-text row the summary cannot read is skipped and marked "unreadable"
  for the operator (round 1, G-9).
**Cost if wrong:** a household with more than 10 orders a day from one app on one phone waits a day; a patient may learn
of a reminder or a later partial result from the morning summary instead of at once; a stranger can still receive up to
10 texts a day from EACH app whose user types their phone (KNOWN-BUGS NB-022 — a per-app rate limit at the proxy is a
go-live item). **When it fails:** a results link older than 30 days has expired when the summary says "the latest link".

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
  relative's own ABHA answer (round 1 G-3 renamed it: the holder of the order's phone, and widened it to the guardian
  basis).
- **Added in round 1 (spec I-6 — they were missing here):**
  - (a) The order's consent basis is shown on the PATIENT's own result page too (transparency: on what basis the order
    was placed for them). **Cost:** you may prefer to hide it; the web plan should word it plainly ("ordered for you by a
    family member who said you agreed").
  - (b) "No text to the patient when the app chooses or re-chooses a lab" — **replaced by G-3**: for an adult relative's
    order the order's phone IS texted; for the account holder themself and for a child it is not (the app shows it).
  - (c) Every account of one app sees all of that app's orders (the network does not separate an app's accounts; the
    app is responsible for its users, design §7.5). **Cost:** a bug in the app could show one account's orders to
    another; the network cannot stop it.
  - (d) The app's cancel and resend did not require `X-Actor-Id` — **fixed in round 1** (spec M-3): every write by a
    family app names the person.
  - (e) The service role could rewrite a held-text row's phone — **fixed in round 1** (G-7: a database trigger).

## 13. Review round 1 rulings (G-1..G-12; the coordinator's, made for you, reversible)
Three reviewers (security, data, spec) found 1 Critical, 15 Important and 19 Minor problems. Each ruling below says what
now happens, what it costs and when it fails. Builder rulings that settle details are in the ledger.

- **G-1 Limits are per sender, per phone [confirm].** Before: any family app user could type a stranger's phone into 9
  orders, cancel them, and for 24 hours that stranger's own doctor could not order a test or resend a link, and their
  routine texts were held. Now every count is per (sender, phone): one sender never blocks another; a doctor's order is
  never refused; cancelled orders still count within the same sender; the operator sees cancellations per sender.
  **Cost:** a stranger can still get up to 10 texts a day from each abusive app (NB-022; proxy and per-app rate limits
  are a go-live item). **Fails when:** many different apps target one phone (each gets its own budget).
- **G-2 Never promise a link the patient does not have.** The first text carrying an order's results link is never
  held; a partial result with a critical value is never held; the morning summary carries no "see your results"
  promise. **Cost:** a few more texts above the limit. **Fails when:** a 30-day results link has expired.
- **G-3 An answer through the link is "the holder of the order's phone" [confirm].** Recorded and worded so (code,
  texts, this note); `PATIENT_LINK` is renamed `ORDER_PHONE_LINK` in the database (stored rows follow). On an adult
  relative's order the holder's ABHA answer, lab choice or redeemed code stands — the app gets 409
  `PHONE_HOLDER_DECIDED` (also on the "lawful guardian" basis now). The holder is texted when the app chooses or
  re-chooses a lab for such an order. **Cost:** a guardian using both the app and the link makes later changes through
  the link; one more text per app choice. **Fails when:** the order's phone is the account holder's own (Q-R1).
- **G-4 Sensitive tests are for the account holder themself [confirm with the lawyer].** Pregnancy tests (beta-hCG,
  urine pregnancy) and PSA are SELF_ONLY (seed v4): refused (422 `TEST_ONLY_FOR_SELF`) for a child or an adult relative,
  checked again at every send. HIV and hepatitis B/C stay "needs a doctor". The seed has no syphilis/STI or drug-screen
  test; any added later must be "needs a doctor" or SELF_ONLY. **Cost:** an account holder cannot order these for an
  adult relative through the app; the relative orders them as SELF in their own account.
- **G-5 The critical text says which order.** It carries the order's short reference and a working results link (above).
  **Cost:** none in texts (it replaces the results text). **Fails when:** the family does not look at the app's reference.
- **G-6 A no-doctor critical alert closes only by human contact [confirm].** Only the lab or the operator ("patient
  contacted", audited, with a reason) closes it; the app's acknowledgement is "seen in the app". The operator's list
  shows "since" the alert was raised. A lab's "patient contacted" can never close a doctor's alert (now tested; the
  database refuses it too). **Cost:** the lab gets its one reminder even when the app user saw it; the operator must
  record calls. **Fails when:** neither the lab nor the operator records anything — the order stays on the operator's
  list (as designed).
- **G-7** The held-text rows cannot be rewritten by the service (database trigger: counts only grow, the summary stamp is
  set once, the phone changes only with a key rotation).
- **G-8** An index makes the per-app order count fast at any volume.
- **G-9** One unreadable held-text row no longer stops every morning summary: it is skipped and listed for the operator.
- **G-10** This note corrected (OD-4 in §8, the missing rulings in §12).
- **G-11** The test of the 18th birthday now freezes the database moment on both sides of 00:00 India time, so a mistake
  using the UTC date is caught at any hour of the day.
- **G-12 The minors, all fixed:** the summary says "since our last message" and "the app you ordered through"; the lab's
  error messages on a family order say "the app it was ordered through", never "the clinic"; the app's cancel and resend
  name the person; a minor cannot be the account holder's parent, spouse or grandparent; lab texts say "your dashboard
  or lab software"; tests suspend apps through the operator's route; the consent time is bounded (30 days, not before
  birth); lab, clinic and doctor names in texts get the same phone-number check as app names; the settings never print
  their secrets; the lab's "patient contacted" re-checks the lab under the lock; the app may move one order at most 3
  times; a held reminder is recorded as held; the 0043 downgrade refuses plainly when family orders exist.

## 14. Questions for you (round 1)
- **Q-R1 (with the lawyer, OD-2) — must an adult relative's order use the relative's OWN phone?** Today the app chooses
  the order's phone; usually it is the account holder's, so the relative never hears of the order, cannot see, cancel or
  withhold their results, and the "holder of the phone" (G-3) is the account holder. *Recommendation: yes — for any
  adult who is not the account holder, the order's phone must be the patient's own (then the link really is the
  patient).* Not built: it changes what the app must collect.
- **Q-R2 — confirm G-1:** a doctor's order is never refused by the per-phone limit, and limits are per sender.
  *Recommendation: yes.*
- **Q-R3 — confirm G-6:** only the lab or the operator closes a no-doctor critical alert. *Recommendation: yes.*
- **Q-R4 — neutrality inside a third-party app (spec Q-4):** "chosen in the app" trusts that the app showed the network's
  neutral list. *Recommendation: add to the OD-5 checklist that a family app shows the network's list in the network's
  order, with no boosting, and that the operator may audit it.*
- **Q-R5 — cancelled orders keep counting** toward the per-app order limit (data Q-3). *Recommendation: yes (built).*
