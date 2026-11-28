"""Plan 07 Task 6: dues, grace and reminders (P7-17), and the NON_PAYMENT gate (P7-18, P7-19)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import text

from tests.billing_helpers import (
    approve_at,
    approved_lab,
    completed_order,
    current_india_month,
    price_list,
    set_network,
)
from tests.catalogue_helpers import OP
from tests.test_billing_statements import _assign, _gstin, _issue, _of, _prices
from tests.test_plan04b_round2 import _set_contact_phone

LAB_PHONE = "+919812309001"


@pytest.fixture
def network(monkeypatch):
    return set_network(monkeypatch)


async def _dues(lab_id, today: date):
    from app.billing import dues
    from app.db import SessionLocal
    async with SessionLocal() as s:
        return await dues.dues_for(s, lab_id, today=today)


async def _invoice(client, operator_key, make_member_key, owner_conn, *, phone=LAB_PHONE):
    """An invoice of ₹1,202.42 (STANDARD + 2 completions, intra-state GST) for the NEAR lab, issued today."""
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w, _a = await completed_order(client, make_member_key, owner_conn, phone="+919812309101")
    await completed_order(client, make_member_key, owner_conn, world=w, phone="+919812309102")
    await _assign(owner_conn, w.near.member_id, "STANDARD", month)
    await _gstin(owner_conn, w.near.member_id, "29ABCDE1234F1ZW")
    if phone:
        await _set_contact_phone(owner_conn, w.near.member_id, phone)
    results = await _issue(client, operator_key, month, lab_id=w.near.member_id)
    statement = (await owner_conn.execute(text("SELECT id, issued_on, due_on, total_paise FROM statements WHERE id = :s"),
                                          {"s": _of(results, w.near.member_id)[0]["statement_id"]})).one()
    assert statement.total_paise == 120_242
    return w, statement


async def _pay(client, operator_key, lab_id, amount, ref, received_on: date):
    r = await client.post(f"/api/v1/admin/billing/labs/{lab_id}/payments",
                          json={"amount_paise": amount, "method": "UPI", "reference": ref,
                                "received_on": received_on.isoformat()}, headers=OP(operator_key))
    assert r.status_code == 201, r.text
    return r.json()


async def test_dues_stages_over_time(client, operator_key, make_member_key, owner_conn, network):
    from app.billing.dues import DuesStage
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    lab, day = w.near.member_id, s.issued_on
    assert s.due_on == day + timedelta(days=15)
    due = await _dues(lab, day)
    assert (due.balance_paise, due.stage, due.oldest_unpaid_statement_id, due.oldest_unpaid_due_on) == (
        120_242, DuesStage.DUE, s.id, s.due_on)
    assert (await _dues(lab, day + timedelta(days=15))).stage == DuesStage.DUE
    assert (await _dues(lab, day + timedelta(days=16))).stage == DuesStage.OVERDUE
    assert (await _dues(lab, day + timedelta(days=45))).stage == DuesStage.OVERDUE
    assert (await _dues(lab, day + timedelta(days=46))).stage == DuesStage.PAST_GRACE
    paid = await _pay(client, operator_key, lab, 120_242, "UPI-DUES-0001", day)
    clear = await _dues(lab, day + timedelta(days=46))
    assert (clear.balance_paise, clear.stage, clear.oldest_unpaid_statement_id) == (0, DuesStage.CLEAR, None)
    r = await client.post(f"/api/v1/admin/billing/payments/{paid['payment_id']}/reverse", json={"reason": "BOUNCED"},
                          headers={**OP(operator_key), "Idempotency-Key": "dues-rev-0001"})
    assert r.status_code == 201
    back = await _dues(lab, day + timedelta(days=46))
    assert (back.balance_paise, back.stage) == (120_242, DuesStage.PAST_GRACE)
    summary = await client.get(f"/api/v1/admin/billing/labs/{lab}/summary", headers=OP(operator_key))
    assert summary.status_code == 200
    assert (summary.json()["balance_paise"], summary.json()["billing_stage"]) == (120_242, "DUE")
    listed = await client.get("/api/v1/admin/billing/dues", params={"stage": "DUE"}, headers=OP(operator_key))
    assert [i["lab_id"] for i in listed.json()["items"]] == [str(lab)]
    assert (await client.get("/api/v1/admin/billing/dues", params={"stage": "OVERDUE"},
                             headers=OP(operator_key))).json()["items"] == []


async def test_fifo_oldest_unpaid(client, operator_key, make_member_key, owner_conn, network, monkeypatch):
    from app.audit.service import Actor
    from app.billing import statements
    from app.billing.money import month_start_utc, previous_month
    from app.db import SessionLocal
    monkeypatch.setattr(network, "NETWORK_GSTIN", None)                     # unregistered: plain invoices, no GST
    month = await current_india_month(owner_conn)
    earlier = previous_month(month)
    await price_list(owner_conn, effective_from=earlier, standard=1_000)
    await price_list(owner_conn, effective_from=month, standard=2_000)
    lab = await approved_lab(make_member_key, owner_conn)
    await approve_at(owner_conn, lab.member_id, month_start_utc(earlier) + timedelta(days=1))   # review round 2
    await _assign(owner_conn, lab.member_id, "STANDARD", earlier)
    out = await statements.issue_through(SessionLocal, through=month, allow_open_month=True, lab_id=lab.member_id,
                                         caller_or_actor=Actor("CLI", "ops:test"))
    first, second = (r.statement_id for r in out)
    totals = (await owner_conn.execute(text("SELECT total_paise, kind FROM statements ORDER BY billing_month"))).all()
    assert [tuple(t) for t in totals] == [(1_000, "INVOICE"), (2_000, "INVOICE")]
    issued = (await owner_conn.execute(text("SELECT issued_on FROM statements LIMIT 1"))).scalar_one()
    await _pay(client, operator_key, lab.member_id, 1_500, "NEFT-FIFO-1", issued)
    dues = await _dues(lab.member_id, issued)
    assert (dues.balance_paise, dues.oldest_unpaid_statement_id) == (1_500, second)
    r = await client.post(f"/api/v1/admin/billing/statements/{second}/waive", json={"amount_paise": 500,
                                                                                     "reason": "GOODWILL"},
                          headers={**OP(operator_key), "Idempotency-Key": "fifo-waive-1"})
    assert r.status_code == 201
    assert (await _dues(lab.member_id, issued)).balance_paise == 1_000
    del first


async def test_reminders_once_each_and_no_contact_recorded(client, operator_key, make_member_key, owner_conn, network):
    from app.billing import dues
    from app.db import SessionLocal
    from tests.orders_helpers import messages_to
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    silent = await approved_lab(make_member_key, owner_conn, name="Silent Lab – TEST ONLY")
    await _assign(owner_conn, silent.member_id, "STANDARD", await current_india_month(owner_conn))
    await _issue(client, operator_key, await current_india_month(owner_conn), lab_id=silent.member_id)
    zero = await approved_lab(make_member_key, owner_conn, name="Zero Lab – TEST ONLY")
    await _set_contact_phone(owner_conn, zero.member_id, "+919812309002")
    await _issue(client, operator_key, await current_india_month(owner_conn), lab_id=zero.member_id)
    for days in (0, 0, 16, 16, 46, 46):
        async with SessionLocal() as session:
            await dues.send_due_reminders(session, today=s.issued_on + timedelta(days=days))
            await session.commit()
    rows = (await owner_conn.execute(text(
        "SELECT r.kind, r.outcome FROM billing_reminders r JOIN statements s ON s.id = r.statement_id "
        "WHERE s.lab_member_id = :l ORDER BY r.created_at"), {"l": w.near.member_id})).all()
    assert [tuple(x) for x in rows] == [("STATEMENT_ISSUED", "QUEUED"), ("OVERDUE", "QUEUED"), ("PAST_GRACE", "QUEUED")]
    texts = await messages_to(LAB_PHONE)
    assert [t for t, _b in texts] == ["BILLING_STATEMENT_ISSUED", "BILLING_OVERDUE", "BILLING_PAST_GRACE"]
    assert all("₹1,202.42" in b and "Order Network – TEST" in b for _t, b in texts)
    assert all("not affected" in b for _t, b in texts[1:])
    assert "more than 30 days overdue" in texts[2][1]
    silent_rows = (await owner_conn.execute(text(
        "SELECT r.kind, r.outcome, r.message_id FROM billing_reminders r JOIN statements s ON s.id = r.statement_id "
        "WHERE s.lab_member_id = :l ORDER BY r.created_at"), {"l": silent.member_id})).all()
    assert [(k, o, m) for k, o, m in silent_rows] == [("STATEMENT_ISSUED", "NO_CONTACT", None),
                                                      ("OVERDUE", "NO_CONTACT", None),
                                                      ("PAST_GRACE", "NO_CONTACT", None)]
    assert await messages_to("+919812309002") == []
    assert (await owner_conn.execute(text(
        "SELECT count(*) FROM billing_reminders r JOIN statements s ON s.id = r.statement_id WHERE s.lab_member_id = :l"),
        {"l": zero.member_id})).scalar_one() == 0


async def test_a_paid_invoice_gets_no_overdue_reminder(client, operator_key, make_member_key, owner_conn, network):
    from app.billing import dues
    from app.db import SessionLocal
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    await _pay(client, operator_key, w.near.member_id, 120_242, "UPI-PAID-0001", s.issued_on)
    async with SessionLocal() as session:
        await dues.send_due_reminders(session, today=s.issued_on + timedelta(days=50))
        await session.commit()
    kinds = (await owner_conn.execute(text("SELECT kind FROM billing_reminders"))).scalars().all()
    assert kinds == ["STATEMENT_ISSUED"]


async def test_non_payment_suspension_is_off_by_default(client, operator_key, make_member_key, owner_conn, network,
                                                        monkeypatch):
    from app.billing import dues
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    monkeypatch.setattr(dues, "_clock_today", _fixed(s.issued_on + timedelta(days=46)))
    url = f"/api/v1/admin/members/{w.near.member_id}/suspend"
    r = await client.post(url, json={"reason": "NON_PAYMENT"}, headers=OP(operator_key))
    assert (r.status_code, r.json()["detail"]["code"], r.json()["detail"]["field"]) == (
        422, "NON_PAYMENT_SUSPENSION_OFF", "reason")
    assert (await owner_conn.execute(text("SELECT suspended_at FROM members WHERE id = :l"),
                                     {"l": w.near.member_id})).scalar_one() is None
    r = await client.post(url, json={"reason": "COMPLAINT"}, headers=OP(operator_key))
    assert r.status_code == 200


def _fixed(day: date):
    async def today(_db):
        return day
    return today


async def test_non_payment_suspension_needs_past_grace_when_switched_on(client, operator_key, make_member_key,
                                                                        owner_conn, network, monkeypatch):
    from app.billing import dues
    from tests.orders_helpers import body, key_headers, place
    from tests.results_helpers import H
    monkeypatch.setattr(network, "BILLING_NON_PAYMENT_SUSPENSION_ALLOWED", True)
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    clear = await approved_lab(make_member_key, owner_conn, name="Clear Lab – TEST ONLY")
    r = await client.post(f"/api/v1/admin/members/{clear.member_id}/suspend", json={"reason": "NON_PAYMENT"},
                          headers=OP(operator_key))
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "NOT_PAST_GRACE")
    sent = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                            phone="+919812309201"))
    assert (await client.post(f"/api/v1/lab/orders/{sent['id']}/accept", headers=H(w.near))).status_code == 200
    r = await client.post(f"/api/v1/admin/members/{w.near.member_id}/suspend", json={"reason": "NON_PAYMENT"},
                          headers=OP(operator_key))
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "NOT_PAST_GRACE")      # only DUE today
    monkeypatch.setattr(dues, "_clock_today", _fixed(s.issued_on + timedelta(days=46)))
    r = await client.post(f"/api/v1/admin/members/{w.near.member_id}/suspend", json={"reason": "NON_PAYMENT"},
                          headers=OP(operator_key))
    assert r.status_code == 200, r.text
    # R-01: work the lab accepted before the suspension continues (accepting NEW orders is new business, refused).
    sampled = await client.post(f"/api/v1/lab/orders/{sent['id']}/sample-collected", headers=H(w.near))
    assert sampled.status_code == 200, sampled.text


def test_the_reminder_texts():
    """Review round 1 (spec M-2, K-10): no dashboard promise; the month of the oldest part; "listing not affected" only
    while suspension for non-payment is switched off. Review round 2: the overdue texts name only what is overdue (L-2,
    the caller's amounts); the support contact only when set (spec M-7); the net amount due (data M-4). Review round 3
    (spec M-7): every text names the contact or "the network team" — never an API."""
    from app.messaging import templates
    issued = templates.billing_statement_issued("Order Network – TEST", "November 2026", "₹1,202.42", "13 Dec 2026",
                                                contact="080 4000 1234")
    assert issued == ("Order Network – TEST: your statement for November 2026 is ready. Amount due ₹1,202.42 by "
                      "13 Dec 2026. For the details, contact the network on 080 4000 1234.")
    net = templates.billing_statement_issued("N", "November 2026", "₹1,182.44", "13 Dec 2026",
                                             invoice_total="₹1,202.42")
    assert net == ("N: your statement for November 2026 is ready. Amount due ₹1,182.44 by 13 Dec 2026 (the invoice is "
                   "₹1,202.42, less what was already credited or paid). For the details, contact the network team.")
    nothing = templates.billing_statement_issued("N", "November 2026", None, "13 Dec 2026", invoice_total="₹1,178.82")
    assert nothing.startswith("N: your statement for November 2026 is ready. Nothing is due: credits or payments "
                              "already cover its ₹1,178.82.")
    overdue = templates.billing_overdue(None, "₹1,202.42", "November 2026", "13 Dec 2026", suspension_possible=False)
    assert overdue == ("The order network: ₹1,202.42 is overdue (the oldest part, for November 2026, was due on "
                       "13 Dec 2026). Your orders, results and listing are not affected. For questions or to pay, please contact "
                       "the network team.")
    grace = templates.billing_past_grace("N", "₹1.00", "November 2026", 30, suspension_possible=False)
    assert grace == ("N: ₹1.00 is unpaid and more than 30 days overdue (the oldest part is for November 2026). Your "
                     "orders, results and listing are not affected. For questions or to pay, please contact the network "
                     "team.")
    grace_on = templates.billing_past_grace("N", "₹1.00", "November 2026", 30, suspension_possible=True,
                                            also_overdue="₹2.00", contact="billing@example.org")
    assert grace_on == ("N: ₹1.00 is unpaid and more than 30 days overdue (the oldest part is for November 2026), and a "
                        "further ₹2.00 is overdue. The network may stop new orders to your lab until it is paid; orders "
                        "already sent to you and your results are not affected. For questions or to pay, please contact "
                        "the network on billing@example.org.")


@pytest.mark.parametrize("stage", ["DUE", "NOPE"])
async def test_dues_route_validates_the_stage(client, operator_key, stage):
    r = await client.get("/api/v1/admin/billing/dues", params={"stage": stage}, headers=OP(operator_key))
    assert r.status_code == (200 if stage == "DUE" else 422)
