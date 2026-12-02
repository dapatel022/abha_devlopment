"""Plan 06 review round 2 — the ABHA on an order can be corrected, and every text points at a real step (fix list Q-5,
spec I-5 / M-4).

- The SENDER sets or corrects the order's ABHA number and/or address: ``PATCH /api/v1/orders/{order_id}/abha`` (its own
  order; a family app names the person, ``X-Actor-Id``; ``Idempotency-Key``; audited). Refused 409 ``ABHA_LOCKED`` once
  a care context of the order is linked (or being linked), or a verification has bound the order to a DIFFERENT ABHA.
- The PATIENT on an order sent with NO ABHA confirms their own ABHA through their order or results link: an M1 code to
  that ABHA's own mobile, and its verified details must be the order's patient's — that binds it.
- Texts: the patient is told to ask the clinic or app, or to confirm their own ABHA on the page (when that is
  possible); the sender is told the route.

Each test was written BEFORE its fix and seen to fail on the code before it (round2-red.log)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.abdm_helpers import abdm_order, drain, linked_order, patient_answers
from tests.test_abdm_discovery import BORN
from tests.test_patient_links import open_order


def _idem():
    return {"Idempotency-Key": f"abha-fix-{uuid.uuid4()}"}


async def _patch(client, headers, order_id, payload):
    return await client.patch(f"/api/v1/orders/{order_id}/abha", json=payload, headers={**headers, **_idem()})


async def _audit(owner_conn, order_id):
    return (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'order.abha_corrected' AND subject_id = :o"),
        {"o": str(order_id)})).scalars().all()


# ================================================================================================ the sender
async def test_the_sender_corrects_the_abha_before_anything_is_linked(client, make_member_key, owner_conn,
                                                                     fake_gateway):
    """Q-5: one wrong digit typed by the clinic → corrected (200, audited, nothing about the ABHA in the audit); the
    patient's code check then succeeds against the corrected number."""
    from tests.abdm_helpers import patient_verifies
    from tests.orders_helpers import key_headers
    phone = "+919812335001"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number="91-2345-6789-0124",
                                         address=None)
    patient = await patient_answers(client, phone)
    r = await client.post("/api/v1/patient/order/abha/verify/start", json={"method": "ABHA_NUMBER"}, headers=patient)
    attempt = r.json()["attempt_id"]
    r = await client.post("/api/v1/patient/order/abha/verify/confirm", json={"attempt_id": attempt, "otp": "123456"},
                          headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_DIFFERS", r.text
    r = await _patch(client, key_headers(w.clinic), order_id, {"abha_number": "91-2345-6789-0123"})
    assert r.status_code == 200, r.text
    assert r.json()["abha_mask"].endswith("0123")
    [detail] = await _audit(owner_conn, order_id)
    assert detail == {"order_id": str(order_id), "number_changed": True, "address_changed": False}
    out = await patient_verifies(client, patient)
    assert out["verified"] is True
    await drain()
    assert (await owner_conn.execute(text("SELECT state::text FROM abdm_care_contexts WHERE order_id = :o"),
                                     {"o": order_id})).scalar_one() == "LINKED"


async def test_the_abha_cannot_be_changed_once_linked(client, make_member_key, owner_conn, fake_gateway, db_session):
    """Q-5: a linked order's ABHA is never changed — by the route (409) or by the service role directly."""
    from tests.orders_helpers import key_headers
    w, order_id, _rep, _p = await linked_order(client, make_member_key, owner_conn, "+919812335011")
    r = await _patch(client, key_headers(w.clinic), order_id, {"abha_number": "91-1111-2222-3333"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_LOCKED", r.text
    assert await _audit(owner_conn, order_id) == []
    from app.security import crypto
    nested = await db_session.begin_nested()
    with pytest.raises(DBAPIError):
        await db_session.execute(text("UPDATE orders SET abha_digest = :d WHERE id = :o"),
                                 {"d": crypto.lookup_digest("91111122223333", purpose="abha"), "o": order_id})
    await nested.rollback()


async def test_a_bound_abha_that_linked_nothing_can_be_replaced_by_the_sender(client, make_member_key, owner_conn,
                                                                              fake_gateway):
    """Q-5 as CHANGED by review round 3 (S-1 — this test changed deliberately; it asserted ABHA_LOCKED): the patient's
    code check bound the order but nothing is linked (the lab is not ready) — the sender may replace the ABHA; the old
    binding is released (audited) and the order's ABHA is no longer "verified" until the patient confirms the new one."""
    from tests.abdm_helpers import patient_verifies
    from tests.orders_helpers import key_headers
    phone = "+919812335021"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, ready=False)
    patient = await open_order(client, phone)
    await patient_verifies(client, patient)
    r = await _patch(client, key_headers(w.clinic), order_id, {"abha_address": "someone.else@sbx"})
    assert r.status_code == 200, r.text
    assert r.json()["abha_verified"] is False
    released = (await owner_conn.execute(text("SELECT count(*) FROM abha_binding_releases WHERE order_id = :o"),
                                         {"o": order_id})).scalar_one()
    assert released == 1


async def test_the_correction_route_follows_the_sibling_sender_rules(client, make_member_key, owner_conn,
                                                                     fake_gateway):
    """Q-5 (DONT-DO #100): a family app without X-Actor-Id is refused exactly as on verify/start; an Idempotency-Key
    is required; a replay answers the same."""
    from tests.family_helpers import family_body, family_world, place_family
    from tests.orders_helpers import key_headers
    w = await family_world(client, make_member_key, owner_conn)
    order = await place_family(client, w.app, family_body("CHOSEN_IN_APP", w.near, relationship="SELF", basis="SELF",
                                                          ref="member-1", phone="+919812335031"))
    no_actor = {"X-API-Key": w.app.raw}
    sibling = await client.post(f"/api/v1/orders/{order['id']}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                                headers=no_actor)
    r = await _patch(client, no_actor, order["id"], {"abha_number": "91-2345-6789-0123"})
    assert (r.status_code, r.json()["detail"]["code"]) == (sibling.status_code, sibling.json()["detail"]["code"])
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ACTOR_REQUIRED"
    actor = key_headers(w.app, actor="acct-holder-7")
    r = await client.patch(f"/api/v1/orders/{order['id']}/abha", json={"abha_number": "91-2345-6789-0123"},
                           headers=actor)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REQUIRED", r.text
    key = _idem()
    first = await client.patch(f"/api/v1/orders/{order['id']}/abha", json={"abha_number": "91-2345-6789-0123"},
                               headers={**actor, **key})
    again = await client.patch(f"/api/v1/orders/{order['id']}/abha", json={"abha_number": "91-2345-6789-0123"},
                               headers={**actor, **key})
    assert first.status_code == 200 and again.status_code == 200 and first.json() == again.json(), first.text
    assert len(await _audit(owner_conn, order["id"])) == 1
    r = await _patch(client, actor, order["id"], {})
    assert r.status_code == 422


# ================================================================================================ the patient
async def test_the_patient_confirms_their_own_abha_on_an_order_sent_without_one(client, make_member_key, owner_conn,
                                                                                fake_gateway):
    """Q-5: an order sent with no ABHA; the patient types their own ABHA number on their page, ABDM sends a code to
    that ABHA's own mobile, the confirmed ABHA binds the order and their yes links it."""
    phone = "+919812335041"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None, address=None,
                                          patient_over=BORN)
    patient = await open_order(client, phone)
    view = (await client.get("/api/v1/patient/order/abha", headers=patient)).json()
    assert view["reason"] == "NO_ABHA_NUMBER" and "confirm your own ABHA on this page" in view["message"]
    r = await client.post("/api/v1/patient/order/abha/verify/start",
                          json={"method": "ABHA_NUMBER", "abha_number": "91-2345-6789-0123"}, headers=patient)
    assert r.status_code == 200, r.text
    r = await client.post("/api/v1/patient/order/abha/verify/confirm",
                          json={"attempt_id": r.json()["attempt_id"], "otp": "123456", "agree": True}, headers=patient)
    assert r.status_code == 200, r.text
    assert r.json()["abha"]["can_add"] is True and r.json()["abha"]["decision"] == "AGREED"
    await drain()
    rows = (await owner_conn.execute(text("SELECT method::text FROM abha_verifications WHERE order_id = :o"),
                                     {"o": order_id})).scalars().all()
    assert rows == ["M1_ABHA_NUMBER_OTP"]
    assert (await owner_conn.execute(text("SELECT state::text FROM abdm_care_contexts WHERE order_id = :o"),
                                     {"o": order_id})).scalar_one() == "LINKED"


async def test_the_patient_cannot_replace_an_abha_the_order_carries(client, make_member_key, owner_conn,
                                                                    fake_gateway):
    """Q-5 (DONT-DO #31, #103): whoever holds the order's phone must not point a report that carries the patient's ABHA
    at their OWN ABHA — the sender corrects a wrong one."""
    phone = "+919812335051"
    await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/abha/verify/start",
                          json={"method": "ABHA_NUMBER", "abha_number": "91-1111-2222-3333"}, headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_ON_ORDER", r.text


async def test_a_sender_never_names_an_abha_in_the_code_request(client, make_member_key, owner_conn, fake_gateway):
    """Review C-7 stays for senders: an ABHA in the request is refused; the sender corrects the order instead."""
    from tests.orders_helpers import key_headers
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, "+919812335061", number=None,
                                         address=None)
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/start",
                          json={"method": "ABHA_NUMBER", "abha_number": "91-2345-6789-0123"},
                          headers=key_headers(w.clinic))
    assert r.status_code == 422 and "PATCH /api/v1/orders" in r.json()["detail"]["message"], r.text


async def test_an_abha_whose_details_are_not_the_patients_does_not_bind(client, make_member_key, owner_conn,
                                                                        fake_gateway):
    """Q-5 (DONT-DO #31): the ABHA the phone holder confirmed belongs to someone else (ABDM's gender differs from the
    order's patient) → nothing bound."""
    phone = "+919812335071"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None, address=None,
                                          patient_over=BORN)
    await fake_gateway.control.post("/_control/profile", json={"gender": "M", "firstName": "Ravi",
                                                                "lastName": "Holder"})
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/abha/verify/start",
                          json={"method": "ABHA_NUMBER", "abha_number": "91-2345-6789-0123"}, headers=patient)
    r = await client.post("/api/v1/patient/order/abha/verify/confirm",
                          json={"attempt_id": r.json()["attempt_id"], "otp": "123456"}, headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_PERSON_MISMATCH", r.text   # round 3 (S-1)
    assert (await owner_conn.execute(text("SELECT count(*) FROM abha_verifications WHERE order_id = :o"),
                                     {"o": order_id})).scalar_one() == 0


# ================================================================================================ texts (spec M-4)
async def test_every_text_names_a_real_next_step(client, make_member_key, owner_conn, fake_gateway):
    """Spec I-5 / M-4: the patient is never told to "ask the clinic to add it" with no way for the clinic to do so; the
    sender is told the route, never "ask the clinic or app that placed the order"."""
    from tests.orders_helpers import key_headers
    phone = "+919812335081"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None)
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/abha/verify/start", json={"method": "ABHA_NUMBER"}, headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_NOT_ON_ORDER"
    assert "ask the clinic or app" in r.json()["detail"]["message"]
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                          headers=key_headers(w.clinic))
    assert r.status_code == 409 and "PATCH /api/v1/orders/" in r.json()["detail"]["message"]
    assert "placed the order" not in r.json()["detail"]["message"]
    from app.abdm.verification import _differs
    assert "PATCH /api/v1/orders/" in _differs(sender=True).message
    assert "ask the clinic or app" in _differs(sender=False).message


@pytest.mark.parametrize("method, value", [("ABHA_ADDRESS", "meena.test@sbx"), ("ABHA_NUMBER", "91-2345-6789-0123")])
async def test_an_abha_the_patient_named_counts_against_that_abhas_budget(client, make_member_key, owner_conn,
                                                                          fake_gateway, monkeypatch, method, value):
    """D2-26 + Q-5: the per-ABHA code budget counts an earlier request that NAMED this ABHA (the patient's own, on an
    order sent without one) — a second order carrying that ABHA is then refused (one ABHA, one budget)."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABHA_VERIFY_PATIENT_OTP_PER_ABHA_PER_DAY", 1)
    named, carried = "+919812335091", "+919812335092"
    await abdm_order(client, make_member_key, owner_conn, named, number=None, address=None, patient_over=BORN)
    patient = await open_order(client, named)
    field = "abha_address" if method == "ABHA_ADDRESS" else "abha_number"
    r = await client.post("/api/v1/patient/order/abha/verify/start", json={"method": method, field: value},
                          headers=patient)
    assert r.status_code == 200, r.text
    kwargs = {"number": None, "address": value} if method == "ABHA_ADDRESS" else {"number": value, "address": None}
    await abdm_order(client, make_member_key, owner_conn, carried, hip="LabB NET", hfr="IN2910000002", **kwargs)
    other = await open_order(client, carried)
    r = await client.post("/api/v1/patient/order/abha/verify/start", json={"method": method}, headers=other)
    assert r.status_code == 429 and r.json()["detail"]["code"] == "TOO_MANY_ABHA_CODES", r.text
