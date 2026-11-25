"""Plan 04A task 4: the lab's work (design §4.1 step 3, §4.3), codes redeemed at the counter, unavailable labs (R-01)."""

import re

from sqlalchemy import text

from tests.orders_helpers import H, body, count, key_headers, messages_to, place, staff_session, world
from tests.test_patient_links import open_order
from tests.test_people import B, make_user, sign_in


async def lab_session(client, lab_id, phone, role="LAB_STAFF"):
    await make_user(lab_id, role=role, phone="+91" + phone, full_name="Lab Desk Test")
    return (await sign_in(client, phone, "+91" + phone))["session_token"]


async def test_lab_accepts_and_moves_the_order_on(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), {**body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near),
                                                    "clinical_note": "Fasting 12 h"})
    staff = await lab_session(client, w.near.member_id, "9000073001")
    listed = (await client.get("/api/v1/lab/orders", headers=B(staff))).json()
    assert [i["id"] for i in listed["items"]] == [o["id"]] and listed["items"][0]["tests"] == ["CBC", "HBA1C", "LIPID"]
    detail = (await client.get(f"/api/v1/lab/orders/{o['id']}", headers=B(staff))).json()
    assert detail["patient"]["full_name"] == "Meena Test" and detail["patient"]["phone_mask"] == "******0001"
    assert detail["clinical_note"] == "Fasting 12 h" and detail["doctor"]["full_name"] == "Dr. Test Rao"
    assert detail["total_price_paise"] == 140_000 and detail["chosen_by"] == "PATIENT"
    for step, status in (("accept", "ACCEPTED"), ("sample-collected", "SAMPLE_COLLECTED"),
                         ("in-testing", "IN_TESTING")):
        r = await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=B(staff))  # LAB_STAFF may do the work
        assert r.status_code == 200 and r.json()["status"] == status, r.text
    r = await client.post(f"/api/v1/lab/orders/{o['id']}/accept", headers=B(staff))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ORDER_STATE_CONFLICT"  # back only with a reason
    # The sender can no longer cancel after the sample was taken.
    r = await client.post(f"/api/v1/orders/{o['id']}/cancel", json={}, headers=key_headers(w.clinic))
    assert r.status_code == 409
    events = (await owner_conn.execute(text("SELECT seq, to_status, door, actor_type, actor_member_id FROM order_events "
                                            "WHERE order_id = :o ORDER BY seq"), {"o": o["id"]})).all()
    assert [(e.seq, e.to_status) for e in events] == [(1, "SENT"), (2, "ACCEPTED"), (3, "SAMPLE_COLLECTED"),
                                                      (4, "IN_TESTING")]
    assert {(e.door, e.actor_type, e.actor_member_id) for e in events[1:]} == {
        ("DASHBOARD", "DASHBOARD_USER", w.near.member_id)}


async def test_decline_returns_the_order_to_the_patient(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300201"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone))
    r = await client.post(f"/api/v1/lab/orders/{o['id']}/decline", json={"reason": "NO_CAPACITY",
                                                                         "note": "Machine down\ntill Monday"},
                          headers=H(w.near))
    assert r.status_code == 200 and r.json()["status"] == "AWAITING_PATIENT_CHOICE", r.text
    events = (await owner_conn.execute(text("SELECT seq, from_status, to_status, reason, lab_member_id "
                                            "FROM order_events WHERE order_id = :o ORDER BY seq"), {"o": o["id"]})).all()
    assert [tuple(e) for e in events] == [
        (1, None, "SENT", None, w.near.member_id),
        (2, "SENT", "DECLINED", "LAB_DECLINED", w.near.member_id),
        (3, "DECLINED", "AWAITING_PATIENT_CHOICE", "LAB_DECLINED", w.near.member_id)]
    row = (await owner_conn.execute(text("SELECT o.attention, o.lab_member_id, s.end_reason, s.decline_reason, "
                                         "s.decline_note FROM orders o JOIN order_sends s ON s.order_id = o.id "
                                         "WHERE o.id = :o"), {"o": o["id"]})).one()
    assert tuple(row) == ("LAB_DECLINED", None, "DECLINED", "NO_CAPACITY", "Machine down\ntill Monday")
    # The lab no longer sees it; the clinic sees why; the patient is told to choose another lab, with a link.
    assert (await client.get(f"/api/v1/lab/orders/{o['id']}", headers=H(w.near))).status_code == 404
    clinic_view = (await client.get(f"/api/v1/orders/{o['id']}", headers=H(w.clinic))).json()
    assert clinic_view["attention"] == "LAB_DECLINED" and clinic_view["sends"][0]["decline_reason"] == "NO_CAPACITY"
    templates = [(t, b) for t, b in await messages_to(phone)]
    assert templates[-1][0] == "ORDER_CHOOSE_AGAIN" and "cannot take your lab order" in templates[-1][1]
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.mid.member_id)}, headers=patient)
    assert r.status_code == 200 and r.json()["status"] == "SENT"
    assert (await owner_conn.execute(text("SELECT attention FROM orders WHERE id = :o"), {"o": o["id"]})).scalar_one() \
        is None


async def test_a_lab_sees_only_its_orders(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    at_near = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near))
    at_mid = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.mid))
    waiting = await place(client, key_headers(w.clinic), body(w.doctor_id))
    ids = {i["id"] for i in (await client.get("/api/v1/lab/orders", headers=H(w.near))).json()["items"]}
    assert ids == {at_near["id"]}
    for other in (at_mid["id"], waiting["id"]):
        assert (await client.get(f"/api/v1/lab/orders/{other}", headers=H(w.near))).status_code == 404
        assert (await client.post(f"/api/v1/lab/orders/{other}/accept", headers=H(w.near))).status_code == 404
    assert (await client.get("/api/v1/lab/orders", headers=H(w.clinic))).status_code == 403
    # A clinic's staff cannot act as a lab, and a lab's staff cannot place orders.
    staff = await staff_session(client, w.clinic.member_id)
    assert (await client.post(f"/api/v1/lab/orders/{at_near['id']}/accept", headers=B(staff))).status_code == 403


async def test_code_shown_at_any_lab_is_redeemed_with_the_patients_otp(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300211"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    patient = await open_order(client, phone)
    code = (await client.post("/api/v1/patient/order/decide-later", headers=patient)).json()["order_code"]
    # The patient walks into the FAR lab and shows the code (typed in lower case, without the dash).
    r = await client.post("/api/v1/lab/order-codes/otp", json={"code": code.replace("-", "").lower()},
                          headers=H(w.far))
    assert r.status_code == 202 and r.json()["phone_mask"] == "******0211", r.text
    challenge = r.json()["challenge_id"]
    otp_text = [b for t, b in await messages_to(phone) if t == "OTP"][-1]
    assert "Far - TEST ONLY is asking to take your lab order" in otp_text
    otp = re.search(r"\b(\d{6})\b", otp_text).group(1)
    # Another lab cannot use this challenge; a wrong OTP fails.
    r = await client.post("/api/v1/lab/order-codes/redeem", json={"code": code, "challenge_id": challenge,
                                                                   "otp": otp}, headers=H(w.near))
    assert r.status_code == 401
    r = await client.post("/api/v1/lab/order-codes/redeem", json={"code": code, "challenge_id": challenge,
                                                                   "otp": otp}, headers=H(w.far))
    assert r.status_code == 200 and r.json()["status"] == "SENT", r.text
    row = (await owner_conn.execute(text(
        "SELECT o.choice_mode, o.chosen_by, o.lab_member_id, o.code_digest, s.evidence, s.evidence_ref::text "
        "FROM orders o JOIN order_sends s ON s.id = o.current_send_id WHERE o.id = :o"), {"o": o["id"]})).one()
    assert (row.choice_mode, row.chosen_by, row.lab_member_id, row.code_digest, row.evidence) == (
        "PATIENT_CODE_AT_LAB", "PATIENT_AT_LAB_WITH_CODE", w.far.member_id, None, "LAB_CODE_OTP")
    assert row.evidence_ref == challenge
    # The code is used up.
    r = await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(w.near))
    assert r.status_code == 404 and r.json()["detail"]["code"] == "ORDER_CODE_NOT_FOUND"


async def test_code_lookups_are_limited_per_lab_and_counted_when_not_found(client, make_member_key, owner_conn,
                                                                           monkeypatch):
    from app.config import get_settings
    w = await world(client, make_member_key, owner_conn)
    monkeypatch.setattr(get_settings(), "ORDER_CODE_LOOKUPS_PER_LAB_PER_HOUR", 3)
    for _ in range(3):
        r = await client.post("/api/v1/lab/order-codes/otp", json={"code": "ABCD-EFGH"}, headers=H(w.far))
        assert r.status_code == 404
    r = await client.post("/api/v1/lab/order-codes/otp", json={"code": "ABCD-EFGH"}, headers=H(w.far))
    assert r.status_code == 429
    assert await count(owner_conn, "SELECT count(*) FROM order_code_attempts WHERE lab_member_id = :l",
                       l=w.far.member_id) == 3
    # Another lab has its own allowance.
    r = await client.post("/api/v1/lab/order-codes/otp", json={"code": "ABCD-EFGH"}, headers=H(w.near))
    assert r.status_code == 404


async def test_suspended_lab_orders_return_to_the_patient_but_accepted_work_continues(client, make_member_key,
                                                                                      owner_conn, operator_key):
    import app.outbox.handlers  # noqa: F401
    from app.outbox.worker import run_once
    from tests.catalogue_helpers import OP
    w = await world(client, make_member_key, owner_conn)
    phone_sent, phone_accepted = "+919812300221", "+919812300222"
    sent = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                           phone=phone_sent))
    accepted = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                               phone=phone_accepted))
    await client.post(f"/api/v1/lab/orders/{accepted['id']}/accept", headers=H(w.near))
    r = await client.post(f"/api/v1/admin/members/{w.near.member_id}/suspend", json={"reason": "COMPLAINT"},
                          headers=OP(operator_key))
    assert r.status_code == 200, r.text
    while await run_once():
        pass
    statuses = dict((await owner_conn.execute(text("SELECT id::text, status FROM orders"))).all())
    assert statuses == {sent["id"]: "AWAITING_PATIENT_CHOICE", accepted["id"]: "ACCEPTED"}
    row = (await owner_conn.execute(text("SELECT o.attention, s.end_reason FROM orders o JOIN order_sends s "
                                         "ON s.order_id = o.id WHERE o.id = :o"), {"o": sent["id"]})).one()
    assert tuple(row) == ("LAB_UNAVAILABLE", "LAB_UNAVAILABLE")
    event = (await owner_conn.execute(text("SELECT reason, door, actor_type FROM order_events WHERE order_id = :o "
                                           "ORDER BY seq DESC LIMIT 1"), {"o": sent["id"]})).one()
    assert tuple(event) == ("LAB_UNAVAILABLE", "SYSTEM", "SYSTEM")
    assert [t for t, _b in await messages_to(phone_sent)][-1] == "ORDER_CHOOSE_AGAIN"
    # R-01: the suspended lab continues the accepted order, and cannot take new ones.
    r = await client.post(f"/api/v1/lab/orders/{accepted['id']}/sample-collected", headers=H(w.near))
    assert r.status_code == 200 and r.json()["status"] == "SAMPLE_COLLECTED"
    third = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.mid))
    await owner_conn.execute(text("UPDATE orders SET lab_member_id = :l WHERE id = :o"),  # simulate a stale send
                             {"l": w.mid.member_id, "o": third["id"]})
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' "
                                  "WHERE id = :l"), {"l": w.mid.member_id})
    r = await client.post(f"/api/v1/lab/orders/{third['id']}/accept", headers=H(w.mid))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBER_SUSPENDED"
    # Running the handler again changes nothing (idempotent).
    from app.db import SessionLocal
    from app.orders.lab import make_unavailable
    async with SessionLocal() as s:
        assert await make_unavailable(s, w.near.member_id) == 0
        await s.rollback()
