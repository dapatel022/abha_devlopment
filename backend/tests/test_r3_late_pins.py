"""Plan 06 review round 3 — two builder pins written during the mutation run (B3-15, B3-16): a care context marked
WRONG_PATIENT never moves again, whatever ABDM sends late. Kept in their own module (the mutation runner's file globs
read the round-3 modules first; these joined after the run started)."""

from __future__ import annotations

from sqlalchemy import text

from tests.abdm_helpers import abdm_order, drain, patient_answers, patient_verifies
from tests.test_abdm_discovery import BORN
from tests.test_abdm_r3_person import OP, OTHER_NUMBER, _cc_states, _idem


async def test_b3_a_late_token_error_for_a_marked_care_context_is_processed_quietly(client, make_member_key, owner_conn,
                                                                                   fake_gateway):
    """S-1 (R3-4): the token request for the old ABHA is answered with an ERROR only after the sender's PATCH marked its
    care context WRONG_PATIENT — the answer is processed (DONE) and the care context stays WRONG_PATIENT (it never moves
    again; before the guard the late error tried LINK_FAILED and the database refused it, so the callback failed)."""
    from tests.orders_helpers import key_headers
    phone = "+919812340107"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, patient_over=BORN)
    patient = await patient_answers(client, phone)
    await fake_gateway.control.post("/_control/answer-next", json={"op": "GENERATE_LINK_TOKEN", "answer": "ABDM-1204"})
    await fake_gateway.control.post("/_control/chaos", json={"hold": True})
    await patient_verifies(client, patient)
    await drain()
    p = await client.patch(f"/api/v1/orders/{order_id}/abha",
                           json={"abha_number": OTHER_NUMBER, "abha_address": "meena.right@sbx"},
                           headers={**key_headers(w.clinic), **_idem()})
    assert p.status_code == 200, p.text
    await fake_gateway.control.post("/_control/release")
    await fake_gateway.control.post("/_control/chaos", json={"hold": False})
    await drain()
    assert await _cc_states(owner_conn, order_id) == ["WRONG_PATIENT"]
    callbacks = (await owner_conn.execute(text("SELECT status::text FROM abdm_callbacks WHERE kind = 'ON_GENERATE_TOKEN'"))
                 ).scalars().all()
    assert callbacks == ["DONE"]


async def test_b3_an_abha_app_never_links_a_care_context_marked_wrong_patient(client, make_member_key, owner_conn,
                                                                              fake_gateway, operator_key):
    """S-1 (R3-4): an order linked from the ABHA app (ABDM's login + its verified number) is marked WRONG_PATIENT by the
    operator; the same ABHA app then asks to link that care context again (link init naming it) — the init is
    refused, no code is texted, nothing is bound again, and the care context stays WRONG_PATIENT."""
    from tests.orders_helpers import messages_to
    from tests.test_abdm_discovery import _init, _order
    from tests.test_abdm_r1_discovery import _link_from_the_abha_app
    phone = "+919812340108"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    first = await _link_from_the_abha_app(fake_gateway, phone)
    assert "error" not in first, first
    reference = (await owner_conn.execute(text("SELECT reference FROM abdm_care_contexts WHERE order_id = :o"),
                                          {"o": order_id})).scalars().all()
    r = await client.post(f"/api/v1/admin/abdm/orders/{order_id}/wrong-abha", json={"reason_code": "PATIENT_REPORTED"},
                          headers=OP(operator_key))
    assert r.status_code == 200, r.text
    patient_ref = (await owner_conn.execute(text(
        "SELECT p.reference FROM abdm_care_contexts c JOIN abdm_patient_refs p ON p.id = c.patient_ref_id WHERE "
        "c.order_id = :o"), {"o": order_id})).scalar_one()
    found = {"patient": [{"referenceNumber": patient_ref, "careContexts": [{"referenceNumber": x} for x in reference]}]}
    codes_before = len([b for t, b in await messages_to(phone) if t == "ABDM_LINK_OTP"])
    init = await _init(fake_gateway, found)
    # The marked care context is not offered: the init is refused (no match) and the patient is NOT texted a code for
    # a link that could never happen.
    assert "error" in init, init
    assert len([b for t, b in await messages_to(phone) if t == "ABDM_LINK_OTP"]) == codes_before
    assert await _cc_states(owner_conn, order_id) == ["WRONG_PATIENT"]
    bound = (await owner_conn.execute(text(
        "SELECT count(*) FROM abha_verifications v WHERE v.order_id = :o AND NOT EXISTS (SELECT 1 FROM "
        "abha_binding_releases r WHERE r.verification_id = v.id) AND v.method::text <> 'DISCOVERY_LINK'"),
        {"o": order_id})).scalar_one()
    assert bound == 0
    failed = (await owner_conn.execute(text("SELECT count(*) FROM abdm_callbacks WHERE kind IN ('LINK_INIT', "
                                            "'LINK_CONFIRM') AND status = 'FAILED'"))).scalar_one()
    assert failed == 0
