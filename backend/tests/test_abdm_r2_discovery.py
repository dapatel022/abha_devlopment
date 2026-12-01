"""Plan 06 review round 2 — discovery and the link from the ABHA app (fix list Q-3, Q-9, Q-10, Q-15; security minors
M-2, M-8; data minor M-2; data survivors D2-18, D2-19, D2-20).

Q-15 (tightens P-1): discovery may bind an order ONLY when ABDM's request carries a VERIFIED ABHA number — and only an
order that carries an ABHA identifier (the number must be the order's, C-13; an address must be the logged-in one).
Demographics plus the order phone's code never bind, under any policy. An order with no ABHA identifier is linked by the
patient's own M1 check on their results page (Q-5), never by discovery.
Q-3: ABDM's SMS goes only to orders discovery could then find (a birth date AND an ABHA identifier); names are compared
fairly (case, spacing, punctuation and dots ignored, initials, and — when ABDM verified the order's own ABHA number —
the first given name plus every other word of one name in the other).
Q-9: candidates newest first, only orders with a current report not yet linked to the requesting address, at most 50.
Q-10: an ON_DISCOVER reply is never sent late — not by a 1016 replacement, not by the operator's retry.

Each test was written BEFORE its fix and seen to fail on the code before it (round2-red.log)."""

from __future__ import annotations

import asyncio
import time

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.abdm_helpers import ABHA_ADDRESS, ABHA_NUMBER, HFR_A, abdm_order, drain, insert_request, ledger
from tests.test_abdm_discovery import BORN, _cc, _confirm, _discover, _found, _init, _link_code, _order, _rows
from tests.test_patient_links import open_order


async def _sms(fake, phone):
    return [s for s in fake.received("SMS_NOTIFY") if s.body["notification"]["phoneNo"] == phone[-10:]]


async def _verified_numbers(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT method::text, abha_mask FROM abha_verifications WHERE order_id = :o "
                                          "ORDER BY seq"), {"o": order_id})).all()


# ================================================================================================ Q-15
async def test_a_self_made_abha_with_the_patients_typed_details_binds_nothing(client, make_member_key, owner_conn,
                                                                              fake_gateway, monkeypatch):
    """Q-15 / security I-3 (the reviewer's probe): an order with NO ABHA identifier, STRICT_UNLESS_DECLINED, never
    asked. Whoever holds the order phone makes an ABHA address with the patient's name, gender and birth year typed in:
    not offered — with no verified number, and with one — and nothing is bound, so the real patient's own M1 check on
    the results page can still bind the order."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    phone = "+919812334001"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, agree=None, verify=False,
                                          number=None)
    for number in (None, "91-7777-6666-5555"):
        found = await _discover(fake_gateway, mobile=phone[-10:], address="made.up.by.holder@sbx", number=number)
        assert _found(found) == [], number
    assert await _verified_numbers(owner_conn, order_id) == []
    assert await _cc(owner_conn, order_id) is None


async def test_the_phone_code_and_demographics_never_bind_without_a_verified_number(client, make_member_key,
                                                                                    owner_conn, fake_gateway):
    """Q-15: an order carrying only an ABHA ADDRESS (no number), agreed: ABDM's login of exactly that address with the
    patient's demographics and the order phone — but no verified ABHA number — is not offered. With a verified number
    it is, and the binding records that number."""
    phone = "+919812334011"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None, address="addr.only@sbx",
                                         patient_over=BORN)
    await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=await open_order(client, phone))
    assert r.status_code == 200, r.text
    await drain()
    assert _found(await _discover(fake_gateway, mobile=phone[-10:], address="addr.only@sbx", number=None)) == []
    found = await _discover(fake_gateway, mobile=phone[-10:], address="addr.only@sbx", number=ABHA_NUMBER)
    assert _found(found)
    init = await _init(fake_gateway, found, address="addr.only@sbx")
    done = await _confirm(fake_gateway, init["link"]["referenceNumber"], (await _link_code(phone))[:6])
    assert "error" not in done, done
    rows = await _verified_numbers(owner_conn, order_id)
    assert [r[0] for r in rows] == ["ABDM_LOGIN_DISCOVERY"] and rows[0][1] is not None and rows[0][1].endswith("0123")
    del w


async def test_an_order_with_no_abha_identifier_is_never_bound_by_discovery(client, make_member_key, owner_conn,
                                                                            fake_gateway, monkeypatch):
    """Q-15 replaces round 1's C-13 no-identifier test: even with ABDM's verified number, the strict match and the
    order phone's code, an order sent with no ABHA is not linked from the ABHA app (the patient's own M1 check is)."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    phone = "+919812334021"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None, address=None,
                                          patient_over=BORN)
    await drain()
    assert _found(await _discover(fake_gateway, mobile=phone[-10:], number=ABHA_NUMBER)) == []
    assert await _cc(owner_conn, order_id) is None


async def test_the_discovery_binding_records_abdms_verified_number(client, make_member_key, owner_conn,
                                                                   fake_gateway):
    """Q-15 / security I-3 fix: the ABDM_LOGIN_DISCOVERY verification names the number ABDM verified."""
    from tests.test_abdm_r1_discovery import _link_from_the_abha_app
    phone = "+919812334031"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    done = await _link_from_the_abha_app(fake_gateway, phone)
    assert "error" not in done, done
    rows = await _verified_numbers(owner_conn, order_id)
    assert rows == [("ABDM_LOGIN_DISCOVERY", "XXXX-XXXX-XX-0123")]


async def test_the_database_refuses_a_discovery_binding_without_a_verified_number(client, make_member_key,
                                                                                  owner_conn, fake_gateway,
                                                                                  db_session):
    """Q-15 + security M-2 in the database: an ABDM_LOGIN_DISCOVERY row needs a number, a DISCOVER that offered this
    order's care context at the same facility, and the LINK_CONFIRM that carried it."""
    from tests.test_abdm_r1_discovery import _link_from_the_abha_app
    phone = "+919812334041"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    assert "error" not in await _link_from_the_abha_app(fake_gateway, phone)
    _w2, other, _r2, _p2 = await _order(client, make_member_key, owner_conn, "+919812334042", verify=False,
                                        hip="LabB NET", hfr="IN2910000002")
    ids = (await owner_conn.execute(text(
        "SELECT (SELECT id FROM abdm_callbacks WHERE kind = 'LINK_CONFIRM' AND status = 'DONE' ORDER BY received_at "
        "DESC LIMIT 1), (SELECT id FROM abdm_callbacks WHERE kind = 'DISCOVER' AND status = 'DONE' ORDER BY "
        "received_at DESC LIMIT 1), (SELECT id FROM abdm_care_contexts WHERE order_id = :o)"), {"o": order_id})).one()
    confirm, discover, cc = ids
    cols = ("abha_address_digest, abha_address_encrypted, abha_address_mask, hmac_key_fp, enc_key_fp")
    for label, oid, cb, with_number in (("another order", other, confirm, True), ("no number", order_id, confirm, False),
                                        ("a DISCOVER as the confirm", order_id, discover, True)):
        number = ", abha_digest, abha_encrypted, abha_mask" if with_number else ""
        nested = await db_session.begin_nested()
        with pytest.raises(DBAPIError):
            await db_session.execute(text(
                f"INSERT INTO abha_verifications (order_id, method, callback_id, {cols}{number}) SELECT :o, "
                f"'ABDM_LOGIN_DISCOVERY', :c, {cols}{number} FROM abha_verifications WHERE order_id = :src LIMIT 1"),
                {"o": oid, "c": cb, "src": order_id})
            pytest.fail(label)
        await nested.rollback()
    for label, cb, when in (("a LINK_CONFIRM as the discovery", confirm, "now()"),
                            ("a future time", discover, "now() + interval '1 day'")):
        nested = await db_session.begin_nested()
        with pytest.raises(DBAPIError):
            await db_session.execute(text(
                "INSERT INTO abdm_discovery_matches (callback_id, care_context_id, matched_by, created_at) VALUES "
                f"(:cb, :cc, 'ABDM_DEMOGRAPHICS', {when})"), {"cb": cb, "cc": cc})
            pytest.fail(label)
        await nested.rollback()


# ================================================================================================ Q-3
@pytest.mark.parametrize("name, relaxed, strict", [
    ("Meena T", True, True),                 # an initial matches its full name when the other words agree
    ("Test Meena", False, False),            # the first given name differs: never
    ("Meena Kumari Test", True, False),      # a middle name: only when ABDM verified the order's own number
    ("Meena Test.", True, True),             # a full stop is punctuation
    ("  MEENA   test ", True, True),
    ("M T", False, False),                   # initials alone never match: one whole word must agree
])
def test_names_are_compared_fairly(name, relaxed, strict):
    """Q-3 (spec I-3, Q-2): the name rule, both ways. ``relaxed`` = ABDM verified the order's own ABHA number."""
    from app.abdm.discovery import names_match
    assert names_match("Meena Test", name, number_matches=True) is relaxed
    assert names_match("Meena Test", name, number_matches=False) is strict


@pytest.mark.parametrize("name, with_number, without_number", [
    ("Meena T", True, True), ("Test Meena", False, False), ("Meena Kumari Test", True, False),
    ("Meena Test.", True, True)])
async def test_the_four_spellings_through_discovery(client, make_member_key, owner_conn, fake_gateway, name,
                                                    with_number, without_number):
    """Q-3 through the real path. WITH a matching number: the order carries ABHA number N and ABDM verified N. WITHOUT
    a matching number: the order carries only an ABHA address (ABDM's login of it, with some other verified number)."""
    suffix = {"Meena T": 1, "Test Meena": 2, "Meena Kumari Test": 3, "Meena Test.": 4}[name]
    phone = f"+91981233405{suffix}"
    _w, _o, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    found = await _discover(fake_gateway, mobile=phone[-10:], name=name, number=ABHA_NUMBER,
                            address=f"spell{suffix}.r2@sbx")
    assert bool(_found(found)) is with_number
    phone2 = f"+91981233406{suffix}"
    address = f"only{suffix}.r2@sbx"
    await abdm_order(client, make_member_key, owner_conn, phone2, number=None, address=address, patient_over=BORN,
                     hip="LabB NET", hfr="IN2910000002")
    r = await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=await open_order(client, phone2))
    assert r.status_code == 200, r.text
    await drain()
    found = await _discover(fake_gateway, mobile=phone2[-10:], name=name, number="91-4455-6677-8812", address=address,
                            hip="IN2910000002")
    assert bool(_found(found)) is without_number


async def test_an_age_only_order_gets_no_abdm_text(client, make_member_key, owner_conn, fake_gateway):
    """Q-3 / spec I-3: discovery can never find an order with only an age (no year of birth to match), so ABDM is never
    asked to text its patient; with a birth date it is."""
    phone = "+919812334071"
    await abdm_order(client, make_member_key, owner_conn, phone, address=None)          # age 42, number, no birth date
    await patient_answers_ok(client, phone)
    await drain()
    assert await _sms(fake_gateway, phone) == []
    phone2 = "+919812334072"
    await abdm_order(client, make_member_key, owner_conn, phone2, address=None, patient_over=BORN, hip="LabB NET",
                     hfr="IN2910000002")
    await patient_answers_ok(client, phone2)
    await drain()
    assert len(await _sms(fake_gateway, phone2)) == 1


async def test_an_order_with_no_abha_identifier_gets_no_abdm_text(client, make_member_key, owner_conn, fake_gateway,
                                                                  monkeypatch):
    """Q-3 + Q-15: a birth date but no ABHA identifier — discovery never binds such an order, so no text."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_SMS_NOTIFY_POLICY", "ALWAYS")
    phone = "+919812334073"
    await abdm_order(client, make_member_key, owner_conn, phone, number=None, address=None, patient_over=BORN)
    await drain()
    assert await _sms(fake_gateway, phone) == []


async def patient_answers_ok(client, phone):
    r = await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=await open_order(client, phone))
    assert r.status_code == 200, r.text


# ================================================================================================ Q-9
async def _second_order(client, w, phone, *, report=True):
    from tests.orders_helpers import body, key_headers, place
    from tests.results_helpers import H, add_report
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone,
                                                        abha_number=ABHA_NUMBER, **{**BORN}))
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))).status_code == 200
    if report:
        await add_report(client, H(w.near), o["id"], ["CBC", "HBA1C", "LIPID"])
        await patient_answers_ok(client, phone)
    return o["id"]


async def test_with_one_slot_the_newest_reported_order_is_offered(client, make_member_key, owner_conn, fake_gateway,
                                                                  monkeypatch):
    """Q-9 (data I-3): two reported orders on the same phone at the same lab, one candidate slot → the NEWER."""
    from app.abdm import discovery
    phone = "+919812334081"
    w, older, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    newer = await _second_order(client, w, phone)
    await drain()
    monkeypatch.setattr(discovery, "MAX_CANDIDATES", 1)
    found = _found(await _discover(fake_gateway, mobile=phone[-10:], number=ABHA_NUMBER))
    assert found == [(await _cc(owner_conn, newer))[0]]
    assert await _cc(owner_conn, older) is None


async def test_an_order_without_a_current_report_never_takes_a_slot(client, make_member_key, owner_conn,
                                                                    fake_gateway, monkeypatch):
    """Q-9: the newer order has no report yet → the older reported one is offered."""
    from app.abdm import discovery
    phone = "+919812334082"
    w, older, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    await _second_order(client, w, phone, report=False)
    monkeypatch.setattr(discovery, "MAX_CANDIDATES", 1)
    found = _found(await _discover(fake_gateway, mobile=phone[-10:], number=ABHA_NUMBER))
    assert found == [(await _cc(owner_conn, older))[0]]


async def test_an_order_already_linked_to_the_address_never_takes_a_slot(client, make_member_key, owner_conn,
                                                                         fake_gateway, monkeypatch):
    """Q-9 (ledger Ruling R2-9): the newer order is already LINKED to the requesting address → the older unlinked one
    is still offered (an order linked to the address is ranked last, never ahead of an unlinked one)."""
    from app.abdm import discovery
    from tests.abdm_helpers import patient_verifies
    phone = "+919812334083"
    w, older, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    newer = await _second_order(client, w, phone)
    patient = await open_order(client, phone)          # the newest order's link
    await patient_verifies(client, patient)
    await drain()
    assert (await _cc(owner_conn, newer))[1] == "LINKED"
    monkeypatch.setattr(discovery, "MAX_CANDIDATES", 1)
    found = _found(await _discover(fake_gateway, mobile=phone[-10:], number=ABHA_NUMBER, address=ABHA_ADDRESS))
    assert (await _cc(owner_conn, older))[0] in found


async def test_sixty_earlier_orders_never_hide_a_new_report(client, make_member_key, owner_conn, fake_gateway):
    """Q-9 (data probe N3): 60 earlier orders of the same patient at the same lab on the same phone, then a new
    report: the new report is found."""
    phone = "+919812334084"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    cols = [c for c in (await owner_conn.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'orders' AND table_schema = 'public' "
        "AND is_generated = 'NEVER' AND identity_generation IS NULL ORDER BY ordinal_position"))).scalars()]
    picks = {"id": "gen_random_uuid()", "code_digest": "NULL", "status": "'SENT'",
             "created_at": "orders.created_at - make_interval(days => g)"}
    select_list = ", ".join(picks.get(c, c) for c in cols)
    await owner_conn.execute(text(f"INSERT INTO orders ({', '.join(cols)}) SELECT {select_list} FROM orders, "
                                  "generate_series(1, 60) g WHERE orders.id = :o"), {"o": order_id})
    assert len(_found(await _discover(fake_gateway, mobile=phone[-10:], number=ABHA_NUMBER))) == 1


# ================================================================================================ Q-10
async def test_a_1016_never_sends_an_on_discover_after_the_budget(client, make_member_key, owner_conn, fake_gateway,
                                                                  monkeypatch):
    """Q-10 / data I-4 (probe N2): a 1016 on the reply makes a replacement that still names its DISCOVER, so its gate
    measures from the DISCOVER's receipt — the reply never leaves after the budget."""
    from app.abdm import dispatcher, inbox
    from app.config import get_settings
    phone = "+919812334091"
    await _order(client, make_member_key, owner_conn, phone, verify=False)
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_BUDGET_SECONDS", 3.0)
    monkeypatch.setattr(get_settings(), "ABDM_1016_RETRY_DELAY_SECONDS", 1)
    before = len(fake_gateway.received("ON_DISCOVER"))
    await fake_gateway.control.post("/_control/discover", json={
        "hip_id": HFR_A, "abha_address": ABHA_ADDRESS, "name": "Meena Test", "gender": "F", "year_of_birth": 1984,
        "mobile": phone[-10:], "abha_number": ABHA_NUMBER})
    await inbox.run_once()
    await fake_gateway.control.post("/_control/error-next", json={"op": "ON_DISCOVER", "http_status": 400,
                                                                  "code": "ABDM-1016", "times": 1})
    await dispatcher.run_once()
    await asyncio.sleep(3.2)
    await dispatcher.run_once()
    rows = await ledger(owner_conn, "ON_DISCOVER")
    assert all(r["answers_callback_id"] is not None for r in rows)
    assert len(fake_gateway.received("ON_DISCOVER")) - before == 1          # the attempt that met 1016, no late one
    assert rows[-1]["status"] in ("DROPPED_BY_GATE", "FAILED")


async def test_the_operator_cannot_resend_a_discovery_reply(client, operator_key, owner_conn, no_publish_gates):
    """Q-10: a late discovery reply is worse than none — the operator's retry route refuses ON_DISCOVER."""
    import uuid
    rid = await insert_request(owner_conn, op="ON_DISCOVER", status="FAILED", attempts=1)
    r = await client.post(f"/api/v1/admin/abdm/requests/{rid}/retry", headers={
        "X-API-Key": operator_key.raw, "X-Actor-Id": "ops:test", "Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "NEVER_RESENT", r.text


async def test_a_reply_that_names_no_discover_is_never_sent(owner_conn, fake_gateway, no_publish_gates):
    """Q-10 / D2-19: an ON_DISCOVER row with no DISCOVER behind it has no budget to measure — it is never sent."""
    from app.abdm import discovery, dispatcher
    dispatcher.PRE_SEND_GATES[discovery.Op.ON_DISCOVER] = discovery.gate_on_discover
    await insert_request(owner_conn, op="ON_DISCOVER")
    await dispatcher.run_once()
    assert fake_gateway.received("ON_DISCOVER") == []
    assert [r["status"] for r in await ledger(owner_conn, "ON_DISCOVER")] == ["DROPPED_BY_GATE"]


# ================================================================================================ security M-8
async def _offer_and_init(fake, phone):
    found = await _discover(fake, mobile=phone[-10:], number=ABHA_NUMBER)
    assert _found(found)
    return found


async def test_a_discovery_older_than_the_window_never_lets_a_link_bind(client, make_member_key, owner_conn,
                                                                         fake_gateway):
    """Security M-8 (mutant offered_no_window): the match is 31 minutes old → the link init is refused."""
    phone = "+919812334101"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    found = await _offer_and_init(fake_gateway, phone)
    await owner_conn.execute(text("ALTER TABLE abdm_discovery_matches DISABLE TRIGGER USER"))
    try:
        await owner_conn.execute(text("UPDATE abdm_discovery_matches SET created_at = now() - interval '31 minutes'"))
    finally:
        await owner_conn.execute(text("ALTER TABLE abdm_discovery_matches ENABLE TRIGGER USER"))
    init = await _init(fake_gateway, found)
    assert init.get("error", {}).get("code") == "ABDM-1010", init
    assert (await _rows(owner_conn, order_id))[0] == []


async def test_two_link_confirms_at_once_bind_once(client, make_member_key, owner_conn, fake_gateway):
    """Security M-8 / D2-20 (mutant consume_noop): two confirmations of the same code processed at the same moment —
    exactly one links; the other is refused."""
    from app.abdm import inbox
    from tests.abdm_helpers import insert_callback
    phone = "+919812334111"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    found = await _offer_and_init(fake_gateway, phone)
    init = await _init(fake_gateway, found)
    code = (await _link_code(phone))[:6]
    import json
    body = json.dumps({"requestId": "x", "confirmation": {"linkRefNumber": init["link"]["referenceNumber"],
                                                          "token": code}})
    ids = [await insert_callback(owner_conn, kind="LINK_CONFIRM", body=body) for _ in range(2)]
    claims = []
    for _ in ids:
        claims.append(await inbox._claim(kinds=frozenset({inbox.CallbackKind.LINK_CONFIRM})))
    await asyncio.gather(*(inbox._process(c) for c in claims), return_exceptions=True)
    methods = (await _rows(owner_conn, order_id))[0]
    assert methods == ["ABDM_LOGIN_DISCOVERY"], methods


# ================================================================================================ data M-2, D2-18
async def test_a_link_token_is_stored_under_the_address_it_was_asked_for(client, make_member_key, owner_conn,
                                                                         fake_gateway):
    """Data M-2 (NB-031 g): the order is re-verified to address B after its care context was linked to A; the token
    ABDM issues for B is stored under B, so a later correction does not ask for another token."""
    from app.security import crypto
    from tests.abdm_helpers import linked_order, patient_verifies
    from tests.results_helpers import H, correct
    w, order_id, rep, patient = await linked_order(client, make_member_key, owner_conn, "+919812334121", address=None)
    await fake_gateway.control.post("/_control/profile", json={"preferredAbhaAddress": "meena.other@sbx"})
    await patient_verifies(client, patient)
    await drain()
    rep2 = await correct(client, H(w.near), order_id, rep["id"], tests=["CBC", "HBA1C", "LIPID"])
    await drain()
    digests = set((await owner_conn.execute(text("SELECT abha_address_digest FROM abdm_link_tokens WHERE "
                                                 "lab_member_id = :l"), {"l": w.near.member_id})).scalars())
    assert crypto.lookup_digest("meena.other@sbx", purpose="abha_address") in digests
    asked = len(fake_gateway.received("GENERATE_LINK_TOKEN"))
    await correct(client, H(w.near), order_id, rep2["id"], tests=["CBC", "HBA1C", "LIPID"])
    await drain()
    assert len(fake_gateway.received("GENERATE_LINK_TOKEN")) == asked


def test_the_discover_limit_starts_again_each_minute(monkeypatch):
    """D2-18: the per-address DISCOVER limit counts THIS minute only."""
    from app.abdm import discovery
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVER_PER_ADDRESS_PER_MINUTE", 2)
    discovery.reset_limits_for_tests()
    now = [1_000_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    assert [discovery._over_discovery_limit("a.b@sbx") for _ in range(3)] == [False, False, True]
    now[0] += 60
    assert discovery._over_discovery_limit("a.b@sbx") is False
    discovery.reset_limits_for_tests()
