"""Plan 07 Task 7: the lab's own billing view and its GSTIN (P7-20)."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from tests.billing_helpers import approved_lab, completed_order, current_india_month, set_network
from tests.catalogue_helpers import OP, H
from tests.orders_helpers import B
from tests.results_helpers import lab_staff
from tests.test_billing_statements import _assign, _issue, _of, _prices

BASE = "/api/v1/lab/billing"
GETS = ("/summary", "/usage", "/statements", "/payments")


@pytest.fixture
def network(monkeypatch):
    return set_network(monkeypatch)


async def _world_with_invoice(client, operator_key, make_member_key, owner_conn):
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w, order_id = await completed_order(client, make_member_key, owner_conn, phone="+919812309501")
    await _assign(owner_conn, w.near.member_id, "STANDARD", month)
    statement_id = _of(await _issue(client, operator_key, month, lab_id=w.near.member_id),
                       w.near.member_id)[0]["statement_id"]
    paid = await client.post(f"/api/v1/admin/billing/labs/{w.near.member_id}/payments",
                             json={"amount_paise": 1_000, "method": "UPI", "reference": "UPI-LAB-VIEW-1",
                                   "received_on": f"{month:%Y-%m}-01"}, headers=OP(operator_key))
    assert paid.status_code == 201
    return w, order_id, statement_id, month


async def test_lab_admin_and_lab_key_see_their_own_billing(client, operator_key, make_member_key, owner_conn,
                                                           network):
    w, order_id, statement_id, month = await _world_with_invoice(client, operator_key, make_member_key, owner_conn)
    admin = await lab_staff(client, w.near.member_id, role="LAB_ADMIN")
    for headers in (H(w.near), admin):
        for path in GETS:
            r = await client.get(BASE + path, headers=headers)
            assert r.status_code == 200, (path, r.text)
        detail = await client.get(f"{BASE}/statements/{statement_id}", headers=headers)
        assert detail.status_code == 200
    usage = (await client.get(f"{BASE}/usage", params={"month": f"{month:%Y-%m}"}, headers=H(w.near))).json()
    ledger = dict((await owner_conn.execute(text(
        "SELECT usage_type::text, count(*) FROM usage_events WHERE lab_member_id = :l AND billing_month = :m "
        "GROUP BY usage_type"), {"l": w.near.member_id, "m": month})).all())
    assert usage["usage_counts"] == {"ORDER_COMPLETED": ledger.get("ORDER_COMPLETED", 0),
                                     "ORDER_COMPLETED_REVERSED": 0, "REPORT_PUBLISHED_TO_ABHA": 0,
                                     "API_ORDER_RECEIVED": ledger.get("API_ORDER_RECEIVED", 0)}
    assert usage["usage_counts"]["ORDER_COMPLETED"] == 1 and usage["total"] == 2
    assert {i["order_id"] for i in usage["items"]} == {order_id} and usage["billing_month"] == f"{month:%Y-%m}"
    own = (await client.get(f"{BASE}/statements/{statement_id}", headers=H(w.near))).json()
    operator = (await client.get(f"/api/v1/admin/billing/statements/{statement_id}", headers=OP(operator_key))).json()
    assert own == operator
    listed = (await client.get(f"{BASE}/statements", headers=H(w.near))).json()["items"]
    assert [i["statement_id"] for i in listed] == [statement_id]
    summary = (await client.get(f"{BASE}/summary", headers=H(w.near))).json()
    assert summary["billing_plan"] == "STANDARD" and summary["balance_paise"] == operator["total_paise"] - 1_000
    assert summary["billing_stage"] == "DUE" and summary["place_of_supply_state"] == "KA"
    payments = (await client.get(f"{BASE}/payments", headers=H(w.near))).json()["items"]
    assert [(p["payment_kind"], p["amount_paise"], p["reference"]) for p in payments] == [("PAYMENT", 1_000,
                                                                                         "UPI-LAB-VIEW-1")]


async def test_who_is_refused(client, operator_key, make_member_key, owner_conn, network):
    from tests.test_lab_list import approved_app
    from tests.test_shortlist import doctor_session
    w, _o, statement_id, _m = await _world_with_invoice(client, operator_key, make_member_key, owner_conn)
    staff = await lab_staff(client, w.near.member_id, role="LAB_STAFF")
    for path in GETS:
        r = await client.get(BASE + path, headers=staff)
        assert (r.status_code, r.json()["detail"]["code"]) == (403, "ROLE_NOT_ALLOWED"), path
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    _doctor, token = await doctor_session(client, owner_conn, w.clinic.member_id, "9000095001")
    for headers in (H(w.clinic), H(ehr), B(token)):
        r = await client.get(f"{BASE}/summary", headers=headers)
        assert (r.status_code, r.json()["detail"]["code"]) == (403, "LAB_ONLY")
    assert (await client.get(f"{BASE}/summary", headers=OP(operator_key))).status_code == 403
    pending = await make_member_key("LAB", "Pending Lab – TEST ONLY")
    r = await client.get(f"{BASE}/summary", headers=H(pending))
    assert (r.status_code, r.json()["detail"]["code"]) == (403, "MEMBER_NOT_APPROVED")
    r = await client.get(f"{BASE}/statements/{statement_id}", headers=H(w.mid))
    assert (r.status_code, r.json()["detail"]["code"]) == (404, "STATEMENT_NOT_FOUND")


async def test_suspended_lab_still_reads_its_billing(client, operator_key, make_member_key, owner_conn, network):
    w, _o, statement_id, _m = await _world_with_invoice(client, operator_key, make_member_key, owner_conn)
    r = await client.post(f"/api/v1/admin/members/{w.near.member_id}/suspend", json={"reason": "COMPLAINT"},
                          headers=OP(operator_key))
    assert r.status_code == 200
    for path in (*GETS, f"/statements/{statement_id}"):
        assert (await client.get(BASE + path, headers=H(w.near))).status_code == 200, path


async def test_gstin_profile_rules(client, operator_key, make_member_key, owner_conn, network):
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    lab = await approved_lab(make_member_key, owner_conn)
    await _assign(owner_conn, lab.member_id, "STANDARD", month)
    admin = await lab_staff(client, lab.member_id, role="LAB_ADMIN")
    staff = await lab_staff(client, lab.member_id, role="LAB_STAFF")
    url = f"{BASE}/profile"
    r = await client.put(url, json={"gstin": "29ABCDE1234F1ZW"}, headers=admin)
    assert r.status_code == 200, r.text
    assert r.json() == {"gstin": "29ABCDE1234F1ZW", "place_of_supply_state": "KA"}
    audit = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'billing.profile_changed'"))
             ).scalars().all()
    assert audit == [{"gstin_set": True}]
    r = await client.put(url, json={"gstin": "29ABCDE1234F1ZX"}, headers=admin)
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "GSTIN_INVALID")
    r = await client.put(url, json={"gstin": "33ABCDE1234F1Z7"}, headers=admin)
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "GSTIN_STATE_MISMATCH")
    r = await client.put(url, json={"gstin": "29ABCDE1234F1ZW"}, headers=staff)
    assert (r.status_code, r.json()["detail"]["code"]) == (403, "ROLE_NOT_ALLOWED")
    # A statement issued now snapshots the GSTIN; clearing it later never rewrites that statement.
    sid = _of(await _issue(client, operator_key, month, lab_id=lab.member_id), lab.member_id)[0]["statement_id"]
    r = await client.put(url, json={"gstin": None}, headers=H(lab))        # review round 1 (security M-4)
    assert (r.status_code, r.json()["detail"]["code"]) == (403, "LAB_ADMIN_SESSION_REQUIRED")
    r = await client.put(url, json={"gstin": None}, headers=admin)
    assert r.status_code == 200 and r.json() == {"gstin": None, "place_of_supply_state": "KA"}
    out = (await client.get(f"{BASE}/statements/{sid}", headers=H(lab))).json()
    assert out["recipient"]["gstin"] == "29ABCDE1234F1ZW"
    version = (await owner_conn.execute(text("SELECT profile_version FROM lab_billing_accounts WHERE lab_member_id = "
                                             ":l"), {"l": lab.member_id})).scalar_one()
    assert version == 3
    await owner_conn.execute(text("UPDATE members SET state = NULL WHERE id = :l"), {"l": lab.member_id})
    r = await client.put(url, json={"gstin": "29ABCDE1234F1ZW"}, headers=admin)
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "LAB_STATE_MISSING")
    assert "29ABCDE1234F1ZW" not in str((await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'billing.profile_changed'"))).scalars().all())


async def test_usage_month_validation(client, make_member_key, owner_conn):
    lab = await approved_lab(make_member_key, owner_conn)
    r = await client.get(f"{BASE}/usage", params={"month": "2026-13"}, headers=H(lab))
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "MONTH_INVALID")
    assert (await client.get(f"{BASE}/usage", params={"limit": 500}, headers=H(lab))).status_code == 422
    assert (await client.get(f"{BASE}/usage", params={"offset": -1}, headers=H(lab))).status_code == 422
    r = await client.get(f"{BASE}/usage", headers=H(lab))
    assert r.status_code == 200 and r.json()["total"] == 0
