"""Plan 07 review round 3 (fix list `.superpowers/sdd/2026-11-28-plan-07-money/fix-r3.md`): N-1, N-3, N-4, N-6 and the
spec, security and data minors that the API shows — each test written before its fix (RED log: `round3-red.log`).
Tests vary what round 2 held equal (DONT-DO #87/#89): three invoices of DIFFERENT amounts and due dates with paise left
by round-rupee payments, several quarters, several methods, two labs. The database rules are in
`test_billing_round3_db.py`; the migrations in `test_zz_migrations_money.py`."""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from tests.billing_helpers import (
    approve_at,
    approved_lab,
    current_india_month,
    price_list,
    published_reports,
    set_network,
    stagger_statements,
)
from tests.catalogue_helpers import OP, H
from tests.orders_helpers import messages_to
from tests.test_billing_dues import LAB_PHONE, _fixed, _invoice, _pay
from tests.test_billing_round1 import _actor, _suspend
from tests.test_billing_statements import _assign


@pytest.fixture
def network(monkeypatch):
    return set_network(monkeypatch)


async def _remind(today: date) -> dict:
    from app.billing import dues
    from app.db import SessionLocal
    async with SessionLocal() as s:
        counts = await dues.send_due_reminders(s, today=today)
        await s.commit()
        return counts


async def _dues(lab_id, today: date):
    from app.billing import dues
    from app.db import SessionLocal
    async with SessionLocal() as s:
        return await dues.dues_for(s, lab_id, today=today)


async def _overdue_texts(phone: str) -> list[tuple[str, str]]:
    return [(t, b) for t, b in await messages_to(phone) if t in ("BILLING_OVERDUE", "BILLING_PAST_GRACE")]


async def _india_today(owner_conn) -> date:
    return (await owner_conn.execute(text("SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date"))).scalar_one()


def _fy(day: date, back: int = 0) -> str:
    start = (day.year if day.month >= 4 else day.year - 1) - back
    return f"{start}-{(start + 1) % 100:02d}"


def _quarter(day: date) -> int:
    return {4: 1, 5: 1, 6: 1, 7: 2, 8: 2, 9: 2, 10: 3, 11: 3, 12: 3}.get(day.month, 4)


async def _gst_cycle(make_member_key, owner_conn, network, monkeypatch, *, phone):
    """A normal monthly cycle for ONE lab with GST invoices of three DIFFERENT amounts (standard plans of ₹1,019.00,
    ₹509.50 and ₹2,038.00 before 18 % GST: totals with paise), staggered: on ``today`` (returned) the oldest is past
    its grace, the middle one overdue (16 days) and the newest not yet due (due in 14 days)."""
    from app.billing import statements
    from app.billing.money import month_start_utc, previous_month
    from app.db import SessionLocal
    from tests.test_plan04b_round2 import _set_contact_phone
    month = await current_india_month(owner_conn)
    months = [previous_month(previous_month(month)), previous_month(month), month]
    for m, standard in zip(months, (101_900, 50_950, 203_800), strict=True):
        await price_list(owner_conn, effective_from=m, standard=standard)
    lab = await approved_lab(make_member_key, owner_conn, name="Paise Lab – TEST ONLY")
    await approve_at(owner_conn, lab.member_id, month_start_utc(months[0]) + timedelta(days=1))
    await _assign(owner_conn, lab.member_id, "STANDARD", months[0])
    await _set_contact_phone(owner_conn, lab.member_id, phone)
    out = await statements.issue_through(SessionLocal, through=month, allow_open_month=True, lab_id=lab.member_id,
                                         caller_or_actor=_actor())
    ids = [r.statement_id for r in out]
    assert len(ids) == 3 and all(r.error is None for r in out), out
    today = (await owner_conn.execute(text("SELECT issued_on FROM statements WHERE id = :s"), {"s": ids[0]})
             ).scalar_one()
    terms = network.BILLING_PAYMENT_TERMS_DAYS
    await stagger_statements(owner_conn, {
        ids[0]: (today - timedelta(days=62), today - timedelta(days=62 - terms)),
        ids[1]: (today - timedelta(days=31), today - timedelta(days=31 - terms)),
        ids[2]: (today - timedelta(days=1), today - timedelta(days=1 - terms))})
    totals = [(await owner_conn.execute(text("SELECT total_paise FROM statements WHERE id = :s"), {"s": i})
               ).scalar_one() for i in ids]
    assert len({t % 100 for t in totals}) == 3 and all(t % 100 for t in totals)       # three different paise parts
    return lab, ids, totals, today


def _rupees(paise: int) -> str:
    from app.billing.money import format_inr
    return format_inr(paise)


# =========================================================================== N-1: the ₹1 floor is on the money chased


async def test_n1_round_rupee_payments_never_make_paise_overdue_nor_past_grace(client, operator_key, make_member_key,
                                                                                owner_conn, network, monkeypatch):
    from app.billing import dues
    phone = "+919812331101"
    monkeypatch.setattr(network, "BILLING_NON_PAYMENT_SUSPENSION_ALLOWED", True)
    lab, _ids, totals, today = await _gst_cycle(make_member_key, owner_conn, network, monkeypatch, phone=phone)
    # the lab pays the first two invoices in round rupees, each on time, as Indian businesses do
    await _pay(client, operator_key, lab.member_id, totals[0] // 100 * 100, "NEFT-N1-0001", today - timedelta(days=50))
    await _pay(client, operator_key, lab.member_id, totals[1] // 100 * 100, "NEFT-N1-0002", today - timedelta(days=20))
    paise = totals[0] % 100 + totals[1] % 100
    assert 0 < paise < 100
    owed = await _dues(lab.member_id, today)
    assert (owed.balance_paise, owed.stage.value) == (paise + totals[2], "DUE")      # the paise are not overdue money
    await _remind(today)
    assert await _overdue_texts(phone) == []
    later = today + timedelta(days=15)          # the paise are now "past grace"; the newest invoice is 1 day overdue
    owed = await _dues(lab.member_id, later)
    assert owed.stage.value == "OVERDUE"
    await _remind(later)
    [(template, body)] = await _overdue_texts(phone)
    assert template == "BILLING_OVERDUE" and _rupees(totals[2] + paise) in body
    assert f"₹0.{paise:02d}" not in body
    monkeypatch.setattr(dues, "_clock_today", _fixed(later))
    r = await _suspend(client, operator_key, lab.member_id, "NON_PAYMENT")
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "NOT_PAST_GRACE")


async def test_n1_a_real_rupee_overdue_is_still_chased(client, operator_key, make_member_key, owner_conn, network,
                                                       monkeypatch):
    phone = "+919812331102"
    lab, _ids, totals, today = await _gst_cycle(make_member_key, owner_conn, network, monkeypatch, phone=phone)
    await _pay(client, operator_key, lab.member_id, totals[0] + totals[1] - 100, "NEFT-N1-0101",
               today - timedelta(days=20))
    owed = await _dues(lab.member_id, today)
    assert owed.stage.value == "OVERDUE"                       # ₹1.00 on the middle invoice, 16 days past due
    await _remind(today)
    [(template, body)] = await _overdue_texts(phone)
    assert template == "BILLING_OVERDUE" and "₹1.00 is overdue" in body
    later = today + timedelta(days=15)
    assert (await _dues(lab.member_id, later)).stage.value == "PAST_GRACE"
    await _remind(later)
    texts = await _overdue_texts(phone)
    assert [t for t, _b in texts] == ["BILLING_OVERDUE", "BILLING_PAST_GRACE"]
    assert "₹1.00 is unpaid" in texts[1][1] and f"a further {_rupees(totals[2])} is overdue" in texts[1][1]


def _inv(month: int, due: date):
    return SimpleNamespace(id=f"i{month}", billing_month=date(2026, month, 1), due_on=due)


def test_n1_each_stage_needs_its_own_amount_and_the_further_line_needs_a_rupee():
    """The pure rule behind the stage, the texts and the gate: PAST_GRACE needs ≥ ₹1 past grace, OVERDUE ≥ ₹1 past its
    due date; the "a further ₹Y is overdue" part is named only when Y ≥ ₹1."""
    from app.billing import dues
    today = date(2026, 12, 20)
    old, mid, new = _inv(9, date(2026, 10, 16)), _inv(10, date(2026, 11, 16)), _inv(11, date(2026, 12, 16))
    cases = [
        ([(old, 63), (mid, 0), (new, 240_484)], "OVERDUE", 63, 240_547, 240_484),
        ([(old, 63), (mid, 0), (new, 99)], "OVERDUE", 63, 162, 99),          # ₹1.62 past due; ₹0.99 never named
        ([(old, 0), (mid, 100), (new, 0)], "PAST_GRACE", 100, 100, 0),
        ([(old, 5_000), (mid, 0), (new, 42)], "PAST_GRACE", 5_000, 5_042, 42),
        ([(old, 99), (mid, 0), (new, 0)], "DUE", 99, 99, 0),
    ]
    for aged, stage, past_grace, overdue, further in cases:
        found = dues.chase(aged, today)
        assert (found.stage.value, found.past_grace_paise, found.overdue_paise, found.further_paise) == \
            (stage, past_grace, overdue, further), aged
        assert found.further_named == (further >= 100)


async def test_n1_the_further_overdue_line_is_dropped_under_a_rupee():
    from app.messaging import templates
    with_line = templates.billing_past_grace("N", "₹50.00", "September 2026", 30, suspension_possible=False,
                                             also_overdue="₹2.00", contact=None)
    assert "a further ₹2.00 is overdue" in with_line
    without = templates.billing_past_grace("N", "₹50.00", "September 2026", 30, suspension_possible=False,
                                           also_overdue=None, contact=None)
    assert "further" not in without


# =========================================================================== N-3 / spec M-5 / data M-1: TDS awaited


def _tds_url(lab_id) -> str:
    return f"/api/v1/admin/billing/labs/{lab_id}/tds-awaited"


async def _tds(client, operator_key, lab_id, amount, fy, quarter, key):
    return await client.post(_tds_url(lab_id), json={"amount_paise": amount, "financial_year": fy, "quarter": quarter},
                             headers={**OP(operator_key), "Idempotency-Key": key})


async def _certificate(client, operator_key, lab_id, amount, ref, fy, quarter, received_on: date):
    return await client.post(f"/api/v1/admin/billing/labs/{lab_id}/payments",
                             json={"amount_paise": amount, "method": "TDS_DEDUCTED", "reference": ref,
                                   "received_on": received_on.isoformat(), "tds_financial_year": fy,
                                   "tds_quarter": quarter}, headers=OP(operator_key))


async def test_n3_tds_awaited_is_refused_for_an_implausible_year_quarter_amount_or_lab(client, operator_key,
                                                                                      make_member_key, owner_conn,
                                                                                      network):
    w, _s = await _invoice(client, operator_key, make_member_key, owner_conn)
    lab = w.near.member_id
    day = await _india_today(owner_conn)
    fy, q = _fy(day), _quarter(day)
    r = await _tds(client, operator_key, lab, 2_405, "2099-00", 4, "n3-tds-2099")
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "FINANCIAL_YEAR_NOT_ALLOWED")    # the probe
    r = await _tds(client, operator_key, lab, 2_405, _fy(day, back=2), 1, "n3-tds-old")
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "FINANCIAL_YEAR_NOT_ALLOWED")
    start = int(fy[:4])
    r = await _tds(client, operator_key, lab, 2_405, f"{start}-{(start + 2) % 100:02d}", 1, "n3-tds-shape")
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "FINANCIAL_YEAR_INVALID")
    if q < 4:
        r = await _tds(client, operator_key, lab, 2_405, fy, q + 1, "n3-tds-next-q")
        assert (r.status_code, r.json()["detail"]["code"]) == (422, "QUARTER_NOT_STARTED")
    r = await _tds(client, operator_key, lab, 120_243, fy, q, "n3-tds-over")
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "TDS_AMOUNT_TOO_LARGE")
    pending = await make_member_key("LAB", "Pending Lab – TEST ONLY")
    r = await _tds(client, operator_key, pending.member_id, 100, fy, q, "n3-tds-pending")
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "LAB_NOT_APPROVED")
    ok = await _tds(client, operator_key, lab, 120_242, _fy(day, back=1), 4, "n3-tds-prev-q4")   # exactly the debt
    assert ok.status_code == 201, ok.text
    assert (await owner_conn.execute(text("SELECT count(*) FROM tds_awaited"))).scalar_one() == 1


async def test_n3_a_tds_hold_is_listed_shown_and_can_be_cancelled(client, operator_key, make_member_key, owner_conn,
                                                                  network):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    lab = w.near.member_id
    await _pay(client, operator_key, lab, 120_242 - 2_405, "NEFT-N3-0001", s.issued_on)
    day = await _india_today(owner_conn)
    r = await _tds(client, operator_key, lab, 2_405, _fy(day), _quarter(day), "n3-hold-0001")
    assert r.status_code == 201, r.text
    hold = r.json()
    listed = await client.get(_tds_url(lab), headers=OP(operator_key))
    assert listed.status_code == 200
    [item] = listed.json()["items"]
    assert (item["tds_awaited_id"], item["tds_held_paise"], item["cancelled"]) == (hold["tds_awaited_id"], 2_405, False)
    for url, headers in (("/api/v1/lab/billing/summary", H(w.near)),               # the lab's summary
                         (f"/api/v1/admin/billing/labs/{lab}/summary", OP(operator_key))):   # and the operator's
        summary = (await client.get(url, headers=headers)).json()
        assert (summary["tds_held_paise"], summary["tds_held_until"]) == (2_405, hold["held_until"]), url
    [due] = [i for i in (await client.get("/api/v1/admin/billing/dues", headers=OP(operator_key))).json()["items"]
             if i["lab_id"] == str(lab)]
    assert (due["tds_held_paise"], due["tds_held_until"], due["billing_stage_note"]) == \
        (2_405, hold["held_until"], "TDS_AWAITED")
    late = s.issued_on + timedelta(days=60)
    assert (await _dues(lab, late)).stage.value == "DUE"
    assert (await client.post(f"/api/v1/admin/billing/tds-awaited/{hold['tds_awaited_id']}/cancel",
                              headers=H(w.near))).status_code in (401, 403)
    cancel_url = f"/api/v1/admin/billing/tds-awaited/{hold['tds_awaited_id']}/cancel"
    r = await client.post(cancel_url, headers=OP(operator_key))
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "IDEMPOTENCY_KEY_REQUIRED")
    r = await client.post(cancel_url, headers={**OP(operator_key), "Idempotency-Key": "n3-cancel-0001"})
    assert r.status_code == 201, r.text
    assert r.json()["cancelled"] is True
    again = await client.post(cancel_url, headers={**OP(operator_key), "Idempotency-Key": "n3-cancel-0002"})
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "TDS_AWAITED_ALREADY_CANCELLED")
    assert (await _dues(lab, late)).stage.value == "PAST_GRACE"              # the money ages again
    [item] = (await client.get(_tds_url(lab), headers=OP(operator_key))).json()["items"]
    assert (item["cancelled"], item["tds_held_paise"]) == (True, 0)
    rows = (await owner_conn.execute(text("SELECT count(*), count(cancels_id) FROM tds_awaited"))).one()
    assert tuple(rows) == (2, 1)                                             # append-only: a cancel row
    audit = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = "
                                           "'billing.tds_awaited_cancelled'"))).scalars().all()
    assert audit == [{"tds_awaited_id": hold["tds_awaited_id"], "cancel_id": r.json()["cancel_id"],
                      "amount_paise": 2_405}]


async def test_data_m1_a_certificate_settles_the_hold_of_its_own_quarter_never_by_time(client, operator_key,
                                                                                      make_member_key, owner_conn,
                                                                                      network):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    lab = w.near.member_id
    await _pay(client, operator_key, lab, 120_242 - 2_405 - 1_000, "NEFT-DM1-0001", s.issued_on)
    day = await _india_today(owner_conn)
    fy, q = _fy(day), _quarter(day)
    prev_fy, prev_q = (fy, q - 1) if q > 1 else (_fy(day, back=1), 4)
    # (a) a quarter that already has its certificate takes no "awaited" row
    cert = await _certificate(client, operator_key, lab, 1_000, "CERT-DM1-PREV", prev_fy, prev_q, s.issued_on)
    assert cert.status_code == 201, cert.text
    assert (cert.json()["tds_financial_year"], cert.json()["tds_quarter"]) == (prev_fy, prev_q)
    r = await _tds(client, operator_key, lab, 1_000, prev_fy, prev_q, "dm1-a-0001")
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "TDS_CERTIFICATE_RECORDED")
    # (c) a hold for this quarter is NOT released by another quarter's certificate recorded after it
    hold = await _tds(client, operator_key, lab, 2_405, fy, q, "dm1-c-0001")
    assert hold.status_code == 201, hold.text
    other = await _certificate(client, operator_key, lab, 500, "CERT-DM1-OTHER", prev_fy, prev_q, s.issued_on)
    assert other.status_code == 201
    late = s.issued_on + timedelta(days=60)
    owed = await _dues(lab, late)
    assert owed.tds_held_paise == 2_405
    mine = await _certificate(client, operator_key, lab, 2_405, "CERT-DM1-MINE", fy, q, s.issued_on)
    assert mine.status_code == 201
    assert (await _dues(lab, late)).tds_held_paise == 0
    # a REVERSED certificate settles nothing: the hold is back (data M-2, N03)
    r = await client.post(f"/api/v1/admin/billing/payments/{mine.json()['payment_id']}/reverse",
                          json={"reason": "ENTERED_IN_ERROR"}, headers={**OP(operator_key), "Idempotency-Key": "dm1-rev-0001"})
    assert r.status_code == 201, r.text
    assert (await _dues(lab, late)).tds_held_paise == 2_405
    # the window's last day is inside it (data M-2, N04)
    until = date.fromisoformat(hold.json()["held_until"])
    assert (await _dues(lab, until)).tds_held_paise == 2_405
    assert (await _dues(lab, until + timedelta(days=1))).tds_held_paise == 0
    # a certificate names its quarter; another method never does
    bad = await client.post(f"/api/v1/admin/billing/labs/{lab}/payments",
                            json={"amount_paise": 100, "method": "TDS_DEDUCTED", "reference": "CERT-DM1-NOQ",
                                  "received_on": s.issued_on.isoformat()}, headers=OP(operator_key))
    assert (bad.status_code, bad.json()["detail"]["code"]) == (422, "TDS_QUARTER_REQUIRED")
    bad = await client.post(f"/api/v1/admin/billing/labs/{lab}/payments",
                            json={"amount_paise": 100, "method": "UPI", "reference": "UPI-DM1-Q",
                                  "received_on": s.issued_on.isoformat(), "tds_financial_year": fy, "tds_quarter": q},
                            headers=OP(operator_key))
    assert (bad.status_code, bad.json()["detail"]["code"]) == (422, "TDS_QUARTER_NOT_FOR_METHOD")


# =========================================================================== N-4: one bank transfer is one payment


async def test_n4_one_reference_is_one_payment_whichever_bank_method_and_spelling(client, operator_key,
                                                                                 make_member_key, owner_conn):
    a = await approved_lab(make_member_key, owner_conn, name="Transfer Lab A – TEST ONLY")
    b = await approved_lab(make_member_key, owner_conn, name="Transfer Lab B – TEST ONLY")

    async def pay(lab, method, ref, amount=50_000, **extra):
        return await client.post(f"/api/v1/admin/billing/labs/{lab.member_id}/payments",
                                 json={"amount_paise": amount, "method": method, "reference": ref,
                                       "received_on": "2026-11-02", **extra}, headers=OP(operator_key))
    first = await pay(a, "UPI", "UTR-QZ-ABCDEF")
    assert first.status_code == 201, first.text
    for method, ref in (("BANK_TRANSFER", "UTR-QZ-ABCDEF"), ("CHEQUE", "utr.qz/abcdef"), ("UPI", "UTRQZABCDEF")):
        again = await pay(a, method, ref)
        assert (again.status_code, again.json()["payment_id"]) == (200, first.json()["payment_id"]), (method, ref)
    clash = await pay(a, "BANK_TRANSFER", "UTR/QZ/ABCDEF", amount=60_000)
    assert (clash.status_code, clash.json()["detail"]["code"]) == (409, "PAYMENT_REFERENCE_CONFLICT")
    assert (await pay(b, "CHEQUE", "UTR-QZ-ABCDEF")).status_code == 201       # another lab's cheque number
    day = await _india_today(owner_conn)
    tds = await pay(a, "TDS_DEDUCTED", "UTR-QZ-ABCDEF", tds_financial_year=_fy(day), tds_quarter=_quarter(day))
    assert tds.status_code == 201, tds.text                                  # a TDS certificate is its own class
    live = (await owner_conn.execute(text("SELECT count(*) FROM payments WHERE lab_member_id = :l AND kind = 'PAYMENT'"),
                                     {"l": a.member_id})).scalar_one()
    assert live == 2
    r = await client.post(f"/api/v1/admin/billing/payments/{first.json()['payment_id']}/reverse",
                          json={"reason": "BOUNCED"}, headers={**OP(operator_key), "Idempotency-Key": "n4-rev-0001"})
    assert r.status_code == 201, r.text
    again = await pay(a, "BANK_TRANSFER", "utr-qz-abcdef")                  # presented again after the bounce (K-7)
    assert again.status_code == 201 and again.json()["payment_id"] != first.json()["payment_id"]


# =========================================================================== spec M-6: UPI references of 2029


def test_m6_a_twelve_digit_bank_reference_starting_91_is_not_a_phone_number():
    from app.billing import payments
    from app.billing.models import PaymentMethod
    from app.errors import ApiError
    bank = (PaymentMethod.UPI, PaymentMethod.BANK_TRANSFER, PaymentMethod.CHEQUE)
    for day in range(160, 200):                                 # RRN shape YDDDHHNNNNNN, year 2029
        for ref in (f"9{day:03d}14{day * 37 % 1_000_000:06d}", f"UPI/9{day:03d}09{day:06d}"):
            for method in bank:
                payments.refuse_identifiers_in_reference(ref, method)
    for method in bank:
        for ref in ("9876543210", "+919876543210", "91-98765-43210", "91 98765 43210", "phone 9876543210"):
            with pytest.raises(ApiError):
                payments.refuse_identifiers_in_reference(ref, method)
    with pytest.raises(ApiError):
        payments.refuse_identifiers_in_reference("916014123456", PaymentMethod.TDS_DEDUCTED)


# =========================================================================== security M-2: amounts never pass the scan


async def test_sec_m2_a_large_amount_is_422_never_500(client, operator_key, make_member_key, owner_conn, network):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    lab = w.near.member_id
    url = f"/api/v1/admin/billing/labs/{lab}/payments"
    mobile = 9_876_543_210                                       # ₹9,87,65,432.10: paise shaped like a mobile number
    r = await client.post(url, json={"amount_paise": mobile, "method": "UPI", "reference": "NEFT-SM2-0001",
                                     "received_on": s.issued_on.isoformat()}, headers=OP(operator_key))
    assert r.status_code == 201, r.text
    for amount in (100_000_000_001, 12_345_678_901_234):         # above the maximum; ABHA-shaped
        r = await client.post(url, json={"amount_paise": amount, "method": "UPI", "reference": f"NEFT-SM2-{amount}",
                                         "received_on": s.issued_on.isoformat()}, headers=OP(operator_key))
        assert r.status_code == 422, (amount, r.status_code)
    day = await _india_today(owner_conn)
    w2, _s2 = await _invoice(client, operator_key, make_member_key, owner_conn, phone=None)
    r = await _tds(client, operator_key, w2.near.member_id, mobile, _fy(day), _quarter(day), "sm2-tds-0001")
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "TDS_AMOUNT_TOO_LARGE")
    r = await client.post(f"/api/v1/admin/billing/statements/{_s2.id}/waive",
                          json={"amount_paise": 100_000_000_001, "reason": "GOODWILL"},
                          headers={**OP(operator_key), "Idempotency-Key": "sm2-waive-0001"})
    assert r.status_code == 422


# =========================================================================== N-6: approvals on the database clock


@pytest.mark.parametrize("kind", ["LAB", "CLINIC", "APP"])
async def test_n6_approval_time_comes_from_the_database_clock(client, operator_key, make_member_key, owner_conn,
                                                              monkeypatch, kind):
    from app.members import service
    from tests.test_plan02_round2 import approved_app_with_contact
    from tests.test_verification_eligibility import approved_clinic_with_doctor, complete_lab, decide
    real = service.datetime

    class Ahead(real):
        @classmethod
        def now(cls, tz=None):
            return real.now(tz) + timedelta(minutes=10)
    monkeypatch.setattr(service, "datetime", Ahead)
    before = (await owner_conn.execute(text("SELECT now()"))).scalar_one()
    if kind == "LAB":
        lab, evidence_id = await complete_lab(client, make_member_key, owner_conn, "Clock Lab – TEST ONLY")
        r = await decide(client, operator_key, lab.member_id, evidence_ids=[evidence_id])
        assert r.status_code == 200, r.text
        member_id = lab.member_id
    elif kind == "CLINIC":
        clinic, _doctor = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn,
                                                            name="Clock Clinic – TEST ONLY")
        member_id = clinic.member_id
    else:
        member_id = await approved_app_with_contact(client, operator_key, "9812331601")
    after = (await owner_conn.execute(text("SELECT now()"))).scalar_one()
    verified = (await owner_conn.execute(text("SELECT verified_at FROM members WHERE id = :m"), {"m": member_id})
                ).scalar_one()
    assert before <= verified <= after, (before, verified, after)


# =========================================================================== spec M-4 / security M-5: suspensions


async def test_m4_lifting_a_suspension_records_the_labs_billing_stage_and_unpaid_money(client, operator_key,
                                                                                    make_member_key, owner_conn,
                                                                                    network, monkeypatch):
    from app.billing import dues
    monkeypatch.setattr(network, "BILLING_NON_PAYMENT_SUSPENSION_ALLOWED", True)
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    await _pay(client, operator_key, w.near.member_id, 20_242, "NEFT-M4-0001", s.issued_on)
    monkeypatch.setattr(dues, "_clock_today", _fixed(s.issued_on + timedelta(days=46)))
    assert (await _suspend(client, operator_key, w.near.member_id, "NON_PAYMENT")).status_code == 200
    assert (await _suspend(client, operator_key, w.near.member_id, "COMPLAINT")).status_code == 200
    r = await client.post(f"/api/v1/admin/members/{w.near.member_id}/unsuspend", headers=OP(operator_key))
    assert r.status_code == 200, r.text
    clinic = w.clinic.member_id
    assert (await _suspend(client, operator_key, clinic, "OTHER")).status_code == 200
    assert (await client.post(f"/api/v1/admin/members/{clinic}/unsuspend", headers=OP(operator_key))).status_code == 200
    rows = (await owner_conn.execute(text("SELECT subject_id, detail FROM audit_events WHERE action = "
                                          "'member.unsuspended' ORDER BY occurred_at"))).all()
    assert [(r_.subject_id, r_.detail) for r_ in rows] == [
        (str(w.near.member_id), {"lifted_reason": "COMPLAINT", "billing_stage": "PAST_GRACE", "unpaid_paise": 100_000}),
        (str(clinic), {"lifted_reason": "OTHER"})]


async def test_sec_m5_one_safety_reason_replacing_another_is_recorded(client, operator_key, make_member_key, owner_conn,
                                                                     network):
    lab = await approved_lab(make_member_key, owner_conn, name="Review Lab – TEST ONLY")
    assert (await _suspend(client, operator_key, lab.member_id, "OPERATOR_REVIEW")).status_code == 200
    r = await _suspend(client, operator_key, lab.member_id, "COMPLAINT")
    assert r.status_code == 200, r.text
    assert (await owner_conn.execute(text("SELECT suspension_reason::text FROM members WHERE id = :l"),
                                     {"l": lab.member_id})).scalar_one() == "COMPLAINT"
    assert (await _suspend(client, operator_key, lab.member_id, "COMPLAINT")).status_code == 200     # the same: nothing
    rows = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = "
                                          "'member.suspension_reason_changed'"))).scalars().all()
    assert rows == [{"from_reason": "OPERATOR_REVIEW", "reason": "COMPLAINT", "billing_stage": "CLEAR"}]


# =========================================================================== data M-3: one failing lab never stops the pass


async def test_data_m3_a_lab_that_fails_is_skipped_logged_and_the_later_labs_are_reminded(
        client, operator_key, make_member_key, owner_conn, network, caplog):
    from tests.test_plan04b_round2 import _set_contact_phone
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    w2, _s2 = await _invoice(client, operator_key, make_member_key, owner_conn, phone="+919812331702")
    first, second = sorted((w.near.member_id, w2.near.member_id))          # the pass reminds labs in id order
    await _set_contact_phone(owner_conn, second, "+919812331703")
    await _set_contact_phone(owner_conn, first, "+919812331704")
    await owner_conn.execute(text("UPDATE members SET contact_phone_encrypted = 'not-a-ciphertext' WHERE id = :l"),
                             {"l": first})                                # a contact that no longer decrypts
    caplog.set_level(logging.ERROR, logger="app.billing.dues")
    counts = await _remind(s.issued_on + timedelta(days=50))
    assert counts["FAILED"] == 1
    assert {t for t, _b in await messages_to("+919812331703")} >= {"BILLING_STATEMENT_ISSUED", "BILLING_PAST_GRACE"}
    logged = [r.getMessage() for r in caplog.records if r.name == "app.billing.dues"]
    assert any(str(first) in m and "Error" in m for m in logged), logged
    assert not any("+91" in m or "9812331704" in m for m in logged)


async def test_data_m3_a_database_error_for_one_lab_never_stops_the_later_labs(client, operator_key, make_member_key,
                                                                               owner_conn, network, monkeypatch):
    """The same with a DATABASE error (an injected failing statement in the first lab's reminder): without a savepoint
    the transaction would be aborted and every later lab would fail too."""
    from sqlalchemy import text as sql

    from app.billing import dues
    from tests.test_plan04b_round2 import _set_contact_phone
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    w2, _s2 = await _invoice(client, operator_key, make_member_key, owner_conn, phone="+919812331712")
    first, second = sorted((w.near.member_id, w2.near.member_id))
    await _set_contact_phone(owner_conn, second, "+919812331713")
    real = dues._queue

    async def queue(db, lab_id, *args, **kw):
        if lab_id == first:
            await db.execute(sql("SELECT 1 / 0"))                  # the injected failure: a database error
        return await real(db, lab_id, *args, **kw)
    monkeypatch.setattr(dues, "_queue", queue)
    counts = await _remind(s.issued_on + timedelta(days=50))
    assert counts["FAILED"] == 1
    assert {t for t, _b in await messages_to("+919812331713")} >= {"BILLING_STATEMENT_ISSUED", "BILLING_PAST_GRACE"}


# =========================================================================== data M-2: the worker commits per lab (N25)


async def test_data_m2_the_worker_releases_each_labs_lock_before_the_next_lab(client, operator_key, make_member_key,
                                                                              owner_conn, network, monkeypatch):
    from app.billing import dues, worker
    from app.billing.plans import take_lab_billing_lock
    from app.db import SessionLocal
    w, _s = await _invoice(client, operator_key, make_member_key, owner_conn)
    w2, _s2 = await _invoice(client, operator_key, make_member_key, owner_conn, phone="+919812331802")
    first, second = sorted((w.near.member_id, w2.near.member_id))
    reached, release = asyncio.Event(), asyncio.Event()
    real = dues.remind_lab

    async def remind(db, lab_id, *, today):
        if lab_id == second:
            reached.set()
            await asyncio.wait_for(release.wait(), timeout=30)
        return await real(db, lab_id, today=today)
    monkeypatch.setattr(dues, "remind_lab", remind)
    task = asyncio.create_task(worker.reminders_once())
    try:
        await asyncio.wait_for(reached.wait(), timeout=30)
        async with SessionLocal() as other:                    # the first lab's lock is free while the second is reminded
            await other.execute(text("SET LOCAL lock_timeout = '3s'"))
            await take_lab_billing_lock(other, first)
            await other.rollback()
    finally:
        release.set()
        await asyncio.wait_for(task, timeout=60)


# =========================================================================== data M-2: the waiver fold is exactly ₹1 (N14)


async def test_data_m2_a_waiver_leaving_exactly_a_rupee_is_not_folded(client, operator_key, make_member_key, owner_conn,
                                                                      network, monkeypatch):
    from tests.test_billing_round2 import _three_invoices
    _lab, ids, _today = await _three_invoices(make_member_key, owner_conn, network, monkeypatch)
    r = await client.post(f"/api/v1/admin/billing/statements/{ids[0]}/waive", json={"amount_paise": 900,
                          "reason": "GOODWILL"}, headers={**OP(operator_key), "Idempotency-Key": "n14-waive-0001"})
    assert r.status_code == 201, r.text
    assert (r.json()["total_paise"], r.json()["round_off_paise"]) == (900, 0)        # ₹1.00 left is worth a note later
    unpaid = (await owner_conn.execute(text("SELECT total_paise FROM statements WHERE id = :s"), {"s": ids[0]})
              ).scalar_one() - 900
    assert unpaid == 100


# =========================================================================== security M-1: the issue run reports a skip


async def test_sec_m1_the_issue_run_reports_a_lab_whose_billing_starts_later(client, operator_key, make_member_key,
                                                                             owner_conn, network):
    from app.billing.money import previous_month
    month = await current_india_month(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn, name="New Lab – TEST ONLY")
    await price_list(owner_conn, effective_from=previous_month(month))
    r = await client.post("/api/v1/admin/billing/statements/issue",
                          json={"through": f"{previous_month(month):%Y-%m}", "lab_id": str(lab.member_id)},
                          headers=OP(operator_key))
    assert r.status_code == 200, r.text
    [result] = [x for x in r.json()["results"] if x["lab_id"] == str(lab.member_id)]
    assert (result["skipped"], result["billing_month"], result["error"]) == \
        ("BILLING_STARTS_LATER", f"{month:%Y-%m}", None)


# =========================================================================== spec M-3: DHIS v3 compliance is a month


def _digest(tag: str) -> str:
    import hashlib
    return hashlib.sha256(f"dhis-r3-{tag}".encode()).hexdigest()


async def _dhis(month: date):
    from app.billing import dhis
    from app.db import SessionLocal
    async with SessionLocal() as s:
        return await dhis.dhis_report(s, month)


@pytest.mark.parametrize("compliant_from", [None, "2026-05", "2026-08"])
async def test_m3_dhis_follows_the_month_the_network_became_v3_compliant(make_member_key, owner_conn, monkeypatch,
                                                                       compliant_from):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "DHIS_NETWORK_MIN_FACILITIES", 1)
    monkeypatch.setattr(get_settings(), "DHIS_NETWORK_V3_COMPLIANT_FROM", compliant_from)
    lab = await approved_lab(make_member_key, owner_conn, name="DHIS R3 Lab – TEST ONLY")
    months = (date(2026, 4, 1), date(2026, 5, 1), date(2026, 7, 1), date(2026, 8, 1))
    for month in months:
        await published_reports(owner_conn, lab.member_id, [
            (_digest(f"{month}-{compliant_from}-{i}"),
             datetime(month.year, month.month, 1 + i % 25, 6, tzinfo=timezone.utc)) for i in range(104)])
    category_1, category_2, nothing = ((4_000, 2_000, "CATEGORY_1", None), (2_000, 1_000, "CATEGORY_2", None),
                                       (0, 0, "NONE", "NETWORK_NOT_V3_COMPLIANT"))
    expected = {None: (category_2, category_2, nothing, nothing),
                "2026-05": (category_2, category_1, category_1, category_1),
                "2026-08": (category_2, category_2, nothing, category_1)}[compliant_from]
    for month, (lab_amount, network_amount, category, note) in zip(months, expected, strict=True):
        report = await _dhis(month)
        assert (report.labs[0].amount_paise, report.network_amount_paise, report.rate_category, report.note) == \
            (lab_amount, network_amount, category, note), (compliant_from, month)


def test_m3_the_compliance_month_setting_is_a_month_or_empty():
    from app.config import Settings, get_settings
    base = get_settings().model_dump()
    assert Settings(**{**base, "DHIS_NETWORK_V3_COMPLIANT_FROM": ""}).DHIS_NETWORK_V3_COMPLIANT_FROM is None
    assert Settings(**{**base, "DHIS_NETWORK_V3_COMPLIANT_FROM": "2026-08"}).DHIS_NETWORK_V3_COMPLIANT_FROM == "2026-08"
    with pytest.raises(ValueError):
        Settings(**{**base, "DHIS_NETWORK_V3_COMPLIANT_FROM": "2026-13"})


# =========================================================================== spec M-7: whom to contact; no price without it


def test_m7_every_billing_text_names_the_support_contact_or_the_network_team():
    from app.messaging import templates
    contact = "080 4000 1234 or billing@example.org"
    texts = {
        "issued": lambda c: templates.billing_statement_issued("N", "November 2026", "₹1.00", "13 Dec 2026", contact=c),
        "overdue": lambda c: templates.billing_overdue("N", "₹1.00", "November 2026", "13 Dec 2026",
                                                       suspension_possible=False, contact=c),
        "grace": lambda c: templates.billing_past_grace("N", "₹1.00", "November 2026", 30, suspension_possible=False,
                                                        contact=c)}
    for name, make in texts.items():
        assert contact in make(contact), name
        unset = make(None)
        assert "contact the network team" in unset and "API" not in unset, (name, unset)


async def test_m7_the_overdue_text_carries_the_support_contact(client, operator_key, make_member_key, owner_conn,
                                                               network, monkeypatch):
    monkeypatch.setattr(network, "NETWORK_SUPPORT_PHONE", "080 4000 1234")
    _w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    await _remind(s.issued_on + timedelta(days=20))
    texts = dict(await messages_to(LAB_PHONE))
    assert "080 4000 1234" in texts["BILLING_OVERDUE"]


async def test_m7_a_price_list_with_a_price_needs_a_support_contact(owner_conn, network, monkeypatch):
    from app.billing import prices
    from app.db import SessionLocal
    from app.errors import ApiError
    month = await current_india_month(owner_conn)
    monkeypatch.setattr(network, "NETWORK_SUPPORT_PHONE", None)
    monkeypatch.setattr(network, "NETWORK_SUPPORT_EMAIL", None)

    def data(standard: int):
        return prices.PriceListIn(effective_from=f"{month:%Y-%m}", standard_monthly_paise=standard,
                                  api_monthly_paise=0, order_completed_paise=0, abha_report_paise=0, api_order_paise=0,
                                  per_order_fee_enabled=False, gst_rate_bp=1800, sac_code="998319",
                                  source_note=f"test {standard}")
    async with SessionLocal() as s:
        with pytest.raises(ApiError) as refused:
            await prices.load_price_list(s, data(99_900), actor_type="CLI", actor="ops:test")
        assert (refused.value.status_code, refused.value.code) == (409, "SUPPORT_CONTACT_MISSING")
        await s.rollback()
    async with SessionLocal() as s:
        await prices.load_price_list(s, data(0), actor_type="CLI", actor="ops:test")     # ₹0 needs no contact
        await s.rollback()
    monkeypatch.setattr(network, "NETWORK_SUPPORT_EMAIL", "billing@example.org")
    async with SessionLocal() as s:
        await prices.load_price_list(s, data(99_900), actor_type="CLI", actor="ops:test")
        await s.rollback()
