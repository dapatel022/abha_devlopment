"""Plan 04A review round 2: every finding gets a test that failed before the fix (RED → GREEN)."""

import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from tests.catalogue_helpers import OP
from tests.orders_helpers import (
    B,
    H,
    approved_app,
    authorise,
    body,
    count,
    key_headers,
    latest_link,
    make_user,
    messages_to,
    place,
    sign_in,
    staff_session,
    world,
)
from tests.test_order_timers import age, sweep
from tests.test_patient_links import open_order
from tests.test_shortlist import add_doctor, doctor_session
from tests.test_webhooks import new_secret, set_webhook

IST = ZoneInfo("Asia/Kolkata")


async def lab_get(client, lab, order_id):
    return await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(lab))


async def status_of(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": order_id})).scalar_one()


async def sent(client, w, phone, **extra):
    return await place(client, key_headers(w.clinic), {
        **body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone), **extra})


async def step(client, lab, order_id, *steps):
    for s in steps:
        r = await client.post(f"/api/v1/lab/orders/{order_id}/{s}", headers=H(lab))
        assert r.status_code == 200, (s, r.text)


# =========================================================================== R2-1 a lab's access ends with the order
async def test_r2_1_a_cancel_before_accepting_ends_the_labs_access(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    o = await sent(client, w, "+919812300601", fasting="YES", pregnancy="YES", lmp_date=str(
        (datetime.now(timezone.utc) - timedelta(days=20)).date()))
    assert (await lab_get(client, w.near, o["id"])).status_code == 200
    await client.post(f"/api/v1/orders/{o['id']}/cancel", json={}, headers=key_headers(w.clinic))
    assert (await lab_get(client, w.near, o["id"])).status_code == 404
    listed = (await client.get("/api/v1/lab/orders", headers=H(w.near))).json()["items"]
    assert o["id"] not in [i["id"] for i in listed]
    row = (await owner_conn.execute(text("SELECT lab_member_id, current_send_id FROM orders WHERE id = :o"),
                                    {"o": o["id"]})).one()
    assert tuple(row) == (None, None)
    ev = (await owner_conn.execute(text("SELECT lab_member_id, send_id IS NOT NULL FROM order_events WHERE "
                                        "order_id = :o ORDER BY seq DESC LIMIT 1"), {"o": o["id"]})).one()
    assert tuple(ev) == (w.near.member_id, True)  # the lab is still told (its webhook), then forgets the order


async def test_r2_1_pregnancy_and_lmp_follow_the_phone_rule(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    lmp = str((datetime.now(timezone.utc) - timedelta(days=20)).date())
    o = await sent(client, w, "+919812300602", fasting="YES", pregnancy="YES", lmp_date=lmp)
    before = (await lab_get(client, w.near, o["id"])).json()
    assert (before["fasting"], before["pregnancy"], before["lmp_date"]) == ("YES", None, None)
    await step(client, w.near, o["id"], "accept")
    after = (await lab_get(client, w.near, o["id"])).json()
    assert (after["pregnancy"], after["lmp_date"], after["patient"]["phone"]) == ("YES", lmp, "+919812300602")
    await client.post(f"/api/v1/orders/{o['id']}/cancel", json={}, headers=key_headers(w.clinic))
    cancelled = (await lab_get(client, w.near, o["id"])).json()            # accepted → it keeps the order
    assert cancelled["status"] == "CANCELLED"
    assert (cancelled["pregnancy"], cancelled["lmp_date"], cancelled["patient"]["phone"]) == (None, None, None)


# =========================================================================== R2-2 poisoned timers
async def test_r2_2_a_status_change_clears_the_failure_count(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    o = await sent(client, w, "+919812300611")
    await owner_conn.execute(text("UPDATE orders SET timer_failures = 5 WHERE id = :o"), {"o": o["id"]})
    await step(client, w.near, o["id"], "accept")
    assert (await owner_conn.execute(text("SELECT timer_failures FROM orders WHERE id = :o"),
                                     {"o": o["id"]})).scalar_one() == 0


async def test_r2_2_poisoned_orders_are_flagged_counted_and_retried_on_a_backoff(client, make_member_key, owner_conn,
                                                                                  monkeypatch):
    from app.config import get_settings
    from app.db import SessionLocal
    from app.orders import service, timers
    monkeypatch.setattr(get_settings(), "TIMER_MAX_FAILURES", 2)
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone="+919812300612"))
    await age(owner_conn, o["id"], 200)
    real = service.message_patient

    async def broken(*a, **k):
        raise RuntimeError("poison")

    monkeypatch.setattr(service, "message_patient", broken)
    await sweep()
    await sweep()
    row = (await owner_conn.execute(text("SELECT timer_failures, attention FROM orders WHERE id = :o"),
                                    {"o": o["id"]})).one()
    assert tuple(row) == (2, "TIMER_FAILED")
    flagged = (await client.get("/api/v1/orders?attention=true", headers=H(w.clinic))).json()["items"]
    assert [i["attention"] for i in flagged] == ["TIMER_FAILED"]
    async with SessionLocal() as s:
        assert [str(x) for x in await timers.poisoned_orders(s)] == [o["id"]]
    monkeypatch.setattr(service, "message_patient", real)
    assert (await sweep())["expired"] == 0                                  # skipped while the backoff runs
    await owner_conn.execute(text("UPDATE orders SET timer_failed_at = now() - interval '61 minutes' WHERE id = :o"),
                             {"o": o["id"]})
    assert (await sweep())["expired"] == 1                                  # retried after the backoff, not never
    assert await status_of(owner_conn, o["id"]) == "EXPIRED"


# =========================================================================== R2-3 untested behaviour (mutants)
async def test_r2_3_the_stall_alert_rearms_after_a_recollection(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    o = await sent(client, w, "+919812300621")
    await step(client, w.near, o["id"], "accept")
    await age(owner_conn, o["id"], 73)
    assert (await sweep())["stalled"] == 1
    await step(client, w.near, o["id"], "sample-collected")
    r = await client.post(f"/api/v1/lab/orders/{o['id']}/recollection-needed", json={"reason": "SAMPLE_CLOTTED"},
                          headers=H(w.near))
    assert r.status_code == 200
    await age(owner_conn, o["id"], 73)
    assert (await sweep())["stalled"] == 1


async def test_r2_3_the_timer_rechecks_its_condition_under_the_lock(client, make_member_key, owner_conn, monkeypatch):
    """Two orders are due; while the first is handled, the second stops being due (another worker reminded it). The
    sweep must re-check under the lock and leave it alone."""
    from app.orders import timers
    from tests.conftest import _owner_engine
    w = await world(client, make_member_key, owner_conn)
    first = await place(client, key_headers(w.clinic), body(w.doctor_id, phone="+919812300622"))
    second = await place(client, key_headers(w.clinic), body(w.doctor_id, phone="+919812300623"))
    await age(owner_conn, first["id"], 26)
    await age(owner_conn, second["id"], 25)
    real = timers._remind
    engine = _owner_engine()

    async def remind_and_race(session, order):
        if str(order.id) == first["id"]:
            async with engine.begin() as c:
                await c.execute(text("UPDATE orders SET reminded_at = now() WHERE id = :o"), {"o": second["id"]})
        await real(session, order)

    monkeypatch.setattr(timers, "_remind", remind_and_race)
    try:
        assert (await sweep())["reminded"] == 1
    finally:
        await engine.dispose()
    assert [t for t, _b in await messages_to("+919812300623")].count("ORDER_REMINDER") == 0


async def test_r2_3_a_locked_order_is_skipped_not_waited_for(client, make_member_key, owner_conn):
    from tests.conftest import _owner_engine
    w = await world(client, make_member_key, owner_conn)
    held = await place(client, key_headers(w.clinic), body(w.doctor_id, phone="+919812300624"))
    free = await place(client, key_headers(w.clinic), body(w.doctor_id, phone="+919812300625"))
    await age(owner_conn, held["id"], 26)
    await age(owner_conn, free["id"], 25)
    engine = _owner_engine()
    try:
        async with engine.connect() as c:
            tx = await c.begin()
            await c.execute(text("SELECT 1 FROM orders WHERE id = :o FOR UPDATE"), {"o": held["id"]})
            result = await asyncio.wait_for(sweep(), timeout=10)
            await tx.rollback()
    finally:
        await engine.dispose()
    assert result["reminded"] == 1
    assert [t for t, _b in await messages_to("+919812300625")].count("ORDER_REMINDER") == 1


async def test_r2_3_two_sweeps_at_once_remind_once(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    ids = []
    for i in range(4):
        o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=f"+91981230063{i}"))
        await age(owner_conn, o["id"], 25)
        ids.append(o["id"])
    a, b = await asyncio.gather(sweep(), sweep())
    assert a["reminded"] + b["reminded"] == 4
    assert await count(owner_conn, "SELECT count(*) FROM order_events WHERE kind = 'REMINDER_SENT'") == 4


async def test_r2_3_code_at_lab_otps_never_use_a_staff_members_sign_in_allowance(client, make_member_key, owner_conn):
    from tests.test_plan04a_security import _code
    phone = "+919000076001"  # a lab staff member who is also the patient
    w, code, _p = await _code(client, make_member_key, owner_conn, phone)
    await make_user(w.near.member_id, role="LAB_STAFF", phone=phone, full_name="Staff Patient Test")
    for lab in (w.near, w.mid, w.far):
        r = await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(lab))
        assert r.status_code == 202, r.text
    signed = await sign_in(client, "9000076001", phone)
    assert signed["session_token"]


async def test_r2_3_reverification_queues_no_unavailable_event(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    await sent(client, w, "+919812300626")
    r = await client.patch("/api/v1/members/me", json={"legal_name": "Near Renamed – TEST ONLY"}, headers=H(w.near))
    assert r.json()["reverification_required"] is True
    assert await count(owner_conn, "SELECT count(*) FROM outbox_events WHERE event_type = 'lab.unavailable'") == 0


# =========================================================================== R2-4 reasons are shown, history kept
async def test_r2_4_release_reason_and_note_are_stored_and_shown(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    o = await sent(client, w, "+919812300641")
    await step(client, w.near, o["id"], "accept")
    r = await client.post(f"/api/v1/lab/orders/{o['id']}/release", json={"reason": "NO_CAPACITY",
                                                                       "note": "Phlebotomist on leave"},
                          headers=H(w.near))
    assert r.status_code == 200
    stored = (await owner_conn.execute(text("SELECT release_reason, release_note, decline_note FROM order_sends "
                                            "WHERE order_id = :o"), {"o": o["id"]})).one()
    assert tuple(stored) == ("NO_CAPACITY", "Phlebotomist on leave", None)
    [send] = (await client.get(f"/api/v1/orders/{o['id']}", headers=H(w.clinic))).json()["sends"]
    assert (send["release_reason"], send["release_note"], send["decline_note"]) == (
        "NO_CAPACITY", "Phlebotomist on leave", None)


async def test_r2_4_every_recollection_keeps_its_own_reason(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    o = await sent(client, w, "+919812300642")
    await step(client, w.near, o["id"], "accept", "sample-collected")
    for reason, note in (("SAMPLE_HAEMOLYSED", "Haemolysed in transit"), ("SAMPLE_CLOTTED", None)):
        r = await client.post(f"/api/v1/lab/orders/{o['id']}/recollection-needed",
                              json={"reason": reason, **({"note": note} if note else {})}, headers=H(w.near))
        assert r.status_code == 200, r.text
        await step(client, w.near, o["id"], "sample-collected")
    rows = (await owner_conn.execute(text("SELECT recollection_reason, note FROM order_events WHERE order_id = :o "
                                          "AND reason = 'RECOLLECTION_NEEDED' ORDER BY seq"), {"o": o["id"]})).all()
    assert [tuple(r) for r in rows] == [("SAMPLE_HAEMOLYSED", "Haemolysed in transit"), ("SAMPLE_CLOTTED", None)]
    detail = (await client.get(f"/api/v1/orders/{o['id']}", headers=H(w.clinic))).json()
    events = [(e["recollection_reason"], e["note"]) for e in detail["events"] if e["reason"] == "RECOLLECTION_NEEDED"]
    assert events == [("SAMPLE_HAEMOLYSED", "Haemolysed in transit"), ("SAMPLE_CLOTTED", None)]
    assert (detail["sends"][0]["recollection_reason"], detail["sends"][0]["recollections"]) == ("SAMPLE_CLOTTED", 2)
    view = (await lab_get(client, w.near, o["id"])).json()
    assert (view["recollection_reason"], view["recollection_note"], view["recollections"]) == ("SAMPLE_CLOTTED", None, 2)


async def test_r2_4_recollections_are_capped(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ORDER_MAX_RECOLLECTIONS", 2)
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300643"
    o = await sent(client, w, phone)
    await step(client, w.near, o["id"], "accept", "sample-collected")
    for want in (200, 200, 409):
        r = await client.post(f"/api/v1/lab/orders/{o['id']}/recollection-needed", json={"reason": "OTHER"},
                              headers=H(w.near))
        assert r.status_code == want, r.text
        if want == 200:
            await step(client, w.near, o["id"], "sample-collected")
    assert r.json()["detail"]["code"] == "RECOLLECTION_LIMIT_REACHED"
    assert [t for t, _b in await messages_to(phone)].count("ORDER_RECOLLECTION") == 2


# =========================================================================== R2-5 the operator finds held changes
async def test_r2_5_operator_lists_members_that_need_review(client, make_member_key, owner_conn, operator_key):
    from tests.test_plan02_round2 import app_key
    w = await world(client, make_member_key, owner_conn)
    held_app, key = await app_key(client, operator_key, "9000077001")
    await client.patch("/api/v1/members/me", json={"webhook_url": "https://ehr.test/new"}, headers={"X-API-Key": key})
    await client.patch("/api/v1/members/me", json={"nabl_number": "MC-4242"}, headers=H(w.mid))
    await client.patch("/api/v1/members/me", json={"legal_name": "Far Renamed – TEST ONLY"}, headers=H(w.far))
    r = await client.get("/api/v1/admin/members?needs_review=true", headers=OP(operator_key))
    assert r.status_code == 200
    ids = {m["id"] for m in r.json()["items"]}
    assert ids == {str(held_app), str(w.mid.member_id), str(w.far.member_id)}
    rest = {m["id"] for m in (await client.get("/api/v1/admin/members?needs_review=false",
                                                headers=OP(operator_key))).json()["items"]}
    assert str(w.near.member_id) in rest and not rest & ids


# =========================================================================== R2-6 what a doctor sees
async def test_r2_6_a_doctor_sees_their_own_orders_unless_the_clinic_opens_all(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    mine_id, doctor = await doctor_session(client, owner_conn, w.clinic.member_id, "9000077101", registration="KA/V/1")
    other = await add_doctor(owner_conn, w.clinic.member_id, registration="KA/V/2")
    staff = await staff_session(client, w.clinic.member_id)
    mine = await place(client, B(staff), body(mine_id, phone="+919812300661"))     # entered by staff, in my name
    theirs = await place(client, B(staff), body(other, phone="+919812300662"))
    seen = {i["id"] for i in (await client.get("/api/v1/orders", headers=B(doctor))).json()["items"]}
    assert seen == {mine["id"]}
    assert (await client.get(f"/api/v1/orders/{theirs['id']}", headers=B(doctor))).status_code == 404
    r = await client.put("/api/v1/members/me/order-visibility", json={"doctors_see_all_clinic_orders": True},
                         headers=B(doctor))
    assert r.status_code == 403                                                      # an admin decides
    r = await client.put("/api/v1/members/me/order-visibility", json={"doctors_see_all_clinic_orders": True},
                         headers=H(w.clinic))
    assert r.status_code == 200 and r.json()["doctors_see_all_clinic_orders"] is True
    seen = {i["id"] for i in (await client.get("/api/v1/orders", headers=B(doctor))).json()["items"]}
    assert seen == {mine["id"], theirs["id"]}
    assert (await client.get(f"/api/v1/orders/{theirs['id']}", headers=B(doctor))).status_code == 200
    assert await count(owner_conn, "SELECT count(*) FROM audit_events WHERE action = 'member.order_visibility_changed'"
                                   " AND member_id = :c", c=w.clinic.member_id) == 1
    r = await client.put("/api/v1/members/me/order-visibility", json={"doctors_see_all_clinic_orders": True},
                         headers=H(w.near))
    assert r.status_code in (403, 409, 422)                                          # a clinic setting only


# =========================================================================== minors
async def test_m2_a_code_always_gets_its_full_days_and_the_sms_says_until_when(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300671"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/decide-later", headers=patient)
    assert r.status_code == 200
    until = (datetime.now(IST) + timedelta(hours=168)).date()
    text_ = [b for t, b in await messages_to(phone) if t == "ORDER_CODE"][-1]
    assert f"{until.day} {until:%b %Y}" in text_
    await owner_conn.execute(text("UPDATE orders SET created_at = now() - interval '553 hours' WHERE id = :o"),
                             {"o": o["id"]})
    r = await client.post("/api/v1/patient/order/decide-later", headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ORDER_TOO_OLD_FOR_CODE"
    assert (await client.get("/api/v1/patient/order", headers=patient)).json()["can_decide_later"] is False


async def test_m2_the_expiry_sms_names_the_orders_real_date(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300672"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    await owner_conn.execute(text("UPDATE orders SET created_at = now() - interval '721 hours', reminded_at = now() "
                                  "WHERE id = :o"), {"o": o["id"]})
    assert (await sweep())["expired"] == 1
    created = (datetime.now(IST) - timedelta(hours=721)).date()
    words = [b for t, b in await messages_to(phone) if t == "ORDER_EXPIRED"][-1]
    assert f"{created.day} {created:%b %Y}" in words


async def test_m2_a_paused_sender_means_contact_your_clinic_not_choose_another_lab(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300673"
    o = await sent(client, w, phone)
    patient = await open_order(client, phone)
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' "
                                  "WHERE id = :c"), {"c": w.clinic.member_id})
    await client.post(f"/api/v1/lab/orders/{o['id']}/decline", json={"reason": "OTHER"}, headers=H(w.near))
    template, words = (await messages_to(phone))[-1]
    assert template == "ORDER_PAUSED" and "contact your clinic" in words.lower() and "/o#" not in words
    r = await client.post("/api/v1/patient/order/decide-later", headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "SENDER_NOT_SENDABLE"


async def test_m2_reminders_use_the_same_pause_check_as_the_page(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300674"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    await owner_conn.execute(text("UPDATE doctors SET is_active = false WHERE id = :d"), {"d": w.doctor_id})
    patient = await open_order(client, phone)
    assert (await client.get("/api/v1/patient/order", headers=patient)).json()["notice"] is not None
    await age(owner_conn, o["id"], 25)
    assert (await sweep())["reminded"] == 0
    assert "ORDER_REMINDER" not in [t for t, _b in await messages_to(phone)]


async def test_m2_the_clinic_can_resend_the_patients_link(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ORDER_LINKS_PER_ORDER_PER_DAY", 2)
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300675"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    old = await latest_link(phone)
    r = await client.post(f"/api/v1/orders/{o['id']}/resend-link", headers=key_headers(w.clinic))
    assert r.status_code == 202, r.text
    new = await latest_link(phone)
    assert new != old
    assert (await client.post("/api/v1/patient-links/peek", json={"token": old})).status_code == 404
    assert (await client.post("/api/v1/patient-links/peek", json={"token": new})).status_code == 200
    assert await count(owner_conn, "SELECT count(*) FROM audit_events WHERE action = 'order.link_resent'") == 1
    r = await client.post(f"/api/v1/orders/{o['id']}/resend-link", headers=key_headers(w.clinic))
    assert r.status_code == 429


AAD = "234567890124"
# Round 3 (ruling R3-G): a bare 5-5 split is a phone unless both halves end in 00 (rounded lab values).
GUARD = {
    AAD: True, f"{AAD[:4]} {AAD[4:8]} {AAD[8:]}": True, f"{AAD[:4]}-{AAD[4:8]}-{AAD[8:]}": True,
    f"{AAD[:4]}  {AAD[4:8]}  {AAD[8:]}": True, f"{AAD[:4]}.{AAD[4:8]}.{AAD[8:]}": True,
    f"{AAD[:4]}/{AAD[4:8]}/{AAD[8:]}": True, f"{AAD[:3]} {AAD[3:6]} {AAD[6:9]} {AAD[9:]}": True, f"UID{AAD}": True,
    f"XXXX XXXX {AAD[8:]}": False, AAD.translate(str.maketrans("0123456789", "０１２３４５６７８９")): True,
    AAD.translate(str.maketrans("0123456789", "०१२३४५६७८९")): True,
    "9876543210": True, "+919876543210": True, "+91 9876543210": True, "91-9876543210": True, "09876543210": True,
    "98765 43210": True, "987 654 3210": True, "98 7654 3210": True, "9876 543 210": True, "98765.43210": True,
    "(+91) 98765-43210": True, "+91-98765-43210": True, "00919876543210": True, "9 8 7 6 5 4 3 2 1 0": True,
    "nine876543210": False, "९८७६५४३२१०": True, "９８７６５４３２１０": True, "98765432l0": False,
    "98765 43210": True, "98765​43210": True, "ph9876543210": True, "call 9876543210.": True,
    "HbA1c 6.5, FBS 126, 9876 units": False, "BP 120/80 pulse 72": False, "on 12-06-2026 at 10:30": False,
    "Report 234567890123": False, "LDL 160 HDL 40 TG 200 TC 240": False, "Platelets 150000 to 450000": False,
    "count 7000000000": False, "TSH 6.12345 67890": False, "2019-2024 2020-2025": False,
    "Plt 85000 90000": False, "Platelets 75000-80000": False, "WBC 6500-11000": False, "TLC 65000 70000 trend": False,
    "Sr Cr 1.2 eGFR 60": False, "Vit D 8 ng/ml, B12 150": False, "CRP 96 ESR 45": False, "INR 2.5 PT 18": False,
    "PSA 6.0": False, "Dose 75000 IU weekly then 60000 IU": False, "Vit D3 60000 IU x 8 weeks": False,
    "Previous Hb 9.8 on 9/10": False, "cell 98765 43210": True, "mob: 98765 43210": True, "Ph. 98765-43210": True,
    "0 98765 43210": True, "Hb 9.8 7.6 8.9 9.1 6.5": False, "Please call 98765 43210 before collection": True,
    "Previous report no. 100200300400": False,
    "lab ref 6000012345": True,  # accepted false positive (ruling R2-G): indistinguishable from a mobile number
    "patient on 9876543210": True, "BP 120 9876543210": True,
}


@pytest.mark.parametrize("value,refused", list(GUARD.items()))
def test_m2_identifier_guard_cases(value, refused):
    from app.errors import ApiError
    from app.orders.service import refuse_identifiers_in_text
    try:
        refuse_identifiers_in_text(value, "note")
        got = False
    except ApiError as exc:
        assert exc.code == "IDENTIFIER_IN_TEXT"
        got = True
    assert got == refused


async def test_m2_a_refused_otp_does_not_use_up_the_codes_slot(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    from tests.test_plan04a_security import _code
    monkeypatch.setattr(get_settings(), "CODE_AT_LAB_OTP_MAX_PER_DESTINATION_15MIN", 1)
    w, code, _patient = await _code(client, make_member_key, owner_conn, "+919812300676")
    assert (await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(w.near))).status_code \
        == 202
    assert (await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(w.mid))).status_code \
        == 429                                                     # the PHONE's allowance refused it: no message
    assert await count(owner_conn, "SELECT count(*) FROM order_code_attempts WHERE otp_sent") == 1


async def test_m2_a_fresh_code_gets_its_own_per_code_allowance(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    from tests.test_plan04a_security import _code
    monkeypatch.setattr(get_settings(), "ORDER_CODE_OTP_SENDS_PER_CODE_PER_HOUR", 1)
    w, code, patient = await _code(client, make_member_key, owner_conn, "+919812300678")
    assert (await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(w.near))).status_code \
        == 202
    assert (await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(w.mid))).status_code \
        == 429                                                     # this code's OTP messages are used up
    fresh = (await client.post("/api/v1/patient/order/decide-later", headers=patient)).json()["order_code"]
    assert (await client.post("/api/v1/lab/order-codes/otp", json={"code": fresh}, headers=H(w.mid))).status_code \
        == 202


async def test_m2_cycling_fresh_codes_never_passes_the_phones_daily_ceiling(client, make_member_key, owner_conn,
                                                                            monkeypatch):
    """Security review (round 2): a fresh code must not reset the per-phone, per-purpose cap."""
    from app.config import get_settings
    from tests.test_plan04a_security import _code
    monkeypatch.setattr(get_settings(), "CODE_AT_LAB_OTP_MAX_PER_DESTINATION_15MIN", 10)
    monkeypatch.setattr(get_settings(), "CODE_AT_LAB_OTP_MAX_PER_DESTINATION_DAY", 2)
    w, code, patient = await _code(client, make_member_key, owner_conn, "+919812300679")
    answers = []
    for _ in range(4):
        answers.append((await client.post("/api/v1/lab/order-codes/otp", json={"code": code},
                                          headers=H(w.near))).status_code)
        code = (await client.post("/api/v1/patient/order/decide-later", headers=patient)).json()["order_code"]
    assert answers == [202, 202, 429, 429]
    assert await count(owner_conn, "SELECT count(*) FROM otp_challenges WHERE purpose = 'ORDER_CODE_AT_LAB'") == 2


async def test_m2_cancel_answers_are_audited_reads(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id))
    await client.post(f"/api/v1/orders/{o['id']}/cancel", json={}, headers=key_headers(w.clinic))
    assert await count(owner_conn, "SELECT count(*) FROM audit_events WHERE action = 'order.viewed'") == 1


@pytest.mark.parametrize("extra,ok", [({"pregnancy": "YES"}, False), ({"pregnancy": "NO"}, False),
                                      ({"pregnancy": "UNKNOWN"}, False), ({"pregnancy": "NOT_APPLICABLE"}, True),
                                      ({"lmp_date": "2026-11-01"}, False), ({}, True)])
async def test_m2_pregnancy_details_are_refused_for_a_male_patient(client, make_member_key, owner_conn, extra, ok):
    w = await world(client, make_member_key, owner_conn)
    payload = {**body(w.doctor_id, sex="MALE"), **extra}
    await place(client, key_headers(w.clinic), payload, expect=201 if ok else 422)


async def test_m2_scheme_text_says_apply_only_newer_seq(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    scheme = (await client.post("/api/v1/members/me/webhook-secret", headers=H(w.near))).json()["scheme"]
    assert "seq" in scheme and "out of order" in scheme


async def test_m2_record_pauses_only_when_it_recorded_and_4xx_gives_up_sooner(client, make_member_key, owner_conn):
    from app.webhooks import dispatcher
    w = await world(client, make_member_key, owner_conn)
    await new_secret(client, w.clinic)
    await set_webhook(owner_conn, w.clinic.member_id, "https://hooks.example.org/h")
    for _ in range(2):
        await place(client, key_headers(w.clinic), body(w.doctor_id))
    rows = (await owner_conn.execute(text("SELECT id FROM webhook_deliveries WHERE member_id = :m ORDER BY created_at"),
                                     {"m": w.clinic.member_id})).scalars().all()
    first, second = rows[0], rows[1]
    await owner_conn.execute(text("UPDATE webhook_deliveries SET attempts = 3, available_at = now() WHERE id = :d"),
                             {"d": first})
    await dispatcher._record(first, 99, w.clinic.member_id, ok=False, status_code=500, error=None)   # stale lease
    pushed = (await owner_conn.execute(text("SELECT available_at > now() FROM webhook_deliveries WHERE id = :d"),
                                       {"d": second})).scalar_one()
    assert pushed is False
    await dispatcher._record(first, 3, w.clinic.member_id, ok=False, status_code=429, error=None)
    assert (await owner_conn.execute(text("SELECT status FROM webhook_deliveries WHERE id = :d"),
                                     {"d": first})).scalar_one() == "PENDING"
    await owner_conn.execute(text("UPDATE webhook_deliveries SET attempts = 3 WHERE id = :d"), {"d": second})
    await dispatcher._record(second, 3, w.clinic.member_id, ok=False, status_code=400, error=None)
    assert (await owner_conn.execute(text("SELECT status FROM webhook_deliveries WHERE id = :d"),
                                     {"d": second})).scalar_one() == "FAILED"


async def test_m2_transition_uses_the_table_of_the_orders_kind(client, make_member_key, owner_conn, monkeypatch):
    from app.orders import states
    w = await world(client, make_member_key, owner_conn)
    o = await sent(client, w, "+919812300677")
    narrowed = {**states.TRANSITIONS, states.OrderStatus.SENT: frozenset({states.OrderStatus.CANCELLED})}
    monkeypatch.setitem(states.TRANSITIONS_BY_KIND, "LAB", narrowed)
    r = await client.post(f"/api/v1/lab/orders/{o['id']}/accept", headers=H(w.near))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ORDER_STATE_CONFLICT"


async def test_m2_an_orders_patient_belongs_to_its_sender_and_clinic(client, make_member_key, owner_conn):
    """Constraint fk_orders_patient_owner, and migration 0034's repair of old rows (an app's one record shared by two
    clinics' orders gets one record per clinic; ABHA snapshots copied from the record)."""
    import importlib.util
    from pathlib import Path
    w = await world(client, make_member_key, owner_conn)
    clinic_b = await make_member_key("CLINIC", "Clinic B – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED', channel_confirmed_at = now() "
                                  "WHERE id = :i"), {"i": clinic_b.member_id})
    doctor_b = await add_doctor(owner_conn, clinic_b.member_id, registration="KA/M2/B")
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    for c in (w.clinic, clinic_b):
        await authorise(owner_conn, c.member_id, ehr.member_id)
    from app.security import verhoeff
    abha = "9123456789012" + verhoeff.check_digit("9123456789012")
    a = await place(client, key_headers(ehr), {**body(w.doctor_id, ref="MRN-9", abha_number=abha),
                                               "clinic_id": str(w.clinic.member_id)})
    b = await place(client, key_headers(ehr), {**body(doctor_b, ref="MRN-9"), "clinic_id": str(clinic_b.member_id)})
    patient_a = (await owner_conn.execute(text("SELECT patient_id FROM orders WHERE id = :o"),
                                          {"o": a["id"]})).scalar_one()
    with pytest.raises(Exception, match="fk_orders_patient_owner"):
        await owner_conn.execute(text("UPDATE orders SET patient_id = :p WHERE id = :o"),
                                 {"p": patient_a, "o": b["id"]})
    spec = importlib.util.spec_from_file_location(
        "m0034", Path(__file__).resolve().parents[1] / "alembic/versions/0034_plan04a_round2.py")
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    await owner_conn.execute(text("ALTER TABLE orders DROP CONSTRAINT fk_orders_patient_owner"))
    try:
        # the shape old data could have: B's order on A's record, and A's order without its ABHA snapshot
        patient_b = (await owner_conn.execute(text("SELECT patient_id FROM orders WHERE id = :o"),
                                              {"o": b["id"]})).scalar_one()
        await owner_conn.execute(text("UPDATE orders SET patient_id = :p WHERE id = :o"),
                                 {"p": patient_a, "o": b["id"]})
        await owner_conn.execute(text("DELETE FROM patients WHERE id = :p"), {"p": patient_b})  # B gets a COPY
        await owner_conn.execute(text("UPDATE orders SET abha_digest = NULL, abha_encrypted = NULL, abha_mask = NULL, "
                                      "abha_checksum_valid = NULL WHERE id = :o"), {"o": a["id"]})
        for sql in mig.REPAIR:
            await owner_conn.execute(text(sql))
    finally:
        # Plan 05 (migration 0043): the constraint now keys on the patient SCOPE (clinic, or a family app's account).
        await owner_conn.execute(text(
            "ALTER TABLE orders ADD CONSTRAINT fk_orders_patient_owner FOREIGN KEY (patient_id, sender_member_id, "
            "patient_scope) REFERENCES patients (id, owner_member_id, patient_scope) ON DELETE RESTRICT"))
    rows = (await owner_conn.execute(text(
        "SELECT o.id, p.clinic_member_id, p.sender_ref, o.abha_mask IS NOT NULL FROM orders o "
        "JOIN patients p ON p.id = o.patient_id WHERE o.id IN (:a, :b) ORDER BY o.created_at"),
        {"a": a["id"], "b": b["id"]})).all()
    assert [(str(r[0]), r[1], r[2], r[3]) for r in rows] == [
        (a["id"], w.clinic.member_id, "MRN-9", True), (b["id"], clinic_b.member_id, "MRN-9", False)]
    assert await count(owner_conn, "SELECT count(*) FROM patients WHERE sender_ref = 'MRN-9'") == 2
