"""Plan 06 task A7: the ABHA address on orders (P6-16) and ABHA verification through M1 against the FAKE gateway
(P6-7, P6-14, P6-15): an OTP to the ABHA's OWN mobile, never retried, never stored; the verified profile must match
every identifier the order carries."""

from __future__ import annotations

import logging

from sqlalchemy import text

from tests.abdm_helpers import ABHA_ADDRESS, ABHA_NUMBER, HFR_A, lab_with_hfr, ledger
from tests.orders_helpers import key_headers
from tests.results_helpers import H, add_report, at_sample
from tests.test_patient_links import open_order


async def _order(client, make_member_key, owner_conn, phone, *, number=ABHA_NUMBER, address=ABHA_ADDRESS,
                 report=True, **kw):
    patient = {"full_name": "Meena Test", "phone": phone, "age_years": 42, "sex": "FEMALE"}
    if number:
        patient["abha_number"] = number
    if address:
        patient["abha_address"] = address
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone, patient=patient, **kw)
    await lab_with_hfr(owner_conn, w.near.member_id, HFR_A)
    if report:
        await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    return w, order_id


async def _start(client, headers, method="ABHA_NUMBER", **body):
    return await client.post("/api/v1/patient/order/abha/verify/start", json={"method": method, **body},
                             headers=headers)


async def _confirm(client, headers, attempt_id, otp="123456", agree=None):
    body = {"attempt_id": attempt_id, "otp": otp, **({"agree": agree} if agree is not None else {})}
    return await client.post("/api/v1/patient/order/abha/verify/confirm", json=body, headers=headers)


async def test_order_accepts_and_protects_abha_address(client, make_member_key, owner_conn):
    from app.security import crypto
    w, order_id = await _order(client, make_member_key, owner_conn, "+919812307001", address=" Meena.Test@SBX ",
                               report=False)
    row = (await owner_conn.execute(text("SELECT abha_address_digest, abha_address_encrypted, abha_address_mask FROM "
                                         "orders WHERE id = :o"), {"o": order_id})).one()
    assert row.abha_address_digest == crypto.lookup_digest(ABHA_ADDRESS, purpose="abha_address")
    assert crypto.decrypt(row.abha_address_encrypted) == ABHA_ADDRESS and row.abha_address_mask == "m*********@sbx"
    got = (await client.get(f"/api/v1/orders/{order_id}", headers=key_headers(w.clinic))).json()
    assert got["patient"]["abha_address_mask"] == "m*********@sbx" and got["patient"]["abha_verified"] is False
    assert ABHA_ADDRESS not in str(got)
    # A bad shape is refused; an address that differs from the patient record's is a mismatch.
    from tests.orders_helpers import body, place
    bad = body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone="+919812307002", abha_address="meena@gmail.com")
    r = await place(client, key_headers(w.clinic), bad, expect=422)
    assert r["detail"]["code"] == "ABHA_ADDRESS_INVALID"
    first = body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone="+919812307003", ref="MRN-ADDR-1",
                 abha_address="first.person@sbx")
    await place(client, key_headers(w.clinic), first)
    other = body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone="+919812307003", ref="MRN-ADDR-1",
                 abha_address="second.person@sbx")
    r = await place(client, key_headers(w.clinic), other, expect=409)
    assert r["detail"]["code"] == "ABHA_MISMATCH"


async def test_verify_by_number_happy_path(client, make_member_key, owner_conn, fake_gateway):
    from app.security import crypto
    phone = "+919812307011"
    w, order_id = await _order(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    r = await _start(client, patient)
    assert r.status_code == 200, r.text
    started = r.json()
    assert started["sent_to"] == "the mobile number registered with this ABHA" and started["expires_in_seconds"] > 0
    [otp_call] = fake_gateway.received("ABHA_LOGIN_OTP")
    assert otp_call.decrypted["loginId"] == "91-2345-6789-0123"           # RSA-OAEP-SHA1, with dashes
    assert otp_call.body["loginHint"] == "abha-number" and otp_call.body["otpSystem"] == "abdm"
    assert "91-2345" not in str(otp_call.body)
    r = await _confirm(client, patient, started["attempt_id"])
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["verified"] is True and got["kyc_verified"] is True and got["abha_address_mask"] == "m*********@sbx"
    assert got["abha"]["abha_verified"] is True
    assert fake_gateway.received("ABHA_LOGIN_VERIFY")[0].decrypted["otpValue"] == "123456"
    [v] = (await owner_conn.execute(text("SELECT * FROM abha_verifications WHERE order_id = :o"), {"o": order_id})
           ).mappings().all()
    assert v["method"] == "M1_ABHA_NUMBER_OTP" and v["kyc_verified"] is True and v["patient_session_id"] is not None
    assert crypto.decrypt(v["abha_address_encrypted"]) == ABHA_ADDRESS and v["abha_mask"] == "XXXX-XXXX-XX-0123"
    attempt = (await owner_conn.execute(text("SELECT txn_encrypted, closed_at, close_reason FROM "
                                             "abha_verification_attempts WHERE order_id = :o"), {"o": order_id})).one()
    assert attempt.txn_encrypted is None and attempt.closed_at is not None and attempt.close_reason == "VERIFIED"
    order = (await client.get(f"/api/v1/orders/{order_id}", headers=key_headers(w.clinic))).json()
    assert order["patient"]["abha_verified"] is True
    audit = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'abha.verified'"))).scalar_one()
    assert audit == {"order_id": order_id, "method": "M1_ABHA_NUMBER_OTP", "kyc_verified": True}
    # The OTP requests and verifications are on the ledger WITHOUT a body.
    for op in ("ABHA_LOGIN_OTP", "ABHA_LOGIN_VERIFY", "ABHA_VERIFY_USER"):
        [row] = await ledger(owner_conn, op)
        assert row["status"] == "DONE" and row["body_encrypted"] is None


async def test_verify_by_address_route(client, make_member_key, owner_conn, fake_gateway):
    phone = "+919812307021"
    _w, order_id = await _order(client, make_member_key, owner_conn, phone, number=None)
    patient = await open_order(client, phone)
    r = await _start(client, patient, "ABHA_ADDRESS")
    assert r.status_code == 200, r.text
    assert fake_gateway.received("PHR_SEARCH")[0].body == {"abhaAddress": ABHA_ADDRESS}
    assert fake_gateway.received("PHR_LOGIN_OTP")[0].decrypted["loginId"] == ABHA_ADDRESS
    r = await _confirm(client, patient, r.json()["attempt_id"])
    assert r.status_code == 200, r.text
    v = (await owner_conn.execute(text("SELECT method, abha_mask FROM abha_verifications WHERE order_id = :o"),
                                  {"o": order_id})).one()
    assert v.method == "M1_ABHA_ADDRESS_OTP" and v.abha_mask == "XXXX-XXXX-XX-0123"   # the profile supplied the number


async def test_profile_number_differs_refused(client, make_member_key, owner_conn, fake_gateway):
    phone = "+919812307031"
    await _order(client, make_member_key, owner_conn, phone)
    fake_gateway.state.accounts = [{"ABHANumber": "91-1111-2222-3333", "preferredAbhaAddress": "someone@sbx"}]
    patient = await open_order(client, phone)
    attempt = (await _start(client, patient)).json()["attempt_id"]
    r = await _confirm(client, patient, attempt)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_DIFFERS"
    assert (await owner_conn.execute(text("SELECT count(*) FROM abha_verifications"))).scalar_one() == 0
    assert fake_gateway.received("ABHA_VERIFY_USER") == []


async def test_address_on_order_differs_refused(client, make_member_key, owner_conn, fake_gateway):
    phone = "+919812307041"
    await _order(client, make_member_key, owner_conn, phone, address="other.name@sbx")
    patient = await open_order(client, phone)
    attempt = (await _start(client, patient)).json()["attempt_id"]
    r = await _confirm(client, patient, attempt)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_DIFFERS"
    assert (await owner_conn.execute(text("SELECT count(*) FROM abha_verifications"))).scalar_one() == 0


async def test_wrong_otp_not_retried(client, make_member_key, owner_conn, fake_gateway):
    phone = "+919812307051"
    await _order(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    attempt = (await _start(client, patient)).json()["attempt_id"]
    r = await _confirm(client, patient, attempt, otp="999999")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ABHA_OTP_WRONG"
    assert r.json()["detail"]["field"] == "otp"          # never ABDM's code: a not-found ABHA answers the same (C-7)
    assert len(fake_gateway.received("ABHA_LOGIN_VERIFY")) == 1
    # The attempt is used up: the person asks for a new code (no automatic retry, P6-7).
    r = await _confirm(client, patient, attempt)
    assert r.status_code == 410 and len(fake_gateway.received("ABHA_LOGIN_VERIFY")) == 1


async def test_daily_cap_on_otp_requests(client, make_member_key, owner_conn, fake_gateway):
    phone = "+919812307061"
    await _order(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    for _ in range(3):
        assert (await _start(client, patient)).status_code == 200
    r = await _start(client, patient)
    assert r.status_code == 429 and r.json()["detail"]["code"] == "TOO_MANY_ABHA_CODES"
    assert len(fake_gateway.received("ABHA_LOGIN_OTP")) == 3


async def test_confirm_with_agree_records_abha_holder_channel(client, make_member_key, owner_conn, fake_gateway):
    phone = "+919812307071"
    _w, order_id = await _order(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    attempt = (await _start(client, patient)).json()["attempt_id"]
    r = await _confirm(client, patient, attempt, agree=True)
    assert r.status_code == 200, r.text
    row = (await owner_conn.execute(text(
        "SELECT a.decision, a.channel, a.abha_verification_id = v.id AS same FROM abha_agreements a JOIN "
        "abha_verifications v ON v.order_id = a.order_id WHERE a.order_id = :o ORDER BY a.seq DESC LIMIT 1"),
        {"o": order_id})).one()
    assert (row.decision, row.channel, row.same) == ("AGREED", "ABHA_HOLDER_OTP", True)
    assert r.json()["abha"]["decision"] == "AGREED"


async def test_expired_attempt_refused(client, make_member_key, owner_conn, fake_gateway):
    phone = "+919812307081"
    await _order(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    attempt = (await _start(client, patient)).json()["attempt_id"]
    await owner_conn.execute(text("ALTER TABLE abha_verification_attempts DISABLE TRIGGER "
                                  "trg_abha_verification_attempts_legal"))
    try:
        await owner_conn.execute(text("UPDATE abha_verification_attempts SET expires_at = now() - interval '1 minute'"))
    finally:
        await owner_conn.execute(text("ALTER TABLE abha_verification_attempts ENABLE TRIGGER "
                                      "trg_abha_verification_attempts_legal"))
    r = await _confirm(client, patient, attempt)
    assert r.status_code == 410 and r.json()["detail"]["code"] == "ABHA_ATTEMPT_EXPIRED"
    assert fake_gateway.received("ABHA_LOGIN_VERIFY") == []


async def test_switch_off_409(client, make_member_key, owner_conn):
    phone = "+919812307091"
    await _order(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    r = await _start(client, patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABDM_OFF"


async def test_family_app_verify_needs_actor(client, make_member_key, owner_conn, fake_gateway):
    from tests.family_helpers import fam_headers, family_body, family_world, place_family
    w = await family_world(client, make_member_key, owner_conn)
    await lab_with_hfr(owner_conn, w.near.member_id, HFR_A)
    body = family_body("CHOSEN_IN_APP", w.near, phone="+919812307101", name="Meena Test")   # round 3 (S-1)
    body["patient"]["abha_number"] = ABHA_NUMBER
    order = await place_family(client, w.app, body)
    r = await client.post(f"/api/v1/orders/{order['id']}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                          headers=fam_headers(w.app, None))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ACTOR_REQUIRED"
    r = await client.post(f"/api/v1/orders/{order['id']}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                          headers=fam_headers(w.app))
    assert r.status_code == 200, r.text
    r = await client.post(f"/api/v1/orders/{order['id']}/abha/verify/confirm",
                          json={"attempt_id": r.json()["attempt_id"], "otp": "123456"}, headers=fam_headers(w.app))
    assert r.status_code == 200, r.text
    v = (await owner_conn.execute(text("SELECT api_key_id IS NOT NULL AS key, declared_actor FROM abha_verifications"))
         ).one()
    assert v.key and v.declared_actor == "acct-holder-7"


async def test_other_sender_cannot_verify(client, make_member_key, owner_conn, fake_gateway):
    from tests.test_lab_list import approved_clinic
    _w, order_id = await _order(client, make_member_key, owner_conn, "+919812307111")
    other = await approved_clinic(make_member_key, owner_conn, name="Other Clinic – TEST ONLY")
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                          headers=key_headers(other))
    assert r.status_code == 404
    assert fake_gateway.received("ABHA_LOGIN_OTP") == []


async def test_clinic_key_verifies_for_its_order(client, make_member_key, owner_conn, fake_gateway):
    w, order_id = await _order(client, make_member_key, owner_conn, "+919812307121")
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                          headers=key_headers(w.clinic))
    assert r.status_code == 200, r.text
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/confirm",
                          json={"attempt_id": r.json()["attempt_id"], "otp": "123456"}, headers=key_headers(w.clinic))
    assert r.status_code == 200, r.text


async def test_no_otp_or_token_stored_or_logged(client, make_member_key, owner_conn, fake_gateway, caplog):
    caplog.set_level(logging.DEBUG)
    phone = "+919812307131"
    await _order(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    attempt = (await _start(client, patient)).json()["attempt_id"]
    assert (await _confirm(client, patient, attempt, agree=True)).status_code == 200
    secrets = ["123456", "t-token-", "x-token-", "txn-", ABHA_ADDRESS, "91-2345-6789-0123", "91234567890123"]
    for record in caplog.records:
        message = record.getMessage()
        assert not any(s in message for s in secrets[1:]), message
    tables = (await owner_conn.execute(text("SELECT tablename FROM pg_tables WHERE tablename LIKE 'abdm\\_%' OR "
                                            "tablename LIKE 'abha\\_%'"))).scalars().all()
    for table in tables:
        dump = (await owner_conn.execute(text(f"SELECT coalesce(string_agg(t::text, ' '), '') FROM {table} t"))
                ).scalar_one()
        for s in secrets[1:]:
            assert s not in dump, (table, s)
        assert '"123456"' not in dump and ",123456," not in dump, table


async def test_why_not_accepts_an_address_only_order(client, make_member_key, owner_conn):
    phone = "+919812307141"
    await _order(client, make_member_key, owner_conn, phone, number=None)
    patient = await open_order(client, phone)
    ask = (await client.get("/api/v1/patient/order/abha", headers=patient)).json()
    assert ask["can_add"] is True and ask["reason"] is None
    phone = "+919812307142"
    await _order(client, make_member_key, owner_conn, phone, number=None, address=None)
    ask = (await client.get("/api/v1/patient/order/abha", headers=await open_order(client, phone))).json()
    assert ask["reason"] == "NO_ABHA_NUMBER"
    assert ask["message"].startswith("No ABHA number or ABHA address was given with this order")


# --------------------------------------------------------------------------- security review C-6 / C-7 / C-8
async def test_two_concurrent_submissions_reach_abdm_once(client, make_member_key, owner_conn, fake_gateway):
    """C-6: the attempt is CLAIMED atomically before ABDM is called; the second submission gets 410 (DONT-DO #61)."""
    import asyncio
    phone = "+919812307201"
    await _order(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    attempt = (await _start(client, patient)).json()["attempt_id"]
    first, second = await asyncio.gather(_confirm(client, patient, attempt), _confirm(client, patient, attempt))
    assert sorted([first.status_code, second.status_code]) == [200, 410]
    assert len(fake_gateway.received("ABHA_LOGIN_VERIFY")) == 1
    assert (await owner_conn.execute(text("SELECT count(*) FROM abha_verifications"))).scalar_one() == 1


async def test_a_supplied_address_is_refused_and_sends_no_otp(client, make_member_key, owner_conn, fake_gateway):
    """C-7 (revised): a code goes ONLY to an identifier the ORDER carries — an address in the request is refused.
    Review round 2 (Q-5 — changed deliberately): the patient may name their OWN ABHA only on an order sent with none;
    on this order (it carries one) that is 409 ABHA_ON_ORDER; the other method's field is still 422."""
    phone = "+919812307211"
    await _order(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    for method, status in (("ABHA_ADDRESS", 409), ("ABHA_NUMBER", 422)):
        r = await _start(client, patient, method, abha_address="stranger.person@sbx")
        assert r.status_code == status, r.text
    phone = "+919812307212"
    await _order(client, make_member_key, owner_conn, phone, address=None)
    patient = await open_order(client, phone)
    r = await _start(client, patient, "ABHA_ADDRESS")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_NOT_ON_ORDER"
    assert fake_gateway.received("PHR_SEARCH") == [] and fake_gateway.received("PHR_LOGIN_OTP") == []
    assert fake_gateway.received("ABHA_LOGIN_OTP") == []


async def _sender_with_order(client, make_member_key, owner_conn, w, name, phone):
    from tests.orders_helpers import body, place
    from tests.test_lab_list import approved_clinic
    from tests.test_shortlist import add_doctor
    clinic = await approved_clinic(make_member_key, owner_conn, name=name)
    doctor = await add_doctor(owner_conn, clinic.member_id, registration=f"KA/{name[:6]}/1")
    o = await place(client, key_headers(clinic), body(doctor, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone,
                                                      abha_number=ABHA_NUMBER))
    return clinic, o["id"]


async def _sender_start(client, clinic, order_id):
    return (await client.post(f"/api/v1/orders/{order_id}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                              headers=key_headers(clinic))).status_code


async def test_one_senders_budget_never_blocks_another_sender_or_the_patient(client, make_member_key, owner_conn,
                                                                            fake_gateway):
    """C-7 (revised): budgets per order, per (sender, ABHA) and — for senders — a global per-ABHA backstop; the
    patient's own route has its own per-order cap and is never refused because senders used theirs."""
    phone = "+919812307221"
    w, order_id = await _order(client, make_member_key, owner_conn, phone)
    a_starts = [await _sender_start(client, w.clinic, order_id) for _ in range(4)]
    assert a_starts == [200, 200, 200, 429]                     # sender A, this order
    from tests.orders_helpers import body, place
    second = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                             phone="+919812307222", abha_number=ABHA_NUMBER))
    assert await _sender_start(client, w.clinic, second["id"]) == 429  # sender A, the same ABHA on another order
    clinic_b, order_b = await _sender_with_order(client, make_member_key, owner_conn, w, "Clinic B C7 – TEST ONLY",
                                                 "+919812307223")
    assert await _sender_start(client, clinic_b, order_b) == 200       # sender B is untouched
    patient = await open_order(client, phone)
    assert (await _start(client, patient)).status_code == 200         # and so is the patient
    assert len(fake_gateway.received("ABHA_LOGIN_OTP")) == 5


async def test_the_sender_backstop_holds_across_many_senders(client, make_member_key, owner_conn, fake_gateway,
                                                            monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABHA_VERIFY_SENDER_OTP_PER_ABHA_PER_DAY", 4)
    phone = "+919812307231"
    w, order_id = await _order(client, make_member_key, owner_conn, phone)
    statuses = [await _sender_start(client, w.clinic, order_id) for _ in range(2)]
    for n in range(3):
        clinic, oid = await _sender_with_order(client, make_member_key, owner_conn, w, f"Clinic {n} BS – TEST ONLY",
                                               f"+91981230724{n}")
        statuses += [await _sender_start(client, clinic, oid) for _ in range(1 if n else 2)]
    assert statuses == [200, 200, 200, 200, 429, 429]
    assert len(fake_gateway.received("ABHA_LOGIN_OTP")) == 4
    patient = await open_order(client, phone)
    assert (await _start(client, patient)).status_code == 200          # the patient's own route is never refused


async def test_found_and_not_found_answers_look_alike(client, make_member_key, owner_conn, fake_gateway):
    """C-7: no enumeration — an ABHA that ABDM does not know gets the same answers as one it does."""
    fake_gateway.state.known_addresses = {"meena.test@sbx"}
    known, unknown = "+919812307251", "+919812307252"
    await _order(client, make_member_key, owner_conn, known, number=None)
    await _order(client, make_member_key, owner_conn, unknown, number=None, address="nobody.here@sbx")
    answers = {}
    for phone in (known, unknown):
        patient = await open_order(client, phone)
        r = await _start(client, patient, "ABHA_ADDRESS")
        assert r.status_code == 200, r.text
        started = r.json()
        wrong = await _confirm(client, patient, started["attempt_id"], otp="999999")
        answers[phone] = (set(started), started["sent_to"], started["expires_in_seconds"], wrong.status_code,
                          wrong.json())
    assert answers[known] == answers[unknown]
    assert answers[known][3] == 422 and answers[known][4]["detail"]["code"] == "ABHA_OTP_WRONG"
    assert len(fake_gateway.received("PHR_LOGIN_OTP")) == 1          # only the known ABHA got a code


async def test_only_the_sender_may_verify(client, make_member_key, owner_conn, fake_gateway):
    """C-8: like cancel and resend-link, verification is a sender ACTION: own_only, and the family-app actor rule."""
    from tests.orders_helpers import B, body, place, staff_session
    from tests.test_shortlist import add_doctor, doctor_session
    w, _o = await _order(client, make_member_key, owner_conn, "+919812307261", report=False)
    _mine, doctor = await doctor_session(client, owner_conn, w.clinic.member_id, "9000078261", registration="KA/C8/1")
    other = await add_doctor(owner_conn, w.clinic.member_id, registration="KA/C8/2")
    staff = await staff_session(client, w.clinic.member_id)
    theirs = await place(client, B(staff), body(other, phone="+919812307262", abha_number=ABHA_NUMBER))
    await client.put("/api/v1/members/me/order-visibility", json={"doctors_see_all_clinic_orders": True},
                     headers=H(w.clinic))
    assert (await client.get(f"/api/v1/orders/{theirs['id']}", headers=B(doctor))).status_code == 200
    r = await client.post(f"/api/v1/orders/{theirs['id']}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                          headers=B(doctor))
    assert r.status_code == 404
    assert fake_gateway.received("ABHA_LOGIN_OTP") == []
    # A family app without X-Actor-Id: the same error as on the other sender routes.
    from tests.family_helpers import fam_headers, family_body, family_world, place_family
    fw = await family_world(client, make_member_key, owner_conn, name="Family App C8 – TEST ONLY")
    fb = family_body("CHOSEN_IN_APP", fw.near, phone="+919812307263")
    fb["patient"]["abha_number"] = ABHA_NUMBER
    order = await place_family(client, fw.app, fb)
    verify = await client.post(f"/api/v1/orders/{order['id']}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                               headers=fam_headers(fw.app, None))
    cancel = await client.post(f"/api/v1/orders/{order['id']}/cancel", json={}, headers=fam_headers(fw.app, None))
    assert verify.status_code == cancel.status_code == 422
    assert (verify.json()["detail"]["code"], verify.json()["detail"]["field"]) == (
        cancel.json()["detail"]["code"], cancel.json()["detail"]["field"])


async def test_the_patient_route_has_its_own_per_abha_and_per_phone_caps(client, make_member_key, owner_conn,
                                                                        fake_gateway, monkeypatch):
    """C-7 (completed): patient-initiated codes per ABHA across ALL orders (5) and per (order phone, ABHA) (3) a day —
    a new order never resets them, and senders' usage never reduces them."""
    from app.config import get_settings
    from tests.orders_helpers import body, place
    for name in ("PATIENT_OTP_MAX_PER_DESTINATION_15MIN", "PATIENT_OTP_MAX_PER_DESTINATION_DAY",
                 "PATIENT_LINKS_PER_PHONE_PER_DAY", "ORDER_LINKS_PER_ORDER_PER_DAY"):
        monkeypatch.setattr(get_settings(), name, 100)       # the order links themselves are not under test here
    phone = "+919812307301"
    w, order_id = await _order(client, make_member_key, owner_conn, phone)
    # Senders use their budgets on this ABHA first: the patient's are untouched.
    for _ in range(3):
        assert (await client.post(f"/api/v1/orders/{order_id}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                                  headers=key_headers(w.clinic))).status_code == 200

    async def patient_order(p):
        o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=p,
                                                            abha_number=ABHA_NUMBER))
        for step in ("accept", "sample-collected"):
            await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
        await add_report(client, H(w.near), o["id"], ["CBC", "HBA1C", "LIPID"])
        return await open_order(client, p)
    # One phone, new orders: stops at 3 a day for that (phone, ABHA).
    same_phone = [(await _start(client, await patient_order(phone))).status_code for _ in range(4)]
    assert same_phone == [200, 200, 200, 429]
    # Other phones, the same ABHA: stops at 5 a day across all orders.
    others = [(await _start(client, await patient_order(f"+91981230731{n}"))).status_code for n in range(3)]
    assert others == [200, 200, 429]
    assert len(fake_gateway.received("ABHA_LOGIN_OTP")) == 3 + 5
