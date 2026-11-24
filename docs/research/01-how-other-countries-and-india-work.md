# How the USA, Canada, Europe and India handle orders, prescriptions and results

> Research note, written 2026-11-19 (web research done the same week).
> **Question asked:** How do the USA, Canada and European systems work, and what should a bridge platform for India look like?
> Copied word for word from the research conversation. Items marked as unconfirmed there are still unconfirmed.

---

The idea is sound and the gap is real in India, but the hard part will be getting labs and pharmacies to join, not the software. Some of the India findings below come from vendor blogs and news coverage, so I've marked what I couldn't confirm.

## How other countries do it

| Place | Who runs the middle layer | How the patient's choice works |
|---|---|---|
| **USA** | A private network (Surescripts) carries prescriptions. Labs connect one by one to each doctor's software. A national record-sharing framework (TEFCA) sits on top. | The patient names a pharmacy and the doctor sends it there. |
| **England** | The government (NHS). | The patient nominates one pharmacy in advance. Without a nomination they get a token to take anywhere. |
| **Germany** | The government. The prescription is held centrally. | The patient gets a token (health card, app or printout) and redeems it at any pharmacy. |
| **Canada** | Provinces. Ontario keeps one province-wide store of lab orders and results (OLIS). | It varies by province. |
| **EU** | A 2025 law (the European Health Data Space) sets common rules across countries. | It starts with prescriptions and patient summaries; lab results and imaging come later. |

Three lessons stand out:
- **Canada's national e-prescribing service failed.** PrescribeIT shut down on 29 May 2026 after more than $250 million, because fewer than 5% of prescriptions went through it. A middle layer nobody has a strong reason to join dies.
- **Labs are the hard part everywhere.** In the US every lab reads the "standard" message format differently, so each connection needs custom work.
- **The patient chooses, not the doctor.** Every working system is built around this.

## Where India stands

- **The government is already building part of this.** ABDM provides the patient ID (ABHA), registries of verified doctors and facilities, and consent-based record sharing.
- **Its service network launched on 29 June 2026** (the Unified Health Interface), but the first phase is narrow: finding clinics and vaccination centres. I found no official confirmation that lab or pharmacy ordering is live on it.
- **What's missing is the order workflow:** order goes out, the lab or pharmacy fulfils it, status comes back, and the result returns to the doctor who ordered it. That is your opening.

## Rules that shape the design

- **Doctors can't take commissions** from labs or pharmacies for referrals under the medical council's rules. So you can't pay doctors per order, and patient choice has to be the default.
- **Sending a prescription to a pharmacy needs the patient's explicit consent**, and the doctor must record it. This comes from the 2020 telemedicine guidelines.
- **Online pharmacy rules are still unsettled.** The draft has sat un-notified since 2018, and chemists went on a nationwide strike in May 2026 over online sales. Routing prescriptions to licensed local pharmacies is a much safer position than selling medicines yourself.
- **Ultrasound has its own law** (PCPNDT) with a mandatory form and paper trail, so imaging can't be treated like a lab order.
- **Data protection rules were notified on 13 November 2025**, with a phased 12–18 month compliance window.
- **Connecting to ABDM is a certification process:** sandbox milestones, functional testing and a security audit. One vendor estimates 6–9 months; I couldn't confirm that officially.

## What I think

1. **Build on ABDM rather than beside it.** Use ABHA as the patient ID, the government registries to verify labs and pharmacies, and push results into the patient's health record through ABDM. That also covers your "patient uploads to ABHA" wish.
2. **Support both ways of choosing.** Either the patient picks a lab or pharmacy up front, or the order is held centrally and any enrolled one can pull it when the patient shows a code or phone OTP.
3. **Start with lab orders in one city.** Getting results back to the doctor is the biggest value, and labs carry less legal risk than pharmacy or imaging.
4. **Make joining nearly free for labs and pharmacies.** An emailed or WhatsApp link that opens a simple web page, with no software to install. Your pharmacy dispatch portal already works this way.
5. **Decide who pays early.** A subscription or per-order fee from labs and pharmacies looks safer than anything resembling a referral fee, but get a healthcare lawyer to confirm.

You already have a head start: the pharmacy network, the dispatch portal, the labs service and the ABHA identity service. What's missing is the same network for labs and imaging, the patient-choice step, result return, the ABDM connection, and Indian licence fields.

## One question that changes what gets built

Is this an add-on for clinics using your own EHR, or a neutral network that any clinic software can plug into? I'd start with your own EHR to prove it in one city, but design the connection points so others can join later. Which did you have in mind?

I can also write this up as a shareable page if you want to show it to partners.

Sources:
- [UHI launch, PIB](https://www.pib.gov.in/PressReleasePage.aspx?PRID=2278987&reg=48&lang=1)
- [UHI launch coverage](https://www.digitalhealthnews.com/jp-nadda-launches-unified-health-interface-for-seamless-healthcare-access)
- [ABDM milestones guide](https://nirmitee.io/blog/abdm-integration-milestones-m1-m2-m3-m4-multi-software-guide)
- [ABDM certification guide](https://nirmitee.io/blog/abdm-certification-process-sandbox-to-production-guide/)
- [Online pharmacy laws in India](https://en.wikipedia.org/wiki/Online_pharmacy_laws_in_India)
- [Chemists' strike, The Week](https://www.theweek.in/news/health/2026/05/19/why-pharmacies-across-india-will-remain-closed-on-may-20.html)
- [AIOCD on e-pharmacy notifications](https://www.pharmabiz.com/NewsDetails.aspx?aid=184237&sid=1)
- [Telemedicine guidelines FAQ](https://psalegal.com/telemedicine-guidelines-2020-faq/)
- [Telemedicine guidelines, Khaitan](https://khaitanco.com/thought-leaderships/Telemedicine-Practice-Guidelines)
- [NMC referral commission ban](https://thesouthfirst.com/health/nmc-bars-patient-referral-commissions-restricts-discounts-and-paid-rankings/)
- [NMC crackdown on referral fees](https://medicaldialogues.in/news/health/doctors/nmc-orders-crackdown-on-referral-fee-commissions-and-online-procurement-of-patients-94297)
- [DPDP Rules, Hogan Lovells](https://ca.hoganlovells.com/en/publications/indias-digital-personal-data-protection-act-2023-brought-into-force-)
- [DPDP in healthcare, KPMG](https://kpmg.com/in/en/insights/2025/12/the-privacy-prescription-impact-of-dpdp-act-and-rules-in-healthcare-and-life-sciences-sector.html)
- [Delhi PCPNDT portal](https://medicaldialogues.in/news/health/delhi-govt-launches-digital-portal-to-keep-check-on-illegal-sex-determination-145326)
- [PrescribeIT shutdown, Globe and Mail](https://www.theglobeandmail.com/business/economy/article-federal-axe-the-fax-e-prescribing-service-built-with-telus-health-to/)
- [PrescribeIT shutdown, Canadian Healthcare Technology](https://www.canhealth.com/2026/02/18/infoway-pulls-the-plug-on-prescribeit/)
- [Ontario OLIS](https://www.ontariohealth.ca/digital/innovations/olis)
- [TEFCA history, HealthIT.gov](https://healthit.gov/resources/data-liquidity-affordability-and-access-the-history-growth-of-tefca/)
- [Surescripts QHIN designation](https://www.techtarget.com/searchhealthit/news/366622735/Surescripts-HIE-network-receives-TEFCA-QHIN-designation)
- [Quest lab integration](https://nirmitee.io/blog/quest-diagnostics-integration/)
- [Germany E-Rezept, how it works](https://www.das-e-rezept-fuer-deutschland.de/en/how-it-works)
- [Redeeming an E-Rezept, TK](https://www.tk.de/en/support-faq/faq-easy-access-to-health-care/how-do-i-redeem-an-e-rezept-eprescription-2210484)
- [NHS EPS, NHS England](https://england.nhs.uk/long-read/electronic-prescription-service-eps)
- [NHS EPS, BMA](https://www.bma.org.uk/advice-and-support/gp-practices/prescribing/nhs-electronic-prescription-service)
- [EHDS regulation, European Commission](https://health.ec.europa.eu/ehealth-digital-health-and-care/european-health-data-space-regulation-ehds_en)
- [EHDS implementation status](https://www.ictrecht.nl/en/blog/de-implementatie-van-de-ehds-waar-staan-we-begin-2026)
