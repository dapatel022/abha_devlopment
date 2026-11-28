"""Plan 07 Task 5: statements, tax invoices, credit notes and waivers (P7-10..P7-14, P7-24, P7-26)."""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import text

from app.errors import ApiError
from tests.billing_helpers import approved_lab, completed_order, current_india_month, price_list, sweep
from tests.catalogue_helpers import OP
from tests.orders_helpers import body, key_headers, place
from tests.results_helpers import H, add_report, at_sample

NETWORK = {"NETWORK_LEGAL_NAME": "Order Network – TEST", "NETWORK_GSTIN": "29AAACN1234Q1Z6", "NETWORK_STATE": "KA",
           "NETWORK_ADDRESS": "1 Test Road, Bengaluru 560034", "BILLING_PER_ORDER_FEE_ALLOWED": True}


@pytest.fixture
def network(monkeypatch):
    from app.config import get_settings
    from app.india import IndianState
    s = get_settings()
    for name, value in NETWORK.items():
        monkeypatch.setattr(s, name, IndianState(value) if name == "NETWORK_STATE" else value)
    return s


async def _prices(owner_conn, effective_from: date | None = None):
    return await price_list(owner_conn, effective_from=effective_from, standard=99_900, api=199_900,
                            order_completed=1_000)


async def _assign(owner_conn, lab_id, plan: str, month: date, trial: date | None = None):
    await owner_conn.execute(text(
        "INSERT INTO lab_plan_assignments (lab_member_id, plan, effective_from, trial_until, reason, "
        "assigned_by_actor_type, assigned_by) VALUES (:l, CAST(:p AS lab_plan), :e, :t, 'test', 'CLI', 'ops:test')"),
        {"l": lab_id, "p": plan, "e": month, "t": trial})


async def _gstin(owner_conn, lab_id, gstin: str | None):
    await owner_conn.execute(text(
        "INSERT INTO lab_billing_accounts (lab_member_id, billing_start_month, gstin) VALUES (:l, india_month(now()), "
        ":g) ON CONFLICT (lab_member_id) DO UPDATE SET gstin = EXCLUDED.gstin"), {"l": lab_id, "g": gstin})


async def _issue(client, operator_key, through: date, *, lab_id=None, allow_open_month=True, expect=200):
    payload = {"through": f"{through:%Y-%m}", "allow_open_month": allow_open_month,
               **({"lab_id": str(lab_id)} if lab_id else {})}
    r = await client.post("/api/v1/admin/billing/statements/issue", json=payload, headers=OP(operator_key))
    assert r.status_code == expect, r.text
    return r.json()


def _of(results: dict, lab_id) -> list[dict]:
    return [r for r in results["results"] if r["lab_id"] == str(lab_id)]


async def _statement(client, operator_key, statement_id) -> dict:
    r = await client.get(f"/api/v1/admin/billing/statements/{statement_id}", headers=OP(operator_key))
    assert r.status_code == 200, r.text
    return r.json()


def _lines(out: dict) -> list[tuple]:
    return [(line["item"], line["quantity"], line["unit_paise"]) for line in out["lines"]]


# =========================================================================== the pure draft


def _price_list(**over):
    from app.billing.models import PriceList
    values = {"version": 2, "effective_from": date(2026, 11, 1), "standard_monthly_paise": 99_900,
              "api_monthly_paise": 199_900, "order_completed_paise": 1_000, "abha_report_paise": 0,
              "api_order_paise": 0, "per_order_fee_enabled": True, "gst_rate_bp": 1800, "sac_code": "998319"}
    return PriceList(**{**values, **over})


def _usage(usage_type: str, **kw):
    from app.billing.models import UsageEvent, UsageType
    return UsageEvent(id=uuid.uuid4(), usage_type=UsageType(usage_type), **kw)


def _parties(lab_gstin="29ABCDE1234F1ZW", lab_state="KA", network_gstin="29AAACN1234Q1Z6"):
    from app.billing.statements import Party
    from app.india import IndianState
    return (Party("Network – TEST", network_gstin, IndianState.KA, "1 Road"),
            Party("Lab – TEST", lab_gstin, IndianState(lab_state), "2 Road"))


def test_build_draft_lines_and_tax():
    from app.billing.models import DocumentKind, LabPlan
    from app.billing.plans import PlanInMonth
    from app.billing.statements import build_draft
    done = [_usage("ORDER_COMPLETED") for _ in range(3)]
    reversal = _usage("ORDER_COMPLETED_REVERSED", reverses_id=done[2].id)
    usage = [*done, reversal, *(_usage("API_ORDER_RECEIVED") for _ in range(3))]
    supplier, recipient = _parties()
    draft = build_draft(month=date(2026, 11, 1), plan=PlanInMonth(LabPlan.STANDARD, False, None), prices=_price_list(),
                        usage=usage, original_units={}, supplier=supplier, recipient=recipient,
                        per_order_fee_allowed=True)
    assert [(x.item.value, x.quantity, x.unit_paise) for x in draft.lines] == [
        ("PLAN_MONTHLY", 1, 99_900), ("ORDER_COMPLETED", 2, 1_000), ("ORDER_COMPLETED_NOT_BILLABLE", 1, 0),
        ("REPORT_PUBLISHED_TO_ABHA", 0, 0), ("API_ORDER_RECEIVED", 3, 0)]
    assert draft.lines[0].description == "Standard plan — November 2026"
    assert (draft.taxable_paise, draft.tax.cgst_paise, draft.tax.sgst_paise, draft.total_paise) == (
        101_900, 9_171, 9_171, 120_242)
    assert draft.kind == DocumentKind.TAX_INVOICE and draft.credits == {}
    assert sorted(draft.charged_usage.values()) == [0] * 5 + [1_000] * 2
    # The fee switch off for the deployment: completions are counted at ₹0.
    off = build_draft(month=date(2026, 11, 1), plan=PlanInMonth(LabPlan.STANDARD, False, None), prices=_price_list(),
                      usage=usage, original_units={}, supplier=supplier, recipient=recipient,
                      per_order_fee_allowed=False)
    assert off.lines[1].unit_paise == 0 and off.taxable_paise == 99_900


def test_build_draft_trial_and_free_are_zero():
    from app.billing.models import DocumentKind, LabPlan
    from app.billing.plans import PlanInMonth
    from app.billing.statements import build_draft
    supplier, recipient = _parties()
    usage = [_usage("ORDER_COMPLETED"), _usage("API_ORDER_RECEIVED")]
    trial = build_draft(month=date(2026, 12, 1), plan=PlanInMonth(LabPlan.STANDARD, True, None), prices=_price_list(),
                        usage=usage, original_units={}, supplier=supplier, recipient=recipient,
                        per_order_fee_allowed=True)
    assert all(line.unit_paise == 0 for line in trial.lines) and trial.total_paise == 0
    assert trial.kind == DocumentKind.STATEMENT
    assert trial.lines[0].description == "Standard plan — December 2026 (free trial)"
    assert [line.quantity for line in trial.lines] == [1, 1, 0, 0, 1]          # counts still shown
    free = build_draft(month=date(2026, 12, 1), plan=PlanInMonth(LabPlan.FREE, False, None),
                       prices=_price_list(per_order_fee_enabled=False, order_completed_paise=0), usage=usage,
                       original_units={}, supplier=supplier, recipient=recipient, per_order_fee_allowed=True)
    assert free.total_paise == 0 and free.kind == DocumentKind.STATEMENT


def test_build_draft_inter_state_and_unregistered():
    from app.billing.models import DocumentKind, LabPlan
    from app.billing.plans import PlanInMonth
    from app.billing.statements import build_draft
    supplier, recipient = _parties(lab_gstin=None, lab_state="TN")
    api = PlanInMonth(LabPlan.API, False, None)
    inter = build_draft(month=date(2026, 11, 1), plan=api, prices=_price_list(), usage=[], original_units={},
                        supplier=supplier, recipient=recipient, per_order_fee_allowed=True)
    assert (inter.tax.igst_paise, inter.total_paise, inter.tax.place_of_supply.value) == (35_982, 235_882, "TN")
    unregistered, _ = _parties(network_gstin=None)
    plain = build_draft(month=date(2026, 11, 1), plan=api, prices=_price_list(), usage=[], original_units={},
                        supplier=unregistered, recipient=recipient, per_order_fee_allowed=True)
    assert (plain.kind, plain.tax.tax_paise, plain.total_paise) == (DocumentKind.INVOICE, 0, 199_900)


def test_build_draft_credits_a_reversal_billed_earlier():
    from app.billing.models import LabPlan
    from app.billing.plans import PlanInMonth
    from app.billing.statements import build_draft
    original, zero_original = uuid.uuid4(), uuid.uuid4()
    earlier = uuid.uuid4()
    credited = _usage("ORDER_COMPLETED_REVERSED", reverses_id=original)
    ignored = _usage("ORDER_COMPLETED_REVERSED", reverses_id=zero_original)
    supplier, recipient = _parties()
    draft = build_draft(month=date(2026, 12, 1), plan=PlanInMonth(LabPlan.FREE, False, None), prices=_price_list(),
                        usage=[credited, ignored], original_units={original: (earlier, 1_000),
                                                                   zero_original: (earlier, 0)},
                        supplier=supplier, recipient=recipient, per_order_fee_allowed=True)
    assert draft.credits == {earlier: [(credited.id, 1_000)]} and draft.charged_usage == {ignored.id: 0}
    assert draft.total_paise == 0


# =========================================================================== issuing through the operator's API


async def test_issue_writes_a_tax_invoice_with_snapshots(client, operator_key, make_member_key, owner_conn, network):
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w, first = await completed_order(client, make_member_key, owner_conn, phone="+919812308001")
    await completed_order(client, make_member_key, owner_conn, world=w, phone="+919812308002")
    lab = w.near.member_id
    await _assign(owner_conn, lab, "STANDARD", month)
    await _gstin(owner_conn, lab, "29ABCDE1234F1ZW")
    results = await _issue(client, operator_key, month)
    mine = _of(results, lab)
    assert len(mine) == 1 and mine[0]["error"] is None and mine[0]["already_issued"] is False
    out = await _statement(client, operator_key, mine[0]["statement_id"])
    assert out["document_kind"] == "TAX_INVOICE" and out["billing_plan"] == "STANDARD" and out["trial"] is False
    from app.billing.money import financial_year, fy_short
    today = date.fromisoformat(out["issued_on"])
    assert re.fullmatch(rf"NW/{fy_short(financial_year(today))}/\d{{5}}", out["invoice_no"])
    assert date.fromisoformat(out["due_on"]) == today + timedelta(days=15)
    assert _lines(out) == [("PLAN_MONTHLY", 1, 99_900), ("ORDER_COMPLETED", 2, 1_000),
                           ("ORDER_COMPLETED_NOT_BILLABLE", 0, 0), ("REPORT_PUBLISHED_TO_ABHA", 0, 0),
                           ("API_ORDER_RECEIVED", 2, 0)]
    assert (out["taxable_paise"], out["cgst_paise"], out["sgst_paise"], out["igst_paise"], out["total_paise"]) == (
        101_900, 9_171, 9_171, 0, 120_242)
    assert (out["cgst_rate_bp"], out["sgst_rate_bp"], out["igst_rate_bp"]) == (900, 900, 0)
    assert out["supplier"] == {"name": "Order Network – TEST", "gstin": "29AAACN1234Q1Z6", "state": "KA",
                               "address": "1 Test Road, Bengaluru 560034"}
    assert out["recipient"] == {"name": "Near – TEST ONLY", "gstin": "29ABCDE1234F1ZW", "state": "KA",
                                "address": "1 Test Road, Bengaluru 560034"}
    assert (out["place_of_supply_state"], out["sac_code"], out["price_list_version"]) == ("KA", "998319",
                                                                                          out["price_list_version"])
    ledger = set((await owner_conn.execute(text("SELECT id FROM usage_events WHERE lab_member_id = :l"),
                                           {"l": lab})).scalars())
    attached = list((await owner_conn.execute(text("SELECT usage_event_id FROM statement_usage WHERE statement_id = "
                                                   ":s"), {"s": mine[0]["statement_id"]})).scalars())
    assert len(ledger) == 4 and sorted(attached) == sorted(ledger)
    audit = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'billing.statement_issued' "
                                           "AND member_id = :l"), {"l": lab})).scalars().all()
    assert audit == [{"statement_id": mine[0]["statement_id"], "lab_id": str(lab), "billing_month": f"{month:%Y-%m}",
                      "document_kind": "TAX_INVOICE", "total_paise": 120_242, "credit_notes": 0}]
    assert "29ABCDE1234F1ZW" not in str(audit) and "Near" not in str(audit)
    # The other labs of the world owe nothing: ₹0 statements, no number.
    for other in (w.mid.member_id, w.far.member_id):
        other_out = await _statement(client, operator_key, _of(results, other)[0]["statement_id"])
        assert other_out["document_kind"] == "STATEMENT" and other_out["invoice_no"] is None
        assert other_out["due_on"] is None and other_out["total_paise"] == 0
    del first


async def test_issue_is_idempotent_and_in_month_order(client, operator_key, make_member_key, owner_conn, network):
    from app.billing.money import month_start_utc, previous_month
    month = await current_india_month(owner_conn)
    m1, m2 = previous_month(month), previous_month(previous_month(month))
    await _prices(owner_conn, effective_from=m2)
    lab = await approved_lab(make_member_key, owner_conn)
    await owner_conn.execute(text("UPDATE members SET verified_at = :t WHERE id = :l"),
                             {"t": month_start_utc(m2) + timedelta(days=1), "l": lab.member_id})
    await _assign(owner_conn, lab.member_id, "STANDARD", month)
    results = _of(await _issue(client, operator_key, month, lab_id=lab.member_id), lab.member_id)
    assert [r["billing_month"] for r in results] == [f"{m:%Y-%m}" for m in (m2, m1, month)]
    assert all(r["error"] is None and not r["already_issued"] for r in results)
    counter = (await owner_conn.execute(text("SELECT sum(next_no) FROM document_counters"))).scalar_one()
    again = _of(await _issue(client, operator_key, month, lab_id=lab.member_id), lab.member_id)
    assert [(r["statement_id"], r["already_issued"]) for r in again] == [(results[-1]["statement_id"], True)]
    assert (await owner_conn.execute(text("SELECT sum(next_no) FROM document_counters"))).scalar_one() == counter
    # A lab whose earlier month is unissued: issuing M-1 issues M-2 first.
    other = await approved_lab(make_member_key, owner_conn, name="Other Lab – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET verified_at = :t WHERE id = :l"),
                             {"t": month_start_utc(m2) + timedelta(days=1), "l": other.member_id})
    from app.audit.service import Actor
    from app.billing import statements
    from app.db import SessionLocal
    out = await statements.issue_through(SessionLocal, through=m1, caller_or_actor=Actor("CLI", "ops:test"),
                                         lab_id=other.member_id)
    assert [(r.month, r.error) for r in out] == [(m2, None), (m1, None)]


async def test_issue_refusals(client, operator_key, make_member_key, owner_conn, network, monkeypatch):
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    r = await client.post("/api/v1/admin/billing/statements/issue", json={"through": f"{month:%Y-%m}"},
                          headers=OP(operator_key))
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "MONTH_NOT_ENDED")
    from app.billing.money import next_month
    r = await client.post("/api/v1/admin/billing/statements/issue",
                          json={"through": f"{next_month(month):%Y-%m}", "allow_open_month": True},
                          headers=OP(operator_key))
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "MONTH_IN_THE_FUTURE")
    monkeypatch.setattr(network, "ENVIRONMENT", "staging")
    r = await client.post("/api/v1/admin/billing/statements/issue",
                          json={"through": f"{month:%Y-%m}", "allow_open_month": True}, headers=OP(operator_key))
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "OPEN_MONTH_NOT_ALLOWED")
    monkeypatch.setattr(network, "ENVIRONMENT", "test")
    monkeypatch.setattr(network, "NETWORK_LEGAL_NAME", None)
    owing = await approved_lab(make_member_key, owner_conn, name="Owing Lab – TEST ONLY")
    free = await approved_lab(make_member_key, owner_conn, name="Free Lab – TEST ONLY")
    await _assign(owner_conn, owing.member_id, "STANDARD", month)
    results = await _issue(client, operator_key, month)
    assert [r["error"] for r in _of(results, owing.member_id)] == ["SUPPLIER_DETAILS_MISSING"]
    assert _of(results, owing.member_id)[0]["statement_id"] is None
    assert (await owner_conn.execute(text("SELECT count(*) FROM statements WHERE lab_member_id = :l"),
                                     {"l": owing.member_id})).scalar_one() == 0
    assert (await owner_conn.execute(text("SELECT count(*) FROM document_counters"))).scalar_one() == 0
    free_out = await _statement(client, operator_key, _of(results, free.member_id)[0]["statement_id"])
    assert free_out["document_kind"] == "STATEMENT"


async def test_issue_refuses_an_enabled_fee_while_the_deployment_switch_is_off(client, operator_key, make_member_key,
                                                                               owner_conn, network, monkeypatch):
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)                                   # per_order_fee_enabled
    monkeypatch.setattr(network, "BILLING_PER_ORDER_FEE_ALLOWED", False)
    lab = await approved_lab(make_member_key, owner_conn)
    results = _of(await _issue(client, operator_key, month, lab_id=lab.member_id), lab.member_id)
    assert [r["error"] for r in results] == ["PER_ORDER_FEE_NOT_ALLOWED"]


async def test_reconciliation_failure_blocks_only_that_lab(client, operator_key, make_member_key, owner_conn, network):
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await owner_conn.execute(text(
        "INSERT INTO usage_events (lab_member_id, usage_type, order_id, occurred_at) VALUES (:l, 'ORDER_COMPLETED', "
        ":o, now())"), {"l": w.near.member_id, "o": order_id})
    results = await _issue(client, operator_key, month)
    assert [r["error"] for r in _of(results, w.near.member_id)] == ["RECONCILIATION_FAILED"]
    assert [r["error"] for r in _of(results, w.mid.member_id)] == [None]
    audit = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = "
                                           "'billing.reconciliation_failed'"))).scalars().all()
    assert len(audit) == 1 and (audit[0]["missing"], audit[0]["extra"]) == (0, 1)
    assert audit[0]["lab_id"] == str(w.near.member_id)


async def test_completion_after_issue_is_billed_next_month(client, operator_key, make_member_key, owner_conn, network):
    from app.billing.money import next_month
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w, _first = await completed_order(client, make_member_key, owner_conn, phone="+919812308101")
    statement_id = _of(await _issue(client, operator_key, month, lab_id=w.near.member_id),
                       w.near.member_id)[0]["statement_id"]
    _w, late = await completed_order(client, make_member_key, owner_conn, world=w, phone="+919812308102")
    await sweep()
    row = (await owner_conn.execute(text("SELECT id, billing_month, late FROM usage_events WHERE order_id = :o AND "
                                         "usage_type = 'ORDER_COMPLETED'"), {"o": late})).one()
    assert (row.billing_month, row.late) == (next_month(month), True)
    assert (await owner_conn.execute(text("SELECT count(*) FROM statement_usage WHERE usage_event_id = :u"),
                                     {"u": row.id})).scalar_one() == 0
    assert statement_id


async def test_e9_journey_bills_lab_a_once_then_credits_it(client, operator_key, make_member_key, owner_conn, network):
    """Review focus 2: completed at lab A and invoiced at a fee → withdrawn → released → the order expires → one
    ORDER_COMPLETED (A), one reversal (A), nothing for lab B, a credit note against A's invoice with the same split."""
    from app.audit.service import Actor
    from app.billing import statements
    from app.billing.money import next_month
    from app.db import SessionLocal
    from tests.test_order_timers import age
    from tests.test_order_timers import sweep as timer_sweep
    from tests.test_plan04b_round2 import _withdraw
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone="+919812308201")
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    await sweep()
    first = _of(await _issue(client, operator_key, month, lab_id=w.near.member_id), w.near.member_id)[0]
    invoice = await _statement(client, operator_key, first["statement_id"])
    assert (invoice["taxable_paise"], invoice["cgst_paise"], invoice["sgst_paise"], invoice["total_paise"]) == (
        1_000, 90, 90, 1_180)
    await _withdraw(client, H(w.near), order_id, rep["id"])
    await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                      headers=H(w.near))
    assert (await client.post(f"/api/v1/lab/orders/{order_id}/release", json={"reason": "TEST_NOT_AVAILABLE"},
                              headers=H(w.near))).status_code == 200
    await age(owner_conn, order_id, 169)
    assert (await timer_sweep())["expired"] == 1
    await sweep()
    reversal = (await owner_conn.execute(text("SELECT lab_member_id, billing_month, late FROM usage_events WHERE "
                                              "usage_type = 'ORDER_COMPLETED_REVERSED'"))).one()
    assert (reversal.lab_member_id, reversal.billing_month, reversal.late) == (w.near.member_id, next_month(month),
                                                                              True)
    later = next_month(next_month(month))
    out = await statements.issue_through(SessionLocal, through=next_month(month), lab_id=w.near.member_id,
                                         caller_or_actor=Actor("CLI", "ops:test"), today=later + timedelta(days=3))
    assert [(r.month, r.error, len(r.credit_note_ids)) for r in out] == [(next_month(month), None, 1)]
    note = (await owner_conn.execute(text("SELECT * FROM credit_notes"))).one()
    from app.billing.money import financial_year, fy_short
    assert note.credit_note_no == f"NWC/{fy_short(financial_year(note.issued_on))}/00001"
    assert (note.kind, str(note.against_statement_id), note.taxable_paise, note.cgst_paise, note.sgst_paise,
            note.igst_paise, note.total_paise) == ("USAGE_REVERSAL", first["statement_id"], 1_000, 90, 90, 0, 1_180)
    second = await _statement(client, operator_key, out[0].statement_id)
    assert second["document_kind"] == "STATEMENT" and second["total_paise"] == 0
    assert [c["credit_note_no"] for c in invoice["credit_notes"]] == []
    assert [c["credit_note_no"] for c in (await _statement(client, operator_key, first["statement_id"]))[
        "credit_notes"]] == [note.credit_note_no]
    owed = (await owner_conn.execute(text("SELECT (SELECT sum(total_paise) FROM statements) - (SELECT sum(total_paise) "
                                          "FROM credit_notes)"))).scalar_one()
    assert owed == 0
    assert (await owner_conn.execute(text("SELECT count(*) FROM usage_events WHERE lab_member_id <> :a AND usage_type "
                                          "IN ('ORDER_COMPLETED', 'ORDER_COMPLETED_REVERSED')"),
                                     {"a": w.near.member_id})).scalar_one() == 0


async def test_concurrent_issue_gives_one_statement_and_gapless_numbers(make_member_key, owner_conn, network):
    from app.audit.service import Actor
    from app.billing import statements
    from app.db import SessionLocal
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    for n in range(5):
        lab = await approved_lab(make_member_key, owner_conn, name=f"Owing Lab {n} – TEST ONLY")
        await _assign(owner_conn, lab.member_id, "STANDARD", month)

    async def issue():
        return await statements.issue_through(SessionLocal, through=month, allow_open_month=True,
                                              caller_or_actor=Actor("CLI", "ops:test"))
    runs = await asyncio.gather(issue(), issue(), return_exceptions=True)
    assert not [r for r in runs if isinstance(r, BaseException)], runs
    numbers = sorted((await owner_conn.execute(text("SELECT invoice_no FROM statements"))).scalars())
    assert len(numbers) == 5
    assert [int(n.rsplit("/", 1)[1]) for n in numbers] == [1, 2, 3, 4, 5]
    assert sum(1 for run in runs for r in run if not r.already_issued) == 5


async def test_invoice_numbers_restart_each_financial_year(db_session):
    from app.billing.statements import next_document_no
    assert await next_document_no(db_session, "NW", "2026-27") == "NW/2627/00001"
    assert await next_document_no(db_session, "NW", "2026-27") == "NW/2627/00002"
    assert await next_document_no(db_session, "NW", "2027-28") == "NW/2728/00001"
    assert await next_document_no(db_session, "NWC", "2026-27") == "NWC/2627/00001"


async def test_fee_never_depends_on_sender_doctor_or_order_value(client, operator_key, make_member_key, owner_conn,
                                                                  network):
    from tests.family_helpers import family_app, family_body, place_family
    from tests.test_lab_list import approved_app, authorise
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w, _a = await at_sample(client, make_member_key, owner_conn, phone="+919812308301", tests=["CBC"])
    await add_report(client, H(w.near), _a, ["CBC"])
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                         phone="+919812308302", tests=["CBC"]))
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR App – TEST ONLY")
    await authorise(owner_conn, w.clinic.member_id, ehr.member_id)
    e = await place(client, key_headers(ehr, "ehr:desk"), {**body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.mid,
                                                                  phone="+919812308303", tests=["LIPID", "HBA1C"]),
                                                           "clinic_id": str(w.clinic.member_id)})
    fam = await family_app(make_member_key, owner_conn)
    f = await place_family(client, fam, family_body("CHOSEN_IN_APP", w.mid, phone="+919812308304"))
    for order_id, lab, tests in ((o["id"], w.near, ["CBC"]), (e["id"], w.mid, ["LIPID", "HBA1C"]),
                                 (f["id"], w.mid, ["CBC", "HBA1C", "LIPID"])):
        for step in ("accept", "sample-collected"):
            assert (await client.post(f"/api/v1/lab/orders/{order_id}/{step}", headers=H(lab))).status_code == 200
        await add_report(client, H(lab), order_id, tests)
    for lab in (w.near, w.mid):
        await _assign(owner_conn, lab.member_id, "STANDARD", month)
    results = await _issue(client, operator_key, month)
    x = await _statement(client, operator_key, _of(results, w.near.member_id)[0]["statement_id"])
    y = await _statement(client, operator_key, _of(results, w.mid.member_id)[0]["statement_id"])
    assert _lines(x) == _lines(y) and x["total_paise"] == y["total_paise"]
    assert _lines(x)[1] == ("ORDER_COMPLETED", 2, 1_000)


async def _invoice(client, operator_key, make_member_key, owner_conn) -> tuple[object, dict]:
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w, _a = await completed_order(client, make_member_key, owner_conn, phone="+919812308401")
    await completed_order(client, make_member_key, owner_conn, world=w, phone="+919812308402")
    await _assign(owner_conn, w.near.member_id, "STANDARD", month)
    await _gstin(owner_conn, w.near.member_id, "29ABCDE1234F1ZW")
    sid = _of(await _issue(client, operator_key, month, lab_id=w.near.member_id), w.near.member_id)[0]["statement_id"]
    return w, await _statement(client, operator_key, sid)


async def test_waive_creates_a_credit_note_and_never_exceeds_outstanding(client, operator_key, make_member_key,
                                                                         owner_conn, network):
    _w, invoice = await _invoice(client, operator_key, make_member_key, owner_conn)
    assert invoice["total_paise"] == 120_242
    url = f"/api/v1/admin/billing/statements/{invoice['statement_id']}/waive"
    payload = {"amount_paise": 2_000, "reason": "GOODWILL"}
    r = await client.post(url, json=payload, headers=OP(operator_key))
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "IDEMPOTENCY_KEY_REQUIRED")
    r = await client.post(url, json=payload, headers={**OP(operator_key), "Idempotency-Key": "waive-test-0001"})
    assert r.status_code == 201, r.text
    note = r.json()
    assert re.fullmatch(r"NWC/\d{4}/00001", note["credit_note_no"]) and note["total_paise"] == 2_000
    assert note["credit_note_kind"] == "WAIVER"
    assert note["taxable_paise"] + note["cgst_paise"] + note["sgst_paise"] + note["igst_paise"] == 2_000
    assert (note["taxable_paise"], note["cgst_paise"], note["sgst_paise"]) == (1_695, 153, 152)
    again = await client.post(url, json=payload, headers={**OP(operator_key), "Idempotency-Key": "waive-test-0001"})
    assert again.status_code == 201 and again.json()["credit_note_no"] == note["credit_note_no"]
    assert (await owner_conn.execute(text("SELECT count(*) FROM credit_notes"))).scalar_one() == 1
    r = await client.post(url, json={"amount_paise": 118_243, "reason": "GOODWILL"},
                          headers={**OP(operator_key), "Idempotency-Key": "waive-test-0002"})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "WAIVER_TOO_LARGE")
    r = await client.post(url, json={"amount_paise": 118_242, "reason": "DISPUTE_SETTLED"},
                          headers={**OP(operator_key), "Idempotency-Key": "waive-test-0003"})
    assert r.status_code == 201 and r.json()["credit_note_no"].endswith("/00002")
    audit = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'billing.waiver_issued' "
                                           "ORDER BY occurred_at"))).scalars().all()
    assert [a["amount_paise"] for a in audit] == [2_000, 118_242]
    bad = await client.post("/api/v1/admin/billing/statements/" + str(uuid.uuid4()) + "/waive", json=payload,
                            headers={**OP(operator_key), "Idempotency-Key": "waive-test-0004"})
    assert (bad.status_code, bad.json()["detail"]["code"]) == (404, "STATEMENT_NOT_FOUND")


async def test_waiving_a_zero_statement_and_listing(client, operator_key, make_member_key, owner_conn, network):
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn)
    sid = _of(await _issue(client, operator_key, month, lab_id=lab.member_id), lab.member_id)[0]["statement_id"]
    r = await client.post(f"/api/v1/admin/billing/statements/{sid}/waive", json={"amount_paise": 1, "reason": "OTHER"},
                          headers={**OP(operator_key), "Idempotency-Key": "waive-zero-0001"})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "NOTHING_TO_WAIVE")
    listed = await client.get("/api/v1/admin/billing/statements", params={"lab_id": str(lab.member_id),
                                                                         "month": f"{month:%Y-%m}"},
                              headers=OP(operator_key))
    assert listed.status_code == 200 and [i["statement_id"] for i in listed.json()["items"]] == [sid]
    member = await client.get(f"/api/v1/admin/billing/statements/{sid}", headers=H(lab))
    assert member.status_code == 403


async def test_a_credit_note_never_exceeds_what_the_invoice_still_carries(client, operator_key, make_member_key,
                                                                          owner_conn, network):
    """A reversal credited after the invoice was fully waived adds no second credit note (the cap)."""
    from app.audit.service import Actor
    from app.billing import statements
    from app.billing.money import next_month
    from app.db import SessionLocal
    from tests.test_plan04b_round2 import _np, _withdraw
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone="+919812308501")
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    await sweep()
    sid = _of(await _issue(client, operator_key, month, lab_id=w.near.member_id), w.near.member_id)[0]["statement_id"]
    r = await client.post(f"/api/v1/admin/billing/statements/{sid}/waive", json={"amount_paise": 1_180,
                                                                                  "reason": "BILLING_ERROR"},
                          headers={**OP(operator_key), "Idempotency-Key": "waive-cap-0001"})
    assert r.status_code == 201
    await _withdraw(client, H(w.near), order_id, rep["id"])
    for code in ("CBC", "HBA1C", "LIPID"):
        await _np(client, H(w.near), order_id, code)
    await sweep()
    out = await statements.issue_through(SessionLocal, through=next_month(month), lab_id=w.near.member_id,
                                         caller_or_actor=Actor("CLI", "ops:test"),
                                         today=next_month(next_month(month)))
    assert [(r.error, r.credit_note_ids) for r in out] == [(None, [])]
    assert (await owner_conn.execute(text("SELECT count(*) FROM credit_notes"))).scalar_one() == 1


async def test_issue_statements_command(make_member_key, owner_conn, network):
    from tests.test_rotation import _cli
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn)
    env = {"BILLING_PER_ORDER_FEE_ALLOWED": "true"}          # the subprocess reads its own settings
    refused = _cli("billing-issue-statements", "--through", f"{month:%Y-%m}", "--actor", "ops:test", **env)
    assert refused.returncode == 2 and "MONTH_NOT_ENDED" in refused.stderr
    done = _cli("billing-issue-statements", "--through", f"{month:%Y-%m}", "--actor", "ops:test", "--lab",
                str(lab.member_id), "--allow-open-month", **env)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().split("\t")[:3] == [str(lab.member_id), f"{month:%Y-%m}", "issued"]
    again = _cli("billing-issue-statements", "--through", f"{month:%Y-%m}", "--actor", "ops:test", "--lab",
                 str(lab.member_id), "--allow-open-month", **env)
    assert again.stdout.strip().split("\t")[2] == "already_issued"


def test_waive_rejects_bad_input_through_pydantic():
    from pydantic import ValidationError

    from app.billing.schemas import WaiveIn
    for bad in ({"amount_paise": 0, "reason": "GOODWILL"}, {"amount_paise": 1, "reason": "NOPE"},
                {"amount_paise": 1, "reason": "GOODWILL", "x": 1}):
        with pytest.raises(ValidationError):
            WaiveIn(**bad)
    assert ApiError


def test_every_billing_enum_value_passes_the_audit_allow_lists():
    """DONT-DO #56: the payload Literals are derived from the billing enums — every value is accepted."""
    from app.billing.models import CreditNoteKind, DocumentKind, LabPlan, WaiverReason
    from app.payloads import validate_audit_detail
    ids = {"statement_id": uuid.uuid4(), "lab_id": uuid.uuid4()}
    for plan in LabPlan:
        validate_audit_detail("billing.plan_assigned", {"plan": plan.value, "effective_from": "2026-11"})
    for kind in DocumentKind:
        validate_audit_detail("billing.statement_issued", {**ids, "billing_month": "2026-11",
                                                           "document_kind": kind.value, "total_paise": 0,
                                                           "credit_notes": 0})
    for kind in CreditNoteKind:
        validate_audit_detail("billing.credit_note_issued", {"credit_note_id": uuid.uuid4(), "total_paise": 1,
                                                             "against_statement_id": uuid.uuid4(),
                                                             "credit_note_kind": kind.value})
    for reason in WaiverReason:
        validate_audit_detail("billing.waiver_issued", {"credit_note_id": uuid.uuid4(), "amount_paise": 1,
                                                        "against_statement_id": uuid.uuid4(), "reason": reason.value})
