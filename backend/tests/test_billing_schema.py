"""Plan 07 Task 2: the billing schema — India months in SQL, the ledger's roll-forward, append-only documents, labs only,
the price-list locks, exactly-once indexes, statement checks, the counters and the settings."""

from __future__ import annotations

import json
import random
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.billing_helpers import approved_lab, price_list
from tests.results_helpers import at_sample

BACKEND = Path(__file__).resolve().parents[1]


async def _raises(conn, sql: str, params: dict | None = None, *, name: str | None = None) -> str:
    """Run ``sql`` expecting a database error; with ``name``, the error must name that constraint (DONT-DO #79)."""
    with pytest.raises(DBAPIError) as caught:
        from sqlalchemy.ext.asyncio import AsyncSession
        if isinstance(conn, AsyncSession):
            async with conn.begin_nested():
                await conn.execute(text(sql), params or {})
        else:
            await conn.execute(text(sql), params or {})
    message = str(caught.value.orig)
    if name is not None:
        assert name in message, message
    return message


async def _statement(owner_conn, lab_id, month: date, **over) -> uuid.UUID:
    cols = {"lab_member_id": lab_id, "billing_month": month, "kind": "STATEMENT", "invoice_no": None,
            "financial_year": "2026-27", "issued_on": date(2026, 12, 1), "due_on": None, "plan": "FREE",
            "trial": False, "price_list_version": 1, "supplier_name": None, "supplier_gstin": None,
            "supplier_state": None, "supplier_address": None, "recipient_name": "Lab – TEST ONLY",
            "sac_code": "998319", "taxable_paise": 0, "cgst_rate_bp": 0, "cgst_paise": 0, "sgst_rate_bp": 0,
            "sgst_paise": 0, "igst_rate_bp": 0, "igst_paise": 0, "total_paise": 0, "issued_by_actor_type": "CLI",
            "issued_by": "ops:test", **over}
    names = ", ".join(cols)
    values = ", ".join(f"CAST(:{k} AS billing_document_kind)" if k == "kind" else
                       f"CAST(:{k} AS lab_plan)" if k == "plan" else f":{k}" for k in cols)
    return (await owner_conn.execute(text(f"INSERT INTO statements ({names}) VALUES ({values}) RETURNING id"),
                                     cols)).scalar_one()


async def _usage(conn, lab_id, order_id, occurred_at, usage_type="ORDER_COMPLETED", **extra):
    cols = {"lab_member_id": lab_id, "usage_type": usage_type, "order_id": order_id, "occurred_at": occurred_at,
            **extra}
    names = ", ".join(cols)
    values = ", ".join(f"CAST(:{k} AS usage_type)" if k == "usage_type" else f":{k}" for k in cols)
    return (await conn.execute(text(f"INSERT INTO usage_events ({names}) VALUES ({values}) "
                                    "RETURNING id, billing_month, late"), cols)).one()


# =========================================================================== India months


async def test_india_month_sql_matches_python_at_boundaries(db_session):
    from app.billing import money
    rng = random.Random(7)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    span = int((datetime(2028, 12, 31, tzinfo=timezone.utc) - start).total_seconds())
    instants = [datetime(2026, 11, 30, 18, 29, 59, tzinfo=timezone.utc),
                datetime(2026, 11, 30, 18, 30, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 31, 18, 30, 0, tzinfo=timezone.utc),
                datetime(2027, 3, 31, 18, 29, 59, tzinfo=timezone.utc),
                datetime(2027, 3, 31, 18, 30, 0, tzinfo=timezone.utc)]
    instants += [start + timedelta(seconds=rng.randrange(span)) for _ in range(200)]
    for zone in ("UTC", "America/Los_Angeles"):
        await db_session.execute(text(f"SET TIME ZONE '{zone}'"))
        for moment in instants:
            sql = (await db_session.execute(text("SELECT india_month(:t)"), {"t": moment})).scalar_one()
            assert sql == money.india_month(moment), (zone, moment)
    await db_session.execute(text("SET TIME ZONE 'UTC'"))


# =========================================================================== the ledger


async def test_row_for_a_billed_month_rolls_forward_marked_late(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await _statement(owner_conn, w.near.member_id, date(2026, 11, 1))
    moment = datetime(2026, 11, 15, 6, 0, tzinfo=timezone.utc)
    rolled = await _usage(owner_conn, w.near.member_id, order_id, moment)
    assert (rolled.billing_month, rolled.late) == (date(2026, 12, 1), True)
    # A lab with no statement keeps the row's own month (review round 1, K-4: a reversal now names a completion of
    # the same order and lab, so the other lab's row is its own completion of another order).
    w2, order2 = await at_sample(client, make_member_key, owner_conn, phone="+919812300488")
    on_time = await _usage(owner_conn, w2.near.member_id, order2, moment)
    assert (on_time.billing_month, on_time.late) == (date(2026, 11, 1), False)
    # A row for a month AFTER the last statement keeps its own month.
    send = (await owner_conn.execute(text("SELECT current_send_id FROM orders WHERE id = :o"),
                                     {"o": order_id})).scalar_one()
    later = await _usage(owner_conn, w.near.member_id, order_id, datetime(2027, 1, 5, tzinfo=timezone.utc),
                         usage_type="API_ORDER_RECEIVED", send_id=send)
    assert (later.billing_month, later.late) == (date(2027, 1, 1), False)


async def test_ledger_and_documents_are_append_only(client, make_member_key, owner_conn, db_session):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    lab = w.near.member_id
    await price_list(owner_conn)
    await owner_conn.execute(text(
        "INSERT INTO lab_plan_assignments (lab_member_id, plan, effective_from, reason, assigned_by_actor_type, "
        "assigned_by) VALUES (:l, 'STANDARD', '2026-11-01', 'test', 'CLI', 'ops:test')"), {"l": lab})
    usage = await _usage(owner_conn, lab, order_id, datetime(2026, 11, 2, tzinfo=timezone.utc))
    from tests.conftest import _owner_engine
    engine = _owner_engine()
    async with engine.begin() as conn:       # review round 1 (K-4): lines only in the issuing transaction
        statement = await _statement(conn, lab, date(2026, 11, 1))
        await conn.execute(text(
            "INSERT INTO statement_lines (statement_id, line_no, item, description, quantity, unit_paise, "
            "amount_paise) VALUES (:s, 1, 'PLAN_MONTHLY', 'Free plan', 1, 0, 0)"), {"s": statement})
        await conn.execute(text(
            "INSERT INTO statement_usage (usage_event_id, statement_id, unit_paise) VALUES (:u, :s, 0)"),
            {"u": usage.id, "s": statement})
    await engine.dispose()
    await owner_conn.execute(text(
        "INSERT INTO payments (lab_member_id, kind, amount_paise, method, provider, provider_ref, received_on, "
        "recorded_by_actor_type, recorded_by) VALUES (:l, 'PAYMENT', 100, 'UPI', 'manual', 'UPI-1', '2026-11-03', "
        "'CLI', 'ops:test')"), {"l": lab})
    tables = ("usage_events", "statements", "statement_lines", "credit_notes", "payments", "billing_price_lists",
              "lab_plan_assignments", "statement_usage", "billing_reminders")
    for table in tables:
        await _raises(db_session, f"UPDATE {table} SET id = id", name="permission denied")
        await _raises(db_session, f"DELETE FROM {table}", name="permission denied")
    for table in ("usage_events", "statements", "statement_lines", "payments", "billing_price_lists",
                  "lab_plan_assignments", "statement_usage"):
        await _raises(owner_conn, f"UPDATE {table} SET id = id", name="append-only")
        await _raises(owner_conn, f"DELETE FROM {table}", name="append-only")


async def test_billing_rows_belong_to_labs_only(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    from tests.test_lab_list import approved_app
    app = await approved_app(make_member_key, owner_conn, "EHR")
    for not_a_lab in (w.clinic.member_id, app.member_id):
        await _raises(owner_conn, "INSERT INTO usage_events (lab_member_id, usage_type, order_id, occurred_at) "
                      "VALUES (:l, 'ORDER_COMPLETED', :o, now())", {"l": not_a_lab, "o": order_id},
                      name="billing rows belong to labs only")
        await _raises(owner_conn, "INSERT INTO payments (lab_member_id, kind, amount_paise, method, provider, "
                      "provider_ref, received_on, recorded_by_actor_type, recorded_by) VALUES (:l, 'PAYMENT', 1, "
                      "'UPI', 'manual', 'R-1', '2026-11-01', 'CLI', 'ops:test')", {"l": not_a_lab},
                      name="billing rows belong to labs only")
        await _raises(owner_conn, "INSERT INTO lab_plan_assignments (lab_member_id, plan, effective_from, reason, "
                      "assigned_by_actor_type, assigned_by) VALUES (:l, 'FREE', '2026-11-01', 'x', 'CLI', 'ops:test')",
                      {"l": not_a_lab}, name="billing rows belong to labs only")
        await _raises(owner_conn, "INSERT INTO lab_billing_accounts (lab_member_id, billing_start_month) "
                      "VALUES (:l, '2026-11-01')", {"l": not_a_lab}, name="billing rows belong to labs only")


async def test_price_list_checks(owner_conn):
    base = ("INSERT INTO billing_price_lists (version, effective_from, standard_monthly_paise, api_monthly_paise, "
            "order_completed_paise, abha_report_paise, api_order_paise, per_order_fee_enabled, gst_rate_bp, sac_code, "
            "source_note, content_sha256, loaded_by_actor_type, loaded_by) VALUES (9, :ef, 0, 0, :oc, :abha, :apio, "
            ":fee, 1800, '998319', 'x', :sha, 'CLI', 'ops:test')")
    ok = {"ef": date(2026, 11, 1), "oc": 0, "abha": 0, "apio": 0, "fee": False, "sha": "a" * 64}
    await _raises(owner_conn, base, {**ok, "oc": 1000}, name="ck_billing_price_lists_fee_lock")
    await _raises(owner_conn, base, {**ok, "abha": 1, "fee": True}, name="ck_billing_price_lists_count_only")
    await _raises(owner_conn, base, {**ok, "apio": 1, "fee": True}, name="ck_billing_price_lists_count_only")
    await _raises(owner_conn, base, {**ok, "ef": date(2026, 11, 2)}, name="ck_billing_price_lists_month")
    await owner_conn.execute(text(base), {**ok, "oc": 1000, "fee": True})      # the fee with its flag: allowed


async def test_usage_shape_and_once_indexes(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    lab = w.near.member_id
    moment = datetime(2026, 11, 2, tzinfo=timezone.utc)
    first = await _usage(owner_conn, lab, order_id, moment)
    await _raises(owner_conn, "INSERT INTO usage_events (lab_member_id, usage_type, order_id, occurred_at) VALUES "
                  "(:l, 'ORDER_COMPLETED', :o, now())", {"l": lab, "o": order_id}, name="uq_usage_events_completed")
    await _usage(owner_conn, lab, order_id, moment, usage_type="ORDER_COMPLETED_REVERSED", reverses_id=first.id)
    await _raises(owner_conn, "INSERT INTO usage_events (lab_member_id, usage_type, order_id, occurred_at, "
                  "reverses_id) VALUES (:l, 'ORDER_COMPLETED_REVERSED', :o, now(), :r)",
                  {"l": lab, "o": order_id, "r": first.id}, name="uq_usage_events_reversed")
    await _raises(owner_conn, "INSERT INTO usage_events (lab_member_id, usage_type, order_id, occurred_at) VALUES "
                  "(:l, 'ORDER_COMPLETED_REVERSED', :o, now())", {"l": lab, "o": order_id},
                  name="ck_usage_events_reversal")
    await _raises(owner_conn, "INSERT INTO usage_events (lab_member_id, usage_type, order_id, occurred_at) VALUES "
                  "(:l, 'API_ORDER_RECEIVED', :o, now())", {"l": lab, "o": order_id}, name="ck_usage_events_send")
    send = (await owner_conn.execute(text("SELECT current_send_id FROM orders WHERE id = :o"),
                                     {"o": order_id})).scalar_one()
    await _usage(owner_conn, lab, order_id, moment, usage_type="API_ORDER_RECEIVED", send_id=send)
    await _raises(owner_conn, "INSERT INTO usage_events (lab_member_id, usage_type, order_id, occurred_at, send_id) "
                  "VALUES (:l, 'API_ORDER_RECEIVED', :o, now(), :s)", {"l": lab, "o": order_id, "s": send},
                  name="uq_usage_events_send")


async def test_statement_checks(make_member_key, owner_conn):
    lab = await approved_lab(make_member_key, owner_conn)
    # Review round 1 (K-4): an invoice number must be the one its counter just issued — issue NW/2627/00001 first, so
    # each refusal below is the CHECK under test (DONT-DO #79).
    await owner_conn.execute(text("INSERT INTO document_counters (series, financial_year, next_no, kind) VALUES "
                                  "('NW', '2026-27', 1, 'INVOICE')"))
    await owner_conn.execute(text("UPDATE document_counters SET next_no = 2 WHERE series = 'NW'"))
    supplier = {"supplier_name": "Network – TEST", "supplier_state": "KA", "supplier_address": "1 Road"}
    month = date(2026, 11, 1)
    with pytest.raises(DBAPIError) as caught:
        await _statement(owner_conn, lab.member_id, month, total_paise=1, taxable_paise=1)
    assert "ck_statements_kind_total" in str(caught.value.orig)
    with pytest.raises(DBAPIError) as caught:
        await _statement(owner_conn, lab.member_id, month, kind="TAX_INVOICE", invoice_no="NW/2627/00001",
                         due_on=date(2026, 12, 16), taxable_paise=1000, cgst_paise=90, sgst_paise=90,
                         total_paise=1180, **supplier)
    assert "ck_statements_tax_invoice" in str(caught.value.orig)
    with pytest.raises(DBAPIError) as caught:
        await _statement(owner_conn, lab.member_id, month, kind="INVOICE", invoice_no="NW/2627/00001",
                         due_on=date(2026, 12, 16), taxable_paise=1000, total_paise=1001, **supplier)
    assert "ck_statements_total" in str(caught.value.orig)
    with pytest.raises(DBAPIError) as caught:
        await _statement(owner_conn, lab.member_id, month, kind="TAX_INVOICE", invoice_no="NW/2627/00001",
                         due_on=date(2026, 12, 16), supplier_gstin="29AAACN1234Q1Z6", taxable_paise=1000,
                         cgst_paise=90, igst_paise=180, total_paise=1270, **supplier)
    assert "ck_statements_one_tax_kind" in str(caught.value.orig)
    with pytest.raises(DBAPIError) as caught:
        await _statement(owner_conn, lab.member_id, month, kind="INVOICE", invoice_no=None, due_on=None,
                         taxable_paise=1000, total_paise=1000, **supplier)
    assert "ck_statements_kind_number" in str(caught.value.orig)
    await _statement(owner_conn, lab.member_id, month, kind="TAX_INVOICE", invoice_no="NW/2627/00001",
                     due_on=date(2026, 12, 16), supplier_gstin="29AAACN1234Q1Z6", taxable_paise=1000, cgst_paise=90,
                     sgst_paise=90, total_paise=1180, **supplier)
    with pytest.raises(DBAPIError) as caught:
        await _statement(owner_conn, lab.member_id, month)
    assert "uq_statements_lab_month" in str(caught.value.orig)


async def test_counters_move_up_by_one_and_accounts_keep_their_start(make_member_key, owner_conn, db_session):
    """DONT-DO #53: the two granted columns have their legal changes written as triggers."""
    lab = await approved_lab(make_member_key, owner_conn)
    await owner_conn.execute(text("INSERT INTO document_counters (series, financial_year, next_no, kind) "
                                  "VALUES ('NW', '2026-27', 1, 'INVOICE')"))
    await owner_conn.execute(text("INSERT INTO lab_billing_accounts (lab_member_id, billing_start_month) "
                                  "VALUES (:l, india_month(now()))"), {"l": lab.member_id})
    await _raises(db_session, "UPDATE document_counters SET next_no = next_no + 2", name="only moves up by one")
    await _raises(db_session, "UPDATE document_counters SET next_no = next_no - 1", name="only moves up by one")
    await _raises(db_session, "UPDATE document_counters SET financial_year = '2027-28'", name="permission denied")
    await _raises(db_session, "DELETE FROM document_counters", name="permission denied")
    # review round 2 (L-4): +1 is the only legal move — and only together with its document (refused at commit)
    async with db_session.begin_nested() as nested:
        await db_session.execute(text("UPDATE document_counters SET next_no = next_no + 1"))
        await _raises(db_session, "SET CONSTRAINTS ALL IMMEDIATE", name="moves only with its document")
        await nested.rollback()
    await _raises(db_session, "UPDATE lab_billing_accounts SET billing_start_month = '2026-10-01'",
                  name="permission denied")
    await _raises(db_session, "UPDATE lab_billing_accounts SET gstin = 'nonsense'", name="ck_lab_billing_accounts_gstin")
    await db_session.execute(text("UPDATE lab_billing_accounts SET gstin = '29ABCDE1234F1ZW'"))
    await db_session.commit()
    row = (await owner_conn.execute(text("SELECT profile_version, updated_at > created_at FROM lab_billing_accounts"))
           ).one()
    assert row[0] == 2 and row[1]
    assert (await owner_conn.execute(text("SELECT next_no FROM document_counters"))).scalar_one() == 1
    await _raises(owner_conn, "UPDATE lab_billing_accounts SET billing_start_month = '2026-10-01'",
                  name="keeps its lab, start month")


def test_the_migration_keeps_the_billing_lock_number():
    from app.billing.models import BILLING_LOCK, BILLING_TABLES
    source = (BACKEND / "alembic" / "versions" / "0052_billing.py").read_text()
    import re
    assert int(re.search(r"^BILLING_LOCK = (0x[0-9A-Fa-f]+)$", source, re.M).group(1), 16) == BILLING_LOCK
    for table in BILLING_TABLES:
        assert f'"{table}"' in source, table


# =========================================================================== settings and the seed

_KEYS = {"DATABASE_URL": "postgresql+asyncpg://u:p@localhost/x", "PII_HMAC_KEY": "a" * 64,
         "PII_ENCRYPTION_KEY": "ZmDfcTF7_60GrrY167zsiPd67pEvs0aGOv2oasOM1Pg=", "AUDIT_REF_KEY": "b" * 64}
_STORAGE = {"STORAGE_ENDPOINT_URL": "http://127.0.0.1:9450", "STORAGE_BUCKET": "b", "STORAGE_ACCESS_KEY": "k",
            "STORAGE_SECRET_KEY": "s"}


def test_settings_refuse_fake_provider_and_bad_gstin_in_production(monkeypatch):
    from app.config import Settings
    for name in ("MIGRATION_DATABASE_URL", "PII_HMAC_KEY_PREVIOUS", "PII_ENCRYPTION_KEY_PREVIOUS"):
        monkeypatch.delenv(name, raising=False)
    production = {**_KEYS, **_STORAGE, "ENVIRONMENT": "production"}
    assert Settings(_env_file=None, **production).PAYMENT_PROVIDER == "manual"     # the baseline builds
    with pytest.raises(ValidationError) as caught:
        Settings(_env_file=None, **production, PAYMENT_PROVIDER="fake")
    assert "PAYMENT_PROVIDER=fake" in str(caught.value)
    assert Settings(_env_file=None, **_KEYS, ENVIRONMENT="local", PAYMENT_PROVIDER="fake").PAYMENT_PROVIDER == "fake"
    with pytest.raises(ValidationError) as caught:
        Settings(_env_file=None, **_KEYS, ENVIRONMENT="local", NETWORK_GSTIN="29AAACN1234Q1Z6", NETWORK_STATE="TN")
    assert "NETWORK_GSTIN must belong to NETWORK_STATE" in str(caught.value)
    with pytest.raises(ValidationError) as caught:
        Settings(_env_file=None, **_KEYS, ENVIRONMENT="local", NETWORK_GSTIN="29AAACN1234Q1Z7", NETWORK_STATE="KA")
    assert "not a valid GSTIN" in str(caught.value) and "29AAACN1234Q1Z7" not in str(caught.value)
    good = Settings(_env_file=None, **_KEYS, ENVIRONMENT="local", NETWORK_GSTIN="29AAACN1234Q1Z6", NETWORK_STATE="KA")
    assert good.NETWORK_STATE == "KA"
    assert Settings(_env_file=None, **_KEYS, ENVIRONMENT="local", NETWORK_GSTIN="").NETWORK_GSTIN is None
    for bad in ("NW1", "nw", "", "NWCXY"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **_KEYS, ENVIRONMENT="local", BILLING_INVOICE_PREFIX=bad)


def test_price_list_v1_seed_is_zero():
    data = json.loads((BACKEND / "app" / "billing" / "data" / "price-list-v1.json").read_text())
    assert data["effective_from"] == "2026-11"
    assert all(data[k] == 0 for k in ("standard_monthly_paise", "api_monthly_paise", "order_completed_paise",
                                      "abha_report_paise", "api_order_paise"))
    assert data["per_order_fee_enabled"] is False and data["gst_rate_bp"] == 1800 and data["sac_code"] == "998319"
    source = (BACKEND / "alembic" / "versions" / "0052_billing.py").read_text()
    assert '"price-list-v1.json"' in source and "INSERT INTO billing_price_lists" in source


async def test_a_downgrade_below_billing_refuses_while_billing_records_exist(make_member_key, owner_conn):
    """DONT-DO #72: tax records are never dropped by a downgrade — refused before the first step, nothing changed."""
    import os
    import subprocess
    import sys

    from app.db import dispose_engines
    from tests.conftest import TEST_MIGRATION_DATABASE_URL
    lab = await approved_lab(make_member_key, owner_conn)
    await owner_conn.execute(text(
        "INSERT INTO lab_plan_assignments (lab_member_id, plan, effective_from, reason, assigned_by_actor_type, "
        "assigned_by) VALUES (:l, 'STANDARD', '2026-11-01', 'test', 'CLI', 'ops:test')"), {"l": lab.member_id})
    version = (await owner_conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
    await dispose_engines()
    env = {**os.environ, "MIGRATION_DATABASE_URL": TEST_MIGRATION_DATABASE_URL}
    down = subprocess.run([sys.executable, "-m", "alembic", "downgrade", "0051_family_round3"], cwd=str(BACKEND),
                          env=env, capture_output=True, text=True, timeout=300)
    assert down.returncode != 0 and "billing records exist" in down.stderr and "Nothing was downgraded" in down.stderr
    assert (await owner_conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one() == version
    assert (await owner_conn.execute(text("SELECT count(*) FROM lab_plan_assignments"))).scalar_one() == 1
