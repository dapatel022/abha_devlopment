"""Plan 06 review round 1 — discovery and the ABHA-app link (fix list P-1, P-4, P-14, P-17, data B02/B04/B05/M-5,
security minors: link init refuses and "no match" alike, a per-address DISCOVER limit).

P-1 (coordinator ruling, without weakening C-11): ABDM's own LOGIN of an ABHA address, carried by a verified discovery
callback, is identity evidence for THAT address (``ABDM_LOGIN_DISCOVERY``) when the strict match holds (ABDM's name,
gender and year of birth equal the order's patient, and ABDM's verified mobile is the order phone), the order phone's
code is confirmed, and the order is not already bound to a DIFFERENT address. A phone code alone still never binds.

Each test was written BEFORE its fix and seen to fail on the code before it (round1-red.log)."""

from __future__ import annotations

import asyncio
import time

from sqlalchemy import text

from tests.abdm_helpers import ABHA_ADDRESS, ABHA_NUMBER, HFR_A, drain, insert_callback, ledger
from tests.test_abdm_discovery import (
    _cc,
    _confirm,
    _discover,
    _family_order,
    _found,
    _init,
    _link_code,
    _order,
    _rows,
)


async def _link_from_the_abha_app(fake, phone, *, address=ABHA_ADDRESS, number=ABHA_NUMBER):
    """Discovery (ABDM's login of ``address``, the order phone as its verified mobile, ABDM's verified ABHA number —
    ruling C-13: an order carrying a number needs the same verified number) → init → the code → confirm."""
    found = await _discover(fake, mobile=phone[-10:], address=address, number=number)
    assert _found(found), found
    init = await _init(fake, found, address=address)
    assert "error" not in init, init
    code = (await _link_code(phone))[:6]
    return await _confirm(fake, init["link"]["referenceNumber"], code)


# ================================================================================================ P-1
async def test_a_self_order_links_from_the_abha_app_after_the_sms(client, make_member_key, owner_conn, fake_gateway):
    """P-1 / spec I-2: agreed, not M1-verified → ABDM is asked to text the patient (HIP_INIT_NOTIFY) → the patient's
    ABHA app discovers (strict match + the order phone) → the order phone's code → LINKED, bound by ABDM's login."""
    phone = "+919812323001"
    _w, order_id, rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    assert len(fake_gateway.received("SMS_NOTIFY")) == 1
    confirmed = await _link_from_the_abha_app(fake_gateway, phone)
    assert "error" not in confirmed, confirmed
    methods, state, _channels = await _rows(owner_conn, order_id)
    assert (methods, state) == (["ABDM_LOGIN_DISCOVERY"], "LINKED")
    pubs = (await owner_conn.execute(text("SELECT root_report_id::text FROM abha_publications WHERE order_id = :o"),
                                     {"o": order_id})).scalars().all()
    assert pubs == [rep["id"]]


async def test_an_adult_relative_links_from_their_own_abha_app(client, make_member_key, owner_conn, fake_gateway):
    """P-1: the relative (the phone holder said yes through the order's link) logs in to their OWN ABHA app — their
    act, both agreement and identity; the order links to that address."""
    phone = "+919812323011"
    order_id = await _family_order(client, make_member_key, owner_conn, phone, holder_yes=True, verify=False)
    assert len(fake_gateway.received("SMS_NOTIFY")) == 1
    confirmed = await _link_from_the_abha_app(fake_gateway, phone)
    assert "error" not in confirmed, confirmed
    methods, state, channels = await _rows(owner_conn, order_id)
    assert (methods, state) == (["ABDM_LOGIN_DISCOVERY"], "LINKED")
    assert channels[:2] == ["FAMILY_APP", "ORDER_PHONE_LINK"]


async def test_an_order_carrying_another_address_is_never_offered_even_with_its_number(client, make_member_key,
                                                                                        owner_conn, fake_gateway):
    """P-1 / C-10 (security mutant ``confirm_rebind`` survived round 1): the order CARRIES ABHA address A (not yet
    confirmed) and number N; ABDM logs in address B with matching demographics, the order phone AND number N → every
    identifier the order carries must equal the verified one: nothing offered, nothing created."""
    from tests.abdm_helpers import abdm_order, patient_answers
    phone = "+919812323251"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone,
                                          patient_over={"age_years": None, "birth_date": "1984-05-01"})
    await patient_answers(client, phone)                 # agreed: only the identity question is left
    await drain()
    answer = await _discover(fake_gateway, mobile=phone[-10:], address="another.person@sbx", number=ABHA_NUMBER)
    assert _found(answer) == []
    assert await _cc(owner_conn, order_id) is None
    # the same request for the address the order carries IS offered (the test is not vacuous)
    assert _found(await _discover(fake_gateway, mobile=phone[-10:], number=ABHA_NUMBER))


async def test_a_link_from_the_abha_app_adds_no_answer_when_the_patient_already_said_yes(client, make_member_key,
                                                                                        owner_conn, fake_gateway,
                                                                                        monkeypatch):
    """P-1 (security mutant ``confirm_adult_phr_answer``): under STRICT_UNLESS_DECLINED the ABHA-app link is recorded as
    the person's yes (ABDM_PHR_LINK) only when there is no yes yet — an earlier yes stays the evidence, unduplicated."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    phone = "+919812323271"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    confirmed = await _link_from_the_abha_app(fake_gateway, phone)
    assert "error" not in confirmed, confirmed
    assert await _rows(owner_conn, order_id) == (["ABDM_LOGIN_DISCOVERY"], "LINKED", ["ORDER_PHONE_LINK"])


async def test_a_care_context_linked_to_one_address_is_never_rebound_from_the_abha_app(client, make_member_key,
                                                                                     owner_conn, fake_gateway):
    """C-10 (security mutant ``confirm_cc_rebind`` survived round 1): the report was LINKED to address A (our link);
    later the patient's ABHA profile names address B and they confirm the ABHA again (the order's binding is now B).
    Discovery by B may find the order, but the confirm never moves the care context from A to B."""
    from tests.abdm_helpers import linked_order, patient_verifies
    phone = "+919812323261"
    # the order carries the NUMBER only: its address comes from ABDM's verified profile (P6-16)
    _w, order_id, _rep, patient = await linked_order(client, make_member_key, owner_conn, phone, address=None,
                                                     patient_over={"age_years": None, "birth_date": "1984-05-01"})
    before = (await owner_conn.execute(text("SELECT abha_address_digest, state FROM abdm_care_contexts WHERE order_id "
                                            "= :o"), {"o": order_id})).one()
    assert before.state == "LINKED"
    await fake_gateway.control.post("/_control/profile", json={"preferredAbhaAddress": "meena.new@sbx"})
    await patient_verifies(client, patient)
    await drain()
    found = await _discover(fake_gateway, mobile=phone[-10:], address="meena.new@sbx", number=ABHA_NUMBER)
    assert _found(found), found                    # the order IS bound to B now (its latest M1)
    init = await _init(fake_gateway, found, address="meena.new@sbx")
    assert "error" not in init, init
    confirmed = await _confirm(fake_gateway, init["link"]["referenceNumber"], (await _link_code(phone))[:6])
    assert confirmed["error"]["code"] == "ABDM-1011", confirmed
    after = (await owner_conn.execute(text("SELECT abha_address_digest, state FROM abdm_care_contexts WHERE order_id "
                                           "= :o"), {"o": order_id})).one()
    assert after == before


async def test_a_correction_is_not_announced_to_an_address_the_order_is_no_longer_bound_to(
        client, make_member_key, owner_conn, fake_gateway):
    """C-10 / C-11 (security mutant ``binding_address_ignored``): the report was LINKED to address A; the patient then
    confirmed their ABHA again and ABDM's profile now names address B (the binding is B). A correction is NOT announced
    to A (CONTEXT_NOTIFY), exactly as serving to A stops (serving_reason: NOT_OURS). (The mutant is equivalent on this
    path: the link token is stored under the care context's address A, so the notify for B is never reached — this
    test pins the outcome, and KNOWN-BUGS records the repeated token requests.)"""
    from tests.abdm_helpers import linked_order, patient_verifies
    from tests.results_helpers import H, correct
    phone = "+919812323281"
    w, order_id, rep, patient = await linked_order(client, make_member_key, owner_conn, phone, address=None)
    await fake_gateway.control.post("/_control/profile", json={"preferredAbhaAddress": "meena.other@sbx"})
    await patient_verifies(client, patient)
    await drain()
    before = len(fake_gateway.received("CONTEXT_NOTIFY"))
    first = await correct(client, H(w.near), order_id, rep["id"], tests=["CBC", "HBA1C", "LIPID"])
    await drain()                      # a link token for B is fetched first
    await correct(client, H(w.near), order_id, first["id"], tests=["CBC", "HBA1C", "LIPID"])
    await drain()                      # B's token exists: only the gate's address rule stops the notify
    assert len(fake_gateway.received("CONTEXT_NOTIFY")) == before


async def test_a_link_code_is_used_once(client, make_member_key, owner_conn, fake_gateway):
    """Data M-5 (mutant R-D09): the code is consumed in the confirm's own transaction — the same code confirmed again
    is refused (never a second link, never a code that lives on)."""
    phone = "+919812323291"
    _w, _order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    found = await _discover(fake_gateway, mobile=phone[-10:], number=ABHA_NUMBER)
    init = await _init(fake_gateway, found)
    code = (await _link_code(phone))[:6]
    first = await _confirm(fake_gateway, init["link"]["referenceNumber"], code)
    assert "error" not in first, first
    again = await _confirm(fake_gateway, init["link"]["referenceNumber"], code)
    assert again["error"]["code"] == "ABDM-1011", again
    consumed = (await owner_conn.execute(text("SELECT consumed_at IS NOT NULL FROM otp_challenges WHERE id = :i"),
                                         {"i": init["link"]["referenceNumber"]})).scalar_one()
    assert consumed


async def test_a_discovery_for_one_address_never_lets_another_address_link(client, make_member_key, owner_conn,
                                                                          fake_gateway):
    """P-1 (mutant R-D13): ABDM's login of address A offered the order (strict match, its number); a link init for
    address B naming the same care context is refused — the offer was for A only."""
    from tests.abdm_helpers import abdm_order, patient_answers
    phone = "+919812323301"
    _w, _order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, address=None,
                                          patient_over={"age_years": None, "birth_date": "1984-05-01"})
    await patient_answers(client, phone)
    await drain()
    found = await _discover(fake_gateway, mobile=phone[-10:], number=ABHA_NUMBER)
    assert _found(found)
    init = await _init(fake_gateway, found, address="someone.else@sbx")
    assert init["error"]["code"] == "ABDM-1010", init


async def test_an_order_bound_to_another_address_never_links_through_discovery(client, make_member_key, owner_conn,
                                                                              fake_gateway):
    """P-1 keeps C-10: an order M1-verified to address A; ABDM logs in address B with matching demographics and the
    order phone → nothing found, nothing linked."""
    phone = "+919812323021"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone)
    answer = await _discover(fake_gateway, mobile=phone[-10:], address="someone.else@sbx")
    assert _found(answer) == [] and answer["error"]["code"] == "ABDM-1010"
    assert (await _rows(owner_conn, order_id))[0] == ["M1_ABHA_NUMBER_OTP"]


async def test_a_demographic_mismatch_links_nothing(client, make_member_key, owner_conn, fake_gateway):
    """P-1: the strict match — another year of birth, another name, another gender, or not the order phone → no
    match, nothing created."""
    phone = "+919812323031"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    for kwargs in ({"year": 1985}, {"name": "Meena Other"}, {"gender": "M"}, {"mobile": "9812399999"},
                   {"mobile": None}):
        mobile = kwargs.pop("mobile", phone[-10:])
        answer = await _discover(fake_gateway, mobile=mobile, number=ABHA_NUMBER, **kwargs)   # C-13: with the number
        assert _found(answer) == [], kwargs
    assert await _cc(owner_conn, order_id) is None
    # not vacuous (mutants R-D01/R-D02 survived when C-13 alone refused these): the exact demographics ARE offered,
    # and a name differing only in case and spacing matches too
    assert _found(await _discover(fake_gateway, mobile=phone[-10:], number=ABHA_NUMBER, name="  meena   TEST "))


# ================================================================================================ C-13
async def test_c13_an_order_with_an_abha_number_is_not_offered_to_a_request_without_one(client, make_member_key,
                                                                                       owner_conn, fake_gateway):
    """Coordinator ruling C-13: the order carries ABHA number N; ABDM's login names an address with matching
    demographics and the order phone but NO verified number → nothing offered, nothing created, nothing linked; a
    link init naming a care context of that order is refused too."""
    phone = "+919812323201"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    answer = await _discover(fake_gateway, mobile=phone[-10:])
    assert _found(answer) == [] and answer["error"]["code"] == "ABDM-1010"
    assert await _cc(owner_conn, order_id) is None


async def test_c13_a_different_abha_number_is_not_offered(client, make_member_key, owner_conn, fake_gateway):
    """C-13: number M ≠ N on the request → nothing."""
    phone = "+919812323211"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    answer = await _discover(fake_gateway, mobile=phone[-10:], number="91-4455-6677-8812")
    assert _found(answer) == []
    assert await _cc(owner_conn, order_id) is None


async def test_c13_the_same_abha_number_links(client, make_member_key, owner_conn, fake_gateway):
    """C-13: number N on the request (ABDM-verified) → offered; the phone code → LINKED, ABDM_LOGIN_DISCOVERY."""
    phone = "+919812323221"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    confirmed = await _link_from_the_abha_app(fake_gateway, phone, number=ABHA_NUMBER)
    assert "error" not in confirmed, confirmed
    assert (await _rows(owner_conn, order_id))[:2] == (["ABDM_LOGIN_DISCOVERY"], "LINKED")


async def test_c13_an_order_with_no_abha_identifier_links_on_demographics_and_the_phone_code(
        client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    """C-13: an order carrying no ABHA number and no address — matching demographics, ABDM's verified mobile = the
    order phone, the phone code → LINKED (no number needed on the request). With no ABHA on the order the patient
    cannot answer through the link (ABHA_NOT_POSSIBLE), so this runs under STRICT_UNLESS_DECLINED, where the ABHA
    holder's own link from their ABHA app is their yes (ABDM_PHR_LINK)."""
    from app.config import get_settings
    from tests.abdm_helpers import abdm_order
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    phone = "+919812323231"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None, address=None,
                                          patient_over={"age_years": None, "birth_date": "1984-05-01"})
    await drain()
    confirmed = await _link_from_the_abha_app(fake_gateway, phone, number=None)
    assert "error" not in confirmed, confirmed
    assert (await _rows(owner_conn, order_id))[:2] == (["ABDM_LOGIN_DISCOVERY"], "LINKED")


async def test_c13_the_link_init_checks_the_number_of_the_discovery_it_follows(client, make_member_key, owner_conn,
                                                                              fake_gateway):
    """C-13 at init/confirm (offer() is the one check): a discovery WITH N offered the care context; a later
    discovery of the same address WITHOUT a number is recorded nowhere, and init/confirm still read the offering
    discovery — the number is never taken from the init itself (ABDM's init carries none)."""
    phone = "+919812323241"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    found = await _discover(fake_gateway, mobile=phone[-10:], number=ABHA_NUMBER)
    assert _found(found)
    assert _found(await _discover(fake_gateway, mobile=phone[-10:])) == []
    init = await _init(fake_gateway, found)
    assert "error" not in init, init
    confirmed = await _confirm(fake_gateway, init["link"]["referenceNumber"], (await _link_code(phone))[:6])
    assert "error" not in confirmed
    assert (await _rows(owner_conn, order_id))[:2] == (["ABDM_LOGIN_DISCOVERY"], "LINKED")


# ================================================================================================ P-4
async def test_the_quiet_period_also_holds_the_abha_app_link(client, make_member_key, owner_conn, fake_gateway,
                                                             monkeypatch):
    """P-4 / spec I-5: a report younger than ABDM_LINK_QUIET_MINUTES is neither discovered nor linked from the ABHA
    app; past the quiet period it goes through."""
    from app.config import get_settings
    phone = "+919812323041"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    monkeypatch.setattr(get_settings(), "ABDM_LINK_QUIET_MINUTES", 60)
    assert _found(await _discover(fake_gateway, mobile=phone[-10:], number=ABHA_NUMBER)) == []
    await owner_conn.execute(text("UPDATE order_reports SET created_at = created_at - interval '61 minutes' WHERE "
                                  "order_id = :o"), {"o": order_id})
    confirmed = await _link_from_the_abha_app(fake_gateway, phone)
    assert "error" not in confirmed
    assert (await _cc(owner_conn, order_id))[1] == "LINKED"


async def test_a_young_report_is_not_linked_at_confirm(client, make_member_key, owner_conn, fake_gateway,
                                                       monkeypatch):
    """P-4: discovered and initiated before the report, a confirm while a NEW report is inside its quiet period links
    nothing."""
    from app.config import get_settings
    from tests.results_helpers import H, add_report
    phone = "+919812323051"
    w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False, tests=("CBC",))
    found = await _discover(fake_gateway, mobile=phone[-10:], number=ABHA_NUMBER)
    init = await _init(fake_gateway, found)
    code = (await _link_code(phone))[:6]
    monkeypatch.setattr(get_settings(), "ABDM_LINK_QUIET_MINUTES", 60)
    await owner_conn.execute(text("UPDATE order_reports SET created_at = created_at - interval '61 minutes' WHERE "
                                  "order_id = :o"), {"o": order_id})
    await add_report(client, H(w.near), order_id, ["HBA1C", "LIPID"])
    confirmed = await _confirm(fake_gateway, init["link"]["referenceNumber"], code)
    assert confirmed["error"]["code"] == "ABDM-1011"
    assert (await _cc(owner_conn, order_id))[1] != "LINKED"


# ================================================================================================ P-14
async def test_discovery_cost_does_not_grow_with_the_labs_orders(client, make_member_key, owner_conn, fake_gateway):
    """P-14 / security I-7 / data D10: discovery starts from indexed lookups (the verified address, the order phone),
    never a scan of the lab's orders — the same number of SQL statements with 0 and with 20,000 unrelated orders,
    answered inside the 8-second budget (fix-r1 P-14)."""
    from sqlalchemy import event

    from app.db import get_engine
    phone = "+919812323061"
    w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone)
    counted: list[int] = []

    def count(*_a, **_k):
        counted[-1] += 1

    async def statements() -> int:
        counted.append(0)
        event.listen(get_engine().sync_engine, "before_cursor_execute", count)
        try:
            assert len(_found(await _discover(fake_gateway))) == 1
        finally:
            event.remove(get_engine().sync_engine, "before_cursor_execute", count)
        return counted[-1]
    before = await statements()
    cols = [c for c in (await owner_conn.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'orders' AND table_schema = 'public' "
        "AND is_generated = 'NEVER' AND identity_generation IS NULL ORDER BY ordinal_position"))).scalars()]
    # Copies of the order at the same lab on OTHER phones (initial state; everything else as the original).
    picks = {"id": "gen_random_uuid()", "code_digest": "NULL", "phone_digest": "md5(random()::text)",
             "status": "'SENT'"}
    select_list = ", ".join(picks.get(c, c) for c in cols)
    await owner_conn.execute(text(f"INSERT INTO orders ({', '.join(cols)}) SELECT {select_list} FROM orders, "
                                  "generate_series(1, 20000) WHERE orders.id = :o"), {"o": order_id})
    started = time.monotonic()
    after = await statements()
    assert after == before and time.monotonic() - started < 8
    del w


async def test_a_revoke_waits_for_no_discovery(owner_conn, fake_gateway, monkeypatch, no_publish_gates):
    """P-14: a revocation queued behind 50 slow discoveries is processed within one second (separate lanes)."""
    from app.abdm import inbox
    from app.abdm import worker as abdm_worker
    from app.abdm.operations import CallbackKind
    done = []

    async def slow_discovery(db, row, body):
        await asyncio.sleep(0.2)

    async def revoke(db, row, body):
        done.append(time.monotonic())
    monkeypatch.setitem(inbox.HANDLERS, CallbackKind.DISCOVER, slow_discovery)
    monkeypatch.setitem(inbox.HANDLERS, CallbackKind.CONSENT_HIP_NOTIFY, revoke)
    for _ in range(50):
        await insert_callback(owner_conn, kind="DISCOVER", body="{}")
    stop = asyncio.Event()
    task = asyncio.create_task(abdm_worker.run(stop))
    await asyncio.sleep(0.3)
    t0 = time.monotonic()
    await insert_callback(owner_conn, kind="CONSENT_HIP_NOTIFY", body="{}")
    for _ in range(60):
        if done:
            break
        await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=20)
    assert done and done[0] - t0 < 1.0


async def test_discover_is_limited_per_abha_address(client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    """P-14: past ABDM_DISCOVER_PER_ADDRESS_PER_MINUTE discoveries for one ABHA address, further ones are dropped
    RATE_LIMITED (no answer); another address is not affected."""
    from app.config import get_settings
    await _order(client, make_member_key, owner_conn, "+919812323071")
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVER_PER_ADDRESS_PER_MINUTE", 2)
    for _ in range(4):
        await fake_gateway.control.post("/_control/discover", json={"hip_id": HFR_A, "abha_address": ABHA_ADDRESS,
                                                                    "name": "Meena Test", "gender": "F",
                                                                    "year_of_birth": 1984})
    await drain()
    reasons = (await owner_conn.execute(text("SELECT drop_reason::text FROM abdm_callbacks WHERE kind = 'DISCOVER' "
                                             "ORDER BY received_at"))).scalars().all()
    assert reasons == [None, None, "RATE_LIMITED", "RATE_LIMITED"]
    await fake_gateway.control.post("/_control/discover", json={"hip_id": HFR_A, "abha_address": "other.one@sbx",
                                                                "name": "X", "gender": "F", "year_of_birth": 1990})
    await drain()
    assert (await owner_conn.execute(text("SELECT drop_reason FROM abdm_callbacks WHERE kind = 'DISCOVER' ORDER BY "
                                          "received_at DESC LIMIT 1"))).scalar_one() is None


# ================================================================================================ P-17
async def test_the_on_discover_budget_counts_from_the_discovers_receipt(client, make_member_key, owner_conn,
                                                                      fake_gateway, monkeypatch):
    """P-17 / data D5 (mutation B04): processed inside the budget, but the reply would leave after it → never sent."""
    from app.abdm import dispatcher, inbox
    from app.config import get_settings
    await _order(client, make_member_key, owner_conn, "+919812323081")
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_BUDGET_SECONDS", 2.0)
    before = len(fake_gateway.received("ON_DISCOVER"))
    await fake_gateway.control.post("/_control/discover", json={
        "hip_id": HFR_A, "abha_address": ABHA_ADDRESS, "name": "Meena Test", "gender": "F", "year_of_birth": 1984})
    await asyncio.sleep(1.4)
    await inbox.run_once()
    await asyncio.sleep(1.0)
    await dispatcher.run_once()
    assert len(fake_gateway.received("ON_DISCOVER")) == before
    [reply] = (await ledger(owner_conn, "ON_DISCOVER"))[-1:]
    assert reply["status"] == "DROPPED_BY_GATE" and reply["answers_callback_id"] is not None


# ================================================================================================ data B02 / B05 / M-5
async def test_an_order_without_a_current_report_is_never_found(client, make_member_key, owner_conn, fake_gateway):
    """Data B02: the only report was withdrawn → nothing to discover."""
    from tests.results_helpers import H
    w, order_id, rep, _p = await _order(client, make_member_key, owner_conn, "+919812323091")
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{rep['id']}/withdraw", json={"reason": "WRONG_FILE"},
                          headers=H(w.near))
    assert r.status_code == 200, r.text
    assert _found(await _discover(fake_gateway)) == []


async def test_a_link_init_over_two_order_phones_is_refused(client, make_member_key, owner_conn, fake_gateway):
    """Data B05: care contexts of orders with DIFFERENT phones in one init → refused; no code is texted to anyone."""
    from tests.abdm_helpers import patient_answers, patient_verifies
    from tests.orders_helpers import body, key_headers, place
    from tests.results_helpers import H, add_report
    first, second = "+919812323101", "+919812323102"
    w, _o1, _r1, _p1 = await _order(client, make_member_key, owner_conn, first)
    o2 = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=second,
                                                         abha_number="91-2345-6789-0123", birth_date="1984-05-01",
                                                         age_years=None))
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o2['id']}/{step}", headers=H(w.near))
    await add_report(client, H(w.near), o2["id"], ["CBC", "HBA1C", "LIPID"])
    await patient_verifies(client, await patient_answers(client, second))
    await drain()
    found = await _discover(fake_gateway)
    assert len(_found(found)) == 2
    init = await _init(fake_gateway, found)
    assert init["error"]["code"] == "ABDM-1010"
    from tests.orders_helpers import messages_to
    for phone in (first, second):
        assert [t for t, _b in await messages_to(phone) if t == "ABDM_LINK_OTP"] == []


async def test_a_confirm_that_fails_after_the_code_check_can_be_retried(client, make_member_key, owner_conn,
                                                                       fake_gateway, monkeypatch):
    """Data M-5: the link code is consumed IN the confirm's own transaction — a confirm that fails after a right code
    (a deadlock, a transient error) is retried by the inbox and links."""
    from app.abdm import linking
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    phone = "+919812323111"
    _w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, agree=None)
    init = await _init(fake_gateway, await _discover(fake_gateway))
    code = (await _link_code(phone))[:6]
    real, calls = linking.publish_chain, []

    async def fail_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("transient")
        return await real(*args, **kwargs)
    monkeypatch.setattr(linking, "publish_chain", fail_once)
    r = await fake_gateway.control.post("/_control/link-confirm", json={"hip_id": HFR_A,
                                                                        "link_ref": init["link"]["referenceNumber"],
                                                                        "otp": code})
    assert r.status_code == 200
    await drain()
    await owner_conn.execute(text("UPDATE abdm_callbacks SET available_at = now() WHERE status = 'PENDING'"))
    await drain()
    assert (await _cc(owner_conn, order_id))[1] == "LINKED"
    assert "error" not in fake_gateway.received("ON_LINK_CONFIRM")[-1].body


async def test_link_init_refusal_and_no_match_look_the_same(client, make_member_key, owner_conn, fake_gateway,
                                                            monkeypatch):
    """Security minor M-10: a matched order whose phone has used its code limit gets exactly the "no match" body."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    phone = "+919812323121"
    await _order(client, make_member_key, owner_conn, phone, agree=None)
    found = await _discover(fake_gateway)
    from app.errors import ApiError
    from app.people import service as people

    async def limited(*args, **kwargs):
        raise ApiError(429, "TOO_MANY_CODES", "limit", None)
    monkeypatch.setattr(people, "_new_challenge", limited)
    refused = await _init(fake_gateway, found, txn="txn-same")
    nobody = await _init(fake_gateway, {"patient": [{"referenceNumber": "RHXAAAAAAAAAA",
                                                     "careContexts": [{"referenceNumber": "RHXBBBBBBBBBB"}]}]},
                         txn="txn-same")
    for body in (refused, nobody):
        body.pop("response")
    assert refused == nobody and refused["error"]["code"] == "ABDM-1010"
