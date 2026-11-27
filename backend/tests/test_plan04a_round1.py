"""Plan 04A review round 1: every finding gets a test that failed before the fix (RED → GREEN)."""

import asyncio
import re
import time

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
    world,
)
from tests.test_order_timers import age, sweep
from tests.test_patient_links import open_order
from tests.test_shortlist import add_doctor
from tests.test_verification_eligibility import decide
from tests.test_webhooks import Receiver, new_secret, set_webhook


def abha(payload13: str) -> str:
    from app.security import verhoeff
    return payload13 + verhoeff.check_digit(payload13)


async def lab_view(client, lab, order_id):
    r = await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(lab))
    assert r.status_code == 200, r.text
    return r.json()


async def second_clinic(make_member_key, owner_conn):
    other = await make_member_key("CLINIC", "Clinic B – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED', channel_confirmed_at = now() "
                                  "WHERE id = :i"), {"i": other.member_id})
    return other, await add_doctor(owner_conn, other.member_id, registration="KA/B/1")


# =========================================================================== C1 patient snapshot
async def test_c1_ehr_patients_are_per_clinic_and_an_order_keeps_its_snapshot(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    clinic_b, doctor_b = await second_clinic(make_member_key, owner_conn)
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    await authorise(owner_conn, w.clinic.member_id, ehr.member_id)
    await authorise(owner_conn, clinic_b.member_id, ehr.member_id)
    o1 = await place(client, key_headers(ehr), {**body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, ref="MRN-77",
                                                       full_name="Asha Test"), "clinic_id": str(w.clinic.member_id)})
    await client.post(f"/api/v1/lab/orders/{o1['id']}/accept", headers=H(w.near))
    await place(client, key_headers(ehr), {**body(doctor_b, ref="MRN-77", full_name="Ravi Test", sex="MALE",
                                                  phone="+919812300502"), "clinic_id": str(clinic_b.member_id)})
    assert await count(owner_conn, "SELECT count(*) FROM patients WHERE sender_ref = 'MRN-77'") == 2
    assert (await lab_view(client, w.near, o1["id"]))["patient"]["full_name"] == "Asha Test"


async def test_c1_a_reused_reference_never_rewrites_an_earlier_order(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    o1 = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, ref="R-1",
                                                         full_name="Asha Test", age_years=40))
    await client.post(f"/api/v1/lab/orders/{o1['id']}/accept", headers=H(w.near))
    o2 = await place(client, key_headers(w.clinic), body(w.doctor_id, ref="R-1", full_name="Ravi Test", age_years=12,
                                                         sex="MALE", phone="+919812300503"))
    seen = (await lab_view(client, w.near, o1["id"]))["patient"]
    assert (seen["full_name"], seen["age_years"], seen["sex"]) == ("Asha Test", 40, "FEMALE")
    first = (await client.get(f"/api/v1/orders/{o1['id']}", headers=H(w.clinic))).json()["patient"]
    second = (await client.get(f"/api/v1/orders/{o2['id']}", headers=H(w.clinic))).json()["patient"]
    assert first["full_name"] == "Asha Test" and second["full_name"] == "Ravi Test"
    assert (await client.get("/api/v1/orders", headers=H(w.clinic))).json()["items"][-1]["patient_name"] == "Asha Test"


async def test_c1_a_different_abha_on_the_same_record_is_refused(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    first, other = abha("9123456789012"), abha("9123456789099")
    await place(client, key_headers(w.clinic), body(w.doctor_id, ref="R-2", abha_number=first))
    r = await place(client, key_headers(w.clinic), body(w.doctor_id, ref="R-2", abha_number=other), expect=409)
    assert r["detail"]["code"] == "ABHA_MISMATCH"
    o3 = await place(client, key_headers(w.clinic), body(w.doctor_id, ref="R-2"))
    detail = (await client.get(f"/api/v1/orders/{o3['id']}", headers=H(w.clinic))).json()
    assert detail["patient"]["abha_mask"] is None  # an order shows only what was sent with it


# =========================================================================== C2 webhook trickle
class Trickle:
    def __init__(self):
        self.connections = self.open = self.max_open = 0

    async def _handle(self, reader, writer):
        self.connections += 1
        self.open += 1
        self.max_open = max(self.max_open, self.open)
        try:
            await reader.readuntil(b"\r\n\r\n")
            for ch in b"HTTP/1.1 200 OK\r\nX-Slow: " + b"a" * 1000:
                writer.write(bytes([ch]))
                await writer.drain()
                await asyncio.sleep(0.3)
        except Exception:
            pass
        finally:
            self.open -= 1
            writer.close()

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}/hook"
        return self

    async def __aexit__(self, *exc):
        self.server.close()


async def test_c2_a_trickling_receiver_holds_one_slot_and_cannot_stop_others(client, make_member_key, owner_conn,
                                                                            monkeypatch):
    from app.config import get_settings
    from app.webhooks import dispatcher
    monkeypatch.setattr(get_settings(), "WEBHOOK_TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(get_settings(), "WEBHOOK_CONCURRENCY", 3)
    monkeypatch.setattr(get_settings(), "WEBHOOK_STOP_GRACE_SECONDS", 1)
    monkeypatch.setattr(dispatcher, "LEASE_SECONDS", 2)
    w = await world(client, make_member_key, owner_conn)
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    await authorise(owner_conn, w.clinic.member_id, ehr.member_id)
    async with Trickle() as slow, Receiver() as fast:
        await set_webhook(owner_conn, w.clinic.member_id, slow.url)
        await set_webhook(owner_conn, ehr.member_id, fast.url)
        await new_secret(client, w.clinic)
        await new_secret(client, ehr)
        for _ in range(5):
            await place(client, key_headers(w.clinic), body(w.doctor_id))
        stop = asyncio.Event()
        task = asyncio.create_task(dispatcher.run(stop, idle=0.05))
        await asyncio.sleep(4)
        for _ in range(3):
            await place(client, key_headers(ehr), {**body(w.doctor_id), "clinic_id": str(w.clinic.member_id)})
        await asyncio.sleep(2)
        assert len(fast.requests) == 3
        assert slow.max_open == 1
        stop.set()
        started = time.perf_counter()
        await asyncio.wait_for(task, 4)
        assert time.perf_counter() - started < 3
    rows = (await owner_conn.execute(text("SELECT last_error FROM webhook_deliveries WHERE member_id = :c "
                                          "AND last_error IS NOT NULL"), {"c": w.clinic.member_id})).scalars().all()
    assert rows and set(rows) <= {"TIMEOUT"}


async def test_c2_one_deadline_covers_dns_connect_and_the_whole_response(monkeypatch):
    from app.config import get_settings
    from app.webhooks import dispatcher
    monkeypatch.setattr(get_settings(), "WEBHOOK_TIMEOUT_SECONDS", 1)

    async def drip(reader, writer):
        await reader.read(65536)
        for ch in b"HTTP/1.1 200 OK\r\nX-Drip: " + b"a" * 12:
            writer.write(bytes([ch]))
            await writer.drain()
            await asyncio.sleep(0.5)
        writer.close()

    server = await asyncio.start_server(drip, "127.0.0.1", 0)
    started = time.perf_counter()
    with pytest.raises(TimeoutError):
        await dispatcher._post(f"http://localhost:{server.sockets[0].getsockname()[1]}/h", b"{}", {})
    assert time.perf_counter() - started < 2
    server.close()

    async def slow_dns(host, port):
        await asyncio.sleep(5)
    monkeypatch.setattr(dispatcher, "_getaddrinfo", slow_dns)
    started = time.perf_counter()
    with pytest.raises(TimeoutError):
        await dispatcher._post("https://hooks.example.org/x", b"{}", {})
    assert time.perf_counter() - started < 2


# =========================================================================== I1 re-verification vs held changes
async def test_i1_reverification_blocks_new_sends_but_never_moves_sent_orders(client, make_member_key, owner_conn):
    import app.outbox.handlers  # noqa: F401
    from app.outbox.worker import run_once
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300511"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone))
    r = await client.patch("/api/v1/members/me", json={"legal_name": "Near Renamed – TEST ONLY"}, headers=H(w.near))
    assert r.json()["reverification_required"] is True
    while await run_once():
        pass
    status = (await owner_conn.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": o["id"]})).scalar_one()
    assert status == "SENT"
    assert [t for t, _b in await messages_to(phone)] == ["ORDER_SENT"]           # nobody told "cannot take"
    r = await client.post(f"/api/v1/lab/orders/{o['id']}/accept", headers=H(w.near))
    assert r.status_code == 200                                                   # existing work continues
    r = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near), expect=409)
    assert r["detail"]["code"] == "LAB_CANNOT_RECEIVE"                            # new sends wait


async def test_i1_hfr_nabl_line2_and_webhook_are_held_without_blocking_business(client, make_member_key, owner_conn,
                                                                               operator_key):
    w = await world(client, make_member_key, owner_conn)
    address = {"line1": "1 Test Road", "line2": "Second floor", "city": "Bengaluru", "state": "KA",
               "pincode": "560034"}
    r = await client.patch("/api/v1/members/me", json={"hfr_id": "IN2710000009", "nabl_number": "MC-7777",
                                                       "address": address,
                                                       "webhook_url": "https://lis.example.org/h"}, headers=H(w.near))
    assert r.status_code == 200, r.text
    me = r.json()
    assert me["reverification_required"] is False
    assert (me["hfr_id"], me["nabl_number"], me["address"]["line2"], me["webhook_url"]) == (None, None, None, None)
    assert me["pending_changes"] == {"hfr_id": "IN2710000009", "nabl_number": "MC-7777",
                                     "address_line2": "Second floor"}
    assert me["pending_webhook_url"] == "https://lis.example.org/h"
    eligibility = (await client.get("/api/v1/members/me/eligibility", headers=H(w.near))).json()
    assert eligibility["can_receive_orders"] is True
    evidence = (await client.post(f"/api/v1/admin/members/{w.near.member_id}/evidence", json={
        "kind": "OTHER", "document_name": "x.pdf", "content_type": "application/pdf", "size_bytes": 10},
        headers=OP(operator_key))).json()
    assert (await decide(client, operator_key, w.near.member_id, evidence_ids=[evidence["id"]])).status_code == 200
    me = (await client.get("/api/v1/members/me", headers=H(w.near))).json()
    assert (me["hfr_id"], me["nabl_number"], me["address"]["line2"], me["webhook_url"]) == (
        "IN2710000009", "MC-7777", "Second floor", "https://lis.example.org/h")
    assert me["pending_changes"] is None and me["pending_webhook_url"] is None


# =========================================================================== I2 a live code keeps its days
async def test_i2_a_decide_later_code_lasts_its_promised_days_without_reminders(client, make_member_key, owner_conn):
    from tests.test_plan04a_security import _code
    _w, _code_text, _p = await _code(client, make_member_key, owner_conn, "+919812300521")
    await owner_conn.execute(text("UPDATE orders SET status_changed_at = now() - interval '200 hours'"))
    result = await sweep()
    assert (result["expired"], result["reminded"]) == (0, 0)
    await owner_conn.execute(text("UPDATE orders SET code_issued_at = now() - interval '169 hours'"))
    assert (await sweep())["expired"] == 1


# =========================================================================== I3 the lab's ways out
async def test_i3_lab_releases_an_accepted_order_back_to_the_patient(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300531"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone))
    await client.post(f"/api/v1/lab/orders/{o['id']}/accept", headers=H(w.near))
    r = await client.post(f"/api/v1/lab/orders/{o['id']}/release", json={}, headers=H(w.near))
    assert r.status_code == 422                                                    # a reason is required
    r = await client.post(f"/api/v1/lab/orders/{o['id']}/release", json={"reason": "CANNOT_COLLECT_SAMPLE"},
                          headers=H(w.near))
    assert r.status_code == 200 and r.json()["status"] == "AWAITING_PATIENT_CHOICE", r.text
    ev = (await owner_conn.execute(text("SELECT from_status, to_status, reason FROM order_events WHERE order_id = :o "
                                        "ORDER BY seq DESC LIMIT 1"), {"o": o["id"]})).one()
    assert tuple(ev) == ("ACCEPTED", "AWAITING_PATIENT_CHOICE", "LAB_RELEASED")
    template, words = (await messages_to(phone))[-1]
    assert template == "ORDER_CHOOSE_AGAIN" and "can no longer do your tests" in words
    assert (await owner_conn.execute(text("SELECT attention FROM orders WHERE id = :o"), {"o": o["id"]}))\
        .scalar_one() == "LAB_RELEASED"


async def test_i3_release_is_refused_after_the_sample_and_recollection_goes_back_to_accepted(client, make_member_key,
                                                                                            owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300532"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone))
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
    r = await client.post(f"/api/v1/lab/orders/{o['id']}/release", json={"reason": "OTHER"}, headers=H(w.near))
    assert r.status_code == 409
    await client.post(f"/api/v1/lab/orders/{o['id']}/in-testing", headers=H(w.near))
    r = await client.post(f"/api/v1/lab/orders/{o['id']}/recollection-needed", json={"reason": "SAMPLE_HAEMOLYSED"},
                          headers=H(w.near))
    assert r.status_code == 200 and r.json()["status"] == "ACCEPTED", r.text
    template, words = (await messages_to(phone))[-1]
    assert template == "ORDER_RECOLLECTION" and "sample" in words
    row = (await owner_conn.execute(text("SELECT attention FROM orders WHERE id = :o"), {"o": o["id"]})).scalar_one()
    assert row == "RECOLLECTION_NEEDED"


async def test_i3_accepted_without_progress_alerts_once_and_never_cancels(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300533"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone))
    await client.post(f"/api/v1/lab/orders/{o['id']}/accept", headers=H(w.near))
    await age(owner_conn, o["id"], 71)
    assert (await sweep())["stalled"] == 0
    await age(owner_conn, o["id"], 73)
    assert (await sweep())["stalled"] == 1
    assert (await sweep())["stalled"] == 0
    row = (await owner_conn.execute(text("SELECT status, attention FROM orders WHERE id = :o"), {"o": o["id"]})).one()
    assert tuple(row) == ("ACCEPTED", "ACCEPTED_NO_PROGRESS")
    assert (await messages_to(phone))[-1][0] == "ORDER_STALLED"


def test_i3_new_moves_are_in_the_single_table():
    from app.orders.states import TRANSITIONS
    from app.orders.states import OrderStatus as S
    assert S.AWAITING_PATIENT_CHOICE in TRANSITIONS[S.ACCEPTED]
    assert S.ACCEPTED in TRANSITIONS[S.SAMPLE_COLLECTED] and S.ACCEPTED in TRANSITIONS[S.IN_TESTING]


# =========================================================================== I4 order kind
async def test_i4_every_order_says_its_kind(client, make_member_key, owner_conn):
    from app.orders.states import TRANSITIONS_BY_KIND
    assert set(TRANSITIONS_BY_KIND) == {"LAB"}
    w = await world(client, make_member_key, owner_conn)
    await new_secret(client, w.clinic)
    async with Receiver() as hook:
        await set_webhook(owner_conn, w.clinic.member_id, hook.url)
        o = await place(client, key_headers(w.clinic), body(w.doctor_id))
        from tests.test_webhooks import drain
        await drain(0.6)
        import json
        assert json.loads(hook.requests[0][1])["order_kind"] == "LAB"
    assert o["order_kind"] == "LAB"
    assert (await client.get(f"/api/v1/orders/{o['id']}", headers=H(w.clinic))).json()["order_kind"] == "LAB"
    r = await place(client, key_headers(w.clinic), {**body(w.doctor_id), "order_kind": "PHARMACY"}, expect=422)
    assert r["detail"]["code"] == "VALIDATION_ERROR"


# =========================================================================== I5 OTP allowances by purpose
async def test_i5_labs_cannot_use_up_the_patients_own_link_codes(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    from tests.test_plan04a_security import _code
    monkeypatch.setattr(get_settings(), "CODE_AT_LAB_OTP_MAX_PER_DESTINATION_15MIN", 2)
    phone = "+919812300541"
    w, code, _p = await _code(client, make_member_key, owner_conn, phone)
    for lab, want in ((w.near, 202), (w.mid, 202), (w.far, 429)):
        r = await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(lab))
        assert r.status_code == want, r.text
    await open_order(client, phone)  # the patient's own link still gets its code


async def test_i5_no_link_code_for_a_closed_order(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300542"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    token = await latest_link(phone)
    await client.post(f"/api/v1/orders/{o['id']}/cancel", json={}, headers=key_headers(w.clinic))
    r = await client.post("/api/v1/patient-links/otp", json={"token": token})
    # Review round 3 (J-1): a still-valid link of a CANCELLED order says so (410), and still sends no code.
    assert r.status_code == 410 and r.json()["detail"]["code"] == "ORDER_CANCELLED", r.text
    assert "OTP" not in [t for t, _b in await messages_to(phone)]


async def test_i5_the_per_code_otp_cap_holds_under_concurrency(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    from tests.test_plan04a_security import _code
    monkeypatch.setattr(get_settings(), "ORDER_CODE_OTP_SENDS_PER_CODE_PER_HOUR", 1)
    w, code, _p = await _code(client, make_member_key, owner_conn, "+919812300543")
    rs = await asyncio.gather(*[client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(lab))
                                for lab in (w.near, w.mid, w.far)])
    assert sorted(r.status_code for r in rs) == [202, 429, 429]


# =========================================================================== I6 suspended while waiting
async def test_i6_a_lab_suspended_while_its_accept_waits_is_refused(client, make_member_key, owner_conn):
    from tests.conftest import _owner_engine
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near))
    engine = _owner_engine()
    async with engine.connect() as c:
        tx = await c.begin()
        await c.execute(text("SELECT 1 FROM members WHERE id = :m FOR UPDATE"), {"m": w.near.member_id})
        task = asyncio.create_task(client.post(f"/api/v1/lab/orders/{o['id']}/accept", headers=H(w.near)))
        await asyncio.sleep(1.0)
        assert not task.done()
        await c.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' "
                             "WHERE id = :m"), {"m": w.near.member_id})
        await tx.commit()
    await engine.dispose()
    r = await task
    assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBER_SUSPENDED"
    assert (await owner_conn.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": o["id"]})).scalar_one() \
        == "SENT"


# =========================================================================== I7 one poisoned order
async def test_i7_one_failing_order_does_not_stop_the_sweep(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    from app.orders import service
    monkeypatch.setattr(get_settings(), "TIMER_MAX_FAILURES", 2)
    w = await world(client, make_member_key, owner_conn)
    ids = [(await place(client, key_headers(w.clinic), body(w.doctor_id, phone=f"+91981230055{i}")))["id"]
           for i in range(4)]
    await owner_conn.execute(text("UPDATE orders SET status_changed_at = now() - interval '200 hours'"))
    poisoned = ids[0]
    real = service.message_patient

    async def flaky(db, order, template, **kw):
        if str(order.id) == poisoned:
            raise RuntimeError("poison")
        return await real(db, order, template, **kw)

    monkeypatch.setattr(service, "message_patient", flaky)
    assert (await sweep())["expired"] == 3
    assert (await sweep())["expired"] == 0                                   # second failure
    failures = (await owner_conn.execute(text("SELECT timer_failures FROM orders WHERE id = :o"),
                                         {"o": poisoned})).scalar_one()
    assert failures == 2
    monkeypatch.setattr(service, "message_patient", real)
    assert (await sweep())["expired"] == 0                                   # skipped after K failures
    assert (await owner_conn.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": poisoned})).scalar_one() \
        == "AWAITING_PATIENT_CHOICE"


# =========================================================================== I8 stronger tests
async def test_i8_cancel_is_refused_at_sample_collected(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300561"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone))
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
    r = await client.post(f"/api/v1/orders/{o['id']}/cancel", json={}, headers=key_headers(w.clinic))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ORDER_STATE_CONFLICT"


async def test_i8_a_new_wait_after_a_decline_gets_its_own_reminder(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300562"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    await age(owner_conn, o["id"], 25)
    assert (await sweep())["reminded"] == 1
    patient = await open_order(client, phone)
    await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.near.member_id)}, headers=patient)
    await client.post(f"/api/v1/lab/orders/{o['id']}/decline", json={"reason": "OTHER"}, headers=H(w.near))
    await age(owner_conn, o["id"], 25)
    assert (await sweep())["reminded"] == 1
    assert [t for t, _b in await messages_to(phone)].count("ORDER_REMINDER") == 2


async def test_i8_expiry_while_awaiting_confirmation(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "DOCTOR_PRESELECTED", w.mid,
                                                        phone="+919812300563"))
    await age(owner_conn, o["id"], 169)
    assert (await sweep())["expired"] == 1
    assert (await owner_conn.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": o["id"]})).scalar_one() \
        == "EXPIRED"


async def test_i8_accepting_orders_off_leaves_sent_orders_in_place(client, make_member_key, owner_conn):
    import app.outbox.handlers  # noqa: F401
    from app.outbox.worker import run_once
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near))
    await client.put("/api/v1/members/me/accepting-orders", json={"accepting": False}, headers=H(w.near))
    while await run_once():
        pass
    assert (await owner_conn.execute(text("SELECT status, lab_member_id FROM orders WHERE id = :o"),
                                     {"o": o["id"]})).one() == ("SENT", w.near.member_id)
    assert (await client.post(f"/api/v1/lab/orders/{o['id']}/accept", headers=H(w.near))).status_code == 200


async def test_i8_two_labs_redeem_the_same_code_at_once(client, make_member_key, owner_conn):
    from tests.test_plan04a_security import _code
    phone = "+919812300564"
    w, code, _p = await _code(client, make_member_key, owner_conn, phone)
    creds = []
    for lab in (w.near, w.far):
        r = await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(lab))
        otp = re.search(r"\b(\d{6})\b", [b for t, b in await messages_to(phone) if t == "OTP"][-1]).group(1)
        creds.append((lab, r.json()["challenge_id"], otp))
    rs = await asyncio.gather(*[client.post("/api/v1/lab/order-codes/redeem", json={
        "code": code, "challenge_id": ch, "otp": otp}, headers=H(lab)) for lab, ch, otp in creds])
    assert sorted(r.status_code for r in rs) == [200, 401]
    assert await count(owner_conn, "SELECT count(*) FROM order_sends") == 1


async def test_i8_two_redemptions_never_deadlock_on_the_otp_foreign_key(client, make_member_key, owner_conn,
                                                                       monkeypatch):
    """Found by the race above (intermittent 500, DeadlockDetectedError): consuming an OTP updates its challenge row a
    second time in the transaction, so Postgres re-checks the challenge's order_id foreign key (FOR KEY SHARE on the
    order). Two labs holding that share and then both asking FOR UPDATE deadlock. A pause after consuming makes the
    window certain: the order must be locked FIRST."""
    from app.people import service as people
    from tests.test_plan04a_security import _code
    real = people._use_code

    async def slow(*args, **kwargs):
        row = await real(*args, **kwargs)
        await asyncio.sleep(0.6)
        return row

    monkeypatch.setattr(people, "_use_code", slow)
    phone = "+919812300565"
    w, code, _p = await _code(client, make_member_key, owner_conn, phone)
    creds = []
    for lab in (w.near, w.far):
        r = await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(lab))
        otp = re.search(r"\b(\d{6})\b", [b for t, b in await messages_to(phone) if t == "OTP"][-1]).group(1)
        creds.append((lab, r.json()["challenge_id"], otp))
    rs = await asyncio.gather(*[client.post("/api/v1/lab/order-codes/redeem", json={
        "code": code, "challenge_id": ch, "otp": otp}, headers=H(lab)) for lab, ch, otp in creds])
    assert sorted(r.status_code for r in rs) == [200, 401], [r.text for r in rs]


async def test_i8_racing_accept_cancel_choose_decline_keep_sequences_whole(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    for i in range(4):
        phone = f"+91981230057{i}"
        o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
        patient = await open_order(client, phone)
        await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.near.member_id)}, headers=patient)
        oid = o["id"]
        calls = [lambda oid=oid: client.post(f"/api/v1/lab/orders/{oid}/accept", headers=H(w.near)),
                 lambda oid=oid: client.post(f"/api/v1/orders/{oid}/cancel", json={}, headers=key_headers(w.clinic)),
                 lambda p=patient: client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.mid.member_id)},
                                               headers=p),
                 lambda oid=oid: client.post(f"/api/v1/lab/orders/{oid}/decline", json={"reason": "OTHER"},
                                             headers=H(w.near))]
        calls = calls[i:] + calls[:i]
        rs = await asyncio.gather(*[c() for c in calls])
        assert all(r.status_code < 500 for r in rs), [r.text for r in rs]
        seqs = (await owner_conn.execute(text("SELECT seq FROM order_events WHERE order_id = :o ORDER BY seq"),
                                         {"o": o["id"]})).scalars().all()
        assert seqs == list(range(1, len(seqs) + 1))


async def test_i8_one_idempotency_key_sent_five_times_at_once_makes_one_order(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    headers = {**key_headers(w.clinic), "Idempotency-Key": "race-idem-0001"}
    payload = body(w.doctor_id, phone="+919812300581")
    rs = await asyncio.gather(*[client.post("/api/v1/orders", json=payload, headers=headers) for _ in range(5)])
    assert {r.status_code for r in rs} == {201} and len({r.json()["id"] for r in rs}) == 1
    assert await count(owner_conn, "SELECT count(*) FROM orders") == 1


async def test_i8_eight_decide_later_at_once_keep_one_live_code_and_whole_sequence(client, make_member_key,
                                                                                  owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300582"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    patient = await open_order(client, phone)
    await asyncio.gather(*[client.post("/api/v1/patient/order/decide-later", headers=patient) for _ in range(8)])
    seqs = (await owner_conn.execute(text("SELECT seq FROM order_events WHERE order_id = :o ORDER BY seq"),
                                     {"o": o["id"]})).scalars().all()
    assert seqs == list(range(1, len(seqs) + 1))


# =========================================================================== minors
async def test_m_patient_session_ends_when_its_link_is_replaced_or_the_order_closes(client, make_member_key,
                                                                                   owner_conn):
    from app.db import SessionLocal
    from app.messaging.models import MessageTemplate
    from app.orders.models import Order
    from app.orders.service import message_patient
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300591"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    patient = await open_order(client, phone)
    async with SessionLocal() as s:
        await message_patient(s, await s.get(Order, o["id"]), MessageTemplate.ORDER_REMINDER)
        await s.commit()
    assert (await client.get("/api/v1/patient/order", headers=patient)).status_code == 401
    patient = await open_order(client, phone)
    await client.post(f"/api/v1/orders/{o['id']}/cancel", json={}, headers=key_headers(w.clinic))
    assert (await client.get("/api/v1/patient/order", headers=patient)).status_code == 401


async def test_m_code_digests_are_keyed(client, make_member_key, owner_conn):
    import hashlib

    from app.orders.patients import normalise_code
    from app.security import crypto
    from tests.test_plan04a_security import _code
    w, code, _p = await _code(client, make_member_key, owner_conn, "+919812300592")
    stored = (await owner_conn.execute(text("SELECT code_digest FROM orders"))).scalar_one()
    normal = normalise_code(code)
    assert stored == crypto.lookup_digest(normal, purpose="order_code")
    assert stored != hashlib.sha256(("order-code:" + normal).encode()).hexdigest()
    await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(w.near))
    attempt = (await owner_conn.execute(text("SELECT code_digest FROM order_code_attempts"))).scalar_one()
    assert attempt == stored


@pytest.mark.parametrize("note,refused", [
    ("Please call 98765 43210 before collection", True),
    ("Aadhaar 2341 2341 2346 attached", True),
    ("HbA1c 7.2 last month; BP 120/80; fasting 12 h; ref 2024-117", False),
    ("Previous report no. 100200300400", False),
])
async def test_m_free_text_refuses_phone_and_aadhaar_numbers_only(client, make_member_key, owner_conn, note, refused):
    from app.security import verhoeff
    assert verhoeff.is_valid("234123412346") is True and verhoeff.is_valid("100200300400") is False
    w = await world(client, make_member_key, owner_conn)
    r = await client.post("/api/v1/orders", json={**body(w.doctor_id), "clinical_note": note},
                          headers={**key_headers(w.clinic), "Idempotency-Key": f"note-{abs(hash(note))}"})
    assert (r.status_code == 422 and r.json()["detail"]["code"] == "IDENTIFIER_IN_TEXT") == refused, r.text
    if not refused:
        assert r.status_code == 201


async def test_m_identifier_guard_also_covers_names_and_lab_notes(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    r = await place(client, key_headers(w.clinic), body(w.doctor_id, full_name="Meena 9876543210"), expect=422)
    assert r["detail"]["code"] == "IDENTIFIER_IN_TEXT"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near))
    r = await client.post(f"/api/v1/lab/orders/{o['id']}/decline", json={"reason": "OTHER",
                                                                         "note": "patient on 9876543210"},
                          headers=H(w.near))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "IDENTIFIER_IN_TEXT"


async def test_m_link_tokens_travel_in_the_body_and_sms_links_use_the_fragment(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300593"
    await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    text_ = (await messages_to(phone))[-1][1]
    assert re.search(r"/o#onp_[A-Za-z0-9_-]{43}", text_)
    token = await latest_link(phone)
    assert (await client.get(f"/api/v1/patient-links/{token}")).status_code in (404, 405)
    r = await client.post("/api/v1/patient-links/peek", json={"token": token})
    assert r.status_code == 200 and r.json()["phone_mask"] == "******0593"


async def test_m_list_reads_and_lab_action_answers_are_audited(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near))
    await client.get("/api/v1/orders", headers=H(w.clinic))
    await client.get("/api/v1/lab/orders", headers=H(w.near))
    await client.post(f"/api/v1/lab/orders/{o['id']}/accept", headers=H(w.near))
    listed = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'orders.listed' "
                                            "ORDER BY occurred_at"))).scalars().all()
    assert [d["order_ids"] for d in listed] == [[o["id"]], [o["id"]]]
    assert await count(owner_conn, "SELECT count(*) FROM audit_events WHERE action = 'order.viewed' "
                                   "AND member_id = :l", l=w.near.member_id) == 1


async def test_m_delivery_log_is_for_admins_and_scheme_says_constant_time(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    await make_user(w.near.member_id, role="LAB_STAFF", phone="+919000075001", full_name="Lab Staff Test")
    staff = (await sign_in(client, "9000075001", "+919000075001"))["session_token"]
    assert (await client.get("/api/v1/members/me/webhook-deliveries", headers=B(staff))).status_code == 403
    secret = (await client.post("/api/v1/members/me/webhook-secret", headers=H(w.near))).json()
    assert "constant time" in secret["scheme"]


async def test_m_a_lab_that_never_answers_loses_the_order_and_old_orders_expire(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300594"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone))
    await age(owner_conn, o["id"], 73)
    assert (await sweep())["returned"] == 1
    ev = (await owner_conn.execute(text("SELECT to_status, reason FROM order_events WHERE order_id = :o "
                                        "ORDER BY seq DESC LIMIT 1"), {"o": o["id"]})).one()
    assert tuple(ev) == ("AWAITING_PATIENT_CHOICE", "LAB_DID_NOT_RESPOND")
    o2 = await place(client, key_headers(w.clinic), body(w.doctor_id, phone="+919812300595"))
    await owner_conn.execute(text("UPDATE orders SET created_at = now() - interval '721 hours', reminded_at = now() "
                                  "WHERE id = :o"), {"o": o2["id"]})
    assert (await sweep())["expired"] == 1


async def test_m_the_database_refuses_impossible_starts_and_dangling_send_ids(owner_conn):
    from tests.test_order_states import _bare_order
    with pytest.raises(Exception, match=r"orders_initial_state|cannot start"):
        await _bare_order(owner_conn, status="ACCEPTED")
    order, _c, _d = await _bare_order(owner_conn)
    with pytest.raises(Exception, match="fk_order_events_send"):
        await owner_conn.execute(text(
            "INSERT INTO order_events (order_id, seq, kind, to_status, actor_type, door, send_id) "
            "VALUES (:o, 1, 'STATUS_CHANGED', 'SENT', 'SYSTEM', 'SYSTEM', gen_random_uuid())"), {"o": order})


async def test_m_idempotency_answers_are_scoped_to_the_declared_actor(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    payload = body(w.doctor_id)
    await place(client, key_headers(w.clinic, actor="desk:1"), payload, idem="actor-idem-0001")
    r = await place(client, key_headers(w.clinic, actor="desk:2"), payload, idem="actor-idem-0001", expect=422)
    assert r["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"


async def test_m_a_suspended_clinics_patient_is_told_and_not_reminded(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300596"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    patient = await open_order(client, phone)
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' "
                                  "WHERE id = :c"), {"c": w.clinic.member_id})
    view = (await client.get("/api/v1/patient/order", headers=patient)).json()
    assert view["notice"] == "This order can't be sent right now. Please contact your clinic."
    assert view["can_choose_lab"] is False
    await age(owner_conn, o["id"], 25)
    assert (await sweep())["reminded"] == 0


async def test_m_lookups_and_redemptions_have_separate_allowances(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    from tests.test_plan04a_security import _code
    assert get_settings().ORDER_CODE_LOOKUPS_PER_LAB_PER_HOUR == 120
    phone = "+919812300597"
    w, code, _p = await _code(client, make_member_key, owner_conn, phone)
    monkeypatch.setattr(get_settings(), "ORDER_CODE_LOOKUPS_PER_LAB_PER_HOUR", 1)
    r = await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(w.near))
    challenge = r.json()["challenge_id"]
    otp = re.search(r"\b(\d{6})\b", [b for t, b in await messages_to(phone) if t == "OTP"][-1]).group(1)
    assert (await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(w.near))).status_code \
        == 429
    r = await client.post("/api/v1/lab/order-codes/redeem", json={"code": code, "challenge_id": challenge,
                                                                    "otp": otp}, headers=H(w.near))
    assert r.status_code == 200


async def test_m_the_lab_sees_the_full_phone_after_accepting_and_the_clinical_details(client, make_member_key,
                                                                                    owner_conn):
    from datetime import date, timedelta
    lmp = str(date.today() - timedelta(days=20))  # always inside the 366-day window
    w = await world(client, make_member_key, owner_conn)
    await new_secret(client, w.near)
    async with Receiver() as hook:
        await set_webhook(owner_conn, w.near.member_id, hook.url)
        o = await place(client, key_headers(w.clinic), {
            **body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone="+919812300598"),
            "fasting": "YES", "pregnancy": "YES", "lmp_date": lmp})
        before = await lab_view(client, w.near, o["id"])
        assert before["patient"]["phone"] is None and before["patient"]["phone_mask"] == "******0598"
        # Round 2 (R2-1): pregnancy and LMP only once the lab has accepted, like the full phone.
        assert (before["fasting"], before["pregnancy"], before["lmp_date"]) == ("YES", None, None)
        await client.post(f"/api/v1/lab/orders/{o['id']}/accept", headers=H(w.near))
        after = await lab_view(client, w.near, o["id"])
        assert after["patient"]["phone"] == "+919812300598"
        assert (after["pregnancy"], after["lmp_date"]) == ("YES", lmp)
        from tests.test_webhooks import drain
        await drain(0.6)
        import json
        payloads = [json.loads(raw) for _h, raw in hook.requests]
        assert payloads and all(p["clinical_details_present"] is True for p in payloads)
        assert all(lmp.encode() not in raw and b"fasting" not in raw for _h, raw in hook.requests)
    r = await place(client, key_headers(w.clinic), {**body(w.doctor_id), "lmp_date": "2099-01-01"}, expect=422)
    assert r["detail"]["code"] == "VALIDATION_ERROR"
