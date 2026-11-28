"""The government incentive (DHIS) report (plan 07, P7-23; design §9.4). Computed on demand; it stores nothing.

★ SOURCE (CLAUDE.md rule 15 — read, not guessed): NHA, "Corrigendum 6 to Digital Health Incentive Scheme (DHIS) for
  ABDM adoption", S-12021/070/2022-ABDM(Coord)-Part(2), 20 Nov 2025
  (https://abdm.gov.in/strapicms/uploads/20_Nov_2025_vf_DHIS_Corrigendum_6_dba5b58a53.pdf, read 2026-11-28; no later
  notice was found). It says: the threshold is 100 transactions a month and only facilities with MORE than 100 qualify
  (table row 1: "less than or equal to 100 transactions: N/A"); incentives are paid "for every additional transaction
  above the threshold" — illustration 1 deducts the 100 baseline transactions; ₹20 per KYC-linked record to the health
  facility and ₹5 to the digital solution company (DSC), the DSC only for facilities above 100 and only when 10
  facilities link records in the month; "Maximum 1 transaction per day and 5 transactions per month per ABHA ... for a
  particular Health Facility or Digital Solution Company"; payable November 2025 – March 2026. Every number is a setting
  (DHIS_*), so a later corrigendum is a configuration change.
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


def _capped(events: list[tuple[object, date]]) -> int:
    """How many of ``events`` (ABHA key, India day), earliest first, pass the per-ABHA day and month limits."""
    settings = get_settings()
    per_day: dict[tuple[object, date], int] = defaultdict(int)
    per_month: dict[object, int] = defaultdict(int)
    counted = 0
    for abha, day in events:
        if per_day[(abha, day)] >= settings.DHIS_MAX_PER_ABHA_PER_DAY \
                or per_month[abha] >= settings.DHIS_MAX_PER_ABHA_PER_MONTH:
            continue
        per_day[(abha, day)] += 1
        per_month[abha] += 1
        counted += 1
    return counted


def _scheme_note(month: date) -> str | None:
    settings = get_settings()
    if month > settings.DHIS_SCHEME_UNTIL:
        return "SCHEME_PERIOD_ENDED"
    if next_month(month) <= settings.DHIS_SCHEME_FROM:
        return "SCHEME_NOT_STARTED"
    return None


async def dhis_report(db: AsyncSession, month: date) -> DhisReport:
    settings = get_settings()
    month = month.replace(day=1)
    note = _scheme_note(month)
    active = note is None
    rows = (await db.execute(
        select(UsageEvent.lab_member_id, UsageEvent.occurred_at, Order.abha_digest)
        .join(Order, Order.id == UsageEvent.order_id)
        .where(UsageEvent.usage_type == UsageType.REPORT_PUBLISHED_TO_ABHA,
               UsageEvent.occurred_at >= month_start_utc(month),
               UsageEvent.occurred_at < month_start_utc(next_month(month)))
        .order_by(UsageEvent.occurred_at, UsageEvent.seq))).all()
    published: dict[uuid.UUID, int] = defaultdict(int)
    per_lab: dict[uuid.UUID, list[tuple[object, date]]] = defaultdict(list)
    network: list[tuple[object, date]] = []
    aliases: dict[str, int] = {}             # digest → a small number used only inside this function
    for lab_id, occurred_at, digest in rows:
        if india_month(occurred_at) != month:
            continue
        published[lab_id] += 1
        if digest is None:
            continue
        key = aliases.setdefault(digest, len(aliases))
        per_lab[lab_id].append((key, india_date(occurred_at)))
        network.append((key, india_date(occurred_at)))
    del aliases, rows
    hfr = dict((await db.execute(select(Member.id, Member.hfr_id).where(Member.id.in_(list(published))))).all()) \
        if published else {}
    minimum = settings.DHIS_MIN_RECORDS_PER_MONTH
    lines = []
    for lab_id in sorted(published, key=str):
        counted = _capped(per_lab.get(lab_id, []))
        eligible = counted > minimum
        amount = ((counted - minimum) * settings.DHIS_LAB_RATE_PAISE if eligible else 0) if active else None
        lines.append(DhisLabLine(lab_id, hfr.get(lab_id), published[lab_id], counted, eligible, amount))
    facilities = sum(1 for line in lines if line.counted > 0)
    network_eligible = facilities >= settings.DHIS_NETWORK_MIN_FACILITIES and any(line.eligible for line in lines)
    network_amount = None
    if active:
        network_amount = sum((line.counted - minimum) * settings.DHIS_NETWORK_RATE_PAISE
                             for line in lines if line.eligible) if network_eligible else 0
    return DhisReport(month, active, note, lines, _capped(network), facilities, network_eligible, network_amount)
