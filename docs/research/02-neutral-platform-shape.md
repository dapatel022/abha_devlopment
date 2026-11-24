# Shape of a neutral platform: the on-ramp to ABDM (approaches A, B, C)

> Research note, written 2026-11-19 (web research done the same week).
> **Question asked:** This is a new, neutral, independent business, tested with my own EHR and my family health app. How do we make it one solid platform on top of ABHA and ABDM?
> Copied word for word from the research conversation. Items marked as unconfirmed there are still unconfirmed.

---

A neutral, independent service with your EHR and family app as its first two customers is the right shape. Here is the different angle, then three ways to build it.

## The different angle: be the on-ramp to ABDM, not another network beside it

Canada's failure shows the real question is why a small lab or pharmacy would bother joining. ABDM gives you an answer. It has an official role for companies that provide ABDM-compliant software to facilities, store records for them and register them in the government facility registry (a "Health Repository Provider"). Most small labs and pharmacies in India can't do ABDM integration themselves.

So the pitch to a lab becomes: join once, receive orders from every connected doctor and family app, and become ABDM-ready without building anything.

Your family app has an official role too: a personal health record app, which stores what the family uploads and fetches records from elsewhere with consent.

```
 Your EHR    Other clinic software    Family app
      \              |                   /
       ---- one public API (same door for all) ----
      |  ORDER NETWORK                              |
      |  verified members · patient choice ·        |
      |  order → accepted → done → result back      |
       ---------------------------------------------
        /            |             \            \
     Labs       Pharmacies      Imaging      ABDM (ABHA ID,
   (web link, dashboard or API)              registries, consent,
                                             patient's records)
```

## Three ways to build it

| | What it is | Trade-off |
|---|---|---|
| **A. Order network only** | Carries orders, status and results. Each member handles ABDM on their own. | Fastest to build. But small labs have no ABDM connection, so results never reach the patient's ABHA, and the reason to join is weak. |
| **B. Order network + ABDM on-ramp** | Same network, and it also does the ABDM work for members: registers them, links each result to the patient's ABHA, and shares it when the patient consents. | You go through ABDM certification once, for everyone. More work up front, but it gives members a reason to join and makes "upload to ABHA" automatic. |
| **C. Build on the government's service network (UHI)** | Orders travel over UHI itself. | Most aligned in the long run. But its first phase only covers finding clinics and vaccination centres, so you'd be waiting on the government's timeline. |

I'd pick **B**, designed so it can plug into UHI later. Build the order network first, because it works without ABDM and you can test it with your EHR and family app. Start the ABDM sandbox work in parallel, since certification takes months.

## What makes it solid

- **One door for everyone.** Your own EHR and app use the same public API as outsiders, or it isn't really neutral.
- **Speak ABDM's data format inside the network** (FHIR), so a result flows to ABHA without translation.
- **Verify every member** against the government registries plus their licence. Your pharmacy network's three checks (identity, channel, link) are the right template.
- **Three ways to join:** an emailed or WhatsApp link, a simple dashboard, or a full API for bigger labs.
- **Neutrality rules written down:** the patient chooses, there's no paid ranking and no doctor commissions.

One thing in your current code has to change: the send-to-pharmacy logic and pharmacist portal live inside your EHR's medication service today. For a neutral network, that moves into the network so any clinic software can use it.

Two cautions:
- **Incentive scheme:** the government pays software companies ₹2.5–5 per linked record, confirmed only through September 2026. I couldn't confirm an extension or whether pharmacies qualify, so don't build the business case on it.
- **UHI role names:** I couldn't confirm the official role names on the UHI side.

Does B match what you had in mind, or do you want to start lighter with A?

Sources:
- [ABDM roles and the PHR framework](https://kiranma72.github.io/abdm-docs/1-basics/the_phr_framework/index.html)
- [Becoming ABDM compliant](https://kiranma72.github.io/abdm-docs/1-basics/making_your_app_abdm_compliant)
- [How to build an HRP service, Bahmni](https://bahmni.atlassian.net/wiki/x/A4Dztg)
- [ABDM consent manager document](https://abdm.gov.in:8081/uploads/ABDM_HIE_CM_ea5d4c0559.pdf)
- [Digital Health Incentive Scheme guidelines](https://abdm.gov.in/static/media/OperationalGuidelinesDHIS.a35651cdf843e0b399c2.pdf)
- [Incentive scheme payouts, 2026](https://www.claimslens.com/blog/dhis-digital-health-incentive-scheme-hospitals)
