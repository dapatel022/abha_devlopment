"""The government incentive (DHIS) report (plan 07, P7-23; design §9.4). Computed on demand; it stores nothing.

★ SOURCE (CLAUDE.md rule 15 — read, not guessed; review round 1, K-5): NHA, "Corrigendum 7 to Digital Health
  Incentive Scheme (DHIS)", S-12021/070/2022-ABDM(Coord), 9 April 2026 — read in the copy the Rajasthan health
  department circulated (letter 40 of 05.05.2026, https://rajswasthya.rajasthan.gov.in/admin/upload/letter/2026/05/
  40%20Dt.05.05.2026%20NHM%20CSR%20NDHM%20(ABDM)-01779-PART-14.pdf — a STATE copy of the NHA notice; abdm.gov.in/DHIS
  renders by script). It supersedes Corrigendum 6 (20 Nov 2025, Nov 2025 – Mar 2026, ₹20 / ₹5) and says: effective
  April – September 2026; Category 1 (diagnostic report / discharge summary — every lab report) ₹10 to the health
  facility and ₹5 to the digital solution company (DSC, this network) per eligible KYC-verified transaction ABOVE 100 a
  month, the first 100 deducted (illustration 2: 500 reports → (500 − 100) × ₹10 to the lab); "maximum 1 transaction per
  day and 5 per month per ABHA ... for a particular Health Facility or Digital Solution Company"; the DSC needs 10
  facilities linking records in the month, a valid WASA security audit report and full ABDM v3 compliance (M1–M3) from
  July 2026 — without them neither the DSC nor its facilities are paid (``NETWORK_CONDITIONS``: listed on the report,
  never checked by code). Both known windows have ENDED (2026-11-28): every later month shows SCHEME_PERIOD_ENDED with
  counts and no amounts until a new notice is configured. Every number is a setting (DHIS_*).
★ THE NETWORK'S AMOUNT (review round 1, K-5 / spec M-5 / data M-3): the per-ABHA limits apply ACROSS the network's labs
  (one ABHA counted once a day and 5 times a month for the network, earliest first); each counted publication belongs
  to the lab that made it, and each eligible lab's first 100 are deducted from what the network counted for it.
★ Review round 2 (spec M-6): Corrigendum 7 ¶6(xiv)(a) — transactions of April–June 2026 are paid at the Category 2 rate
  (₹5 to the lab, ₹2.50 to the network) while the network is not ABDM v3 compliant; ¶5 — claims reach back at most
  DHIS_CLAIM_WINDOW_MONTHS months: an older month is marked ``past_claim_window`` (relative to the current India month
  by the database clock).
★ Review round 3 (spec M-3): v3 compliance is a MONTH, not a yes/no (DHIS_NETWORK_V3_COMPLIANT_FROM, the first month at
  Category 1 — the month after compliance was completed, as the notice's illustration 8 says). Before it: Category 2 up
  to DHIS_CATEGORY2_UNTIL, and from July 2026 NOTHING (the table's "July 2026 onwards | Not compliant | No incentives to
  DSC and Facility") — shown as ₹0 with the note NETWORK_NOT_V3_COMPLIANT (``rate_category`` NONE).
★ NOT KNOWABLE HERE: whether an ABHA is KYC-verified (only KYC-linked records qualify since Corrigendum 6) — plan 06.
  Until then the report counts every publication; NHA's own count decides what is paid.
★ ABHA DIGESTS NEVER LEAVE THIS FUNCTION: they are read to apply the per-ABHA limits and dropped; the output is counts per
  lab (with its HFR id) and for the network.
★ Publications are the ``REPORT_PUBLISHED_TO_ABHA`` ledger rows (plan 06 writes them once per report chain), placed in
  the India month and India day of ``occurred_at``.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.models import UsageEvent, UsageType
from app.billing.money import india_date, india_month, month_start_utc, next_month
from app.config import get_settings
from app.members.models import Member
from app.orders.models import Order

#: Corrigendum 7: what the network itself must hold to be paid anything (owner-side facts, never checked by code).
NETWORK_CONDITIONS = ("WASA_SECURITY_AUDIT", "ABDM_V3_COMPLIANCE")


@dataclass
class DhisLabLine:
    lab_id: uuid.UUID
    hfr_id: str | None
    published: int
    counted: int
    eligible: bool
    amount_paise: int | None


@dataclass
class DhisReport:
    month: date
    scheme_active: bool
    note: str | None
    labs: list[DhisLabLine] = field(default_factory=list)
    network_counted: int = 0
    network_facilities: int = 0
    network_eligible: bool = False
    network_amount_paise: int | None = None
    network_conditions: list[str] = field(default_factory=lambda: list(NETWORK_CONDITIONS))
    rate_category: str = "CATEGORY_1"
    past_claim_window: bool = False


def _capped_by(events: list[tuple[object, date, object]]) -> dict[object, int]:
    """Of ``events`` (ABHA key, India day, owner), earliest first, how many per owner pass the per-ABHA day and month
    limits (the limits count across ALL owners)."""
    settings = get_settings()
    per_day: dict[tuple[object, date], int] = defaultdict(int)
    per_month: dict[object, int] = defaultdict(int)
    counted: dict[object, int] = defaultdict(int)
    for abha, day, owner in events:
        if per_day[(abha, day)] >= settings.DHIS_MAX_PER_ABHA_PER_DAY \
                or per_month[abha] >= settings.DHIS_MAX_PER_ABHA_PER_MONTH:
            continue
        per_day[(abha, day)] += 1
        per_month[abha] += 1
        counted[owner] += 1
    return counted


def _capped(events: list[tuple[object, date]]) -> int:
    """How many of ``events`` (ABHA key, India day), earliest first, pass the per-ABHA day and month limits."""
    return sum(_capped_by([(abha, day, None) for abha, day in events]).values())


def _scheme_note(month: date) -> str | None:
    settings = get_settings()
    if month > settings.DHIS_SCHEME_UNTIL:
        return "SCHEME_PERIOD_ENDED"
    if next_month(month) <= settings.DHIS_SCHEME_FROM:
        return "SCHEME_NOT_STARTED"
    return None


#: Review round 3 (spec M-3): a month after DHIS_CATEGORY2_UNTIL before the network was v3 compliant pays nothing.
NOT_COMPLIANT = "NETWORK_NOT_V3_COMPLIANT"


def rates(month: date) -> tuple[str, int, int]:
    """(category, lab rate, network rate) for ``month`` (review round 3, spec M-3; Corrigendum 7's table): from the
    month DHIS_NETWORK_V3_COMPLIANT_FROM on, Category 1; before it, Category 2 up to DHIS_CATEGORY2_UNTIL and nothing
    after it (category NONE)."""
    from app.billing.money import parse_month
    settings = get_settings()
    compliant_from = settings.DHIS_NETWORK_V3_COMPLIANT_FROM
    if compliant_from is not None and month >= parse_month(compliant_from):
        return "CATEGORY_1", settings.DHIS_LAB_RATE_PAISE, settings.DHIS_NETWORK_RATE_PAISE
    if month <= settings.DHIS_CATEGORY2_UNTIL:
        return "CATEGORY_2", settings.DHIS_CATEGORY2_LAB_RATE_PAISE, settings.DHIS_CATEGORY2_NETWORK_RATE_PAISE
    return "NONE", 0, 0


async def dhis_report(db: AsyncSession, month: date) -> DhisReport:
    from app.billing.plans import current_month
    settings = get_settings()
    month = month.replace(day=1)
    note = _scheme_note(month)
    active = note is None
    category, lab_rate, network_rate = rates(month)
    if active and category == "NONE":
        note = NOT_COMPLIANT                  # amounts are ₹0 with this reason (still within the scheme period)
    now = await current_month(db)
    past_window = (now.year - month.year) * 12 + now.month - month.month > settings.DHIS_CLAIM_WINDOW_MONTHS
    rows = (await db.execute(
        select(UsageEvent.lab_member_id, UsageEvent.occurred_at, Order.abha_digest)
        .join(Order, Order.id == UsageEvent.order_id)
        .where(UsageEvent.usage_type == UsageType.REPORT_PUBLISHED_TO_ABHA,
               UsageEvent.occurred_at >= month_start_utc(month),
               UsageEvent.occurred_at < month_start_utc(next_month(month)))
        .order_by(UsageEvent.occurred_at, UsageEvent.seq))).all()
    published: dict[uuid.UUID, int] = defaultdict(int)
    per_lab: dict[uuid.UUID, list[tuple[object, date]]] = defaultdict(list)
    network: list[tuple[object, date, uuid.UUID]] = []
    aliases: dict[str, int] = {}             # digest → a small number used only inside this function
    for lab_id, occurred_at, digest in rows:
        if india_month(occurred_at) != month:
            continue
        published[lab_id] += 1
        if digest is None:
            continue
        key = aliases.setdefault(digest, len(aliases))
        per_lab[lab_id].append((key, india_date(occurred_at)))
        network.append((key, india_date(occurred_at), lab_id))
    del aliases, rows
    hfr = dict((await db.execute(select(Member.id, Member.hfr_id).where(Member.id.in_(list(published))))).all()) \
        if published else {}
    minimum = settings.DHIS_MIN_RECORDS_PER_MONTH
    lines = []
    for lab_id in sorted(published, key=str):
        counted = _capped(per_lab.get(lab_id, []))
        eligible = counted > minimum
        amount = ((counted - minimum) * lab_rate if eligible else 0) if active else None
        lines.append(DhisLabLine(lab_id, hfr.get(lab_id), published[lab_id], counted, eligible, amount))
    facilities = sum(1 for line in lines if line.counted > 0)
    network_eligible = facilities >= settings.DHIS_NETWORK_MIN_FACILITIES and any(line.eligible for line in lines)
    for_network = _capped_by(network)               # each ABHA once a day / 5 a month ACROSS the network's labs
    network_amount = None
    if active:
        network_amount = sum(max(for_network.get(line.lab_id, 0) - minimum, 0) * network_rate
                             for line in lines if line.eligible) if network_eligible else 0
    return DhisReport(month, active, note, lines, sum(for_network.values()), facilities, network_eligible,
                      network_amount, rate_category=category, past_claim_window=past_window)
