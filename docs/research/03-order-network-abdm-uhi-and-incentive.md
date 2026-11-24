# Doing B and C together, and the government incentive

> Research note, written 2026-11-19 (web research done the same week).
> **Question asked:** How can we do B and C together? Does the government really pay an incentive? What about a platform bridging all three?
> Copied word for word from the research conversation. Items marked as unconfirmed there are still unconfirmed.

---

Yes, the incentive is real, and B and C fit together because they cover different steps of the same journey.

## Is the government really paying?

Yes. The scheme has run since January 2023 and has been renewed repeatedly.
- **Who qualifies:** a 2023 government release names hospitals, labs, pharmacies and health tech companies.
- **Latest rates I could confirm (April–September 2026):** a software company earns ₹5 per lab report or discharge summary linked to a patient's ABHA, and ₹2.5 per prescription or consultation. The lab or clinic itself earns about double.
- **Limits:**
  - Payment starts only above 100 linked records a month.
  - A single ABHA counts at most once a day and five times a month.
  - Total payout per company is capped at ₹5 crore, per the official November 2025 notice.
- **After September 2026:** I found no extension notice, so check abdm.gov.in/DHIS directly.

The scheme is renewed about six months at a time and the rates have come down (older versions paid around ₹15–20 per record to labs and hospitals), so treat it as a bonus, not the business. At 10,000 lab reports a month it's roughly ₹50,000 for you. Its real value is as a selling point to labs: join us and the government pays you per report.

## How B and C work together

They aren't alternatives. Each handles a different step:

| Step | Who handles it |
|---|---|
| Find and book a lab, pharmacy or imaging centre | The government's service network (UHI) |
| Carry the doctor's order, track status, return the result to the doctor | Your network |
| Put the result in the patient's ABHA record, with consent | ABDM records, with your network doing this on each member's behalf (option B) |

So you build one core and two connectors:

```
          Your EHR · other clinic software · Family app
                          |
                 YOUR ORDER NETWORK (core)
                 members · orders · results
                  /                     \
     ABDM records connector        UHI connector
     (results → patient's ABHA)    (members bookable from any
                                    UHI app in India; family app
                                    can find providers outside
                                    your network)
```

- **On UHI you'd play both sides.** Your network represents its labs and pharmacies as the provider-side app, and your family app is the user-side app. That gives members a second reason to join: they become bookable nationwide.
- **Match UHI's steps from day one.** UHI moves through search, select, confirm, status and cancel. If your order states follow the same steps, the connector becomes a translation, not a rebuild.
- **The core must work without either connector.** If a government system is down or a policy changes, orders still flow.

## What I think of bridging all three

I'm reading "all 3" as your network, ABDM records and UHI together; tell me if you meant something else. I think it's the strongest position available: you become the piece that turns the government's building blocks into a working service for small providers.

Three cautions:
- **UHI may make basic booking free.** The official launch release lists finding and booking nearby diagnostic tests as a UHI service. Your lasting value is the doctor's order workflow, results back to the ordering doctor, and easy onboarding for small providers.
- **UHI is still early.** It launched on 29 June 2026 with four citizen services, so build that connector last.
- **It's three certifications, not one.** That means months of waiting, so the core has to earn its keep on its own first.

This is really five projects: the core network, the ABDM connector, the UHI connector, moving your EHR's pharmacy-sending onto the network, and the family app. I'd build them in that order.

For the core's first version, do you want to start with labs (new, and the biggest value) or move your working pharmacy network over first (faster, since it's already built)? I'd start with labs but build the core so pharmacy slots in second.

Sources:
- [NHA extends incentive scheme to labs, pharmacies and health tech, PIB 2023](https://www.pib.gov.in/PressReleaseIframePage.aspx?PRID=1945911&reg=3&lang=2)
- [Incentive scheme Corrigendum 6, NHA](https://abdm.gov.in/strapicms/uploads/20_Nov_2025_vf_DHIS_Corrigendum_6_dba5b58a53.pdf)
- [ABDM integration guide with incentive rates](https://verticomply.com/blog/abdm-m1-m2-m3-integration-guide)
- [UHI launch, PIB](https://www.pib.gov.in/PressReleasePage.aspx?PRID=2278987&reg=48&lang=1)
- [UHI protocol repository, NHA](https://github.com/NHA-ABDM/UHI)
- [UHI official site and sandbox](https://uhi.abdm.gov.in/)
- [UHI consultation paper summary](https://www.medianama.com/2022/12/223-nhai-consultation-paper-uhi-healthcare-summary-3/)
- [UHI reference implementation](https://github.com/Sekaran-ind/clinux-uhi-gateway)
