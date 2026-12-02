"""Plan 06 review round 3, push-time security review (coordinator ruling Q-R3-SR1): an ABHA-route answer is the answer
of the holder of ONE ABHA address — the patient's own verify route with an M1 code to that ABHA's mobile
(ABHA_HOLDER_OTP) or a link from that ABHA's own app (ABDM_PHR_LINK). When that binding is released (the sender's
correction, or the operator's wrong-ABHA mark) and the order is bound to ANOTHER ABHA, that answer is no longer anyone's
answer about the new ABHA: it stops counting, and the order's answer is the latest one that still counts (an earlier
"no" through the order's link comes back). The order-phone holder's own answer through the order's link (ORDER_PHONE_LINK)
is about "your ABHA", not an address, and keeps counting."""

from __future__ import annotations

import uuid

from sqlalchemy import text

from tests.abdm_helpers import abdm_order, patient_answers, patient_verifies
from tests.test_abdm_discovery import BORN
from tests.test_abdm_r3_person import OTHER_NUMBER, _idem, _profile
from tests.test_patient_links import open_order


async def _gate(order_id):
    from app.abdm import policy
    from app.db import SessionLocal
    from app.orders.models import Order
    async with SessionLocal() as db:
        order = await db.get(Order, uuid.UUID(str(order_id)))
        g = await policy.order_gate(db, order, gate="link")
        row = await policy.effective_answer(db, order)
        return g, (None if row is None else (row.channel.value, row.decision.value))


async def _correct_to_other_abha(client, fake_gateway, w, order_id, patient):
    from tests.orders_helpers import key_headers
    r = await client.patch(f"/api/v1/orders/{order_id}/abha",
                           json={"abha_number": OTHER_NUMBER, "abha_address": "meena.right@sbx"},
                           headers={**key_headers(w.clinic), **_idem()})
    assert r.status_code == 200, r.text
    await _profile(fake_gateway, ABHANumber=OTHER_NUMBER, preferredAbhaAddress="meena.right@sbx")
    out = await patient_verifies(client, patient)                     # binds the NEW ABHA; no answer given with it
    assert out["verified"] is True and out["abha_mask"].endswith("3333")


async def test_a_holders_yes_for_the_released_abha_never_counts_for_the_new_one(client, make_member_key, owner_conn,
                                                                                 fake_gateway):
    phone = "+919812340301"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, ready=False, patient_over=BORN)
    patient = await open_order(client, phone)
    await patient_verifies(client, patient, agree=True)              # ABHA_HOLDER_OTP AGREED, for the first ABHA
    g, answer = await _gate(order_id)
    assert g.agreed is True and answer == ("ABHA_HOLDER_OTP", "AGREED")
    await _correct_to_other_abha(client, fake_gateway, w, order_id, patient)
    g, answer = await _gate(order_id)
    assert g.binding is not None and g.binding.abha_mask.endswith("3333")
    assert answer is None and g.agreed is False                      # nobody has answered for the new ABHA
    rows = (await owner_conn.execute(text("SELECT channel::text FROM abha_agreements WHERE order_id = :o"),
                                     {"o": order_id})).scalars().all()
    assert rows == ["ABHA_HOLDER_OTP"]                               # append-only: the old answer is kept, not counted


async def test_an_earlier_no_through_the_order_link_comes_back(client, make_member_key, owner_conn, fake_gateway):
    phone = "+919812340302"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, ready=False, patient_over=BORN)
    patient = await patient_answers(client, phone, agree=False)      # ORDER_PHONE_LINK DECLINED
    await patient_verifies(client, patient, agree=True)              # then ABHA_HOLDER_OTP AGREED (latest wins)
    assert (await _gate(order_id))[1] == ("ABHA_HOLDER_OTP", "AGREED")
    await _correct_to_other_abha(client, fake_gateway, w, order_id, patient)
    g, answer = await _gate(order_id)
    assert answer == ("ORDER_PHONE_LINK", "DECLINED") and g.agreed is False


async def test_the_phone_holders_own_yes_keeps_counting_after_a_correction(client, make_member_key, owner_conn,
                                                                          fake_gateway):
    phone = "+919812340303"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, ready=False, patient_over=BORN)
    patient = await patient_answers(client, phone, agree=True)       # ORDER_PHONE_LINK AGREED ("your ABHA")
    await patient_verifies(client, patient)
    await _correct_to_other_abha(client, fake_gateway, w, order_id, patient)
    g, answer = await _gate(order_id)
    assert answer == ("ORDER_PHONE_LINK", "AGREED") and g.agreed is True and g.binding is not None


async def test_a_phr_link_yes_stops_counting_once_the_operator_marks_its_abha_wrong(client, make_member_key, owner_conn,
                                                                                  fake_gateway, monkeypatch,
                                                                                  operator_key):
    from app.config import get_settings
    from tests.test_abdm_discovery import _confirm, _discover, _init, _link_code, _order, _rows
    from tests.test_abdm_r3_person import OP
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    phone = "+919812340304"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, agree=None)
    init = await _init(fake_gateway, await _discover(fake_gateway))
    code = (await _link_code(phone))[:6]
    confirmed = await _confirm(fake_gateway, init["link"]["referenceNumber"], code)
    assert "error" not in confirmed
    assert (await _rows(owner_conn, order_id))[2] == ["ABDM_PHR_LINK"]
    assert (await _gate(order_id))[1] == ("ABDM_PHR_LINK", "AGREED")
    r = await client.post(f"/api/v1/admin/abdm/orders/{order_id}/wrong-abha",
                          json={"reason_code": "ANOTHER_PERSONS_ABHA"}, headers=OP(operator_key))
    assert r.status_code == 200, r.text
    g, answer = await _gate(order_id)
    assert answer is None and g.agreed is False and g.binding is None
