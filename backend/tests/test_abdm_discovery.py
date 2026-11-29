"""Plan 06 task A11: user-initiated discovery (strict, no oracle) and OTP linking (P6-24, OD6-3) against the FAKE gateway
— with the security review's shared gate (C-9), identity binding (C-10) and "linking always needs an M1 check of the
exact ABHA address" (C-11). Orders at a ready lab A with reports."""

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
    HFR_B,
    abdm_order,
    drain,
    patient_answers,
    patient_verifies,
)
from tests.test_patient_links import open_order

BORN = {"birth_date": "1984-05-01", "age_years": None}


async def _order(client, mk, oc, phone, *, agree=True, verify=True, demographics=True, **kw):
    """An order at a ready lab; the patient answers ``agree`` (None: never asked) and, when ``verify``, confirms the
    ABHA through M1 (the fake's profile: ABHA_ADDRESS)."""
    w, order_id, rep = await abdm_order(client, mk, oc, phone, address=None,
                                        patient_over=BORN if demographics else None, **kw)
    patient = await patient_answers(client, phone, agree=agree) if agree is not None else await open_order(client, phone)
    if verify:
        await patient_verifies(client, patient)
    await drain()
    return w, order_id, rep, patient


async def _discover(fake, *, mobile=None, name="Meena Test", gender="F", year=1984, address=ABHA_ADDRESS,
                    number=None, txn=None, hip=HFR_A):
    r = await fake.control.post("/_control/discover", json={
        "hip_id": hip, "abha_address": address, "name": name, "gender": gender, "year_of_birth": year,
        "mobile": mobile, "abha_number": number, "transaction_id": txn})
    assert r.status_code == 200 and r.json()["status"] == 202, r.text
    await drain()
    return fake.received("ON_DISCOVER")[-1].body


def _found(answer):
    return [c["referenceNumber"] for p in answer.get("patient") or [] for c in p["careContexts"]]


async def _cc(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT reference, state FROM abdm_care_contexts WHERE order_id = :o"),
                                     {"o": order_id})).one_or_none()


async def _rows(owner_conn, order_id):
    methods = (await owner_conn.execute(text("SELECT method::text FROM abha_verifications WHERE order_id = :o ORDER BY "
                                             "seq"), {"o": order_id})).scalars().all()
    cc = await _cc(owner_conn, order_id)
    channels = (await owner_conn.execute(text("SELECT channel::text FROM abha_agreements WHERE order_id = :o ORDER BY "
                                              "seq"), {"o": order_id})).scalars().all()
    return methods, cc[1] if cc else None, channels


async def test_match_by_m1_verified_abha_address(client, make_member_key, owner_conn, fake_gateway):
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, "+919812311001", demographics=False)
    answer = await _discover(fake_gateway, name="", gender="", year=None)
    [p] = answer["patient"]
    [c] = p["careContexts"]
    assert c["referenceNumber"] == (await _cc(owner_conn, order_id))[0] and "error" not in answer
    assert re.fullmatch(r"RHX[A-Z2-7]{10}", p["referenceNumber"])
    assert c["display"].startswith("Lab report, LabA NET, ")
    for word in ("CBC", "HbA1c", "Lipid", "Haem"):
        assert word.lower() not in c["display"].lower()


async def test_demographics_alone_never_match(client, make_member_key, owner_conn, fake_gateway):
    """Changed deliberately by review round 1 (P-1): ABDM's login of the address + the strict match (the right
    verified mobile, name, gender and year of birth) now OFFERS the order — but nothing binds or links before the
    order phone's code (no verification row, the care context unlinked, no address)."""
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, "+919812311011", verify=False)
    answer = await _discover(fake_gateway, mobile="9812311011", name="  meena   TEST ")
    assert len(_found(answer)) == 1
    assert await _rows(owner_conn, order_id) == ([], "PENDING_LINK", ["ORDER_PHONE_LINK"])


async def test_another_abha_on_a_verified_order_gets_no_match(client, make_member_key, owner_conn, fake_gateway):
    """The account holder's own ABHA (same phone, another person) on an order verified to the patient's ABHA."""
    await _order(client, make_member_key, owner_conn, "+919812311021")
    answer = await _discover(fake_gateway, mobile="9812311021", name="Ravi Holder", gender="M", year=1960,
                             address="ravi.holder@sbx")
    assert _found(answer) == [] and answer["error"]["code"] == "ABDM-1010"


async def test_abha_number_mismatch_blocks(client, make_member_key, owner_conn, fake_gateway):
    await _order(client, make_member_key, owner_conn, "+919812311041")
    assert _found(await _discover(fake_gateway, number="91-9999-8888-7777")) == []
    assert len(_found(await _discover(fake_gateway, number="91-2345-6789-0123"))) == 1


async def test_declined_and_absent_answer_identically(client, make_member_key, owner_conn, fake_gateway):
    await _order(client, make_member_key, owner_conn, "+919812311051", agree=False)
    declined = await _discover(fake_gateway, txn="txn-same")
    absent = await _discover(fake_gateway, address="nobody.here@sbx", txn="txn-same")
    for body in (declined, absent):
        body.pop("response")
    assert declined == absent and declined["error"]["code"] == "ABDM-1010"


async def test_strict_agreed_only_skips_unasked(client, make_member_key, owner_conn, fake_gateway):
    await _order(client, make_member_key, owner_conn, "+919812311061", agree=None)
    assert _found(await _discover(fake_gateway)) == []


async def test_strict_unless_declined_includes_unasked(client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    await _order(client, make_member_key, owner_conn, "+919812311071", agree=None)
    assert len(_found(await _discover(fake_gateway))) == 1
    await _order(client, make_member_key, owner_conn, "+919812311072", agree=False, hip="LabB NET", hfr=HFR_B)
    assert _found(await _discover(fake_gateway, hip=HFR_B)) == []


async def test_discovery_off_always_no_match(client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    from app.config import get_settings
    await _order(client, make_member_key, owner_conn, "+919812311081")
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "OFF")
    answer = await _discover(fake_gateway)
    assert _found(answer) == [] and answer["error"]["code"] == "ABDM-1010"


async def _init(fake, answer, txn="txn-link-1", address=ABHA_ADDRESS):
    [p] = answer["patient"]
    r = await fake.control.post("/_control/link-init", json={
        "hip_id": HFR_A, "transaction_id": txn, "abha_address": address,
        "patient_reference": p["referenceNumber"], "care_contexts": [c["referenceNumber"] for c in p["careContexts"]]})
    assert r.status_code == 200 and r.json()["status"] == 202
    await drain()
    return fake.received("ON_LINK_INIT")[-1].body


async def _confirm(fake, link_ref, otp):
    r = await fake.control.post("/_control/link-confirm", json={"hip_id": HFR_A, "link_ref": link_ref, "otp": otp})
    assert r.status_code == 200 and r.json()["status"] == 202
    await drain()
    return fake.received("ON_LINK_CONFIRM")[-1].body


async def _link_code(phone):
    from tests.orders_helpers import messages_to
    return [b for t, b in await messages_to(phone) if t == "ABDM_LINK_OTP"][-1]


async def test_link_init_texts_order_phone_and_confirm_links(client, make_member_key, owner_conn, fake_gateway,
                                                             monkeypatch):
    """STRICT_UNLESS_DECLINED, verified, never asked: the HIP path does not link (PER_ORDER_AGREEMENT); the PHR link
    does — and is recorded as an ABDM_PHR_LINK answer."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    phone = "+919812311091"
    _w, order_id, rep, _p = await _order(client, make_member_key, owner_conn, phone, agree=None)
    assert (await _cc(owner_conn, order_id)) is None
    answer = await _discover(fake_gateway)
    init = await _init(fake_gateway, answer)
    link = init["link"]
    assert (link["authenticationType"], link["meta"]["communicationMedium"]) == ("DIRECT", "MOBILE")
    body = await _link_code(phone)
    code = body[:6]
    assert body == (f"{code} is your code to add a lab report from LabA NET to your ABHA app. It expires in 5 "
                    "minutes. Do not share it.")
    confirmed = await _confirm(fake_gateway, link["referenceNumber"], code)
    assert "error" not in confirmed and _found(confirmed) == _found(answer)
    assert await _rows(owner_conn, order_id) == (["M1_ABHA_NUMBER_OTP", "DISCOVERY_LINK"], "LINKED", ["ABDM_PHR_LINK"])
    pubs = (await owner_conn.execute(text("SELECT root_report_id::text FROM abha_publications WHERE order_id = :o"),
                                     {"o": order_id})).scalars().all()
    assert pubs == [rep["id"]]
    assert fake_gateway.received("LINK_CARE_CONTEXT") == []       # the PHR-initiated link IS the link


async def test_wrong_link_otp_refused_and_limited(client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    phone = "+919812311101"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, agree=None)
    init = await _init(fake_gateway, await _discover(fake_gateway))
    ref = init["link"]["referenceNumber"]
    code = (await _link_code(phone))[:6]
    wrong = f"{(int(code) + 1) % 1_000_000:06d}"
    for _ in range(5):
        assert (await _confirm(fake_gateway, ref, wrong))["error"]["code"] == "ABDM-1011"
    assert (await _confirm(fake_gateway, ref, code))["error"]["code"] == "ABDM-1011"      # used up
    assert await _rows(owner_conn, order_id) == (["M1_ABHA_NUMBER_OTP"], "PENDING_LINK", [])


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
            "hip_id": HFR_A, "abha_address": ABHA_ADDRESS, "name": "Meena Test", "gender": "F",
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
        "hip_id": HFR_A, "abha_address": ABHA_ADDRESS, "name": "Meena Test", "gender": "F", "year_of_birth": 1984,
        "mobile": "9812311121", "request_id": str(uuid.uuid4())})
    await asyncio.sleep(0.01)
    await drain()
    assert len(fake_gateway.received("ON_DISCOVER")) == before
    row = (await owner_conn.execute(text("SELECT status, drop_reason FROM abdm_callbacks WHERE kind = 'DISCOVER' "
                                         "ORDER BY received_at DESC LIMIT 1"))).one()
    assert (row[0], row[1]) == ("DROPPED", "LATE")


# --------------------------------------------------------------------------- security review C-9 / C-10 / C-11
async def _family_order(client, make_member_key, owner_conn, phone, *, relationship="SPOUSE",
                        basis="ADULT_PATIENT_AGREED", holder_yes: bool, verify: bool):
    """A family app's order at a ready lab, reported; the APP says yes; the phone holder says yes through the order's
    link only when ``holder_yes``; the ABHA is M1-verified (to ABHA_ADDRESS) only when ``verify``."""
    from tests.abdm_helpers import ready_lab
    from tests.family_helpers import fam_headers, family_body, family_world, place_family
    from tests.results_helpers import H, add_report
    w = await family_world(client, make_member_key, owner_conn)
    await ready_lab(owner_conn, w.near.member_id)
    body = family_body("CHOSEN_IN_APP", w.near, relationship=relationship, basis=basis,
                       ref="spouse-1" if relationship != "SELF" else "member-1", phone=phone,
                       birth_date="1984-05-01", age=None, name="Meena Test")
    body["patient"]["abha_number"] = "91-2345-6789-0123"
    order = await place_family(client, w.app, body)
    for s in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{order['id']}/{s}", headers=H(w.near))).status_code == 200
    await add_report(client, H(w.near), order["id"], ["CBC", "HBA1C", "LIPID"])
    r = await client.post(f"/api/v1/orders/{order['id']}/abha", json={"agree": True}, headers=fam_headers(w.app))
    assert r.status_code == 200, r.text
    patient = await open_order(client, phone)
    if holder_yes:
        r = await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=patient)
        assert r.status_code == 200, r.text
    if verify:
        await patient_verifies(client, patient)
    await drain()
    return order["id"]


@pytest.mark.parametrize("policy_name", ["STRICT_AGREED_ONLY", "STRICT_UNLESS_DECLINED"])
async def test_adult_relative_with_only_the_apps_yes_is_never_discoverable(client, make_member_key, owner_conn,
                                                                         fake_gateway, monkeypatch, policy_name):
    """C-9: one gate — on an adult relative's order the APP's yes never counts (publish nor discovery), even verified."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", policy_name)
    order_id = await _family_order(client, make_member_key, owner_conn, "+919812311201", holder_yes=False,
                                   verify=True)
    assert _found(await _discover(fake_gateway)) == []
    assert await _rows(owner_conn, order_id) == (["M1_ABHA_NUMBER_OTP"], None, ["FAMILY_APP"])


async def test_adult_relative_holders_yes_without_m1_links_nothing(client, make_member_key, owner_conn,
                                                                   fake_gateway, monkeypatch):
    """C-11: the phone holder's yes is AGREEMENT; it never binds an ABHA — nothing published or linked without M1.
    Changed deliberately by review round 1 (P-1): discovery may now OFFER the order (ABDM's login + the strict match),
    but nothing binds or links before the order phone's code."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    order_id = await _family_order(client, make_member_key, owner_conn, "+919812311211", holder_yes=True,
                                   verify=False)
    assert len(_found(await _discover(fake_gateway, mobile="9812311211"))) == 1
    assert await _rows(owner_conn, order_id) == ([], "PENDING_LINK", ["FAMILY_APP", "ORDER_PHONE_LINK"])
    assert fake_gateway.received("GENERATE_LINK_TOKEN") == [] and fake_gateway.received("LINK_CARE_CONTEXT") == []


async def test_adult_relative_holders_yes_with_m1_links_to_that_address_only(client, make_member_key, owner_conn,
                                                                             fake_gateway, monkeypatch):
    """C-11: with the holder's yes AND an M1 verification of address A the HIP path links to A; discovery by address B
    links nothing and records nothing."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    order_id = await _family_order(client, make_member_key, owner_conn, "+919812311221", holder_yes=True,
                                   verify=True)
    assert await _rows(owner_conn, order_id) == (["M1_ABHA_NUMBER_OTP"], "LINKED",
                                                 ["FAMILY_APP", "ORDER_PHONE_LINK"])
    [link] = fake_gateway.received("LINK_CARE_CONTEXT")
    assert link.body["abhaAddress"] == ABHA_ADDRESS
    assert _found(await _discover(fake_gateway, address="someone.else@sbx")) == []
    found = await _discover(fake_gateway)
    assert len(_found(found)) == 1                                     # address A: discoverable
    init = await _init(fake_gateway, found, address="someone.else@sbx")   # an init naming B is refused
    assert init["error"]["code"] == "ABDM-1010"
    assert await _rows(owner_conn, order_id) == (["M1_ABHA_NUMBER_OTP"], "LINKED",
                                                 ["FAMILY_APP", "ORDER_PHONE_LINK"])


async def test_self_family_order_without_m1_links_nothing(client, make_member_key, owner_conn, fake_gateway,
                                                          monkeypatch):
    """C-11: the account holder's own (SELF) order, their yes through the link, no M1 → nothing linked. Changed
    deliberately by review round 1 (P-1): discovery may OFFER it, nothing binds before the order phone's code."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    order_id = await _family_order(client, make_member_key, owner_conn, "+919812311231", relationship="SELF",
                                   basis="SELF", holder_yes=True, verify=False)
    assert len(_found(await _discover(fake_gateway, mobile="9812311231"))) == 1
    methods, cc, _channels = await _rows(owner_conn, order_id)
    assert (methods, cc) == ([], "PENDING_LINK")
    assert fake_gateway.received("LINK_CARE_CONTEXT") == []


async def test_link_confirm_never_rebinds_or_records_after_the_gate_closes(client, make_member_key, owner_conn,
                                                                           fake_gateway, monkeypatch):
    """C-10: between init and confirm the latest answer becomes "no": the correct phone code links nothing and records
    no verification and no answer."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    phone = "+919812311241"
    _w, order_id, _rep, patient = await _order(client, make_member_key, owner_conn, phone, agree=None)
    init = await _init(fake_gateway, await _discover(fake_gateway))
    code = (await _link_code(phone))[:6]
    assert (await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)).status_code == 200
    confirmed = await _confirm(fake_gateway, init["link"]["referenceNumber"], code)
    assert confirmed["error"]["code"] == "ABDM-1011"
    assert await _rows(owner_conn, order_id) == (["M1_ABHA_NUMBER_OTP"], "PENDING_LINK", ["ORDER_PHONE_LINK"])
