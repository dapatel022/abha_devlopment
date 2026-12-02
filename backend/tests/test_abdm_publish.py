"""Plan 06 task A9: publishing to ABHA — the policy (OD6-1..OD6-3), HIP-initiated linking, notify, the SMS link, the
gate re-checked at sending (P6-13), "no" after linking (OD6-7) and the patient's view (P6-31) — against the FAKE
gateway. Quiet period 0 unless stated."""

from __future__ import annotations

import asyncio

from sqlalchemy import text

from tests.abdm_helpers import (
    ABHA_ADDRESS,
    abdm_order,
    drain,
    ledger,
    linked_order,
    patient_answers,
    patient_verifies,
    ready_lab,
)
from tests.results_helpers import H, add_report, correct


async def _publications(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT root_report_id::text FROM abha_publications WHERE order_id = :o "
                                          "ORDER BY seq"), {"o": order_id})).scalars().all()


async def _cc(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT * FROM abdm_care_contexts WHERE order_id = :o"),
                                     {"o": order_id})).mappings().one_or_none()


async def _abha(client, patient):
    return (await client.get("/api/v1/patient/order/abha", headers=patient)).json()


async def test_agreed_verified_order_links_and_records_publication(client, make_member_key, owner_conn, fake_gateway):
    _w, order_id, rep, patient = await linked_order(client, make_member_key, owner_conn, "+919812309001")
    [token] = fake_gateway.received("GENERATE_LINK_TOKEN")
    assert token.body["abhaAddress"] == ABHA_ADDRESS and token.headers["X-HIP-ID"] == "IN2910000001"
    [link] = fake_gateway.received("LINK_CARE_CONTEXT")
    assert link.body["abhaAddress"] == ABHA_ADDRESS and link.headers["X-LINK-TOKEN"].startswith("fake-link-token-")
    [p] = link.body["patient"]
    assert p["hiType"] == "DiagnosticReport" and p["count"] == 1 and len(p["careContexts"]) == 1
    display = p["careContexts"][0]["display"]
    assert display.startswith("Lab report, LabA NET, ")
    for word in ("CBC", "HbA1c", "Lipid", "13.5", "Haem"):
        assert word.lower() not in display.lower()
    cc = await _cc(owner_conn, order_id)
    assert cc["state"] == "LINKED" and cc["reference"] == p["careContexts"][0]["referenceNumber"]
    assert await _publications(owner_conn, order_id) == [rep["id"]]
    view = await _abha(client, patient)
    assert view["publish_status"] == "ADDED"
    assert view["message"] == ("The results of this order were added to your ABHA record. Later corrections will be "
                               "added too.")


async def test_link_token_reused_for_second_order(client, make_member_key, owner_conn, fake_gateway):
    from tests.orders_helpers import body, key_headers, place
    from tests.test_patient_links import open_order
    w, _o, _r, _p = await linked_order(client, make_member_key, owner_conn, "+919812309011")
    phone = "+919812309012"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone,
                                                        abha_number="91-2345-6789-0123", abha_address=ABHA_ADDRESS))
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
    await add_report(client, H(w.near), o["id"], ["CBC", "HBA1C", "LIPID"])
    patient = await patient_answers(client, phone)
    await patient_verifies(client, patient)
    await drain()
    assert len(fake_gateway.received("GENERATE_LINK_TOKEN")) == 1
    assert len(fake_gateway.received("LINK_CARE_CONTEXT")) == 2
    assert (await _cc(owner_conn, o["id"]))["state"] == "LINKED"
    del open_order


async def test_correction_notifies_and_is_not_counted_again(client, make_member_key, owner_conn, fake_gateway):
    w, order_id, rep, _p = await linked_order(client, make_member_key, owner_conn, "+919812309021")
    await correct(client, H(w.near), order_id, rep["id"], tests=["CBC", "HBA1C", "LIPID"])
    await drain()
    [notify] = fake_gateway.received("CONTEXT_NOTIFY")
    cc = await _cc(owner_conn, order_id)
    assert notify.body["notification"]["careContextReference"] == cc["reference"]
    assert notify.body["notification"]["patient"]["id"] == ABHA_ADDRESS
    [row] = await ledger(owner_conn, "CONTEXT_NOTIFY")
    assert row["status"] == "ANSWERED"
    assert await _publications(owner_conn, order_id) == [rep["id"]]
    kinds = (await owner_conn.execute(text("SELECT kind FROM abdm_care_context_events WHERE care_context_id = :c "
                                           "ORDER BY seq"), {"c": cc["id"]})).scalars().all()
    assert kinds == ["LINK_REQUESTED", "LINKED", "NOTIFIED"]


async def test_new_partial_report_counts_its_own_chain(client, make_member_key, owner_conn, fake_gateway):
    w, order_id, rep, _p = await linked_order(client, make_member_key, owner_conn, "+919812309031", tests=("CBC",))
    second = await add_report(client, H(w.near), order_id, ["HBA1C", "LIPID"])
    await drain()
    assert len(fake_gateway.received("CONTEXT_NOTIFY")) == 1
    assert await _publications(owner_conn, order_id) == [rep["id"], second["id"]]


async def test_decline_between_queue_and_send_drops_row(client, make_member_key, owner_conn, fake_gateway):
    import app.outbox.handlers  # noqa: F401
    from app.abdm import dispatcher, inbox
    from app.outbox.worker import run_once
    phone = "+919812309041"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone)
    await patient_verifies(client, patient)
    while await run_once():
        pass
    await dispatcher.run_once()           # the token
    await inbox.run_once()                # its callback (queues the publish again)
    while await run_once():
        pass
    [link] = await ledger(owner_conn, "LINK_CARE_CONTEXT")
    assert link["status"] == "QUEUED"
    r = await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)
    assert r.status_code == 200
    await drain()
    [link] = await ledger(owner_conn, "LINK_CARE_CONTEXT")
    assert link["status"] == "DROPPED_BY_GATE"
    assert fake_gateway.received("LINK_CARE_CONTEXT") == []
    assert await _publications(owner_conn, order_id) == []


async def test_withdrawn_before_send_never_linked(client, make_member_key, owner_conn, fake_gateway):
    import app.outbox.handlers  # noqa: F401
    from app.abdm import dispatcher, inbox
    from app.outbox.worker import run_once
    phone = "+919812309051"
    w, order_id, rep = await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone)
    await patient_verifies(client, patient)
    while await run_once():
        pass
    await dispatcher.run_once()
    await inbox.run_once()
    while await run_once():
        pass
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{rep['id']}/withdraw",
                          json={"reason": "WRONG_FILE"}, headers=H(w.near))
    assert r.status_code == 200, r.text
    await drain()
    assert fake_gateway.received("LINK_CARE_CONTEXT") == []
    assert (await ledger(owner_conn, "LINK_CARE_CONTEXT"))[0]["status"] == "DROPPED_BY_GATE"
    assert await _publications(owner_conn, order_id) == []


async def test_unverified_abha_waits_and_sms_after_agreement(client, make_member_key, owner_conn, fake_gateway):
    phone = "+919812309061"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone,
                                         patient_over={"birth_date": "1984-05-01", "age_years": None})
    patient = await patient_answers(client, phone)
    await drain()
    view = await _abha(client, patient)
    assert view["publish_status"] == "WAITING_FOR_ABHA_CHECK"
    assert view["message"] == ("Thank you. Before the results of this order are added, please confirm your ABHA: ABDM "
                               "will send a code to the mobile number registered with your ABHA.")
    [sms] = fake_gateway.received("SMS_NOTIFY")
    assert sms.body["notification"]["phoneNo"] == "9812309061"
    assert sms.body["notification"]["hip"] == {"id": "IN2910000001", "name": "LabA NET"}
    assert fake_gateway.received("GENERATE_LINK_TOKEN") == []
    await add_report(client, H(w.near), order_id, ["CBC"]) if False else None
    await correct(client, H(w.near), order_id, _rep["id"], tests=["CBC", "HBA1C", "LIPID"])
    await drain()
    assert len(fake_gateway.received("SMS_NOTIFY")) == 1                   # once per order
    [row] = await ledger(owner_conn, "SMS_NOTIFY")
    assert row["answer_status"] == "SUCCESS"


async def test_sms_policies(client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    from app.config import get_settings
    settings = get_settings()
    monkeypatch.setattr(settings, "ABDM_SMS_NOTIFY_POLICY", "OFF")
    phone = "+919812309071"
    await abdm_order(client, make_member_key, owner_conn, phone,
                                         patient_over={"birth_date": "1984-05-01", "age_years": None})
    await patient_answers(client, phone)
    await drain()
    assert fake_gateway.received("SMS_NOTIFY") == []
    monkeypatch.setattr(settings, "ABDM_SMS_NOTIFY_POLICY", "ALWAYS")
    await abdm_order(client, make_member_key, owner_conn, "+919812309072", hip="LabB NET",
                     patient_over={"birth_date": "1984-05-01", "age_years": None})   # no answer at all
    await drain()
    assert len(fake_gateway.received("SMS_NOTIFY")) == 1
    await abdm_order(client, make_member_key, owner_conn, "+919812309073", hip="LabC NET",
                     patient_over={"birth_date": "1984-05-01", "age_years": None})
    await patient_answers(client, "+919812309073", agree=False)
    await drain()
    assert len(fake_gateway.received("SMS_NOTIFY")) == 1


async def test_verification_requeues_waiting(client, make_member_key, owner_conn, fake_gateway):
    phone = "+919812309081"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone)
    await drain()
    assert fake_gateway.received("LINK_CARE_CONTEXT") == []
    await patient_verifies(client, patient)
    await drain()
    assert len(fake_gateway.received("LINK_CARE_CONTEXT")) == 1
    assert (await _cc(owner_conn, order_id))["state"] == "LINKED"


async def test_lab_not_ready_waits_then_requeued_by_readiness(client, make_member_key, owner_conn, fake_gateway,
                                                             operator_key):
    from tests.catalogue_helpers import OP
    phone = "+919812309091"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    await owner_conn.execute(text("UPDATE lab_abdm_profiles SET dpa_signed_on = NULL, dpa_reference = NULL"))
    patient = await patient_answers(client, phone)
    await patient_verifies(client, patient)
    await drain()
    view = await _abha(client, patient)
    assert view["publish_status"] == "WAITING_FOR_LAB"
    assert view["message"] == ("Thank you. This lab is not yet connected to ABHA. The results of this order will be "
                               "added when it is. Nothing has been sent yet.")
    assert fake_gateway.received("GENERATE_LINK_TOKEN") == []
    r = await client.put(f"/api/v1/admin/abdm/labs/{w.near.member_id}", json={
        "dpa_signed_on": "2026-11-20", "dpa_reference": "DPA-2026-002"}, headers=OP(operator_key))
    assert r.status_code == 200 and r.json()["ready"] is True
    await drain()
    assert (await _cc(owner_conn, order_id))["state"] == "LINKED"


async def test_quiet_period_delays_link(client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_LINK_QUIET_MINUTES", 60)
    phone = "+919812309101"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone)
    await patient_verifies(client, patient)
    await drain()
    assert await ledger(owner_conn, "GENERATE_LINK_TOKEN") == []
    left = (await owner_conn.execute(text("SELECT min(available_at - now()) FROM outbox_events WHERE event_type = "
                                          "'abha.publish_requested' AND status = 'PENDING'"))).scalar_one()
    assert 55 * 60 <= left.total_seconds() <= 60 * 60 + 5
    await owner_conn.execute(text("UPDATE order_reports SET created_at = created_at - interval '61 minutes' "
                                  "WHERE order_id = :o"), {"o": order_id})
    await owner_conn.execute(text("UPDATE outbox_events SET available_at = now() WHERE status = 'PENDING'"))
    await drain()
    assert (await _cc(owner_conn, order_id))["state"] == "LINKED"


async def test_adult_relative_needs_abha_holder_act(client, make_member_key, owner_conn, fake_gateway):
    from tests.family_helpers import fam_headers, family_body, family_world, place_family
    from tests.test_patient_links import open_order
    w = await family_world(client, make_member_key, owner_conn)
    await ready_lab(owner_conn, w.near.member_id)
    phone = "+919812309111"
    body = family_body("CHOSEN_IN_APP", w.near, relationship="SPOUSE", basis="ADULT_PATIENT_AGREED",
                       ref="spouse-1", phone=phone, name="Meena Test")   # round 3 (S-1): the ABHA is hers
    body["patient"].update(abha_number="91-2345-6789-0123", abha_address=ABHA_ADDRESS)
    order = await place_family(client, w.app, body)
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{order['id']}/{step}", headers=H(w.near))).status_code == 200
    await add_report(client, H(w.near), order["id"], ["CBC", "HBA1C", "LIPID"])
    r = await client.post(f"/api/v1/orders/{order['id']}/abha", json={"agree": True}, headers=fam_headers(w.app))
    assert r.status_code == 200, r.text
    patient = await open_order(client, phone)
    await patient_verifies(client, patient)                  # verified, but the holder did not answer
    await drain()
    assert fake_gateway.received("LINK_CARE_CONTEXT") == []
    # Review round 1 (P-6, changed deliberately): the ABHA is confirmed — what is missing is the person's OWN answer.
    assert (await _abha(client, patient))["publish_status"] == "WAITING_FOR_YOUR_ANSWER"
    await patient_verifies(client, patient, agree=True)      # the ABHA holder's own act
    await drain()
    assert (await _cc(owner_conn, order["id"]))["state"] == "LINKED"


async def test_auto_unless_declined_links_without_answer(client, make_member_key, owner_conn, fake_gateway,
                                                         monkeypatch):
    from app.config import get_settings
    from tests.test_patient_links import open_order
    monkeypatch.setattr(get_settings(), "ABDM_LINK_POLICY", "AUTO_UNLESS_DECLINED")
    phone = "+919812309121"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    await patient_verifies(client, await open_order(client, phone))           # verified, never asked
    await drain()
    assert (await _cc(owner_conn, order_id))["state"] == "LINKED"
    # Ruling A9-3: the database records a publication only after an AGREED answer (plan 07's rule); none here.
    assert await _publications(owner_conn, order_id) == []


async def test_auto_unless_declined_never_links_declined(client, make_member_key, owner_conn, fake_gateway,
                                                         monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_LINK_POLICY", "AUTO_UNLESS_DECLINED")
    phone = "+919812309131"
    _w, _order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone, agree=False)
    await patient_verifies(client, patient)
    await drain()
    assert fake_gateway.received("LINK_CARE_CONTEXT") == [] and fake_gateway.received("GENERATE_LINK_TOKEN") == []


async def test_no_after_link_stops_serving_and_notifying(client, make_member_key, owner_conn, fake_gateway):
    w, order_id, rep, patient = await linked_order(client, make_member_key, owner_conn, "+919812309141",
                                                   tests=("CBC",))
    r = await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)
    assert r.status_code == 200
    got = r.json()
    assert got["publish_status"] == "STOPPED_AFTER_ADDING"
    # Review round 1 (spec M-2, changed deliberately): a later "yes" resumes, and the ABHA app may keep listing it.
    assert got["message"] == ("We will not send the results of this order to anyone through ABHA unless you answer yes "
                              "again. Results already added stay in any ABHA app that has already fetched them, and "
                              "your ABHA app may keep listing them: ABDM gives us no way to remove them.")
    cc = await _cc(owner_conn, order_id)
    kinds = (await owner_conn.execute(text("SELECT kind FROM abdm_care_context_events WHERE care_context_id = :c "
                                           "ORDER BY seq"), {"c": cc["id"]})).scalars().all()
    assert kinds[-1] == "SERVING_STOPPED_DECLINED"
    await add_report(client, H(w.near), order_id, ["HBA1C", "LIPID"])
    await drain()
    assert fake_gateway.received("CONTEXT_NOTIFY") == []
    assert await _publications(owner_conn, order_id) == [rep["id"]]


async def test_publication_never_imports_billing_and_takes_order_lock_first(client, make_member_key, owner_conn,
                                                                            fake_gateway):
    from app.billing.plans import BILLING_LOCK
    phone = "+919812309151"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone)
    await patient_verifies(client, patient)
    await owner_conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": BILLING_LOCK})
    try:
        await asyncio.wait_for(drain(), 30)          # never waits for the billing lock
    finally:
        await owner_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": BILLING_LOCK})
    assert len(await _publications(owner_conn, order_id)) == 1


async def test_requeue_waiting_cli_audited_and_idempotent(client, make_member_key, owner_conn, fake_gateway):
    from tests.test_rotation import _cli
    phone = "+919812309161"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone)
    await patient_verifies(client, patient)
    await owner_conn.execute(text("UPDATE outbox_events SET status = 'DONE' WHERE event_type = "
                                  "'abha.publish_requested'"))   # as if they ran while ABDM was off
    for _ in range(2):
        done = _cli("abdm-requeue-waiting", "--actor", "ops:test")
        assert done.returncode == 0 and "queued\t1" in done.stdout, done.stdout + done.stderr[-500:]
        await drain()
    assert len(await _publications(owner_conn, order_id)) == 1
    audits = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'abdm.requeued_waiting'"))
              ).scalars().all()
    assert audits == [{"queued": 1}, {"queued": 1}]


async def test_switch_off_keeps_waiting_for_abdm(client, make_member_key, owner_conn):
    import app.outbox.handlers  # noqa: F401
    from app.outbox.worker import run_once
    phone = "+919812309171"
    _w, _order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone)
    while await run_once():
        pass
    assert (await owner_conn.execute(text("SELECT status FROM outbox_events WHERE event_type = "
                                          "'abha.publish_requested'"))).scalars().all() == ["DONE"]
    assert (await owner_conn.execute(text("SELECT count(*) FROM abdm_requests"))).scalar_one() == 0
    assert (await _abha(client, patient))["publish_status"] == "WAITING_FOR_ABDM"
