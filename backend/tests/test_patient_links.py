"""Plan 04A task 3: the patient's door — a link + an OTP to the order's phone unlocks ONE order (design §7.4–7.5), and
the patient confirms the doctor's suggestion, chooses another lab, picks from the list, decides later or cancels."""

import re

from sqlalchemy import text

from tests.orders_helpers import B, H, body, count, key_headers, latest_link, messages_to, place, world
from tests.test_shortlist import doctor_session


async def open_order(client, phone: str, token: str | None = None) -> dict:
    """Link → code to the order's phone → patient session headers."""
    token = token or await latest_link(phone)
    peek = await client.post("/api/v1/patient-links/peek", json={"token": token})
    assert peek.status_code == 200, peek.text
    sent = await client.post("/api/v1/patient-links/otp", json={"token": token})
    assert sent.status_code == 202, sent.text
    otp_bodies = [b for t, b in await messages_to(phone) if t == "OTP"]
    code = re.search(r"\b(\d{6})\b", otp_bodies[-1]).group(1)
    verified = await client.post("/api/v1/patient-links/verify",
                                 json={"token": token, "challenge_id": sent.json()["challenge_id"], "code": code})
    assert verified.status_code == 200, verified.text
    return {"X-Patient-Token": verified.json()["access_token"]}


async def test_a_link_unlocks_one_order_only(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300101"  # a family's shared phone: two orders for two people
    first = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone, full_name="Asha Test"))
    link_first = await latest_link(phone)
    second = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone, full_name="Ravi Test"))
    link_second = await latest_link(phone)
    assert link_first != link_second
    # Before the code: only where the code will go.
    peek = (await client.post("/api/v1/patient-links/peek", json={"token": link_first})).json()
    assert peek["phone_mask"] == "******0101" and "Asha" not in str(peek)
    patient = await open_order(client, phone, link_first)
    mine = (await client.get("/api/v1/patient/order", headers=patient)).json()
    assert mine["id"] == first["id"] and mine["doctor_name"] == "Dr. Test Rao"
    assert [t["code"] for t in mine["tests"]] == ["CBC", "HBA1C", "LIPID"]
    # Its actions act on its own order: the other order (same phone) is untouched.
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.near.member_id)}, headers=patient)
    assert r.status_code == 200 and r.json()["status"] == "SENT"
    statuses = dict((await owner_conn.execute(text("SELECT id::text, status FROM orders"))).all())
    assert statuses == {first["id"]: "SENT", second["id"]: "AWAITING_PATIENT_CHOICE"}
    # Unknown, malformed and wrong-order codes look the same; a wrong code costs an attempt that survives the 401.
    for bad in ("onp_" + "x" * 43, "nonsense", link_second[:-1] + ("A" if link_second[-1] != "A" else "B")):
        r = await client.post("/api/v1/patient-links/peek", json={"token": bad})
        assert r.status_code == 404 and r.json()["detail"]["code"] == "LINK_NOT_FOUND"
    sent = (await client.post("/api/v1/patient-links/otp", json={"token": link_second})).json()
    await messages_to(phone)  # the worker issues the code
    for _ in range(5):
        r = await client.post("/api/v1/patient-links/verify",
                              json={"token": link_second, "challenge_id": sent["challenge_id"], "code": "000000"})
        assert r.status_code == 401
    attempts = (await owner_conn.execute(text("SELECT attempts FROM otp_challenges WHERE id = :c"),
                                         {"c": sent["challenge_id"]})).scalar_one()
    assert attempts == 5
    real = re.search(r"\b(\d{6})\b", [b for t, b in await messages_to(phone) if t == "OTP"][-1]).group(1)
    r = await client.post("/api/v1/patient-links/verify",
                          json={"token": link_second, "challenge_id": sent["challenge_id"], "code": real})
    assert r.status_code == 401  # attempts used up
    # A challenge of one link never opens another link.
    r = await client.post("/api/v1/patient-links/verify",
                          json={"token": link_first, "challenge_id": sent["challenge_id"], "code": real})
    assert r.status_code == 401
    # No session, no order.
    assert (await client.get("/api/v1/patient/order")).status_code == 401
    assert (await client.get("/api/v1/patient/order", headers={"X-Patient-Token": "onps_" + "y" * 43})).status_code == 401


async def test_newest_link_replaces_older_ones(client, make_member_key, owner_conn):
    from app.db import SessionLocal
    from app.orders.models import Order
    from app.orders.service import message_patient
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone="+919812300111"))
    old = await latest_link("+919812300111")
    async with SessionLocal() as s:
        from app.messaging.models import MessageTemplate
        await message_patient(s, await s.get(Order, o["id"]), MessageTemplate.ORDER_REMINDER)
        await s.commit()
    new = await latest_link("+919812300111")
    assert new != old
    assert (await client.post("/api/v1/patient-links/peek", json={"token": old})).status_code == 404
    assert (await client.post("/api/v1/patient-links/peek", json={"token": new})).status_code == 200


async def test_patient_confirms_the_doctors_suggestion(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300121"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "DOCTOR_PRESELECTED", w.mid, phone=phone))
    patient = await open_order(client, phone)
    view = (await client.get("/api/v1/patient/order", headers=patient)).json()
    assert view["status"] == "AWAITING_PATIENT_CONFIRMATION" and view["can_confirm_suggestion"] is True
    assert view["suggestion"]["text"] == "Dr. Test Rao suggests Mid - TEST ONLY"
    assert view["suggestion"]["lab"]["id"] == str(w.mid.member_id)
    r = await client.post("/api/v1/patient/order/confirm", headers=patient)
    assert r.status_code == 200 and r.json()["status"] == "SENT" and r.json()["lab"]["id"] == str(w.mid.member_id)
    assert r.json()["total_price_rupees"] == "1700.00"
    send = (await owner_conn.execute(text(
        "SELECT choice_mode, chosen_by, evidence, evidence_actor_type, evidence_actor, evidence_ref "
        "FROM order_sends WHERE order_id = :o"), {"o": o["id"]})).one()
    assert (send.choice_mode, send.chosen_by, send.evidence, send.evidence_actor_type) == (
        "DOCTOR_PRESELECTED", "DOCTOR_WITH_PATIENT_AGREEMENT", "PATIENT_LINK_OTP", "PATIENT_LINK")
    assert send.evidence_actor.startswith("patient_link:") and send.evidence_ref is not None
    session = (await owner_conn.execute(text("SELECT challenge_id FROM patient_sessions WHERE id = :s"),
                                        {"s": send.evidence_ref})).scalar_one()
    assert session is not None  # the evidence leads to the OTP the patient entered
    event = (await owner_conn.execute(text("SELECT seq, from_status, to_status, door, actor_type FROM order_events "
                                           "WHERE order_id = :o AND seq = 2"), {"o": o["id"]})).one()
    assert tuple(event) == (2, "AWAITING_PATIENT_CONFIRMATION", "SENT", "PATIENT_LINK", "PATIENT_LINK")
    r = await client.post("/api/v1/patient/order/confirm", headers=patient)
    assert r.status_code == 409


async def test_patient_chooses_another_lab_than_suggested(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300131"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "DOCTOR_PRESELECTED", w.mid, phone=phone))
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.far.member_id)}, headers=patient)
    assert r.status_code == 200 and r.json()["lab"]["id"] == str(w.far.member_id)
    row = (await owner_conn.execute(text("SELECT o.choice_mode, o.chosen_by, s.evidence FROM orders o "
                                         "JOIN order_sends s ON s.id = o.current_send_id WHERE o.id = :o"),
                                    {"o": o["id"]})).one()
    assert tuple(row) == ("DOCTOR_PRESELECTED", "PATIENT", "PATIENT_LINK_OTP")


async def test_patient_list_is_the_same_list_without_doctor_marks(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    _doctor, doctor = await doctor_session(client, owner_conn, w.clinic.member_id, "9000072001",
                                           registration="KA/ORD/9")
    await client.post("/api/v1/lab-shortlist", json={"lab_id": str(w.far.member_id)}, headers=B(doctor))
    phone = "+919812300141"
    o = await place(client, B(doctor), body(phone=phone))
    patient = await open_order(client, phone)
    for sort in ("distance", "price"):
        theirs = (await client.get("/api/v1/lab-list", params={"tests": "CBC,HBA1C,LIPID", "pincode": "560034",
                                                               "sort": sort}, headers=B(doctor))).json()
        r = await client.get("/api/v1/patient/order/labs", params={"pincode": "560034", "sort": sort},
                             headers=patient)
        assert r.status_code == 200, r.text
        mine = r.json()
        assert [i["lab_id"] for i in mine["items"]] == [i["lab_id"] for i in theirs["items"]]
        assert all("doctor_shortlisted" not in i for i in mine["items"])
        assert any(i["doctor_shortlisted"] for i in theirs["items"])  # the doctor sees the mark; the patient never
    named = (await client.get("/api/v1/patient/order/labs", params={"pincode": "560034", "name": "near"},
                              headers=patient)).json()
    assert [i["lab_id"] for i in named["items"]] == [str(w.near.member_id)] and named["name_search_within_radius"]
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.near.member_id)}, headers=patient)
    assert r.json()["status"] == "SENT"
    prices = (await owner_conn.execute(text(
        "SELECT t.code, p.price_paise FROM order_send_prices p JOIN order_sends s ON s.id = p.send_id "
        "JOIN catalogue_tests t ON t.id = p.test_id WHERE s.order_id = :o ORDER BY t.code"), {"o": o["id"]})).all()
    assert [tuple(p) for p in prices] == [("CBC", 30_000), ("HBA1C", 50_000), ("LIPID", 60_000)]
    # The lab changes its price afterwards: the order keeps the price of the moment it was sent.
    await client.put("/api/v1/members/me/tests/CBC", json={"price_paise": 99_000}, headers=H(w.near))
    assert (await client.get("/api/v1/patient/order", headers=patient)).json()["total_price_rupees"] == "1400.00"


async def test_decide_later_gives_a_code_stored_only_as_a_hash(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300151"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "DOCTOR_PRESELECTED", w.mid, phone=phone))
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/decide-later", headers=patient)
    assert r.status_code == 200, r.text
    code = r.json()["order_code"]
    assert re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}", code) and r.json()["status"] == \
        "AWAITING_PATIENT_CHOICE"
    [(_template, text_)] = [(t, b) for t, b in await messages_to(phone) if t == "ORDER_CODE"]
    assert code in text_
    stored = (await owner_conn.execute(text("SELECT code_digest FROM orders WHERE id = :o"), {"o": o["id"]}))\
        .scalar_one()
    assert stored and code.replace("-", "") not in stored and len(stored) == 64
    events = (await owner_conn.execute(text("SELECT kind, to_status, reason FROM order_events WHERE order_id = :o "
                                            "ORDER BY seq"), {"o": o["id"]})).all()
    assert [tuple(e) for e in events] == [("STATUS_CHANGED", "AWAITING_PATIENT_CONFIRMATION", None),
                                          ("STATUS_CHANGED", "AWAITING_PATIENT_CHOICE", "DECIDED_LATER"),
                                          ("CODE_ISSUED", "AWAITING_PATIENT_CHOICE", None)]
    assert (await client.get("/api/v1/patient/order", headers=patient)).json()["code_active"] is True
    # Choosing a lab after all kills the code.
    await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.near.member_id)}, headers=patient)
    assert (await owner_conn.execute(text("SELECT code_digest FROM orders WHERE id = :o"), {"o": o["id"]}))\
        .scalar_one() is None


async def test_patient_cancels_before_collection(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300161"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone))
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/cancel", headers=patient)
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED" and r.json()["can_cancel"] is False
    event = (await owner_conn.execute(text("SELECT reason, door, lab_member_id FROM order_events WHERE order_id = :o "
                                           "ORDER BY seq DESC LIMIT 1"), {"o": o["id"]})).one()
    assert (event.reason, event.door, event.lab_member_id) == ("CANCELLED_BY_PATIENT", "PATIENT_LINK",
                                                               w.near.member_id)
    assert "ORDER_CANCELLED" not in [t for t, _b in await messages_to(phone)]  # the patient did it themselves


async def test_send_rechecks_the_lab_its_offers_and_the_sender(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300171"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    patient = await open_order(client, phone)
    listed = (await client.get("/api/v1/patient/order/labs", params={"pincode": "560034"}, headers=patient)).json()
    assert str(w.near.member_id) in [i["lab_id"] for i in listed["items"]]
    # The offer is withdrawn between the list and the choice.
    await client.post("/api/v1/members/me/tests/LIPID/withdraw", headers=H(w.near))
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.near.member_id)}, headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "LAB_DOES_NOT_OFFER_ALL_TESTS"
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' "
                                  "WHERE id = :l"), {"l": w.mid.member_id})
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.mid.member_id)}, headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "LAB_CANNOT_RECEIVE"
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.clinic.member_id)}, headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "LAB_CANNOT_RECEIVE"  # not a lab: same answer
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' "
                                  "WHERE id = :c"), {"c": w.clinic.member_id})
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.far.member_id)}, headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "SENDER_NOT_SENDABLE"
    assert await count(owner_conn, "SELECT count(*) FROM order_sends WHERE order_id = :o", o=o["id"]) == 0


async def test_patient_moves_an_order_the_lab_has_not_accepted(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300181"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone))
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.mid.member_id)}, headers=patient)
    assert r.status_code == 200 and r.json()["lab"]["id"] == str(w.mid.member_id)
    events = (await owner_conn.execute(text("SELECT seq, from_status, to_status, reason, lab_member_id "
                                            "FROM order_events WHERE order_id = :o ORDER BY seq"),
                                       {"o": o["id"]})).all()
    assert [tuple(e) for e in events] == [
        (1, None, "SENT", None, w.near.member_id),
        (2, "SENT", "AWAITING_PATIENT_CHOICE", "PATIENT_CHANGED_LAB", w.near.member_id),
        (3, "AWAITING_PATIENT_CHOICE", "SENT", None, w.mid.member_id)]
    sends = (await owner_conn.execute(text("SELECT seq_no, end_reason FROM order_sends WHERE order_id = :o "
                                           "ORDER BY seq_no"), {"o": o["id"]})).all()
    assert [tuple(s) for s in sends] == [(1, "PATIENT_CHANGED_LAB"), (2, None)]
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.mid.member_id)}, headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ALREADY_AT_THIS_LAB"


async def test_no_silent_auto_send(client, make_member_key, owner_conn):
    """A doctor's pre-selection never reaches the lab without the tick or the patient's own confirmation (§4.3)."""
    w = await world(client, make_member_key, owner_conn)
    for agreed in (None, False):
        await place(client, key_headers(w.clinic), body(w.doctor_id, "DOCTOR_PRESELECTED", w.mid, agreed=agreed,
                                                        phone="+919812300191"))
    assert await count(owner_conn, "SELECT count(*) FROM order_sends") == 0
    assert await count(owner_conn, "SELECT count(*) FROM orders WHERE lab_member_id IS NOT NULL") == 0
    assert await count(owner_conn, "SELECT count(*) FROM orders WHERE status = 'AWAITING_PATIENT_CONFIRMATION'") == 2
