"""Plan 05 task 5: results for family orders — the app reads the PATIENT's view, downloads current reports only,
answers the ABHA question for its user; corrections, withdrawals and "not performed" reach the app and the patient;
billing counts a family order like any other (rulings P5-12, P5-14, P5-16, P5-17, P5-20)."""

import hashlib

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.family_helpers import (
    FAMILY_PHONE,
    fam_headers,
    family_app,
    family_body,
    family_world,
    place_family,
)
from tests.orders_helpers import H, messages_to
from tests.results_helpers import PDF, add_report, correct, values_for
from tests.test_patient_links import open_order
from tests.test_patient_results import ABHA
from tests.test_webhooks import Receiver, drain, new_secret, set_webhook, verify

LAB_COMMENT = "Sample label read Sunita Devi"
VALUE_COMMENT = "Seen by Ramesh Kumar"


async def _at_sample(client, f, *, abha=None, phone=FAMILY_PHONE):
    payload = family_body("CHOSEN_IN_APP", f.near, phone=phone)
    if abha:
        payload["patient"]["abha_number"] = abha
    o = await place_family(client, f.app, payload)
    for step in ("accept", "sample-collected"):
        r = await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(f.near))
        assert r.status_code == 200, r.text
    return o["id"]


async def test_family_app_gets_the_patient_view(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    order_id = await _at_sample(client, f)
    first = await add_report(client, H(f.near), order_id, ["CBC"], comment=LAB_COMMENT,
                             values=values_for("CBC", HB={"comment": VALUE_COMMENT}))
    r = await client.get(f"/api/v1/orders/{order_id}/patient-results", headers=fam_headers(f.app))
    assert r.status_code == 200, r.text
    view = r.json()
    assert LAB_COMMENT not in r.text and VALUE_COMMENT not in r.text and "note" not in r.text
    assert [rep["id"] for rep in view["reports"]] == [first["id"]]
    assert all(v.get("comment") is None for rep in view["reports"] for v in rep["values"])
    assert view["tests_pending"] == ["HBA1C", "LIPID"]
    fixed = await correct(client, H(f.near), order_id, first["id"], tests=["CBC"], reason="VALUE_ERROR",
                          note="typo by Ramesh")
    view = (await client.get(f"/api/v1/orders/{order_id}/patient-results", headers=fam_headers(f.app))).json()
    assert [rep["id"] for rep in view["reports"]] == [fixed["id"]]          # the superseded one is absent
    from app.results.schemas import CORRECTION_TEXT
    assert view["reports"][0]["correction"]["text"] == CORRECTION_TEXT["VALUE_ERROR"]
    assert "typo by Ramesh" not in str(view)
    # Read audited as the app (ids only).
    assert (await owner_conn.execute(text(
        "SELECT count(*) FROM audit_events WHERE action = 'order.results_viewed' AND member_id = :a"),
        {"a": f.app.member_id})).scalar_one() == 2


async def test_family_app_cannot_read_the_clinic_view(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    order_id = await _at_sample(client, f)
    await add_report(client, H(f.near), order_id, ["CBC"])
    r = await client.get(f"/api/v1/orders/{order_id}/results", headers=fam_headers(f.app))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "FAMILY_APP_PATIENT_VIEW"
    other = await family_app(make_member_key, owner_conn, "Other Family App – TEST ONLY")
    assert (await client.get(f"/api/v1/orders/{order_id}/patient-results",
                             headers=fam_headers(other))).status_code == 404


async def test_family_app_downloads_current_reports_only(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    order_id = await _at_sample(client, f)
    first = await add_report(client, H(f.near), order_id, ["CBC"])
    fixed = await correct(client, H(f.near), order_id, first["id"], tests=["CBC"])
    r = await client.post(f"/api/v1/orders/{order_id}/results/{fixed['id']}/download-link",
                          headers=fam_headers(f.app))
    assert r.status_code == 200, r.text
    pdf = await client.get(r.json()["url"])
    assert pdf.status_code == 200 and hashlib.sha256(pdf.content).hexdigest() == hashlib.sha256(PDF).hexdigest()
    r = await client.post(f"/api/v1/orders/{order_id}/results/{first['id']}/download-link",
                          headers=fam_headers(f.app))
    assert r.status_code == 404 and r.json()["detail"]["code"] == "REPORT_NOT_FOUND"


async def test_family_app_mark_reviewed_needs_actor(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    order_id = await _at_sample(client, f)
    first = await add_report(client, H(f.near), order_id, ["CBC"])
    await correct(client, H(f.near), order_id, first["id"], tests=["CBC"])
    assert (await owner_conn.execute(text("SELECT attention FROM orders WHERE id = :o"), {"o": order_id})
            ).scalar_one() == "REPORT_CORRECTED"
    r = await client.post(f"/api/v1/orders/{order_id}/results/mark-reviewed", headers=fam_headers(f.app, None))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ACTOR_REQUIRED"
    r = await client.post(f"/api/v1/orders/{order_id}/results/mark-reviewed", headers=fam_headers(f.app))
    assert r.status_code == 200, r.text
    assert (await owner_conn.execute(text("SELECT attention FROM orders WHERE id = :o"), {"o": order_id})
            ).scalar_one() is None


async def test_family_app_records_abha_answer(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    await owner_conn.execute(text("UPDATE members SET hfr_id = 'IN2910000001' WHERE id = :m"), {"m": f.near.member_id})
    order_id = await _at_sample(client, f, abha=ABHA)
    await add_report(client, H(f.near), order_id, ["CBC"])
    await add_report(client, H(f.near), order_id, ["HBA1C", "LIPID"])
    url = f"/api/v1/orders/{order_id}/abha"
    ask = (await client.get(url, headers=fam_headers(f.app))).json()
    assert ask["can_add"] is True and ask["consent_basis"] == "SELF" and ask["decision"] is None
    r = await client.post(url, json={"agree": True}, headers=fam_headers(f.app, None))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ACTOR_REQUIRED"
    other = await family_app(make_member_key, owner_conn, "Other Family App – TEST ONLY")
    assert (await client.post(url, json={"agree": True}, headers=fam_headers(other))).status_code == 404
    r = await client.post(url, json={"agree": True}, headers=fam_headers(f.app))
    assert r.status_code == 200 and r.json()["decision"] == "AGREED", r.text
    row = (await owner_conn.execute(text(
        "SELECT channel::text, api_key_id, declared_actor, patient_link_id FROM abha_agreements WHERE order_id = :o"),
        {"o": order_id})).one()
    assert (row.channel, row.api_key_id, row.declared_actor, row.patient_link_id) == \
        ("FAMILY_APP", f.app.id, "acct-holder-7", None)
    queued = (await owner_conn.execute(text(
        "SELECT count(*) FROM outbox_events WHERE event_type = 'abha.publish_requested'"))).scalar_one()
    assert queued == 2                                             # one per current report; a no-op while ABDM is off
    # The patient's own link answers later: the latest answer wins.
    patient = await open_order(client, FAMILY_PHONE, token=await _result_token())
    r = await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)
    assert r.status_code == 200 and r.json()["decision"] == "DECLINED", r.text
    from app.db import SessionLocal
    from app.results.abha import latest
    async with SessionLocal() as s:
        assert (await latest(s, order_id)).decision.value == "DECLINED"
    assert (await client.get(url, headers=fam_headers(f.app))).json()["decision"] == "DECLINED"
    # A lab with no HFR id: nothing can be added (honest answer, nothing recorded).
    await owner_conn.execute(text("UPDATE members SET hfr_id = NULL WHERE id = :m"), {"m": f.near.member_id})
    r = await client.post(url, json={"agree": True}, headers=fam_headers(f.app))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_NOT_POSSIBLE"


async def _result_token() -> str:
    from tests.orders_helpers import link_token
    bodies = [b for t, b in await messages_to(FAMILY_PHONE) if t.startswith("RESULT") and "onp_" in b]
    return link_token(bodies[-1])


async def test_abha_evidence_check(client, make_member_key, owner_conn, db_session):
    f = await family_world(client, make_member_key, owner_conn)
    order_id = await _at_sample(client, f)
    with pytest.raises(IntegrityError, match="ck_abha_agreements_evidence"):
        await db_session.execute(text("INSERT INTO abha_agreements (order_id, decision, channel, question_version) "
                                      "VALUES (:o, 'AGREED', 'FAMILY_APP', 'FAMILY_APP_UNSPECIFIED')"),
                                 {"o": order_id})
    await db_session.rollback()
    with pytest.raises(IntegrityError, match="ck_abha_agreements_evidence"):
        await db_session.execute(text(
            "INSERT INTO abha_agreements (order_id, decision, channel, api_key_id, declared_actor) "
            "VALUES (:o, 'AGREED', 'ORDER_PHONE_LINK', :k, 'someone')"), {"o": order_id, "k": f.app.id})
    await db_session.rollback()


async def test_family_withdrawal_and_not_performed_texts_say_lab_or_doctor(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    await new_secret(client, f.app)
    order_id = await _at_sample(client, f)
    first = await add_report(client, H(f.near), order_id, ["CBC"])
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{first['id']}/withdraw",
                          json={"reason": "WRONG_FILE"}, headers=H(f.near))
    assert r.status_code == 200, r.text
    template, sms = (await messages_to(FAMILY_PHONE))[-1]
    assert template == "RESULT_WITHDRAWN" and "Please contact Near - TEST ONLY or a doctor" in sms
    assert "your doctor" not in sms.lower() and "clinic" not in sms
    events = (await owner_conn.execute(text("SELECT event_type FROM webhook_deliveries WHERE member_id = :a "
                                            "ORDER BY seq"), {"a": f.app.member_id})).scalars().all()
    assert "order.report_withdrawn" in events
    view = (await client.get(f"/api/v1/orders/{order_id}/patient-results", headers=fam_headers(f.app))).json()
    assert view["reports"] == []
    for code in ("CBC", "HBA1C", "LIPID"):
        r = await client.post(f"/api/v1/lab/orders/{order_id}/tests/{code}/not-performed",
                              json={"reason": "SAMPLE_UNSUITABLE"}, headers=H(f.near))
        assert r.status_code == 200, r.text
    template, sms = (await messages_to(FAMILY_PHONE))[-1]
    assert template == "RESULT_NOT_PERFORMED" and "Please contact Near - TEST ONLY or a doctor" in sms


async def test_family_app_receives_result_webhooks(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    secret = await new_secret(client, f.app)
    async with Receiver() as hook:
        await set_webhook(owner_conn, f.app.member_id, hook.url)
        order_id = await _at_sample(client, f)
        first = await add_report(client, H(f.near), order_id, ["CBC"])
        await add_report(client, H(f.near), order_id, ["HBA1C", "LIPID"])
        await correct(client, H(f.near), order_id, first["id"], tests=["CBC"])
        await drain(2.0)
        bodies = [verify(secret, headers, raw) for headers, raw in hook.requests]
    types = [b["type"] for b in bodies]
    assert "order.report_added" in types and "order.report_corrected" in types
    assert any(b["type"] == "order.status_changed" and b["status"] == "COMPLETED" for b in bodies)
    for b in bodies:
        assert b["clinic_id"] is None and b["doctor_id"] is None
        flat = str(b)
        for leaked in ("Asha", "9812300501", "acct-0001", "SELF", "consent", "13.50", "g/dL"):
            assert leaked not in flat, (leaked, b)


async def test_completed_family_order_is_billable_once(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    order_id = await _at_sample(client, f)
    first = await add_report(client, H(f.near), order_id, ["CBC", "HBA1C", "LIPID"])
    await correct(client, H(f.near), order_id, first["id"], tests=["CBC", "HBA1C", "LIPID"])
    from app.db import SessionLocal
    from app.results.service import completed_orders
    async with SessionLocal() as s:
        billable = await completed_orders(s, f.near.member_id)
    assert [str(row.order_id) for row in billable] == [order_id]
