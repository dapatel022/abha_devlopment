"""Plan 07 review round 1 (fix list `.superpowers/sdd/2026-11-28-plan-07-money/fix-r1.md`): K-1..K-10, the minors, the
data items and the owner-question rulings — each test written before its fix (RED log: `round1-red.log`)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from tests.billing_helpers import (
    agree_abha,
    allow_future_months,
    approve_at,
    approved_lab,
    completed_order,
    current_india_month,
    price_list,
    set_network,
    sweep,
)
from tests.catalogue_helpers import OP, H
from tests.orders_helpers import body, key_headers, messages_to, place
from tests.results_helpers import add_report, at_sample, lab_staff
from tests.test_billing_dues import LAB_PHONE, _fixed, _invoice, _pay
from tests.test_billing_schema import _raises, _usage
from tests.test_billing_statements import _assign, _gstin, _issue, _of, _prices

ALL = ("CBC", "HBA1C", "LIPID")


@pytest.fixture
def network(monkeypatch):
    return set_network(monkeypatch)


def _actor():
    from app.audit.service import Actor
    return Actor("CLI", "ops:test")


async def _suspend(client, operator_key, lab_id, reason):
    return await client.post(f"/api/v1/admin/members/{lab_id}/suspend", json={"reason": reason},
                             headers=OP(operator_key))


async def _drain():
    import app.outbox.handlers  # noqa: F401
    from app.outbox.worker import run_once
    while await run_once():
        pass


async def _order_status(owner_conn, order_id) -> str:
    return (await owner_conn.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": order_id})).scalar_one()


# =========================================================================== K-1: NON_PAYMENT never moves an order


async def test_k1_non_payment_suspension_never_moves_a_patients_order(client, operator_key, make_member_key, owner_conn,
                                                                      network, monkeypatch):
    from app.billing import dues
    monkeypatch.setattr(network, "BILLING_NON_PAYMENT_SUSPENSION_ALLOWED", True)
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    phone = "+919812311001"
    sent = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                            phone=phone))
    before = await messages_to(phone)
    monkeypatch.setattr(dues, "_clock_today", _fixed(s.issued_on + timedelta(days=46)))
    r = await _suspend(client, operator_key, w.near.member_id, "NON_PAYMENT")
    assert r.status_code == 200, r.text
    await _drain()
    assert await _order_status(owner_conn, sent["id"]) == "SENT"
    assert (await owner_conn.execute(text("SELECT count(*) FROM outbox_events WHERE event_type = 'lab.unavailable'"))
            ).scalar_one() == 0
    assert await messages_to(phone) == before                       # no "choose again" text
    accepted = await client.post(f"/api/v1/lab/orders/{sent['id']}/accept", headers=H(w.near))
    assert accepted.status_code == 200, accepted.text                # the lab may still do the work
    # Only NEW orders are blocked: the owing lab gets no new order while suspended.
    new = await client.post("/api/v1/orders", json=body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                       phone="+919812311002"),
                            headers={**key_headers(w.clinic), "Idempotency-Key": "k1-new-order-1"})
    assert new.status_code != 201


async def test_k1_other_suspension_reasons_still_return_sent_orders(client, operator_key, make_member_key, owner_conn,
                                                                    network, monkeypatch):
    monkeypatch.setattr(network, "BILLING_NON_PAYMENT_SUSPENSION_ALLOWED", True)
    w, _s = await _invoice(client, operator_key, make_member_key, owner_conn)
    phone = "+919812311003"
    sent = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                            phone=phone))
    assert (await _suspend(client, operator_key, w.near.member_id, "COMPLAINT")).status_code == 200
    await _drain()
    assert await _order_status(owner_conn, sent["id"]) == "AWAITING_PATIENT_CHOICE"
    assert [t for t, _b in await messages_to(phone)][-1] == "ORDER_CHOOSE_AGAIN"


# =========================================================================== K-2: a lab sees only its own billing


async def _complete_at(client, w, lab, phone):
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", lab, phone=phone))
    for step in ("accept", "sample-collected"):
        r = await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(lab))
        assert r.status_code == 200, r.text
    await add_report(client, H(lab), o["id"], ALL)
    return o["id"]


async def test_k2_each_lab_sees_only_its_own_billing(client, operator_key, make_member_key, owner_conn, network):
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w, near_order = await completed_order(client, make_member_key, owner_conn, phone="+919812311101")
    mid_order = await _complete_at(client, w, w.mid, "+919812311102")
    for lab in (w.near, w.mid):
        await _assign(owner_conn, lab.member_id, "STANDARD", month)
    results = await _issue(client, operator_key, month)
    sid = {lab.member_id: _of(results, lab.member_id)[0]["statement_id"] for lab in (w.near, w.mid)}
    refs = {w.near.member_id: ("UPI-K2-NEAR", 1_000), w.mid.member_id: ("UPI-K2-MID", 2_000)}
    for lab_id, (ref, amount) in refs.items():
        await _pay(client, operator_key, lab_id, amount, ref, month)
    orders = {w.near.member_id: near_order, w.mid.member_id: mid_order}
    for lab, other in ((w.near, w.mid), (w.mid, w.near)):
        mine, theirs = lab.member_id, other.member_id
        statements = (await client.get("/api/v1/lab/billing/statements", headers=H(lab))).json()["items"]
        assert [i["statement_id"] for i in statements] == [sid[mine]]
        payments = (await client.get("/api/v1/lab/billing/payments", headers=H(lab))).json()["items"]
        assert [(p["reference"], p["amount_paise"], p["lab_id"]) for p in payments] == [(*refs[mine], str(mine))]
        usage = (await client.get("/api/v1/lab/billing/usage", params={"month": f"{month:%Y-%m}"},
                                  headers=H(lab))).json()
        assert {i["order_id"] for i in usage["items"]} == {orders[mine]}
        assert usage["usage_counts"]["ORDER_COMPLETED"] == 1 and usage["total"] == 2
        total = (await owner_conn.execute(text("SELECT total_paise FROM statements WHERE id = :s"),
                                          {"s": sid[mine]})).scalar_one()
        summary = (await client.get("/api/v1/lab/billing/summary", headers=H(lab))).json()
        assert summary["balance_paise"] == total - refs[mine][1]
        r = await client.get(f"/api/v1/lab/billing/statements/{sid[theirs]}", headers=H(lab))
        assert (r.status_code, r.json()["detail"]["code"]) == (404, "STATEMENT_NOT_FOUND")


# =========================================================================== K-3: one lock for payments and the gate


async def test_k3_the_non_payment_gate_waits_for_a_payment_in_progress(client, operator_key, make_member_key,
                                                                       owner_conn, network, monkeypatch):
    from app.billing import dues, payments
    from app.billing.models import PaymentMethod
    from app.db import SessionLocal
    monkeypatch.setattr(network, "BILLING_NON_PAYMENT_SUSPENSION_ALLOWED", True)
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    monkeypatch.setattr(dues, "_clock_today", _fixed(s.issued_on + timedelta(days=46)))
    a = SessionLocal()
    await a.begin()
    notice = payments.PaymentNotice(provider="manual", provider_ref="UPI-K3-0001", lab_id=w.near.member_id,
                                    amount_paise=120_242, received_on=s.issued_on, method=PaymentMethod.UPI)
    await payments.record_payment(a, notice, actor_type="CLI", actor="ops:test")
    task = asyncio.create_task(_suspend(client, operator_key, w.near.member_id, "NON_PAYMENT"))
    await asyncio.sleep(0.8)
    blocked = not task.done()
    await a.commit()
    await a.close()
    r = await asyncio.wait_for(task, 15)
    assert blocked
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "NOT_PAST_GRACE")     # never "paid, yet suspended"


async def test_k3_the_reminder_pass_waits_for_a_payment_in_progress(client, operator_key, make_member_key, owner_conn,
                                                                    network):
    from app.billing import dues, payments
    from app.billing.models import PaymentMethod
    from app.db import SessionLocal
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    a = SessionLocal()
    await a.begin()
    notice = payments.PaymentNotice(provider="manual", provider_ref="UPI-K3-0002", lab_id=w.near.member_id,
                                    amount_paise=120_242, received_on=s.issued_on, method=PaymentMethod.UPI)
    await payments.record_payment(a, notice, actor_type="CLI", actor="ops:test")

    async def remind():
        async with SessionLocal() as b, b.begin():
            return await dues.send_due_reminders(b, today=s.issued_on + timedelta(days=50))
    task = asyncio.create_task(remind())
    await asyncio.sleep(0.8)
    blocked = not task.done()
    await a.commit()
    await a.close()
    await asyncio.wait_for(task, 15)
    kinds = (await owner_conn.execute(text("SELECT kind::text FROM billing_reminders ORDER BY created_at"))
             ).scalars().all()
    assert blocked
    assert kinds == ["STATEMENT_ISSUED"]                  # no "overdue" / "past grace" for money already paid


# =========================================================================== K-4: no rewrite by INSERT


async def _counter_no(session, series: str) -> str:
    from app.billing import statements
    from app.billing.money import financial_year
    from app.billing.plans import india_today
    return await statements.next_document_no(session, series, financial_year(await india_today(session)),
                                             "CREDIT_NOTE" if series == "NWC" else "INVOICE")


_CREDIT = ("INSERT INTO credit_notes (credit_note_no, financial_year, lab_member_id, kind, against_statement_id, "
           "waiver_reason, place_of_supply, taxable_paise, cgst_rate_bp, cgst_paise, sgst_rate_bp, sgst_paise, "
           "igst_rate_bp, igst_paise, total_paise, issued_on, issued_by_actor_type, issued_by) VALUES (:no, :fy, :lab, "
           "'WAIVER', :s, 'GOODWILL', 'KA', :t, 0, 0, 0, 0, 0, 0, :t, :on, 'CLI', 'ops:x')")


async def test_k4_an_issued_statement_takes_no_new_lines_or_usage(client, operator_key, make_member_key, owner_conn,
                                                                  network, db_session):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    late = await completed_order(client, make_member_key, owner_conn, world=w, phone="+919812311201")
    await sweep()
    usage_id = (await owner_conn.execute(text("SELECT id FROM usage_events WHERE order_id = :o AND usage_type = "
                                              "'ORDER_COMPLETED'"), {"o": late[1]})).scalar_one()
    await _raises(db_session, "INSERT INTO statement_lines (statement_id, line_no, item, description, quantity, "
                  "unit_paise, amount_paise) VALUES (:s, 9, 'ORDER_COMPLETED', 'Completed orders', 50, 10000, 500000)",
                  {"s": s.id}, name="only in the transaction that issues it")
    await _raises(db_session, "INSERT INTO statement_usage (usage_event_id, statement_id, unit_paise) VALUES "
                  "(:u, :s, 99999)", {"u": usage_id, "s": s.id}, name="only in the transaction that issues it")


async def test_k4_credit_notes_stay_within_their_invoice_and_lab(client, operator_key, make_member_key, owner_conn,
                                                                 network, db_session):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    fy = (await owner_conn.execute(text("SELECT financial_year FROM statements WHERE id = :s"), {"s": s.id})
          ).scalar_one()
    free = await approved_lab(make_member_key, owner_conn, name="Free Lab – TEST ONLY")
    zero = _of(await _issue(client, operator_key, await current_india_month(owner_conn), lab_id=free.member_id),
               free.member_id)[0]["statement_id"]

    async def probe(lab, against, total, name):
        async with db_session.begin_nested() as nested:
            number = await _counter_no(db_session, "NWC")
            with pytest.raises(Exception) as caught:
                async with db_session.begin_nested():
                    await db_session.execute(text(_CREDIT), {"no": number, "fy": fy, "lab": lab, "s": against,
                                                             "t": total, "on": s.issued_on})
            assert name in str(caught.value), str(caught.value)
            await nested.rollback()
    await probe(w.near.member_id, s.id, 120_243, "never exceed")
    await probe(free.member_id, s.id, 100, "belongs to its invoice's lab")
    await probe(free.member_id, zero, 1, "needs a money-due invoice")


async def test_k4_a_reversal_repeats_its_payment(client, operator_key, make_member_key, owner_conn, db_session):
    lab = await approved_lab(make_member_key, owner_conn)
    other = await approved_lab(make_member_key, owner_conn, name="Other Lab – TEST ONLY")
    paid = await _pay(client, operator_key, lab.member_id, 1_000, "UPI-K4-0001", date(2026, 11, 3))
    rev = ("INSERT INTO payments (lab_member_id, kind, amount_paise, method, provider, provider_ref, received_on, "
           "reverses_payment_id, reversal_reason, recorded_by_actor_type, recorded_by) VALUES (:l, 'REVERSAL', :a, "
           "'UPI', 'manual', :r, '2026-11-04', :p, 'BOUNCED', 'CLI', 'ops:x')")
    base = {"l": lab.member_id, "a": 1_000, "r": "UPI-K4-0001", "p": paid["payment_id"]}
    await _raises(db_session, rev, {**base, "a": 50_000}, name="a reversal repeats its payment")
    await _raises(db_session, rev, {**base, "l": other.member_id}, name="a reversal repeats its payment")
    await _raises(db_session, rev, {**base, "r": "UPI-K4-9999"}, name="a reversal repeats its payment")
    first = await client.post(f"/api/v1/admin/billing/payments/{paid['payment_id']}/reverse", json={"reason": "BOUNCED"},
                              headers={**OP(operator_key), "Idempotency-Key": "k4-rev-0001"})
    assert first.status_code == 201
    await _raises(db_session, rev, {**base, "p": first.json()["payment_id"]}, name="only a payment can be reversed")


async def test_k4_counters_start_at_one_and_numbers_come_from_them(client, operator_key, make_member_key, owner_conn,
                                                                   network, db_session):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    other = await approved_lab(make_member_key, owner_conn, name="Other Lab – TEST ONLY")
    await _raises(db_session, "INSERT INTO document_counters (series, financial_year, next_no) VALUES "
                  "('NW', '2030-31', 500)", name="a document counter starts at 1")
    # review round 2 (L-5): the service role cannot insert a statement outside the issue path at all; the number rule
    # (which binds the owner too) is probed as the owner
    await _raises(owner_conn, "INSERT INTO statements (lab_member_id, billing_month, kind, invoice_no, financial_year, "
                  "issued_on, due_on, plan, trial, price_list_version, supplier_name, supplier_state, supplier_address, "
                  "recipient_name, sac_code, taxable_paise, cgst_rate_bp, cgst_paise, sgst_rate_bp, sgst_paise, "
                  "igst_rate_bp, igst_paise, total_paise, issued_by_actor_type, issued_by) VALUES (:l, '2026-12-01', "
                  "'INVOICE', 'NW/2627/77777', '2026-27', '2026-12-01', '2026-12-16', 'FREE', false, 1, 'N', 'KA', "
                  "'A', 'x', '998319', 5, 0, 0, 0, 0, 0, 0, 5, 'CLI', 'ops:x')", {"l": other.member_id},
                  name="a document number comes from its counter")
    await _raises(db_session, _CREDIT, {"no": "NWC/2627/99999", "fy": "2026-27", "lab": w.near.member_id, "s": s.id,
                                        "t": 100, "on": s.issued_on}, name="a document number comes from its counter")


async def test_k4_a_ledger_reversal_names_a_completion_of_the_same_order_and_lab(client, make_member_key, owner_conn,
                                                                                 db_session):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    mine = await _usage(owner_conn, w.near.member_id, order_id, datetime(2026, 11, 2, tzinfo=timezone.utc))
    w2, order2 = await at_sample(client, make_member_key, owner_conn, phone="+919812311301")
    sql = ("INSERT INTO usage_events (lab_member_id, usage_type, order_id, occurred_at, reverses_id) VALUES "
           "(:l, 'ORDER_COMPLETED_REVERSED', :o, now(), :r)")
    await _raises(db_session, sql, {"l": w2.near.member_id, "o": order2, "r": mine.id},
                  name="a ledger reversal names a completion of the same order and lab")
    await _raises(db_session, sql, {"l": w2.near.member_id, "o": order_id, "r": mine.id},
                  name="a ledger reversal names a completion of the same order and lab")


async def test_k4_a_billing_account_is_never_back_dated_nor_for_an_unapproved_lab(make_member_key, owner_conn,
                                                                                  db_session):
    lab = await approved_lab(make_member_key, owner_conn)
    await _raises(db_session, "INSERT INTO lab_billing_accounts (lab_member_id, billing_start_month) VALUES "
                  "(:l, '2020-01-01')", {"l": lab.member_id}, name="no earlier than the lab's approval month")
    pending = await make_member_key("LAB", "Pending Lab – TEST ONLY")
    await _raises(db_session, "INSERT INTO lab_billing_accounts (lab_member_id, billing_start_month) VALUES "
                  "(:l, india_month(now()))", {"l": pending.member_id}, name="only an approved lab has a billing account")


# =========================================================================== K-5: DHIS = Corrigendum 7


def _digest(tag: str) -> str:
    import hashlib
    return hashlib.sha256(f"dhis-r1-{tag}".encode()).hexdigest()


def _at(month: date, day: int, hour: int = 6, minute: int = 0) -> datetime:
    return datetime(month.year, month.month, day, hour, minute, tzinfo=timezone.utc)


async def _dhis(month: date):
    from app.billing import dhis
    from app.db import SessionLocal
    async with SessionLocal() as s:
        return await dhis.dhis_report(s, month)


def test_k5_the_defaults_are_corrigendum_7():
    from app.config import Settings
    defaults = {name: field.default for name, field in Settings.model_fields.items() if name.startswith("DHIS_")}
    assert defaults["DHIS_SCHEME_FROM"] == date(2026, 4, 1) and defaults["DHIS_SCHEME_UNTIL"] == date(2026, 9, 30)
    assert defaults["DHIS_LAB_RATE_PAISE"] == 1_000 and defaults["DHIS_NETWORK_RATE_PAISE"] == 500
    assert defaults["DHIS_MIN_RECORDS_PER_MONTH"] == 100 and defaults["DHIS_NETWORK_MIN_FACILITIES"] == 10


async def test_k5_inside_the_window_the_first_100_are_deducted(make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    from tests.billing_helpers import published_reports
    # review round 3 (spec M-3): July is Category 1 only for a network v3 compliant from July (else it pays nothing)
    monkeypatch.setattr(get_settings(), "DHIS_NETWORK_V3_COMPLIANT_FROM", "2026-07")
    month = date(2026, 7, 1)
    lab = await approved_lab(make_member_key, owner_conn, name="DHIS R1 Lab – TEST ONLY")
    await published_reports(owner_conn, lab.member_id, [(_digest(f"in{i}"), _at(month, 1 + i % 25)) for i in range(107)])
    report = await _dhis(month)
    assert (report.scheme_active, report.note) == (True, None)
    [line] = report.labs
    assert (line.counted, line.eligible, line.amount_paise) == (107, True, (107 - 100) * 1_000)
    assert report.network_conditions == ["WASA_SECURITY_AUDIT", "ABDM_V3_COMPLIANCE"]


async def test_k5_april_is_inside_october_has_ended_march_has_not_started(make_member_key, owner_conn):
    from tests.billing_helpers import published_reports
    lab = await approved_lab(make_member_key, owner_conn, name="DHIS R1 Window Lab – TEST ONLY")
    for month in (date(2026, 3, 1), date(2026, 4, 1), date(2026, 10, 1)):
        await published_reports(owner_conn, lab.member_id,
                                [(_digest(f"{month}-{i}"), _at(month, 2 + i % 20)) for i in range(101)])
    april, october, march = (await _dhis(date(2026, 4, 1)), await _dhis(date(2026, 10, 1)),
                             await _dhis(date(2026, 3, 1)))
    # review round 2 (spec M-6): April 2026 is inside the window, at the Category 2 rate (₹5) — the network was not ABDM
    # v3 compliant then (round 3: DHIS_NETWORK_V3_COMPLIANT_FROM empty)
    assert (april.scheme_active, april.note, april.labs[0].amount_paise, april.rate_category) == (True, None, 500,
                                                                                                  "CATEGORY_2")
    assert (october.scheme_active, october.note, october.labs[0].amount_paise) == (False, "SCHEME_PERIOD_ENDED", None)
    assert october.labs[0].counted == 101 and october.network_amount_paise is None
    assert (march.scheme_active, march.note, march.labs[0].amount_paise) == (False, "SCHEME_NOT_STARTED", None)


async def test_k5_the_network_amount_counts_one_abha_once_across_labs(make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    from tests.billing_helpers import published_reports
    monkeypatch.setattr(get_settings(), "DHIS_NETWORK_MIN_FACILITIES", 2)
    monkeypatch.setattr(get_settings(), "DHIS_NETWORK_V3_COMPLIANT_FROM", "2026-07")    # round 3: Category 1 from July
    month = date(2026, 7, 1)
    a = await approved_lab(make_member_key, owner_conn, name="DHIS R1 Lab A – TEST ONLY")
    b = await approved_lab(make_member_key, owner_conn, name="DHIS R1 Lab B – TEST ONLY")
    shared = [_digest(f"shared{i}") for i in range(102)]
    await published_reports(owner_conn, a.member_id, [(d, _at(month, 5, 4)) for d in shared])
    await published_reports(owner_conn, b.member_id, [(d, _at(month, 5, 7)) for d in shared])   # the same India day
    report = await _dhis(month)
    assert sorted((line.counted, line.amount_paise) for line in report.labs) == [(102, 2_000), (102, 2_000)]
    assert report.network_counted == 102 and report.network_eligible
    assert report.network_amount_paise == (102 - 100) * 500        # each ABHA once a day across the network's labs


# =========================================================================== K-6 / K-9: ABHA publications


async def test_k6_a_publication_fact_becomes_exactly_one_ledger_row(client, make_member_key, owner_conn):
    from app.db import SessionLocal
    from app.results import abha
    w, order_id = await completed_order(client, make_member_key, owner_conn)
    report_id = (await owner_conn.execute(text("SELECT id FROM order_reports WHERE order_id = :o"),
                                          {"o": order_id})).scalar_one()
    await agree_abha(owner_conn, order_id)               # review round 2 (security M-3): the patient's yes
    published = datetime.now(timezone.utc)
    async with SessionLocal() as s, s.begin():
        assert await abha.record_publication(s, lab_id=w.near.member_id, order_id=uuid.UUID(order_id),
                                             root_report_id=report_id, published_at=published) is True
    async with SessionLocal() as s, s.begin():
        assert await abha.record_publication(s, lab_id=w.near.member_id, order_id=uuid.UUID(order_id),
                                             root_report_id=report_id, published_at=published) is False
    first = await sweep()
    assert first["REPORT_PUBLISHED_TO_ABHA"] == 1
    assert (await sweep())["REPORT_PUBLISHED_TO_ABHA"] == 0
    rows = (await owner_conn.execute(text("SELECT lab_member_id, order_id::text, report_id FROM usage_events WHERE "
                                          "usage_type = 'REPORT_PUBLISHED_TO_ABHA'"))).all()
    assert [tuple(r) for r in rows] == [(w.near.member_id, order_id, report_id)]


def test_k6_billing_has_no_abha_writer_and_the_abha_path_never_imports_billing():
    from pathlib import Path

    from app.billing import usage
    from tests.test_billing_neutrality import _imports_billing
    assert not hasattr(usage, "record_abha_publication")
    app_dir = Path(__file__).resolve().parents[1] / "app"
    paths = [app_dir / "results" / "abha.py", *(app_dir / "abdm").rglob("*.py")]
    assert {str(p): found for p in paths if (found := _imports_billing(p))} == {}


async def test_k9_publishing_under_the_order_lock_never_deadlocks_with_the_sweep(client, make_member_key, owner_conn):
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.orders.models import Order
    from app.results import abha
    w, order_id = await completed_order(client, make_member_key, owner_conn)
    report_id = (await owner_conn.execute(text("SELECT id FROM order_reports WHERE order_id = :o"),
                                          {"o": order_id})).scalar_one()
    await agree_abha(owner_conn, order_id)               # review round 2 (security M-3): the patient's yes
    a = SessionLocal()
    try:
        await a.begin()
        await a.execute(select(Order.id).where(Order.id == uuid.UUID(order_id)).with_for_update())  # plan 06's lock
        sweep_task = asyncio.create_task(sweep())
        await asyncio.sleep(0.7)
        assert await abha.record_publication(a, lab_id=w.near.member_id, order_id=uuid.UUID(order_id),
                                             root_report_id=report_id, published_at=datetime.now(timezone.utc))
        await a.commit()
    finally:
        await a.close()
    first = await asyncio.wait_for(sweep_task, 15)                  # neither side is killed as a deadlock victim
    second = await sweep()
    assert first["ORDER_COMPLETED"] + second["ORDER_COMPLETED"] == 1
    assert first["REPORT_PUBLISHED_TO_ABHA"] + second["REPORT_PUBLISHED_TO_ABHA"] == 1


# =========================================================================== K-7: a re-presented cheque


async def test_k7_a_re_presented_cheque_is_recorded(client, operator_key, make_member_key, owner_conn, network):
    from app.billing import dues
    from app.db import SessionLocal
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    lab = w.near.member_id
    url = f"/api/v1/admin/billing/labs/{lab}/payments"
    cheque = {"amount_paise": 120_242, "method": "CHEQUE", "reference": "CHQ-000123",
              "received_on": s.issued_on.isoformat()}
    first = await client.post(url, json=cheque, headers=OP(operator_key))
    assert first.status_code == 201
    bounced = await client.post(f"/api/v1/admin/billing/payments/{first.json()['payment_id']}/reverse",
                                json={"reason": "BOUNCED"}, headers={**OP(operator_key), "Idempotency-Key": "k7-rev-1"})
    assert bounced.status_code == 201
    again = await client.post(url, json=cheque, headers=OP(operator_key))
    assert again.status_code == 201, again.text
    assert again.json()["payment_id"] != first.json()["payment_id"]
    same = await client.post(url, json=cheque, headers=OP(operator_key))
    assert same.status_code == 200 and same.json()["payment_id"] == again.json()["payment_id"]
    async with SessionLocal() as session:
        owed = await dues.dues_for(session, lab, today=s.issued_on + timedelta(days=50))
    assert (owed.balance_paise, owed.stage) == (0, dues.DuesStage.CLEAR)
    async with SessionLocal() as session, session.begin():
        await dues.send_due_reminders(session, today=s.issued_on + timedelta(days=50))
    assert [t for t, _b in await messages_to(LAB_PHONE)] == ["BILLING_STATEMENT_ISSUED"]


async def test_k7_the_database_allows_one_live_payment_per_reference(client, operator_key, make_member_key, owner_conn,
                                                                     db_session):
    lab = await approved_lab(make_member_key, owner_conn)
    await _pay(client, operator_key, lab.member_id, 1_000, "UPI-K7-0001", date(2026, 11, 3))
    await _raises(db_session, "INSERT INTO payments (lab_member_id, kind, amount_paise, method, provider, provider_ref, "
                  "received_on, recorded_by_actor_type, recorded_by) VALUES (:l, 'PAYMENT', 1000, 'UPI', 'manual', "
                  "'UPI-K7-0001', '2026-11-04', 'CLI', 'ops:x')", {"l": lab.member_id},
                  name="used again only after its earlier payments were reversed")


# =========================================================================== K-8: only approved labs, from approval


async def _decision(owner_conn, lab_id, decision: str):
    await owner_conn.execute(text(
        "INSERT INTO audit_events (actor_type, action, subject_type, subject_id, member_id, detail) VALUES ('CLI', "
        "'member.verification_decided', 'member', :s, :m, CAST(:d AS jsonb))"),
        {"s": str(lab_id), "m": lab_id, "d": f'{{"decision": "{decision}", "evidence_count": 1}}'})


async def test_k8_a_rejected_lab_is_never_billed(client, operator_key, make_member_key, owner_conn, network):
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    lab = await make_member_key("LAB", "Rejected Lab – TEST ONLY")
    # as members.service.decide_member REJECT leaves it: REJECTED, verified_at set, the decision audited
    await owner_conn.execute(text("UPDATE members SET verification_status = 'REJECTED', verified_at = now() "
                                  "WHERE id = :i"), {"i": lab.member_id})
    await _decision(owner_conn, lab.member_id, "REJECT")
    await sweep()
    assert (await owner_conn.execute(text("SELECT count(*) FROM lab_billing_accounts WHERE lab_member_id = :l"),
                                     {"l": lab.member_id})).scalar_one() == 0
    r = await client.post(f"/api/v1/admin/billing/labs/{lab.member_id}/plan",
                          json={"plan": "STANDARD", "effective_from": f"{month:%Y-%m}", "reason": "test"},
                          headers={**OP(operator_key), "Idempotency-Key": "k8-plan-1"})
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "LAB_NOT_APPROVED")
    await _issue(client, operator_key, month)
    assert (await owner_conn.execute(text("SELECT count(*) FROM statements WHERE lab_member_id = :l"),
                                     {"l": lab.member_id})).scalar_one() == 0


async def test_k8_billing_starts_in_the_month_of_the_first_approval_decision(make_member_key, owner_conn):
    from app.billing.money import next_month
    month = await current_india_month(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn)
    await _decision(owner_conn, lab.member_id, "APPROVE")
    # a later re-approval (after a re-verification) moved verified_at on; the account is created only afterwards
    await owner_conn.execute(text("UPDATE members SET verified_at = now() + interval '40 days' WHERE id = :l"),
                             {"l": lab.member_id})
    await sweep()
    start = (await owner_conn.execute(text("SELECT billing_start_month FROM lab_billing_accounts WHERE "
                                           "lab_member_id = :l"), {"l": lab.member_id})).scalar_one()
    assert start == month and start < next_month(month)


async def test_k8_reconcile_reports_completions_before_the_start_month(client, operator_key, make_member_key,
                                                                       owner_conn, network):
    from app.billing import statements, usage
    from app.billing.money import next_month
    from app.db import SessionLocal
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w, order_id = await completed_order(client, make_member_key, owner_conn, phone="+919812311401")
    await owner_conn.execute(text("INSERT INTO lab_billing_accounts (lab_member_id, billing_start_month) VALUES "
                                  "(:l, :m)"), {"l": w.near.member_id, "m": next_month(month)})
    await sweep()
    async with SessionLocal() as s:
        check = await usage.reconcile(s, w.near.member_id)
    assert check.unbilled == [uuid.UUID(order_id)] and not check.ok
    await allow_future_months(owner_conn)        # review round 2 (L-5): the test database issues a later month
    out = await statements.issue_through(SessionLocal, through=next_month(month), lab_id=w.near.member_id,
                                         caller_or_actor=_actor(), today=next_month(next_month(month)))
    assert [(r.month, r.error) for r in out] == [(next_month(month), None)]       # usage before approval is free


# =========================================================================== K-10: guards pinned by tests


async def test_k10_t2_a_usage_row_inserted_during_issue_waits_and_rolls_forward(client, operator_key, make_member_key,
                                                                                owner_conn, network):
    from app.billing import statements
    from app.billing.money import next_month
    from app.db import SessionLocal
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w, order_id = await completed_order(client, make_member_key, owner_conn)
    report_id = (await owner_conn.execute(text("SELECT id FROM order_reports WHERE order_id = :o"),
                                          {"o": order_id})).scalar_one()
    await sweep()
    lab = w.near.member_id
    a = SessionLocal()
    await a.begin()
    await statements._issue_one(a, lab, month, _actor())                  # the statement exists, not committed

    async def insert_row():
        async with SessionLocal() as b, b.begin():             # the service role, writing the ledger directly
            await b.execute(text("INSERT INTO usage_events (lab_member_id, usage_type, order_id, report_id, "
                                 "occurred_at) VALUES (:l, 'REPORT_PUBLISHED_TO_ABHA', :o, :r, now())"),
                            {"l": lab, "o": order_id, "r": report_id})
    task = asyncio.create_task(insert_row())
    await asyncio.sleep(0.7)
    blocked = not task.done()
    await a.commit()
    await a.close()
    await asyncio.wait_for(task, 10)
    row = (await owner_conn.execute(text("SELECT billing_month, late FROM usage_events WHERE usage_type = "
                                         "'REPORT_PUBLISHED_TO_ABHA'"))).one()
    assert blocked and (row.billing_month, row.late) == (next_month(month), True)


async def test_k10_m11_a_reversal_after_a_partial_waiver_is_capped_pro_rata(client, operator_key, make_member_key,
                                                                            owner_conn, network):
    from app.billing import statements
    from app.billing.money import next_month
    from app.db import SessionLocal
    from tests.test_plan04b_round2 import _np, _withdraw
    month = await current_india_month(owner_conn)
    await price_list(owner_conn, order_completed=10_000)            # ₹100 per completion, no plan fee
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone="+919812311501")
    rep = await add_report(client, H(w.near), order_id, ALL)
    await completed_order(client, make_member_key, owner_conn, world=w, phone="+919812311502")
    await sweep()
    sid = _of(await _issue(client, operator_key, month, lab_id=w.near.member_id), w.near.member_id)[0]["statement_id"]
    total = (await owner_conn.execute(text("SELECT total_paise FROM statements WHERE id = :s"), {"s": sid})).scalar_one()
    assert total == 23_600
    r = await client.post(f"/api/v1/admin/billing/statements/{sid}/waive",
                          json={"amount_paise": total - 5_000, "reason": "GOODWILL"},
                          headers={**OP(operator_key), "Idempotency-Key": "k10-m11-waive"})
    assert r.status_code == 201, r.text
    assert (r.json()["taxable_paise"], r.json()["cgst_paise"], r.json()["sgst_paise"], r.json()["total_paise"]) == (
        15_762, 1_419, 1_419, 18_600)
    await _withdraw(client, H(w.near), order_id, rep["id"])
    for code in ALL:
        await _np(client, H(w.near), order_id, code)
    await sweep()
    await allow_future_months(owner_conn)        # review round 2 (L-5): the test database issues a later month
    await statements.issue_through(SessionLocal, through=next_month(month), lab_id=w.near.member_id,
                                   caller_or_actor=_actor(), today=next_month(next_month(month)))
    notes = (await owner_conn.execute(text("SELECT kind::text, taxable_paise, cgst_paise, sgst_paise, igst_paise, "
                                           "total_paise FROM credit_notes ORDER BY issued_at"))).all()
    assert [tuple(n) for n in notes] == [("WAIVER", 15_762, 1_419, 1_419, 0, 18_600),
                                         ("USAGE_REVERSAL", 4_238, 381, 381, 0, 5_000)]
    assert sum(n.total_paise for n in notes) == total                      # never more than the invoice
    credited = (await owner_conn.execute(text("SELECT unit_paise FROM statement_usage WHERE credit_note_id IS NOT NULL"))
                ).scalars().all()
    assert credited == [-4_238]                                             # data M-2: the capped amount


async def _two_invoices(client, operator_key, make_member_key, owner_conn, network, monkeypatch, *, phone=None):
    """₹10.00 (last month) and ₹20.00 (this month), plain invoices (unregistered network), issued the same day."""
    from app.billing import statements
    from app.billing.money import month_start_utc, previous_month
    from app.db import SessionLocal
    from tests.test_plan04b_round2 import _set_contact_phone
    monkeypatch.setattr(network, "NETWORK_GSTIN", None)
    month = await current_india_month(owner_conn)
    earlier = previous_month(month)
    await price_list(owner_conn, effective_from=earlier, standard=1_000)
    await price_list(owner_conn, effective_from=month, standard=2_000)
    lab = await approved_lab(make_member_key, owner_conn)
    # review round 2 (security M-1): billing starts only from the APPROVE decision record
    await approve_at(owner_conn, lab.member_id, month_start_utc(earlier) + timedelta(days=1))
    await _assign(owner_conn, lab.member_id, "STANDARD", earlier)
    if phone:
        await _set_contact_phone(owner_conn, lab.member_id, phone)
    out = await statements.issue_through(SessionLocal, through=month, allow_open_month=True, lab_id=lab.member_id,
                                         caller_or_actor=_actor())
    first, second = (r.statement_id for r in out)
    issued = (await owner_conn.execute(text("SELECT issued_on FROM statements WHERE id = :s"), {"s": first})
              ).scalar_one()
    return lab, first, second, issued


async def test_k10_m20_money_is_applied_oldest_first(client, operator_key, make_member_key, owner_conn, network,
                                                     monkeypatch):
    from app.billing import dues
    from app.db import SessionLocal
    lab, first, second, issued = await _two_invoices(client, operator_key, make_member_key, owner_conn, network,
                                                     monkeypatch)
    await _pay(client, operator_key, lab.member_id, 2_500, "NEFT-FIFO-2500", issued)
    async with SessionLocal() as s:
        unpaid = [(i.id, u) for i, u in await dues.unpaid_by_invoice(s, lab.member_id)]
        owed = await dues.dues_for(s, lab.member_id, today=issued)
    assert unpaid == [(first, 0), (second, 500)]            # newest-first would leave the OLDER one part-paid
    assert (owed.balance_paise, owed.oldest_unpaid_statement_id) == (500, second)


async def test_k10_m22_one_overdue_and_one_past_grace_text_per_lab(client, operator_key, make_member_key, owner_conn,
                                                                   network, monkeypatch):
    from app.billing import dues
    from app.db import SessionLocal
    phone = "+919812311601"
    _lab, first, second, issued = await _two_invoices(client, operator_key, make_member_key, owner_conn, network,
                                                      monkeypatch, phone=phone)
    for days in (50, 50):
        async with SessionLocal() as s, s.begin():
            await dues.send_due_reminders(s, today=issued + timedelta(days=days))
    rows = (await owner_conn.execute(text("SELECT statement_id, kind::text, message_id FROM billing_reminders WHERE "
                                          "kind <> 'STATEMENT_ISSUED'"))).all()
    # review round 2 (L-2): both invoices are past grace on day 50 — ONE past-grace text names both (and marks each
    # invoice overdue and past grace); never an overdue text in the same pass for the same stage
    assert sorted((r[0], r[1]) for r in rows) == sorted([(first, "OVERDUE"), (first, "PAST_GRACE"),
                                                         (second, "OVERDUE"), (second, "PAST_GRACE")])
    assert len({r[2] for r in rows}) == 1
    texts = [(t, b) for t, b in await messages_to(phone) if t != "BILLING_STATEMENT_ISSUED"]
    assert [t for t, _b in texts] == ["BILLING_PAST_GRACE"]
    assert all("₹30.00" in b for _t, b in texts)              # one text covering both unpaid invoices


async def test_k10_m26_a_month_after_the_next_unbilled_one_is_refused(make_member_key, owner_conn, network):
    from app.billing import statements
    from app.billing.money import next_month
    from app.db import SessionLocal
    month = await current_india_month(owner_conn)
    await price_list(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn)
    async with SessionLocal() as s, s.begin():
        with pytest.raises(statements.DraftError) as refused:
            await statements._issue_one(s, lab.member_id, next_month(month), _actor())
    assert refused.value.code == "MONTH_OUT_OF_ORDER"


async def test_k10_m04_the_first_lab_is_billed_when_both_complete_before_one_sweep(client, make_member_key,
                                                                                   owner_conn):
    from tests.test_patient_links import open_order
    from tests.test_plan04b_round2 import _withdraw
    phone = "+919812311701"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    rep = await add_report(client, H(w.near), order_id, ALL)
    await _withdraw(client, H(w.near), order_id, rep["id"])
    await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                      headers=H(w.near))
    await client.post(f"/api/v1/lab/orders/{order_id}/release", json={"reason": "TEST_NOT_AVAILABLE"},
                      headers=H(w.near))
    patient = await open_order(client, phone)
    assert (await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.mid.member_id)},
                              headers=patient)).status_code == 200
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{order_id}/{step}", headers=H(w.mid))).status_code == 200
    await add_report(client, H(w.mid), order_id, ALL)
    await sweep()                                              # the first sweep sees both completions
    labs = (await owner_conn.execute(text("SELECT lab_member_id FROM usage_events WHERE usage_type = "
                                          "'ORDER_COMPLETED'"))).scalars().all()
    assert labs == [w.near.member_id]


async def test_data_m8_two_labs_completing_before_one_sweep_are_each_billed(client, make_member_key, owner_conn):
    w, near_order = await completed_order(client, make_member_key, owner_conn, phone="+919812311801")
    mid_order = await _complete_at(client, w, w.mid, "+919812311802")
    counts = await sweep()
    assert counts["ORDER_COMPLETED"] == 2
    rows = dict((await owner_conn.execute(text("SELECT order_id::text, lab_member_id FROM usage_events WHERE "
                                               "usage_type = 'ORDER_COMPLETED'"))).all())
    assert rows == {near_order: w.near.member_id, mid_order: w.mid.member_id}


# =========================================================================== security minors


async def test_sec_m1_webhook_delivery_states_are_guarded(client, make_member_key, owner_conn, db_session):
    from tests.test_webhook_replay import _ehr_world, _order, _rows
    from tests.test_webhooks import new_secret, set_webhook
    w, ehr = await _ehr_world(client, make_member_key, owner_conn)
    await set_webhook(owner_conn, ehr.member_id, "http://127.0.0.1:9/hook")
    await new_secret(client, ehr)
    await _order(client, w, ehr, phone="+919812311901")
    await _order(client, w, ehr, phone="+919812311902")
    await _order(client, w, ehr, phone="+919812311903")
    one, two, three = await _rows(owner_conn, ehr.member_id)
    await owner_conn.execute(text("UPDATE webhook_deliveries SET status = 'DELIVERED', delivered_at = now() "
                                  "WHERE id = :d"), {"d": one.id})
    await _raises(db_session, "UPDATE webhook_deliveries SET status = 'PENDING', available_at = now() WHERE id = :d",
                  {"d": one.id}, name="a DELIVERED delivery is final")
    await owner_conn.execute(text("UPDATE webhook_deliveries SET attempts = 14 WHERE id = :d"), {"d": two.id})
    await _raises(db_session, "UPDATE webhook_deliveries SET attempts = 0 WHERE id = :d", {"d": two.id},
                  name="attempts only go down with a replay")
    await owner_conn.execute(text("UPDATE webhook_deliveries SET status = 'FAILED', attempts = 15 WHERE id = :d"),
                             {"d": three.id})
    await _raises(db_session, "UPDATE webhook_deliveries SET status = 'DELIVERED', delivered_at = now() WHERE id = :d",
                  {"d": three.id}, name="a FAILED delivery is never marked delivered")
    await _raises(db_session, "UPDATE webhook_deliveries SET payload = '{}'::jsonb WHERE id = :d", {"d": two.id},
                  name="permission denied")
    await db_session.execute(text("UPDATE webhook_deliveries SET attempts = attempts + 1 WHERE id = :d"),
                             {"d": two.id})                        # what the dispatcher does stays allowed


async def test_sec_m2_a_payment_reference_holds_no_phone_or_aadhaar_shaped_number(client, operator_key,
                                                                                   make_member_key, owner_conn):
    lab = await approved_lab(make_member_key, owner_conn)
    url = f"/api/v1/admin/billing/labs/{lab.member_id}/payments"
    # review round 2 (L-6): a 12-digit run is a normal UPI / bank reference; it is refused for a TDS certificate only
    for method, ref in (("TDS_DEDUCTED", "412345678901"), ("TDS_DEDUCTED", "UTR412345678901"), ("UPI", "9876543210")):
        r = await client.post(url, json={"amount_paise": 100, "method": method, "reference": ref,
                                         "received_on": "2026-11-02"}, headers=OP(operator_key))
        assert (r.status_code, r.json()["detail"]["code"], r.json()["detail"]["field"]) == (
            422, "IDENTIFIER_IN_TEXT", "reference"), ref
    r = await client.post(url, json={"amount_paise": 100, "method": "UPI", "reference": "UPI/4123-4567-8901",
                                     "received_on": "2026-11-02"}, headers=OP(operator_key))
    assert r.status_code == 201, r.text
    assert (await owner_conn.execute(text("SELECT count(*) FROM payments"))).scalar_one() == 1


async def test_sec_m4_only_a_lab_admin_session_or_the_operator_changes_the_gstin(client, operator_key,
                                                                                  make_member_key, owner_conn):
    lab = await approved_lab(make_member_key, owner_conn)
    admin = await lab_staff(client, lab.member_id, role="LAB_ADMIN")
    url = "/api/v1/lab/billing/profile"
    r = await client.put(url, json={"gstin": "29ABCDE1234F1ZW"}, headers=H(lab))
    assert (r.status_code, r.json()["detail"]["code"]) == (403, "LAB_ADMIN_SESSION_REQUIRED")
    assert (await client.put(url, json={"gstin": "29ABCDE1234F1ZW"}, headers=admin)).status_code == 200
    op = await client.put(f"/api/v1/admin/billing/labs/{lab.member_id}/profile", json={"gstin": None},
                          headers=OP(operator_key))
    assert op.status_code == 200 and op.json()["gstin"] is None
    bad = await client.put(f"/api/v1/admin/billing/labs/{lab.member_id}/profile", json={"gstin": "33ABCDE1234F1Z7"},
                           headers=OP(operator_key))
    assert (bad.status_code, bad.json()["detail"]["code"]) == (422, "GSTIN_STATE_MISMATCH")
    audit = (await owner_conn.execute(text("SELECT actor_type, detail FROM audit_events WHERE action = "
                                           "'billing.profile_changed' ORDER BY occurred_at"))).all()
    assert [(a, d) for a, d in audit] == [("DASHBOARD_USER", {"gstin_set": True}), ("API_KEY", {"gstin_set": False})]


async def test_sec_m5_the_gstin_state_is_checked_again_at_issue(client, operator_key, make_member_key, owner_conn,
                                                                network):
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn)
    await _assign(owner_conn, lab.member_id, "STANDARD", month)
    await _gstin(owner_conn, lab.member_id, "29ABCDE1234F1ZW")
    await owner_conn.execute(text("UPDATE members SET state = 'TN' WHERE id = :l"), {"l": lab.member_id})
    [result] = _of(await _issue(client, operator_key, month, lab_id=lab.member_id), lab.member_id)
    assert (result["error"], result["statement_id"]) == ("GSTIN_STATE_MISMATCH", None)


async def test_sec_m6_a_lab_suspension_records_its_billing_stage(client, operator_key, make_member_key, owner_conn,
                                                                 network, monkeypatch):
    from app.billing import dues
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    monkeypatch.setattr(dues, "_clock_today", _fixed(s.issued_on + timedelta(days=16)))
    assert (await _suspend(client, operator_key, w.near.member_id, "COMPLAINT")).status_code == 200
    detail = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'member.suspended'"))
              ).scalar_one()
    assert detail == {"reason": "COMPLAINT", "billing_stage": "OVERDUE"}


async def test_sec_m7_assigning_a_plan_needs_an_idempotency_key(client, operator_key, make_member_key, owner_conn):
    month = await current_india_month(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn)
    url = f"/api/v1/admin/billing/labs/{lab.member_id}/plan"
    payload = {"plan": "STANDARD", "effective_from": f"{month:%Y-%m}", "reason": "test"}
    r = await client.post(url, json=payload, headers=OP(operator_key))
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "IDEMPOTENCY_KEY_REQUIRED")
    first = await client.post(url, json=payload, headers={**OP(operator_key), "Idempotency-Key": "m7-plan-1"})
    again = await client.post(url, json=payload, headers={**OP(operator_key), "Idempotency-Key": "m7-plan-1"})
    assert first.status_code == again.status_code == 201
    assert first.json()["assignment_id"] == again.json()["assignment_id"]
    assert (await owner_conn.execute(text("SELECT count(*) FROM lab_plan_assignments"))).scalar_one() == 1


# =========================================================================== spec minors


async def test_spec_m1_the_lab_sees_its_prices_next_plan_credit_tax_and_reversal_reason(client, operator_key,
                                                                                         make_member_key, owner_conn,
                                                                                         network):
    from app.billing.money import next_month
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    month = await current_india_month(owner_conn)
    await _assign(owner_conn, w.near.member_id, "API", next_month(month))
    waived = await client.post(f"/api/v1/admin/billing/statements/{s.id}/waive",
                               json={"amount_paise": 2_000, "reason": "GOODWILL"},
                               headers={**OP(operator_key), "Idempotency-Key": "spec-m1-waive"})
    assert waived.status_code == 201
    paid = await _pay(client, operator_key, w.near.member_id, 1_000, "UPI-SPEC-M1", s.issued_on)
    rev = await client.post(f"/api/v1/admin/billing/payments/{paid['payment_id']}/reverse", json={"reason": "BOUNCED"},
                            headers={**OP(operator_key), "Idempotency-Key": "spec-m1-rev"})
    assert rev.status_code == 201
    summary = (await client.get("/api/v1/lab/billing/summary", headers=H(w.near))).json()
    assert (summary["plan_monthly_paise"], summary["order_fee_paise"]) == (99_900, 1_000)
    assert (summary["next_billing_plan"], summary["next_billing_plan_from"]) == ("API", f"{next_month(month):%Y-%m}")
    statement = (await client.get(f"/api/v1/lab/billing/statements/{s.id}", headers=H(w.near))).json()
    [note] = statement["credit_notes"]
    w_out = waived.json()
    assert (note["taxable_paise"], note["cgst_paise"], note["sgst_paise"], note["igst_paise"]) == (
        w_out["taxable_paise"], w_out["cgst_paise"], w_out["sgst_paise"], w_out["igst_paise"])
    payments = {p["payment_kind"]: p for p in (await client.get("/api/v1/lab/billing/payments",
                                                                headers=H(w.near))).json()["items"]}
    assert (payments["REVERSAL"]["reversal_reason"], payments["REVERSAL"]["reverses_payment_id"]) == (
        "BOUNCED", paid["payment_id"])
    assert (payments["PAYMENT"]["reversal_reason"], payments["PAYMENT"]["reverses_payment_id"]) == (None, None)


def test_spec_m2_reminder_texts_follow_the_suspension_switch():
    from app.messaging import templates
    issued = templates.billing_statement_issued("N", "November 2026", "₹1.00", "13 Dec 2026")
    # review round 3 (spec M-7): with no support contact set, the text says "contact the network team" — never an API
    assert "dashboard" not in issued and "API" not in issued and "contact the network team" in issued
    off = templates.billing_past_grace("N", "₹1.00", "November 2026", 30, suspension_possible=False)
    on = templates.billing_past_grace("N", "₹1.00", "November 2026", 30, suspension_possible=True)
    assert "listing are not affected" in off
    assert "listing" not in on and "may stop new orders" in on
    assert "not affected" in templates.billing_overdue("N", "₹1.00", "November 2026", "13 Dec 2026",
                                                       suspension_possible=False)
    assert "listing" not in templates.billing_overdue("N", "₹1.00", "November 2026", "13 Dec 2026",
                                                      suspension_possible=True)


async def test_spec_m2_the_past_grace_text_follows_the_switch_when_sent(client, operator_key, make_member_key,
                                                                        owner_conn, network, monkeypatch):
    from app.billing import dues
    from app.db import SessionLocal
    monkeypatch.setattr(network, "BILLING_NON_PAYMENT_SUSPENSION_ALLOWED", True)
    _w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    async with SessionLocal() as session, session.begin():
        await dues.send_due_reminders(session, today=s.issued_on + timedelta(days=50))
    texts = dict(await messages_to(LAB_PHONE))
    assert "listing" not in texts["BILLING_PAST_GRACE"] and "may stop new orders" in texts["BILLING_PAST_GRACE"]


async def test_spec_m4_the_invoice_shows_the_state_code_and_no_reverse_charge(client, operator_key, make_member_key,
                                                                              owner_conn, network):
    _w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    out = (await client.get(f"/api/v1/admin/billing/statements/{s.id}", headers=OP(operator_key))).json()
    assert (out["place_of_supply_state"], out["place_of_supply_code"], out["reverse_charge"]) == ("KA", "29", False)


async def test_spec_m6_the_replay_limit_says_what_is_true(client, make_member_key, owner_conn):
    from tests.test_webhook_replay import BASE, _ehr_world, _fail, _order, _rows
    from tests.test_webhooks import new_secret, set_webhook
    w, ehr = await _ehr_world(client, make_member_key, owner_conn)
    await set_webhook(owner_conn, ehr.member_id, "http://127.0.0.1:9/hook")
    await new_secret(client, ehr)
    await _order(client, w, ehr, phone="+919812312001")
    [row] = await _rows(owner_conn, ehr.member_id)
    for _ in range(3):
        await _fail(owner_conn, row.id)
        assert (await client.post(f"{BASE}/{row.id}/replay", headers=H(ehr))).status_code == 200
    await _fail(owner_conn, row.id)
    r = await client.post(f"{BASE}/{row.id}/replay", headers=H(ehr))
    assert r.json()["detail"]["code"] == "REPLAY_LIMIT"
    message = r.json()["detail"]["message"]
    assert "ask the network" not in message and "read the order" in message


# =========================================================================== data minors


async def test_data_m1_a_waiver_has_equal_cgst_and_sgst(client, operator_key, make_member_key, owner_conn, network):
    _w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    r = await client.post(f"/api/v1/admin/billing/statements/{s.id}/waive", json={"amount_paise": 2_000,
                                                                                   "reason": "GOODWILL"},
                          headers={**OP(operator_key), "Idempotency-Key": "data-m1-waive"})
    assert r.status_code == 201, r.text
    out = r.json()
    assert (out["taxable_paise"], out["cgst_paise"], out["sgst_paise"], out["igst_paise"], out["total_paise"]) == (
        1_694, 152, 152, 0, 1_998)                       # the largest equal-head note that fits in ₹20.00


async def test_data_m4_a_completion_between_sweep_and_reconcile_does_not_fail_the_statement(
        client, operator_key, make_member_key, owner_conn, network, monkeypatch):
    from app.billing import usage
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w, _o = await completed_order(client, make_member_key, owner_conn, phone="+919812312101")
    real = usage.reconcile
    calls = {"n": 0}

    async def reconcile_with_a_late_completion(db, lab_id):
        calls["n"] += 1
        if calls["n"] == 1:                               # a completion commits right after the issue's sweep
            await completed_order(client, make_member_key, owner_conn, world=w, phone="+919812312102")
        return await real(db, lab_id)
    monkeypatch.setattr(usage, "reconcile", reconcile_with_a_late_completion)
    [result] = _of(await _issue(client, operator_key, month, lab_id=w.near.member_id), w.near.member_id)
    assert result["error"] is None and result["statement_id"] is not None
    line = (await owner_conn.execute(text("SELECT l.quantity FROM statement_lines l WHERE l.statement_id = :s AND "
                                          "l.item = 'ORDER_COMPLETED'"), {"s": result["statement_id"]})).scalar_one()
    assert line == 2


async def test_data_m5_a_downgrade_below_billing_refuses_while_a_lab_has_a_gstin(make_member_key, owner_conn):
    import os
    import subprocess
    import sys

    from app.db import dispose_engines
    from tests.conftest import TEST_MIGRATION_DATABASE_URL
    from tests.test_billing_schema import BACKEND
    lab = await approved_lab(make_member_key, owner_conn)
    await _gstin(owner_conn, lab.member_id, "29ABCDE1234F1ZW")
    version = (await owner_conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
    await dispose_engines()
    env = {**os.environ, "MIGRATION_DATABASE_URL": TEST_MIGRATION_DATABASE_URL}
    run = lambda *a: subprocess.run([sys.executable, "-m", "alembic", *a], cwd=str(BACKEND), env=env,  # noqa: E731
                                    capture_output=True, text=True, timeout=300)
    try:
        down = run("downgrade", "0051_family_round3")
        assert down.returncode != 0 and "GSTIN" in down.stderr and "Nothing was downgraded" in down.stderr
        assert (await owner_conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one() == version
        assert (await owner_conn.execute(text("SELECT count(*) FROM lab_billing_accounts WHERE gstin IS NOT NULL"))
                ).scalar_one() == 1
    finally:
        up = run("upgrade", "head")
        await dispose_engines()
        assert up.returncode == 0, up.stderr[-800:]


async def test_data_m6_a_month_before_the_first_price_list_is_priced_at_the_earliest(client, operator_key,
                                                                                     make_member_key, owner_conn,
                                                                                     network):
    from app.billing import statements
    from app.billing.money import month_start_utc, previous_month
    from app.db import SessionLocal
    month = await current_india_month(owner_conn)
    version = await price_list(owner_conn, effective_from=month)
    lab = await approved_lab(make_member_key, owner_conn)
    await approve_at(owner_conn, lab.member_id, month_start_utc(previous_month(month)) + timedelta(days=2))
    out = await statements.issue_through(SessionLocal, through=month, allow_open_month=True, lab_id=lab.member_id,
                                         caller_or_actor=_actor())
    assert [(r.month, r.error) for r in out] == [(previous_month(month), None), (month, None)]
    versions = (await owner_conn.execute(text("SELECT price_list_version FROM statements ORDER BY billing_month"))
                ).scalars().all()
    assert versions == [version, version]


async def test_data_m6_a_fee_switched_off_later_is_re_priced_at_zero_by_the_operator(client, operator_key,
                                                                                     make_member_key, owner_conn,
                                                                                     network, monkeypatch):
    month = await current_india_month(owner_conn)
    await price_list(owner_conn, order_completed=1_000)                # priced with the fee while it was allowed
    w, _o = await completed_order(client, make_member_key, owner_conn, phone="+919812312201")
    monkeypatch.setattr(network, "BILLING_PER_ORDER_FEE_ALLOWED", False)  # then the lawyer said no
    [refused] = _of(await _issue(client, operator_key, month, lab_id=w.near.member_id), w.near.member_id)
    assert refused["error"] == "PER_ORDER_FEE_NOT_ALLOWED"
    r = await client.post("/api/v1/admin/billing/statements/issue", json={
        "through": f"{month:%Y-%m}", "allow_open_month": True, "order_fee_zero": True}, headers=OP(operator_key))
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "LAB_REQUIRED")
    r = await client.post("/api/v1/admin/billing/statements/issue", json={
        "through": f"{month:%Y-%m}", "allow_open_month": True, "order_fee_zero": True,
        "lab_id": str(w.near.member_id)}, headers=OP(operator_key))
    assert r.status_code == 200, r.text
    [done] = _of(r.json(), w.near.member_id)
    assert done["error"] is None
    line = (await owner_conn.execute(text("SELECT quantity, unit_paise FROM statement_lines WHERE statement_id = :s AND "
                                          "item = 'ORDER_COMPLETED'"), {"s": done["statement_id"]})).one()
    assert tuple(line) == (1, 0)
    audit = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'billing.order_fee_zeroed'"))
             ).scalars().all()
    assert audit == [{"lab_id": str(w.near.member_id), "billing_month": f"{month:%Y-%m}",
                      "statement_id": done["statement_id"]}]


# =========================================================================== owner-question rulings


async def test_ruling_a_waiver_on_a_paid_invoice_is_refused(client, operator_key, make_member_key, owner_conn,
                                                            network):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    await _pay(client, operator_key, w.near.member_id, 120_000, "UPI-PAID-PART", s.issued_on)
    url = f"/api/v1/admin/billing/statements/{s.id}/waive"
    r = await client.post(url, json={"amount_paise": 300, "reason": "GOODWILL"},
                          headers={**OP(operator_key), "Idempotency-Key": "paid-waive-1"})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "WAIVER_TOO_LARGE")     # only ₹2.42 is unpaid
    await _pay(client, operator_key, w.near.member_id, 242, "UPI-PAID-REST", s.issued_on)
    r = await client.post(url, json={"amount_paise": 100, "reason": "GOODWILL"},
                          headers={**OP(operator_key), "Idempotency-Key": "paid-waive-2"})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "INVOICE_PAID")
    assert (await owner_conn.execute(text("SELECT count(*) FROM credit_notes"))).scalar_one() == 0


async def test_ruling_tds_deducted_is_recorded_as_a_payment(client, operator_key, make_member_key, owner_conn,
                                                            network):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    r = await client.post(f"/api/v1/admin/billing/labs/{w.near.member_id}/payments",
                          json={"amount_paise": 2_405, "method": "TDS_DEDUCTED", "reference": "TDS-CERT-2026-Q3",
                                "received_on": s.issued_on.isoformat(), "tds_financial_year": "2026-27",
                                "tds_quarter": 3}, headers=OP(operator_key))
    assert r.status_code == 201, r.text
    assert (r.json()["method"], r.json()["amount_paise"]) == ("TDS_DEDUCTED", 2_405)
    bad = await client.post(f"/api/v1/admin/billing/labs/{w.near.member_id}/payments",
                            json={"amount_paise": 2_405, "method": "TDS_DEDUCTED", "reference": "TDS-412345678901",
                                  "received_on": s.issued_on.isoformat(), "tds_financial_year": "2026-27",
                                  "tds_quarter": 3}, headers=OP(operator_key))
    assert (bad.status_code, bad.json()["detail"]["code"]) == (422, "IDENTIFIER_IN_TEXT")


# =========================================================================== guards added while mutation-testing the fixes


async def test_k3_the_non_payment_gate_runs_under_the_billing_lock(client, operator_key, make_member_key, owner_conn,
                                                                   network, monkeypatch):
    """Any holder of the billing lock (a reminder pass, an issue, a waiver) is waited for — not only a payment, which
    the member row's key-share lock already serialised (round-1 RED log)."""
    from app.billing import dues
    from app.billing.plans import take_billing_lock
    from app.db import SessionLocal
    monkeypatch.setattr(network, "BILLING_NON_PAYMENT_SUSPENSION_ALLOWED", True)
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    monkeypatch.setattr(dues, "_clock_today", _fixed(s.issued_on + timedelta(days=46)))
    a = SessionLocal()
    try:
        await a.begin()
        await take_billing_lock(a)
        task = asyncio.create_task(_suspend(client, operator_key, w.near.member_id, "NON_PAYMENT"))
        await asyncio.sleep(0.8)
        blocked = not task.done()
        await a.commit()
    finally:
        await a.close()
    r = await asyncio.wait_for(task, 15)
    assert blocked and r.status_code == 200


async def test_k6_a_publication_names_the_root_report_of_its_order_and_lab(client, make_member_key, owner_conn,
                                                                          db_session):
    w, order_id = await completed_order(client, make_member_key, owner_conn)
    report_id = (await owner_conn.execute(text("SELECT id FROM order_reports WHERE order_id = :o"),
                                          {"o": order_id})).scalar_one()
    sql = ("INSERT INTO abha_publications (order_id, root_report_id, lab_member_id, published_at) VALUES "
           "(:o, :r, :l, now())")
    await _raises(db_session, sql, {"o": order_id, "r": report_id, "l": w.mid.member_id},
                  name="names the root report of its order and lab")
    await _raises(db_session, "UPDATE abha_publications SET published_at = now()", name="permission denied")


async def test_sec_m1_the_service_role_updates_only_the_delivery_columns(owner_conn):
    rows = (await owner_conn.execute(text(
        "SELECT column_name FROM information_schema.column_privileges WHERE grantee = 'network_app' AND "
        "privilege_type = 'UPDATE' AND table_name = 'webhook_deliveries' ORDER BY 1"))).scalars().all()
    assert rows == sorted(["status", "attempts", "available_at", "leased_until", "last_status_code", "last_error",
                           "last_attempt_at", "delivered_at", "replay_count"])


async def test_k1_a_queued_unavailable_event_never_moves_orders_of_a_lab_now_suspended_for_non_payment(
        client, operator_key, make_member_key, owner_conn, network, monkeypatch):
    """The handler's own guard (found by mutation R03): a COMPLAINT suspension queues lab.unavailable; the operator lifts
    it and suspends for NON_PAYMENT before the worker runs — the queued event must not move the patient's order."""
    from app.billing import dues
    monkeypatch.setattr(network, "BILLING_NON_PAYMENT_SUSPENSION_ALLOWED", True)
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    phone = "+919812312301"
    sent = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                            phone=phone))
    monkeypatch.setattr(dues, "_clock_today", _fixed(s.issued_on + timedelta(days=46)))
    assert (await _suspend(client, operator_key, w.near.member_id, "COMPLAINT")).status_code == 200
    assert (await client.post(f"/api/v1/admin/members/{w.near.member_id}/unsuspend",
                              headers=OP(operator_key))).status_code == 200
    assert (await _suspend(client, operator_key, w.near.member_id, "NON_PAYMENT")).status_code == 200
    await _drain()                                            # the COMPLAINT's event runs only now
    assert await _order_status(owner_conn, sent["id"]) == "SENT"
