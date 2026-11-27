"""Plan 04B task 5: critical results (design §4.2a; rulings R4B-8, R4B-9, R4B-15), the result stall (R4B-12) and the
usage events plan 07 will bill from (§9.3, R4B-13)."""

from __future__ import annotations

import asyncio
import uuid

from sqlalchemy import text

from tests.orders_helpers import B, body, count, key_headers, messages_to, place, staff_session, world
from tests.results_helpers import H, add_report, at_sample, correct, move_alert_clock, values_for
from tests.test_people import make_user
from tests.test_shortlist import doctor_session

DOCTOR_PHONE = "9000083001"


async def _critical_order(client, make_member_key, owner_conn, *, doctor_login=True, phone="+919812300701"):
    """An order in the name of a doctor WITH a login (phone known), sampled at the near lab."""
    w = await world(client, make_member_key, owner_conn)
    doctor_id, session = (await doctor_session(client, owner_conn, w.clinic.member_id, DOCTOR_PHONE, "KA/CRIT/1")
                          if doctor_login else (w.doctor_id, None))
    o = await place(client, key_headers(w.clinic), body(doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone))
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
    return w, o["id"], doctor_id, session


async def _sweep():
    from app.orders import timers
    return await timers.sweep()


async def _backdate_alert(owner_conn, order_id, minutes=31):
    await owner_conn.execute(text("UPDATE critical_alerts SET escalate_due_at = now() - make_interval(mins => :m) "
                                  "WHERE order_id = :o"), {"m": minutes, "o": order_id})


async def test_a_critical_result_alerts_the_ordering_doctor_on_every_channel(client, make_member_key, owner_conn):
    from tests.test_webhooks import new_secret, set_webhook
    w, order_id, doctor_id, session = await _critical_order(client, make_member_key, owner_conn)
    await set_webhook(owner_conn, w.clinic.member_id, "http://127.0.0.1:9/clinic")
    await new_secret(client, w.clinic)
    rep = await add_report(client, H(w.near), order_id, ["CBC"],
                           values=values_for("CBC", PLT={"value_quantity": 9000, "flag": "CRITICAL_LOW"}))
    assert rep["critical"] is True
    # The dashboard: the order is flagged and says so in the list and the detail.
    listed = (await client.get("/api/v1/orders?critical=true", headers=B(session))).json()
    assert [i["id"] for i in listed["items"]] == [order_id] and listed["items"][0]["critical_unacknowledged"] is True
    detail = (await client.get(f"/api/v1/orders/{order_id}", headers=B(session))).json()
    assert detail["attention"] == "CRITICAL_RESULT"
    assert detail["critical_alert"]["acknowledged_at"] is None and detail["critical_alert"]["report_id"] == rep["id"]
    # SMS to the doctor's own phone: the lab and the clinic, a dashboard link — never the patient, a test or a value.
    template, sms = (await messages_to("+91" + DOCTOR_PHONE))[-1]
    assert template == "CRITICAL_RESULT_DOCTOR"
    assert "Near - TEST ONLY" in sms and f"/orders/{order_id}" in sms
    for secret in ("Meena", "9000", "PLT", "Platelet", "CRITICAL_LOW", "9812300701"):
        assert secret not in sms.replace(DOCTOR_PHONE, ""), secret
    # The webhook to the clinic's software; the stored alert.
    types = (await owner_conn.execute(text("SELECT event_type FROM webhook_deliveries WHERE member_id = :m ORDER BY "
                                           "seq"), {"m": w.clinic.member_id})).scalars().all()
    assert types[-1] == "order.critical_result"
    alert = (await owner_conn.execute(text(
        "SELECT doctor_id, doctor_texted, round(extract(epoch FROM escalate_due_at - raised_at)) AS wait "
        "FROM critical_alerts WHERE order_id = :o"), {"o": order_id})).one()
    assert (alert.doctor_id, alert.doctor_texted, alert.wait) == (doctor_id, True, 1800)
    # The lab sees "not yet acknowledged" (so it can phone the clinic).
    lab = (await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(w.near))).json()
    assert lab["critical_alert"]["acknowledged_at"] is None and lab["critical_alert"]["raised_at"]


async def test_who_may_acknowledge(client, make_member_key, owner_conn):
    w, order_id, _doctor, session = await _critical_order(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    ack = f"/api/v1/orders/{order_id}/critical-alerts/acknowledge"
    staff = await staff_session(client, w.clinic.member_id)
    r = await client.post(ack, headers=B(staff))
    assert r.status_code == 403                                            # staff: not the doctor, not an admin
    _other, other_session = await doctor_session(client, owner_conn, w.clinic.member_id, "9000083002", "KA/CRIT/2")
    await owner_conn.execute(text("UPDATE members SET doctors_see_all_clinic_orders = true WHERE id = :c"),
                             {"c": w.clinic.member_id})
    r = await client.post(ack, headers=B(other_session))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "NOT_THE_ORDERING_DOCTOR"   # seeing is not acting
    r = await client.post(ack, headers=key_headers(w.clinic, actor=None))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ACTOR_REQUIRED"
    r = await client.post(ack, headers=B(session))
    assert r.status_code == 200 and r.json()["acknowledged"] == 1, r.text
    row = (await owner_conn.execute(text("SELECT acknowledged_at IS NOT NULL, acknowledged_role FROM critical_alerts "
                                         "WHERE order_id = :o"), {"o": order_id})).one()
    assert tuple(row) == (True, "DOCTOR")
    detail = (await client.get(f"/api/v1/orders/{order_id}", headers=B(session))).json()
    assert detail["attention"] is None and detail["critical_alert"]["acknowledged_at"]
    lab = (await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(w.near))).json()
    assert lab["critical_alert"]["acknowledged_at"] is not None
    kinds = (await owner_conn.execute(text("SELECT kind FROM order_events WHERE order_id = :o ORDER BY seq"),
                                      {"o": order_id})).scalars().all()
    assert kinds[-1] == "CRITICAL_ACKNOWLEDGED"
    r = await client.post(ack, headers=B(session))
    assert r.status_code == 200 and r.json()["acknowledged"] == 0          # nothing open: harmless
    # A suspended clinic's admin may still acknowledge (R-01); so may the clinic's key with a named person.
    await correct(client, H(w.near), order_id,
                  (await client.get(f"/api/v1/orders/{order_id}/results", headers=B(session))).json()["reports"][0]["id"],
                  tests=["CBC"], critical=True)
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'OPERATOR_REVIEW' "
                                  "WHERE id = :m"), {"m": w.clinic.member_id})
    r = await client.post(ack, headers=key_headers(w.clinic, actor="clinic:dr-desk"))
    assert r.status_code == 200 and r.json()["acknowledged"] == 1


async def test_escalation_after_the_window_reaches_the_admins_once(client, make_member_key, owner_conn):
    from tests.test_webhooks import new_secret, set_webhook
    w, order_id, _doctor, _session = await _critical_order(client, make_member_key, owner_conn)
    await set_webhook(owner_conn, w.near.member_id, "http://127.0.0.1:9/lab")
    await new_secret(client, w.near)
    for phone in ("9000083011", "9000083012"):
        await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+91" + phone, full_name="Clinic Admin Test")
    await make_user(w.clinic.member_id, role="CLINIC_STAFF", phone="+919000083013", full_name="Desk Test")
    _other, _s = await doctor_session(client, owner_conn, w.clinic.member_id, "9000083014", "KA/CRIT/3")
    await owner_conn.execute(text("UPDATE members SET doctors_see_all_clinic_orders = true WHERE id = :c"),
                             {"c": w.clinic.member_id})
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    assert (await _sweep())["escalated"] == 0                               # not yet 30 minutes
    await _backdate_alert(owner_conn, order_id)
    assert (await _sweep())["escalated"] == 1
    for phone in ("9000083011", "9000083012"):
        sms = [(t, b) for t, b in await messages_to("+91" + phone) if t == "CRITICAL_RESULT_ESCALATION"]
        assert len(sms) == 1 and f"/orders/{order_id}" in sms[0][1] and "Meena" not in sms[0][1]
    for phone in ("9000083013", "9000083014"):   # staff, and a doctor who merely SEES all orders: never paged
        assert not [t for t, _b in await messages_to("+91" + phone) if t.startswith("CRITICAL")]
    row = (await owner_conn.execute(text("SELECT escalated_at IS NOT NULL, admins_texted FROM critical_alerts "
                                         "WHERE order_id = :o"), {"o": order_id})).one()
    assert tuple(row) == (True, 2)
    assert (await _sweep())["escalated"] == 0                               # once
    lab = (await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(w.near))).json()
    assert lab["critical_alert"]["escalated_at"] and lab["critical_alert"]["acknowledged_at"] is None
    lab_types = (await owner_conn.execute(text("SELECT event_type FROM webhook_deliveries WHERE member_id = :m"),
                                          {"m": w.near.member_id})).scalars().all()
    assert "order.critical_escalated" in lab_types


async def test_escalation_is_due_at_once_when_nothing_can_reach_the_doctor(client, make_member_key, owner_conn):
    w, order_id, _doctor, _session = await _critical_order(client, make_member_key, owner_conn, doctor_login=False)
    await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+919000083021", full_name="Clinic Admin Test")
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    row = (await owner_conn.execute(text("SELECT doctor_texted, escalate_due_at <= now() FROM critical_alerts"))).one()
    assert tuple(row) == (False, True)
    assert (await _sweep())["escalated"] == 1
    assert [t for t, _b in await messages_to("+919000083021")][-1] == "CRITICAL_RESULT_ESCALATION"


async def test_an_acknowledged_alert_never_escalates(client, make_member_key, owner_conn):
    w, order_id, _doctor, session = await _critical_order(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    assert (await client.post(f"/api/v1/orders/{order_id}/critical-alerts/acknowledge",
                              headers=B(session))).status_code == 200
    await _backdate_alert(owner_conn, order_id)
    assert (await _sweep())["escalated"] == 0


async def test_the_escalation_timer_skips_locked_orders_and_survives_failures(client, make_member_key, owner_conn,
                                                                              monkeypatch):
    from app.config import get_settings
    from app.results import critical
    w, order_id, _doctor, _session = await _critical_order(client, make_member_key, owner_conn)
    await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+919000083077", full_name="Clinic Admin Test")
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await _backdate_alert(owner_conn, order_id)
    # Another transaction holds the order: the sweep skips it (SKIP LOCKED) instead of waiting.
    from tests.conftest import _owner_engine
    engine = _owner_engine()
    async with engine.connect() as holder:
        await holder.execute(text("SELECT 1 FROM orders WHERE id = :o FOR UPDATE"), {"o": order_id})
        result = await asyncio.wait_for(_sweep(), timeout=10)
        assert result["escalated"] == 0
        await holder.rollback()
    await engine.dispose()

    async def broken(*_a, **_k):
        raise RuntimeError("boom")
    monkeypatch.setattr(critical, "escalate", broken)
    monkeypatch.setattr(get_settings(), "TIMER_MAX_FAILURES", 2)
    for _ in range(2):
        assert (await _sweep())["escalated"] == 0
    # Round 1 (data m-4): escalation counts its OWN failures; the order's shared counter and flag are untouched (the
    # critical flag stays), and the operator sees it (CLI critical-alert-status "failing").
    row = (await owner_conn.execute(text("SELECT o.timer_failures, o.attention, a.escalation_failures FROM orders o "
                                         "JOIN critical_alerts a ON a.order_id = o.id WHERE o.id = :o"),
                                    {"o": order_id})).one()
    assert tuple(row) == (0, "CRITICAL_RESULT", 2)
    assert (await _sweep())["escalated"] == 0                                # waits for the backoff after 2 failures
    monkeypatch.undo()
    await move_alert_clock(owner_conn, "UPDATE critical_alerts SET escalation_failed_at = now() - interval '2 hours' "
                                  "WHERE order_id = :o", {"o": order_id})
    assert (await _sweep())["escalated"] == 1                                # retried on the backoff, never dropped


async def test_a_family_order_gets_the_plain_message_with_the_labs_phone(client, make_member_key, owner_conn):
    """Design §4.2a for orders without a doctor (R4B-15; plan 05 P5-13 adds the NO_DOCTOR alert and the lab's text —
    tests/test_family_critical.py)."""
    from app.security import contacts
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300711"
    lab_phone = contacts.protect_phone("+918040001234")
    hf, ef = contacts.current_fingerprints()
    await owner_conn.execute(text(
        "UPDATE members SET contact_channel = 'SMS', contact_phone_digest = :d, contact_phone_encrypted = :e, "
        "contact_phone_mask = :m, hmac_key_fp = :hf, enc_key_fp = :ef WHERE id = :l"),
        {"d": lab_phone.digest, "e": lab_phone.encrypted, "m": lab_phone.mask, "hf": hf, "ef": ef,
         "l": w.near.member_id})
    app_id = (await owner_conn.execute(text(
        "INSERT INTO members (kind, legal_name, verification_status, app_kind) VALUES ('APP', 'Family App – TEST ONLY', "
        "'APPROVED', 'PHR') RETURNING id"))).scalar_one()
    patient = (await owner_conn.execute(text(
        "INSERT INTO patients (owner_member_id, family_account_ref, full_name, age_years, sex, family_relationship) "
        "VALUES (:a, 'acct-1', 'Family Test', 9, 'MALE', 'CHILD') RETURNING id"), {"a": app_id})).scalar_one()
    order_phone = contacts.protect_phone(phone)
    order_id = (await owner_conn.execute(text(
        "INSERT INTO orders (sender_member_id, sender_kind, patient_id, door, entered_by_actor_type, entered_by, "
        "urgency, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, enc_key_fp, status, choice_mode, patient_name, "
        "patient_sex, patient_age_years, family_account_ref, family_relationship, patient_is_minor, consent_basis, "
        "consent_recorded_at, consent_text_version) VALUES (:a, 'APP', :p, 'API', 'API_KEY', 'x', 'ROUTINE', :d, :e, "
        ":m, :hf, :ef, 'AWAITING_PATIENT_CHOICE', 'ASK_PATIENT', 'Family Test', 'MALE', 9, 'acct-1', 'CHILD', true, "
        "'PARENT_OR_GUARDIAN_OF_MINOR', now(), 'v1') RETURNING id"),
        {"a": app_id, "p": patient, "d": order_phone.digest, "e": order_phone.encrypted, "m": order_phone.mask,
         "hf": hf, "ef": ef})).scalar_one()
    for position, code in enumerate(("CBC", "HBA1C", "LIPID")):
        await owner_conn.execute(text("INSERT INTO order_items (order_id, test_id, position) SELECT :o, id, :p FROM "
                                      "catalogue_tests WHERE code = :c"), {"o": order_id, "p": position, "c": code})
    send = (await owner_conn.execute(text(
        "INSERT INTO order_sends (order_id, seq_no, lab_member_id, choice_mode, chosen_by, evidence, evidence_actor_type, "
        "evidence_actor, evidence_ref, total_price_paise) VALUES (:o, 1, :l, 'ASK_PATIENT', 'PATIENT', "
        "'PATIENT_LINK_OTP', 'PATIENT_LINK', 'x', :r, 100) RETURNING id"),
        {"o": order_id, "l": w.near.member_id, "r": uuid.uuid4()})).scalar_one()
    await owner_conn.execute(text("UPDATE orders SET status = 'SENT', lab_member_id = :l, current_send_id = :s, "
                                  "chosen_by = 'PATIENT' WHERE id = :o"), {"l": w.near.member_id, "s": send, "o": order_id})
    for status in ("ACCEPTED", "SAMPLE_COLLECTED"):
        await owner_conn.execute(text("UPDATE orders SET status = :s WHERE id = :o"), {"s": status, "o": order_id})
    await add_report(client, H(w.near), str(order_id), ["CBC"], critical=True)
    sent = await messages_to(phone)
    # Plan 05 review round 1 (G-5): the critical text itself carries the order's reference and its results link.
    assert [t for t, _b in sent][-1:] == ["CRITICAL_RESULT_PATIENT"] and "RESULT_READY" not in [t for t, _b in sent]
    assert "onp_" in sent[-1][1]
    sms = next(b for t, b in sent if t == "CRITICAL_RESULT_PATIENT")
    assert "needs a doctor's attention soon" in sms and "8040001234" in sms and "Near - TEST ONLY" in sms
    # Plan 05 (P5-13): a NO_DOCTOR alert — the lab is asked to phone the patient; nothing escalates to a clinic.
    assert sms.endswith("If you feel unwell, seek care now.")
    row = (await owner_conn.execute(text("SELECT kind::text, doctor_id, escalated_at FROM critical_alerts"))).one()
    assert tuple(row) == ("NO_DOCTOR", None, None)
    kinds = (await owner_conn.execute(text("SELECT kind FROM order_events WHERE order_id = :o ORDER BY seq"),
                                      {"o": order_id})).scalars().all()
    assert kinds[-1] == "CRITICAL_RESULT"


async def test_the_result_stall_alert_comes_once_and_never_cancels(client, make_member_key, owner_conn):
    phone = "+919812300721"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone, status="IN_TESTING")
    await owner_conn.execute(text("UPDATE orders SET status_changed_at = now() - interval '169 hours' WHERE id = :o"),
                             {"o": order_id})
    assert (await _sweep())["report_overdue"] == 1
    row = (await owner_conn.execute(text("SELECT status, attention FROM orders WHERE id = :o"), {"o": order_id})).one()
    assert tuple(row) == ("IN_TESTING", "REPORT_OVERDUE")
    event = (await owner_conn.execute(text("SELECT kind, reason, to_status, lab_member_id FROM order_events WHERE "
                                           "order_id = :o ORDER BY seq DESC LIMIT 1"), {"o": order_id})).one()
    assert tuple(event) == ("STALL_ALERT", "NO_REPORT_IN_TIME", "IN_TESTING", w.near.member_id)
    template, sms = (await messages_to(phone))[-1]
    assert template == "RESULT_OVERDUE" and "taking longer than expected" in sms
    assert (await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(w.near))).json()["overdue"] is True
    assert (await _sweep())["report_overdue"] == 0                          # once per wait
    # A partial report starts a new wait (REPORT_READY), which can stall again.
    await add_report(client, H(w.near), order_id, ["CBC"])
    assert (await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(w.near))).json()["overdue"] is False


async def test_usage_counts_a_completed_order_once_even_after_corrections(client, make_member_key, owner_conn):
    from app.db import SessionLocal
    from app.results.service import completed_orders
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    first = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    second = await correct(client, H(w.near), order_id, first["id"], tests=["CBC", "HBA1C", "LIPID"])
    await correct(client, H(w.near), order_id, second["id"], tests=["CBC", "HBA1C", "LIPID"], reason="OTHER")
    async with SessionLocal() as s:
        rows = await completed_orders(s, w.near.member_id)
    assert [str(r.order_id) for r in rows] == [order_id]
    assert await count(owner_conn, "SELECT count(*) FROM order_events WHERE order_id = :o AND kind = "
                                   "'REPORT_CORRECTED'", o=order_id) == 2
