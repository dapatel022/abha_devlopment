"""Plan 06 review round 3 — what a SENDER may say and see about the patient's ABHA answer (fix list S-2, spec M-1, M-8).

- S-2: a clinic's or EHR's ``agree`` (any decision value) is refused 422 ``ABHA_DECISION_PATIENT_ONLY`` before anything
  happens — the code is not used up, nothing is recorded; OpenAPI says so. A sender may instead ask that the patient be
  asked (``ask_patient``): the patient gets their results link (where the ABHA question is) when the order has results.
- Spec M-8: a clinic and its EHR read the order's ABHA STATUS with ``GET /orders/{id}/abha`` — the masked identifiers,
  whether the ABHA is confirmed / linked, whether the patient has answered — never the answer itself; the PATCH and
  verify answers carry the same fields and no more.
- Spec M-1: a family app's answer records the APP's question version (``question_version``: a short allowed list,
  default FAMILY_APP_UNSPECIFIED), never our ABHA_Q1.

Each test was written BEFORE its fix and run on the code before it (round3-red.log)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from tests.abdm_helpers import abdm_order, patient_answers
from tests.test_patient_links import open_order


def _idem():
    return {"Idempotency-Key": f"r3s-{uuid.uuid4()}"}


async def _start(client, headers, order_id):
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                          headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["attempt_id"]


# ================================================================================================ S-2
@pytest.mark.parametrize("agree", [True, False])
async def test_s2_a_clinics_answer_is_refused_and_nothing_is_used_up(client, make_member_key, owner_conn, fake_gateway,
                                                                      agree):
    from tests.orders_helpers import key_headers
    phone = "+919812341001" if agree else "+919812341002"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    attempt = await _start(client, key_headers(w.clinic), order_id)
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/confirm",
                          json={"attempt_id": attempt, "otp": "123456", "agree": agree}, headers=key_headers(w.clinic))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ABHA_DECISION_PATIENT_ONLY", r.text
    assert "results link" in r.json()["detail"]["message"]
    assert (await owner_conn.execute(text("SELECT count(*) FROM abha_agreements WHERE order_id = :o"),
                                     {"o": order_id})).scalar_one() == 0
    assert (await owner_conn.execute(text("SELECT count(*) FROM audit_events WHERE subject_id = :o AND action = "
                                          "'abha.sender_statement_recorded'"), {"o": str(order_id)})).scalar_one() == 0
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/confirm", json={"attempt_id": attempt, "otp": "123456"},
                          headers=key_headers(w.clinic))
    assert r.status_code == 200, r.text                       # the refused request used nothing up


def test_s2_openapi_documents_the_refusal(client):
    from app.main import create_app
    schema = create_app().openapi()
    op = schema["paths"]["/api/v1/orders/{order_id}/abha/verify/confirm"]["post"]
    assert "ABHA_DECISION_PATIENT_ONLY" in op["description"]
    fields = schema["components"]["schemas"]["VerifyConfirmIn"]["properties"]
    assert "ABHA_DECISION_PATIENT_ONLY" in fields["agree"]["description"]
    assert "ask_patient" in fields


async def test_s2_a_sender_may_ask_that_the_patient_be_asked(client, make_member_key, owner_conn, fake_gateway):
    """S-2: ``ask_patient`` on an order with results → the patient gets a fresh results link (the ABHA question is on
    that page); the answer says so. Without results nothing is sent and the answer says that too."""
    from tests.orders_helpers import key_headers, messages_to
    phone = "+919812341003"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    before = [t for t, _b in await messages_to(phone)].count("RESULT_READY")
    attempt = await _start(client, key_headers(w.clinic), order_id)
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/confirm",
                          json={"attempt_id": attempt, "otp": "123456", "ask_patient": True},
                          headers=key_headers(w.clinic))
    assert r.status_code == 200, r.text
    assert r.json()["patient_asked"] is True
    assert [t for t, _b in await messages_to(phone)].count("RESULT_READY") == before + 1
    phone2 = "+919812341004"
    w2, order2, _r2 = await abdm_order(client, make_member_key, owner_conn, phone2, report=False, hip="LabB NET",
                                       hfr="IN2910000002")
    attempt = await _start(client, key_headers(w2.clinic), order2)
    r = await client.post(f"/api/v1/orders/{order2}/abha/verify/confirm",
                          json={"attempt_id": attempt, "otp": "123456", "ask_patient": True},
                          headers=key_headers(w2.clinic))
    assert r.status_code == 200 and r.json()["patient_asked"] is False, r.text


# ================================================================================================ spec M-8
async def test_m8_a_clinic_reads_the_abha_status_but_never_the_answer(client, make_member_key, owner_conn,
                                                                      fake_gateway):
    from tests.orders_helpers import key_headers
    phone = "+919812341011"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    r = await client.get(f"/api/v1/orders/{order_id}/abha", headers=key_headers(w.clinic))
    assert r.status_code == 200, r.text
    assert r.json()["patient_answered"] is False and r.json()["abha_binding"] == "NOT_CONFIRMED"
    await patient_answers(client, phone, agree=False)
    for out in (
            (await client.get(f"/api/v1/orders/{order_id}/abha", headers=key_headers(w.clinic))).json(),
            (await client.patch(f"/api/v1/orders/{order_id}/abha", json={"abha_number": "91-2345-6789-0123"},
                                headers={**key_headers(w.clinic), **_idem()})).json()):
        assert out["patient_answered"] is True
        assert out["decision"] is None and out["recorded_at"] is None and out["publish_status"] is None
        assert out["abha_mask"].endswith("0123")
        assert "You decide" not in out["message"]
    attempt = await _start(client, key_headers(w.clinic), order_id)
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/confirm", json={"attempt_id": attempt, "otp": "123456"},
                          headers=key_headers(w.clinic))
    assert r.status_code == 200, r.text
    view = r.json()["abha"]
    assert view["decision"] is None and view["patient_answered"] is True and view["abha_binding"] == "CONFIRMED"


# ================================================================================================ spec M-1
@pytest.mark.parametrize("sent, stored", [(None, "FAMILY_APP_UNSPECIFIED"), ("FAMILY_APP_ABHA_Q1", "FAMILY_APP_ABHA_Q1")])
async def test_m1_a_family_apps_answer_records_the_apps_question_version(client, make_member_key, owner_conn,
                                                                         fake_gateway, sent, stored):
    from tests.abdm_helpers import ready_lab
    from tests.family_helpers import fam_headers, family_body, family_world, place_family
    from tests.results_helpers import H, add_report
    w = await family_world(client, make_member_key, owner_conn)
    await ready_lab(owner_conn, w.near.member_id)
    phone = "+919812341021" if sent is None else "+919812341022"
    order = await place_family(client, w.app, family_body("CHOSEN_IN_APP", w.near, phone=phone,
                                                          ref=f"self-{uuid.uuid4().hex[:6]}"))
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{order['id']}/{step}", headers=H(w.near))).status_code == 200
    await add_report(client, H(w.near), order["id"], ["CBC"])
    p = await client.patch(f"/api/v1/orders/{order['id']}/abha", json={"abha_number": "91-2345-6789-0123"},
                           headers={**fam_headers(w.app), **_idem()})
    assert p.status_code == 200, p.text
    bad = await client.post(f"/api/v1/orders/{order['id']}/abha", json={"agree": True, "question_version": "ABHA_Q1"},
                            headers=fam_headers(w.app))
    assert bad.status_code == 422, bad.text
    body = {"agree": True, **({"question_version": sent} if sent else {})}
    r = await client.post(f"/api/v1/orders/{order['id']}/abha", json=body, headers=fam_headers(w.app))
    assert r.status_code == 200, r.text
    assert (await owner_conn.execute(text("SELECT question_version FROM abha_agreements WHERE order_id = :o"),
                                     {"o": order["id"]})).scalars().all() == [stored]


async def test_m1_the_patients_own_route_never_takes_a_question_version(client, make_member_key, owner_conn,
                                                                        fake_gateway):
    phone = "+919812341031"
    await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/abha", json={"agree": True, "question_version": "FAMILY_APP_ABHA_Q1"},
                          headers=patient)
    assert r.status_code == 422, r.text
