# Amendments to the lab-order design — orders and lab choice (plan 04A)

**Status: PROPOSED — for the owner to confirm.** Written 2026-11-26 after plan 04A's review rounds 1 and 2.
**Amends:** `2026-11-23-lab-order-network-design.md`, mostly §4.3 (order states and timers) and §4.4 (who chooses
the lab). Everything below is already built and tested. Each item can be changed or reversed; where it is a setting,
the setting is named.

## Why this note exists
Building and reviewing plan 04A turned up situations the approved design did not cover. The coordinator made a ruling
for each one so the build could continue. These rulings change what doctors, clinic staff, labs and patients see, so
the owner should confirm them. Until confirmed, treat them as proposals.

## What was added
Each item is marked **[confirm]** (the owner is asked to decide) or **[for information]** (follows from the approved
design or the law; no decision needed).

### 1. A lab can give back an order it accepted (before the sample) **[confirm]**
**Before:** a lab could only decline an order it had not yet accepted.
**Now:** after accepting, but before taking the sample, a lab can **release** the order. It must give a reason (cannot
collect the sample, test not available, no capacity, patient did not come, other) and may add a short note. The order
goes back to the patient, who gets a text: "*<lab>* can no longer do your tests. Please choose another lab." The clinic
sees the order flagged, with the lab's reason and note.
**Why:** otherwise an accepted order the lab cannot do has no way out except the clinic cancelling it.

### 2. A lab can ask for a new sample ("recollection needed") **[confirm]**
**Now:** after taking the sample, a lab can say the sample must be taken again (insufficient, haemolysed, clotted,
damaged, wrong container, other) with an optional note. The order goes back to "accepted". The patient gets a text
asking them to visit or contact the lab, and the clinic sees the order flagged. Every recollection is kept in the
order's history. **Limit: 3 per lab** (`ORDER_MAX_RECOLLECTIONS`), because each one texts the patient. At the limit
the lab is told "This order has had the most new samples allowed. Report what you can, or contact the clinic." It can
still release the order while it is accepted, and the clinic can still cancel it before the next sample. If the order
moves to a different lab (released, then the patient chooses again), the count starts again at the new lab.

### 3. A lab that never answers loses the order after 72 hours **[confirm]**
**Before:** after 24 hours without the lab accepting, the patient and clinic were alerted, and the order could wait
indefinitely.
**Now:** the 24-hour alert stays. **After 72 hours** (`ORDER_SENT_RETURN_AFTER_HOURS`) the order goes back to the
patient: "*<lab>* did not respond to your lab order. Please choose another lab."

### 4. An accepted order with no progress raises an alert after 72 hours **[confirm]**
**Now:** if a lab accepted an order and nothing has happened for **72 hours** (`ORDER_ACCEPTED_STALL_AFTER_HOURS`), the
clinic sees the order flagged and the patient gets one text suggesting they visit the lab or contact their clinic.
**The order is never cancelled automatically.**

### 5. No order waits longer than 30 days **[confirm]**
**Now:** an order still waiting for the patient to choose a lab closes **30 days after it was created**
(`ORDER_MAX_LIFETIME_HOURS` = 720). A "decide later" code always gets its full 7 days: a new code is not issued once
fewer than 7 days of the 30 remain. The patient is then asked to choose a lab now or ask the clinic. The closing text
names the order's real date. The code text names the code's real last day.

### 6. Every order says what kind it is **[for information]**
**Now:** every order carries `order_kind`. Release 1 has only `LAB`. Pharmacy and imaging will be new kinds with their
own rules, not changes to lab orders.

### 7. Patient records: per clinic for EHR apps; each order keeps its own copy **[confirm]**
**Now:** an EHR/EMR app's patient numbers are kept **separately for each clinic** it serves. "MRN-77" at clinic A and
"MRN-77" at clinic B are two people. Each order also keeps a **snapshot** of the patient as sent with it: name, birth
date or age, sex, phone (protected), ABHA number (protected). A later order may update the clinic's record, but it never
changes what an earlier order shows to the lab, the clinic or the patient. If a reference already has a different ABHA
number, the new order is refused, because the reference probably points at someone else.

### 8. What a lab sees, and when **[confirm]**
**Before accepting:** the patient's name, birth date or age, sex, the **masked** phone number, the tests, the urgency,
the doctor's clinical note, and whether the patient should fast.
**After accepting:** the **full phone number** (to arrange collection), and, if the doctor gave them, **pregnancy status
and last menstrual period date**.
**After a cancel:** a lab that had accepted still sees the cancelled order, but no longer the phone, pregnancy or LMP. A
lab that had **not** accepted loses the order completely, as it would if the patient moved the order elsewhere.
Pregnancy and LMP details are refused for a male patient, and are never sent in a webhook. A webhook only says whether
such details exist.

### 9. What a doctor sees **[confirm]**
**Default:** a doctor signed in to the clinic dashboard sees every order **placed in their name**, whoever entered it:
the doctor, staff, the clinic admin or the clinic's EHR. They do not see other doctors' orders.
**Clinic setting:** a clinic admin can switch on **"doctors see all the clinic's orders"**
(`doctors_see_all_clinic_orders`, off by default). Each change is recorded in the audit log. Clinic staff and admins
always see all the clinic's orders. **Seeing is not acting:** with the setting on, a doctor can read a colleague's
order but can cancel it, or resend its patient link, only if it is in their own name. Staff and admins can act on all
of them, as before.

### 10. Smaller additions the owner may notice **[for information]**
- The clinic can **resend the patient's link** (the old link stops working). Up to 5 links per order per day.
- While a clinic is **suspended** (or otherwise cannot send), its patients are not told to "choose another lab". They
  are told "This order can't be sent right now. Please contact your clinic." Reminders stop, and "decide later" codes
  are not issued.
- Free text (names, notes, reasons) refuses mobile and Aadhaar numbers, however they are spaced or punctuated, and
  even next to another number. Ordinary clinical numbers pass, including platelet counts like "85000 90000"
  (both halves end in 00).
- The patient's link can be resent at most 10 times a day per phone, across all their orders.

### 11. Already in the design or earlier rulings, listed so the whole picture is in one place **[for information]**
- **The patient can move an order before the lab accepts it** (ruling O-10). While an order is SENT but not accepted,
  the patient can choose another lab from their link. The first lab is told and stops seeing the order.
- **A suspended lab's not-yet-accepted orders go back to the patients**, who are asked to choose another lab. Accepted
  work at that lab continues. A lab that changed its legal name or address only waits for the operator's re-check
  before receiving new orders. Its orders stay.
- **Support staff cannot read orders** (ruling O-12). The network operator sees no patient details. An audited support
  view showing only ids, statuses and the timeline is planned before real use.
- **Webhooks stop after 3 refusals.** If a clinic's or lab's software answers a delivery with a refusal (an HTTP 4xx
  other than "timeout" or "too many requests"), the network stops retrying after 3 attempts. The delivery log shows
  it. A replay tool is planned (plan 07).
- **Text-message code limits:** a phone receives at most 3 codes in 15 minutes and 10 a day for each purpose (signing
  in, opening an order link, confirming a code at a lab). One purpose never uses up another's allowance. A fresh order
  code never resets the phone's limits.
- **"Could not process" flag:** if the network's own timers keep failing for one order (for example, a reminder cannot
  be sent), the clinic sees the order flagged `TIMER_FAILED` and support is told. The system keeps retrying every hour.

## What the owner is asked to confirm
1. Items 1–5: the lab's ways out and the timer values (72 h, 72 h, 30 days, 3 recollections).
2. Item 7: separate patient records per clinic for EHR apps, and the per-order snapshot.
3. Item 8: the full phone, pregnancy and LMP only after the lab accepts.
4. Item 9: the doctor-visibility default, and offering the clinic setting at all.

Each answer goes into the conversation summary. Once confirmed, this note's status becomes APPROVED.
