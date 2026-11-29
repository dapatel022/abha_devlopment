"""Plan 06 review round 1 — publishing, verification and the lab's ABHA identity (fix list P-2, P-3, P-5, P-6, P-7, P-20,
data P01/G03/V04/M-4, spec M-2/M-3/M-4, security minors: the ABHA address shape, one per-ABHA code budget).

Each test was written BEFORE its fix and seen to fail on the code before it (round1-red.log); the few that passed are
missing-test findings, each proven by a killed mutation."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.abdm_helpers import (
    ABHA_ADDRESS,
    HFR_A,
    abdm_order,
    drain,
    insert_callback,
    lab_with_hfr,
    ledger,
    linked_order,
    patient_answers,
    patient_verifies,
)
from tests.results_helpers import H, add_report, correct


async def _abha(client, patient):
    r = await client.get("/api/v1/patient/order/abha", headers=patient)
    assert r.status_code == 200, r.text
    return r.json()


async def _channels(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT channel::text FROM abha_agreements WHERE order_id = :o ORDER BY "
                                          "seq"), {"o": order_id})).scalars().all()


async def _adult_relative_order(client, make_member_key, owner_conn, phone, *, address=None):
    """A family app's SPOUSE order at a ready lab, reported; the APP has said yes; nobody else acted yet."""
    from tests.abdm_helpers import ready_lab
    from tests.family_helpers import fam_headers, family_body, family_world, place_family
    w = await family_world(client, make_member_key, owner_conn)
    await ready_lab(owner_conn, w.near.member_id)
    body = family_body("CHOSEN_IN_APP", w.near, relationship="SPOUSE", basis="ADULT_PATIENT_AGREED",
                       ref="spouse-1", phone=phone, birth_date="1984-05-01", age=None, name="Meena Test")
    body["patient"]["abha_number"] = "91-2345-6789-0123"
    if address:
        body["patient"]["abha_address"] = address
    order = await place_family(client, w.app, body)
    for s in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{order['id']}/{s}", headers=H(w.near))).status_code == 200
    await add_report(client, H(w.near), order["id"], ["CBC", "HBA1C", "LIPID"])
    r = await client.post(f"/api/v1/orders/{order['id']}/abha", json={"agree": True}, headers=fam_headers(w.app))
    assert r.status_code == 200, r.text
    return w, order["id"]


# ================================================================================================ P-2
async def test_an_apps_yes_alone_never_sends_abdms_sms_for_an_adult_relative(client, make_member_key, owner_conn,
                                                                             fake_gateway):
    """P-2 / spec I-3 / security I-5: the SMS link asks the shared gate's agreement question."""
    from tests.test_patient_links import open_order
    phone = "+919812322001"
    _w, _order_id = await _adult_relative_order(client, make_member_key, owner_conn, phone)
    await drain()
    assert fake_gateway.received("SMS_NOTIFY") == []
    patient = await open_order(client, phone)
    assert (await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=patient)).status_code == 200
    await drain()
    assert len(fake_gateway.received("SMS_NOTIFY")) == 1


# ================================================================================================ P-3
async def test_a_family_apps_agree_with_the_code_never_counts_for_an_adult_relative(client, make_member_key,
                                                                                    owner_conn, fake_gateway):
    """P-3 / security I-6: the app's sender verification records IDENTITY (the M1 code) and the APP's answer — never
    the ABHA holder's — so nothing is linked."""
    from tests.family_helpers import fam_headers
    w, order_id = await _adult_relative_order(client, make_member_key, owner_conn, "+919812322011")
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                          headers=fam_headers(w.app))
    assert r.status_code == 200, r.text
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/confirm", json={
        "attempt_id": r.json()["attempt_id"], "otp": "123456", "agree": True}, headers=fam_headers(w.app))
    assert r.status_code == 200, r.text
    await drain()
    methods = (await owner_conn.execute(text("SELECT method::text FROM abha_verifications WHERE order_id = :o"),
                                        {"o": order_id})).scalars().all()
    assert methods == ["M1_ABHA_NUMBER_OTP"]
    assert "ABHA_HOLDER_OTP" not in await _channels(owner_conn, order_id)
    assert fake_gateway.received("LINK_CARE_CONTEXT") == []


async def test_a_clinic_senders_agree_with_the_code_is_the_clinics_answer_and_counts(client, make_member_key,
                                                                                     owner_conn, fake_gateway):
    """P-3 (owner Q1, as recommended): on a CLINIC order the clinic's "agree" sent with the M1 code counts as the yes
    (the per-order rule, OD6-1) — recorded on the CLINIC channel, never as the ABHA holder's own act."""
    from tests.orders_helpers import key_headers
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, "+919812322021")
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                          headers=key_headers(w.clinic))
    assert r.status_code == 200, r.text
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/confirm", json={
        "attempt_id": r.json()["attempt_id"], "otp": "123456", "agree": True}, headers=key_headers(w.clinic))
    assert r.status_code == 200, r.text
    await drain()
    assert await _channels(owner_conn, order_id) == ["CLINIC"]
    state = (await owner_conn.execute(text("SELECT state::text FROM abdm_care_contexts WHERE order_id = :o"),
                                      {"o": order_id})).scalar_one()
    assert state == "LINKED"


# ================================================================================================ P-5
async def test_one_approved_lab_per_hfr_id_in_the_database(make_member_key, owner_conn):
    from tests.catalogue_helpers import receivable_lab
    a = await receivable_lab(make_member_key, owner_conn, "HFR Lab A – TEST ONLY")
    b = await receivable_lab(make_member_key, owner_conn, "HFR Lab B – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET hfr_id = :h WHERE id = :m"), {"h": HFR_A, "m": a.member_id})
    with pytest.raises(IntegrityError, match="uq_members_lab_hfr_id"):
        await owner_conn.execute(text("UPDATE members SET hfr_id = :h WHERE id = :m"), {"h": HFR_A, "m": b.member_id})


async def test_the_operator_cannot_approve_a_second_lab_with_the_same_hfr_id(client, make_member_key, owner_conn,
                                                                            operator_key):
    """P-5: approving a held HFR id another approved lab already holds → 409 HFR_ID_IN_USE; the held value waits."""
    from tests.catalogue_helpers import OP
    from tests.orders_helpers import world
    from tests.test_verification_eligibility import decide
    first = await world(client, make_member_key, owner_conn)
    await lab_with_hfr(owner_conn, first.near.member_id, HFR_A)
    second = await world(client, make_member_key, owner_conn)
    r = await client.patch("/api/v1/members/me", json={"hfr_id": HFR_A}, headers=H(second.near))
    assert r.status_code == 200 and r.json()["pending_changes"] == {"hfr_id": HFR_A}, r.text
    evidence = (await client.post(f"/api/v1/admin/members/{second.near.member_id}/evidence", json={
        "kind": "OTHER", "document_name": "x.pdf", "content_type": "application/pdf", "size_bytes": 10},
        headers=OP(operator_key))).json()
    r = await decide(client, operator_key, second.near.member_id, evidence_ids=[evidence["id"]])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "HFR_ID_IN_USE", r.text
    held = (await owner_conn.execute(text("SELECT hfr_id, pending_changes FROM members WHERE id = :m"),
                                     {"m": second.near.member_id})).one()
    assert held == (None, {"hfr_id": HFR_A})


# ================================================================================================ P-6
async def test_a_verified_adult_relative_is_told_their_answer_is_needed(client, make_member_key, owner_conn,
                                                                        fake_gateway):
    """P-6 / spec I-7: confirmed ABHA, but only the app said yes → WAITING_FOR_YOUR_ANSWER, never "confirm your ABHA"."""
    from tests.test_patient_links import open_order
    phone = "+919812322031"
    _w, _order_id = await _adult_relative_order(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    await patient_verifies(client, patient)
    await drain()
    view = await _abha(client, patient)
    assert view["publish_status"] == "WAITING_FOR_YOUR_ANSWER"
    assert "confirm your ABHA" not in view["message"] and "answer" in view["message"]


# ================================================================================================ P-7
async def test_the_lab_is_told_what_reaches_the_patients_abha(client):
    """P-7 / spec I-8: the lab's API says the conclusion and pathologist reach the patient's ABHA app, and the withdraw
    route no longer says "never published to ABHA"."""
    schema = (await client.get("/api/v1/openapi.json")).json()
    defs = schema["components"]["schemas"]
    for model in ("ReportIn", "CorrectionIn"):
        props = defs[model]["properties"]
        assert "ABHA" in props["conclusion"].get("description", ""), model
        assert "ABHA" in props["interpreter"].get("description", ""), model
    withdraw = schema["paths"]["/api/v1/lab/orders/{order_id}/reports/{report_id}/withdraw"]["post"]["description"]
    assert "never published to ABHA" not in withdraw and "linked" in withdraw


async def test_required_structured_reports_only_ask_for_inputs_a_structured_record_uses(client, make_member_key,
                                                                                         owner_conn, monkeypatch):
    """P-7: under ABDM_STRUCTURED_REPORTS=REQUIRED a report covering several tests goes PDF-only (A6-2), so the
    pathologist and conclusion are not demanded for it; a single-test report still needs them."""
    from app.config import get_settings
    from tests.results_helpers import at_sample
    monkeypatch.setattr(get_settings(), "ABDM_STRUCTURED_REPORTS", "REQUIRED")
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone="+919812322041")
    await lab_with_hfr(owner_conn, w.near.member_id, HFR_A)
    single = await add_report(client, H(w.near), order_id, ["HBA1C"], expect=422)
    assert single["detail"]["code"] == "INTERPRETER_REQUIRED"
    await add_report(client, H(w.near), order_id, ["CBC", "LIPID"])          # several tests: PDF-only, accepted


# ================================================================================================ P-20
def test_auto_unless_declined_is_refused_outside_local_and_test(monkeypatch):
    """P-20 (product rule 8): linking unless the patient declined is opt-out, not consent — refused at start outside
    local/test until the owner and a lawyer decide."""
    from pydantic import ValidationError

    from tests.test_abdm_callback_tokens import _settings
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    with pytest.raises(ValidationError, match="AUTO_UNLESS_DECLINED"):
        _settings(ENVIRONMENT="production", ABDM_LINK_POLICY="AUTO_UNLESS_DECLINED")
    _settings(ENVIRONMENT="test", ABDM_LINK_POLICY="AUTO_UNLESS_DECLINED")


# ================================================================================================ data P01 / G03 / M-4
async def test_the_quiet_period_is_rechecked_when_a_notify_is_sent(client, make_member_key, owner_conn,
                                                                   fake_gateway, monkeypatch):
    """Data P01: a CONTEXT_NOTIFY queued for a new report is re-checked AT SENDING; inside the quiet period it is not
    sent, and the publish is queued again for after it."""
    from app.abdm import dispatcher
    from app.config import get_settings
    from app.outbox.worker import run_once
    w, order_id, _rep, _p = await linked_order(client, make_member_key, owner_conn, "+919812322051", tests=("CBC",))
    await add_report(client, H(w.near), order_id, ["HBA1C", "LIPID"])
    for _ in range(5):
        await run_once()
    [notify] = await ledger(owner_conn, "CONTEXT_NOTIFY")
    assert notify["status"] == "QUEUED"
    monkeypatch.setattr(get_settings(), "ABDM_LINK_QUIET_MINUTES", 60)
    await dispatcher.run_once()
    [notify] = await ledger(owner_conn, "CONTEXT_NOTIFY")
    assert notify["status"] == "DROPPED_BY_GATE" and fake_gateway.received("CONTEXT_NOTIFY") == []
    waits = (await owner_conn.execute(text(
        "SELECT count(*) FROM outbox_events WHERE event_type = 'abha.publish_requested' AND status = 'PENDING' "
        "AND available_at > now() + interval '50 minutes'"))).scalar_one()
    assert waits >= 1


async def test_a_phone_code_through_discovery_never_binds_an_order(client, make_member_key, owner_conn,
                                                                   fake_gateway):
    """Data G03 / C-11's central rule, directly: an agreed order whose only verification is a DISCOVERY_LINK (a phone
    OTP) is never published."""
    phone = "+919812322061"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    await patient_answers(client, phone)
    await drain()
    from tests.abdm_helpers import protected
    a = protected(ABHA_ADDRESS, "abha_address")
    callback = await insert_callback(owner_conn, kind="LINK_CONFIRM", status="DONE")
    await owner_conn.execute(text(
        "INSERT INTO abha_verifications (order_id, method, abha_address_digest, abha_address_encrypted, "
        "abha_address_mask, callback_id, hmac_key_fp, enc_key_fp) VALUES (:o, 'DISCOVERY_LINK', :d, :e, "
        "'m*********@sbx', :c, :hf, :ef)"),
        {"o": order_id, "d": a["digest"], "e": a["encrypted"], "c": callback, "hf": a["hf"], "ef": a["ef"]})
    from app.abdm.publish import requeue_waiting
    from app.db import SessionLocal
    async with SessionLocal() as s, s.begin():
        await requeue_waiting(s, order_id=order_id)
    await drain()
    assert fake_gateway.received("GENERATE_LINK_TOKEN") == [] and fake_gateway.received("LINK_CARE_CONTEXT") == []


async def test_a_restored_version_is_announced(client, make_member_key, owner_conn, fake_gateway):
    """Data M-4 (Ruling A9-7): a withdrawal that RESTORES the previous version announces it (a new notify)."""
    w, order_id, rep, _p = await linked_order(client, make_member_key, owner_conn, "+919812322071")
    second = await correct(client, H(w.near), order_id, rep["id"], tests=["CBC", "HBA1C", "LIPID"])
    await drain()
    assert len(fake_gateway.received("CONTEXT_NOTIFY")) == 1
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{second['id']}/withdraw",
                          json={"reason": "WRONG_FILE"}, headers=H(w.near))
    assert r.status_code == 200, r.text
    await drain()
    assert len(fake_gateway.received("CONTEXT_NOTIFY")) == 2


# ================================================================================================ spec minors
async def test_after_the_only_linked_report_is_withdrawn_the_patient_is_told_so(client, make_member_key, owner_conn,
                                                                               fake_gateway):
    """Spec M-3: "were added" is no longer true once the lab withdrew the only linked report."""
    w, order_id, rep, patient = await linked_order(client, make_member_key, owner_conn, "+919812322081")
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{rep['id']}/withdraw",
                          json={"reason": "WRONG_FILE"}, headers=H(w.near))
    assert r.status_code == 200, r.text
    await drain()
    view = await _abha(client, patient)
    assert view["publish_status"] == "WITHDRAWN_BY_LAB"
    assert "withdrew" in view["message"]


async def test_a_no_after_adding_says_a_later_yes_resumes(client, make_member_key, owner_conn, fake_gateway):
    """Spec M-2 (OD6-7 wording): the patient can change the answer again, and the ABHA app may keep listing it."""
    _w, _o, _rep, patient = await linked_order(client, make_member_key, owner_conn, "+919812322091")
    assert (await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)).status_code == 200
    view = await _abha(client, patient)
    assert view["publish_status"] == "STOPPED_AFTER_ADDING"
    assert "yes again" in view["message"] and "list" in view["message"]


async def test_patient_errors_say_what_to_do_next(client, make_member_key, owner_conn, fake_gateway):
    """Spec M-4: ABHA_DIFFERS and ABHA_NOT_ON_ORDER tell the patient whom to ask; the "not possible" texts say
    "them" for results."""
    from app.abdm.verification import _differs
    from app.results.abha import _NOT_POSSIBLE
    assert "ask" in _differs().message.lower()
    phone = "+919812322101"
    await abdm_order(client, make_member_key, owner_conn, phone, number=None)
    patient = await patient_answers(client, phone)
    r = await client.post("/api/v1/patient/order/abha/verify/start", json={"method": "ABHA_NUMBER"}, headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_NOT_ON_ORDER"
    assert "ask" in r.json()["detail"]["message"].lower()
    for text_ in _NOT_POSSIBLE.values():
        assert "download them" in text_


# ================================================================================================ security minors
@pytest.mark.parametrize("address", ["234567890124@abdm", "123456789012345@sbx"])
async def test_an_aadhaar_shaped_abha_address_is_refused(client, make_member_key, owner_conn, address):
    """Security minor M-9 (product rule 7): a local part of 12 digits, or any all-digit one of 12 or more, is refused."""
    from tests.orders_helpers import body, key_headers, place, world
    w = await world(client, make_member_key, owner_conn)
    r = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                        abha_address=address), expect=422)
    assert "abha_address" in str(r)


async def test_the_number_and_address_routes_share_one_per_abha_budget(client, make_member_key, owner_conn,
                                                                       fake_gateway):
    """Security minor M-8 / data M-3: both identify the same person — 3 codes through the number on one order and 2
    through the address on another use the patient's 5 a day for that ABHA."""
    first, second = "+919812322111", "+919812322112"
    await abdm_order(client, make_member_key, owner_conn, first)
    p1 = await patient_answers(client, first)
    for _ in range(3):
        r = await client.post("/api/v1/patient/order/abha/verify/start", json={"method": "ABHA_NUMBER"}, headers=p1)
        assert r.status_code == 200, r.text
    await abdm_order(client, make_member_key, owner_conn, second, hip="LabB NET", hfr="IN2910000002")
    p2 = await patient_answers(client, second)
    for _ in range(2):
        r = await client.post("/api/v1/patient/order/abha/verify/start", json={"method": "ABHA_ADDRESS"}, headers=p2)
        assert r.status_code == 200, r.text
    r = await client.post("/api/v1/patient/order/abha/verify/start", json={"method": "ABHA_NUMBER"}, headers=p2)
    assert r.status_code == 429 and r.json()["detail"]["code"] == "TOO_MANY_ABHA_CODES"


async def test_two_concurrent_code_requests_never_pass_one_budget_twice(client, make_member_key, owner_conn,
                                                                        fake_gateway, monkeypatch):
    """Data V04: the budget is counted under the per-order and per-ABHA locks — two concurrent requests at the last
    allowed code send ONE."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABHA_VERIFY_OTP_PER_ORDER_PER_DAY", 1)
    phone = "+919812322121"
    await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone)
    results = await asyncio.gather(*[client.post("/api/v1/patient/order/abha/verify/start",
                                                 json={"method": "ABHA_NUMBER"}, headers=patient) for _ in range(2)])
    assert sorted(r.status_code for r in results) == [200, 429]
    assert len(fake_gateway.received("ABHA_LOGIN_OTP")) == 1
