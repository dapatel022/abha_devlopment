"""Plan 04A task 2: placing an order (design §4.1 step 1–2, §4.4, §7.2, §7.5, §10) and reading orders."""

from sqlalchemy import text

from tests.orders_helpers import (
    OP,
    PATIENT_PHONE,
    B,
    H,
    approved_app,
    authorise,
    body,
    count,
    key_headers,
    make_user,
    messages_to,
    place,
    sign_in,
    staff_session,
    world,
)
from tests.test_shortlist import add_doctor, doctor_session


async def test_create_order_in_each_mode_records_who_chose(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    hk = key_headers(w.clinic)
    ask = await place(client, hk, body(w.doctor_id, "ASK_PATIENT", phone="+919812300011"))
    assert ask["status"] == "AWAITING_PATIENT_CHOICE" and ask["lab_id"] is None
    suggest = await place(client, hk, body(w.doctor_id, "DOCTOR_PRESELECTED", w.mid, phone="+919812300012"))
    assert suggest["status"] == "AWAITING_PATIENT_CONFIRMATION" and suggest["suggested_lab_id"] == str(w.mid.member_id)
    agreed = await place(client, hk, body(w.doctor_id, "DOCTOR_PRESELECTED", w.mid, agreed=True,
                                          phone="+919812300013"))
    assert agreed["status"] == "SENT" and agreed["lab_id"] == str(w.mid.member_id)
    named = await place(client, hk, body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone="+919812300014"))
    assert named["status"] == "SENT" and named["lab_id"] == str(w.near.member_id)

    sends = {r.order_id: r for r in (await owner_conn.execute(text(
        "SELECT order_id::text, choice_mode, chosen_by, evidence, evidence_actor_type, evidence_actor, "
        "total_price_paise FROM order_sends"))).all()}
    assert set(sends) == {agreed["id"], named["id"]}  # a pre-selection without agreement is NOT sent
    a = sends[agreed["id"]]
    assert (a.choice_mode, a.chosen_by, a.evidence) == ("DOCTOR_PRESELECTED", "DOCTOR_WITH_PATIENT_AGREEMENT",
                                                        "CLINIC_RECORDED_PATIENT_AGREEMENT")
    assert (a.evidence_actor_type, a.evidence_actor) == ("API_KEY", "clinic:desk-1")
    assert a.total_price_paise == 40_000 + 60_000 + 70_000  # mid lab's own prices
    n = sends[named["id"]]
    assert (n.choice_mode, n.chosen_by, n.evidence) == ("PATIENT_CHOSE_IN_CLINIC", "PATIENT",
                                                        "CLINIC_RECORDED_PATIENT_CHOICE")
    prices = (await owner_conn.execute(text(
        "SELECT t.code, p.price_paise FROM order_send_prices p JOIN order_sends s ON s.id = p.send_id "
        "JOIN catalogue_tests t ON t.id = p.test_id WHERE s.order_id = :o ORDER BY t.code"),
        {"o": named["id"]})).all()
    assert [tuple(p) for p in prices] == [("CBC", 30_000), ("HBA1C", 50_000), ("LIPID", 60_000)]
    # One event each, sequence 1, created straight into its first state through the API door.
    events = (await owner_conn.execute(text(
        "SELECT order_id::text, seq, from_status, to_status, door, actor_type FROM order_events ORDER BY order_id"
    ))).all()
    assert {e.order_id: (e.seq, e.from_status, e.to_status, e.door, e.actor_type) for e in events} == {
        ask["id"]: (1, None, "AWAITING_PATIENT_CHOICE", "API", "API_KEY"),
        suggest["id"]: (1, None, "AWAITING_PATIENT_CONFIRMATION", "API", "API_KEY"),
        agreed["id"]: (1, None, "SENT", "API", "API_KEY"),
        named["id"]: (1, None, "SENT", "API", "API_KEY")}
    # The patient is told plainly: who suggests which lab (②), choose a lab (③), where it was sent (①/②a).
    [(t1, b1)] = await messages_to("+919812300011")
    assert t1 == "ORDER_LINK" and "choose a lab" in b1 and "onp_" in b1
    [(t2, b2)] = await messages_to("+919812300012")
    assert t2 == "ORDER_LINK" and "Dr. Test Rao suggests Mid - TEST ONLY" in b2
    [(t3, b3)] = await messages_to("+919812300013")
    assert t3 == "ORDER_SENT" and "were sent to Mid - TEST ONLY" in b3


async def test_idempotency_key_is_required_and_replays_the_same_order(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    payload = body(w.doctor_id)
    r = await client.post("/api/v1/orders", json=payload, headers=key_headers(w.clinic))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    first = await place(client, key_headers(w.clinic), payload, idem="ehr-order-000001")
    again = await place(client, key_headers(w.clinic), payload, idem="ehr-order-000001")
    assert again == first
    assert await count(owner_conn, "SELECT count(*) FROM orders") == 1
    assert len(await messages_to(PATIENT_PHONE)) == 1  # one link, not two
    other = dict(payload, urgency="URGENT")
    await place(client, key_headers(w.clinic), other, idem="ehr-order-000001", expect=422)
    # The stored answer holds no patient data (only ids and states).
    stored = (await owner_conn.execute(text("SELECT response_body::text FROM idempotency_keys"))).scalar_one()
    assert "Meena" not in stored and "3000" not in stored


async def test_order_tests_are_checked_like_the_list(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    hk = key_headers(w.clinic)
    await owner_conn.execute(text("UPDATE catalogue_tests SET retired_at = now(), retired_by = 'ops:test' "
                                  "WHERE code = 'ESR'"))
    for tests, code in ((["CBC", "NOPE"], "TEST_UNKNOWN"), (["ESR"], "TEST_RETIRED"),
                        (["CBC", "HB"], "COMPONENT_IN_PANEL"), (["CBC", "CBC"], "VALIDATION_ERROR"),
                        ([], "VALIDATION_ERROR")):
        r = await place(client, hk, body(w.doctor_id, tests=tests), expect=422)
        assert r["detail"]["code"] == code, (tests, r)
    for patient, _field in (({"age_years": None}, None), ({"birth_date": "2090-01-01", "age_years": None}, None),
                           ({"phone": "12345"}, None), ({"full_name": "Meena\x07"}, None)):
        await place(client, hk, body(w.doctor_id, **patient), expect=422)
    note = "Fasting since 8 pm.\nOn metformin."
    order = await place(client, hk, {**body(w.doctor_id), "clinical_note": note})
    stored = (await owner_conn.execute(text("SELECT clinical_note FROM orders WHERE id = :o"),
                                       {"o": order["id"]})).scalar_one()
    assert stored == note  # newlines kept
    await place(client, hk, {**body(w.doctor_id), "clinical_note": "x" * 2001}, expect=422)


async def test_patient_record_belongs_to_its_sender(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    other = await make_member_key("CLINIC", "Other Clinic – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED', channel_confirmed_at = now() "
                                  "WHERE id = :i"), {"i": other.member_id})
    other_doctor = await add_doctor(owner_conn, other.member_id, registration="KA/ORD/2")
    a1 = await place(client, key_headers(w.clinic), body(w.doctor_id, ref="MRN-77"))
    a2 = await place(client, key_headers(w.clinic), body(w.doctor_id, ref="MRN-77", full_name="Meena T. Test"))
    b1 = await place(client, key_headers(other), body(other_doctor, ref="MRN-77"))
    anon1 = await place(client, key_headers(w.clinic), body(w.doctor_id))
    anon2 = await place(client, key_headers(w.clinic), body(w.doctor_id))
    patients = dict((await owner_conn.execute(text("SELECT id::text, patient_id::text FROM orders"))).all())
    assert patients[a1["id"]] == patients[a2["id"]]                     # same sender, same reference
    assert patients[b1["id"]] != patients[a1["id"]]                     # another sender: another record
    assert patients[anon1["id"]] != patients[anon2["id"]]               # no reference: never matched by name/phone
    name = (await owner_conn.execute(text("SELECT full_name FROM patients WHERE id = :p"),
                                     {"p": patients[a1["id"]]})).scalar_one()
    assert name == "Meena T. Test"  # the sender's latest details for its own record
    r = await place(client, key_headers(w.clinic), body(w.doctor_id, ref="9876543210"), expect=422)
    assert r["detail"]["code"] == "PATIENT_REF_LOOKS_LIKE_IDENTIFIER"


async def test_abha_is_stored_protected_and_never_leaks(client, make_member_key, owner_conn):
    from app.security import verhoeff
    w = await world(client, make_member_key, owner_conn)
    payload14 = "9123456789012"
    good = payload14 + verhoeff.check_digit(payload14)
    bad = payload14 + str((int(verhoeff.check_digit(payload14)) + 1) % 10)
    o1 = await place(client, key_headers(w.clinic), body(w.doctor_id, abha_number=f"{good[:2]}-{good[2:6]}-"
                                                                                  f"{good[6:10]}-{good[10:]}"))
    o2 = await place(client, key_headers(w.clinic), body(w.doctor_id, abha_number=bad))
    r = await place(client, key_headers(w.clinic), body(w.doctor_id, abha_number="12345"), expect=422)
    assert r["detail"]["code"] == "ABHA_INVALID"
    rows = {r.id: r for r in (await owner_conn.execute(text(
        "SELECT o.id::text AS id, p.abha_encrypted, p.abha_mask, p.abha_checksum_valid, p.hmac_key_fp "
        "FROM orders o JOIN patients p ON p.id = o.patient_id"))).all()}
    assert rows[o1["id"]].abha_mask == f"XXXX-XXXX-XX-{good[-4:]}" and rows[o1["id"]].abha_checksum_valid is True
    assert rows[o2["id"]].abha_checksum_valid is False  # warn policy: stored, flagged (verification is plan 06)
    assert good not in rows[o1["id"]].abha_encrypted and rows[o1["id"]].hmac_key_fp.startswith("kf_")
    detail = (await client.get(f"/api/v1/orders/{o1['id']}", headers=H(w.clinic))).json()
    assert detail["patient"]["abha_mask"] == f"XXXX-XXXX-XX-{good[-4:]}" and "abha_number" not in detail["patient"]
    for sql in ("SELECT detail::text FROM audit_events", "SELECT payload::text FROM outbox_events",
                "SELECT row_to_json(e)::text FROM order_events e", "SELECT response_body::text FROM idempotency_keys"):
        for value in (await owner_conn.execute(text(sql))).scalars():
            assert good not in (value or "") and good[-10:] not in (value or "") and "Meena" not in (value or "")
            assert "9812300001" not in (value or "")


async def test_who_may_create_and_in_whose_name(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    # Staff place orders in a doctor's name (they must name the doctor); recorded as entered by the staff user.
    staff = await staff_session(client, w.clinic.member_id)
    await place(client, B(staff), body(), expect=422)
    o = await place(client, B(staff), body(w.doctor_id))
    row = (await owner_conn.execute(text("SELECT doctor_id, door, entered_by_actor_type, entered_by_user_id "
                                         "FROM orders WHERE id = :o"), {"o": o["id"]})).one()
    assert row.doctor_id == w.doctor_id and row.door == "DASHBOARD" and row.entered_by_actor_type == "DASHBOARD_USER"
    assert row.entered_by_user_id is not None
    # A doctor orders only in their own name.
    other_doctor = await add_doctor(owner_conn, w.clinic.member_id, registration="KA/ORD/3")
    _own, doctor = await doctor_session(client, owner_conn, w.clinic.member_id, "9000071001", registration="KA/ORD/4")
    mine = await place(client, B(doctor), body())
    assert (await owner_conn.execute(text("SELECT doctor_id FROM orders WHERE id = :o"),
                                     {"o": mine["id"]})).scalar_one() == _own
    r = await place(client, B(doctor), body(other_doctor), expect=403)
    assert r["detail"]["code"] == "NOT_YOUR_DOCTOR_RECORD"
    # A key placing a mode ①/②a order must name the person who recorded the patient's choice.
    r = await place(client, key_headers(w.clinic, actor=None), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near),
                    expect=422)
    assert r["detail"]["code"] == "ACTOR_REQUIRED"
    # Labs never place orders; a family app's order needs its family block (plan 05, tests/test_family_orders.py).
    r = await place(client, H(w.near), body(w.doctor_id), expect=403)
    assert r["detail"]["code"] == "KIND_NOT_ALLOWED"
    phr = await approved_app(make_member_key, owner_conn, "PHR", "Family App – TEST ONLY")
    r = await place(client, H(phr), body(), expect=422)
    assert r["detail"]["code"] == "FAMILY_REQUIRED"
    # An EHR app only for a clinic that authorised it, naming that clinic's doctor.
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    as_ehr = {**body(w.doctor_id), "clinic_id": str(w.clinic.member_id)}
    r = await place(client, H(ehr), as_ehr, expect=403)
    assert r["detail"]["code"] == "APP_NOT_AUTHORISED"
    await authorise(owner_conn, w.clinic.member_id, ehr.member_id)
    via_ehr = await place(client, H(ehr), as_ehr)
    row = (await owner_conn.execute(text("SELECT sender_member_id, sender_kind, clinic_member_id FROM orders "
                                         "WHERE id = :o"), {"o": via_ehr["id"]})).one()
    assert (row.sender_member_id, row.sender_kind, row.clinic_member_id) == (ehr.member_id, "APP", w.clinic.member_id)
    r = await place(client, H(ehr), {**as_ehr, "doctor_id": str(other_doctor), "clinic_id": str(phr.member_id)},
                    expect=403)
    assert r["detail"]["code"] == "APP_NOT_AUTHORISED"


async def test_who_sees_which_orders(client, make_member_key, owner_conn, operator_key):
    w = await world(client, make_member_key, owner_conn)
    doctor_a, session_a = await doctor_session(client, owner_conn, w.clinic.member_id, "9000071101",
                                                registration="KA/ORD/5")
    doctor_b = await add_doctor(owner_conn, w.clinic.member_id, registration="KA/ORD/6")
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    await authorise(owner_conn, w.clinic.member_id, ehr.member_id)
    for_a = await place(client, key_headers(w.clinic), body(doctor_a))
    for_b = await place(client, key_headers(w.clinic), body(doctor_b))
    via_ehr = await place(client, H(ehr), {**body(doctor_b), "clinic_id": str(w.clinic.member_id)})

    async def ids(headers):
        r = await client.get("/api/v1/orders", headers=headers)
        assert r.status_code == 200, r.text
        return {i["id"] for i in r.json()["items"]}

    assert await ids(B(session_a)) == {for_a["id"]}                                   # the doctor: own name only
    staff = await staff_session(client, w.clinic.member_id)
    assert await ids(B(staff)) == {for_a["id"], for_b["id"], via_ehr["id"]}          # staff: the clinic's
    assert await ids(H(w.clinic)) == {for_a["id"], for_b["id"], via_ehr["id"]}       # the clinic's key
    assert await ids(H(ehr)) == {via_ehr["id"]}                                       # the app: what it sent
    assert (await client.get(f"/api/v1/orders/{for_b['id']}", headers=B(session_a))).status_code == 404
    assert (await client.get(f"/api/v1/orders/{for_a['id']}", headers=H(ehr))).status_code == 404
    detail = (await client.get(f"/api/v1/orders/{for_a['id']}", headers=B(session_a))).json()
    assert detail["patient"]["full_name"] == "Meena Test" and detail["patient"]["phone_mask"] == "******0001"
    assert [e["seq"] for e in detail["events"]] == [1]
    assert (await client.get("/api/v1/orders", headers=H(w.near))).status_code == 403   # labs use /lab/orders
    assert (await client.get("/api/v1/orders", headers=OP(operator_key))).status_code == 403
    other = await make_member_key("CLINIC", "Other Clinic – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED' WHERE id = :i"),
                             {"i": other.member_id})
    assert await ids(H(other)) == set()
    assert (await client.get(f"/api/v1/orders/{for_a['id']}", headers=H(other))).status_code == 404
    # Reading a patient's order is itself recorded ("who looked at this patient?").
    assert await count(owner_conn, "SELECT count(*) FROM audit_events WHERE action = 'order.viewed' "
                                   "AND subject_id = :o", o=for_a["id"]) == 1


async def test_unsendable_sender_is_refused_but_still_reads(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    first = await place(client, key_headers(w.clinic), body(w.doctor_id))
    await owner_conn.execute(text("UPDATE doctors SET is_active = false WHERE id = :d"), {"d": w.doctor_id})
    r = await place(client, key_headers(w.clinic), body(w.doctor_id), expect=403)
    assert r["detail"]["code"] == "SENDER_NOT_SENDABLE" and "DOCTOR_INACTIVE" in r["detail"]["message"]
    await owner_conn.execute(text("UPDATE doctors SET is_active = true WHERE id = :d"), {"d": w.doctor_id})
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' "
                                  "WHERE id = :c"), {"c": w.clinic.member_id})
    r = await place(client, key_headers(w.clinic), body(w.doctor_id), expect=403)
    assert r["detail"]["code"] == "MEMBER_SUSPENDED"
    # R-01: a suspended clinic still reads and may cancel its existing orders.
    assert (await client.get(f"/api/v1/orders/{first['id']}", headers=H(w.clinic))).status_code == 200
    r = await client.post(f"/api/v1/orders/{first['id']}/cancel", json={"reason": "ORDERED_IN_ERROR"},
                          headers=key_headers(w.clinic))
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED"


async def test_suggested_lab_must_be_able_to_receive(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    await owner_conn.execute(text("UPDATE members SET accepting_orders = false WHERE id = :l"), {"l": w.mid.member_id})
    for mode in ("DOCTOR_PRESELECTED", "PATIENT_CHOSE_IN_CLINIC"):
        r = await place(client, key_headers(w.clinic), body(w.doctor_id, mode, w.mid), expect=409)
        assert r["detail"]["code"] == "LAB_CANNOT_RECEIVE"
    await client.post("/api/v1/members/me/tests/LIPID/withdraw", headers=H(w.near))
    r = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near), expect=409)
    assert r["detail"]["code"] == "LAB_DOES_NOT_OFFER_ALL_TESTS"
    r = await place(client, key_headers(w.clinic), body(w.doctor_id, "ASK_PATIENT", w.near), expect=422)
    assert await count(owner_conn, "SELECT count(*) FROM orders") == 0


async def test_sender_cancels_and_patient_is_told(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    staff = await staff_session(client, w.clinic.member_id)
    o = await place(client, B(staff), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near))
    r = await client.post(f"/api/v1/orders/{o['id']}/cancel", json={"reason": "DUPLICATE"}, headers=B(staff))
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED"
    again = await client.post(f"/api/v1/orders/{o['id']}/cancel", json={}, headers=B(staff))
    assert again.status_code == 409 and again.json()["detail"]["code"] == "ORDER_STATE_CONFLICT"
    templates = [t for t, _b in await messages_to(PATIENT_PHONE)]
    assert templates == ["ORDER_SENT", "ORDER_CANCELLED"]
    send = (await owner_conn.execute(text("SELECT end_reason FROM order_sends WHERE order_id = :o"),
                                     {"o": o["id"]})).scalar_one()
    assert send == "CANCELLED"
    events = (await owner_conn.execute(text("SELECT seq, to_status, reason FROM order_events WHERE order_id = :o "
                                            "ORDER BY seq"), {"o": o["id"]})).all()
    assert [tuple(e) for e in events] == [(1, "SENT", None), (2, "CANCELLED", "CANCELLED_BY_SENDER")]
    assert (await owner_conn.execute(text("SELECT event_seq FROM orders WHERE id = :o"),
                                     {"o": o["id"]})).scalar_one() == 2


async def test_unused_helpers_are_importable():
    assert make_user and sign_in  # re-exported for other test files
