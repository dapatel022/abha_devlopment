"""Plan WEB task B7 (W-1, W-6, W-7, W-9): patient-free order reads for the pages — ``open_flags`` (every outstanding
attention kind), ``viewer_actions`` (what this caller may do, by the routes' own checks), ``/seq`` (has the order
changed?) and the lab view's ``short_ref``. Opening an order never reads (or clears) its results. Each test names the
mutation it kills."""

from __future__ import annotations

import uuid

import httpx
import pytest_asyncio
from sqlalchemy import text

from tests.orders_helpers import B, body, count, key_headers, place, staff_session, world
from tests.results_helpers import H, add_report, correct
from tests.test_people import make_user, sign_in
from tests.test_shortlist import doctor_session


async def sampled(client, w, doctor_id, phone):
    o = await place(client, key_headers(w.clinic), body(doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone))
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))).status_code == 200
    return o["id"]


async def read(client, headers, order_id) -> dict:
    r = await client.get(f"/api/v1/orders/{order_id}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def three_flags(client, make_member_key, owner_conn, phone="+919812368001"):
    """An order with an open critical alert, a correction and a test not performed — and the ordering doctor's login."""
    w = await world(client, make_member_key, owner_conn)
    d1, s1 = await doctor_session(client, owner_conn, w.clinic.member_id, "9000088101", "KA/RD/1")
    order_id = await sampled(client, w, d1, phone)
    first = await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await correct(client, H(w.near), order_id, first["id"], tests=["CBC"])
    r = await client.post(f"/api/v1/lab/orders/{order_id}/tests/HBA1C/not-performed",
                          json={"reason": "SAMPLE_UNSUITABLE"}, headers=H(w.near))
    assert r.status_code == 200, r.text
    return w, order_id, d1, s1


async def test_open_flags_lists_every_outstanding_kind(client, make_member_key, owner_conn):
    """*Kills:* returning only the priority slot."""
    w, order_id, _d1, _s1 = await three_flags(client, make_member_key, owner_conn)
    view = await read(client, key_headers(w.clinic), order_id)
    assert view["open_flags"] == ["CRITICAL_RESULT", "REPORT_CORRECTED", "TEST_NOT_PERFORMED"]
    assert view["attention"] == "CRITICAL_RESULT"


async def test_attention_is_the_first_open_flag(client, make_member_key, owner_conn):
    """Across a sequence of states (critical + correction + not performed → acknowledged → reviewed → overdue), the
    stored slot is always the first open flag. *Kills:* the slot and the list drifting apart (two rules)."""
    from app.db import SessionLocal
    from app.orders.models import Order
    from app.results.service import recompute_attention
    w, order_id, _d1, s1 = await three_flags(client, make_member_key, owner_conn)
    seen = []

    async def check():
        view = await read(client, key_headers(w.clinic), order_id)
        assert view["attention"] == (view["open_flags"][0] if view["open_flags"] else None), view["open_flags"]
        seen.append(view["open_flags"])

    await check()
    r = await client.post(f"/api/v1/orders/{order_id}/results/mark-reviewed", headers=key_headers(w.clinic))
    assert r.status_code == 200, r.text
    await check()
    assert (await client.post(f"/api/v1/orders/{order_id}/critical-alerts/acknowledge", headers=B(s1))).status_code \
        == 200
    await check()
    await owner_conn.execute(text("UPDATE orders SET stall_alerted_at = now() WHERE id = :o"), {"o": order_id})
    async with SessionLocal() as s:
        order = await s.get(Order, uuid.UUID(order_id))
        await recompute_attention(s, order)
        await s.commit()
    await check()
    assert seen == [["CRITICAL_RESULT", "REPORT_CORRECTED", "TEST_NOT_PERFORMED"], ["CRITICAL_RESULT"], [],
                    ["REPORT_OVERDUE"]]


async def test_order_read_never_clears_flags(client, make_member_key, owner_conn):
    """The ordering doctor opens the order twice: the flags and the reviewed mark are unchanged (only "Show results"
    is a review). *Kills:* ``order_out`` calling ``mark_reviewed`` / ``record_results_view``."""
    _w, order_id, _d1, s1 = await three_flags(client, make_member_key, owner_conn)
    before = (await owner_conn.execute(text("SELECT attention::text, results_reviewed_seq FROM orders WHERE id = :o"),
                                       {"o": order_id})).one()
    first = await read(client, B(s1), order_id)
    second = await read(client, B(s1), order_id)
    after = (await owner_conn.execute(text("SELECT attention::text, results_reviewed_seq FROM orders WHERE id = :o"),
                                      {"o": order_id})).one()
    assert tuple(after) == tuple(before) and first["open_flags"] == second["open_flags"] != []


@pytest_asyncio.fixture
async def rollback_client():
    """The real app, except that every request's transaction is ROLLED BACK — an action route can be asked "would you
    refuse me?" without changing the order."""
    from app.db import SessionLocal, get_db
    from app.main import create_app

    async def rolled_back():
        async with SessionLocal() as session:
            yield session
            await session.rollback()

    app = create_app()
    app.dependency_overrides[get_db] = rolled_back
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_viewer_actions_equal_what_the_routes_answer(client, rollback_client, make_member_key, owner_conn):
    """For the ordering doctor, a colleague doctor (with "doctors see all the clinic's orders" on), staff, an admin and
    the clinic's key: each ``may_x`` is true exactly when its route does not refuse the caller (403/404) — the route
    called in a rolled-back transaction. *Kills:* a copied rule (e.g. ``visible_order`` without ``own_only``)."""
    w, order_id, _d1, s1 = await three_flags(client, make_member_key, owner_conn)
    _d2, s2 = await doctor_session(client, owner_conn, w.clinic.member_id, "9000088102", "KA/RD/2")
    await owner_conn.execute(text("UPDATE members SET doctors_see_all_clinic_orders = true WHERE id = :m"),
                             {"m": w.clinic.member_id})
    await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+919000088103", full_name="Clinic Admin Test")
    admin = B((await sign_in(client, "9000088103", "+919000088103"))["session_token"])
    callers = {"doctor_own": B(s1), "doctor_colleague": B(s2), "staff": B(await staff_session(client, w.clinic.member_id)),
               "admin": admin, "key": key_headers(w.clinic)}
    routes = {"may_cancel": ("POST", f"/api/v1/orders/{order_id}/cancel", {"reason": "ORDERED_IN_ERROR"}),
              "may_resend": ("POST", f"/api/v1/orders/{order_id}/resend-link", None),
              "may_acknowledge": ("POST", f"/api/v1/orders/{order_id}/critical-alerts/acknowledge", None),
              "may_correct_abha": ("PATCH", f"/api/v1/orders/{order_id}/abha", {"abha_number": "91-2345-6789-0123"})}
    expected = {"doctor_own": True, "doctor_colleague": False, "admin": True, "key": True}
    for name, headers in callers.items():
        actions = (await read(client, headers, order_id))["viewer_actions"]
        for field, (method, path, json) in routes.items():
            r = await rollback_client.request(method, path, json=json,
                                              headers={**headers, "Idempotency-Key": f"va-{name}-{field}"})
            allowed = r.status_code not in (403, 404)
            assert actions[field] is allowed, (name, field, r.status_code, r.text[:160])
            if name in expected:
                assert allowed is expected[name], (name, field, r.status_code)
        if name == "staff":
            assert actions == {"may_cancel": True, "may_resend": True, "may_acknowledge": False,
                               "may_correct_abha": True}
    # nothing was changed by the rolled-back calls
    assert (await owner_conn.execute(text("SELECT status::text FROM orders WHERE id = :o"), {"o": order_id})
            ).scalar_one() == "REPORT_READY"


async def test_seq_changes_with_every_event_and_critical(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                        phone="+919812368011"))
    path = f"/api/v1/orders/{o['id']}/seq"
    values = [(await client.get(path, headers=key_headers(w.clinic))).json()]
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
        values.append((await client.get(path, headers=key_headers(w.clinic))).json())
    await add_report(client, H(w.near), o["id"], ["CBC"], critical=True)
    values.append((await client.get(path, headers=key_headers(w.clinic))).json())
    seqs = [v["event_seq"] for v in values]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs), seqs
    assert [v["critical_unacknowledged"] for v in values] == [False, False, False, True]
    stored = (await owner_conn.execute(text("SELECT event_seq FROM orders WHERE id = :o"), {"o": o["id"]})).scalar_one()
    assert seqs[-1] == stored


async def test_seq_routes_not_audited_and_patient_free(client, make_member_key, owner_conn):
    w, order_id, _d1, s1 = await three_flags(client, make_member_key, owner_conn)
    before = await count(owner_conn, "SELECT count(*) FROM audit_events")
    clinic = await client.get(f"/api/v1/orders/{order_id}/seq", headers=B(s1))
    lab = await client.get(f"/api/v1/lab/orders/{order_id}/seq", headers=H(w.near))
    assert await count(owner_conn, "SELECT count(*) FROM audit_events") == before
    assert set(clinic.json()) == {"event_seq", "critical_unacknowledged"} and set(lab.json()) == {"event_seq"}
    assert "Meena" not in clinic.text + lab.text


async def test_seq_never_reads_results(client, make_member_key, owner_conn):
    """*Kills:* the seq route calling ``record_results_view`` (a doctor's results read clears flags)."""
    _w, order_id, _d1, s1 = await three_flags(client, make_member_key, owner_conn)
    before = (await owner_conn.execute(text("SELECT results_reviewed_seq FROM orders WHERE id = :o"),
                                       {"o": order_id})).scalar_one()
    for _ in range(3):
        assert (await client.get(f"/api/v1/orders/{order_id}/seq", headers=B(s1))).status_code == 200
    assert (await owner_conn.execute(text("SELECT results_reviewed_seq FROM orders WHERE id = :o"),
                                     {"o": order_id})).scalar_one() == before


async def test_lab_seq_404_after_the_order_moved(client, make_member_key, owner_conn):
    from tests.test_patient_links import open_order
    phone = "+919812368021"
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    patient = await open_order(client, phone)
    assert (await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.near.member_id)},
                              headers=patient)).status_code == 200
    assert (await client.get(f"/api/v1/lab/orders/{o['id']}/seq", headers=H(w.near))).status_code == 200
    assert (await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.mid.member_id)},
                              headers=patient)).status_code == 200
    r = await client.get(f"/api/v1/lab/orders/{o['id']}/seq", headers=H(w.near))
    assert r.status_code == 404 and r.json()["detail"]["code"] == "ORDER_NOT_FOUND"
    assert (await client.get(f"/api/v1/lab/orders/{o['id']}/seq", headers=H(w.mid))).status_code == 200


async def test_lab_order_carries_short_ref(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                        phone="+919812368031"))
    view = (await client.get(f"/api/v1/lab/orders/{o['id']}", headers=H(w.near))).json()
    head = o["id"].replace("-", "")[:8].upper()
    assert view["short_ref"] == f"{head[:4]}-{head[4:]}"
    clinic_view = await read(client, key_headers(w.clinic), o["id"])
    assert view["short_ref"] == clinic_view["short_ref"]


async def test_seq_routes_not_captured_by_the_id_route(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                        phone="+919812368041"))
    clinic = (await client.get(f"/api/v1/orders/{o['id']}/seq", headers=key_headers(w.clinic))).json()
    lab = (await client.get(f"/api/v1/lab/orders/{o['id']}/seq", headers=H(w.near))).json()
    assert set(clinic) == {"event_seq", "critical_unacknowledged"} and set(lab) == {"event_seq"}
