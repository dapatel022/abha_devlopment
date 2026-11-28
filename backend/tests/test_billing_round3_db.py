"""Plan 07 review round 3: the DATABASE rules, each attacked as the service role (``network_app``, the role the API runs
as) and each refusal checked by the rule's own words (DONT-DO #79). N-2 (the issue path's two rules pinned), N-3 (TDS
awaited), N-4 (one reference per lab and class), N-5 (invoice totals from their lines; a credit note only from the
waiver or issue path), security M-1/M-3/M-4/M-6 and the data reviewer's surviving rules F02, F08, F09, F11."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.billing_helpers import (
    agree_abha,
    approved_lab,
    completed_order,
    current_india_month,
    set_network,
    sweep,
)
from tests.catalogue_helpers import OP, H
from tests.test_billing_dues import _invoice, _pay
from tests.test_billing_schema import _raises

BILLING_LOCK = 0x4F4E424C


@pytest.fixture
def network(monkeypatch):
    return set_network(monkeypatch)


_STATEMENT = (
    "INSERT INTO statements (lab_member_id, billing_month, kind, invoice_no, financial_year, issued_on, due_on, plan, "
    "trial, price_list_version, supplier_name, supplier_state, supplier_address, recipient_name, sac_code, "
    "taxable_paise, cgst_rate_bp, cgst_paise, sgst_rate_bp, sgst_paise, igst_rate_bp, igst_paise, total_paise, "
    "issued_by_actor_type, issued_by) VALUES (:l, :m, CAST(:k AS billing_document_kind), CAST(:no AS text), :fy, "
    "now()::date, CASE WHEN CAST(:no AS text) IS NULL THEN NULL ELSE now()::date + 15 END, 'STANDARD', false, 1, 'N', "
    "'KA', 'A', 'x', '998319', :t, 0, 0, 0, 0, 0, 0, :t, 'CLI', 'ops:x') RETURNING id")


async def _xact(session) -> int:
    return (await session.execute(text("SELECT pg_current_xact_id()::text::bigint"))).scalar_one()


async def _fresh_lab_month(make_member_key, owner_conn, name):
    month = await current_india_month(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn, name=name)
    await sweep()                                                         # its billing account (this month)
    return lab, month


# =========================================================================== N-2: the issue path's rules, each pinned


async def test_n2_the_exclusive_lock_without_the_issue_mark_is_refused_naming_the_mark(make_member_key, owner_conn,
                                                                                    db_session):
    lab, month = await _fresh_lab_month(make_member_key, owner_conn, "Mark Lab – TEST ONLY")
    await db_session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": BILLING_LOCK})
    await _raises(db_session, _STATEMENT, {"l": lab.member_id, "m": month, "k": "STATEMENT", "no": None,
                                           "fy": "2026-27", "t": 0},
                  name="this transaction's issue mark")


async def test_n2_a_valid_mark_under_the_shared_lock_is_refused_naming_the_lock(make_member_key, owner_conn,
                                                                             db_session):
    lab, month = await _fresh_lab_month(make_member_key, owner_conn, "Shared Lab – TEST ONLY")
    await db_session.execute(text("SELECT pg_advisory_xact_lock_shared(:k)"), {"k": BILLING_LOCK})
    await db_session.execute(text("SELECT pg_advisory_xact_lock(:k, hashtext(:l))"),
                             {"k": BILLING_LOCK, "l": str(lab.member_id)})
    await _raises(db_session, "SELECT billing_mark_issue(:l, :m)", {"l": lab.member_id, "m": month},
                  name="exclusive billing lock")
    # the owner writes a VALID mark for this very transaction: only the lock rule can still refuse the insert
    await owner_conn.execute(text("INSERT INTO billing_issue_marks (xact, lab_member_id, billing_month) VALUES "
                                  "(:x, :l, :m)"), {"x": await _xact(db_session), "l": lab.member_id, "m": month})
    await _raises(db_session, _STATEMENT, {"l": lab.member_id, "m": month, "k": "STATEMENT", "no": None,
                                           "fy": "2026-27", "t": 0},
                  name="under the exclusive billing lock")


# =========================================================================== N-5: money documents a service login cannot forge


async def _next_number(session, series: str, fy: str) -> str:
    await session.execute(text("INSERT INTO document_counters (series, financial_year, next_no, kind) VALUES "
                               "(:s, :fy, 1, :k) ON CONFLICT DO NOTHING"),
                          {"s": series, "fy": fy, "k": "CREDIT_NOTE" if series == "NWC" else "INVOICE"})
    await session.execute(text("UPDATE document_counters SET next_no = next_no + 1 WHERE series = :s AND "
                               "financial_year = :fy"), {"s": series, "fy": fy})
    return (await session.execute(text(
        "SELECT series || '/' || substr(financial_year, 3, 2) || substr(financial_year, 6, 2) || '/' || "
        "lpad((next_no - 1)::text, 5, '0') FROM document_counters WHERE series = :s AND financial_year = :fy"),
        {"s": series, "fy": fy})).scalar_one()


async def test_n5_an_invoice_with_no_lines_is_refused_at_commit_m10(client, operator_key, make_member_key, owner_conn,
                                                                    network, db_session):
    _w, s = await _invoice(client, operator_key, make_member_key, owner_conn)       # the NW counter exists
    fy = (await owner_conn.execute(text("SELECT financial_year FROM statements WHERE id = :s"), {"s": s.id})
          ).scalar_one()
    fresh, month = await _fresh_lab_month(make_member_key, owner_conn, "Forged Lab – TEST ONLY")
    await db_session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": BILLING_LOCK})
    await db_session.execute(text("SELECT billing_mark_issue(:l, :m)"), {"l": fresh.member_id, "m": month})
    number = await _next_number(db_session, "NW", fy)
    nested = await db_session.begin_nested()
    await db_session.execute(text(_STATEMENT), {"l": fresh.member_id, "m": month, "k": "INVOICE", "no": number,
                                                "fy": fy, "t": 99_999_900})
    with pytest.raises(DBAPIError) as refused:
        await db_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert "an invoice's total is its lines plus tax" in str(refused.value.orig)
    await nested.rollback()


async def test_n5_a_tax_head_that_is_not_its_rate_on_the_lines_is_refused_at_commit(client, operator_key,
                                                                                     make_member_key, owner_conn,
                                                                                     network, db_session):
    _w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    fy = (await owner_conn.execute(text("SELECT financial_year FROM statements WHERE id = :s"), {"s": s.id})
          ).scalar_one()
    fresh, month = await _fresh_lab_month(make_member_key, owner_conn, "Taxed Lab – TEST ONLY")
    await db_session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": BILLING_LOCK})
    await db_session.execute(text("SELECT billing_mark_issue(:l, :m)"), {"l": fresh.member_id, "m": month})
    number = await _next_number(db_session, "NW", fy)
    nested = await db_session.begin_nested()
    sid = (await db_session.execute(text(
        "INSERT INTO statements (lab_member_id, billing_month, kind, invoice_no, financial_year, issued_on, due_on, plan, "
        "trial, price_list_version, supplier_name, supplier_gstin, supplier_state, supplier_address, recipient_name, "
        "sac_code, taxable_paise, cgst_rate_bp, cgst_paise, sgst_rate_bp, sgst_paise, igst_rate_bp, igst_paise, "
        "total_paise, issued_by_actor_type, issued_by) VALUES (:l, :m, 'TAX_INVOICE', :no, :fy, now()::date, "
        "now()::date + 15, 'STANDARD', false, 1, 'N', '29AAACN1234Q1Z6', 'KA', 'A', 'x', '998319', 1000, 900, 5000, "
        "900, 90, 0, 0, 6090, 'CLI', 'ops:x') RETURNING id"), {"l": fresh.member_id, "m": month, "no": number, "fy": fy})
    ).scalar_one()
    await db_session.execute(text("INSERT INTO statement_lines (statement_id, line_no, item, description, quantity, "
                                  "unit_paise, amount_paise) VALUES (:s, 1, 'PLAN_MONTHLY', 'x', 1, 1000, 1000)"),
                             {"s": sid})                          # the lines add up; CGST is ₹50.00, not 9 % of ₹10
    with pytest.raises(DBAPIError) as refused:
        await db_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert "each tax head is its rate on that value" in str(refused.value.orig)
    await nested.rollback()


async def test_n5_a_credit_note_written_by_sql_without_the_waiver_path_is_refused_f9(client, operator_key,
                                                                                    make_member_key, owner_conn,
                                                                                    network, db_session):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    fy = (await owner_conn.execute(text("SELECT financial_year FROM statements WHERE id = :s"), {"s": s.id})
          ).scalar_one()
    credit = ("INSERT INTO credit_notes (id, credit_note_no, financial_year, lab_member_id, kind, against_statement_id, "
              "waiver_reason, place_of_supply, taxable_paise, cgst_rate_bp, cgst_paise, sgst_rate_bp, sgst_paise, "
              "igst_rate_bp, igst_paise, total_paise, issued_on, issued_by_actor_type, issued_by) VALUES (:id, :no, "
              ":fy, :lab, 'WAIVER', :s, 'GOODWILL', 'KA', :t, 0, 0, 0, 0, 0, 0, :t, now()::date, 'CLI', 'ops:x')")
    nested = await db_session.begin_nested()
    number = await _next_number(db_session, "NWC", fy)
    await _raises(db_session, credit, {"id": uuid.uuid4(), "no": number, "fy": fy, "lab": w.near.member_id,
                                       "s": s.id, "t": 120_242},
                  name="a credit note is issued only by the waiver or issue path")
    await nested.rollback()
    # a mark for ₹1.00 never covers a note for the whole invoice
    nested = await db_session.begin_nested()
    note = uuid.uuid4()
    await db_session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": BILLING_LOCK})
    await db_session.execute(text("SELECT billing_mark_waiver(:n, :lab, :s, 100, 'GOODWILL', NULL, 'CLI', "
                                  "'ops:x')"), {"n": note, "lab": w.near.member_id, "s": s.id})
    number = await _next_number(db_session, "NWC", fy)
    await _raises(db_session, credit, {"id": note, "no": number, "fy": fy, "lab": w.near.member_id, "s": s.id,
                                       "t": 120_242},
                  name="a credit note is issued only by the waiver or issue path")
    await nested.rollback()


async def test_n5_the_waiver_path_writes_its_audit_row_with_the_note(client, operator_key, make_member_key, owner_conn,
                                                                     network):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    r = await client.post(f"/api/v1/admin/billing/statements/{s.id}/waive",
                          json={"amount_paise": 20_000, "reason": "DISPUTE_SETTLED"},
                          headers={**OP(operator_key), "Idempotency-Key": "n5-waive-0001"})
    assert r.status_code == 201, r.text
    rows = (await owner_conn.execute(text("SELECT subject_id, member_id, actor_type, detail FROM audit_events WHERE "
                                          "action = 'billing.waiver_issued'"))).all()
    assert [(x.subject_id, x.member_id, x.detail) for x in rows] == [
        (r.json()["credit_note_id"], w.near.member_id,
         {"credit_note_id": r.json()["credit_note_id"], "against_statement_id": str(s.id),
          "amount_paise": r.json()["total_paise"], "reason": "DISPUTE_SETTLED"})]


# =========================================================================== security M-1: an account never starts later


async def test_sec_m1_an_account_never_starts_after_the_current_india_month(make_member_key, owner_conn, db_session):
    lab = await approved_lab(make_member_key, owner_conn, name="Late Lab – TEST ONLY")
    await _raises(db_session, "INSERT INTO lab_billing_accounts (lab_member_id, billing_start_month) VALUES "
                  "(:l, '2030-01-01')", {"l": lab.member_id},
                  name="a billing account starts no later than the current India month")


# =========================================================================== security M-3: when a publication happened


async def test_sec_m3_a_publication_time_lies_between_the_order_and_now(client, make_member_key, owner_conn,
                                                                        db_session):
    w, order_id = await completed_order(client, make_member_key, owner_conn)
    report_id = (await owner_conn.execute(text("SELECT id FROM order_reports WHERE order_id = :o"),
                                          {"o": order_id})).scalar_one()
    await agree_abha(owner_conn, order_id, "AGREED")
    sql = ("INSERT INTO abha_publications (order_id, root_report_id, lab_member_id, published_at) VALUES "
           "(:o, :r, :l, CAST(CAST(:t AS text) AS timestamptz))")
    params = {"o": order_id, "r": report_id, "l": w.near.member_id}
    for when in ("2020-01-01T00:00:00+00", "2999-01-01T00:00:00+00"):
        await _raises(db_session, sql, {**params, "t": when}, name="published_at lies between the order and now")
    later = (await owner_conn.execute(text("SELECT (now() + interval '1 hour')::text"))).scalar_one()
    await _raises(db_session, sql, {**params, "t": later}, name="published_at lies between the order and now")
    async with db_session.begin_nested() as nested:
        await db_session.execute(text(sql.replace("CAST(CAST(:t AS text) AS timestamptz)", "now()")), params)
        await nested.rollback()


async def test_f11_an_abha_publication_needs_a_current_report(client, make_member_key, owner_conn, db_session):
    from tests.results_helpers import correct
    w, order_id = await completed_order(client, make_member_key, owner_conn)
    report_id = (await owner_conn.execute(text("SELECT id FROM order_reports WHERE order_id = :o"),
                                          {"o": order_id})).scalar_one()
    corrected = await correct(client, H(w.near), order_id, report_id, tests=("CBC", "HBA1C", "LIPID"))
    await agree_abha(owner_conn, order_id, "AGREED")
    # test-only: the correction marked withdrawn while the root stays superseded — reports exist, none is current
    # and the root itself is not withdrawn (only the "a current report" clause can refuse; the owner lifts the guards)
    await owner_conn.execute(text("ALTER TABLE order_reports DISABLE TRIGGER USER"))
    try:
        await owner_conn.execute(text("UPDATE order_reports SET withdrawn_at = now(), withdrawal_reason = 'WRONG_FILE', "
                                      "withdrawn_by = 'ops:x', withdrawn_by_actor_type = 'OPERATOR' WHERE id = :r"),
                                 {"r": corrected["id"]})
    finally:
        await owner_conn.execute(text("ALTER TABLE order_reports ENABLE TRIGGER USER"))
    await _raises(db_session, "INSERT INTO abha_publications (order_id, root_report_id, lab_member_id, published_at) "
                  "VALUES (:o, :r, :l, now())", {"o": order_id, "r": report_id, "l": w.near.member_id},
                  name="needs a released report")


# =========================================================================== security M-4: DELIVERED has a delivery time


async def test_sec_m4_delivered_needs_its_delivery_time(client, make_member_key, owner_conn, db_session):
    from tests.test_webhook_replay import _ehr_world, _order, _rows
    from tests.test_webhooks import new_secret, set_webhook
    w, ehr = await _ehr_world(client, make_member_key, owner_conn)
    await set_webhook(owner_conn, ehr.member_id, "http://127.0.0.1:9/hook")
    await new_secret(client, ehr)
    await _order(client, w, ehr, phone="+919812331901")
    [row] = await _rows(owner_conn, ehr.member_id)
    await _raises(db_session, "UPDATE webhook_deliveries SET status = 'DELIVERED', attempts = 1 WHERE id = :d",
                  {"d": row.id}, name="a DELIVERED delivery has its delivery time")
    async with db_session.begin_nested() as nested:
        await db_session.execute(text("UPDATE webhook_deliveries SET status = 'DELIVERED', attempts = 1, "
                                      "delivered_at = now() WHERE id = :d"), {"d": row.id})
        await nested.rollback()


# =========================================================================== security M-6 / F08 / F09: verified_at


async def test_sec_m6_verified_at_is_never_cleared_nor_future_dated(make_member_key, owner_conn, db_session):
    lab = await approved_lab(make_member_key, owner_conn, name="Verified Lab – TEST ONLY")
    for value in ("NULL", "now() + interval '1 hour'"):
        await _raises(db_session, f"UPDATE members SET verified_at = {value} WHERE id = :l", {"l": lab.member_id},
                      name="verified_at is set only to the present")


# =========================================================================== N-3: TDS awaited, in the database too


def _fy_now(day: date, back: int = 0) -> str:
    start = (day.year if day.month >= 4 else day.year - 1) - back
    return f"{start}-{(start + 1) % 100:02d}"


def _quarter(day: date) -> int:
    return {4: 1, 5: 1, 6: 1, 7: 2, 8: 2, 9: 2, 10: 3, 11: 3, 12: 3}.get(day.month, 4)


_TDS = ("INSERT INTO tds_awaited (lab_member_id, amount_paise, financial_year, quarter, recorded_by_actor_type, "
        "recorded_by, recorded_at, cancels_id) VALUES (:l, :a, :fy, :q, 'CLI', 'ops:x', "
        "coalesce(CAST(CAST(:at AS text) AS timestamptz), clock_timestamp()), CAST(:c AS uuid)) RETURNING id, "
        "recorded_at")


async def test_n3_the_database_refuses_an_implausible_tds_hold(client, operator_key, make_member_key, owner_conn,
                                                               network, db_session):
    w, _s = await _invoice(client, operator_key, make_member_key, owner_conn)
    lab = w.near.member_id
    day = (await owner_conn.execute(text("SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date"))).scalar_one()
    fy, q = _fy_now(day), _quarter(day)
    ok = {"l": lab, "a": 2_405, "fy": fy, "q": q, "at": None, "c": None}
    await _raises(db_session, _TDS, {**ok, "fy": "2099-00", "q": 4}, name="the current or the previous financial year")
    start = int(fy[:4])
    await _raises(db_session, _TDS, {**ok, "fy": f"{start}-{(start + 2) % 100:02d}"},
                  name="the current or the previous financial year")
    if q < 4:
        await _raises(db_session, _TDS, {**ok, "q": q + 1}, name="a quarter that has started")
    await _raises(db_session, _TDS, {**ok, "a": 120_243}, name="no more than the lab owes")
    pending = await make_member_key("LAB", "Pending Lab – TEST ONLY")
    await _raises(db_session, _TDS, {**ok, "l": pending.member_id, "a": 1}, name="an approved lab")
    async with db_session.begin_nested():
        row = (await db_session.execute(text(_TDS), {**ok, "at": "2020-01-01T00:00:00+00"})).one()
    assert row.recorded_at.year == day.year                                # the database's time, never the caller's
    other_lab, _o = await _invoice(client, operator_key, make_member_key, owner_conn, phone=None)
    await _raises(db_session, _TDS, {**ok, "l": other_lab.near.member_id, "c": row.id},
                  name="a cancel row repeats the hold it cancels")
    await _raises(db_session, _TDS, {**ok, "a": 2_000, "c": row.id}, name="a cancel row repeats the hold it cancels")
    async with db_session.begin_nested():
        await db_session.execute(text(_TDS), {**ok, "c": row.id})
    await _raises(db_session, _TDS, {**ok, "c": row.id}, name="uq_tds_awaited_cancels")
    prev_fy, prev_q = (fy, q - 1) if q > 1 else (_fy_now(day, back=1), 4)
    cert = await client.post(f"/api/v1/admin/billing/labs/{lab}/payments",
                             json={"amount_paise": 100, "method": "TDS_DEDUCTED", "reference": "CERT-DB-PREV",
                                   "received_on": day.isoformat(), "tds_financial_year": prev_fy,
                                   "tds_quarter": prev_q}, headers=OP(operator_key))
    assert cert.status_code == 201, cert.text
    await _raises(db_session, _TDS, {**ok, "fy": prev_fy, "q": prev_q, "a": 100},
                  name="a quarter whose certificate is recorded")


async def test_n3_a_certificate_names_its_quarter_in_the_database(client, operator_key, make_member_key, owner_conn,
                                                                  network, db_session):
    lab = await approved_lab(make_member_key, owner_conn, name="Certificate Lab – TEST ONLY")
    sql = ("INSERT INTO payments (lab_member_id, kind, amount_paise, method, provider, provider_ref, received_on, "
           "recorded_by_actor_type, recorded_by, tds_financial_year, tds_quarter) VALUES (:l, 'PAYMENT', 100, "
           "CAST(:m AS payment_method), 'manual', :r, now()::date, 'OPERATOR', 'ops:x', CAST(:fy AS text), "
           "CAST(:q AS smallint))")
    await _raises(db_session, sql, {"l": lab.member_id, "m": "TDS_DEDUCTED", "r": "CERT-DB-1", "fy": None, "q": None},
                  name="a TDS certificate names its financial year and quarter")
    await _raises(db_session, sql, {"l": lab.member_id, "m": "UPI", "r": "UPI-DB-1", "fy": "2026-27", "q": 3},
                  name="ck_payments_tds_quarter")


# =========================================================================== N-4: one reference per lab and class


async def test_n4_the_database_keeps_one_live_payment_per_reference_class(client, operator_key, make_member_key,
                                                                         owner_conn, network, db_session):
    lab = await approved_lab(make_member_key, owner_conn, name="Reference Lab – TEST ONLY")
    await _pay(client, operator_key, lab.member_id, 5_000, "UTR-DB-ABC1", date(2026, 11, 2))
    sql = ("INSERT INTO payments (lab_member_id, kind, amount_paise, method, provider, provider_ref, received_on, "
           "recorded_by_actor_type, recorded_by) VALUES (:l, 'PAYMENT', 5000, CAST(:m AS payment_method), :p, :r, "
           "now()::date, 'OPERATOR', 'ops:x')")
    for method, provider, ref in (("BANK_TRANSFER", "manual", "utr/db/abc1"), ("CHEQUE", "fake", "UTRDBABC1")):
        await _raises(db_session, sql, {"l": lab.member_id, "m": method, "p": provider, "r": ref},
                      name="a reference is used again only after its earlier payments were reversed")


# =========================================================================== the lab's own TDS view (spec M-5)


async def test_m5_the_lab_sees_its_tds_hold(client, operator_key, make_member_key, owner_conn, network):
    w, s = await _invoice(client, operator_key, make_member_key, owner_conn)
    day = (await owner_conn.execute(text("SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date"))).scalar_one()
    r = await client.post(f"/api/v1/admin/billing/labs/{w.near.member_id}/tds-awaited",
                          json={"amount_paise": 1_000, "financial_year": _fy_now(day), "quarter": _quarter(day)},
                          headers={**OP(operator_key), "Idempotency-Key": "m5-lab-view"})
    assert r.status_code == 201, r.text
    summary = (await client.get("/api/v1/lab/billing/summary", headers=H(w.near))).json()
    assert (summary["tds_held_paise"], summary["tds_held_until"]) == (1_000, r.json()["held_until"])
    assert date.fromisoformat(summary["tds_held_until"]) > s.issued_on + timedelta(days=30)
