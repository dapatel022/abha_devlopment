"""Plan 07 review round 2 (fix list `.superpowers/sdd/2026-11-28-plan-07-money/fix-r2.md`): L-1..L-8, the spec, security
and data minors — each test written before its fix (RED log: `round2-red.log`). Tests vary what round 1 held equal
(DONT-DO #87): several invoices with DIFFERENT due dates and amounts, several decisions, several price lists, two labs."""

from __future__ import annotations

import asyncio
import random
import re
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from tests.billing_helpers import (
    agree_abha,
    approve_at,
    approved_lab,
    completed_order,
    current_india_month,
    price_list,
    set_network,
    stagger_statements,
    sweep,
)
from tests.catalogue_helpers import OP, H
from tests.orders_helpers import body, key_headers, messages_to, place
from tests.test_billing_dues import LAB_PHONE, _fixed, _invoice, _pay
from tests.test_billing_round1 import _CREDIT, _actor, _drain, _order_status, _suspend
from tests.test_billing_schema import _raises
from tests.test_billing_statements import _assign, _issue, _of

BILLING_LOCK = 0x4F4E424C


@pytest.fixture
def network(monkeypatch):
    return set_network(monkeypatch)


async def _remind(today: date) -> None:
    from app.billing import dues
    from app.db import SessionLocal
    async with SessionLocal() as s:
        await dues.send_due_reminders(s, today=today)
        await s.commit()


async def _dues(lab_id, today: date):
    from app.billing import dues
    from app.db import SessionLocal
    async with SessionLocal() as s:
        return await dues.dues_for(s, lab_id, today=today)


async def _overdue_texts(phone: str) -> list[tuple[str, str]]:
    return [(t, b) for t, b in await messages_to(phone) if t in ("BILLING_OVERDUE", "BILLING_PAST_GRACE")]


async def _waive(client, operator_key, statement_id, amount, key):
    return await client.post(f"/api/v1/admin/billing/statements/{statement_id}/waive",
                             json={"amount_paise": amount, "reason": "GOODWILL"},
                             headers={**OP(operator_key), "Idempotency-Key": key})


async def _three_invoices(make_member_key, owner_conn, network, monkeypatch, *, phone=None):
    """A normal monthly cycle for ONE lab: plain invoices of ₹10.00 (two months ago), ₹20.00 (last month) and ₹40.00
    (this month), staggered as if each was issued on the 1st of the month after it: ``today`` (returned) is the day
    after the newest was issued — the oldest is past its grace, the middle one overdue, the newest not yet due."""
    from app.billing import statements
    from app.billing.money import month_start_utc, previous_month
    from app.db import SessionLocal
    from tests.test_plan04b_round2 import _set_contact_phone
    monkeypatch.setattr(network, "NETWORK_GSTIN", None)
    month = await current_india_month(owner_conn)
    months = [previous_month(previous_month(month)), previous_month(month), month]
    for m, standard in zip(months, (1_000, 2_000, 4_000), strict=True):
        await price_list(owner_conn, effective_from=m, standard=standard)
    lab = await approved_lab(make_member_key, owner_conn)
    await approve_at(owner_conn, lab.member_id, month_start_utc(months[0]) + timedelta(days=1))
    await _assign(owner_conn, lab.member_id, "STANDARD", months[0])
    if phone:
        await _set_contact_phone(owner_conn, lab.member_id, phone)
    out = await statements.issue_through(SessionLocal, through=month, allow_open_month=True, lab_id=lab.member_id,
                                         caller_or_actor=_actor())
    ids = [r.statement_id for r in out]
    assert len(ids) == 3 and all(r.error is None for r in out)
    today = (await owner_conn.execute(text("SELECT issued_on FROM statements WHERE id = :s"), {"s": ids[0]})
             ).scalar_one()
    terms = network.BILLING_PAYMENT_TERMS_DAYS
    await stagger_statements(owner_conn, {
        ids[0]: (today - timedelta(days=62), today - timedelta(days=62 - terms)),     # past grace on ``today``
        ids[1]: (today - timedelta(days=31), today - timedelta(days=31 - terms)),     # overdue on ``today``
        ids[2]: (today - timedelta(days=1), today - timedelta(days=1 - terms))})      # not yet due
    return lab, ids, today


# =========================================================================== L-1: a safety suspension is never blocked


async def _owing_lab_past_grace(client, operator_key, make_member_key, owner_conn, network, monkeypatch, phone):
    from app.billing import dues
    monkeypatch.setattr(network, "BILLING_NON_PAYMENT_SUSPENSION_ALLOWED", True)
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    sent = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                            phone=phone))
    monkeypatch.setattr(dues, "_clock_today", _fixed(s.issued_on + timedelta(days=46)))
    return w, s, sent


async def _reason(owner_conn, lab_id):
    return (await owner_conn.execute(text("SELECT suspension_reason::text FROM members WHERE id = :l"),
                                     {"l": lab_id})).scalar_one()


async def test_l1_a_complaint_replaces_a_non_payment_suspension_and_returns_the_orders(
        client, operator_key, make_member_key, owner_conn, network, monkeypatch):
    phone = "+919812321001"
    w, _s, sent = await _owing_lab_past_grace(client, operator_key, make_member_key, owner_conn, network, monkeypatch,
                                              phone)
    assert (await _suspend(client, operator_key, w.near.member_id, "NON_PAYMENT")).status_code == 200
    r = await _suspend(client, operator_key, w.near.member_id, "COMPLAINT")
    assert r.status_code == 200, r.text
    assert await _reason(owner_conn, w.near.member_id) == "COMPLAINT"
    refused = await client.post(f"/api/v1/lab/orders/{sent['id']}/accept", headers=H(w.near))
    assert (refused.status_code, refused.json()["detail"]["code"]) == (403, "MEMBER_SUSPENDED")
    await _drain()
    assert await _order_status(owner_conn, sent["id"]) == "AWAITING_PATIENT_CHOICE"
    assert [t for t, _b in await messages_to(phone)][-1] == "ORDER_CHOOSE_AGAIN"
    audit = (await owner_conn.execute(text(
        "SELECT action, detail, actor_user_id FROM audit_events WHERE member_id = :l AND action LIKE 'member.susp%' "
        "ORDER BY occurred_at"), {"l": w.near.member_id})).all()
    assert [a.action for a in audit] == ["member.suspended", "member.suspension_reason_changed"]
    assert audit[1].detail == {"from_reason": "NON_PAYMENT", "reason": "COMPLAINT", "billing_stage": "PAST_GRACE"}
    assert audit[1].actor_user_id                                     # the operator who changed it


async def test_l1_non_payment_never_replaces_a_safety_reason(client, operator_key, make_member_key, owner_conn,
                                                             network, monkeypatch):
    w, _s, _sent = await _owing_lab_past_grace(client, operator_key, make_member_key, owner_conn, network, monkeypatch,
                                               "+919812321002")
    assert (await _suspend(client, operator_key, w.near.member_id, "REGISTRATION_LAPSED")).status_code == 200
    r = await _suspend(client, operator_key, w.near.member_id, "NON_PAYMENT")
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "ALREADY_SUSPENDED")
    assert "REGISTRATION_LAPSED" in r.json()["detail"]["message"]
    assert await _reason(owner_conn, w.near.member_id) == "REGISTRATION_LAPSED"


async def test_l1_paying_the_debt_never_lifts_a_safety_suspension(client, operator_key, make_member_key, owner_conn,
                                                                  network, monkeypatch):
    w, s, _sent = await _owing_lab_past_grace(client, operator_key, make_member_key, owner_conn, network, monkeypatch,
                                              "+919812321003")
    assert (await _suspend(client, operator_key, w.near.member_id, "NON_PAYMENT")).status_code == 200
    assert (await _suspend(client, operator_key, w.near.member_id, "COMPLAINT")).status_code == 200
    await _pay(client, operator_key, w.near.member_id, 120_242, "UPI-L1-PAID", s.issued_on)
    await _remind(s.issued_on + timedelta(days=47))
    await sweep()
    await _drain()
    row = (await owner_conn.execute(text("SELECT suspended_at IS NOT NULL AS s, suspension_reason::text AS r FROM "
                                         "members WHERE id = :l"), {"l": w.near.member_id})).one()
    assert (row.s, row.r) == (True, "COMPLAINT")


# =========================================================================== L-2: overdue texts name only what is overdue


async def test_l2_one_text_names_the_past_grace_and_the_overdue_parts_never_what_is_not_due(
        client, make_member_key, owner_conn, network, monkeypatch):
    phone = "+919812321101"
    _lab, _ids, today = await _three_invoices(make_member_key, owner_conn, network, monkeypatch, phone=phone)
    await _remind(today)
    [(template, text_)] = await _overdue_texts(phone)            # ONE text in the pass, not one of each kind
    assert template == "BILLING_PAST_GRACE"
    assert "₹10.00" in text_ and "₹20.00" in text_                # past grace, and overdue
    assert not any(a in text_ for a in ("₹40.00", "₹70.00", "₹30.00", "₹60.00"))   # never the invoice not yet due
    await _remind(today)
    assert len(await _overdue_texts(phone)) == 1                  # nothing new: no stage changed
    await _remind(today + timedelta(days=15))                     # the middle one past grace, the newest overdue
    texts = await _overdue_texts(phone)
    assert len(texts) == 2
    later = texts[1][1]
    assert "₹30.00" in later and "₹40.00" in later and "₹70.00" not in later


async def test_l2_the_overdue_text_names_only_the_invoices_past_their_due_date(client, make_member_key, owner_conn,
                                                                               network, monkeypatch):
    phone = "+919812321102"
    _lab, _ids, today = await _three_invoices(make_member_key, owner_conn, network, monkeypatch, phone=phone)
    await _remind(today - timedelta(days=20))                     # only the oldest is past its due date
    [(template, text_)] = await _overdue_texts(phone)
    assert template == "BILLING_OVERDUE"
    assert "₹10.00" in text_ and not any(a in text_ for a in ("₹20.00", "₹30.00", "₹40.00", "₹70.00"))


# =========================================================================== L-3: a write-off of everything leaves nothing


def _unreachable(parity: int) -> int:
    """An unpaid amount (₹199.00–₹201.00, intra-state 18 %) that equal CGST/SGST cannot reach exactly."""
    from app.billing.money import tax_paise
    for amount in range(19_900, 20_101):
        taxable = amount * 10_000 // 11_800
        while taxable + 1 + 2 * tax_paise(taxable + 1, 900) <= amount:
            taxable += 1
        if taxable + 2 * tax_paise(taxable, 900) < amount and amount % 2 == parity:
            return amount
    raise AssertionError("no unreachable amount")


@pytest.mark.parametrize("parity", [0, 1])
async def test_l3_waiving_exactly_what_is_unpaid_leaves_nothing_owed(client, operator_key, make_member_key, owner_conn,
                                                                     network, parity):
    unpaid = _unreachable(parity)
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    await _pay(client, operator_key, w.near.member_id, 120_242 - unpaid, f"UPI-L3-{parity}", s.issued_on)
    r = await _waive(client, operator_key, s.id, unpaid, f"l3-waive-{parity}")
    assert r.status_code == 201, r.text
    note = r.json()
    assert note["total_paise"] == unpaid and note["cgst_paise"] == note["sgst_paise"]
    assert note["round_off_paise"] == unpaid - note["taxable_paise"] - note["cgst_paise"] - note["sgst_paise"]
    assert 1 <= note["round_off_paise"] <= 2
    owed = await _dues(w.near.member_id, s.issued_on + timedelta(days=50))
    assert (owed.balance_paise, owed.stage.value) == (0, "CLEAR")
    await _remind(s.issued_on + timedelta(days=50))
    assert await _overdue_texts(LAB_PHONE) == []


async def test_l3_a_balance_under_a_rupee_never_ages(client, operator_key, make_member_key, owner_conn, network,
                                                     monkeypatch):
    from app.billing import dues
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    await _pay(client, operator_key, w.near.member_id, 120_241, "UPI-L3-1P", s.issued_on)
    late = s.issued_on + timedelta(days=80)
    owed = await _dues(w.near.member_id, late)
    assert owed.balance_paise == 1 and owed.stage.value not in ("OVERDUE", "PAST_GRACE")
    await _remind(late)
    assert await _overdue_texts(LAB_PHONE) == []
    monkeypatch.setattr(network, "BILLING_NON_PAYMENT_SUSPENSION_ALLOWED", True)
    monkeypatch.setattr(dues, "_clock_today", _fixed(late))
    r = await _suspend(client, operator_key, w.near.member_id, "NON_PAYMENT")
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "NOT_PAST_GRACE")


# =========================================================================== data M-7: no credit note of a few paise


async def test_data_m7_a_waiver_leaving_under_a_rupee_folds_it_into_the_round_off(client, operator_key,
                                                                                  make_member_key, owner_conn,
                                                                                  network):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    await _pay(client, operator_key, w.near.member_id, 100_242, "UPI-M7-1", s.issued_on)     # ₹200.00 unpaid
    r = await _waive(client, operator_key, s.id, 19_950, "m7-fold-0001")
    assert r.status_code == 201, r.text
    assert r.json()["total_paise"] == 20_000                      # the 50 paise left would never be worth a note
    assert (await _dues(w.near.member_id, s.issued_on)).balance_paise == 0


async def test_data_m7_a_waiver_under_a_rupee_that_closes_nothing_is_refused(client, operator_key, make_member_key,
                                                                             owner_conn, network):
    _w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    r = await _waive(client, operator_key, s.id, 50, "m7-small")
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "WAIVER_TOO_SMALL")
    assert (await owner_conn.execute(text("SELECT count(*) FROM credit_notes"))).scalar_one() == 0


def test_data_m7_a_usage_credit_under_a_rupee_is_not_issued():
    from app.billing import statements

    class Invoice:
        cgst_rate_bp, sgst_rate_bp, igst_rate_bp, place_of_supply = 900, 900, 0, "KA"
    assert statements.credit_note_amounts(50, 100_000, Invoice()) is None            # ₹0.59 of credit: no note
    taxable, tax, round_off = statements.credit_note_amounts(4_238, 5_002, Invoice())
    assert taxable + tax.tax_paise + round_off == 5_002 and round_off <= 99           # capped: closes exactly
    taxable, tax, round_off = statements.credit_note_amounts(4_238, 5_050, Invoice())
    assert (taxable, round_off) == (4_238, 5_050 - 4_238 - tax.tax_paise)             # 49 paise folded in


# =========================================================================== L-7 + spec M-4: own credit notes first


async def _two_invoices(client, operator_key, make_member_key, owner_conn, network, monkeypatch):
    from tests.test_billing_round1 import _two_invoices as two
    return await two(client, operator_key, make_member_key, owner_conn, network, monkeypatch, phone="+919812321201")


async def test_l7_n4_waiving_the_newer_invoice_then_the_older_leaves_nothing_owed(client, operator_key,
                                                                                  make_member_key, owner_conn,
                                                                                  network, monkeypatch):
    lab, first, second, issued = await _two_invoices(client, operator_key, make_member_key, owner_conn, network,
                                                     monkeypatch)
    assert (await _waive(client, operator_key, second, 2_000, "n4-waive-b")).status_code == 201
    r = await _waive(client, operator_key, first, 1_000, "n4-waive-a")
    assert r.status_code == 201, r.text
    owed = await _dues(lab.member_id, issued + timedelta(days=50))
    assert (owed.balance_paise, owed.oldest_unpaid_statement_id) == (0, None)
    await _remind(issued + timedelta(days=50))
    assert await _overdue_texts("+919812321201") == []


async def test_spec_m4_a_waiver_may_name_an_older_invoice_that_first_in_first_out_filled(
        client, operator_key, make_member_key, owner_conn, network, monkeypatch):
    from app.billing import dues
    from app.db import SessionLocal
    lab, first, second, issued = await _two_invoices(client, operator_key, make_member_key, owner_conn, network,
                                                     monkeypatch)
    await _pay(client, operator_key, lab.member_id, 1_000, "NEFT-M4-0001", issued)      # meant for the newer one
    r = await _waive(client, operator_key, first, 1_000, "m4-dispute")                 # the older one is disputed
    assert r.status_code == 201, r.text
    assert r.json()["against_statement_id"] == str(first)
    async with SessionLocal() as s:
        unpaid = [(i.id, u) for i, u in await dues.unpaid_by_invoice(s, lab.member_id)]
    assert unpaid == [(first, 0), (second, 1_000)]
    await _pay(client, operator_key, lab.member_id, 1_000, "NEFT-M4-0002", issued)
    r = await _waive(client, operator_key, second, 500, "m4-paid-0001")
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "INVOICE_PAID")         # the lab owes nothing now


async def test_l7_three_invoices_with_mixed_payments_and_credits(client, operator_key, make_member_key, owner_conn,
                                                                 network, monkeypatch):
    from app.billing import dues
    from app.db import SessionLocal
    lab, (sep, oct_, nov), today = await _three_invoices(make_member_key, owner_conn, network, monkeypatch)
    assert (await _waive(client, operator_key, nov, 500, "l7-nov-0001")).status_code == 201   # ₹5 off the NEWEST
    await _pay(client, operator_key, lab.member_id, 1_200, "NEFT-L7-0001", today)
    async with SessionLocal() as s:
        unpaid = [(i.id, u) for i, u in await dues.unpaid_by_invoice(s, lab.member_id)]
    # own credit first: Nov 4,000 − 500; payments first-in-first-out: Sep 1,000 then 200 of Oct
    assert unpaid == [(sep, 0), (oct_, 1_800), (nov, 3_500)]
    owed = await _dues(lab.member_id, today)
    assert (owed.balance_paise, owed.oldest_unpaid_statement_id, owed.stage.value) == (5_300, oct_, "OVERDUE")


# =========================================================================== L-6 + security M-2: payment references


def _rrn(rng: random.Random) -> str:
    return "".join(str(rng.randrange(10)) for _ in range(12))


def test_l6_bank_references_accept_twelve_digit_runs_but_never_a_phone_or_abha_number():
    from app.billing import payments
    from app.billing.models import PaymentMethod
    from app.errors import ApiError
    rng = random.Random(20261128)
    accepted, phone_shaped = 0, 0
    while accepted < 1_000:
        digits = _rrn(rng)
        ref = f"UPI/{digits[:4]}-{digits[4:8]}-{digits[8:]}"
        if re.fullmatch(r"91[6-9][0-9]{9}", digits):                  # also a +91 mobile number: still refused
            phone_shaped += 1
            with pytest.raises(ApiError):
                payments.refuse_identifiers_in_reference(ref, PaymentMethod.UPI)
            continue
        payments.refuse_identifiers_in_reference(ref, PaymentMethod.UPI)
        accepted += 1
    for method in (PaymentMethod.UPI, PaymentMethod.BANK_TRANSFER, PaymentMethod.CHEQUE):
        payments.refuse_identifiers_in_reference("412345678902", method)        # Verhoeff-valid, as the bank shows it
    for method in PaymentMethod:
        for ref in ("12345678901234", "12-3456-7890-1234", "UPI/12-3456-7890-1234", "9876543210"):
            with pytest.raises(ApiError):
                payments.refuse_identifiers_in_reference(ref, method)
    for method in (PaymentMethod.TDS_DEDUCTED, PaymentMethod.PROVIDER):
        with pytest.raises(ApiError):
            payments.refuse_identifiers_in_reference("412345678902", method)    # not a bank reference: still refused


async def test_l6_a_upi_reference_typed_as_the_bank_shows_it_is_recorded(client, operator_key, make_member_key,
                                                                         owner_conn):
    lab = await approved_lab(make_member_key, owner_conn)
    url = f"/api/v1/admin/billing/labs/{lab.member_id}/payments"
    for method, ref in (("UPI", "412345678902"), ("CHEQUE", "000412345678"), ("BANK_TRANSFER", "UTR412345678902")):
        r = await client.post(url, json={"amount_paise": 100, "method": method, "reference": ref,
                                         "received_on": "2026-11-02"}, headers=OP(operator_key))
        assert r.status_code == 201, (method, r.text)
    for method, ref in (("UPI", "12345678901234"), ("TDS_DEDUCTED", "12-3456-7890-1234")):
        r = await client.post(url, json={"amount_paise": 100, "method": method, "reference": ref,
                                         "received_on": "2026-11-02"}, headers=OP(operator_key))
        assert (r.status_code, r.json()["detail"]["code"]) == (422, "IDENTIFIER_IN_TEXT"), (method, ref)


# =========================================================================== data M-2: references per lab and method


async def test_data_m2_a_reference_is_unique_per_lab_and_method(client, operator_key, make_member_key, owner_conn):
    a = await approved_lab(make_member_key, owner_conn, name="Ref Lab A – TEST ONLY")
    b = await approved_lab(make_member_key, owner_conn, name="Ref Lab B – TEST ONLY")

    async def pay(lab, method, ref, amount=1_000):
        return await client.post(f"/api/v1/admin/billing/labs/{lab.member_id}/payments",
                                 json={"amount_paise": amount, "method": method, "reference": ref,
                                       "received_on": "2026-11-02"}, headers=OP(operator_key))
    assert (await pay(a, "CHEQUE", "CHQ-000123")).status_code == 201
    assert (await pay(b, "CHEQUE", "CHQ-000123")).status_code == 201          # another bank's cheque number
    assert (await pay(a, "TDS_DEDUCTED", "CERT-Q3-0001")).status_code == 201
    assert (await pay(a, "BANK_TRANSFER", "CERT-Q3-0001")).status_code == 201
    assert (await pay(b, "TDS_DEDUCTED", "CERT-Q3-0001")).status_code == 201
    again = await pay(a, "CHEQUE", "CHQ-000123")
    assert again.status_code == 200
    clash = await pay(a, "CHEQUE", "CHQ-000123", amount=2_000)
    assert (clash.status_code, clash.json()["detail"]["code"]) == (409, "PAYMENT_REFERENCE_CONFLICT")
    assert (await owner_conn.execute(text("SELECT count(*) FROM payments"))).scalar_one() == 5


# =========================================================================== L-4: numbers from their own counter


async def test_l4_a_credit_note_never_takes_an_invoice_number(client, operator_key, make_member_key, owner_conn,
                                                              network, db_session):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    row = (await owner_conn.execute(text("SELECT invoice_no, financial_year FROM statements WHERE id = :s"),
                                    {"s": s.id})).one()
    await _raises(db_session, _CREDIT, {"no": row.invoice_no, "fy": row.financial_year, "lab": w.near.member_id,
                                        "s": s.id, "t": 100, "on": s.issued_on},
                  name="a document number comes from its own kind's counter")


async def test_l4_a_counter_moves_only_with_its_document(client, operator_key, make_member_key, owner_conn, network,
                                                         db_session):
    await _invoice(client, operator_key, make_member_key, owner_conn)
    await db_session.execute(text("UPDATE document_counters SET next_no = next_no + 1 WHERE series = 'NW'"))
    await _raises(db_session, "SET CONSTRAINTS ALL IMMEDIATE", name="a document counter moves only with its document")



async def test_l4_a_series_keeps_one_kind(client, operator_key, make_member_key, owner_conn, network, db_session):
    await _invoice(client, operator_key, make_member_key, owner_conn)              # NW is an INVOICE series
    await _raises(db_session, "INSERT INTO document_counters (series, financial_year, next_no, kind) VALUES "
                  "('NW', '2031-32', 1, 'CREDIT_NOTE')", name="a document series keeps one kind")


async def test_l4_the_year_part_of_a_number_is_its_financial_year(client, operator_key, make_member_key, owner_conn,
                                                                  network, db_session):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    fy = (await owner_conn.execute(text("SELECT financial_year FROM statements WHERE id = :s"), {"s": s.id})
          ).scalar_one()
    from tests.test_billing_round1 import _counter_no
    async with db_session.begin_nested():
        number = await _counter_no(db_session, "NWC")                          # NWC/<fy>/00001, counter now at 2
        wrong_year = number.replace(number.split("/")[1], "9900")
        await _raises(db_session, _CREDIT, {"no": wrong_year, "fy": fy, "lab": w.near.member_id, "s": s.id,
                                            "t": 100, "on": s.issued_on},
                      name="a document number comes from its counter")


async def test_l4_two_credit_notes_in_different_years_wait_for_each_other(client, operator_key, make_member_key,
                                                                          owner_conn, network):
    """D15: the credit-note trigger's own billing lock — two notes on one invoice, numbered from two financial years'
    counters (no shared counter row), are serialised: together they would exceed the invoice."""
    from app.db import SessionLocal
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    for fy in ("2030-31", "2031-32"):
        await owner_conn.execute(text("INSERT INTO document_counters (series, financial_year, next_no, kind) VALUES "
                                      "('NWC', :fy, 1, 'CREDIT_NOTE')"), {"fy": fy})

    async def note(session, fy):
        short = fy[2:4] + fy[5:7]
        await session.execute(text("UPDATE document_counters SET next_no = next_no + 1 WHERE series = 'NWC' AND "
                                   "financial_year = :fy"), {"fy": fy})
        await session.execute(text(_CREDIT), {"no": f"NWC/{short}/00001", "fy": fy, "lab": w.near.member_id,
                                              "s": s.id, "t": 100_000, "on": s.issued_on})
    a, b = SessionLocal(), SessionLocal()
    try:
        await a.begin()
        await note(a, "2030-31")
        await b.begin()
        task = asyncio.create_task(note(b, "2031-32"))
        await asyncio.sleep(0.8)
        blocked = not task.done()
        await a.commit()
        with pytest.raises(Exception) as caught:
            await asyncio.wait_for(task, 15)
        assert "never exceed" in str(caught.value)
    finally:
        await b.rollback()
        await a.close()
        await b.close()
    assert blocked


async def test_d23_a_reversal_repeats_its_payment_method(client, operator_key, make_member_key, owner_conn,
                                                         db_session):
    lab = await approved_lab(make_member_key, owner_conn)
    paid = await _pay(client, operator_key, lab.member_id, 1_000, "UPI-D23-0001", date(2026, 11, 3))
    await _raises(db_session, "INSERT INTO payments (lab_member_id, kind, amount_paise, method, provider, provider_ref, "
                  "received_on, reverses_payment_id, reversal_reason, recorded_by_actor_type, recorded_by) VALUES "
                  "(:l, 'REVERSAL', 1000, 'CHEQUE', 'manual', 'UPI-D23-0001', '2026-11-04', :p, 'BOUNCED', 'CLI', "
                  "'ops:x')", {"l": lab.member_id, "p": paid["payment_id"]}, name="a reversal repeats its payment")


# =========================================================================== L-5: statements only from the issue path


_ZERO_STATEMENT = (
    "INSERT INTO statements (lab_member_id, billing_month, kind, financial_year, issued_on, plan, trial, "
    "price_list_version, recipient_name, sac_code, taxable_paise, cgst_rate_bp, cgst_paise, sgst_rate_bp, sgst_paise, "
    "igst_rate_bp, igst_paise, total_paise, issued_by_actor_type, issued_by) VALUES (:l, :m, 'STATEMENT', '2026-27', "
    "'2026-11-02', 'STANDARD', false, 1, 'x', '998319', 0, 0, 0, 0, 0, 0, 0, 0, 'CLI', 'ops:x')")


async def test_l5_a_statement_inserted_outside_the_issue_path_is_refused(make_member_key, owner_conn, db_session):
    month = await current_india_month(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn)
    await sweep()                                                              # its account (this month)
    await _raises(db_session, _ZERO_STATEMENT, {"l": lab.member_id, "m": month},
                  name="a statement is inserted only by the issue path")            # E2


async def test_l5_the_issue_mark_holds_the_month_rules(make_member_key, owner_conn, db_session):
    from app.billing.money import next_month, previous_month
    from app.billing.plans import take_billing_lock
    month = await current_india_month(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn)
    await sweep()
    mark = "SELECT billing_mark_issue(:l, :m)"
    async with db_session.begin_nested():
        await _raises(db_session, mark, {"l": lab.member_id, "m": month}, name="exclusive billing lock")
    await take_billing_lock(db_session)
    for m in (date(2099, 12, 1), next_month(month), previous_month(month)):                # E: future / start
        await _raises(db_session, mark, {"l": lab.member_id, "m": m}, name="the lab's next unbilled month")
    async with db_session.begin_nested():
        await db_session.execute(text(mark), {"l": lab.member_id, "m": month})        # the legal month


async def test_l5_a_usage_link_belongs_to_its_statements_lab(client, make_member_key, owner_conn):
    from tests.conftest import _owner_engine
    w, _order = await completed_order(client, make_member_key, owner_conn, phone="+919812321501")
    await sweep()
    near_usage = (await owner_conn.execute(text("SELECT id FROM usage_events WHERE lab_member_id = :l LIMIT 1"),
                                           {"l": w.near.member_id})).scalar_one()
    other = await approved_lab(make_member_key, owner_conn, name="Other Lab – TEST ONLY")
    await sweep()
    engine = _owner_engine()
    try:
        async with engine.connect() as conn, conn.begin():
                statement = (await conn.execute(text(_ZERO_STATEMENT + " RETURNING id"),
                                                {"l": other.member_id, "m": await current_india_month(owner_conn)})
                             ).scalar_one()
                await _raises(conn, "INSERT INTO statement_usage (usage_event_id, statement_id, unit_paise) VALUES "
                              "(:u, :s, 0)", {"u": near_usage, "s": statement},
                              name="a statement's usage belongs to its lab")       # N4
                await conn.rollback()
    finally:
        await engine.dispose()


# =========================================================================== security M-1 (NB-028)


async def test_sec_m1_billing_starts_only_from_the_approval_record(make_member_key, owner_conn, db_session):
    month = await current_india_month(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn, verified_at_sql="'2020-01-15T10:00:00+00'")
    start = (await owner_conn.execute(text("SELECT lab_billing_start(:l)"), {"l": lab.member_id})).scalar_one()
    assert start == month                                     # never the editable verified_at
    await _raises(db_session, "UPDATE members SET verified_at = '2020-01-01' WHERE id = :l", {"l": lab.member_id},
                  name="verified_at is set only to the present")
    async with db_session.begin_nested():
        await db_session.execute(text("UPDATE members SET verified_at = now() WHERE id = :l"), {"l": lab.member_id})


async def test_sec_m1_the_migration_backfills_a_decision_record(make_member_key, owner_conn):
    import os
    import subprocess
    import sys

    from app.db import dispose_engines
    from tests.conftest import TEST_MIGRATION_DATABASE_URL
    from tests.test_billing_schema import BACKEND
    await dispose_engines()
    env = {**os.environ, "MIGRATION_DATABASE_URL": TEST_MIGRATION_DATABASE_URL}
    run = lambda *a: subprocess.run([sys.executable, "-m", "alembic", *a], cwd=str(BACKEND), env=env,  # noqa: E731
                                    capture_output=True, text=True, timeout=300)
    try:
        down = run("downgrade", "0054_money_round1")
        assert down.returncode == 0, down.stderr[-800:]
        lab = await approved_lab(make_member_key, owner_conn, verified_at_sql="'2026-09-15T10:00:00+00'")
        # an existing counter that has moved (the gapless guard must not stop 0055's kind backfill — the live
        # migration of the dev database found it)
        await owner_conn.execute(text("INSERT INTO document_counters (series, financial_year, next_no) VALUES "
                                      "('NWC', '2026-27', 1)"))
        await owner_conn.execute(text("UPDATE document_counters SET next_no = 2 WHERE series = 'NWC'"))
        up = run("upgrade", "head")
        assert up.returncode == 0, up.stderr[-800:]
        rows = (await owner_conn.execute(text(
            "SELECT occurred_at, detail ->> 'decision' FROM audit_events WHERE subject_id = :s AND "
            "action = 'member.verification_decided'"), {"s": str(lab.member_id)})).all()
        assert [(r[0], r[1]) for r in rows] == [(datetime(2026, 9, 15, 10, tzinfo=timezone.utc), "APPROVE")]
        start = (await owner_conn.execute(text("SELECT lab_billing_start(:l)"), {"l": lab.member_id})).scalar_one()
        assert start == date(2026, 9, 1)
        assert (await owner_conn.execute(text("SELECT kind || ':' || next_no FROM document_counters"))).scalar_one() \
            == "CREDIT_NOTE:2"
    finally:
        up = run("upgrade", "head")
        await dispose_engines()
        assert up.returncode == 0, up.stderr[-800:]


# =========================================================================== security M-3: ABHA publications need the yes


async def test_sec_m3_an_abha_publication_needs_the_patients_yes_and_a_released_report(client, make_member_key,
                                                                                      owner_conn, db_session):
    w, order_id = await completed_order(client, make_member_key, owner_conn)
    report_id = (await owner_conn.execute(text("SELECT id FROM order_reports WHERE order_id = :o"),
                                          {"o": order_id})).scalar_one()
    sql = ("INSERT INTO abha_publications (order_id, root_report_id, lab_member_id, published_at) VALUES "
           "(:o, :r, :l, now())")
    params = {"o": order_id, "r": report_id, "l": w.near.member_id}
    await _raises(db_session, sql, params, name="needs the patient's yes")
    await agree_abha(owner_conn, order_id, "AGREED")
    await agree_abha(owner_conn, order_id, "DECLINED")                      # the latest answer decides
    await _raises(db_session, sql, params, name="needs the patient's yes")
    await agree_abha(owner_conn, order_id, "AGREED")
    async with db_session.begin_nested() as nested:
        await db_session.execute(text(sql), params)
        await nested.rollback()
    from tests.test_plan04b_round2 import _withdraw
    await _withdraw(client, H(w.near), order_id, report_id)                 # entered in error: nothing released
    await _raises(db_session, sql, params, name="needs a released report")
    from tests.results_helpers import add_report
    fresh = await add_report(client, H(w.near), order_id, ("CBC", "HBA1C", "LIPID"))   # a new report is released
    await _raises(db_session, sql, params, name="needs a released report")            # never the withdrawn root
    async with db_session.begin_nested() as nested:
        await db_session.execute(text(sql), {**params, "r": fresh["id"]})
        await nested.rollback()


async def test_d31_an_abha_publication_never_names_a_correction(client, make_member_key, owner_conn, db_session):
    from tests.results_helpers import correct
    w, order_id = await completed_order(client, make_member_key, owner_conn)
    original = (await owner_conn.execute(text("SELECT id FROM order_reports WHERE order_id = :o"),
                                         {"o": order_id})).scalar_one()
    corrected = await correct(client, H(w.near), order_id, original, tests=("CBC", "HBA1C", "LIPID"))
    await agree_abha(owner_conn, order_id, "AGREED")
    await _raises(db_session, "INSERT INTO abha_publications (order_id, root_report_id, lab_member_id, published_at) "
                  "VALUES (:o, :r, :l, now())", {"o": order_id, "r": corrected["id"], "l": w.near.member_id},
                  name="names the root report of its order and lab")


# =========================================================================== security M-4: webhook delivery residue


async def test_sec_m4_delivered_at_is_final_and_failed_needs_a_failed_attempt(client, make_member_key, owner_conn,
                                                                             db_session):
    from tests.test_webhook_replay import _ehr_world, _order, _rows
    from tests.test_webhooks import new_secret, set_webhook
    w, ehr = await _ehr_world(client, make_member_key, owner_conn)
    await set_webhook(owner_conn, ehr.member_id, "http://127.0.0.1:9/hook")
    await new_secret(client, ehr)
    await _order(client, w, ehr, phone="+919812321901")
    await _order(client, w, ehr, phone="+919812321902")
    one, two = await _rows(owner_conn, ehr.member_id)
    await owner_conn.execute(text("UPDATE webhook_deliveries SET status = 'DELIVERED', delivered_at = now() - "
                                  "interval '1 hour', attempts = 1 WHERE id = :d"), {"d": one.id})
    await _raises(db_session, "UPDATE webhook_deliveries SET delivered_at = now() WHERE id = :d", {"d": one.id},
                  name="a DELIVERED delivery keeps its delivery time")
    await _raises(db_session, "UPDATE webhook_deliveries SET status = 'FAILED' WHERE id = :d", {"d": two.id},
                  name="a delivery fails only after a failed attempt")                       # P3, a fresh row
    async with db_session.begin_nested():                                                    # the dispatcher's path
        await db_session.execute(text("UPDATE webhook_deliveries SET attempts = 1 WHERE id = :d"), {"d": two.id})
        await db_session.execute(text("UPDATE webhook_deliveries SET status = 'FAILED', last_error = 'NO_ENDPOINT' "
                                      "WHERE id = :d"), {"d": two.id})


# =========================================================================== data M-1: the 0054 downgrade keeps TDS rows


async def test_data_m1_a_downgrade_below_0054_refuses_while_tds_payments_exist(client, operator_key, make_member_key,
                                                                              owner_conn):
    import os
    import subprocess
    import sys

    from app.db import dispose_engines
    from tests.conftest import TEST_MIGRATION_DATABASE_URL
    from tests.test_billing_schema import BACKEND
    lab = await approved_lab(make_member_key, owner_conn)
    r = await client.post(f"/api/v1/admin/billing/labs/{lab.member_id}/payments",
                          json={"amount_paise": 500, "method": "TDS_DEDUCTED", "reference": "CERT-DM1-0001",
                                "received_on": "2026-11-02"}, headers=OP(operator_key))
    assert r.status_code == 201, r.text
    version = (await owner_conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
    await dispose_engines()
    env = {**os.environ, "MIGRATION_DATABASE_URL": TEST_MIGRATION_DATABASE_URL}
    run = lambda *a: subprocess.run([sys.executable, "-m", "alembic", *a], cwd=str(BACKEND), env=env,  # noqa: E731
                                    capture_output=True, text=True, timeout=300)
    try:
        down = run("downgrade", "0053_webhook_replay")
        assert down.returncode != 0 and "TDS" in down.stderr and "Nothing was downgraded" in down.stderr
        assert (await owner_conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one() == version
    finally:
        up = run("upgrade", "head")
        await dispose_engines()
        assert up.returncode == 0, up.stderr[-800:]


# =========================================================================== data M-3: the reminder pass locks per lab


async def test_data_m3_a_payment_for_lab_b_never_waits_for_lab_a_being_reminded(client, operator_key, make_member_key,
                                                                               owner_conn, network):
    from app.billing import dues
    from app.db import SessionLocal
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    other = await approved_lab(make_member_key, owner_conn, name="Lab B – TEST ONLY")
    a = SessionLocal()
    try:
        await a.begin()
        await dues.remind_lab(a, w.near.member_id, today=s.issued_on + timedelta(days=20))     # lab A, still open
        paid = await asyncio.wait_for(
            client.post(f"/api/v1/admin/billing/labs/{other.member_id}/payments",
                        json={"amount_paise": 100, "method": "UPI", "reference": "UPI-DM3-B",
                              "received_on": s.issued_on.isoformat()}, headers=OP(operator_key)), 5)
        assert paid.status_code == 201
        task = asyncio.create_task(client.post(
            f"/api/v1/admin/billing/labs/{w.near.member_id}/payments",
            json={"amount_paise": 100, "method": "UPI", "reference": "UPI-DM3-A",
                  "received_on": s.issued_on.isoformat()}, headers=OP(operator_key)))
        await asyncio.sleep(0.8)
        assert not task.done()                                    # lab A's own payment does wait (K-3)
        await a.commit()
    finally:
        await a.close()
    assert (await asyncio.wait_for(task, 15)).status_code == 201


# =========================================================================== data M-4: the statement text is the net due


async def test_data_m4_the_statement_text_states_the_net_amount_due(client, operator_key, make_member_key,
                                                                    owner_conn, network):
    _w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    assert (await _waive(client, operator_key, s.id, 2_000, "dm4-waive")).status_code == 201
    await _remind(s.issued_on)
    [issued] = [b for t, b in await messages_to(LAB_PHONE) if t == "BILLING_STATEMENT_ISSUED"]
    assert "₹1,182.44" in issued and "Amount due ₹1,202.42" not in issued


async def test_data_m4_a_credit_that_covers_the_invoice_says_so(client, operator_key, make_member_key, owner_conn,
                                                                network):
    from tests.test_billing_statements import _prices
    from tests.test_plan04b_round2 import _set_contact_phone
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn, name="Credit Lab – TEST ONLY")
    await _assign(owner_conn, lab.member_id, "STANDARD", month)
    phone = "+919812321601"
    await _set_contact_phone(owner_conn, lab.member_id, phone)
    await _pay(client, operator_key, lab.member_id, 200_000, "NEFT-DM4-ADV", date(2026, 11, 2))   # paid in advance
    await _issue(client, operator_key, month, lab_id=lab.member_id)
    await _remind(await _today(owner_conn))
    [issued] = [b for t, b in await messages_to(phone) if t == "BILLING_STATEMENT_ISSUED"]
    assert "Nothing is due" in issued and "Amount due" not in issued


async def _today(owner_conn) -> date:
    return (await owner_conn.execute(text("SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date"))).scalar_one()


# =========================================================================== data M-5: make_unavailable waits for the sweep


async def test_data_m5_lab_unavailable_takes_the_billing_lock_before_any_order(client, operator_key, make_member_key,
                                                                              owner_conn, network):
    from app.billing.plans import take_billing_lock
    from app.db import SessionLocal
    w, _s = await _invoice(client, operator_key, make_member_key, owner_conn)
    sent = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                            phone="+919812321701"))
    assert (await _suspend(client, operator_key, w.near.member_id, "COMPLAINT")).status_code == 200
    a = SessionLocal()
    try:
        await a.begin()
        await take_billing_lock(a)                                # as the sweep holds it
        task = asyncio.create_task(_drain())
        await asyncio.sleep(0.8)
        blocked = not task.done()
        # the handler holds no order row while it waits: the sweep's own row locks never meet it (no deadlock)
        await a.execute(text("SELECT id FROM orders WHERE id = :o FOR UPDATE NOWAIT"), {"o": sent["id"]})
        await a.commit()
    finally:
        await a.close()
    await asyncio.wait_for(task, 15)
    assert blocked
    assert await _order_status(owner_conn, sent["id"]) == "AWAITING_PATIENT_CHOICE"


# =========================================================================== L-8: the surviving mutations


async def test_d27_d28_billing_starts_in_the_month_of_the_first_approve_never_a_reject(make_member_key, owner_conn):
    from app.billing.money import month_start_utc, previous_month
    month = await current_india_month(owner_conn)
    two_back, one_back = previous_month(previous_month(month)), previous_month(month)
    lab = await approved_lab(make_member_key, owner_conn)
    await approve_at(owner_conn, lab.member_id, month_start_utc(one_back) + timedelta(days=3))       # the FIRST
    await approve_at(owner_conn, lab.member_id, month_start_utc(month) + timedelta(hours=2))        # a re-approval
    rejected = await approved_lab(make_member_key, owner_conn, name="Rejected First – TEST ONLY")
    await owner_conn.execute(text("ALTER TABLE audit_events DISABLE TRIGGER trg_audit_events_stamp_time"))
    try:
        await owner_conn.execute(text(
            "INSERT INTO audit_events (actor_type, action, subject_type, subject_id, member_id, detail, occurred_at) "
            "VALUES ('CLI', 'member.verification_decided', 'member', :s, :m, "
            "CAST('{\"decision\": \"REJECT\", \"evidence_count\": 1}' AS jsonb), :t)"),
            {"s": str(rejected.member_id), "m": rejected.member_id, "t": month_start_utc(two_back) + timedelta(days=5)})
    finally:
        await owner_conn.execute(text("ALTER TABLE audit_events ENABLE TRIGGER trg_audit_events_stamp_time"))
    await approve_at(owner_conn, rejected.member_id, month_start_utc(one_back) + timedelta(days=9))
    starts = {r[0]: r[1] for r in (await owner_conn.execute(text(
        "SELECT id, lab_billing_start(id) FROM members WHERE id IN (:a, :b)"),
        {"a": lab.member_id, "b": rejected.member_id})).all()}
    assert starts == {lab.member_id: one_back, rejected.member_id: one_back}


async def test_c09_a_month_before_both_price_lists_is_priced_at_the_earliest(owner_conn):
    from app.billing import prices
    from app.billing.money import previous_month
    from app.db import SessionLocal
    month = await current_india_month(owner_conn)
    early = await price_list(owner_conn, effective_from=previous_month(month), standard=1_000)
    await price_list(owner_conn, effective_from=month, standard=2_000)
    async with SessionLocal() as s:
        found = await prices.price_list_for_billing(s, previous_month(previous_month(month)))
    assert found.version == early


async def test_c02_a_statement_sweeps_more_than_one_batch(client, operator_key, make_member_key, owner_conn, network,
                                                          monkeypatch):
    from tests.test_billing_statements import _prices
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w, _o = await completed_order(client, make_member_key, owner_conn, phone="+919812321801")
    for n in range(2, 6):
        await completed_order(client, make_member_key, owner_conn, world=w, phone=f"+91981232180{n}")
    monkeypatch.setattr(network, "BILLING_SWEEP_BATCH", 1)
    [out] = _of(await _issue(client, operator_key, month, lab_id=w.near.member_id), w.near.member_id)
    assert out["error"] is None
    assert (await owner_conn.execute(text("SELECT quantity FROM statement_lines WHERE statement_id = :s AND item = "
                                          "'ORDER_COMPLETED'"), {"s": out["statement_id"]})).scalar_one() == 5


async def test_c22_a_reversal_waits_for_the_labs_billing_lock(client, operator_key, make_member_key, owner_conn,
                                                              network):
    from app.billing import dues
    from app.db import SessionLocal
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    paid = await _pay(client, operator_key, w.near.member_id, 120_242, "UPI-C22-0001", s.issued_on)
    a = SessionLocal()
    try:
        await a.begin()
        await dues.remind_lab(a, w.near.member_id, today=s.issued_on + timedelta(days=50))   # holds the lab's lock
        task = asyncio.create_task(client.post(f"/api/v1/admin/billing/payments/{paid['payment_id']}/reverse",
                                               json={"reason": "BOUNCED"},
                                               headers={**OP(operator_key), "Idempotency-Key": "c22-rev-0001"}))
        await asyncio.sleep(0.8)
        blocked = not task.done()
        await a.commit()
    finally:
        await a.close()
    assert (await asyncio.wait_for(task, 15)).status_code == 201
    assert blocked


async def test_c01_a_complaint_suspension_waits_for_a_payment_and_records_the_stage_after_it(
        client, operator_key, make_member_key, owner_conn, network):
    """The OUTCOME (the suspension's audit records the billing stage after a payment in progress) — mutation C01 (no
    billing lock for a non-NON_PAYMENT suspension) is EQUIVALENT: every write that changes a lab's dues inserts a row
    referencing the lab (KEY SHARE on its member row), and ``suspend`` locks that row FOR UPDATE, so it waits anyway."""
    from app.billing import payments
    from app.billing.models import PaymentMethod
    from app.db import SessionLocal
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    a = SessionLocal()
    try:
        await a.begin()
        notice = payments.PaymentNotice(provider="manual", provider_ref="UPI-C01-0001", lab_id=w.near.member_id,
                                        amount_paise=120_242, received_on=s.issued_on, method=PaymentMethod.UPI)
        await payments.record_payment(a, notice, actor_type="CLI", actor="ops:test")
        task = asyncio.create_task(_suspend(client, operator_key, w.near.member_id, "COMPLAINT"))
        await asyncio.sleep(0.8)
        blocked = not task.done()
        await a.commit()
    finally:
        await a.close()
    assert (await asyncio.wait_for(task, 15)).status_code == 200
    stage = (await owner_conn.execute(text("SELECT detail ->> 'billing_stage' FROM audit_events WHERE action = "
                                           "'member.suspended' AND member_id = :l"), {"l": w.near.member_id})
             ).scalar_one()
    assert blocked and stage == "CLEAR"


@pytest.mark.parametrize("cap", ["outstanding", "unpaid"])
async def test_c04_c05_a_waiver_never_exceeds_the_invoice_nor_the_labs_debt(client, operator_key, make_member_key,
                                                                            owner_conn, network, monkeypatch, cap):
    lab, first, second, issued = await _two_invoices(client, operator_key, make_member_key, owner_conn, network,
                                                     monkeypatch)
    if cap == "outstanding":                       # the lab owes ₹30; the older invoice carries only ₹10
        r = await _waive(client, operator_key, first, 1_500, "c05-over")
    else:                                          # the lab owes ₹5 in all; the newer invoice carries ₹20
        await _pay(client, operator_key, lab.member_id, 2_500, "NEFT-C04-0001", issued)
        r = await _waive(client, operator_key, second, 1_000, "c04-over")
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "WAIVER_TOO_LARGE")


def test_c18_split_amount_keeps_equal_heads_never_over_and_at_most_two_paise_short():
    from app.billing import statements
    from app.billing.money import tax_paise

    class Invoice:
        igst_rate_bp, place_of_supply = 0, "KA"
    for half in (250, 600, 900, 1_400):
        inv = Invoice()
        inv.cgst_rate_bp = inv.sgst_rate_bp = half
        for amount in range(1, 3_001):
            taxable, tax = statements.split_amount(amount, inv)
            total = taxable + tax.tax_paise
            assert tax.cgst_paise == tax.sgst_paise and total <= amount and amount - total <= 2, (half, amount)
            bigger = taxable + 1
            assert bigger + 2 * tax_paise(bigger, half) > amount, (half, amount)       # the largest that fits


def test_c19_shares_add_up_to_the_capped_amount():
    from app.billing import statements
    rows = [(uuid.UUID(int=i), 1_000) for i in range(1, 4)]
    for taxable in (1, 2, 1_000, 2_999):
        shares = statements._shares(rows, taxable)
        assert sum(shares.values()) == taxable and max(shares.values()) - min(shares.values()) <= 1


async def test_d19_a_usage_link_names_only_a_credit_note_of_its_own_issue(client, operator_key, make_member_key,
                                                                         owner_conn, network):
    from tests.conftest import _owner_engine
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    assert (await _waive(client, operator_key, s.id, 2_000, "d19-waive")).status_code == 201
    note = (await owner_conn.execute(text("SELECT id FROM credit_notes"))).scalar_one()
    late = await completed_order(client, make_member_key, owner_conn, world=w, phone="+919812321901")
    await sweep()
    usage_id = (await owner_conn.execute(text("SELECT id FROM usage_events WHERE order_id = :o AND usage_type = "
                                              "'ORDER_COMPLETED'"), {"o": late[1]})).scalar_one()
    engine = _owner_engine()
    try:
        async with engine.connect() as conn, conn.begin():
                from app.billing.money import next_month
                statement = (await conn.execute(text(_ZERO_STATEMENT + " RETURNING id"), {
                    "l": w.near.member_id, "m": next_month(await current_india_month(owner_conn))})).scalar_one()
                await _raises(conn, "INSERT INTO statement_usage (usage_event_id, statement_id, unit_paise, "
                              "credit_note_id) VALUES (:u, :s, -10, :c)", {"u": usage_id, "s": statement, "c": note},
                              name="only in the transaction that issues it")
                await conn.rollback()
    finally:
        await engine.dispose()


# =========================================================================== spec M-5: TDS deducted, certificate awaited


async def test_spec_m5_tds_awaited_stops_ageing_until_the_certificate_window_ends(client, operator_key,
                                                                                  make_member_key, owner_conn,
                                                                                  network):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    await _pay(client, operator_key, w.near.member_id, 120_242 - 2_405, "NEFT-M5-0001", s.issued_on)
    url = f"/api/v1/admin/billing/labs/{w.near.member_id}/tds-awaited"
    payload = {"amount_paise": 2_405, "financial_year": "2026-27", "quarter": 3}
    r = await client.post(url, json=payload, headers=OP(operator_key))
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "IDEMPOTENCY_KEY_REQUIRED")
    r = await client.post(url, json=payload, headers={**OP(operator_key), "Idempotency-Key": "m5-tds-0001"})
    assert r.status_code == 201, r.text
    assert r.json()["held_until"] == "2027-03-02"                   # Q3 return due 31 Jan + 30 days
    inside, after = date(2027, 2, 20), date(2027, 3, 3)
    assert (await _dues(w.near.member_id, inside)).stage.value == "DUE"
    await _remind(inside)
    assert await _overdue_texts(LAB_PHONE) == []
    assert (await _dues(w.near.member_id, after)).stage.value == "PAST_GRACE"
    cert = await client.post(f"/api/v1/admin/billing/labs/{w.near.member_id}/payments",
                             json={"amount_paise": 2_405, "method": "TDS_DEDUCTED", "reference": "CERT-16A-Q3",
                                   "received_on": s.issued_on.isoformat()}, headers=OP(operator_key))
    assert cert.status_code == 201
    assert (await _dues(w.near.member_id, after)).stage.value == "CLEAR"
    audit = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = "
                                           "'billing.tds_awaited_recorded'"))).scalars().all()
    assert audit == [{"tds_awaited_id": r.json()["tds_awaited_id"], "amount_paise": 2_405,
                      "financial_year": "2026-27", "quarter": 3}]


# =========================================================================== spec M-6: DHIS category 2 and claim window


def _digest(tag: str) -> str:
    import hashlib
    return hashlib.sha256(f"dhis-r2-{tag}".encode()).hexdigest()


async def _dhis(month: date):
    from app.billing import dhis
    from app.db import SessionLocal
    async with SessionLocal() as s:
        return await dhis.dhis_report(s, month)


@pytest.mark.parametrize("compliant", [False, True])
async def test_spec_m6_april_to_june_2026_pays_the_category_2_rate_unless_v3_compliant(make_member_key, owner_conn,
                                                                                       monkeypatch, compliant):
    from app.config import get_settings
    from tests.billing_helpers import published_reports
    monkeypatch.setattr(get_settings(), "DHIS_NETWORK_MIN_FACILITIES", 1)
    monkeypatch.setattr(get_settings(), "DHIS_NETWORK_ABDM_V3_COMPLIANT", compliant)
    lab = await approved_lab(make_member_key, owner_conn, name="DHIS R2 Lab – TEST ONLY")
    for month in (date(2026, 6, 1), date(2026, 7, 1)):
        await published_reports(owner_conn, lab.member_id, [
            (_digest(f"{month}-{compliant}-{i}"), datetime(month.year, month.month, 1 + i % 25, 6, tzinfo=timezone.utc))
            for i in range(104)])
    june, july = await _dhis(date(2026, 6, 1)), await _dhis(date(2026, 7, 1))
    lab_rate, network_rate = (1_000, 500) if compliant else (500, 250)
    assert (june.labs[0].amount_paise, june.network_amount_paise) == (4 * lab_rate, 4 * network_rate)
    assert june.rate_category == ("CATEGORY_1" if compliant else "CATEGORY_2")
    assert (july.labs[0].amount_paise, july.network_amount_paise, july.rate_category) == (4_000, 2_000, "CATEGORY_1")


async def test_spec_m6_a_month_older_than_three_months_is_past_the_claim_window(owner_conn):
    from app.billing.money import previous_month
    month = await current_india_month(owner_conn)
    three = previous_month(previous_month(previous_month(month)))
    assert (await _dhis(three)).past_claim_window is False
    assert (await _dhis(previous_month(three))).past_claim_window is True


# =========================================================================== spec M-7: the lab's view and texts


async def test_spec_m7_the_lab_sees_prices_before_gst_and_the_next_price_list(client, operator_key, make_member_key,
                                                                              owner_conn, network):
    from app.billing.money import next_month
    w, _s = await _invoice(client, operator_key, make_member_key, owner_conn)
    month = await current_india_month(owner_conn)
    later = await price_list(owner_conn, effective_from=next_month(month), standard=149_900, order_completed=1_500)
    summary = (await client.get("/api/v1/lab/billing/summary", headers=H(w.near))).json()
    assert (summary["prices_before_gst"], summary["gst_rate_bp"]) == (True, 1_800)
    assert (summary["next_price_list_version"], summary["next_price_list_from"]) == (later, f"{next_month(month):%Y-%m}")
    assert summary["next_plan_monthly_paise"] == 149_900
    assert summary["credit_explanation"] is None


async def test_spec_m7_a_credit_balance_is_explained(client, operator_key, make_member_key, owner_conn, network):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    await _pay(client, operator_key, w.near.member_id, 130_000, "NEFT-M7-OVER", s.issued_on)
    summary = (await client.get("/api/v1/lab/billing/summary", headers=H(w.near))).json()
    assert summary["balance_paise"] == 120_242 - 130_000
    assert summary["credit_explanation"] == "credit from payments received"


def test_spec_m7_contact_details_come_from_the_settings_or_are_not_promised():
    from app.messaging import templates
    none = templates.billing_statement_issued("N", "November 2026", "₹1.00", "13 Dec 2026", contact=None)
    assert "contact the network" not in none and "lab API" in none
    some = templates.billing_statement_issued("N", "November 2026", "₹1.00", "13 Dec 2026",
                                              contact="080 4000 1234 or billing@example.org")
    assert "080 4000 1234 or billing@example.org" in some
    grace = templates.billing_past_grace("N", "₹1.00", "November 2026", 30, suspension_possible=False, contact=None)
    assert "contact the network" not in grace


async def test_spec_m7_the_texts_use_the_support_settings(client, operator_key, make_member_key, owner_conn, network,
                                                          monkeypatch):
    monkeypatch.setattr(network, "NETWORK_SUPPORT_PHONE", "080 4000 1234")
    monkeypatch.setattr(network, "NETWORK_SUPPORT_EMAIL", "billing@example.org")
    _w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    await _remind(s.issued_on + timedelta(days=50))
    texts = dict(await messages_to(LAB_PHONE))
    assert "080 4000 1234" in texts["BILLING_STATEMENT_ISSUED"] and "billing@example.org" in texts["BILLING_PAST_GRACE"]


async def test_c08_a_lab_whose_publications_carry_no_abha_is_not_a_linking_facility(make_member_key, owner_conn,
                                                                                     monkeypatch):
    """C08 (data reviewer's near-equivalent survivor): the network's facility count is labs with COUNTED records — a lab
    whose only publication's order carries no ABHA number links nothing (reachable only by data written directly)."""
    from app.config import get_settings
    from tests.billing_helpers import published_reports
    monkeypatch.setattr(get_settings(), "DHIS_NETWORK_MIN_FACILITIES", 2)
    month = date(2026, 7, 1)
    a = await approved_lab(make_member_key, owner_conn, name="DHIS C08 Lab A – TEST ONLY")
    b = await approved_lab(make_member_key, owner_conn, name="DHIS C08 Lab B – TEST ONLY")
    await published_reports(owner_conn, a.member_id, [
        (_digest(f"c08-{i}"), datetime(2026, 7, 1 + i % 25, 6, tzinfo=timezone.utc)) for i in range(101)])
    await published_reports(owner_conn, b.member_id, [(None, datetime(2026, 7, 3, 6, tzinfo=timezone.utc))])
    report = await _dhis(month)
    assert sorted(line.published for line in report.labs) == [1, 101]
    assert (report.network_facilities, report.network_eligible, report.network_amount_paise) == (1, False, 0)


async def test_a_fake_provider_reference_never_looks_like_an_identifier(monkeypatch):
    """Found by full run B (a flaky failure of test_fake_provider_notice_round_trip): the fake provider's reference was
    'fake_' + a random uuid hex, whose digit runs sometimes look like an Aadhaar or ABHA number and were refused."""
    from app.billing import payments
    from app.billing.models import PaymentMethod
    monkeypatch.setattr(payments.uuid, "uuid4", lambda: uuid.UUID("41234567-8902-abcd-8def-abcdefabcdef"))
    request = await payments.FakeProvider().request_payment(lab_id=uuid.uuid4(), statement_id=uuid.uuid4(),
                                                            amount_paise=100)
    assert request.provider_ref.startswith("fake_")
    payments.refuse_identifiers_in_reference(request.provider_ref, PaymentMethod.PROVIDER)


async def test_l5_the_next_unbilled_month_is_refused_while_it_has_not_begun(client, operator_key, make_member_key,
                                                                            owner_conn, network, db_session):
    """E02: the lab's NEXT unbilled month is next month (this month already issued, open month in test) — refused until
    it begins in India; only the OWNER's test switch allows it."""
    from app.billing.money import next_month
    from app.billing.plans import take_billing_lock
    from tests.billing_helpers import allow_future_months
    month = await current_india_month(owner_conn)
    await price_list(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn)
    [issued] = _of(await _issue(client, operator_key, month, lab_id=lab.member_id), lab.member_id)
    assert issued["error"] is None
    await take_billing_lock(db_session)
    mark = "SELECT billing_mark_issue(:l, :m)"
    await _raises(db_session, mark, {"l": lab.member_id, "m": next_month(month)}, name="the lab's next unbilled month")
    # E03: this month again — inside the start and the current month, but not the NEXT unbilled one
    await _raises(db_session, mark, {"l": lab.member_id, "m": month}, name="the lab's next unbilled month")
    await allow_future_months(owner_conn)
    async with db_session.begin_nested() as nested:
        await db_session.execute(text(mark), {"l": lab.member_id, "m": next_month(month)})
        await nested.rollback()
