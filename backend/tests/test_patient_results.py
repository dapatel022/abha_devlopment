"""Plan 04B task 4: the patient's RESULT link (one link, one order, an OTP to the order's phone), the report download,
and the per-order ABHA agreement recorded with time and channel while ABDM is switched off (design §4.1 step 4, §7.5,
§8.2; rulings R4B-10, R4B-11)."""

from __future__ import annotations

from sqlalchemy import text

from tests.orders_helpers import body, count, key_headers, latest_link, messages_to, place
from tests.results_helpers import PDF, H, add_report, at_sample, correct
from tests.test_patient_links import open_order

ABHA = "91-2345-6789-0123"   # 14 digits (the checksum is only warned about: verhoeff policy "warn")


async def _abha_order(client, make_member_key, owner_conn, phone, *, hfr="IN2910000001", abha=ABHA):
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone,
                                  patient={"full_name": "Meena Test", "phone": phone, "age_years": 42, "sex": "FEMALE",
                                           **({"abha_number": abha} if abha else {})})
    if hfr:
        await owner_conn.execute(text("UPDATE members SET hfr_id = :h WHERE id = :m"), {"h": hfr, "m": w.near.member_id})
    return w, order_id


async def test_the_result_link_opens_one_order_and_its_report(client, make_member_key, owner_conn):
    phone = "+919812300601"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    # A second order on the SAME phone (a shared family phone), with its own results.
    other = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                            phone=phone))
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{other['id']}/{step}", headers=H(w.near))
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    patient = await open_order(client, phone)              # the newest link: the RESULT link of order 1
    view = (await client.get("/api/v1/patient/order", headers=patient)).json()
    assert view["id"] == order_id and view["status"] == "REPORT_READY" and view["results_available"] is True
    results = (await client.get("/api/v1/patient/order/results", headers=patient)).json()
    assert [r["id"] for r in results["reports"]] == [rep["id"]] and results["tests_pending"] == ["HBA1C", "LIPID"]
    assert results["reports"][0]["values"][0]["test_code"] == "HB"           # the patient's own values (R4B-16)
    link = (await client.post(f"/api/v1/patient/order/results/{rep['id']}/download-link", headers=patient)).json()
    assert (await client.get(link["url"])).content == PDF
    # This session is for order 1 only: order 2's report id is not found through it.
    rep2 = await add_report(client, H(w.near), other["id"], ["CBC"])
    r = await client.post(f"/api/v1/patient/order/results/{rep2['id']}/download-link", headers=patient)
    assert r.status_code == 404
    row = (await owner_conn.execute(text("SELECT issued_to_actor_type, patient_session_id IS NOT NULL FROM file_links "
                                         "ORDER BY created_at LIMIT 1"))).one()
    assert tuple(row) == ("PATIENT_LINK", True)
    # The patient's reads are audited too ("who looked at this report?"), as the link, ids only.
    seen = (await owner_conn.execute(text("SELECT actor_type, actor_user_id LIKE 'patient_link:%', detail FROM "
                                          "audit_events WHERE action = 'order.results_viewed'"))).all()
    assert [tuple(r) for r in seen] == [("LINK", True, {"order_id": order_id, "access": "READ"})]


async def test_a_choice_session_cannot_read_results_and_the_result_link_replaces_it(client, make_member_key,
                                                                                    owner_conn):
    phone = "+919812300611"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    choice_token = await latest_link(phone)                # the ORDER_SENT link ("see or cancel")
    choice = await open_order(client, phone, choice_token)
    r = await client.get("/api/v1/patient/order/results", headers=choice)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "RESULT_LINK_REQUIRED"
    await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    # The result link replaced the choice link and ended its session; the result link opens a COMPLETED order.
    assert (await client.post("/api/v1/patient-links/peek", json={"token": choice_token})).status_code == 404
    assert (await client.get("/api/v1/patient/order", headers=choice)).status_code == 401
    result = await open_order(client, phone)
    assert (await client.get("/api/v1/patient/order/results", headers=result)).status_code == 200
    purpose = (await owner_conn.execute(text("SELECT purpose FROM patient_links WHERE revoked_at IS NULL "
                                             "AND order_id = :o"), {"o": order_id})).scalar_one()
    assert purpose == "RESULT"
    # Choice actions are refused through a result session (state), never a 500.
    r = await client.post("/api/v1/patient/order/cancel", headers=result)
    assert r.status_code == 409


async def test_the_clinic_resends_the_result_link_within_the_shared_caps(client, make_member_key, owner_conn,
                                                                          monkeypatch):
    from app.config import get_settings
    phone = "+919812300621"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    old = await latest_link(phone)
    r = await client.post(f"/api/v1/orders/{order_id}/resend-link", headers=key_headers(w.clinic))
    assert r.status_code == 202, r.text
    template, text_ = (await messages_to(phone))[-1]
    assert template == "RESULT_READY" and "onp_" in text_
    assert (await client.post("/api/v1/patient-links/peek", json={"token": old})).status_code == 404
    r = await client.post(f"/api/v1/orders/{order_id}/resend-link", json={"purpose": "CHOICE"},
                          headers=key_headers(w.clinic))
    assert r.status_code == 409
    # R-01: a suspended clinic's patient still gets results.
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'OPERATOR_REVIEW' "
                                  "WHERE id = :m"), {"m": w.clinic.member_id})
    r = await client.post(f"/api/v1/orders/{order_id}/resend-link", json={"purpose": "RESULT"},
                          headers=key_headers(w.clinic))
    assert r.status_code == 202, r.text
    # One daily cap per order, whatever the purpose (choice links issued earlier count too) — except AUTOMATIC result
    # links, which have their own cap (round 1, M-5).
    issued = await count(owner_conn, "SELECT count(*) FROM patient_links WHERE order_id = :o AND NOT (purpose = "
                                     "'RESULT' AND NOT requested_by_clinic)", o=order_id)
    monkeypatch.setattr(get_settings(), "ORDER_LINKS_PER_ORDER_PER_DAY", issued)
    r = await client.post(f"/api/v1/orders/{order_id}/resend-link", headers=key_headers(w.clinic))
    assert r.status_code == 429


async def test_abha_agreement_is_recorded_with_time_and_channel(client, make_member_key, owner_conn):
    phone = "+919812300631"
    w, order_id = await _abha_order(client, make_member_key, owner_conn, phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    patient = await open_order(client, phone)
    ask = (await client.get("/api/v1/patient/order/abha", headers=patient)).json()
    assert (ask["can_add"], ask["reason"], ask["question"], ask["decision"]) == (
        True, None, "Add the results of this order to your ABHA record?", None)
    r = await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=patient)
    assert r.status_code == 200, r.text
    got = r.json()
    assert (got["decision"], got["publish_status"]) == ("AGREED", "WAITING_FOR_ABDM")
    assert "will be added to your ABHA record when the connection is available" in got["message"]
    row = (await owner_conn.execute(text(
        "SELECT decision, channel, patient_link_id IS NOT NULL AS link, "
        "patient_session_id IS NOT NULL AS session, recorded_at FROM abha_agreements WHERE order_id = :o"),
        {"o": order_id})).one()
    assert (row.decision, row.channel, row.link, row.session) == ("AGREED", "ORDER_PHONE_LINK", True, True)
    assert row.recorded_at is not None
    # A publish request waits behind the switch: queued per current report, its handler does nothing while ABDM is off.
    events = (await owner_conn.execute(text("SELECT payload FROM outbox_events WHERE event_type = "
                                            "'abha.publish_requested'"))).scalars().all()
    assert events == [{"order_id": order_id, "report_id": rep["id"]}]
    import app.outbox.handlers  # noqa: F401
    from app.outbox.worker import run_once
    while await run_once():
        pass
    assert (await owner_conn.execute(text("SELECT status FROM outbox_events WHERE event_type = "
                                          "'abha.publish_requested'"))).scalar_one() == "DONE"
    # The patient changes their mind: a new row (append-only); the latest wins.
    r = await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)
    assert r.json()["decision"] == "DECLINED" and r.json()["publish_status"] == "NOT_REQUESTED"
    assert (await client.get("/api/v1/patient/order/abha", headers=patient)).json()["decision"] == "DECLINED"
    assert await count(owner_conn, "SELECT count(*) FROM abha_agreements WHERE order_id = :o", o=order_id) == 2
    # Audit: ids, the decision, (plan 05) the channel and (plan 06 review round 2, Q-1 — changed deliberately) the
    # question version only.
    detail = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = "
                                            "'abha.agreement_recorded' ORDER BY occurred_at"))).scalars().all()
    assert detail == [{"order_id": order_id, "decision": "AGREED", "channel": "ORDER_PHONE_LINK",
                       "question_version": "ABHA_Q1"},
                      {"order_id": order_id, "decision": "DECLINED", "channel": "ORDER_PHONE_LINK",
                       "question_version": "ABHA_Q1"}]


async def test_a_correction_of_an_agreed_order_queues_its_replacement(client, make_member_key, owner_conn):
    phone = "+919812300641"
    w, order_id = await _abha_order(client, make_member_key, owner_conn, phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    patient = await open_order(client, phone)
    await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=patient)
    fixed = await correct(client, H(w.near), order_id, rep["id"], tests=["CBC", "HBA1C", "LIPID"])
    reports = (await owner_conn.execute(text("SELECT payload->>'report_id' FROM outbox_events WHERE event_type = "
                                             "'abha.publish_requested' ORDER BY created_at"))).scalars().all()
    assert reports == [rep["id"], fixed["id"]]


async def test_abha_is_not_possible_without_the_labs_hfr_id_or_an_abha_number(client, make_member_key, owner_conn):
    phone = "+919812300651"
    w, order_id = await _abha_order(client, make_member_key, owner_conn, phone, hfr=None)
    await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    patient = await open_order(client, phone)
    ask = (await client.get("/api/v1/patient/order/abha", headers=patient)).json()
    assert (ask["can_add"], ask["reason"]) == (False, "LAB_HAS_NO_HFR_ID")
    assert "cannot be added to your ABHA record" in ask["message"]
    r = await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_NOT_POSSIBLE"
    phone2 = "+919812300652"
    w2, order2 = await _abha_order(client, make_member_key, owner_conn, phone2, abha=None)
    await add_report(client, H(w2.near), order2, ["CBC", "HBA1C", "LIPID"])
    ask = (await client.get("/api/v1/patient/order/abha", headers=await open_order(client, phone2))).json()
    assert (ask["can_add"], ask["reason"]) == (False, "NO_ABHA_NUMBER")
    assert await count(owner_conn, "SELECT count(*) FROM abha_agreements") == 0


async def test_the_publish_hook_takes_the_abdm_path_when_abdm_is_on(monkeypatch):
    """Plan 06 (ledger Ruling A9-1) replaces the plan-04B "fail loudly" stub: with ABDM on the handler hands the event
    to ``app.abdm.publish.on_publish_requested``; with it off, nothing happens."""
    import uuid

    from app.abdm import publish
    from app.config import get_settings
    from app.results.abha import publish_requested
    calls = []

    async def spy(session, order_id, report_id):
        calls.append((session, order_id, report_id))
    monkeypatch.setattr(publish, "on_publish_requested", spy)
    ids = {"order_id": str(uuid.uuid4()), "report_id": str(uuid.uuid4())}
    await publish_requested(object(), ids)
    assert calls == []
    monkeypatch.setattr(get_settings(), "ABDM_ENABLED", True)
    session = object()
    await publish_requested(session, ids)
    assert calls == [(session, uuid.UUID(ids["order_id"]), uuid.UUID(ids["report_id"]))]
