"""Plan WEB task B6 (O-12): the operator's support view of an order, the text-status lists as routes, and the CLI's
``deactivate-operator-user``. Ids, states and counts only; every read audited; members refused. Each test names the
mutation it kills."""

from __future__ import annotations

import subprocess
import sys

from sqlalchemy import text

from tests.orders_helpers import B, count, key_headers
from tests.results_helpers import H, add_report, at_sample
from tests.test_people import make_user, sign_in

ROUTES = ("/api/v1/admin/orders/{id}", "/api/v1/admin/texts/phone-status", "/api/v1/admin/texts/cancelled-orders")
#: A patient's details that must never reach the operator (the order's patient, its note, values, prices).
SECRETS = ("Meena", "Test Rao", "9812367", "fasting", "13.50", "g/dL")


def op(key, actor="ops:helpdesk-1"):
    return {"X-API-Key": key.raw, **({"X-Actor-Id": actor} if actor else {})}


async def a_critical_order(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone="+919812367001",
                                  clinical_note="fasting since 8 pm")
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    return w, order_id


async def test_support_view_has_no_patient_detail(client, make_member_key, owner_conn, operator_key):
    """*Kills:* returning ``order_out`` (the clinic's full view) to the operator."""
    _w, order_id = await a_critical_order(client, make_member_key, owner_conn)
    r = await client.get(f"/api/v1/admin/orders/{order_id}", headers=op(operator_key))
    assert r.status_code == 200, r.text
    view = r.json()
    assert set(view) == {"id", "short_ref", "order_kind", "status", "status_changed_at", "created_at", "door",
                         "sender_member_id", "clinic_member_id", "lab_member_id", "attention", "critical_alert",
                         "sends", "events"}
    assert view["status"] == "REPORT_READY" and view["attention"] == "CRITICAL_RESULT"
    assert view["critical_alert"]["acknowledged_at"] is None and view["sends"] and view["events"]
    assert "note" not in view["events"][0] and "prices" not in view["sends"][0]
    for secret in SECRETS:
        assert secret not in r.text, secret


async def test_support_view_audited_with_ids_only(client, make_member_key, owner_conn, operator_key):
    _w, order_id = await a_critical_order(client, make_member_key, owner_conn)
    assert (await client.get(f"/api/v1/admin/orders/{order_id}", headers=op(operator_key))).status_code == 200
    row = (await owner_conn.execute(text("SELECT actor_type, actor_user_id, subject_id, detail FROM audit_events WHERE "
                                         "action = 'order.support_viewed'"))).one()
    assert (row.actor_type, row.actor_user_id, row.subject_id, row.detail) == (
        "API_KEY", "ops:helpdesk-1", order_id, {"order_id": order_id})
    r = await client.get("/api/v1/admin/orders/00000000-0000-0000-0000-000000000000", headers=op(operator_key))
    assert r.status_code == 404


async def test_text_status_routes_audited(client, make_member_key, owner_conn, operator_key):
    """*Kills:* an unaudited operator read."""
    for path, view in (("/api/v1/admin/texts/phone-status", "PHONE_STATUS"),
                       ("/api/v1/admin/texts/cancelled-orders?days=3", "CANCELLED_ORDERS")):
        before = await count(owner_conn, "SELECT count(*) FROM audit_events WHERE action = 'texts.status_viewed'")
        assert (await client.get(path, headers=op(operator_key))).status_code == 200
        detail = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'texts.status_viewed' "
                                                "ORDER BY occurred_at DESC, id DESC LIMIT 1"))).scalar_one()
        assert await count(owner_conn, "SELECT count(*) FROM audit_events WHERE action = 'texts.status_viewed'") \
            == before + 1
        assert detail["view"] == view and detail["rows"] == 0


async def test_member_and_lab_sessions_refused_on_all_three(client, make_member_key, owner_conn):
    """A clinic key, a clinic admin's session and a lab's key: 403 on all three routes. *Kills:* ``MemberCaller``
    instead of ``OperatorCaller``."""
    w, order_id = await a_critical_order(client, make_member_key, owner_conn)
    await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+919000087001", full_name="Clinic Admin Test")
    admin = B((await sign_in(client, "9000087001", "+919000087001"))["session_token"])
    for headers in (key_headers(w.clinic), admin, H(w.near)):
        for route in ROUTES:
            r = await client.get(route.format(id=order_id), headers=headers)
            assert r.status_code == 403, (route, r.status_code, r.text)


async def test_operator_key_needs_x_actor_id(client, make_member_key, owner_conn, operator_key):
    _w, order_id = await a_critical_order(client, make_member_key, owner_conn)
    for route in ROUTES:
        r = await client.get(route.format(id=order_id), headers=op(operator_key, actor=None))
        assert r.status_code == 400 and r.json()["detail"]["code"] == "ACTOR_REQUIRED", route


def _cli(*args) -> subprocess.CompletedProcess:
    from tests.test_billing_schema import BACKEND
    return subprocess.run([sys.executable, "-m", "app.cli", *args], cwd=str(BACKEND), capture_output=True, text=True,
                          timeout=120)


async def test_text_status_matches_the_cli_output(client, make_member_key, owner_conn, operator_key, monkeypatch):
    """The routes and the CLI print the same rows (one implementation, ``app.messaging.status``)."""
    from app.config import get_settings
    from tests.family_helpers import fam_headers, family_body, family_world, place_family
    f = await family_world(client, make_member_key, owner_conn)
    # a held routine text (ceiling 0) and an order cancelled before any lab acted
    monkeypatch.setattr(get_settings(), "PATIENT_TEXTS_PER_PHONE_PER_DAY", 0)
    o = await place_family(client, f.app, family_body("ASK_PATIENT", phone="+919812367011"))
    r = await client.post(f"/api/v1/orders/{o['id']}/cancel", json={"reason": "ORDERED_IN_ERROR"},
                          headers=fam_headers(f.app))
    assert r.status_code == 200, r.text
    from app.db import SessionLocal
    from app.messaging import ceiling
    async with SessionLocal() as s:
        assert not await ceiling.allow_routine(s, "+919812367011", f.app.member_id, None, order_id=None)
        await s.commit()
    phone = (await client.get("/api/v1/admin/texts/phone-status", headers=op(operator_key))).json()
    cancelled = (await client.get("/api/v1/admin/texts/cancelled-orders?days=1", headers=op(operator_key))).json()
    assert phone["unreadable"] == 0 and len(phone["rows"]) == 1 and len(cancelled["rows"]) == 1
    cli_phone = _cli("phone-text-status")
    cli_cancelled = _cli("cancelled-order-status", "--days", "1")
    assert cli_phone.returncode == 0 and cli_cancelled.returncode == 0, cli_phone.stderr + cli_cancelled.stderr
    row = phone["rows"][0]
    assert (f"{row['phone_digest']}\tsender {row['sender_member_id']}\tclinic {row['clinic_member_id']}\t"
            f"{row['held_on']}\theld {row['held_count']}\t{row['state']}") in cli_phone.stdout
    assert f"unreadable\t{phone['unreadable']}" in cli_phone.stdout
    c = cancelled["rows"][0]
    assert (f"sender {c['sender_member_id']}\t{c['phone_digest']}\tcancelled before any lab acted {c['cancelled']}"
            in cli_cancelled.stdout)


async def test_days_bounds(client, operator_key):
    for days, status in (("0", 422), ("91", 422), ("1", 200), ("90", 200)):
        r = await client.get(f"/api/v1/admin/texts/cancelled-orders?days={days}", headers=op(operator_key))
        assert r.status_code == status, (days, r.text)


async def test_deactivate_operator_user_ends_its_sessions_and_is_audited(client, owner_conn, make_member_key):
    """The e2e harness's clean-up: the person's OPERATOR membership revoked, every session ended (the next request is
    401), the person deactivated, one audit row; a non-operator user is refused."""
    from app.db import dispose_engines
    user_id, _m = await make_user(None, role="OPERATOR", phone="+919000087011", full_name="Operator Person Test")
    token = (await sign_in(client, "9000087011", "+919000087011"))["session_token"]
    assert (await client.get("/api/v1/admin/texts/phone-status", headers=B(token))).status_code == 200
    await dispose_engines()
    done = _cli("deactivate-operator-user", "--user-id", str(user_id), "--actor", "ops:e2e-teardown")
    assert done.returncode == 0, done.stderr
    assert "memberships_revoked\t1" in done.stdout and "sessions_ended\t1" in done.stdout
    assert (await client.get("/api/v1/admin/texts/phone-status", headers=B(token))).status_code == 401
    active = (await owner_conn.execute(text("SELECT is_active FROM users WHERE id = :u"), {"u": user_id})).scalar_one()
    assert active is False
    detail = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = "
                                            "'operator_user.deactivated'"))).scalar_one()
    assert detail == {"user_id": str(user_id), "memberships_revoked": 1, "sessions_ended": 1, "deactivated": True}
    lab = await make_member_key("LAB", "Some Lab – TEST ONLY")
    other, _m = await make_user(lab.member_id, role="LAB_ADMIN", phone="+919000087012", full_name="Not Operator Test")
    refused = _cli("deactivate-operator-user", "--user-id", str(other), "--actor", "ops:e2e-teardown")
    assert refused.returncode != 0 and "not an operator user" in refused.stdout + refused.stderr
