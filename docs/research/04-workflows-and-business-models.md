# Workflows the platform can solve and ways to earn

> Research note, written 2026-11-19 (web research done the same week).
> **Question asked:** What are the multiple workflows we can solve, and how do we make a business on top?
> Copied word for word from the research conversation. Items marked as unconfirmed there are still unconfirmed.

---

Yes, one network can carry many workflows once members are connected, and each workflow has a natural payer. I couldn't find published fee levels for Indian lab or pharmacy platforms, so actual prices will need testing in the market.

## Workflows the platform can solve

| # | Workflow | What happens | Who would pay |
|---|---|---|---|
| 1 | **Doctor-ordered lab test** | Doctor orders, patient picks a lab or home collection, result returns to doctor, patient and ABHA. Urgent abnormal results alert the doctor. | The lab, per order or by subscription |
| 2 | **Family-ordered tests** | A family books a health check from your app with no doctor needed. | The lab, plus an app subscription |
| 3 | **Prescription to pharmacy** | Doctor signs, patient picks a pharmacy, pharmacist confirms or asks about a substitute, then pickup or delivery. | The pharmacy |
| 4 | **Refills and repeat tests** | Reminders for long-term conditions, for example a diabetes test every three months. | The family app subscription |
| 5 | **Imaging** | Order, slot booking, report and image link back to the doctor. | The imaging centre |
| 6 | **Lab-to-lab referral** | A small lab sends specialised tests to a bigger lab and gets results back. Today this often runs on paper and WhatsApp. | The small lab or the reference lab |
| 7 | **Referral to a specialist or hospital** | The doctor refers the patient, with records attached by the patient's consent. | The hospital, by subscription |
| 8 | **Home sample collection** | You dispatch a collection partner. Pay-per-use collection networks already exist in 10+ cities. | A margin on the collection fee |
| 9 | **Employer and group health checks** | Bulk orders for a company or school, with results to each person. | The employer, by contract |
| 10 | **Insurance paperwork** | The order and result become ready-made evidence for cashless approval and claims on the government's claims exchange (NHCX). | The hospital or insurer |

Workflows 1 to 6 all use the same core (members, orders, results). That makes workflow 6 a cheap addition with a clear paying customer. Workflow 10 is for later: the claims exchange has been live since June 2024, but hospital adoption reportedly lags.

## Ways to earn

- **Member subscription.** A free tier (the web link), a paid dashboard, and a paid API tier for bigger labs.
- **Flat fee per completed order,** paid by the lab, pharmacy or imaging centre.
- **ABDM-readiness as a service.** An onboarding fee, plus the government incentive as a bonus.
- **Family app premium.** A family plan with records, reminders and booking.
- **Home collection margin and payment handling.**
- **Employer contracts** for group health checks.

Keep ordering free for doctors and clinic software, since that side brings the volume.

## Lines not to cross

- **No payment to doctors per order.** That is the commission the medical council bans.
- **No paid ranking** that steers patients toward a lab or pharmacy.
- **No selling patient data.**
- **Get a lawyer's view on the per-order fee.** A flat technology fee looks safer than a percentage, but that is my reading, not legal advice.
- **Don't sell medicines yourself.** Route to licensed pharmacies only, given how unsettled online pharmacy rules are.

## Suggested rollout

1. Labs: workflows 1, 2 and 6.
2. Pharmacy and refills: workflows 3 and 4.
3. Imaging, referrals and home collection: workflows 5, 7 and 8.
4. Employers and insurance: workflows 9 and 10.

If you agree the first release is workflows 1, 2 and 6 (labs first), I'll write that up as a design document for you to approve before any building starts. Is that the right first release?

Sources:
- [NHCX explained](https://caladriushealth.ai/what-is-nhcx/)
- [NHCX and PMJAY claims, 2026](https://nirmitee.io/blog/nhcx-pmjay-tms-ayushman-bharat-claims/)
- [NHCX hackathon, PIB](https://www.pib.gov.in/PressReleasePage.aspx?PRID=2236366&reg=1&lang=1)
- [On-demand home collection network for labs](https://www.digitalhealthnews.com/credent-launches-on-demand-home-sample-collection-network-for-diagnostic-labs-across-10-cities)
- [India home sample collection market](https://www.credenceresearch.com/report/india-diagnostic-home-sample-collection-market)
- [Growing a diagnostic lab in India](https://saas.goclixy.com/blog/grow-diagnostic-lab-business-india)
