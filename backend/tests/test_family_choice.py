"""Plan 05 task 3: after creation — the app chooses again, cancel, the patient's link, timers, what the lab sees, what
the app reads (rulings P5-9..P5-11, P5-22, P5-23)."""

from sqlalchemy import text

from tests.family_helpers import (
    ACTOR,
    FAMILY_PHONE,
    child_body,
    fam_headers,
    family_app,
    family_body,
    family_world,
    place_family,
)
from tests.orders_helpers import H, body, count, key_headers, messages_to, place
from tests.test_lab_list import KORAMANGALA, lab_list
from tests.test_order_timers import age, sweep
from tests.test_patient_links import open_order
from tests.test_webhooks import new_secret


async def _choose(client, app, order_id, lab, *, actor=ACTOR, expect=200):
    r = await client.post(f"/api/v1/orders/{order_id}/lab-choice", json={"lab_id": str(getattr(lab, "member_id", lab))},
                          headers=fam_headers(app, actor))
    assert r.status_code == expect, r.text
    return r.json()


async def _sends(owner_conn, order_id):
    return [tuple(r) for r in (await owner_conn.execute(text(
        "SELECT seq_no, lab_member_id, evidence::text, evidence_actor, end_reason::text FROM order_sends "
        "WHERE order_id = :o ORDER BY seq_no"), {"o": order_id})).all()]


async def test_app_chooses_again_after_a_decline(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near))
    r = await client.post(f"/api/v1/lab/orders/{o['id']}/decline", json={"reason": "NO_CAPACITY"}, headers=H(f.near))
    assert r.status_code == 200, r.text
    assert (await owner_conn.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": o["id"]})
            ).scalar_one() == "AWAITING_PATIENT_CHOICE"
    out = await _choose(client, f.app, o["id"], f.mid)
    assert out["status"] == "SENT" and out["lab"]["id"] == str(f.mid.member_id)
    sends = await _sends(owner_conn, o["id"])
    assert sends == [(1, f.near.member_id, "APP_RECORDED_PATIENT_CHOICE", ACTOR, "DECLINED"),
                     (2, f.mid.member_id, "APP_RECORDED_PATIENT_CHOICE", ACTOR, None)]
    assert (await client.get(f"/api/v1/lab/orders/{o['id']}", headers=H(f.near))).status_code == 404


async def test_app_moves_a_sent_order_before_acceptance(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near))
    await _choose(client, f.app, o["id"], f.mid)
    sends = await _sends(owner_conn, o["id"])
    assert [s[4] for s in sends] == ["PATIENT_CHANGED_LAB", None]
    assert (await client.get(f"/api/v1/lab/orders/{o['id']}", headers=H(f.near))).status_code == 404
    r = await client.post(f"/api/v1/lab/orders/{o['id']}/accept", headers=H(f.mid))
    assert r.status_code == 200, r.text
    r = await _choose(client, f.app, o["id"], f.far, expect=409)
    assert r["detail"]["code"] == "ORDER_STATE_CONFLICT"


async def test_lab_choice_refusals(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("DECIDE_LATER"))
    r = await _choose(client, f.app, o["id"], f.near, actor=None, expect=422)
    assert r["detail"]["code"] == "ACTOR_REQUIRED"
    clinic_order = await place(client, key_headers(f.clinic), body(f.doctor_id))
    r = await client.post(f"/api/v1/orders/{clinic_order['id']}/lab-choice", json={"lab_id": str(f.near.member_id)},
                          headers=key_headers(f.clinic))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "FAMILY_APPS_ONLY"
    other = await family_app(make_member_key, owner_conn, "Other Family App – TEST ONLY")
    r = await _choose(client, other, o["id"], f.near, expect=404)
    unpriced = await make_member_key("LAB", "Unpriced Lab – TEST ONLY")
    r = await _choose(client, f.app, o["id"], unpriced, expect=409)
    assert r["detail"]["code"] == "LAB_CANNOT_RECEIVE"
    assert (await owner_conn.execute(text("SELECT code_digest IS NOT NULL FROM orders WHERE id = :o"),
                                     {"o": o["id"]})).scalar_one() is True
    await _choose(client, f.app, o["id"], f.near)
    assert (await owner_conn.execute(text("SELECT code_digest IS NULL FROM orders WHERE id = :o"),
                                     {"o": o["id"]})).scalar_one() is True    # a choice clears the live code


async def test_patient_link_still_works_on_a_family_order(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("ASK_PATIENT"))
    patient = await open_order(client, FAMILY_PHONE)
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(f.near.member_id)}, headers=patient)
    assert r.status_code == 200 and r.json()["status"] == "SENT", r.text
    assert [s[2] for s in await _sends(owner_conn, o["id"])] == ["PATIENT_LINK_OTP"]


async def test_app_and_patient_cancel_family_orders(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near))
    r = await client.post(f"/api/v1/orders/{o['id']}/cancel", json={"reason": "PATIENT_REQUEST"},
                          headers=fam_headers(f.app))
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED", r.text
    assert [t for t, _b in await messages_to(FAMILY_PHONE)] == ["ORDER_CANCELLED"]
    o2 = await place_family(client, f.app, family_body("ASK_PATIENT", ref="member-2"))
    patient = await open_order(client, FAMILY_PHONE)
    r = await client.post("/api/v1/patient/order/cancel", headers=patient)
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED", r.text
    assert (await owner_conn.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": o2["id"]})
            ).scalar_one() == "CANCELLED"


async def test_lab_sees_ordered_through_and_no_doctor(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, child_body("CHOSEN_IN_APP", f.near))
    r = await client.get(f"/api/v1/lab/orders/{o['id']}", headers=H(f.near))
    assert r.status_code == 200, r.text
    view = r.json()
    assert view["ordered_through"] == {"id": str(f.app.member_id), "name": "Family App – TEST ONLY"}
    assert view["no_doctor"] is True and view["patient_is_minor"] is True
    assert view["doctor"] is None and view["clinic"] is None
    for leaked in ("family_account_ref", "relationship", "consent", "acct-0001", "CHILD", "PARENT_OR_GUARDIAN"):
        assert leaked not in r.text, leaked
    clinic_order = await place(client, key_headers(f.clinic), body(f.doctor_id, "PATIENT_CHOSE_IN_CLINIC", f.near))
    clinic_view = (await client.get(f"/api/v1/lab/orders/{clinic_order['id']}", headers=H(f.near))).json()
    assert clinic_view["ordered_through"] is None and clinic_view["no_doctor"] is False
    assert clinic_view["patient_is_minor"] is None


async def test_family_timers_flag_and_webhook_without_a_clinic(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    await new_secret(client, f.app)
    o = await place_family(client, f.app, family_body("ASK_PATIENT"))
    await age(owner_conn, o["id"], 25)
    assert (await sweep())["reminded"] == 1
    row = (await owner_conn.execute(text("SELECT status, attention FROM orders WHERE id = :o"), {"o": o["id"]})).one()
    assert tuple(row) == ("AWAITING_PATIENT_CHOICE", "AWAITING_PATIENT_TOO_LONG")
    assert [t for t, _b in await messages_to(FAMILY_PHONE)] == ["ORDER_LINK", "ORDER_REMINDER"]
    hooks = (await owner_conn.execute(text("SELECT member_id, event_type FROM webhook_deliveries WHERE order_id = :o "
                                           "ORDER BY seq"), {"o": o["id"]})).all()
    assert [tuple(h) for h in hooks] == [(f.app.member_id, "order.status_changed"),
                                         (f.app.member_id, "order.reminder_sent")]
    payloads = (await owner_conn.execute(text("SELECT payload FROM webhook_deliveries WHERE order_id = :o"),
                                         {"o": o["id"]})).scalars().all()
    assert all(p["clinic_id"] is None and p["doctor_id"] is None for p in payloads)
    await age(owner_conn, o["id"], 169)
    assert (await sweep())["expired"] == 1
    assert (await owner_conn.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": o["id"]})
            ).scalar_one() == "EXPIRED"
    # Nothing was addressed to a clinic: every message went to the order's phone.
    assert await count(owner_conn, "SELECT count(*) FROM outgoing_messages") == \
        len(await messages_to(FAMILY_PHONE))


async def test_order_out_hides_the_alert_timeline_from_family_apps(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, child_body("CHOSEN_IN_APP", f.near))
    out = (await client.get(f"/api/v1/orders/{o['id']}", headers=fam_headers(f.app))).json()
    assert out["family"] == {"relationship": "CHILD", "patient_is_minor": True,
                             "consent_basis": "PARENT_OR_GUARDIAN_OF_MINOR", "consent_text_version": "fam-consent-1"}
    assert out["critical_alert"] is None and out["doctor"] is None and out["clinic_id"] is None
    clinic_order = await place(client, key_headers(f.clinic), body(f.doctor_id))
    assert (await client.get(f"/api/v1/orders/{clinic_order['id']}", headers=key_headers(f.clinic))
            ).json()["family"] is None


async def test_family_app_list_equals_clinic_list(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    params = {"tests": ["CBC", "HBA1C"], "pincode": KORAMANGALA}
    as_app = await lab_list(client, fam_headers(f.app), **params)
    as_clinic = await lab_list(client, key_headers(f.clinic), **params)
    assert [i["lab_id"] for i in as_app["items"]] == [i["lab_id"] for i in as_clinic["items"]]
    assert len(as_app["items"]) == 3
    assert all(not i.get("doctor_shortlisted") for i in as_app["items"])
    for sort in ("price",):
        a = await lab_list(client, fam_headers(f.app), sort=sort, **params)
        c = await lab_list(client, key_headers(f.clinic), sort=sort, **params)
        assert [i["lab_id"] for i in a["items"]] == [i["lab_id"] for i in c["items"]]
