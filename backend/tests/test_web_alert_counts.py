"""Plan WEB task B3: count-only alert routes for the pages' background checks — ``GET /api/v1/orders/alert-counts`` and
``GET /api/v1/lab/orders/alert-counts``. The counts equal the lists' totals under the same visibility; no ids, no names,
no audit row, never a results read. Each test names the mutation it kills."""

from __future__ import annotations

from sqlalchemy import text

from tests.orders_helpers import B, body, count, key_headers, place, staff_session, world
from tests.results_helpers import H, add_report, correct
from tests.test_shortlist import doctor_session

CLINIC = "/api/v1/orders/alert-counts"
LAB = "/api/v1/lab/orders/alert-counts"


async def sampled(client, w, doctor_id, phone):
    o = await place(client, key_headers(w.clinic), body(doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone))
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))).status_code == 200
    return o["id"]


async def list_total(client, headers, **query) -> int:
    r = await client.get("/api/v1/orders", params={**query, "limit": 1}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["total"]


async def counts(client, headers, path=CLINIC) -> dict:
    r = await client.get(path, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def clinic_world(client, make_member_key, owner_conn):
    """Two doctors with logins; doctor 1 has a critical order and an order needing attention, doctor 2 a critical one;
    one more order with no flag."""
    w = await world(client, make_member_key, owner_conn)
    d1, s1 = await doctor_session(client, owner_conn, w.clinic.member_id, "9000086101", "KA/CNT/1")
    d2, s2 = await doctor_session(client, owner_conn, w.clinic.member_id, "9000086102", "KA/CNT/2")
    crit1 = await sampled(client, w, d1, "+919812366001")
    await add_report(client, H(w.near), crit1, ["CBC"], critical=True)
    corrected = await sampled(client, w, d1, "+919812366002")
    first = await add_report(client, H(w.near), corrected, ["CBC"])
    await correct(client, H(w.near), corrected, first["id"], tests=["CBC"])
    crit2 = await sampled(client, w, d2, "+919812366003")
    await add_report(client, H(w.near), crit2, ["CBC"], critical=True)
    await place(client, key_headers(w.clinic), body(d2, phone="+919812366004"))
    return w, (d1, s1), (d2, s2), corrected


async def test_counts_equal_the_lists_totals_for_doctor_staff_and_visibility_on(client, make_member_key, owner_conn):
    """For the clinic's key, each doctor (own orders), staff, and the doctors again with "doctors see all the clinic's
    orders" on: each count equals the list's total for the same caller. *Kills:* a second visibility rule."""
    w, (_d1, s1), (_d2, s2), _ = await clinic_world(client, make_member_key, owner_conn)
    staff = B(await staff_session(client, w.clinic.member_id))
    callers = {"key": key_headers(w.clinic), "doctor1": B(s1), "doctor2": B(s2), "staff": staff}
    seen = {}
    for visibility in (False, True):
        await owner_conn.execute(text("UPDATE members SET doctors_see_all_clinic_orders = :v WHERE id = :m"),
                                 {"v": visibility, "m": w.clinic.member_id})
        for name, headers in callers.items():
            got = await counts(client, headers)
            assert set(got) == {"critical_unacknowledged", "attention"}
            assert got == {"critical_unacknowledged": await list_total(client, headers, critical="true"),
                           "attention": await list_total(client, headers, attention="true")}, (name, visibility)
            seen[(name, visibility)] = got
    assert seen[("key", False)] == {"critical_unacknowledged": 2, "attention": 3}
    assert seen[("doctor1", False)] == {"critical_unacknowledged": 1, "attention": 2}
    assert seen[("doctor2", False)] == {"critical_unacknowledged": 1, "attention": 1}
    assert seen[("doctor1", True)] == seen[("key", True)]


async def test_other_clinics_orders_never_counted(client, make_member_key, owner_conn):
    from tests.test_lab_list import approved_clinic
    w, *_ = await clinic_world(client, make_member_key, owner_conn)
    other = await approved_clinic(make_member_key, owner_conn)
    assert await counts(client, key_headers(other)) == {"critical_unacknowledged": 0, "attention": 0}
    assert (await counts(client, key_headers(w.clinic)))["critical_unacknowledged"] == 2


async def test_lab_counts_equal_its_views(client, make_member_key, owner_conn):
    """new_orders = the list's SENT total; critical_open = orders whose view shows an unacknowledged alert; overdue =
    orders whose view says overdue. *Kills:* a count rule of its own drifting from the view."""
    w, (_d1, s1), _d2, _ = await clinic_world(client, make_member_key, owner_conn)
    await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                     phone="+919812366011"))            # SENT, not yet accepted
    overdue = await sampled(client, w, w.doctor_id, "+919812366012")
    await owner_conn.execute(text("UPDATE orders SET stall_alerted_at = now() WHERE id = :o"), {"o": overdue})
    # one critical acknowledged by the doctor: no longer open
    crit1 = (await owner_conn.execute(text("SELECT order_id FROM critical_alerts ca JOIN orders o ON o.id = ca.order_id "
                                           "WHERE o.doctor_id = :d"), {"d": _d1})).scalar_one()
    assert (await client.post(f"/api/v1/orders/{crit1}/critical-alerts/acknowledge", headers=B(s1))).status_code == 200
    got = await counts(client, H(w.near), LAB)
    assert set(got) == {"new_orders", "critical_open", "overdue"}
    r = await client.get("/api/v1/lab/orders", params={"status": "SENT", "limit": 1}, headers=H(w.near))
    assert got["new_orders"] == r.json()["total"] == 1
    page = (await client.get("/api/v1/lab/orders", params={"limit": 100}, headers=H(w.near))).json()["items"]
    views = [(await client.get(f"/api/v1/lab/orders/{o['id']}", headers=H(w.near))).json() for o in page]
    assert got["critical_open"] == sum(1 for v in views if v["critical_alert"] and
                                       v["critical_alert"]["acknowledged_at"] is None) == 1
    assert got["overdue"] == sum(1 for v in views if v["overdue"]) == 1


async def test_counts_never_clear_attention(client, make_member_key, owner_conn):
    """Counts read three times: the corrected order's flag and its reviewed mark are unchanged. *Kills:* a count route
    calling ``record_results_view`` / ``mark_reviewed``."""
    w, (_d1, s1), _d2, corrected = await clinic_world(client, make_member_key, owner_conn)
    before = (await owner_conn.execute(text("SELECT attention::text, results_reviewed_seq FROM orders WHERE id = :o"),
                                       {"o": corrected})).one()
    assert before.attention == "REPORT_CORRECTED"
    for headers in (B(s1), key_headers(w.clinic), B(s1)):
        await counts(client, headers)
    after = (await owner_conn.execute(text("SELECT attention::text, results_reviewed_seq FROM orders WHERE id = :o"),
                                      {"o": corrected})).one()
    assert tuple(after) == tuple(before)


async def test_no_audit_row_written(client, make_member_key, owner_conn):
    """*Kills:* an audited count route (a list read writes ``orders.listed``)."""
    w, (_d1, s1), _d2, _ = await clinic_world(client, make_member_key, owner_conn)
    before = await count(owner_conn, "SELECT count(*) FROM audit_events")
    await counts(client, B(s1))
    await counts(client, key_headers(w.clinic))
    await counts(client, H(w.near), LAB)
    assert await count(owner_conn, "SELECT count(*) FROM audit_events") == before


async def test_operator_refused(client, make_member_key, owner_conn, operator_key):
    w, *_ = await clinic_world(client, make_member_key, owner_conn)
    op = {"X-API-Key": operator_key.raw, "X-Actor-Id": "op:1"}
    for path in (CLINIC, LAB):
        assert (await client.get(path, headers=op)).status_code == 403
    assert (await client.get(LAB, headers=key_headers(w.clinic))).json()["detail"]["code"] == "LAB_ONLY"
    assert (await client.get(CLINIC, headers=H(w.near))).json()["detail"]["code"] == "KIND_NOT_ALLOWED"


async def test_route_not_captured_by_the_id_route(client, make_member_key, owner_conn):
    """Literal routes before ``/{order_id}`` (rule 11): a 422 "not a uuid" would mean the id route caught it."""
    w = await world(client, make_member_key, owner_conn)
    assert set(await counts(client, key_headers(w.clinic))) == {"critical_unacknowledged", "attention"}
    assert set(await counts(client, H(w.near), LAB)) == {"new_orders", "critical_open", "overdue"}
