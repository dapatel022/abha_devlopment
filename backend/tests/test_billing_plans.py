"""Plan 07 Task 3: versioned price lists (P7-1, P7-2) and plan assignments (P7-5, P7-6)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import text

from app.errors import ApiError
from tests.billing_helpers import approved_lab, current_india_month, price_list
from tests.catalogue_helpers import OP, H
from tests.test_rotation import _cli

BACKEND = Path(__file__).resolve().parents[1]


def _list(month: date, **over) -> dict:
    from app.billing.money import format_month
    return {"effective_from": format_month(month), "standard_monthly_paise": 0, "api_monthly_paise": 0,
            "order_completed_paise": 0, "abha_report_paise": 0, "api_order_paise": 0, "per_order_fee_enabled": False,
            "gst_rate_bp": 1800, "sac_code": "998319", "source_note": "test", **over}


async def _load(data: dict):
    from app.billing import prices
    from app.db import SessionLocal
    async with SessionLocal() as s:
        row, created = await prices.load_price_list(s, prices.PriceListIn(**data), actor_type="CLI", actor="ops:test")
        version = row.version
        await s.commit()
        return version, created


async def _audits(owner_conn, action: str) -> list[dict]:
    return list((await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = :a ORDER BY occurred_at"),
                                          {"a": action})).scalars())


async def _latest(owner_conn) -> int:
    """The session's FIRST test still sees the migration's seed v1; the suite truncates it after that (ruling R7-3)."""
    return (await owner_conn.execute(text("SELECT coalesce(max(version), 0) FROM billing_price_lists"))).scalar_one()


async def test_load_price_list_creates_then_is_idempotent(owner_conn):
    if await _latest(owner_conn) == 0:
        await price_list(owner_conn, effective_from=date(2026, 11, 1))      # the seed v1 (truncated after each test)
    month = await current_india_month(owner_conn)
    assert await _load(_list(month)) == (2, True)
    assert await _load(_list(month)) == (2, False)
    assert await _audits(owner_conn, "billing.price_list_loaded") == [
        {"version": 2, "effective_from": f"{month:%Y-%m}", "per_order_fee_enabled": False}]


async def test_the_seed_hash_is_the_loaders_hash():
    """The migration hashes the v1 file with its own copy of the rule: loading the v1 file again changes nothing."""
    import importlib.util

    from app.billing import prices
    data = json.loads((BACKEND / "app" / "billing" / "data" / "price-list-v1.json").read_text())
    spec = importlib.util.spec_from_file_location("m0052", BACKEND / "alembic" / "versions" / "0052_billing.py")
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert prices.content_sha256(prices.PriceListIn(**data)) == migration.content_sha256(data)


async def test_per_order_fee_needs_the_environment_switch(owner_conn, monkeypatch):
    from app.config import get_settings
    month = await current_india_month(owner_conn)
    data = _list(month, per_order_fee_enabled=True, order_completed_paise=1000)
    base = await _latest(owner_conn)
    with pytest.raises(ApiError) as caught:
        await _load(data)
    assert (caught.value.status_code, caught.value.code) == (422, "PER_ORDER_FEE_NOT_ALLOWED")
    assert await _latest(owner_conn) == base
    monkeypatch.setattr(get_settings(), "BILLING_PER_ORDER_FEE_ALLOWED", True)
    with pytest.raises(ApiError) as caught:                       # review round 3 (spec M-7): a price needs a contact
        await _load(data)
    assert (caught.value.status_code, caught.value.code) == (409, "SUPPORT_CONTACT_MISSING")
    monkeypatch.setattr(get_settings(), "NETWORK_SUPPORT_EMAIL", "billing@example.org")
    assert await _load(data) == (base + 1, True)


def test_price_list_in_refuses_count_only_prices_and_a_fee_without_its_flag():
    from pydantic import ValidationError

    from app.billing import prices
    for over in ({"abha_report_paise": 1}, {"api_order_paise": 1}, {"order_completed_paise": 1},
                 {"sac_code": "99831"}, {"gst_rate_bp": 2801}, {"standard_monthly_paise": -1}, {"extra": 1}):
        with pytest.raises(ValidationError):
            prices.PriceListIn(**_list(date(2026, 11, 1), **over))


async def test_price_list_never_into_a_billed_or_past_month(make_member_key, owner_conn):
    from app.billing.money import previous_month
    month = await current_india_month(owner_conn)
    with pytest.raises(ApiError) as caught:
        await _load(_list(previous_month(month)))
    assert (caught.value.status_code, caught.value.code) == (422, "MONTH_IN_THE_PAST")
    lab = await approved_lab(make_member_key, owner_conn)
    await owner_conn.execute(text(
        "INSERT INTO statements (lab_member_id, billing_month, kind, financial_year, issued_on, plan, trial, "
        "price_list_version, recipient_name, sac_code, taxable_paise, cgst_rate_bp, cgst_paise, sgst_rate_bp, "
        "sgst_paise, igst_rate_bp, igst_paise, total_paise, issued_by_actor_type, issued_by) VALUES (:l, :m, "
        "'STATEMENT', '2026-27', :m, 'FREE', false, 1, 'x', '998319', 0, 0, 0, 0, 0, 0, 0, 0, 'CLI', 'ops:test')"),
        {"l": lab.member_id, "m": month})
    with pytest.raises(ApiError) as caught:
        await _load(_list(month))
    assert (caught.value.status_code, caught.value.code) == (409, "MONTH_ALREADY_BILLED")


async def test_price_list_columns_are_pinned(owner_conn):
    """P7-2/P5-17: no column could make a fee depend on the sender, the doctor, the clinic or the order's value."""
    columns = set((await owner_conn.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'billing_price_lists'"))).scalars())
    assert columns == {"id", "version", "effective_from", "standard_monthly_paise", "api_monthly_paise",
                       "order_completed_paise", "abha_report_paise", "api_order_paise", "per_order_fee_enabled",
                       "gst_rate_bp", "sac_code", "source_note", "content_sha256", "loaded_by_actor_type", "loaded_by",
                       "loaded_at"}
    for column in columns:
        assert not any(word in column for word in ("sender", "doctor", "clinic", "value", "percent", "app_", "kind"))


async def _plan(lab_id, month):
    from app.billing import plans
    from app.db import SessionLocal
    async with SessionLocal() as s:
        return await plans.plan_in_month(s, lab_id, month)


async def _assign(owner_conn, lab_id, plan, effective_from, trial_until=None):
    await owner_conn.execute(text(
        "INSERT INTO lab_plan_assignments (lab_member_id, plan, effective_from, trial_until, reason, "
        "assigned_by_actor_type, assigned_by) VALUES (:l, CAST(:p AS lab_plan), :e, :t, 'test', 'CLI', 'ops:test')"),
        {"l": lab_id, "p": plan, "e": effective_from, "t": trial_until})


async def test_plan_in_month_rules(make_member_key, owner_conn):
    from app.billing.models import LabPlan
    lab = await approved_lab(make_member_key, owner_conn)
    m = date(2026, 12, 1)
    nothing = await _plan(lab.member_id, m)
    assert (nothing.plan, nothing.trial, nothing.assignment_id) == (LabPlan.FREE, False, None)
    await _assign(owner_conn, lab.member_id, "STANDARD", m, m)
    on_trial = await _plan(lab.member_id, m)
    assert (on_trial.plan, on_trial.trial) == (LabPlan.STANDARD, True)
    after = await _plan(lab.member_id, date(2027, 1, 1))
    assert (after.plan, after.trial) == (LabPlan.STANDARD, False)
    before = await _plan(lab.member_id, date(2026, 11, 1))
    assert before.plan == LabPlan.FREE
    await _assign(owner_conn, lab.member_id, "API", m)
    assert (await _plan(lab.member_id, m)).plan == LabPlan.API              # same month: the higher seq wins
    await _assign(owner_conn, lab.member_id, "FREE", date(2026, 11, 1))     # an older month never overrides a later one
    assert (await _plan(lab.member_id, m)).plan == LabPlan.API


def _assign_body(month: date, plan="STANDARD", trial: date | None = None, reason="ecosystem trial") -> dict:
    return {"plan": plan, "effective_from": f"{month:%Y-%m}", "trial_until": f"{trial:%Y-%m}" if trial else None,
            "reason": reason}


async def test_assign_plan_refusals(client, operator_key, make_member_key, owner_conn):
    from app.billing.money import next_month, previous_month
    from tests.test_lab_list import approved_clinic
    month = await current_india_month(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn)
    other = await approved_lab(make_member_key, owner_conn, name="Other Lab – TEST ONLY")
    clinic = await approved_clinic(make_member_key, owner_conn)

    keys = iter(range(1, 100))

    async def post(member_id, body):           # review round 1 (security M-7): every call its own Idempotency-Key
        return await client.post(f"/api/v1/admin/billing/labs/{member_id}/plan", json=body,
                                 headers={**OP(operator_key), "Idempotency-Key": f"plan-refusal-{next(keys)}"})
    r = await post(clinic.member_id, _assign_body(month))
    assert (r.status_code, r.json()["detail"]["code"]) == (404, "LAB_NOT_FOUND")
    r = await post(lab.member_id, _assign_body(previous_month(month)))
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "MONTH_IN_THE_PAST")
    r = await post(lab.member_id, _assign_body(next_month(month), trial=month))
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "TRIAL_BEFORE_START")
    r = await post(lab.member_id, _assign_body(month, reason="call 98765 43210"))
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "IDENTIFIER_IN_TEXT")
    r = await post(lab.member_id, {**_assign_body(month), "effective_from": "2026-13"})
    assert r.status_code == 422
    await owner_conn.execute(text(
        "INSERT INTO statements (lab_member_id, billing_month, kind, financial_year, issued_on, plan, trial, "
        "price_list_version, recipient_name, sac_code, taxable_paise, cgst_rate_bp, cgst_paise, sgst_rate_bp, "
        "sgst_paise, igst_rate_bp, igst_paise, total_paise, issued_by_actor_type, issued_by) VALUES (:l, :m, "
        "'STATEMENT', '2026-27', :m, 'FREE', false, 1, 'x', '998319', 0, 0, 0, 0, 0, 0, 0, 0, 'CLI', 'ops:test')"),
        {"l": lab.member_id, "m": month})
    r = await post(lab.member_id, _assign_body(month))
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "MONTH_ALREADY_BILLED")
    assert (await post(lab.member_id, _assign_body(next_month(month)))).status_code == 201
    assert (await post(other.member_id, _assign_body(month))).status_code == 201     # another lab is not blocked
    unapproved = await make_member_key("LAB", "Pending Lab – TEST ONLY")
    r = await post(unapproved.member_id, _assign_body(month))
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "LAB_NOT_APPROVED")


async def test_assign_plan_is_operator_only_and_audited(client, operator_key, make_member_key, owner_conn):
    month = await current_india_month(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn)
    url = f"/api/v1/admin/billing/labs/{lab.member_id}/plan"
    r = await client.post(url, json=_assign_body(month), headers=H(lab))
    assert r.status_code == 403
    r = await client.post(url, json=_assign_body(month), headers={"X-API-Key": operator_key.raw})
    assert (r.status_code, r.json()["detail"]["code"]) == (400, "ACTOR_REQUIRED")
    r = await client.post(url, json=_assign_body(month), headers={**OP(operator_key), "Idempotency-Key": "plan-a-1"})
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["billing_plan"] == "STANDARD" and out["effective_from"] == f"{month:%Y-%m}" and out["trial_until"] is None
    # The payload layer stores no null keys (plan 01 rule): "trial_until": null is absent from the stored detail.
    assert await _audits(owner_conn, "billing.plan_assigned") == [{"plan": "STANDARD",
                                                                   "effective_from": f"{month:%Y-%m}"}]
    account = (await owner_conn.execute(text("SELECT billing_start_month FROM lab_billing_accounts WHERE "
                                             "lab_member_id = :l"), {"l": lab.member_id})).scalar_one()
    assert account == month                     # approved this month (verified_at = now())
    r = await client.post(url, json=_assign_body(month, plan="API", trial=month),
                          headers={**OP(operator_key), "Idempotency-Key": "plan-a-2"})
    assert r.status_code == 201 and r.json()["trial_until"] == f"{month:%Y-%m}"
    listed = await client.get("/api/v1/admin/billing/price-lists", headers=OP(operator_key))
    assert listed.status_code == 200


async def test_price_lists_route_lists_newest_first(client, operator_key, owner_conn):
    base = await _latest(owner_conn)
    await price_list(owner_conn, effective_from=date(2026, 11, 1))
    await price_list(owner_conn, standard=99_900)
    r = await client.get("/api/v1/admin/billing/price-lists", headers=OP(operator_key))
    assert r.status_code == 200
    items = r.json()["items"]
    assert [i["price_list_version"] for i in items][:2] == [base + 2, base + 1]
    assert items[0]["standard_monthly_paise"] == 99_900


async def test_load_price_list_command(owner_conn):
    import tempfile
    tmp_path = Path(tempfile.mkdtemp(prefix="billing-cli-"))
    month = await current_india_month(owner_conn)
    base = await _latest(owner_conn)
    path = tmp_path / "v.json"
    path.write_text(json.dumps(_list(month)))
    first = _cli("load-price-list", "--file", str(path), "--actor", "ops:test", "--dry-run")
    assert first.returncode == 0 and "dry run" in first.stdout, first.stderr
    assert await _latest(owner_conn) == base
    created = _cli("load-price-list", "--file", str(path), "--actor", "ops:test")
    assert created.returncode == 0 and created.stdout.strip() == f"version {base + 1} (created)", created.stderr
    again = _cli("load-price-list", "--file", str(path), "--actor", "ops:test")
    assert again.stdout.strip() == f"version {base + 1} (unchanged)"
    path.write_text(json.dumps(_list(month, per_order_fee_enabled=True, order_completed_paise=1000)))
    refused = _cli("load-price-list", "--file", str(path), "--actor", "ops:test")
    assert refused.returncode == 2 and "PER_ORDER_FEE_NOT_ALLOWED" in refused.stderr
