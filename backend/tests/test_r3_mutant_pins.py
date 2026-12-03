"""Plan 06 round 3, the coordinator's mutation run: a pin for each surviving mutant that is not equivalent."""

from __future__ import annotations

import json

from tests.abdm_helpers import ABHA_ADDRESS, ABHA_NUMBER, abdm_order
from tests.test_abdm_callback_tokens import _good_headers, _lab, _last
from tests.test_abdm_discovery import BORN
from tests.test_abdm_r3_person import OTHER_NUMBER, _bindings, _patient_m1, _profile
from tests.test_patient_links import open_order

NOTIFY = "/abdm/api/v3/consent/request/hip/notify"


async def test_a_consent_notice_for_a_facility_we_neither_serve_nor_hold_is_dropped_unread(fake_gateway,
                                                                                           make_member_key, owner_conn):
    """Mutant receive_holds_any: the receive-time exception for consent notices (security M-1: a facility whose
    artefacts we HOLD) must not let in a notice for any other facility — it is dropped FOREIGN_FACILITY before its body
    is read, never stored for the inbox."""
    import httpx
    await _lab(make_member_key, owner_conn)
    body = {"notification": {"consentId": "c-foreign-1", "status": "REVOKED"}}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_gateway.our_app),
                                 base_url="http://ours.test") as http:
        r = await http.post(NOTIFY, content=json.dumps(body),
                            headers=_good_headers(fake_gateway, **{"X-HIP-ID": "IN9999999999"}))
    assert r.status_code == 202
    row = await _last(owner_conn)
    assert (row.status, row.drop_reason, row.body_encrypted) == ("DROPPED", "FOREIGN_FACILITY", None)


async def test_a_self_named_abha_number_binds_only_if_the_profile_is_that_number(client, make_member_key, owner_conn,
                                                                                 fake_gateway):
    """Mutant confirm_attempt_digest_ignored: on an order sent without an ABHA the patient names their number; ABDM's
    login answers with that account, but the PROFILE fetched with its token carries ANOTHER number (same person's
    details) → 409 ABHA_DIFFERS, nothing bound. The number the code was sent for is the only one that may bind."""
    phone = "+919812340401"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None, address=None,
                                          patient_over=BORN)
    fake_gateway.state.accounts = [{"ABHANumber": ABHA_NUMBER, "preferredAbhaAddress": ABHA_ADDRESS,
                                    "name": "Meena Test"}]
    try:
        await _profile(fake_gateway, ABHANumber=OTHER_NUMBER, preferredAbhaAddress=ABHA_ADDRESS)
        patient = await open_order(client, phone)
        r = await _patient_m1(client, patient, supplied=ABHA_NUMBER, agree=True)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_DIFFERS", r.text
        assert await _bindings(owner_conn, order_id) == 0
    finally:
        fake_gateway.state.accounts = None


async def test_a_used_link_code_sent_again_is_refused(client, make_member_key, owner_conn, fake_gateway):
    """A link code is used once: the same code confirmed again after it linked is refused, and the order keeps one
    link method. (Data mutant D2-20 — the ``consumed_at IS NULL`` guard dropped from ``_consume`` — is ruled
    EQUIVALENT: a later confirm is refused by the code check itself, and two confirms at the same instant are probed
    to give one link + one ABDM-1011 either way, held by the order lock and ``eligible``. This test pins the single
    use through the code check.)"""
    from tests.test_abdm_discovery import _confirm, _init, _link_code, _order, _rows
    from tests.test_abdm_r2_discovery import _offer_and_init
    phone = "+919812340402"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    init = await _init(fake_gateway, await _offer_and_init(fake_gateway, phone))
    ref = init["link"]["referenceNumber"]
    code = (await _link_code(phone))[:6]
    first = await _confirm(fake_gateway, ref, code)
    assert "error" not in first, first
    again = await _confirm(fake_gateway, ref, code)
    assert again.get("error"), again
    assert (await _rows(owner_conn, order_id))[0] == ["ABDM_LOGIN_DISCOVERY"]
