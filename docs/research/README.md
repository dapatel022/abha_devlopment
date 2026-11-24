# Research index

Everything researched before any design or code. Read in this order.

| # | File | What it answers |
|---|------|-----------------|
| 1 | `01-how-other-countries-and-india-work.md` | How the USA, England, Germany, Canada and the EU do it; where India stands; the rules that shape the design |
| 2 | `02-neutral-platform-shape.md` | Why the platform should be the on-ramp to ABDM; approaches A, B and C |
| 3 | `03-order-network-abdm-uhi-and-incentive.md` | How B and C fit together as "one core + two connectors"; what the government incentive really pays |
| 4 | `04-workflows-and-business-models.md` | Ten workflows, who pays for each, ways to earn, lines not to cross, rollout order |
| 5 | `05-existing-pharmacy-and-abha-services.md` | The two services already built inside the EHR that this business can start from |
| – | `appendix-raw-search-notes.md` | Unedited search output, for tracing any claim to its source |

## Where the thinking stands (2026-11-21)

**Direction agreed in conversation (not yet a signed-off design):**
- A neutral, independent order network. The owner's EHR and family health app are its first two customers and use the same public API as any outsider.
- One core (members, orders, status, results) plus two connectors: ABDM records (results into the patient's ABHA record, with consent) and UHI (the government's find-and-book network).
- The core must work with neither connector switched on.
- Three ways for a lab, pharmacy or imaging centre to join: an emailed/WhatsApp link to a web page, a dashboard, or an API.
- Neutrality rules: the patient chooses, no paid ranking, no payments to doctors.

**Confirmed by the owner on 2026-11-21:**
- First release = labs. Build a complete working ecosystem first (test labs, own EHR, own family app); no real labs lined up yet.

**Recommended but NOT yet confirmed by the owner:**
- Build approach A: copy the working pharmacy network and reshape it for India and for labs.
- First-release contents, with lab-to-lab referral moved to straight after.

For the full record of the conversation see `../CONVERSATION-SUMMARY-2026-11-21.md`.

**Not confirmed by research — check before relying on it:**
- Whether lab or pharmacy ordering is live on UHI (first phase looked limited to finding clinics and vaccination centres).
- Whether the incentive scheme (DHIS) continues after September 2026.
- How long ABDM certification takes (one vendor says 6–9 months).
- Real market prices for lab/pharmacy platform fees and aggregator commissions (none found).
- Whether a per-order fee from labs/pharmacies is acceptable under the medical council's commission rules — needs a healthcare lawyer.

## Key facts and dates

| Fact | Detail |
|---|---|
| UHI launch | 29 June 2026 |
| Incentive (DHIS), April–September 2026 | Software company: ₹5 per lab report/discharge summary, ₹2.5 per prescription/consultation; facility about double. Only above 100 linked records a month; one ABHA counts once a day, five times a month; ₹5 crore cap per company |
| Claims exchange (NHCX) | Live since June 2024; hospital adoption reportedly lags |
| Data protection rules (DPDP) | Notified 13 November 2025; phased 12–18 month compliance |
| Canada's PrescribeIT | Shut down 29 May 2026 after more than $250 million; under 5% of prescriptions used it |
| Online pharmacy rules | Draft un-notified since 2018; chemists' strike May 2026 |
| Ultrasound | Separate law (PCPNDT) with a mandatory form — cannot be treated like a lab order |
