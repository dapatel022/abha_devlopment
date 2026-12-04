# Amendments to the lab-order design — the web app and its backend additions (plan WEB)

**Status: PROPOSED — for the owner to confirm.** Written 2026-12-03 with plan
`docs/superpowers/plans/2026-12-03-plan-web-dashboards.md` (Part B). The approved design
(`2026-11-23-lab-order-network-design.md`) is NOT edited. This note records what the backend builder added for the web
pages, with the cost and the failure cases of each, and the questions only the owner can answer. Every number below was
measured by a test named beside it (DONT-DO #71).

> **THE SHORT VERSION**
>
> - **"Text me a new link" (O-5) is built (B1a–B1c)**: a patient whose link expired, or who lost the text, can get a
>   new one — texted ONLY to the phone the order was placed with. Built with the recommended answers to **OD-W3**:
>   at most **2 per order per India day, 10 minutes apart**; a results link only while the latest report is younger
>   than **90 days** (`PATIENT_SELF_LINK_RESULTS_WINDOW_DAYS`). It never uses up the clinic's resends, the lab's result
>   texts, the routine-text ceiling or a family app's budget. **Since web review round 2 also:** at most **4 per
>   (sender, phone) per India day across orders** and **6 per order in all** — see "Round 2 changes" at the end.
>   **Since round 3:** the patient's own "Text me a new link" from an old link never uses that 4-a-day budget (only
>   someone typing a phone and a reference does) — §14.
> - **Correction to §13 (round 3):** the "clinic phone" a lab sees during an open critical alert is the clinic's ONE
>   registered contact — for a one-doctor clinic usually the doctor's own mobile. **OD-W11 is asked again** (§9).
> - **It needs a new text registered with DLT before real patients** (`PATIENT_NEW_LINK`, wording in §1.2).
> - **Go-live gate (NB-022):** the hosting proxy MUST rate-limit `/api/v1/patient-links/renew` and `/find` per IP.
>   Without it, anyone can make the network text a known phone up to 2 links per order per day.
> - Decisions for you: **OD-W3** (limits, the 90-day window, the wording), the DLT text, and the questions in §9.
> - **The web pages (tasks A1–C4, D1):** what each owner decision (OD-W1..OD-W10) was built as, and what it costs, is in
>   §10. **Not built and not protected yet:** a fresh code before dangerous admin and operator acts (OD-W7, OD-W8 —
>   NB-034). **A bug the last task found and fixed:** a patient asked to "confirm your ABHA" had no button to do it on an
>   order that already carried an ABHA (§11). What was tested and what was NOT is in §12.

## 1. "Text me a new link" — the groundwork (task B1a)

### 1.1 What was built
- A link the PATIENT asked for is marked (`patient_links.requested_by_patient`; the database refuses a link marked as
  asked for by both the patient and the clinic).
- It is texted through its own message, `PATIENT_NEW_LINK`, to the order's own phone. The message is **essential**:
  never held above the per-phone ceiling, never merged, never throttled.
- **Its own limits, per ORDER** (never per phone across senders — DONT-DO #62): at most
  `PATIENT_SELF_LINKS_PER_ORDER_PER_INDIA_DAY` = 2 per India day (the database's clock), and none within
  `PATIENT_SELF_LINK_MIN_MINUTES` = 10 minutes of the order's last one. Above a limit, nothing is sent and the page's
  answer is the same as when something was sent.
- **Never anyone else's budget:** the clinic's 5 links per order per day (`_counts_for_resend`), the lab's automatic
  result texts (`_automatic_result_links_today`), the per-phone routine-text ceiling (`texts_today`) and a family app's
  20-texts-a-day budget (`app_action` false) all ignore it. Tests: `tests/test_web_self_link_base.py`.
- **Which link:** a RESULTS link when the order has results (a report exists and the order is REPORT_READY, COMPLETED,
  IN_TESTING after a withdrawal, or CLOSED_NOT_PERFORMED) and its latest report is younger than 90 days; otherwise a
  CHOICE link while the patient may still choose a lab (waiting for a choice, a confirmation, or at a lab that has not
  accepted) and the sender can send; otherwise nothing.
- Every link sent is audited (`order.link_self_requested`: the order id, CHOICE or RESULT, and RENEW or FIND — no
  phone, no name, no token).

### 1.2 The new text (needs DLT registration)
"Here is the new link you asked for to your lab order ABCD-EFGH from Dr. Rao: <link> If you did not ask for it, you can
still use this link; your earlier link no longer works. Never share it." (A family order: "… lab order ABCD-EFGH placed
through <app>: …".) Web review round 2 (UX2-15) replaced "ignore this message": a person who ignored it had no working
link.

- It names the order's short reference (a family sharing one phone can tell which order) and who ordered it. It never
  names a test, a value, the patient or a lab.
- **Measured length:** 236–306 characters, **2 SMS segments** (GSM-7) with the longest allowed doctor or app name (60
  characters) and a 40-character web address. **Since round 2:** 25 characters longer — 260 characters / 2 segments
  with a short doctor name, 313–323 characters / **3 segments** with a 60-character doctor or app name. A Hindi app or doctor name makes the text UCS-2: about 5 segments.

### 1.3 Costs and failure cases
- **No link for an order that is at a lab after it accepted** (ACCEPTED, SAMPLE_COLLECTED, IN_TESTING without a report):
  the plan's rule sends nothing there — the patient has nothing to choose and no results yet. The page tells them whom
  to ask. Cost if wrong: a patient who wants to cancel or see the lab's address cannot get a link themselves.
- **After 90 days** a results link is not sent; the patient asks the clinic or app (which can still resend).
- A stranger who knows a phone number and an order reference can make the network text that phone (at most 2 a day per
  order; since round 2 at most 4 a day across one sender's orders, 6 per order in all). The text says the link can
  still be used. The proxy limit is the go-live gate.
- Every new link replaces the previous one (one live link per order): a stranger's press means the patient must use
  the newest text.

## 2. The two doors to a new link (tasks B1b, B1c)
- `POST /api/v1/patient-links/renew {token}` — from an OLD link (expired, or replaced). Nothing is sent when that link
  (or any newer link of the order) still works: the page simply continues. Otherwise a new link to the order's phone.
- `POST /api/v1/patient-links/find {phone, short_ref}` — the "Lost your link?" page (`/o/new`): the phone number the
  order was placed with and its reference (`ABCD-EFGH`, any case or separator). The typed number only FINDS the order;
  the link always goes to the order's own phone. The order is looked up through the database's primary-key index (no
  table scan, tested with `EXPLAIN`).
- Both always answer `202 {"status": "ACCEPTED"}` — byte-for-byte the same for a hit and a miss (status, body and every
  header except `Date`, tested). **The TIME differs** (a hit writes a link and a text): measured — see §2.1. Accepted
  in ruling W-3; the proxy's rate limit is the go-live gate.

### 2.1 Measured times (TIMING)
Measured 2026-12-03 on the developer machine against the local database (`test_renew_timing_measured`,
`test_find_timing_measured`, 50 hits and 50 misses each, median): **renew** hit 11.3 ms, miss 2.9 ms; **find** hit
11.3 ms, miss 3.1 ms. So a caller who times the answer can tell (about 8 ms) whether a link was sent — i.e. whether a
phone number and reference belong to an order that can get a link now. Accepted (W-3); the proxy's per-IP limit keeps
such probing slow. If the owner wants the answers indistinguishable, the sending can move to the background worker
(the answer then never waits for it) — not built.

## 3. The morning summary sentence (task B1d) — built, switched OFF
`PHONE_SUMMARY_NEW_LINK_LINE = false` until OD-W3 and DLT. When on, each order the summary names gets "Lost your link?
Open <web>/o/new and enter this phone number and the order reference." — only when `find` would send a link for that
order in its state at summary time (waiting for a lab, at a lab that has not accepted, results within 90 days); never
for an order at a lab that accepted it, in testing, paused or closed (`test_each_summary_kind_followed_through_find`).
The per-order limits (2 a day) can still make a press send nothing that day. Measured length: §3.1.

### 3.1 Measured summary segments
A summary naming three orders (waiting for a lab, at a lab that has not accepted, part results), measured by
`test_summary_segments_measured`: **504 characters = 4 SMS segments without the sentence; 810 characters = 6 segments
with it** (the sentence is about 100 characters and is repeated for each order it applies to, as the plan says). If the
owner prefers, it can be said once at the end of the summary for every order that qualifies — a small change.

## 4. The patient's page names who ordered (task B2; OD-W4)
`GET /patient/order` gains `ordered_by_text` ("Ordered by Dr. X" / "Ordered through <app>" / "Ordered for you by a
family member through <app>"), `ask_about_text`, `get_new_link_text` (the "Text me a new link" button first, then the
clinic or app), `for_adult_relative`, and for family orders `consent_basis_text` — four fixed sentences (one per basis):
"You placed this order for yourself through <app>." / "A parent or guardian placed this order for a child through
<app>." / "A family member placed this order for you through <app> and said that you agreed to these tests." / "A
family member placed this order for you through <app> and said that they are your lawful guardian." **OD-W4: show
these, re-word them, or hide them (with the lawyer, OD-2).** The texts' "get a new link" wording named the button
too (the morning summary: "press "Text me a new link" on your order page, or ask your clinic for a new link") —
**removed from the texts in web review round 2 (API2-10)**: the page opens only through the link the reader may have
lost, and a live page has no such button. The page itself still names it.
**Cost, measured:** the button's words add 50 characters to each summary line that tells the patient how to get a new
link — a three-order summary (waiting for a lab, not yet accepted, part results; "Near Lab - TEST ONLY") grows from 418
characters / 3 SMS segments to 568 characters / 4 segments.

## 5. Background reads and the server idle limit (tasks B3, B4, B7)
- Count-only routes for the pages' background checks (no ids, no names, not audited, never a results read):
  `GET /orders/alert-counts`, `GET /lab/orders/alert-counts`, and an open order's `GET /orders/{id}/seq`,
  `GET /lab/orders/{id}/seq`. They NEVER keep a dashboard session alive (decided by the route, not by any header).
- **OD-W2:** a dashboard session ends after **30 minutes** with no request (`SESSION_IDLE_MINUTES`), on the server
  (database clock). The browser's own limit is 15 minutes with a keep-alive at most every 5 minutes of activity. Cost:
  a doctor who leaves a page open and comes back after 30 minutes signs in again (one OTP). The 30-minute critical-result
  escalation runs on the server whatever the browser does.
- The order page reads `open_flags` (every outstanding flag, not only the top one) and `viewer_actions` (what this
  person may do — the same checks the action routes make) without reading the results: opening an order never clears a
  flag; only "Show results" (a person's review) does.

## 6. The operator's support view (task B6)
`GET /api/v1/admin/orders/{id}` — ids, states, the sends (which lab, how chosen, when, why it ended) and the events;
never the patient, tests, notes or prices; every view audited. `GET /admin/texts/phone-status` and
`GET /admin/texts/cancelled-orders?days=1..90` — the CLI's lists (digest prefixes and counts), audited. New CLI
`deactivate-operator-user --user-id U --actor A` (the e2e harness closes the operator login it made).

## 7. Small additions (tasks B5, B8, B9, B10)
- `GET /api/v1/public/pincodes/{pincode}` — a lab's location from its pincode's centre (the same point the lab list
  uses); a pincode known only approximately is refused for a lab location (WD-8; OD-W5 map pin later).
- Every `/api/v1` answer says `Cache-Control: no-store` (no browser or proxy keeps a copy).
- The patient's results name each value's test (a panel's component by its own name: "Haemoglobin", never "HB") and
  carry a header saying WHOSE results they are: first name and last initial ("Meena T."), the year of birth (or an age
  band, "40-49", when only an age was given) and the order reference — so a parent holding two children's results on
  one phone cannot mix them up (web review UX-7). Sex is not in the header (the coordinator's list did not include it).
- Invite and key-claim tokens can be sent in a POST body (`/public/invites/peek|complete`,
  `/public/api-key-claims/peek|collect`); the old routes with the token in the path stay until the web app has moved.
  Go-live gate: the proxy must not log those paths (web review SEC-2).

## 9. Questions for the owner (added by Part B)
- **OD-W3:** confirm 2 per order per India day, 10 minutes apart, and the 90-day results window.
- **DLT:** register the `PATIENT_NEW_LINK` wording above (or give us the registered wording), and the summary's
  "Lost your link?" sentence (§3) before switching it on.
- **OD-W2:** 30 minutes on the server (§5).
- **OD-W4:** the four consent-basis sentences on the patient's page (§4).
- **OD-W9:** 10 idle minutes on a patient's results visit (§10).
- **OD-W10:** a PDF already open in another tab stays visible after an idle sign-out — accept? (§10)
- **OD-W11 (web review round 2; reworded in round 3, AA-7):** should labs see the clinic's registered contact number
  during an open critical alert — **today YES** — and should the ordering doctor's number be added? Know first: that
  number is the clinic's ONE contact given at joining. It is also where the network sends the clinic's security notices
  (invitations, key-claim links, contact-change warnings), it is already texted about critical results, and for a
  one-doctor clinic it is usually the doctor's own mobile. A lab sees it only while an alert on ITS OWN report is open.
  A separate "phone for labs about critical results" set by the clinic is possible later (not built).

## 10. The web pages as built — the owner decisions (plan WEB A1–C4, D1)
Each was built with the recommended answer; each can be reversed.
- **OD-W1 Downloads:** npm packages from the approved list only (plus four the listed ones need — ledger A1); NO
  browser download: the journeys use the Google Chrome already installed on the machine.
- **OD-W2 Idle times:** 15 minutes in the browser (a warning one minute before), 30 minutes on the server, a keep-alive
  at most every 5 minutes while the person is active (§5). Background checks never keep a session alive.
- **OD-W3, OD-W4:** §1–§4 above.
- **OD-W5 Map pin:** not built; a lab's location is its pincode's centre (§7). Cost: a lab far from that centre is
  listed a little off.
- **OD-W6 "New / reviewed" marker:** not built (what counts as reviewed is undecided). Flags still clear only when a
  person presses "Show results".
- **OD-W7 Step-up for dangerous admin acts:** NOT built. A signed-in clinic or lab admin can create an API key, invite
  an admin, rotate the webhook secret or change the contact with no fresh code (NB-034 (a)).
- **OD-W8 Operator sessions:** NOT built. The operator has the same idle limits as everyone and no fresh code before
  approve / suspend / waive / wrong-ABHA (NB-034 (b)).
- **OD-W9 Shared family phones:** the patient's visit ends after 10 idle minutes once results are on screen
  (`VITE_PATIENT_IDLE_MINUTES`). Cost: a patient who reads slowly opens the link again (one code).
- **OD-W10 Known limitation:** a report PDF already opened in ANOTHER tab stays visible after an idle sign-out — the
  browser owns that tab. Its 5-minute download link stops working. Documented in `web/README.md`.
- **One code per hand-opened tab (W-2):** a session lives only in its tab. A person who opens a second tab by hand
  signs in again; three tabs use the 3 sign-in codes a phone gets per 15 minutes.
- **Phones (D1 Step 4):** the patient pages load 138.2 KB of compressed JavaScript (the limit is 150 KB; measured by
  `npm run check:bundle` on 2026-12-03). The time from opening the texted link to the "send me the code" step on a
  360×640 phone with Chrome's "Slow 3G" and a 4× slower processor: **11.4–11.5 s** (limit 20 s; §12).
- **What the hosting proxy must do** (headers, caching per path, paths never logged, rate limits): `web/README.md`.
  The rate limits on `/patient-links/renew|find` are a go-live gate (NB-022).

## 11. Found by the last task (D1): the ABHA check had no button
After a patient says "yes" on an order that CARRIES an ABHA, the network answers "please confirm your ABHA: ABDM will
send a code to the mobile number registered with your ABHA". The results page showed that sentence but offered the code
step only on orders sent WITHOUT an ABHA — so the patient could not do what they were told, and the results were never
added. **Fixed** (test-first, `web/src/pages/patient/d1.test.tsx`, DONT-DO #130): while the network waits for that
check, the page shows "Confirm the ABHA on this order" — one press asks ABDM for the code (nothing to type: the ABHA is
the order's), then the code. No answer is sent with the code (the question above was already answered). The ABDM
journey (`web/e2e/abdm.spec.ts`) follows it to "added".

## 12. What was tested, and what was NOT (plan WEB D1, 2026-12-04)
All on the developer's Mac against the dev database, with the host quiet (load 3–10) and the host, database and MinIO
clocks equal (to the second) at the start and end of every run.
- **Unit tests:** 82 files, **795 passed**; TypeScript clean; the safety scan 0 problems in 228 files; the patient
  pages' JavaScript **138.3 KB** compressed (limit 150 KB); the API types match the backend.
- **Every journey in a real browser** (`scripts/verify/web-e2e.sh`, the installed Google Chrome): **48 passed**, 0 failed
  — 47 on a desktop screen and 1 on a 360×640 phone — in 16.1 minutes. The API, worker and web server logs had 0 error
  lines and none of the run's 520 phones, names, codes, tokens or keys. The run's operator person was deactivated at
  the end (its session then refused: 401); every session the journeys made was signed out and every key revoked (each
  then refused).
- **The ABDM journey** (`web-e2e.sh --abdm`, against the FAKE ABDM gateway only — no call reached ABDM): **4 passed** —
  the operator makes a lab ready on the ABDM page; a patient says "yes" and confirms the ABHA on the order with ABDM's
  code (the step §11 added) → "added"; a patient names their own ABHA → "added"; the operator's wrong-patient list and
  the wrong-ABHA mark. 0 error lines, 0 leaks (the fake's log included).
- **The accessibility crawl:** every page of the router table as each of the six roles (plus each role's account page,
  start page, a page of another role and an unknown address) and the patient and public pages in each state: **0
  serious or critical problems** (WCAG 2.2 AA rules of axe-core).
- **Phones (measured, Slow 3G + 4× slower processor, 360×640):** the texted link → the "send me the code" step
  visible after **11.4 s** and **11.5 s** in two runs (limit 20 s); the code box 2.4 s after pressing "Send me the
  code"; the order page 4.4 s after "Open my order"; the lab list 2.4 s after "Show labs"; no page of the flow scrolls
  sideways.
- **R-01:** a suspended clinic could not place a new order (refused) but its doctor opened and acknowledged a critical
  result; a suspended lab disappeared from the lab list but attached a report to an order it had accepted. Both
  suspensions were lifted afterwards.
- **Family orders:** an adult relative's page says who ordered and on what basis in the network's own sentences; the
  app's cancel at its text limit went through without a text and the holder's page said "cancelled"; a critical
  result with no doctor told the lab to phone the PATIENT, reached the operator's list after the shortened window, and
  closed when the lab recorded "Patient contacted".
- **The existing live checks** on a fresh API and worker: foundation 14, members-join 27, catalogue 16, orders 25,
  results 28, family 29, money 35 steps — all PASSED, 0 error and 0 warning lines; then abdm-check 27 steps PASSED
  (its own fake gateway, API and worker; 0 error lines, 0 leaks).
- **The first live run found five things, all fixed or recorded:** the "Confirm the ABHA on this order" step (§11,
  found while writing the journey); acknowledging a critical result wiped the results the doctor had just reviewed (a
  second review was needed) and the lab profile lost its "Saved." — both fixed; the test harness could not start its
  operator person — fixed; a new link opened in the SAME tab as the old page is not read (NB-034 (e), not fixed: a link
  tapped in a text message opens a new tab, which works).
- **NOT tested:** any browser other than Google Chrome (Safari, Firefox), a real phone (only Chrome's phone profile),
  a real SMS provider (texts are captured locally), the hosting proxy and its limits, headers and caching (only `vite
  preview`), Linux or the hosting, any real ABDM system, real patients; the "open your results link" page and the
  family "paused" notice in a live journey (unit tests only); OD-W7/OD-W8 (not built).

## 13. Round 2 changes (web code review round 2 — the backend half)
Coordinator rulings Z-5, Z-8, Z-13, API2-10, UX2-15 and API2-12 (`fix-r2-code.md`). Each was written test-first
(`backend/tests/test_web_r2_backend.py`).

- **A change EHRs see (Z-8):** `critical_unacknowledged` in `GET /orders` and `GET /orders/{id}` used to stay `true` for
  ever when the lab withdrew a critical report as entered in error before anyone acknowledged it (a withdrawal never
  acknowledges). It now follows the one open-alert rule the order page's `/seq`, the `?critical=true` filter and the
  counts already used: **a withdrawn report's alert is not "unacknowledged"**. An EHR that copied the old field will see
  such orders turn `false`. Cost if wrong: none known — the critical panel already said "closed: its report was
  withdrawn", and a permanent banner taught people to ignore it.
- **Limits on "Text me a new link" (Z-13, security finding SEC2-1):** every clinic, lab and app that handled an order
  knows its reference, so per-order limits alone let one of them make the network text a patient twice a day for every
  order. Now, on top of 2 per order per India day and 10 minutes apart:
  - at most **4 self-requested links per (order's sender, clinic, phone) per India day**, across all that sender's orders
    (`PATIENT_SELF_LINKS_PER_SENDER_PHONE_PER_INDIA_DAY`). Each sender has its own count — and two clinics behind one
    EHR have one each — so one sender never blocks another. Beyond it the page's answer is the same and nothing is sent.
  - at most **6 per order over its whole life** (`PATIENT_SELF_LINKS_PER_ORDER_LIFETIME`).
  - the operator's text-status page shows self links per sender per India day (last 7 days, counts only), and each
    self link's audit row names the order's sender and clinic.
  - **Cost if wrong:** a family with 5+ orders from one clinic on one shared phone who lose all the texts on one day can
    self-serve only 4 links that day; the clinic can still resend. A patient who asked 6 times for one order must ask
    the clinic or app. Bad actors can still send 4 a day per sender per phone (the proxy limit, NB-022, stays the gate).
- **The lab can phone the clinic (Z-5):** while a critical alert on the lab's own report is open, the lab's order page
  carries the **clinic's registered contact number**. *Corrected in round 3 (AA-7, security finding SEC3-2):* this is
  NOT a separate business number — it is the clinic's one contact given at joining, also its security contact
  (invitations, key-claim links and contact-change warnings go there), and **for a one-doctor clinic usually the doctor's
  own mobile**; it is already texted about critical results. It disappears when the alert is acknowledged, closed or its
  report withdrawn, and is never shown for family orders (no clinic: the lab phones the patient, whose number it already
  sees). The doctor's LOGIN phone is never read for it. **OD-W11 is reworded in §9.** The lab's list also marks critical, overdue and
  no-doctor orders, shows each order's reference, and can be filtered to critical or overdue orders only (the same rule
  as the lab's banner counts).
- **Words (UX2-15, API2-10):** the new-link text now ends "If you did not ask for it, you can still use this link; your
  earlier link no longer works. Never share it." (DLT wording remains yours, OD-W3; measured in §1.2). The morning summary
  no longer tells the reader to press a button on a page they can only open through the link they may have lost: it
  names who sends a new link (the clinic, the app, or the family member). Measured: a three-order summary is now 404
  characters / 3 segments with the "Lost your link?" sentence switched off.
- **Joining and key links (API2-12):** invite and key-claim texts now carry the token after `#` (`…/join#<token>`,
  `…/claim-key#<token>`): a browser never sends that part to a server, so no proxy log sees it. The old
  `GET …/public/invites/<token>` and `GET …/public/api-key-claims/<token>` routes are retired (the web reads the token
  and posts it). Links texted before this change still open (the web reads both forms); the proxy must still not log
  those paths.
- **NOT tested:** a real SMS provider; the live checks after this change (`members-join-check.sh` was moved to the body
  route but not run — the dev stack was not touched); the web pages using the new fields (the web builder's half).

### 13 (web half). Round 2 changes on the pages (rulings Z-1..Z-16)
Each change was written test-first (the failing runs are kept by the builder); the words below are what people now see.

**What patients now see**
- **A value the lab sent without a flag:** the value and the lab's range, then "The lab did not mark this value — ask
  your doctor what it means." Only the lab's NORMAL flag says "Within the lab's usual range". (Before: "Within the lab's
  range" under ANY unflagged value with a range — a value of 7.2 against 3.5–5.0 with no flag was shown as in range.)
- **Beside "Get the report PDF"**, for every value that PDF still prints but that was later withdrawn or corrected:
  "This PDF also prints Potassium, which was withdrawn on 3 Dec 2026 — ignore that value in the PDF." / "This PDF also
  prints Potassium, which was corrected on 4 Dec 2026 — see report version 3." With no date known: "…which was later
  withdrawn — ignore that value in the PDF." A value marked withdrawn or corrected shows no flag. The clinic and the lab
  see the same warning beside their PDF button.
- **New links:** every "a new link is on its way" now adds "If no text comes within 15 minutes, ask <the clinic or app
  that sent the order> for a new link." The live order page no longer names a button it does not have; it says "If this
  link stops working later, open it anyway: that page lets you ask for a new link by text."
- **A link that no longer opens** (a replaced link, or an expired choice link on an order the lab already accepted) still
  offers "Text me a new link" even when nothing will be sent (the API answers the same either way, by design); the page
  now says what to do if no text comes within 15 minutes (API2-21).
- The visit's end and "Results as of" use the network's clock, also after the page reloads on a phone whose clock is
  wrong.

**What labs now see**
- **The order list** shows each order's reference and marks, in words with an icon (not colour only): "Critical result
  not acknowledged" (and a red row edge), "Overdue", "No doctor — phone the patient". The banner's lines open the list
  filtered by the API ("Show the orders with an open critical result", "Show the overdue orders", "Show the new
  orders"); the list can also show cancelled orders. The banner no longer says "phone the clinic" (a family app's order
  has no clinic): "1 critical result not acknowledged yet — open the order: it says whom to phone now".
- **The critical box** on the order page gives a number to call: since round 3 "Phone Sunrise Clinic — the clinic's
  registered contact number: +91 80123 45678" (sent only while the alert is open; see the correction above), or for a
  family app's order "Phone the patient: …".
- **"Sample collected" asks first**, naming the patient and the reference, with the fasting / pregnancy / last-period /
  clinical-note facts to check; the facts now come before the actions. Decline, give back and new-sample dialogs name
  the patient and the reference too.
- **The report form keeps what was typed** through every re-read of the order (an action, the changed banner's "Reload
  the order" — which says "Your typed report is kept." — or a refusal); it is cleared only after a report is sent.
  Enter never sends it. A number outside the range the person typed, with no flag chosen, is asked about first: "Potassium:
  7.2 is above the range you typed (3.5–5.0). Choose the lab's flag, or send without one." Replacing the PDF clears the
  "this is the patient's report" tick. Tests marked not performed can be reported later ("Tests marked not performed (a
  report clears the mark)"), also on a completed order.
- **A correction** starts from the values of the version it replaces (editable) and asks "Does the corrected report hold
  a critical result?" with no answer chosen, saying when the earlier version was marked critical.
- **Labs with an HFR id** see "Signed by (pathologist's name)", the registration number and "Conclusion" (it reaches the
  doctor and the patient's ABHA record, never the patient's page on this network); a refusal asking for them lands on
  those fields.
- A price change keeps the lab's own code; a bulk line without a code keeps the stored one.

**What clinics now see**
- "Text the patient a new link" appears only where the API sends one (a choice link while the order waits for its lab;
  a results link once results exist); otherwise "While the lab has the sample there is no link to send…". A refusal is
  said in the API's words, never "this order changed". A cancel refused because the lab collected the sample says "The
  order was NOT cancelled…" after the order is read again.
- The ABHA number is read back in groups before it is saved ("91-4455-6677-9999 — is this the patient's ABHA number?");
  Enter never saves it.
- After a lost answer, placing an EDITED order is held once: "We could not confirm whether the first order was placed
  (no answer came) — it may have been. Check the orders list before placing it again."
- The critical box words its empty case by cause ("The replacing version has no typed values — read its PDF.").

**Operators:** authorising an app, changing a member's contact (typed twice, read back), key-claim links, reissued
invites, an ABDM lab profile and the bridge address now each ask first and name whom they affect; the texts page shows
the links patients asked for per sender per India day (counts only).

**Cost if wrong:** one more press for sample collection, ABHA saves, operator acts and a changed order after a lost
answer; none for the wording changes.

## 14. Round 3 changes (web code review round 3, rulings AA-1..AA-9)
Every finding of the three round-3 reports was fixed test-first (the failing runs are kept by the builder). What changes
for people, the cost if a choice is wrong, and what was NOT tested.

**Clinics**
- **Results on screen are never older than the order (AA-1, UX3-1 — was Critical).** If the order shows that its results
  changed since the doctor pressed "Show results" (a new report, a correction, a withdrawal, a test marked not
  performed), the old results go and the page says "The results were updated — read them again." (focus moves there).
  The page never reads them again by itself: a clinic person's read is their review and clears flags for everyone.
- **"Acknowledge" only with the value on screen.** The red panel offers it only when the report the alert was raised on
  is in what was read and its current version is shown: its critical values; or "This report has no typed values — open
  its PDF before acknowledging." with the PDF button; or, when a correction replaced it with no critical value,
  "Version 2 replaced the version this alert was raised on (version 1) and holds no critical value (reason: A value was
  wrong). Read both before acknowledging.", the old critical value struck through as replaced.
- Confirmations name what they act on: "Acknowledge the critical result?" (the order, the patient and the tests),
  "Text the patient a new link?" (the order, the patient and the phone's mask), "Cancel order ABCD-1234 for Meera Iyer?".
- An order back IN TESTING because its only report was withdrawn now offers "Text the patient a new link" (a results
  link, as the API sends one then). *EHR-visible:* `GET /orders/{id}` carries its `results` summary in that state.

**Labs**
- **Flags agree with the numbers (AA-2, UX3-2 — was Critical; UX3-3; API3-1).** In the report AND the correction form:
  changing a pre-filled value or range clears its flag ("Choose the flag again: the value changed (was: Normal)."); a
  flag that contradicts the typed range is asked about before sending — "Value 1 — Potassium: 7.2 is above the range you
  typed (3.5–5.0), but its flag is Normal. Change the flag, or send as typed." (also a low flag above the range, a high
  flag below it, and no flag outside it); "Go back and choose the flag" puts the cursor on that value's flag. A report
  with a critical flag and the box unticked, or a correction answered "No critical result" with a critical flag, is
  refused: "Potassium is flagged Critical high — change its flag or answer Yes." (the network counts a critical flag as a
  critical result whatever the tick says; before, a "No" was silently overridden and the doctor was texted).
- **A typed report is reconciled with the order (AA-3).** If a colleague reports a test while you type, that test leaves
  your report: "Complete blood count was reported at 12:05 IST by your lab — your typed values for it are not sent and
  are shown here to compare." The "this is the patient's report" tick is asked again. If every test is now reported,
  the page says "Your typed report could not be sent" and shows your values (nothing is dropped silently).
- **A correction confirms its target (AA-4):** "Send the correction for Meera Iyer, order ABCD-1234, replacing report
  version 1?" with the PDF's name and the reason.
- **Leaving with typing asks first (AA-5):** a typed report or correction survives every re-read and asks "Leave without
  saving?" before any link — the banner's links included — takes you away. A correction refused because a colleague
  changed the report meanwhile keeps your typing and offers "Correct report version 2 with your typed values".
- The changed banner stays, saying "Reading the order again…", until the new reading arrives.
- The critical box: "Phone Sunrise Clinic — the clinic's registered contact number: …" (AA-7); "Record that you phoned the
  patient?" names the order and the patient. On a family app's order the critical hint says the patient and the app are
  told and the lab must phone the patient (no doctor is texted).
- Prices: re-offering a withdrawn test never sends its old own code back (that code may belong to another test now); a
  bulk line never keeps a code another line of the same upload takes. A banner link from page 3 of the list opens page 1.

**Patients**
- A value the lab did not mark, on a family app's order: "…ask a doctor what it means" (there is no "your doctor").

**Security and privacy**
- **API keys and the Back button (AA-6, SEC3-1):** a shown API key leaves the page at the moment the page is put away
  (before the browser freezes it), and every area hides the whole page as it goes into the back/forward cache, showing it
  again only after it was redrawn. *Cost if wrong:* a restored page flashes blank for two frames.
- **"Text me a new link" (AA-8, SEC3-3):** the patient's own request from an old link ("renew") no longer counts against
  the 4-a-day per (sender, clinic, phone) budget — only "find" (a phone and a reference, which every party to the order
  holds) does. *Cost if wrong:* a phone holder with many orders from one sender can renew each order's link up to its
  own limits (2 a day, 6 in all) on one day. *Residual (NB-034):* an order's party can still use up an order's own
  limits with "find" (6 in all), after which "renew" sends nothing for that order — the clinic or app can still resend.
- **The operator sees a sweep (AA-8, SEC3-4, API3-7):** the texts page now counts self links per sender AND clinic with
  how many came through "find"; "find" per lab (the order's lab at that moment — a lab holds the references of every
  order it accepted, from many senders); and phones that got more links on one day than one sender may send, across all
  senders (the phone's mask only). Migration 0078 records each self link's door and lab (ids only).
- **Old token routes retired (AA-9, API3-5):** `POST /api/v1/public/invites/<token>` and
  `POST /api/v1/public/api-key-claims/<token>` now answer 405; the token goes only in the request body. Our own live
  checks moved to the body routes. *Cost if wrong:* an outside client still using the path form must change.

**Operators:** the irreversible wrong-ABHA mark first reads the order and names its reference, state and date ("Order
0A0A-0A0A — Completed, placed …"); an unknown id never opens the confirmation. The operator's support view stays
patient-free by design, so no name or ABHA mask is shown there.

**NOT tested (round 3):** a real browser's back/forward cache (jsdom events only; the live journeys do not press Back);
the operator's new counts against real traffic; a real SMS provider; outside API clients of the retired path routes.

