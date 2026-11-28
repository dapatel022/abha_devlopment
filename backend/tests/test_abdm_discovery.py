"""Plan 06 task A11: user-initiated discovery (strict, no oracle) and OTP linking (P6-24, OD6-3) against the FAKE gateway.
Orders at lab A with reports, AGREED unless stated."""

from __future__ import annotations

import asyncio
import re
import time
import uuid

import pytest
from sqlalchemy import text

from tests.abdm_helpers import (
    ABHA_ADDRESS,
    HFR_A,
    abdm_order,
    drain,
    patient_answers,
    patient_verifies,
)

BORN = {"birth_date": "1984-05-01", "age_years": None}


async def _order(client, mk, oc, phone, *, agree=True, demographics=True, **kw):
    w, order_id, rep = await abdm_order(client, mk, oc, phone, address=None,
                                        patient_over=BORN if demographics else None, **kw)
    patient = None
    if agree is not None:
        patient = await patient_answers(client, phone, agree=agree)
    await drain()
    return w, order_id, rep, patient


async def _discover(fake, *, mobile, name="Meena Test", gender="F", year=1984, address="meena.phr@sbx",
                    number=None, txn=None, hip=HFR_A):
    r = await fake.control.post("/_control/discover", json={
        "hip_id": hip, "abha_address": address, "name": name, "gender": gender, "year_of_birth": year,
        "mobile": mobile, "abha_number": number, "transaction_id": txn})
    assert r.status_code == 200 and r.json()["status"] == 202, r.text
    await drain()
    return fake.received("ON_DISCOVER")[-1].body


def _found(answer):
    return [c["referenceNumber"] for p in answer.get("patient") or [] for c in p["careContexts"]]


async def test_match_by_verified_abha_address(client, make_member_key, owner_conn, fake_gateway):
    phone = "+919812311001"
    _w, order_id, _rep, patient = await _order(client, make_member_key, owner_conn, phone, demographics=False)
    await patient_verifies(client, patient)
    await drain()
    answer = await _discover(fake_gateway, mobile=None, name="", gender="", year=None, address=ABHA_ADDRESS)
    cc = (await owner_conn.execute(text("SELECT reference FROM abdm_care_contexts WHERE order_id = :o"),
                                   {"o": order_id})).scalar_one()
    assert _found(answer) == [cc] and "error" not in answer


async def test_match_by_mobile_name_gender_year(client, make_member_key, owner_conn, fake_gateway):
    phone = "+919812311011"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone)
    answer = await _discover(fake_gateway, mobile="9812311011", name="  meena   TEST ")
    [p] = answer["patient"]
    [c] = p["careContexts"]
    assert re.fullmatch(r"RHX[A-Z2-7]{10}", p["referenceNumber"]) and re.fullmatch(r"RHX[A-Z2-7]{10}",
                                                                                  c["referenceNumber"])
    assert c["display"].startswith("Lab report, LabA NET, ")
    for word in ("CBC", "HbA1c", "Lipid", "Haem"):
        assert word.lower() not in c["display"].lower()
    row = (await owner_conn.execute(text("SELECT state, abha_address_digest FROM abdm_care_contexts WHERE order_id = "
                                         ":o"), {"o": order_id})).one()
    assert (row[0], row[1]) == ("PENDING_LINK", None)           # unlinked, no address yet


async def test_phone_holder_with_other_name_gets_no_match(client, make_member_key, owner_conn, fake_gateway):
    await _order(client, make_member_key, owner_conn, "+919812311021")
    answer = await _discover(fake_gateway, mobile="9812311021", name="Ravi Holder", gender="M", year=1960)
    assert _found(answer) == [] and answer["error"]["code"] == "ABDM-1010"


async def test_age_only_order_never_matches_by_demographics(client, make_member_key, owner_conn, fake_gateway):
    await _order(client, make_member_key, owner_conn, "+919812311031", demographics=False)
    answer = await _discover(fake_gateway, mobile="9812311031", year=1984)
    assert _found(answer) == []


async def test_abha_number_mismatch_blocks(client, make_member_key, owner_conn, fake_gateway):
    await _order(client, make_member_key, owner_conn, "+919812311041")
    answer = await _discover(fake_gateway, mobile="9812311041", number="91-9999-8888-7777")
    assert _found(answer) == []
    answer = await _discover(fake_gateway, mobile="9812311041", number="91-2345-6789-0123")
    assert len(_found(answer)) == 1


async def test_declined_and_absent_answer_identically(client, make_member_key, owner_conn, fake_gateway):
    await _order(client, make_member_key, owner_conn, "+919812311051", agree=False)
    declined = await _discover(fake_gateway, mobile="9812311051", txn="txn-same")
    absent = await _discover(fake_gateway, mobile="9812319999", txn="txn-same")
    for body in (declined, absent):
        body.pop("response")
    assert declined == absent and declined["error"]["code"] == "ABDM-1010"


async def test_strict_agreed_only_skips_unasked(client, make_member_key, owner_conn, fake_gateway):
    await _order(client, make_member_key, owner_conn, "+919812311061", agree=None)
    assert _found(await _discover(fake_gateway, mobile="9812311061")) == []


async def test_strict_unless_declined_includes_unasked(client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    await _order(client, make_member_key, owner_conn, "+919812311071", agree=None)
    assert len(_found(await _discover(fake_gateway, mobile="9812311071"))) == 1
    from tests.abdm_helpers import HFR_B
    await _order(client, make_member_key, owner_conn, "+919812311072", agree=False, hip="LabB NET", hfr=HFR_B)
    assert _found(await _discover(fake_gateway, mobile="9812311072", hip=HFR_B)) == []


async def test_discovery_off_always_no_match(client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    from app.config import get_settings
    await _order(client, make_member_key, owner_conn, "+919812311081")
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "OFF")
    answer = await _discover(fake_gateway, mobile="9812311081")
    assert _found(answer) == [] and answer["error"]["code"] == "ABDM-1010"


async def _init(fake, answer, txn="txn-link-1"):
    [p] = answer["patient"]
    r = await fake.control.post("/_control/link-init", json={
        "hip_id": HFR_A, "transaction_id": txn, "abha_address": "meena.phr@sbx",
        "patient_reference": p["referenceNumber"], "care_contexts": [c["referenceNumber"] for c in p["careContexts"]]})
    assert r.status_code == 200 and r.json()["status"] == 202
    await drain()
    return fake.received("ON_LINK_INIT")[-1].body


async def _confirm(fake, link_ref, otp):
    r = await fake.control.post("/_control/link-confirm", json={"hip_id": HFR_A, "link_ref": link_ref, "otp": otp})
    assert r.status_code == 200 and r.json()["status"] == 202
    await drain()
    return fake.received("ON_LINK_CONFIRM")[-1].body


async def test_link_init_texts_order_phone_and_confirm_links(client, make_member_key, owner_conn, fake_gateway,
                                                             monkeypatch):
    from app.config import get_settings
    from tests.orders_helpers import messages_to
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    phone = "+919812311091"
    _w, order_id, rep, _p = await _order(client, make_member_key, owner_conn, phone, agree=None)
    answer = await _discover(fake_gateway, mobile="9812311091")
    init = await _init(fake_gateway, answer)
    link = init["link"]
    assert (link["authenticationType"], link["meta"]["communicationMedium"]) == ("DIRECT", "MOBILE")
    [(template, body)] = [m for m in await messages_to(phone) if m[0] == "ABDM_LINK_OTP"]
    code = body[:6]
    assert body == (f"{code} is your code to add a lab report from LabA NET to your ABHA app. It expires in 5 "
                    "minutes. Do not share it.")
    confirmed = await _confirm(fake_gateway, link["referenceNumber"], code)
    assert "error" not in confirmed and _found(confirmed) == _found(answer)
    v = (await owner_conn.execute(text("SELECT method, abha_address_mask, callback_id FROM abha_verifications WHERE "
                                       "order_id = :o"), {"o": order_id})).one()
    assert v[0] == "DISCOVERY_LINK" and v[2] is not None and "meena.phr" not in v[1]
    cc = (await owner_conn.execute(text("SELECT state FROM abdm_care_contexts WHERE order_id = :o"),
                                   {"o": order_id})).scalar_one()
    assert cc == "LINKED"
    pubs = (await owner_conn.execute(text("SELECT root_report_id::text FROM abha_publications WHERE order_id = :o"),
                                     {"o": order_id})).scalars().all()
    assert pubs == [rep["id"]]
    channel = (await owner_conn.execute(text("SELECT channel::text FROM abha_agreements WHERE order_id = :o ORDER BY "
                                             "seq DESC LIMIT 1"), {"o": order_id})).scalar_one()
    assert channel == "ABDM_PHR_LINK"
    assert fake_gateway.received("LINK_CARE_CONTEXT") == []       # the PHR-initiated link IS the link
    del template


async def test_wrong_link_otp_refused_and_limited(client, make_member_key, owner_conn, fake_gateway):
    from tests.orders_helpers import messages_to
    phone = "+919812311101"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone)
    init = await _init(fake_gateway, await _discover(fake_gateway, mobile="9812311101"))
    ref = init["link"]["referenceNumber"]
    [(_t, body)] = [m for m in await messages_to(phone) if m[0] == "ABDM_LINK_OTP"]
    code = body[:6]
    wrong = f"{(int(code) + 1) % 1_000_000:06d}"
    for _ in range(5):
        assert (await _confirm(fake_gateway, ref, wrong))["error"]["code"] == "ABDM-1011"
    assert (await _confirm(fake_gateway, ref, code))["error"]["code"] == "ABDM-1011"      # used up
    assert (await owner_conn.execute(text("SELECT count(*) FROM abha_verifications"))).scalar_one() == 0
    state = (await owner_conn.execute(text("SELECT state FROM abdm_care_contexts WHERE order_id = :o"),
                                      {"o": order_id})).scalar_one()
    assert state != "LINKED"


async def test_discovery_answered_within_budget_under_load(client, make_member_key, owner_conn, fake_gateway):
    from app.abdm import worker as abdm_worker
    from app.config import get_settings
    from app.outbox import worker as outbox_worker
    await _order(client, make_member_key, owner_conn, "+919812311111")
    await owner_conn.execute(text(
        "INSERT INTO outbox_events (id, event_type, payload, status, available_at) SELECT gen_random_uuid(), "
        "'otp.requested', jsonb_build_object('challenge_id', gen_random_uuid()::text), 'PENDING', now() "
        "FROM generate_series(1, 500)"))
    stop = asyncio.Event()
    tasks = [asyncio.create_task(outbox_worker._run_forever(stop)), asyncio.create_task(abdm_worker.run(stop))]
    try:
        before = len(fake_gateway.received("ON_DISCOVER"))
        started = time.monotonic()
        await fake_gateway.control.post("/_control/discover", json={
            "hip_id": HFR_A, "abha_address": "meena.phr@sbx", "name": "Meena Test", "gender": "F",
            "year_of_birth": 1984, "mobile": "9812311111"})
        budget = get_settings().ABDM_DISCOVERY_BUDGET_SECONDS
        for _ in range(int((budget + 2) / 0.05)):         # polling the fake's record on the wall clock
            if len(fake_gateway.received("ON_DISCOVER")) > before:
                break
            await asyncio.sleep(0.05)
        elapsed = time.monotonic() - started
    finally:
        stop.set()
        await asyncio.gather(*tasks)
    assert len(fake_gateway.received("ON_DISCOVER")) == before + 1 and elapsed <= budget, elapsed
    assert len(_found(fake_gateway.received("ON_DISCOVER")[-1].body)) == 1


async def test_late_discovery_dropped(client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    """received_at is frozen by the database: the budget is shortened instead, so the row is processed after it."""
    from app.config import get_settings
    await _order(client, make_member_key, owner_conn, "+919812311121")
    before = len(fake_gateway.received("ON_DISCOVER"))
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_BUDGET_SECONDS", 0.001)
    await fake_gateway.control.post("/_control/discover", json={
        "hip_id": HFR_A, "abha_address": "meena.phr@sbx", "name": "Meena Test", "gender": "F", "year_of_birth": 1984,
        "mobile": "9812311121", "request_id": str(uuid.uuid4())})
    await asyncio.sleep(0.01)
    await drain()
    assert len(fake_gateway.received("ON_DISCOVER")) == before
    row = (await owner_conn.execute(text("SELECT status, drop_reason FROM abdm_callbacks WHERE kind = 'DISCOVER' "
                                         "ORDER BY received_at DESC LIMIT 1"))).one()
    assert (row[0], row[1]) == ("DROPPED", "LATE")


# --------------------------------------------------------------------------- security review C-9 / C-10
async def _adult_relative_order(client, make_member_key, owner_conn, phone, *, holder_yes: bool):
    """A family app's order for an ADULT RELATIVE at a ready lab, reported; the APP says yes; the phone holder says yes
    through the order's link only when ``holder_yes``."""
    from tests.abdm_helpers import ready_lab
    from tests.family_helpers import fam_headers, family_body, family_world, place_family
    from tests.results_helpers import H, add_report
    from tests.test_patient_links import open_order
    w = await family_world(client, make_member_key, owner_conn)
    await ready_lab(owner_conn, w.near.member_id)
    body = family_body("CHOSEN_IN_APP", w.near, relationship="SPOUSE", basis="ADULT_PATIENT_AGREED", ref="spouse-1",
                       phone=phone, birth_date="1984-05-01", age=None, name="Meena Test")
    body["patient"]["abha_number"] = "91-2345-6789-0123"
    order = await place_family(client, w.app, body)
    for s in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{order['id']}/{s}", headers=H(w.near))).status_code == 200
    await add_report(client, H(w.near), order["id"], ["CBC", "HBA1C", "LIPID"])
    r = await client.post(f"/api/v1/orders/{order['id']}/abha", json={"agree": True}, headers=fam_headers(w.app))
    assert r.status_code == 200, r.text
    if holder_yes:
        r = await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=await open_order(client, phone))
        assert r.status_code == 200, r.text
    await drain()
    return order["id"]


async def _rows(owner_conn, order_id):
    v = (await owner_conn.execute(text("SELECT count(*) FROM abha_verifications WHERE order_id = :o"),
                                  {"o": order_id})).scalar_one()
    cc = (await owner_conn.execute(text("SELECT state FROM abdm_care_contexts WHERE order_id = :o"),
                                   {"o": order_id})).scalar_one_or_none()
    channels = (await owner_conn.execute(text("SELECT channel::text FROM abha_agreements WHERE order_id = :o ORDER BY "
                                              "seq"), {"o": order_id})).scalars().all()
    return v, cc, channels


@pytest.mark.parametrize("policy_name", ["STRICT_AGREED_ONLY", "STRICT_UNLESS_DECLINED"])
async def test_adult_relative_with_only_the_apps_yes_is_never_discoverable(client, make_member_key, owner_conn,
                                                                         fake_gateway, monkeypatch, policy_name):
    """C-9: discovery applies the publish path's gate — on an adult relative's order the APP's yes never counts."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", policy_name)
    phone = "+919812311201"
    order_id = await _adult_relative_order(client, make_member_key, owner_conn, phone, holder_yes=False)
    assert _found(await _discover(fake_gateway, mobile="9812311201")) == []
    assert await _rows(owner_conn, order_id) == (0, None, ["FAMILY_APP"])


async def test_adult_relative_with_the_phone_holders_yes_is_discoverable_and_linkable(client, make_member_key,
                                                                                   owner_conn, fake_gateway,
                                                                                   monkeypatch):
    """C-9 / C-10: the phone holder's own yes through the order's link counts; the discovery OTP itself never records
    an answer on an adult relative's order."""
    from app.config import get_settings
    from tests.orders_helpers import messages_to
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    phone = "+919812311211"
    order_id = await _adult_relative_order(client, make_member_key, owner_conn, phone, holder_yes=True)
    answer = await _discover(fake_gateway, mobile="9812311211")
    assert len(_found(answer)) == 1
    init = await _init(fake_gateway, answer)
    code = [b for t, b in await messages_to(phone) if t == "ABDM_LINK_OTP"][-1][:6]
    confirmed = await _confirm(fake_gateway, init["link"]["referenceNumber"], code)
    assert "error" not in confirmed
    assert await _rows(owner_conn, order_id) == (1, "LINKED", ["FAMILY_APP", "ORDER_PHONE_LINK"])


async def test_adult_relative_link_confirm_links_nothing_without_the_holders_act(client, make_member_key, owner_conn,
                                                                                fake_gateway, monkeypatch):
    """C-10: even with a correct phone OTP (the order became linkable, then only the app answered again), an adult
    relative's order is never linked through discovery without the phone holder's own yes."""
    from app.config import get_settings
    from tests.family_helpers import fam_headers
    from tests.orders_helpers import messages_to
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    phone = "+919812311221"
    order_id = await _adult_relative_order(client, make_member_key, owner_conn, phone, holder_yes=True)
    answer = await _discover(fake_gateway, mobile="9812311221")
    init = await _init(fake_gateway, answer)
    code = [b for t, b in await messages_to(phone) if t == "ABDM_LINK_OTP"][-1][:6]
    app_key = (await owner_conn.execute(text("SELECT sender_member_id FROM orders WHERE id = :o"),
                                        {"o": order_id})).scalar_one()
    del app_key, fam_headers
    # The latest answer becomes the app's again (as the database allows only for this test, written directly).
    await owner_conn.execute(text(
        "INSERT INTO abha_agreements (order_id, decision, channel, api_key_id, declared_actor) SELECT :o, 'AGREED', "
        "'FAMILY_APP', k.id, 'fam:user' FROM api_keys k WHERE k.member_id = (SELECT sender_member_id FROM orders WHERE "
        "id = :o) LIMIT 1"), {"o": order_id})
    confirmed = await _confirm(fake_gateway, init["link"]["referenceNumber"], code)
    assert confirmed["error"]["code"] == "ABDM-1011"
    v, cc, channels = await _rows(owner_conn, order_id)
    assert (v, cc) == (0, "PENDING_LINK") and "ABDM_PHR_LINK" not in channels


async def test_order_verified_to_another_address_is_never_rebound(client, make_member_key, owner_conn, fake_gateway,
                                                                  monkeypatch):
    """C-10: an order verified (M1) to address A — discovery by address B with the right phone OTP links nothing and
    records no verification or answer. Lab not ready, so no care context was bound by the HIP path."""
    from app.config import get_settings
    from tests.orders_helpers import messages_to
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    phone = "+919812311231"
    _w, order_id, _rep, patient = await _order(client, make_member_key, owner_conn, phone, ready=False)
    await patient_verifies(client, patient)                       # verified to meena.test@sbx (the fake's profile)
    await owner_conn.execute(text("INSERT INTO lab_abdm_profiles (lab_member_id, hip_name, bridge_is_hip) SELECT "
                                  "lab_member_id, 'LabA NET', true FROM orders WHERE id = :o ON CONFLICT DO NOTHING"),
                             {"o": order_id})
    answer = await _discover(fake_gateway, mobile="9812311231", address="someone.else@sbx")
    assert len(_found(answer)) == 1
    init = await _init(fake_gateway, answer)
    code = [b for t, b in await messages_to(phone) if t == "ABDM_LINK_OTP"][-1][:6]
    confirmed = await _confirm(fake_gateway, init["link"]["referenceNumber"], code)
    assert confirmed["error"]["code"] == "ABDM-1011"
    v, cc, channels = await _rows(owner_conn, order_id)
    assert (v, cc, channels) == (1, "PENDING_LINK", ["ORDER_PHONE_LINK"])


async def test_care_context_bound_to_another_address_is_never_rebound(client, make_member_key, owner_conn,
                                                                      fake_gateway, monkeypatch):
    from app.config import get_settings
    from tests.orders_helpers import messages_to
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    phone = "+919812311241"
    _w, order_id, _rep, patient = await _order(client, make_member_key, owner_conn, phone)
    await patient_verifies(client, patient)
    await drain()                                                # HIP-initiated: LINKED to meena.test@sbx
    answer = await _discover(fake_gateway, mobile="9812311241", address="someone.else@sbx")
    init = await _init(fake_gateway, answer)
    code = [b for t, b in await messages_to(phone) if t == "ABDM_LINK_OTP"][-1][:6]
    confirmed = await _confirm(fake_gateway, init["link"]["referenceNumber"], code)
    assert confirmed["error"]["code"] == "ABDM-1011"
    assert (await owner_conn.execute(text("SELECT count(*) FROM abha_verifications WHERE order_id = :o"),
                                     {"o": order_id})).scalar_one() == 1
