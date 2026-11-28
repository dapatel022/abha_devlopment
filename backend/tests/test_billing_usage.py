"""Plan 07 Task 4: the usage ledger — exactly once, E-9 reversals, the one definition of "first completion", the ABHA
hook, and a billing fault that never blocks a completion (P7-8..P7-10)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

from sqlalchemy import text

from tests.billing_helpers import agree_abha, completed_order, sweep
from tests.orders_helpers import B, body, key_headers, place, staff_session
from tests.results_helpers import H, add_report, at_sample
from tests.test_patient_links import open_order
from tests.test_plan04b_round2 import _np, _withdraw


async def _rows(owner_conn, **where) -> list:
    clauses = " AND ".join(f"{k} = :{k}" for k in where) or "true"
    return (await owner_conn.execute(text(
        f"SELECT id, lab_member_id, usage_type::text AS usage_type, order_id, send_id, reverses_id, occurred_at, "
        f"billing_month, late FROM usage_events WHERE {clauses} ORDER BY seq"), where)).all()


async def _status(owner_conn, order_id) -> str:
    return (await owner_conn.execute(text("SELECT status::text FROM orders WHERE id = :o"), {"o": order_id})
            ).scalar_one()


async def test_completed_order_is_ledgered_once(client, make_member_key, owner_conn):
    from app.billing import money
    from tests.results_helpers import correct
    w, order_id = await completed_order(client, make_member_key, owner_conn)
    await sweep()
    await sweep()
    rows = await _rows(owner_conn, usage_type="ORDER_COMPLETED")
    assert len(rows) == 1
    completed_at = (await owner_conn.execute(text(
        "SELECT created_at FROM order_events WHERE order_id = :o AND kind = 'STATUS_CHANGED' AND to_status = "
        "'COMPLETED'"), {"o": order_id})).scalar_one()
    row = rows[0]
    assert (row.lab_member_id, str(row.order_id), row.occurred_at) == (w.near.member_id, order_id, completed_at)
    assert row.billing_month == money.india_month(completed_at) and row.late is False
    report_id = (await owner_conn.execute(text("SELECT id FROM order_reports WHERE order_id = :o"),
                                          {"o": order_id})).scalar_one()
    await correct(client, H(w.near), order_id, report_id, tests=["CBC", "HBA1C", "LIPID"])
    await sweep()
    types = [r.usage_type for r in await _rows(owner_conn, order_id=uuid.UUID(order_id))]
    assert types.count("ORDER_COMPLETED") == 1 and "ORDER_COMPLETED_REVERSED" not in types


async def test_partial_not_performed_completion_is_billable_closed_is_not(client, make_member_key, owner_conn):
    w, billable = await at_sample(client, make_member_key, owner_conn, phone="+919812307001")
    await add_report(client, H(w.near), billable, ["CBC"])
    for code in ("HBA1C", "LIPID"):
        await _np(client, H(w.near), billable, code)
    assert await _status(owner_conn, billable) == "COMPLETED"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                         phone="+919812307002"))
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
    for code in ("CBC", "HBA1C", "LIPID"):
        await _np(client, H(w.near), o["id"], code)
    assert await _status(owner_conn, o["id"]) == "CLOSED_NOT_PERFORMED"
    await sweep()
    assert [str(r.order_id) for r in await _rows(owner_conn, usage_type="ORDER_COMPLETED")] == [billable]


async def test_completed_then_closed_before_the_sweep_writes_nothing(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    for code in ("HBA1C", "LIPID"):
        await _np(client, H(w.near), order_id, code)
    assert await _status(owner_conn, order_id) == "COMPLETED"
    await _withdraw(client, H(w.near), order_id, rep["id"])
    assert (await _np(client, H(w.near), order_id, "CBC")).json()["status"] == "CLOSED_NOT_PERFORMED"
    await sweep()
    assert [r for r in await _rows(owner_conn) if r.usage_type.startswith("ORDER_COMPLETED")] == []


async def test_completed_then_closed_after_the_sweep_is_reversed(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    for code in ("HBA1C", "LIPID"):
        await _np(client, H(w.near), order_id, code)
    await sweep()
    original = (await _rows(owner_conn, usage_type="ORDER_COMPLETED"))[0]
    await _withdraw(client, H(w.near), order_id, rep["id"])
    await _np(client, H(w.near), order_id, "CBC")
    assert await _status(owner_conn, order_id) == "CLOSED_NOT_PERFORMED"
    counts = await sweep()
    assert counts["ORDER_COMPLETED_REVERSED"] == 1
    reversal = (await _rows(owner_conn, usage_type="ORDER_COMPLETED_REVERSED"))[0]
    ended = (await owner_conn.execute(text("SELECT status_changed_at FROM orders WHERE id = :o"),
                                      {"o": order_id})).scalar_one()
    assert (reversal.reverses_id, reversal.lab_member_id, reversal.occurred_at) == (original.id, w.near.member_id,
                                                                                   ended)
    assert (await sweep())["ORDER_COMPLETED_REVERSED"] == 0
    assert len(await _rows(owner_conn, usage_type="ORDER_COMPLETED_REVERSED")) == 1


async def test_second_lab_is_never_billed(client, make_member_key, owner_conn):
    phone = "+919812307101"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    await sweep()
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    await sweep()
    await _withdraw(client, H(w.near), order_id, rep["id"])
    await sweep()
    await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                      headers=H(w.near))
    await client.post(f"/api/v1/lab/orders/{order_id}/release", json={"reason": "TEST_NOT_AVAILABLE"},
                      headers=H(w.near))
    await sweep()
    patient = await open_order(client, phone)
    assert (await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.mid.member_id)},
                              headers=patient)).status_code == 200
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{order_id}/{step}", headers=H(w.mid))
    await add_report(client, H(w.mid), order_id, ["CBC", "HBA1C", "LIPID"])
    assert await _status(owner_conn, order_id) == "COMPLETED"
    await sweep()
    completed = await _rows(owner_conn, usage_type="ORDER_COMPLETED")
    assert [r.lab_member_id for r in completed] == [w.near.member_id]
    assert await _rows(owner_conn, usage_type="ORDER_COMPLETED_REVERSED") == []
    # The clinic's key placed it: door API — each lab it reached counts once (P7-4).
    received = await _rows(owner_conn, usage_type="API_ORDER_RECEIVED")
    assert sorted(str(r.lab_member_id) for r in received) == sorted([str(w.near.member_id), str(w.mid.member_id)])


async def test_family_order_is_ledgered_like_a_doctor_order(client, make_member_key, owner_conn):
    from tests.family_helpers import family_body, family_world, place_family
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near))
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(f.near))).status_code == 200
    await add_report(client, H(f.near), o["id"], ["CBC", "HBA1C", "LIPID"])
    await sweep()
    assert sorted(r.usage_type for r in await _rows(owner_conn)) == ["API_ORDER_RECEIVED", "ORDER_COMPLETED"]


async def test_dashboard_order_has_no_api_order_received(client, make_member_key, owner_conn):
    from tests.orders_helpers import world
    w = await world(client, make_member_key, owner_conn)
    token = await staff_session(client, w.clinic.member_id)
    o = await place(client, B(token), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near))
    assert (await owner_conn.execute(text("SELECT door::text FROM orders WHERE id = :o"), {"o": o["id"]})
            ).scalar_one() == "DASHBOARD"
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
    await add_report(client, H(w.near), o["id"], ["CBC", "HBA1C", "LIPID"])
    await sweep()
    assert [r.usage_type for r in await _rows(owner_conn)] == ["ORDER_COMPLETED"]


async def test_first_completions_is_the_one_definition(client, make_member_key, owner_conn):
    from app.billing import usage
    from app.db import SessionLocal
    from app.results.service import completed_orders
    w, a = await completed_order(client, make_member_key, owner_conn, phone="+919812307201")
    _, b = await completed_order(client, make_member_key, owner_conn, world=w, phone="+919812307202")
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                         phone="+919812307203"))
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
    rep = await add_report(client, H(w.near), o["id"], ["CBC"])                     # REPORT_READY only
    asked = await place(client, key_headers(w.clinic), body(w.doctor_id, phone="+919812307204"))   # never at a lab
    cancelled = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                                 phone="+919812307205"))
    assert (await client.post(f"/api/v1/orders/{cancelled['id']}/cancel", json={"reason": "ORDERED_IN_ERROR"},
                              headers=key_headers(w.clinic))).status_code == 200
    w2, closed = await at_sample(client, make_member_key, owner_conn, phone="+919812307206")
    del rep, asked, w2
    await sweep()
    async with SessionLocal() as s:
        expected = {str(r.order_id) for r in await completed_orders(s, w.near.member_id)}
        assert expected == {a, b}
        check = await usage.reconcile(s, w.near.member_id)
        assert check.ok and check.missing == [] and check.extra == []
    await owner_conn.execute(text("ALTER TABLE usage_events DISABLE TRIGGER trg_usage_events_append_only"))
    try:
        await owner_conn.execute(text("DELETE FROM usage_events WHERE order_id = :o AND usage_type = "
                                      "'ORDER_COMPLETED'"), {"o": a})
    finally:
        await owner_conn.execute(text("ALTER TABLE usage_events ENABLE TRIGGER trg_usage_events_append_only"))
    async with SessionLocal() as s:
        check = await usage.reconcile(s, w.near.member_id)
        assert not check.ok and [str(i) for i in check.missing] == [a] and check.extra == []
    del closed


async def test_concurrent_sweeps_write_each_row_once(client, make_member_key, owner_conn):
    w, _first = await completed_order(client, make_member_key, owner_conn, phone="+919812307300")
    for n in range(1, 10):
        await completed_order(client, make_member_key, owner_conn, world=w, phone=f"+91981230730{n}")
    results = await asyncio.gather(*(sweep() for _ in range(4)), return_exceptions=True)
    assert not [r for r in results if isinstance(r, BaseException)], results
    assert sum(r["ORDER_COMPLETED"] for r in results) == 10
    assert len(await _rows(owner_conn, usage_type="ORDER_COMPLETED")) == 10
    assert len(await _rows(owner_conn, usage_type="API_ORDER_RECEIVED")) == 10


async def test_an_abha_publication_is_ledgered_once_per_chain(client, make_member_key, owner_conn):
    """Review round 1 (K-6): plan 06 records its own fact; the sweep writes the ledger row, once per report chain."""
    from app.db import SessionLocal
    from app.results import abha
    w, order_id = await completed_order(client, make_member_key, owner_conn)
    report_id = (await owner_conn.execute(text("SELECT id FROM order_reports WHERE order_id = :o"),
                                          {"o": order_id})).scalar_one()
    await agree_abha(owner_conn, order_id)               # review round 2 (security M-3): the patient's yes
    published = datetime.now(timezone.utc)
    async with SessionLocal() as s:
        assert await abha.record_publication(s, lab_id=w.near.member_id, order_id=uuid.UUID(order_id),
                                             root_report_id=report_id, published_at=published) is True
        assert await abha.record_publication(s, lab_id=w.near.member_id, order_id=uuid.UUID(order_id),
                                             root_report_id=report_id, published_at=published) is False
        await s.commit()
    await sweep()
    await sweep()
    assert len(await _rows(owner_conn, usage_type="REPORT_PUBLISHED_TO_ABHA")) == 1


async def test_a_failing_billing_sweep_never_blocks_a_completion(client, make_member_key, owner_conn, monkeypatch,
                                                                 caplog):
    import logging

    from app.billing import usage, worker

    async def broken(*_a, **_k):
        raise RuntimeError("billing is broken")
    monkeypatch.setattr(usage, "sweep_usage", broken)
    _w, order_id = await completed_order(client, make_member_key, owner_conn)
    assert await _status(owner_conn, order_id) == "COMPLETED"
    stop = asyncio.Event()
    caplog.set_level(logging.ERROR, logger="app.billing.worker")
    task = asyncio.create_task(worker.run(stop))
    await asyncio.sleep(0.5)
    stop.set()
    await asyncio.wait_for(task, 5)
    assert any("usage sweep failed" in r.getMessage() for r in caplog.records)
    assert not any("billing is broken" in r.getMessage() for r in caplog.records)   # class names only (DONT-DO #5)
    assert await _rows(owner_conn) == []


def test_the_worker_process_runs_the_billing_loop():
    """DONT-DO #2: the real worker gathers the billing loop with the others."""
    import inspect

    from app.outbox import worker
    assert "billing_worker.run(stop)" in inspect.getsource(worker.main)


async def test_billing_sweep_and_status_commands(client, make_member_key, owner_conn):
    from tests.billing_helpers import price_list
    from tests.test_rotation import _cli
    _w, order_id = await completed_order(client, make_member_key, owner_conn)
    await price_list(owner_conn)
    swept = _cli("billing-sweep")
    assert swept.returncode == 0, swept.stderr
    lines = dict(line.split("\t") for line in swept.stdout.strip().splitlines())
    assert lines["ORDER_COMPLETED"] == "1" and lines["API_ORDER_RECEIVED"] == "1"
    status = _cli("billing-status")
    assert status.returncode == 0, status.stderr
    out = dict(line.split("\t", 1) for line in status.stdout.strip().splitlines())
    assert out["ORDER_COMPLETED"] == "1" and out["unreconciled_labs"] == "0" and out["price_list_in_force"] != "none"
    assert order_id not in status.stdout
