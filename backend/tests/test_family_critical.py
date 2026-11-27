"""Plan 05 task 6: a critical result on an order with no doctor (ruling P5-13, owner decision OD-3; design §4.2a).
The patient is told at once to contact a doctor today (and to seek care if unwell); the app hears it; the lab is asked
to phone the patient; nobody pages a doctor. Until the lab (or, since review round 1 G-6, the operator) records that the
patient was contacted, the lab is reminded ONCE and the operator sees the order — the app's acknowledgement is "seen in
the app" and closes nothing. Never "escalated" — no clinician was reached."""

from sqlalchemy import text

from tests.family_helpers import FAMILY_PHONE, fam_headers, family_body, family_world, place_family
from tests.orders_helpers import H, messages_to
from tests.results_helpers import add_report, move_alert_clock
from tests.test_order_timers import sweep
from tests.test_webhooks import new_secret

LAB_PHONE = "+918040001234"
SEEK = "If you feel unwell, seek care now."


async def _lab_phone(owner_conn, lab_id, phone=LAB_PHONE):
    from app.security import contacts
    p = contacts.protect_phone(phone)
    hf, ef = contacts.current_fingerprints()
    await owner_conn.execute(text(
        "UPDATE members SET contact_channel = 'SMS', contact_phone_digest = :d, contact_phone_encrypted = :e, "
        "contact_phone_mask = :m, hmac_key_fp = :hf, enc_key_fp = :ef WHERE id = :l"),
        {"d": p.digest, "e": p.encrypted, "m": p.mask, "hf": hf, "ef": ef, "l": lab_id})


async def _critical(client, f, *, phone=FAMILY_PHONE):
    o = await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=phone))
    for step in ("accept", "sample-collected"):
        r = await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(f.near))
        assert r.status_code == 200, r.text
    report = await add_report(client, H(f.near), o["id"], ["CBC"], critical=True)
    return o["id"], report


async def _world(client, make_member_key, owner_conn, *, lab_phone=True, webhook=True):
    f = await family_world(client, make_member_key, owner_conn)
    if lab_phone:
        await _lab_phone(owner_conn, f.near.member_id)
    if webhook:
        await new_secret(client, f.app)
    return f


async def _alert(owner_conn, order_id):
    return (await owner_conn.execute(text(
        "SELECT kind::text, doctor_id, escalated_at, unreached_at, acknowledged_role, acknowledged_by "
        "FROM critical_alerts WHERE order_id = :o"), {"o": order_id})).one()


async def _operator_ids():
    from app.db import SessionLocal
    from app.results.critical import needing_operator
    async with SessionLocal() as s:
        unreached, _failing = await needing_operator(s)
    return {str(i) for i in unreached}


def _contacted(client, lab_key, order_id, *, actor="lab:bench-1"):
    return client.post(f"/api/v1/lab/orders/{order_id}/critical-alerts/patient-contacted",
                       headers={"X-API-Key": lab_key.raw, **({"X-Actor-Id": actor} if actor else {})})


async def test_no_doctor_critical_tells_patient_app_and_lab_at_once(client, make_member_key, owner_conn):
    f = await _world(client, make_member_key, owner_conn)
    order_id, _report = await _critical(client, f)
    to_patient = [(t, b) for t, b in await messages_to(FAMILY_PHONE) if t == "CRITICAL_RESULT_PATIENT"]
    assert len(to_patient) == 1 and to_patient[0][1].endswith(SEEK)
    assert "contact a doctor today" in to_patient[0][1] and "8040001234" in to_patient[0][1]
    to_lab = await messages_to(LAB_PHONE)
    assert [t for t, _b in to_lab] == ["CRITICAL_NO_DOCTOR_LAB"]
    lab_sms = to_lab[0][1]
    assert "phone the patient now" in lab_sms and "Family App - TEST ONLY" in lab_sms
    for leaked in ("Asha", "CBC", "13.50", "Haemoglobin", "9812300501"):
        assert leaked not in lab_sms
    hooks = (await owner_conn.execute(text("SELECT event_type FROM webhook_deliveries WHERE member_id = :a"),
                                      {"a": f.app.member_id})).scalars().all()
    assert "order.critical_result" in hooks
    alert = await _alert(owner_conn, order_id)
    assert (alert.kind, alert.doctor_id, alert.escalated_at, alert.unreached_at) == ("NO_DOCTOR", None, None, None)
    assert (await owner_conn.execute(text("SELECT attention FROM orders WHERE id = :o"), {"o": order_id})
            ).scalar_one() == "CRITICAL_RESULT"
    others = (await owner_conn.execute(text("SELECT template::text FROM outgoing_messages"))).scalars().all()
    # Review round 1 (G-5): the critical text carries this report's RESULT link — no second results text.
    assert sorted(others) == sorted(["CRITICAL_RESULT_PATIENT", "CRITICAL_NO_DOCTOR_LAB"])
    view = (await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(f.near))).json()
    assert view["critical_alert"]["no_doctor"] is True and view["critical_alert"]["acknowledged_at"] is None


async def test_lab_records_patient_contacted(client, make_member_key, owner_conn):
    f = await _world(client, make_member_key, owner_conn)
    order_id, _report = await _critical(client, f)
    r = await _contacted(client, f.near, order_id, actor=None)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ACTOR_REQUIRED"
    r = await _contacted(client, f.mid, order_id)
    assert r.status_code == 404
    r = await _contacted(client, f.near, order_id)
    assert r.status_code == 200 and r.json()["acknowledged"] == 1, r.text
    alert = await _alert(owner_conn, order_id)
    assert (alert.acknowledged_role, alert.acknowledged_by) == ("LAB", "lab:bench-1")
    assert (await owner_conn.execute(text("SELECT attention FROM orders WHERE id = :o"), {"o": order_id})
            ).scalar_one() is None
    r = await _contacted(client, f.near, order_id)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ALREADY_ACKNOWLEDGED"


async def test_app_acknowledgement_is_seen_in_app_naming_the_person(client, make_member_key, owner_conn):
    """Review round 1 (G-6): recorded with the person, closes nothing."""
    f = await _world(client, make_member_key, owner_conn)
    order_id, _report = await _critical(client, f)
    url = f"/api/v1/orders/{order_id}/critical-alerts/acknowledge"
    r = await client.post(url, headers=fam_headers(f.app, None))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ACTOR_REQUIRED"
    r = await client.post(url, headers=fam_headers(f.app))
    assert r.status_code == 200 and r.json()["acknowledged"] == 0 and r.json()["recorded_as"] == "SEEN_IN_APP", r.text
    alert = await _alert(owner_conn, order_id)
    assert (alert.acknowledged_role, alert.acknowledged_by) == (None, None)
    assert (await owner_conn.execute(text("SELECT seen_in_app_by FROM critical_alerts WHERE order_id = :o"),
                                     {"o": order_id})).scalar_one() == "acct-holder-7"


async def test_no_doctor_alert_reminds_the_lab_once_then_operator(client, make_member_key, owner_conn):
    f = await _world(client, make_member_key, owner_conn)
    order_id, _report = await _critical(client, f)
    assert await _operator_ids() == set()
    await move_alert_clock(owner_conn, "UPDATE critical_alerts SET escalate_due_at = now() - interval '1 minute' "
                                       "WHERE order_id = :o", {"o": order_id})
    await sweep()
    assert [t for t, _b in await messages_to(LAB_PHONE)] == ["CRITICAL_NO_DOCTOR_LAB", "CRITICAL_NO_DOCTOR_LAB_REMINDER"]
    assert order_id in await _operator_ids()
    alert = await _alert(owner_conn, order_id)
    assert alert.escalated_at is None and alert.unreached_at is not None
    await move_alert_clock(owner_conn, "UPDATE critical_alerts SET unreached_at = now() - interval '2 hours' "
                                       "WHERE order_id = :o", {"o": order_id})
    await sweep()
    assert len(await messages_to(LAB_PHONE)) == 2                       # never a second reminder
    assert (await _alert(owner_conn, order_id)).escalated_at is None
    events = (await owner_conn.execute(text("SELECT count(*) FROM order_events WHERE order_id = :o AND kind = "
                                            "'CRITICAL_UNREACHED'"), {"o": order_id})).scalar_one()
    assert events == 1
    assert (await _contacted(client, f.near, order_id)).status_code == 200
    assert await _operator_ids() == set()


async def test_no_doctor_critical_with_unreachable_lab_goes_to_the_operator_at_once(client, make_member_key, owner_conn,
                                                                                   operator_key):
    f = await _world(client, make_member_key, owner_conn, lab_phone=False, webhook=False)
    await owner_conn.execute(text("UPDATE members SET contact_channel = 'EMAIL' WHERE id = :l"),
                             {"l": f.near.member_id})
    order_id, _report = await _critical(client, f)
    assert [t for t, _b in await messages_to(FAMILY_PHONE) if t == "CRITICAL_RESULT_PATIENT"]
    alert = await _alert(owner_conn, order_id)
    assert alert.unreached_at is not None and alert.escalated_at is None
    assert order_id in await _operator_ids()
    r = await client.get("/api/v1/admin/critical-alerts", headers={"X-API-Key": operator_key.raw,
                                                                   "X-Actor-Id": "ops:test"})
    assert r.status_code == 200 and order_id in [str(i["order_id"]) for i in r.json()["items"]]


async def test_no_doctor_alert_never_pages_clinic_admins(client, make_member_key, owner_conn, monkeypatch):
    from app.results import critical

    async def never(*_a, **_k):
        raise AssertionError("a family order's alert paged clinic admins")
    monkeypatch.setattr(critical, "_admins", never)
    monkeypatch.setattr(critical, "admin_phones", never)
    f = await _world(client, make_member_key, owner_conn)
    order_id, _report = await _critical(client, f)
    await move_alert_clock(owner_conn, "UPDATE critical_alerts SET escalate_due_at = now() - interval '1 minute' "
                                       "WHERE order_id = :o", {"o": order_id})
    result = await sweep()
    assert result["escalated"] == 0


async def test_withdrawn_report_closes_the_no_doctor_alert(client, make_member_key, owner_conn):
    f = await _world(client, make_member_key, owner_conn)
    order_id, report = await _critical(client, f)
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{report['id']}/withdraw",
                          json={"reason": "WRONG_PATIENT"}, headers=H(f.near))
    assert r.status_code == 200, r.text
    assert r.json()["critical_alert"]["closed_reason"] == "WITHDRAWN"
    await move_alert_clock(owner_conn, "UPDATE critical_alerts SET escalate_due_at = now() - interval '1 minute' "
                                       "WHERE order_id = :o", {"o": order_id})
    await sweep()
    assert [t for t, _b in await messages_to(LAB_PHONE)] == ["CRITICAL_NO_DOCTOR_LAB"]
    assert await _operator_ids() == set()


async def test_patient_notice_for_family_critical(client, make_member_key, owner_conn):
    f = await _world(client, make_member_key, owner_conn)
    order_id, _report = await _critical(client, f)
    view = (await client.get(f"/api/v1/orders/{order_id}/patient-results", headers=fam_headers(f.app))).json()
    assert view["critical_notice"] == ("One result needs a doctor's attention soon. Please contact a doctor today. "
                                       "You can call Near - TEST ONLY on +918040001234. If you feel unwell, seek care now.")
    assert "your doctor" not in view["critical_notice"].lower()


async def test_critical_text_is_never_held_by_the_ceiling(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "PATIENT_TEXTS_PER_PHONE_PER_DAY", 0)
    f = await _world(client, make_member_key, owner_conn)
    await _critical(client, f)
    assert [t for t, _b in await messages_to(FAMILY_PHONE)].count("CRITICAL_RESULT_PATIENT") == 1
    from app.db import SessionLocal
    from app.messaging.ceiling import texts_today
    async with SessionLocal() as s:
        assert await texts_today(s, FAMILY_PHONE, f.app.member_id) >= 1
