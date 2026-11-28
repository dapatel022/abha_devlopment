# Amendments to the lab-order design — family-ordered tests (plan 05)

**Status: PROPOSED — for the owner to confirm.** Written 2026-11-27 after building plan 05; updated after review rounds
1, 2 and 3 (plan 05 is DONE as built; this note stays PROPOSED until the owner confirms it). The rulings of round 1
(G-1..G-12), round 2 (H-1..H-9) and round 3 (J-1..J-10) are in §13 — the ones marked **[confirm]** need your answer —
and the questions for you are in §14.

> **THE SHORT VERSION (read this; the detail is below)**
>
> **You confirm five decisions (my recommendation in brackets; each is reversible)** — and then the rulings marked
> **[confirm]** in §13 (G-1, G-3, G-4, G-6, H-2, H-3, H-4, J-1, J-4) and the questions in §14 (Q-R1..Q-R11), each
> answerable in one
> line:
> 1. **OD-1 Tests a family may order with no doctor** — every test except 15 that need a doctor (HIV, hepatitis B/C,
>    clotting/INR, malaria, dengue, typhoid, urine culture, stool routine, amylase, lipase, blood smear) and 3 sensitive ones
>    (two pregnancy tests, PSA) that the account holder may order only FOR THEMSELF, never for a relative (round 1,
>    G-4). [Yes for TEST labs. No real family order before a lawyer agrees the list.]
> 2. **OD-2 Consent wording** — the app records who agreed (self, parent of a child, an adult relative who agreed, a
>    lawful guardian) and which wording it showed; the network records it and does not check the relationship. [Yes;
>    the lawyer writes the wording.]
> 3. **OD-3 Critical result with no doctor** — the patient is texted to contact a doctor today and to seek care if
>    unwell; the lab is asked to phone the patient; nobody pages a doctor; the operator sees it if nobody records the
>    call. [Yes; a clinician and the lawyer check the words.]
> 4. **OD-4 Per-phone limits, counted per SENDER (round 1, G-1; per clinic behind an EHR, round 2 H-1)** — one family
>    app may send at most 10 orders a day to one phone number, and its own actions (orders, resends, lab choices,
>    cancels) may cause at most **20 texts** a day to that phone: an order, resend or lab choice after that is refused
>    (round 2, H-4), but a CANCEL always goes through — at the limit without its "cancelled" text (round 3, J-1); codes
>    the phone holder asks for never count (J-2); a doctor's order is never refused. Once one sender (an app, a clinic, or an EHR for one clinic) has sent 10 texts of
>    ANY kind to a phone in 24 hours, its routine texts (reminders, partial results…) wait for one summary text from
>    09:00 India time; important texts always go. One sender's orders or texts never block another sender's. [Yes.]
> 5. **OD-5 A second family app** (not yours) is approved only with its consent text, a grievance contact and a
>    data-processing agreement. [Yes, an operator checklist item.]
>
> **Rounds 1 and 2 changed what the app may do (§13):** on an adult relative's order, what the person holding the
> order's phone does through the order's link stands: their ABHA answer for good; their choice of lab (by the link, or
> by redeeming the code at a lab) while the order is at that lab — the app can neither move nor CANCEL it (409; the
> holder can cancel through the link; the lab can decline or release; **the operator cannot cancel orders today** —
> round 3, J-5, question Q-R10). If that lab declines, releases or does not respond, the holder's choice no longer
> exists: the app may propose a lab again (the holder is texted) **or cancel at once** — the holder then gets "choose
> another lab" and "cancelled" texts (round 2 H-3, as built). The app's "acknowledge" of a critical result no longer closes it (only the lab or the
> operator, having reached the patient, can); pregnancy tests and PSA are for the account holder themself only, and a
> family member keeps the relationship of their first order — one "self" per account (round 2, H-2).
>
> **Texts (paid by the network):** a family order costs the same texts as a doctor's order, minus "your tests were sent"
> when the app chose the lab for the account holder or a child (for an ADULT relative the order's phone IS told, round 1).
> A critical result adds **up to 2 texts to the lab** (one at once, one reminder); a corrected critical report sends the
> patient a "corrected" critical text (round 2, H-6). The patient's critical text is **at most 3 SMS segments**
> (measured, round 3 J-6) — 5 to 7 if the lab's name is written in Hindi or another non-Latin script. Above 10 texts a day from one sender to one phone, that phone gets
> **1 summary text per sender** the next morning instead of that sender's routine texts. **Worst case a stranger can
> receive from ONE family app's own actions: 20 texts a day** (measured, §8); from a clinic or EHR key: no per-phone
> limit (a doctor is accountable) until the proxy limit exists.
>
> **What is billed:** nothing yet. When billing starts, the **lab** pays for a completed family order exactly as for a
> doctor's order (once, to the first completing lab). The family app and the patient never pay the network.
>
> **Go-live blockers:** a healthcare lawyer on the test list (OD-1) and the consent wording (OD-2) — and on question
> Q-R1 (must an adult relative's order use the relative's own phone?); ABHA verification (plan 06) before any family
> "yes" is sent to ABHA; a per-key rate limit at the proxy for EVERY key kind — apps, clinics and EHRs (each abusive
> app can still cause 20 texts a day to a stranger, and a clinic or EHR key has no per-phone limit, KNOWN-BUGS NB-022)
> with an operator alert on many orders to one phone; plus the 04A/04B blockers still open (the patient's own "send me
> a new link", O-5).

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
- After a decline, a release or no response (or before the lab accepts), the app may choose again; it may MOVE one
  order away from a lab it had chosen at most 3 times (round 1, security M-5; round 2, H-7: a first choice, a choice
  after a decline, release or no response, and a move away from the holder's own lab do not count); the link still
  works too. **Rounds 1–2 (G-3, H-3):** on an ADULT relative's order (basis "adult patient agreed" or "lawful
  guardian"), while the order is at the lab the person holding the order's phone chose through the link or redeemed
  the code at, the app can neither move it nor cancel it (409 `PHONE_HOLDER_DECIDED`) — the holder changes or cancels
  it through the link, the lab may decline or release it; the operator cannot cancel orders today (round 3, J-5,
  Q-R10). **When the block lifts:** when that lab declines, releases or does not respond, the holder's choice no longer
  exists; the app may propose a lab again, or cancel at once without proposing one (the holder is texted "choose
  another lab" by the lab's step and then "cancelled" — round 3, J-5: this is what is built). When the app chooses or re-chooses a lab on such an order, the order's phone is texted
  ("Your lab order through <app> was sent to <lab>. [Any code sent earlier for this order no longer works.] Open this
  link to see it, choose another lab or cancel it: <link>" — round 2, spec M-1).
- The app sees exactly the same neutral lab list as a clinic, with no doctor marks. Family orders are part of the
  neutrality test.
**Cost if wrong:** the app cannot show the code on screen; the user reads the text. Round 1: a guardian who uses both
the app and the link must make later changes through the link; an adult relative's phone gets one more text per app
choice (counted against that app's own budget). Round 2: an app that placed an order by mistake cannot cancel it once
the holder chose its lab — the holder or the lab must; on an account holder's own or a child's order the app and the
link may change the lab back and forth without limit (the holder is the account holder or the parent). **When it fails:** the order's phone is the account holder's own (§14,
Q-R1) — then the "holder" is the account holder and the rule protects nobody else.

## 5. Results for the app **[confirm — P5-12, P5-14]**
The app sees the **patient's view** (current reports, the fixed "corrected" sentences, the plain critical notice —
never the lab's comments, superseded files or the alert timeline). It downloads current reports only. Corrections,
withdrawals and "could not be done" reach the app by webhook and the patient by text, worded "contact <lab> or a
doctor". **Cost if wrong:** the app cannot show the lab's comments — neither can the patient (ruling E-1).

## 6. Critical results with no doctor (OD-3) **[confirm — P5-13]**
At once: (1) the order's phone is texted "One result from <lab> on lab order <ref> needs a doctor's attention soon.
Please contact a doctor today. See it here: <link> Call the lab on <phone>. If you feel unwell, seek care now." —
round 1 (G-5): `<ref>` is the order's short reference (the same one the app shows, e.g. `1A2B-3C4D`) so a family sharing
one phone can tell which order it is; the link opens that order's results (no name, relationship, test or value); this
text is never held and replaces the usual "your results are ready" text for that report — so it also says what kind of
report it is (round 2, H-6): "All your lab results on this order are ready." (and "Some tests could not be done."),
or "Some of your lab results on this order are ready; the rest will follow."; and a CORRECTED
critical report says "<lab> has corrected a lab report on lab order <ref>, and one result needs a doctor's attention
soon … See the corrected report here" (before round 2 a family got an identical second alarm and was never told the
report had changed); (2) the app gets the webhook;
(3) the lab is texted "please phone the patient now; your dashboard or lab software shows the number". The network never
picks a doctor (no referral). **Round 1 (G-6):** the alert closes ONLY when a person reached the patient — the lab
records "patient contacted", or the operator does (`POST /api/v1/admin/critical-alerts/{order}/patient-contacted` with
a reason that says what the operator can do — round 2 (H-9): the lab confirmed to the operator that it reached the
patient, the operator reached the app's account holder, or the patient told the operator they got care (the operator
never sees the patient's phone, so "the operator phoned the patient" is gone); audited, the operator named; the
operator's list shows each alert's kind, so the operator sees which ones are theirs to close). The app's "acknowledge" is recorded as "seen in the app" (who, when) and closes nothing. If nobody
records the call within the escalation window (30 minutes), the lab gets **one** reminder and the order appears on the
operator's list, "since" the time the alert was raised (never reset by hourly retries); it stays there until the lab or
the operator records the call. A lab with no phone on file puts the order on the operator's list at once. It is never shown as
"escalated" (no clinician was reached) and never pages any clinic. The lab's own legal duty to communicate critical
results is unchanged. **Cost:** at most 2 lab texts per critical report; the patient's critical text is **at most 3 SMS
segments** in every state with the longest allowed lab name (60 characters) and a 40-character web address — measured
by `test_the_family_critical_text_fits_three_sms_segments_in_every_state` (round 3, J-6: before, it was 3 to 4 segments
while this note said "about 2"; the lab is now named once and "the page says which" was dropped): 320–402 characters
for an 8-character lab name, up to 454 with a 60-character one (the GSM-7 limit for 3 segments is 459). A lab name with
any Hindi (non-GSM) character makes the whole text UCS-2: measured 5 to 7 segments; a correction that is still critical sends a "corrected" critical text instead of the "corrected" results text
(never both). **When it fails:** the patient depends on reading the text and on the lab phoning.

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
- **The app's own actions (round 2, H-4):** the texts one family app's OWN actions cause to one phone — an order's
  link, code or "sent to", a resend, a lab choice on an adult relative's order, a cancel — are at most 20 in any 24
  hours (setting `APP_TEXTS_PER_PHONE_PER_DAY`). An order, resend or lab choice that would cause the 21st is refused
  (429 `TOO_MANY_TEXTS_FOR_PHONE`) before anything is stored or sent. **Round 3 (J-1): a cancel is never refused** — below
  the limit its "cancelled" text goes (and counts); at the limit the order is cancelled WITHOUT the text, recorded as an
  order event (`TEXT_SUPPRESSED`, reason `APP_TEXT_BUDGET`, webhook `order.text_suppressed`), and the order's link then
  says "This lab order was cancelled" (410 `ORDER_CANCELLED`); so the 20 stays absolute. **Round 3 (J-2): only texts the
  app's OWN action caused count** (each text records it): a code the phone holder asks for on their own page never
  counts and is never refused by it (the holder's own limits stay); a RESULTS-link resend by the app is neither counted
  nor refused (the per-order and per-phone link limits still apply). Texts a lab, a timer or results cause (choose
  another lab, reminders, results, critical, corrections) never count and are never refused. A clinic's or an EHR's
  orders are not limited by it (a registered doctor is accountable). The 429 says whether a link already sent for that
  order still works, and never claims one that does not exist (round 3).
- **Texts:** counted per (sender, phone) — per (EHR, clinic, phone) for an EHR's orders (round 2, H-1: two clinics
  behind one EHR never use up, hold or refuse each other's): every patient text an order of that sender caused
  (important ones included).
  Important texts always go (links, "sent", codes, "choose another lab" after a decline/release/no response, cancelled,
  expired, new sample, paused, results complete, corrected — also when merged into one follow-up —, withdrawn, not done,
  critical, and — round 1 G-2 — the FIRST text that carries an order's results link and any partial result with a
  critical value). Once a sender has sent 10 texts to a phone in 24 hours, its routine ones — reminders, "accepted but no
  sample yet", "results overdue", later partial results, "not accepted yet" — are **held**: not sent, no new link (the
  earlier link keeps working). From 09:00 India time the next day the phone gets ONE summary per sender (never two on one
  India day, however a backlog is split — round 2, data M-1). **Round 3 (J-3):** it names each order its held texts were
  about (by the short reference, at most 3, the rest counted) with an instruction that WORKS in that order's state at
  summary time, e.g. "Since our last message you had more updates about your lab orders than we text in one day. Lab
  order 1A2B-3C4D is at City Lab; if you have not given your sample yet, please visit City Lab. Lab order 5E6F-7A8B: to
  choose a lab, ask your clinic for a new link." Waiting for a lab: a new link (from the clinic; "open <app> to get a
  new link" for the account holder; "ask the family member who ordered this for you through <app> for a new link" for
  an adult relative — J-4); at a lab that has not accepted: a new link to choose another; accepted: "please visit
  <lab>"; sample taken: "contact <lab>"; results: "use the results link we sent you" while it works, otherwise a new
  results link (the clinic's or app's resend works in that state); closed: "is closed". It carries no link itself.
  (Round 2's single sentence "ask … to send you a new link" was refused (409) for orders already at their lab, and
  dropped "please visit <lab>".) Held texts recorded before round 3 (no order known) get "contact the lab or your
  clinic / the person who ordered the tests through <app>". A held reminder is recorded as held (event `REMINDER_HELD`, webhook
  `order.reminder_held`), never as "reminder sent". Settings `PATIENT_TEXTS_PER_PHONE_PER_DAY`, `PHONE_SUMMARY_HOUR_IST`.
  Code texts (OTP) keep their own limits. Nothing a caller does resets these counts. The operator sees counts per
  (sender, phone digest), never the number. **Round 3 (J-8):** one summary sweep runs at a time; a held-text row is
  marked "unreadable" only when the worker HAS its key and still cannot read it; a row on a key the worker has not loaded
  is left alone, logged and counted ("key not available") and summed up once the key is configured; any other failure
  (a database error, a failed queue insert) is retried by the next sweeps and given up (marked, reported) only after 5
  failed attempts — **cost:** such a summary arrives up to one sweep interval late per retry. The owner can clear a mark
  (`python -m app.cli clear-unreadable-holds`, owner credentials, audited) so later sweeps try again. Run ONE timer
  worker per deployment until the other timers have a leader lock (the summary sweep itself is safe with several).
**Measured worst case per sender (round 2, security I-4; test `test_a_family_app_cannot_cause_more_than_20_non_result_
texts_to_one_phone_a_day` and a probe):** one family app spraying a stranger's phone with orders, resends and cancels
causes **20** texts that day (measured: 14 order links and resends + 6 "cancelled" texts), then every further order,
resend or lab choice is refused and every cancel goes through silently (round 3: measured again with orders, lab choices
and moves on adult relatives' orders and cancels — exactly 20, `test_a_family_app_causes_at_most_20_texts_to_one_phone_
whatever_it_does`) (before round 2 the same spray caused 26,
and this note said 10). On top come only texts that labs, timers or results cause on those orders (a decline's "choose
another lab"; reminders, which are held above 10 and summed up in 1 morning text; one "closed" text per order when it
expires days later). Every other approved app can do the same (each its own 20). A clinic or EHR key has NO per-phone
limit: 25 orders to one phone = 25 texts (measured) — a stolen or careless clinic/EHR key can text one
phone without bound until the proxy's per-key rate limit exists (go-live item, NB-022).
**Cost if wrong:** a household with more than 10 orders a day from one app on one phone waits a day; an honest app that
has caused 20 texts to one phone in a day cannot order, resend or choose for an adult relative for that phone until the
next day (it can always cancel; at the limit the holder is not texted about the cancel); a patient may learn of a reminder or a later partial
result from the morning summary instead of at once. **When it fails:** many apps target one phone (each has its own
budget); a clinic or EHR key is abused (no per-phone limit).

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
  re-chooses a lab for such an order. **Corrected in round 2 (H-3):** as first built, the app could still CANCEL the
  order the holder chose and re-order it at its own lab, while this note said the choice "stands"; now the app's
  cancel is refused too, and the block lasts while the order is at the holder's lab — it lifts when that lab declines,
  releases or does not respond (see H-3 below). **Cost:** a guardian using both the app and the link makes later
  changes through the link; one more text per app choice. **Fails when:** the order's phone is the account holder's
  own (Q-R1).
- **G-4 Sensitive tests are for the account holder themself [confirm with the lawyer].** Pregnancy tests (beta-hCG,
  urine pregnancy) and PSA are SELF_ONLY (seed v4): refused (422 `TEST_ONLY_FOR_SELF`) for a child or an adult relative,
  checked again at every send. HIV and hepatitis B/C stay "needs a doctor". The seed has no syphilis/STI or drug-screen
  test; any added later must be "needs a doctor" or SELF_ONLY. **Cost:** an account holder cannot order these for an
  adult relative through the app; the relative orders them as SELF in their own account.
- **G-5 The critical text says which order.** It carries the order's short reference and a working results link (above).
  **Cost:** none in extra texts (it replaces the results text) — **corrected in round 2 (H-6):** replacing the results
  text also dropped "corrected", "the rest will follow" and "some tests could not be done"; the critical text now says
  them. **Fails when:** the family does not look at the app's reference.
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

**Review round 2 (H-1..H-9; the coordinator's, made for you, reversible).** Three reviewers found 0 Critical, 9
Important and 18 Minor problems (security 5/4, spec 2/7, data 2/7). Builder details are in the ledger.
- **H-1 An EHR's doctor orders are budgeted per clinic.** Before: two clinics using one EHR counted as ONE sender — clinic
  A's links to a phone used up clinic B's resends for that phone (429), and A's texts held B's routine texts. Now every
  per-phone budget and hold of an EHR's orders is per (EHR, clinic, phone). **Cost:** none for honest use. **Fails
  when:** one clinic uses several EHRs (each has its own budget, as any two senders).
- **H-2 SELF_ONLY cannot be escaped by re-labelling [confirm].** Before: the same family member could be "child" on one
  order and "self" on the next (a pregnancy test for an adult daughter), and an account could hold any number of
  "self" patients. Now a patient reference keeps the relationship of its first order (422 `RELATIONSHIP_CHANGED`) and
  an account has one "self" (422 `SELF_ALREADY_RECORDED`) — enforced by the database too. **Cost:** an app that
  mislabelled someone must use a new patient reference; nobody can correct it yet (Q-R6). **Fails when:** the app lies
  from the first order (Q-R1 is the real protection).
- **H-3 The phone holder's lab choice cannot be cancelled away by the app [confirm].** On an adult relative's order,
  while the order is at the lab the holder chose through the link or redeemed the code at, the app can neither move
  nor cancel it (409 `PHONE_HOLDER_DECIDED`). Who can still cancel: the holder (link), the lab (decline/release) —
  **corrected in round 3 (J-5): the operator cannot cancel orders today** (no route; Q-R10). When that lab declines,
  releases or does not respond, the block lifts: the app may propose a lab (the holder is texted) **or cancel at once**
  (the holder gets "choose another lab" and then "cancelled"). Replaces round 1's "permanent, even after a decline". **Cost:** an app that
  placed such an order by mistake must ask the holder or the lab to cancel it. **Fails when:** the order's phone is the
  account holder's own (Q-R1).
- **H-4 The app's own actions have a text budget [confirm].** At most 20 texts a day from one family app's own actions to
  one phone; the action after that is refused (429), nothing stored or sent. Lab, timer and result texts never count.
  Clinic and EHR orders stay exempt. The true worst case per sender is in §8 (20 per app; unbounded per clinic/EHR key
  until the proxy limit). **Cost:** an honest app above 20 texts to one phone in a day waits until the next day —
  **replaced in round 3 (J-1): a cancel is never refused** (that refusal kept unwanted orders alive and texting). **Fails when:** many apps target one phone; a clinic or
  EHR key is abused (Q-R9).
- **H-5 The history of sent texts cannot be rewritten.** The service may change a sent text only by delivering it,
  blanking a secret in it (once — **round 3, security M-1: before, the database let a "redaction" write ANY new text
  once, even into a text not yet sent; now a redaction can only blank the body, only of a delivered text that held a
  link, code or OTP**) or re-encrypting it under a registered new key; sender, clinic, template, time and
  destination never change (a database trigger and exact grants; older rows without a sender still deliver and redact).
  **Cost:** none. **Fails when:** someone with the database OWNER's credentials changes it (NB-008).
- **H-6 The critical text says what kind of report it is.** "All your lab results on this order are ready" / "some …
  the rest will follow" / "some tests could not be done", and a corrected critical report says "corrected". **Cost:**
  **corrected in round 3 (J-6):** 3 SMS segments at most (measured; it was 3–4 before the round-3 shortening, not 2). **Fails when:** the family reads only the first line.
- **H-7 The 3-move cap counts only real moves.** Only moves AWAY from a lab the app had chosen count; a first choice and
  choices after a decline do not. **Cost:** on an account holder's own or a child's order the app and the link may keep
  changing the lab. **Fails when:** an app keeps moving such an order (the lab sees each move).
- **H-8 The morning summary never points at a dead link.** It no longer says "open the latest link". **Replaced in round 3
  (J-3):** its single "ask … to send you a new link" was refused for orders at their lab; each order now gets an
  instruction that works in its state (§8).
- **H-9 The operator's closure is worded truthfully.** Reason codes: the lab confirmed to the operator that it reached
  the patient; the operator reached the app's account holder; the patient told the operator they got care. The list
  shows each alert's kind. **Cost:** none.
- **Round-2 minors, all fixed:** a forged key fingerprint can no longer redirect a held text or a sent text (the owner
  registers key fingerprints and marks the CURRENT one; a rotation goes only to the current key, from one that is not,
  and a row on the current key is frozen — after the automated security review of round 2, S-2; one more step in the
  rotation procedure). **Remaining gap:** a held text or sent text still on the OLD key during a rotation window can be
  redirected ONCE by a compromised service process (it can copy another row's encrypted phone while moving the row to
  the current key); the full fix binds each encrypted value to its row (KNOWN-BUGS NB-025, a carry-forward item); a toll-free or landline number in a member's
  name never reaches a text (a name with more than 6 digits in total is texted as "the lab" — S-1); a second person's "seen in the app" is audited; the holder's text says plainly that an
  earlier code no longer works; the `order.reminder_held` webhook is tested; this box points to the [confirm] items; one
  bad held-text row or one failing summary never stops the others and the operator sees every unreadable row and their
  count; a backlog never sends two summaries in a day; key rotation skips (and reports) unreadable held texts; a refused
  downgrade loses nothing; the critical-alert role check is a real (validated) check.

**Review round 3 (J-1..J-10; the coordinator's, made for you, reversible).** Three reviewers found 0 Critical, 8
Important and 18 Minor problems (security 1/6, spec 3/6, data 4/6). Builder details are in the ledger.
- **J-1 The app's cancel is never refused for text volume [confirm].** Before (round 2's H-4): at its 20-text budget
  the app's cancel was refused — the unwanted order stayed live and kept texting the same phone (reminders, expiry),
  and an order the app chose for the account holder or a child, which never had a link, could only be stopped by the
  lab (which went on to take a sample). Now the cancel always goes through; at the budget its "cancelled" text is not
  sent (recorded as `TEXT_SUPPRESSED`, ids only) and the order's link says "This lab order was cancelled" (410).
  **Cost:** at the budget the holder of the phone is not texted that the order was cancelled (they learn it by opening
  the link, or from the app). **Fails when:** the holder relies on a text and never opens the link.
- **J-2 Texts the phone holder or results cause never count against the app.** A code the holder asks for on their
  own page, and a results-link resend by the app, are outside the 20 (each text records whether the app's own action
  caused it); the 429 never claims a link that does not exist. **Cost:** an app can add up to 10 results-link texts a
  day to a phone beyond the 20 (the per-phone link limit) — only on its own orders with results. **Fails when:** never
  for a stranger (an order needs results first).
- **J-3 Every instruction in the morning summary works.** Each order is named with an instruction that works in its
  state at summary time (§8), each followed through the API by a test. **Cost:** a longer summary (up to 3 orders by
  name, then "N more"); the summary now names labs and order references (never names, tests or values). **Fails when:**
  the clinic or app does not send the new link it is asked for.
- **J-4 Texts to an adult relative say who ordered [confirm].** On an adult relative's order, texts and the link page
  say "the family member who ordered this for you through <app>", never "the app you ordered through". **Cost:** a
  longer phrase. **Fails when:** the order's phone is really the account holder's (Q-R1) — then the account holder reads
  "the family member who ordered this for you".
- **J-5 This note is true about cancelling.** No operator cancel exists (Q-R10); after the holder's lab drops the order
  the app may cancel at once (kept). The `RELATIONSHIP_CHANGED` refusal no longer promises an operator correction.
- **J-6 The critical text's true length.** Measured and pinned at 3 SMS segments at most (§6).
- **J-7 A downgrade refuses before its first step, whatever the target.** `alembic downgrade base` used to skip the
  check and lose data (dev only); every refusal (family orders, texts naming their sender or clinic, registered key
  fingerprints, round-3 data) is now checked for the whole path first. **Cost:** none (dev/test only).
- **J-8 A failing summary is retried; only real corruption is marked.** §8. **Cost:** a summary may be up to one sweep
  late per retry; run one timer worker per deployment. **Fails when:** the 5th attempt fails too (marked and reported;
  the owner can clear it).
- **J-9 / J-10 Tests that really fail when a rule is removed:** the text budget's lock, what it counts, the results
  resend, the adult relative's lab choice, the free choice after a decline, one summary per clinic, the summarised-row
  guard and the one-"self" index (each proven by removing it: the data reviewer's mutations). **Cost:** none.
- **Round-3 minors:** a redaction can only blank a delivered secret text (security M-1); every plan-05 trigger runs with
  a fixed search path, so a temporary table cannot fool the key check (M-2); the unreadable-hold mark is a guard against
  ACCIDENTS, not against a compromised service process (M-3, data M-5); **phone numbers spelled out in words or with
  look-alike letters** ("Lab nine eight seven…") still reach a text — accepted with no code: lab, clinic and app names
  are approved by the operator at joining, who must refuse such names (M-4, KNOWN-BUGS NB-026); **a fresh account
  reference lets an app call anyone "self"** — H-2 stops re-labelling within one account, not a user who opens a second
  account (the sample still needs the person at the lab; Q-R1/OD-2 is the real protection, M-5); on an account holder's
  own or a child's order the app and the link may change the lab back and forth without limit (no texts; each move
  notifies the labs — data M-4, accepted); a flaky test fixed (data M-6).

## 14. Questions for you (rounds 1, 2 and 3)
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
- **Q-R6 (round 2, H-2) — may the operator correct a family member's relationship** (an app's honest mistake)?
  *Recommendation: yes, audited, with the app's written request; not built now (it needs an operator route and a
  reason list).*
- **Q-R7 (round 2, H-3) — confirm: the app cannot cancel an adult relative's order while it is at the lab the holder
  chose; the block lifts when that lab declines, releases or does not respond.** *Recommendation: yes (built); decide
  with the lawyer under OD-2.*
- **Q-R8 (spec round 2, Q-3) — PSA for an adult relative?** PSA is mostly ordered for older men, often by an adult child
  managing a parent's health; SELF_ONLY makes the parent order it in their own account. *Recommendation: ask the lawyer
  whether PSA may be ordered on "adult patient agreed" (and only on the relative's own phone if Q-R1 is yes); keep
  pregnancy tests SELF_ONLY.*
- **Q-R9 (round 2, H-4) — clinic and EHR keys have no per-phone limit** until a proxy limit exists (25 orders to one
  phone = 25 texts, measured). *Recommendation: accept for the build; put a per-key rate limit at the proxy for EVERY
  key kind on the go-live list, with an operator alert on many orders to one phone.*
- **Q-R10 (round 3, J-5) — should the operator be able to cancel an order, audited and with a reason** (e.g. at an
  app's written request when the phone holder chose the lab, H-3)? Today nobody but the holder, the lab or (when
  unblocked) the app can. *Recommendation: yes, later — a carry-forward item; not built.*
- **Q-R11 (round 3, J-4, with Q-R1) — confirm the adult-relative wording** "the family member who ordered this for you
  through <app>". *Recommendation: yes.*
