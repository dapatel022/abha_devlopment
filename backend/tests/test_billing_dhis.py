"""Plan 07 Task 8: the government incentive (DHIS) report (P7-23; design §9.4), computed on demand, storing nothing.

Rules as of NHA Corrigendum 7 to DHIS (9 Apr 2026; see app/billing/dhis.py; review round 1, K-5): more than 100
eligible transactions in a month; the first 100 (the baseline) are deducted; at most 1 per ABHA per day and 5 per ABHA
per month per facility or DSC; ₹10 per diagnostic report to the facility (a lab) and ₹5 to the digital solution company
(this network); scheme months April – September 2026 (settings)."""

from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta, timezone

import pytest

from tests.billing_helpers import approved_lab, published_reports
from tests.catalogue_helpers import OP

MONTH = date(2026, 7, 1)          # inside the scheme window of Corrigendum 7, at the Category 1 rate (review round 2)


@pytest.fixture(autouse=True)
def _v3_compliant_from_july(monkeypatch):
    """Review round 3 (spec M-3): July 2026 pays the Category 1 rate only for a network v3 compliant from July — these
    tests are about the counting rules, so the network is compliant from MONTH (the not-compliant months: round 3)."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "DHIS_NETWORK_V3_COMPLIANT_FROM", "2026-07")


def _digest(tag: str) -> str:
    return hashlib.sha256(f"dhis-test-{tag}".encode()).hexdigest()


def _at(day: int, hour: int = 6, minute: int = 0, month: date = MONTH) -> datetime:
    return datetime(month.year, month.month, day, hour, minute, tzinfo=timezone.utc)


async def _report(month: date):
    from app.billing import dhis
    from app.db import SessionLocal
    async with SessionLocal() as s:
        return await dhis.dhis_report(s, month)


async def _two_labs(make_member_key, owner_conn, month: date = MONTH):
    p = await approved_lab(make_member_key, owner_conn, name="DHIS Lab P – TEST ONLY")
    q = await approved_lab(make_member_key, owner_conn, name="DHIS Lab Q – TEST ONLY")
    rows_p = [(_digest(f"p{i}"), _at(1 + i % 20, month=month)) for i in range(100)]
    rows_p += [(_digest("x"), _at(10, 3, minute=m, month=month)) for m in (1, 2, 3)]         # 3 the same India day
    rows_p += [(_digest("y"), _at(1 + d, month=month)) for d in range(7)]                     # 7 on 7 days
    rows_q = [(_digest(f"q{i}"), _at(2 + i % 20, month=month)) for i in range(99)]
    await published_reports(owner_conn, p.member_id, rows_p, hfr_id="IN2910000001")
    await published_reports(owner_conn, q.member_id, rows_q)
    return p, q


async def test_dhis_counts_and_limits(make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    p, q = await _two_labs(make_member_key, owner_conn)
    report = await _report(MONTH)
    assert report.scheme_active and report.note is None
    lines = {line.lab_id: line for line in report.labs}
    lp, lq = lines[p.member_id], lines[q.member_id]
    assert (lp.hfr_id, lp.published, lp.counted, lp.eligible, lp.amount_paise) == ("IN2910000001", 110, 106, True,
                                                                                   (106 - 100) * 1_000)
    assert (lq.published, lq.counted, lq.eligible, lq.amount_paise) == (99, 99, False, 0)
    # The network (a DSC) needs 10 facilities linking records in the month; here 2 → nothing payable.
    assert (report.network_counted, report.network_facilities, report.network_eligible,
            report.network_amount_paise) == (205, 2, False, 0)
    monkeypatch.setattr(get_settings(), "DHIS_NETWORK_MIN_FACILITIES", 2)
    report = await _report(MONTH)
    # Paid per eligible facility, each with its own 100-transaction baseline deducted (Corrigendum 7, illustration 2).
    assert (report.network_eligible, report.network_amount_paise) == (True, (106 - 100) * 500)


async def test_exactly_the_threshold_is_not_eligible(make_member_key, owner_conn):
    lab = await approved_lab(make_member_key, owner_conn)
    await published_reports(owner_conn, lab.member_id, [(_digest(f"t{i}"), _at(3)) for i in range(100)])
    line = (await _report(MONTH)).labs[0]
    assert (line.counted, line.eligible, line.amount_paise) == (100, False, 0)     # "more than 100"


async def test_dhis_day_is_the_india_day(make_member_key, owner_conn):
    lab = await approved_lab(make_member_key, owner_conn)
    other = await approved_lab(make_member_key, owner_conn, name="Other DHIS Lab – TEST ONLY")
    base = datetime(MONTH.year, MONTH.month, 10, tzinfo=timezone.utc)
    await published_reports(owner_conn, lab.member_id, [(_digest("d1"), base + timedelta(hours=18, minutes=29)),
                                                        (_digest("d1"), base + timedelta(hours=18, minutes=31))])
    await published_reports(owner_conn, other.member_id, [(_digest("d2"), base + timedelta(hours=18, minutes=31)),
                                                          (_digest("d2"), base + timedelta(days=1, hours=5))])
    lines = {line.lab_id: line for line in (await _report(MONTH)).labs}
    assert lines[lab.member_id].counted == 2          # 23:59 and 00:01 India time: two India days
    assert lines[other.member_id].counted == 1        # both on the 11th in India


async def test_the_network_counts_one_abha_once_a_day_across_labs(make_member_key, owner_conn):
    a = await approved_lab(make_member_key, owner_conn, name="Lab A DHIS – TEST ONLY")
    b = await approved_lab(make_member_key, owner_conn, name="Lab B DHIS – TEST ONLY")
    await published_reports(owner_conn, a.member_id, [(_digest("z"), _at(5, 4))])
    await published_reports(owner_conn, b.member_id, [(_digest("z"), _at(5, 7))])
    report = await _report(MONTH)
    assert sorted(line.counted for line in report.labs) == [1, 1] and report.network_counted == 1


async def test_dhis_outside_the_scheme_window(make_member_key, owner_conn):
    month = date(2026, 11, 1)
    await _two_labs(make_member_key, owner_conn, month=month)
    report = await _report(month)
    assert (report.scheme_active, report.note, report.network_amount_paise) == (False, "SCHEME_PERIOD_ENDED", None)
    assert all(line.amount_paise is None for line in report.labs)
    assert sorted(line.counted for line in report.labs) == [99, 106] and report.network_counted == 205
    before = await _report(date(2026, 3, 1))
    assert (before.scheme_active, before.note, before.labs) == (False, "SCHEME_NOT_STARTED", [])


async def test_dhis_output_has_no_digest(client, operator_key, make_member_key, owner_conn):
    from tests.test_rotation import _cli
    await _two_labs(make_member_key, owner_conn)
    r = await client.get("/api/v1/admin/billing/dhis", params={"month": f"{MONTH:%Y-%m}"}, headers=OP(operator_key))
    assert r.status_code == 200
    body = r.json()
    assert body["scheme_active"] is True and len(body["labs"]) == 2
    out = _cli("dhis-report", "--month", f"{MONTH:%Y-%m}")
    assert out.returncode == 0, out.stderr
    assert "network_counted\t205" in out.stdout
    for tag in ("x", "y", "p0", "q0", "p99"):
        assert _digest(tag) not in r.text and _digest(tag) not in out.stdout
        assert _digest(tag)[:12] not in r.text and _digest(tag)[:12] not in out.stdout
    assert (await client.get("/api/v1/admin/billing/dhis", params={"month": "2026-2"},
                             headers=OP(operator_key))).status_code == 422


@pytest.mark.parametrize("member_kind", ["LAB"])
async def test_dhis_route_is_operator_only(client, make_member_key, member_kind):
    member = await make_member_key(member_kind, "Lab – TEST ONLY")
    r = await client.get("/api/v1/admin/billing/dhis", params={"month": "2026-06"}, headers={"X-API-Key": member.raw})
    assert r.status_code == 403
