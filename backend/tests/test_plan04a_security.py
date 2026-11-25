"""Plan 04A security fixes (automated commit review) and the live-check finding (httpx logged webhook URLs)."""

import asyncio
import logging
import re

from sqlalchemy import text

from tests.orders_helpers import H, approved_app, authorise, body, key_headers, messages_to, place, world
from tests.test_patient_links import open_order
from tests.test_webhooks import Receiver, drain, new_secret, set_webhook


async def _ehr_order(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    await authorise(owner_conn, w.clinic.member_id, ehr.member_id)
    o = await place(client, key_headers(ehr), {**body(w.doctor_id, phone="+919812300401"),
                                               "clinic_id": str(w.clinic.member_id)})
    return w, ehr, o


async def _revoke(owner_conn, clinic_id, app_id):
    await owner_conn.execute(text("UPDATE app_authorisations SET revoked_at = now(), revoked_by = 'ops:test' "
                                  "WHERE clinic_member_id = :c AND app_member_id = :a"), {"c": clinic_id, "a": app_id})


# ------------------------------------------------------------------ finding 1: a de-authorised app loses the orders
async def test_an_app_loses_its_orders_when_the_clinic_revokes_it(client, make_member_key, owner_conn):
    w, ehr, o = await _ehr_order(client, make_member_key, owner_conn)
    assert (await client.get(f"/api/v1/orders/{o['id']}", headers=H(ehr))).status_code == 200
    await _revoke(owner_conn, w.clinic.member_id, ehr.member_id)
    assert (await client.get(f"/api/v1/orders/{o['id']}", headers=H(ehr))).status_code == 404
    assert (await client.get("/api/v1/orders", headers=H(ehr))).json()["items"] == []
    r = await client.post(f"/api/v1/orders/{o['id']}/cancel", json={}, headers=key_headers(ehr))
    assert r.status_code == 404
    # The clinic still sees and runs its order.
    assert (await client.get(f"/api/v1/orders/{o['id']}", headers=H(w.clinic))).status_code == 200


async def test_no_webhook_is_queued_or_sent_to_a_de_authorised_app(client, make_member_key, owner_conn):
    w, ehr, o = await _ehr_order(client, make_member_key, owner_conn)
    async with Receiver() as hook:
        await set_webhook(owner_conn, ehr.member_id, hook.url)
        await new_secret(client, ehr)
        patient = await open_order(client, "+919812300401")
        await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.near.member_id)}, headers=patient)
        # Queued while authorised …
        assert (await owner_conn.execute(text("SELECT count(*) FROM webhook_deliveries WHERE member_id = :a"),
                                         {"a": ehr.member_id})).scalar_one() == 1
        await _revoke(owner_conn, w.clinic.member_id, ehr.member_id)
        await drain(0.6)
        # … but not sent after the revocation, and nothing new is queued.
        assert hook.requests == []
        await client.post(f"/api/v1/lab/orders/{o['id']}/accept", headers=H(w.near))
    rows = (await owner_conn.execute(text("SELECT status, last_error FROM webhook_deliveries WHERE member_id = :a"),
                                     {"a": ehr.member_id})).all()
    assert [tuple(r) for r in rows] == [("FAILED", "NOT_AUTHORISED")]


# ------------------------------------------------------------------ findings 2–3: code redemption is not an oracle
async def _code(client, make_member_key, owner_conn, phone):
    w = await world(client, make_member_key, owner_conn)
    await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    patient = await open_order(client, phone)
    return w, (await client.post("/api/v1/patient/order/decide-later", headers=patient)).json()["order_code"]


async def test_every_redemption_counts_and_all_failures_look_the_same(client, make_member_key, owner_conn,
                                                                      monkeypatch):
    from app.config import get_settings
    w, code = await _code(client, make_member_key, owner_conn, "+919812300411")
    r = await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(w.far))
    challenge = r.json()["challenge_id"]
    otp = re.search(r"\b(\d{6})\b", [b for t, b in await messages_to("+919812300411") if t == "OTP"][-1]).group(1)
    wrong_otp = f"{(int(otp) + 1) % 1_000_000:06d}"
    answers = []
    for typed, the_otp, ch in (("ZZZZ-ZZZZ", otp, challenge),        # unknown code
                               (code, wrong_otp, challenge),          # wrong OTP
                               (code, otp, "00000000-0000-0000-0000-000000000000")):  # unknown challenge
        r = await client.post("/api/v1/lab/order-codes/redeem", json={"code": typed, "challenge_id": ch,
                                                                        "otp": the_otp}, headers=H(w.far))
        answers.append((r.status_code, r.json()["detail"]["code"], r.json()["detail"]["message"]))
    # Found but ineligible: the lab stopped offering a test after the OTP was sent.
    await client.post("/api/v1/members/me/tests/LIPID/withdraw", headers=H(w.far))
    r = await client.post("/api/v1/lab/order-codes/redeem", json={"code": code, "challenge_id": challenge,
                                                                    "otp": otp}, headers=H(w.far))
    answers.append((r.status_code, r.json()["detail"]["code"], r.json()["detail"]["message"]))
    assert len(set(answers)) == 1 and answers[0][0] == 401, answers
    # 1 lookup + 4 redemptions, every one counted — even those that ended in an error.
    attempts = (await owner_conn.execute(text("SELECT count(*) FROM order_code_attempts WHERE lab_member_id = :l"),
                                         {"l": w.far.member_id})).scalar_one()
    assert attempts == 5
    monkeypatch.setattr(get_settings(), "ORDER_CODE_REQUESTS_PER_LAB_PER_HOUR", 5)
    r = await client.post("/api/v1/lab/order-codes/redeem", json={"code": code, "challenge_id": challenge,
                                                                    "otp": otp}, headers=H(w.far))
    assert r.status_code == 429


async def test_a_lookup_that_errors_still_counts(client, make_member_key, owner_conn, monkeypatch):
    """Found-but-ineligible raises after counting: the count must survive the rolled-back request (fail closed)."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ORDER_CODE_REQUESTS_PER_LAB_PER_HOUR", 2)
    w, code = await _code(client, make_member_key, owner_conn, "+919812300421")
    await client.post("/api/v1/members/me/tests/LIPID/withdraw", headers=H(w.far))
    for _ in range(2):
        r = await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(w.far))
        assert r.status_code == 409
    r = await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(w.far))
    assert r.status_code == 429


async def test_one_code_cannot_be_tried_by_many_labs(client, make_member_key, owner_conn, monkeypatch):
    """A per-code window across all labs: colluding labs cannot spray the patient's phone with OTPs."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ORDER_CODE_ATTEMPTS_PER_CODE_PER_HOUR", 2)
    w, code = await _code(client, make_member_key, owner_conn, "+919812300431")
    for lab in (w.near, w.mid):
        await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(lab))
    r = await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(w.far))
    assert r.status_code == 429


# ------------------------------------------------------------------ live-check finding: library loggers
async def test_no_logger_at_all_records_a_webhook_url(client, make_member_key, owner_conn, caplog):
    from app.logging_setup import quiet_libraries
    w = await world(client, make_member_key, owner_conn)
    await new_secret(client, w.clinic)
    caplog.set_level(logging.INFO)  # the worker runs with the root logger at INFO (logging.basicConfig)
    quiet_libraries()               # what the worker and the API call at start
    async with Receiver() as hook:
        await set_webhook(owner_conn, w.clinic.member_id, hook.url)
        await place(client, key_headers(w.clinic), body(w.doctor_id))
        await drain(0.6)
        assert hook.requests
        port = hook.url.split(":")[2].split("/")[0]
    everything = "\n".join(r.getMessage() for r in caplog.records)
    assert f"127.0.0.1:{port}" not in everything and "/hook" not in everything
    assert asyncio  # keep import
