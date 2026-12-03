"""Plan 05 review round 1 (three reviewers; coordinator rulings G-1..G-12). Each test reproduces one finding and was
watched failing before the fix (ledger ``.superpowers/sdd/2026-11-27-plan-05-family-orders/progress.md``)."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from tests.family_helpers import (
    FAMILY_PHONE,
    fam_headers,
    family_app,
    family_body,
    family_world,
    move_holds_back,
    place_family,
)
from tests.orders_helpers import H, body, count, key_headers, link_token, messages_to, place
from tests.results_helpers import add_report, correct, move_alert_clock
from tests.test_order_timers import age, sweep
from tests.test_patient_links import open_order
from tests.test_patient_results import ABHA

VICTIM = "+919812377101"
OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:asha"}  # noqa: E731
LAB_PHONE = "+918040001234"


def _set(monkeypatch, **values):
    from app.config import get_settings
    for name, value in values.items():
        monkeypatch.setattr(get_settings(), name, value)


async def _cancel(client, app, order_id, actor="acct-holder-7"):
    r = await client.post(f"/api/v1/orders/{order_id}/cancel", json={}, headers=fam_headers(app, actor))
    assert r.status_code == 200, r.text
    return r


async def _lab(client, lab, order_id, *steps):
    for step in steps:
        r = await client.post(f"/api/v1/lab/orders/{order_id}/{step}", headers=H(lab))
        assert r.status_code == 200, (step, r.text)


async def _lab_phone(owner_conn, lab_id, phone=LAB_PHONE):
    from tests.test_family_critical import _lab_phone as set_phone
    await set_phone(owner_conn, lab_id, phone)


# =========================================================================== G-1: ceilings per (sender, phone)


async def test_one_sender_cannot_block_another_senders_orders_links_or_texts(client, make_member_key, owner_conn,
                                                                            monkeypatch):
    """Security C-1 / spec I-3 (ruling G-1): app A filling a phone's budgets leaves app B's order, link and texts and a
    clinic's orders to that phone untouched."""
    _set(monkeypatch, ORDERS_PER_PHONE_PER_DAY=3, PATIENT_LINKS_PER_PHONE_PER_DAY=3, PATIENT_TEXTS_PER_PHONE_PER_DAY=6)
    f = await family_world(client, make_member_key, owner_conn)
    app_b = await family_app(make_member_key, owner_conn, "Other Family App – TEST ONLY")
    real = await place(client, key_headers(f.clinic), body(f.doctor_id, phone=VICTIM))   # the victim's real order
    r = await client.post(f"/api/v1/orders/{real['id']}/resend-link", json={}, headers=key_headers(f.clinic))
    assert r.status_code == 202, r.text                         # (control: the clinic's own resend works)
    for n in range(3):                                         # app A: 3 orders, each cancelled at once (6 texts)
        o = await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref=f"x{n}",
                                                          account=f"acct-evil-{n}"))
        await _cancel(client, f.app, o["id"])
    r = await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="x9"), expect=429)
    assert r["detail"]["code"] == "TOO_MANY_ORDERS_FOR_PHONE"            # A's own budget is spent ...
    b_order = await place_family(client, app_b, family_body("ASK_PATIENT", phone=VICTIM, ref="b1"))   # ... B's is not
    # A's 3 links (and B's 1) do not use up the clinic's per-phone resends (limit 3; the clinic has used 2).
    r = await client.post(f"/api/v1/orders/{real['id']}/resend-link", json={}, headers=key_headers(f.clinic))
    assert r.status_code == 202, r.text
    for _ in range(4):                                          # a doctor's orders are never refused, URGENT or not
        await place(client, key_headers(f.clinic), {**body(f.doctor_id, phone=VICTIM), "urgency": "URGENT"})
    # B's reminder goes out although A's texts (6) filled "the phone's" routine budget before.
    await age(owner_conn, b_order["id"], 25)
    assert (await sweep())["reminded"] >= 1
    sent = [t for t, _b in await messages_to(VICTIM)]
    assert "ORDER_REMINDER" in sent, sent
    assert await count(owner_conn, "SELECT count(*) FROM phone_text_holds") == 0


async def test_doctor_orders_are_never_refused_by_the_order_ceiling(client, make_member_key, owner_conn, monkeypatch):
    """Spec I-3 (G-1): the order ceiling applies to family-app orders only."""
    _set(monkeypatch, ORDERS_PER_PHONE_PER_DAY=2)
    f = await family_world(client, make_member_key, owner_conn)
    for _ in range(4):
        await place(client, key_headers(f.clinic), {**body(f.doctor_id, phone=VICTIM), "urgency": "URGENT"})
    assert await count(owner_conn, "SELECT count(*) FROM orders WHERE urgency = 'URGENT'") == 4


async def test_cancelled_orders_still_count_within_the_same_sender(client, make_member_key, owner_conn, monkeypatch):
    """Data M-3 (mutation M29 survived): create-and-cancel cannot reset the count."""
    _set(monkeypatch, ORDERS_PER_PHONE_PER_DAY=2)
    f = await family_world(client, make_member_key, owner_conn)
    for n in range(2):
        o = await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref=f"c{n}"))
        await _cancel(client, f.app, o["id"])
    r = await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="c9"), expect=429)
    assert r["detail"]["code"] == "TOO_MANY_ORDERS_FOR_PHONE"


async def test_order_ceiling_window_is_24_hours(client, make_member_key, owner_conn, monkeypatch):
    """Data M-3 (mutation M03 survived: a 1-hour window passed every test)."""
    _set(monkeypatch, ORDERS_PER_PHONE_PER_DAY=1)
    f = await family_world(client, make_member_key, owner_conn)
    first = await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="w1"))
    await owner_conn.execute(text("UPDATE orders SET created_at = now() - interval '23 hours' WHERE id = :o"),
                             {"o": first["id"]})
    await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="w2"), expect=429)
    await owner_conn.execute(text("UPDATE orders SET created_at = now() - interval '25 hours' WHERE id = :o"),
                             {"o": first["id"]})
    await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="w3"))


async def test_routine_text_ceiling_serialises_two_texts_with_one_slot_left(client, make_member_key, owner_conn,
                                                                            monkeypatch):
    """Data M-3 (mutation M05 survived; probe P2 proved the race): two reminders, one slot → 1 sent, 1 held."""
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.orders.models import Order
    from app.orders.timers import _remind
    f = await family_world(client, make_member_key, owner_conn)
    ids = [(await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref=f"m{i}")))["id"]
           for i in range(2)]
    _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=3)                 # 2 links sent: one slot left
    for o in ids:
        await age(owner_conn, o, 25)

    async def remind(order_id):
        async with SessionLocal() as s, s.begin():
            order = (await s.execute(select(Order).where(Order.id == order_id).with_for_update())).scalar_one()
            await _remind(s, order)
            await asyncio.sleep(0.5)          # hold the transaction open: the other one runs meanwhile
    await asyncio.gather(*(remind(o) for o in ids))
    sent = [t for t, _b in await messages_to(VICTIM)].count("ORDER_REMINDER")
    held = (await owner_conn.execute(text("SELECT coalesce(sum(held_count), 0) FROM phone_text_holds"))).scalar_one()
    assert (sent, held) == (1, 1)


async def test_operator_sees_orders_cancelled_before_any_lab_acted_per_sender_and_phone(client, make_member_key,
                                                                                       owner_conn):
    """G-1: an abusive app is visible — per (sender, phone) counts of orders cancelled before any lab acted."""
    from app.cli import _cancelled_order_status
    f = await family_world(client, make_member_key, owner_conn)
    for n in range(3):
        o = await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref=f"z{n}"))
        await _cancel(client, f.app, o["id"])
    accepted = await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM, ref="z9"))
    await _lab(client, f.near, accepted["id"], "accept")
    await _cancel(client, f.app, accepted["id"])               # a lab acted: not counted
    rows = await _cancelled_order_status()
    assert [(r[0], r[2]) for r in rows] == [(f.app.member_id, 3)], rows
    assert all(VICTIM[-10:] not in str(r) for r in rows)


async def test_morning_summary_per_sender_and_phone_in_each_senders_words(client, make_member_key, owner_conn,
                                                                         monkeypatch):
    """G-1 (summary per sender) + spec M-1 / data M-2 (G-12): "since our last message", and "the app you ordered
    through" for a family app's holds, "your clinic" for a clinic's."""
    from app.messaging import ceiling
    f = await family_world(client, make_member_key, owner_conn)
    fam = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM)))["id"]
    clin = (await place(client, key_headers(f.clinic), body(f.doctor_id, phone=VICTIM)))["id"]
    _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0)
    for o in (fam, clin):
        await age(owner_conn, o, 25)
    await sweep()
    assert await count(owner_conn, "SELECT count(*) FROM phone_text_holds") == 2
    await move_holds_back(owner_conn)
    _set(monkeypatch, PHONE_SUMMARY_HOUR_IST=0)
    from app.db import SessionLocal
    async with SessionLocal() as s, s.begin():
        assert await ceiling.send_morning_summaries(s) == 2
    summaries = sorted(b for t, b in await messages_to(VICTIM) if t == "PHONE_DAILY_SUMMARY")
    assert len(summaries) == 2
    assert all(b.startswith("Since our last message") and "yesterday" not in b for b in summaries)
    # Review round 3 (J-3): each order with an instruction that works in its state (waiting for a lab: a new link).
    assert sum("open Family App - TEST ONLY to get a new link" in b for b in summaries) == 1
    assert sum("ask your clinic for a new link" in b for b in summaries) == 1


# =========================================================================== G-2: never promise a link the patient lacks


async def test_the_first_results_link_is_never_held(client, make_member_key, owner_conn, monkeypatch):
    """Spec I-1 / data I-2 (G-2): the first text carrying a working results link is ESSENTIAL — partial or not."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM)))["id"]
    await _lab(client, f.near, order_id, "accept", "sample-collected")
    _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0)
    await add_report(client, H(f.near), order_id, ["CBC"])               # partial, first results text
    sent = [t for t, _b in await messages_to(VICTIM)]
    assert sent == ["RESULT_READY"], sent
    assert await count(owner_conn, "SELECT count(*) FROM patient_links WHERE order_id = :o AND purpose = 'RESULT'",
                       o=order_id) == 1


async def test_a_critical_partial_result_text_is_never_held(client, make_member_key, owner_conn, monkeypatch):
    """Data I-2 (G-2): a partial report carrying a critical value is not routine (clinic order: the patient's text)."""
    from tests.results_helpers import at_sample
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=VICTIM)
    await add_report(client, H(w.near), order_id, ["CBC"])               # first partial: texted
    _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0, RESULT_TEXTS_PER_ORDER_PER_DAY=10)
    await add_report(client, H(w.near), order_id, ["HBA1C"], critical=True)
    assert [t for t, _b in await messages_to(VICTIM)].count("RESULT_READY") == 2


async def test_whenever_a_report_is_visible_the_phone_has_a_working_results_link(client, make_member_key, owner_conn,
                                                                                monkeypatch):
    """G-2 invariant: after any combination of holds, an order with a visible report has a live RESULT link that was
    texted to the order's phone (no "open the latest link" promise without one)."""
    async def check(order_id):
        import hashlib
        texted = {hashlib.sha256(link_token(b).encode()).hexdigest() for _t, b in await messages_to(VICTIM) if "onp_" in b}
        live = set((await owner_conn.execute(text(
            "SELECT token_hash FROM patient_links WHERE order_id = :o AND purpose = 'RESULT' AND revoked_at IS NULL "
            "AND expires_at > now()"), {"o": order_id})).scalars())
        assert live and live <= texted, (order_id, len(live), len(texted))

    f = await family_world(client, make_member_key, owner_conn)
    _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0, RESULT_TEXTS_PER_ORDER_PER_DAY=1)
    for n, (first, second, critical) in enumerate([(["CBC"], ["HBA1C", "LIPID"], False),
                                                   (["CBC"], ["HBA1C"], True),
                                                   (["CBC", "HBA1C", "LIPID"], None, True)]):
        order_id = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM,
                                                                  ref=f"inv{n}")))["id"]
        await _lab(client, f.near, order_id, "accept", "sample-collected")
        report = await add_report(client, H(f.near), order_id, first, critical=critical)
        await check(order_id)
        if second:
            await add_report(client, H(f.near), order_id, second)
            await check(order_id)
        await correct(client, H(f.near), order_id, report["id"], tests=first)
        await check(order_id)


# =========================================================================== G-3: the holder of the order's phone


async def _adult_relative(client, f, mode="ASK_PATIENT", lab=None, basis="ADULT_PATIENT_AGREED", phone=VICTIM,
                          expect=201, **extra):
    return await place_family(client, f.app, family_body(mode, lab, relationship="PARENT", basis=basis, ref="parent-1",
                                                         phone=phone, **extra), expect=expect)


async def test_a_link_answer_is_recorded_as_the_holder_of_the_orders_phone(client, make_member_key, owner_conn):
    """Security I-1 / spec M-5 (G-3): the link + OTP proves the order's phone, not the patient."""
    f = await family_world(client, make_member_key, owner_conn)
    await owner_conn.execute(text("UPDATE members SET hfr_id = 'IN2910000001' WHERE id = :m"), {"m": f.near.member_id})
    payload = family_body("CHOSEN_IN_APP", f.near, phone=VICTIM)
    payload["patient"]["abha_number"] = ABHA
    order_id = (await place_family(client, f.app, payload))["id"]
    await _lab(client, f.near, order_id, "accept", "sample-collected")
    await add_report(client, H(f.near), order_id, ["CBC", "HBA1C", "LIPID"])
    token = link_token([b for t, b in await messages_to(VICTIM) if t == "RESULT_READY"][-1])
    patient = await open_order(client, VICTIM, token=token)
    assert (await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=patient)).status_code == 200
    assert (await owner_conn.execute(text("SELECT channel::text FROM abha_agreements"))).scalars().all() == [
        "ORDER_PHONE_LINK"]


@pytest.mark.parametrize("basis", ["ADULT_PATIENT_AGREED", "LAWFUL_GUARDIAN_OF_ADULT"])
async def test_the_app_cannot_overturn_the_phone_holders_abha_answer(client, make_member_key, owner_conn, basis):
    """Security I-1 probe P4 (G-3): choosing the guardian basis no longer gets round the rule."""
    f = await family_world(client, make_member_key, owner_conn)
    await owner_conn.execute(text("UPDATE members SET hfr_id = 'IN2910000001' WHERE id = :m"), {"m": f.near.member_id})
    payload = family_body("CHOSEN_IN_APP", f.near, relationship="PARENT", basis=basis, ref="parent-9", phone=VICTIM)
    payload["patient"]["abha_number"] = ABHA
    order_id = (await place_family(client, f.app, payload))["id"]
    await _lab(client, f.near, order_id, "accept", "sample-collected")
    await add_report(client, H(f.near), order_id, ["CBC", "HBA1C", "LIPID"])
    token = link_token([b for t, b in await messages_to(VICTIM) if t == "RESULT_READY"][-1])
    patient = await open_order(client, VICTIM, token=token)
    assert (await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)).status_code == 200
    r = await client.post(f"/api/v1/orders/{order_id}/abha", json={"agree": True}, headers=fam_headers(f.app))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PHONE_HOLDER_DECIDED", r.text
    assert "patient" not in r.json()["detail"]["message"].lower()


@pytest.mark.parametrize("basis", ["ADULT_PATIENT_AGREED", "LAWFUL_GUARDIAN_OF_ADULT"])
async def test_the_app_cannot_move_an_order_the_phone_holder_chose_a_lab_for(client, make_member_key, owner_conn,
                                                                            basis):
    """Spec I-2 probe P1 (G-3): the holder chose MID through the link; the app may not move it to NEAR."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await _adult_relative(client, f, basis=basis))["id"]
    patient = await open_order(client, VICTIM)
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(f.mid.member_id)}, headers=patient)
    assert r.status_code == 200, r.text
    r = await client.post(f"/api/v1/orders/{order_id}/lab-choice", json={"lab_id": str(f.near.member_id)},
                          headers=fam_headers(f.app))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PHONE_HOLDER_DECIDED", r.text
    # Review round 2 (H-3): once the holder's lab declines, the holder's choice no longer exists — the app may propose
    # a lab again (the holder is texted; test_plan05_round2.test_the_block_lifts_when_the_holders_lab_declines).
    await client.post(f"/api/v1/lab/orders/{order_id}/decline", json={"reason": "NO_CAPACITY"}, headers=H(f.mid))
    r = await client.post(f"/api/v1/orders/{order_id}/lab-choice", json={"lab_id": str(f.near.member_id)},
                          headers=fam_headers(f.app))
    assert r.status_code == 200, r.text


async def test_the_app_cannot_move_an_order_the_phone_holder_redeemed_at_a_lab(client, make_member_key, owner_conn):
    """G-3: the code the holder redeemed (with the OTP to the order's phone) is not voided by the app."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await _adult_relative(client, f, "DECIDE_LATER"))["id"]
    code = re.search(r"code is ([A-Z0-9-]+)\.", [b for t, b in await messages_to(VICTIM) if t == "ORDER_CODE"][-1]
                     ).group(1)
    r = await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(f.far))
    assert r.status_code == 202, r.text
    otp = re.search(r"\b(\d{6})\b", [b for t, b in await messages_to(VICTIM) if t == "OTP"][-1]).group(1)
    r = await client.post("/api/v1/lab/order-codes/redeem", json={"code": code, "challenge_id": r.json()["challenge_id"],
                                                                   "otp": otp}, headers=H(f.far))
    assert r.status_code == 200, r.text
    r = await client.post(f"/api/v1/orders/{order_id}/lab-choice", json={"lab_id": str(f.near.member_id)},
                          headers=fam_headers(f.app))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PHONE_HOLDER_DECIDED", r.text


async def test_an_app_lab_choice_on_an_adult_relatives_order_texts_the_orders_phone(client, make_member_key,
                                                                                   owner_conn):
    """Spec I-2 probe P1b (G-3): the holder is told of the app's choice with the link to change it (round 2, spec M-1:
    the voided code is named — test_plan05_round2.test_the_holder_text_says_plainly_...). SELF orders are not texted
    (the app's user IS the holder)."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await _adult_relative(client, f, "DECIDE_LATER"))["id"]
    r = await client.post(f"/api/v1/orders/{order_id}/lab-choice", json={"lab_id": str(f.near.member_id)},
                          headers=fam_headers(f.app))
    assert r.status_code == 200, r.text
    sent = [(t, b) for t, b in await messages_to(VICTIM)]
    assert [t for t, _b in sent] == ["ORDER_CODE", "ORDER_SENT"], sent
    assert "onp_" in sent[-1][1] and "Near - TEST ONLY" in sent[-1][1]
    # Chosen in the app at creation for an adult relative: texted too.
    other = "+919812377102"
    await _adult_relative(client, f, "CHOSEN_IN_APP", f.mid, phone=other, account="acct-other")
    assert [t for t, _b in await messages_to(other)] == ["ORDER_SENT"]
    # SELF: nothing.
    mine = "+919812377103"
    await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.mid, phone=mine, ref="me"))
    assert await messages_to(mine) == []


# =========================================================================== G-4: sensitive tests are SELF only


async def test_sensitive_tests_are_for_the_account_holder_themself(client, make_member_key, owner_conn):
    """Security I-2 (G-4): pregnancy tests and PSA through a family app only with relationship SELF."""
    from tests.catalogue_helpers import price
    f = await family_world(client, make_member_key, owner_conn)
    for code, paise in {"BHCG": 40_000, "URINE_PREG": 10_000, "PSA": 50_000}.items():
        await price(client, f.near, code, paise)
    for code in ("BHCG", "URINE_PREG", "PSA"):
        r = await _adult_relative(client, f, "CHOSEN_IN_APP", f.near, tests=[code], expect=422)
        assert r["detail"]["code"] == "TEST_ONLY_FOR_SELF", r
        assert code in r["detail"]["message"]
    for i, code in enumerate(("BHCG", "URINE_PREG", "PSA")):
        await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, tests=[code], ref=f"self-{i}",
                                                      phone=f"+91981237720{i}"))


async def test_seed_v4_marks_exactly_the_sensitive_tests_self_only(client):
    from app.catalogue.seed import SEED_FILE, read_seed
    doc = read_seed(SEED_FILE)
    assert doc["seed_version"] == 4
    assert sorted(t["code"] for t in doc["tests"] if t["family_rule"] == "SELF_ONLY") == ["BHCG", "PSA", "URINE_PREG"]


# =========================================================================== G-5: the critical text says which order


async def test_the_critical_text_carries_the_orders_reference_and_a_results_link(client, make_member_key, owner_conn,
                                                                                monkeypatch):
    """Spec I-4 (G-5): a parent with three family orders on one phone can tell which one; the link is essential even
    above the ceiling. No name, relationship, test or value."""
    _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0)
    f = await family_world(client, make_member_key, owner_conn)
    await _lab_phone(owner_conn, f.near.member_id)
    order_id = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM,
                                                              relationship="CHILD",
                                                              basis="PARENT_OR_GUARDIAN_OF_MINOR", age=9,
                                                              name="Ravi Family")))["id"]
    await _lab(client, f.near, order_id, "accept", "sample-collected")
    await add_report(client, H(f.near), order_id, ["CBC"], critical=True)
    ref = (await client.get(f"/api/v1/orders/{order_id}", headers=fam_headers(f.app))).json()["short_ref"]
    assert re.fullmatch(r"[0-9A-F]{4}-[0-9A-F]{4}", ref)
    critical = [b for t, b in await messages_to(VICTIM) if t == "CRITICAL_RESULT_PATIENT"]
    assert len(critical) == 1 and ref in critical[0], critical
    token = link_token(critical[0])
    assert (await client.post("/api/v1/patient-links/peek", json={"token": token})).status_code == 200
    patient = await open_order(client, VICTIM, token=token)
    assert (await client.get("/api/v1/patient/order/results", headers=patient)).status_code == 200
    for leaked in ("Ravi", "child", "CHILD", "CBC", "Haemoglobin", "13.5"):
        assert leaked not in critical[0]


# =========================================================================== G-6: a no-doctor alert closes by human contact


async def _family_critical(client, f, owner_conn, phone=VICTIM):
    from tests.test_webhooks import new_secret
    await _lab_phone(owner_conn, f.near.member_id)
    await new_secret(client, f.app)
    order_id = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=phone)))["id"]
    await _lab(client, f.near, order_id, "accept", "sample-collected")
    await add_report(client, H(f.near), order_id, ["CBC"], critical=True)
    return order_id


async def _alert(owner_conn, order_id):
    return (await owner_conn.execute(text(
        "SELECT acknowledged_at, acknowledged_role, acknowledged_by, seen_in_app_at, seen_in_app_by, raised_at "
        "FROM critical_alerts WHERE order_id = :o"), {"o": order_id})).one()


async def test_the_apps_acknowledgement_is_seen_in_app_and_closes_nothing(client, make_member_key, owner_conn,
                                                                         operator_key):
    """Spec I-5 / security Q4 / data Q2 (G-6): the lab reminder still goes and the operator still sees the order."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = await _family_critical(client, f, owner_conn)
    r = await client.post(f"/api/v1/orders/{order_id}/critical-alerts/acknowledge", headers=fam_headers(f.app))
    assert r.status_code == 200, r.text
    assert r.json()["acknowledged"] == 0 and r.json()["recorded_as"] == "SEEN_IN_APP"
    alert = await _alert(owner_conn, order_id)
    assert alert.acknowledged_at is None and alert.seen_in_app_by == "acct-holder-7"
    await move_alert_clock(owner_conn, "UPDATE critical_alerts SET escalate_due_at = now() - interval '1 minute' "
                           "WHERE order_id = :o", {"o": order_id})
    await sweep()
    assert [t for t, _b in await messages_to(LAB_PHONE)] == ["CRITICAL_NO_DOCTOR_LAB", "CRITICAL_NO_DOCTOR_LAB_REMINDER"]
    items = (await client.get("/api/v1/admin/critical-alerts", headers=OP(operator_key))).json()["items"]
    assert order_id in [i["order_id"] for i in items]


async def test_the_operator_records_patient_contacted_with_a_reason(client, make_member_key, owner_conn, operator_key):
    """Spec I-5 (G-6): an audited operator route; the reason is required; the operator is named."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = await _family_critical(client, f, owner_conn)
    url = f"/api/v1/admin/critical-alerts/{order_id}/patient-contacted"
    r = await client.post(url, json={}, headers=OP(operator_key))
    assert r.status_code == 422, r.text
    r = await client.post(url, json={"reason": "OPERATOR_CONFIRMED_LAB_REACHED_PATIENT"}, headers={"X-API-Key": operator_key.raw})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "ACTOR_REQUIRED"
    r = await client.post(url, json={"reason": "OPERATOR_CONFIRMED_LAB_REACHED_PATIENT"}, headers=fam_headers(f.app))
    assert r.status_code == 403
    r = await client.post(url, json={"reason": "OPERATOR_CONFIRMED_LAB_REACHED_PATIENT"}, headers=OP(operator_key))
    assert r.status_code == 200 and r.json()["acknowledged"] == 1, r.text
    alert = await _alert(owner_conn, order_id)
    assert (alert.acknowledged_role, alert.acknowledged_by) == ("OPERATOR", "ops:asha")
    audit = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'critical.acknowledged' AND subject_id = :o"),
        {"o": order_id})).scalars().all()
    assert audit == [{"order_id": order_id, "alert_count": 1, "role": "OPERATOR", "reason": "OPERATOR_CONFIRMED_LAB_REACHED_PATIENT"}]
    assert order_id not in [i["order_id"] for i in (await client.get("/api/v1/admin/critical-alerts",
                                                                     headers=OP(operator_key))).json()["items"]]
    r = await client.post(url, json={"reason": "OPERATOR_CONFIRMED_LAB_REACHED_PATIENT"}, headers=OP(operator_key))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ALREADY_ACKNOWLEDGED"


async def test_the_operator_cannot_close_a_doctors_critical_alert(client, make_member_key, owner_conn, operator_key):
    from tests.results_helpers import at_sample
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=VICTIM)
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    r = await client.post(f"/api/v1/admin/critical-alerts/{order_id}/patient-contacted",
                          json={"reason": "OPERATOR_CONFIRMED_LAB_REACHED_PATIENT"}, headers=OP(operator_key))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "NO_OPEN_CRITICAL_ALERT", r.text


async def test_a_labs_patient_contacted_never_closes_a_doctor_orders_alert(client, make_member_key, owner_conn):
    """Data I-5 (mutation M25 survived: removing the NO_DOCTOR filter passed 129 tests)."""
    from tests.results_helpers import at_sample
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=VICTIM)
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    r = await client.post(f"/api/v1/lab/orders/{order_id}/critical-alerts/patient-contacted",
                          headers={"X-API-Key": w.near.raw, "X-Actor-Id": "lab:bench-1"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "NO_OPEN_CRITICAL_ALERT", r.text
    assert (await owner_conn.execute(text("SELECT acknowledged_at FROM critical_alerts WHERE order_id = :o"),
                                     {"o": order_id})).scalar_one() is None
    await move_alert_clock(owner_conn, "UPDATE critical_alerts SET escalate_due_at = now() - interval '1 minute' "
                           "WHERE order_id = :o", {"o": order_id})
    await sweep()
    escalated, unreached = (await owner_conn.execute(text(
        "SELECT escalated_at IS NOT NULL, unreached_at IS NOT NULL FROM critical_alerts WHERE order_id = :o"),
        {"o": order_id})).one()
    assert escalated or unreached          # the escalation path ran: the alert was never closed by the lab


async def test_the_database_keeps_lab_and_operator_closures_to_no_doctor_alerts(client, make_member_key, owner_conn,
                                                                               db_session):
    """Data I-5 (optional DB check, G-6): role LAB/OPERATOR ⇔ kind NO_DOCTOR, as the service role."""
    from sqlalchemy.exc import DBAPIError

    from tests.results_helpers import at_sample
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=VICTIM)
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    for role in ("LAB", "OPERATOR"):
        with pytest.raises(DBAPIError):
            async with db_session.begin_nested():
                await db_session.execute(text(
                    "UPDATE critical_alerts SET acknowledged_at = now(), acknowledged_role = :r, acknowledged_by = 'x', "
                    "acknowledged_by_actor_type = 'API_KEY' WHERE order_id = :o"), {"r": role, "o": order_id})


async def test_the_operator_lists_since_when_the_alert_was_raised_never_reset(client, make_member_key, owner_conn,
                                                                              operator_key):
    """Data M-5 / spec I-5 (G-6): "since" is the raise time; hourly retries do not move it."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = await _family_critical(client, f, owner_conn)
    await move_alert_clock(owner_conn, "UPDATE critical_alerts SET raised_at = now() - interval '3 hours', "
                           "escalate_due_at = now() - interval '2 hours' WHERE order_id = :o", {"o": order_id})
    await sweep()
    await move_alert_clock(owner_conn, "UPDATE critical_alerts SET unreached_at = now() - interval '61 minutes' "
                           "WHERE order_id = :o", {"o": order_id})
    await sweep()
    raised = (await _alert(owner_conn, order_id)).raised_at
    items = (await client.get("/api/v1/admin/critical-alerts", headers=OP(operator_key))).json()["items"]
    [item] = [i for i in items if i["order_id"] == order_id]
    assert datetime.fromisoformat(item["since"]) == raised


async def test_lab_patient_contacted_rechecks_the_lab_under_the_lock(client, make_member_key, owner_conn, monkeypatch):
    """Security M-4 (DONT-DO #61 shape): the order moved away from the lab while the call waited for the lock."""
    from app.orders import service as orders
    f = await family_world(client, make_member_key, owner_conn)
    order_id = await _family_critical(client, f, owner_conn)
    real = orders.lock_parties

    async def moved_meanwhile(db, order, lab_id=None):
        await owner_conn.execute(text("ALTER TABLE orders DISABLE TRIGGER USER"))
        try:
            await owner_conn.execute(text("UPDATE orders SET lab_member_id = :m WHERE id = :o"),
                                     {"m": f.mid.member_id, "o": order_id})
        finally:
            await owner_conn.execute(text("ALTER TABLE orders ENABLE TRIGGER USER"))
        return await real(db, order, lab_id)
    monkeypatch.setattr(orders, "lock_parties", moved_meanwhile)
    r = await client.post(f"/api/v1/lab/orders/{order_id}/critical-alerts/patient-contacted",
                          headers={"X-API-Key": f.near.raw, "X-Actor-Id": "lab:bench-1"})
    assert r.status_code == 404, r.text


# =========================================================================== G-7: phone_text_holds guarded


async def test_held_text_history_cannot_be_rewritten_by_the_service_role(client, make_member_key, owner_conn,
                                                                        db_session):
    """Security I-3 / data I-1 (DONT-DO #53 repeat): each illegal change refused as network_app; legal ones pass."""
    from sqlalchemy.exc import DBAPIError

    from app.security import contacts
    f = await family_world(client, make_member_key, owner_conn)
    p = contacts.protect_phone(VICTIM)
    hf, ef = contacts.current_fingerprints()
    await owner_conn.execute(text(
        "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
        "enc_key_fp, held_on, held_count, summary_sent_at) VALUES (:s, :d, :e, :m, :h, :f, current_date - 1, 7, now())"),
        {"s": f.app.member_id, "d": p.digest, "e": p.encrypted, "m": p.mask, "h": hf, "f": ef})
    other = contacts.protect_phone("+919812377199")
    for sql, params in (("UPDATE phone_text_holds SET held_count = 1", {}),
                        ("UPDATE phone_text_holds SET summary_sent_at = NULL", {}),
                        ("UPDATE phone_text_holds SET summary_sent_at = now() + interval '1 day'", {}),
                        ("UPDATE phone_text_holds SET phone_digest = :d, phone_encrypted = :e",
                         {"d": other.digest, "e": other.encrypted}),
                        ("UPDATE phone_text_holds SET phone_encrypted = :e", {"e": other.encrypted}),
                        ("UPDATE phone_text_holds SET held_on = held_on - 1", {}),
                        ("UPDATE phone_text_holds SET sender_member_id = NULL", {}),
                        ("UPDATE phone_text_holds SET phone_mask = 'x'", {}),
                        ("DELETE FROM phone_text_holds", {})):
        with pytest.raises(DBAPIError):
            async with db_session.begin_nested():
                await db_session.execute(text(sql), params)
    # Legal: the count grows; a rotation rewrites the protected phone WITH new fingerprints; the unreadable stamp once.
    async with db_session.begin_nested():
        await db_session.execute(text("UPDATE phone_text_holds SET held_count = held_count + 1"))
        await owner_conn.execute(text("INSERT INTO key_fingerprints (fingerprint, key_kind, is_current) VALUES "
                                      "('kf_rotated00000', 'ENCRYPTION', true)"))   # round 2, sec M-1 / S-2: current
        await db_session.execute(text("UPDATE phone_text_holds SET phone_encrypted = :e, enc_key_fp = 'kf_rotated00000'"),
                                 {"e": p.encrypted})
    # Round 2 (data M-6): only the sweep's own failure path stamps a row unreadable — a row whose summary has not gone
    # out, with the transaction-local mark naming it.
    fresh = (await owner_conn.execute(text(
        "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
        "enc_key_fp, held_on) VALUES (:s, :d, :e, :m, :h, :f, current_date - 2) RETURNING id"),
        {"s": f.app.member_id, "d": p.digest, "e": p.encrypted, "m": p.mask, "h": hf, "f": ef})).scalar_one()
    async with db_session.begin_nested():
        await db_session.execute(text("SELECT set_config('app.unreadable_hold', :i, true)"), {"i": str(fresh)})
        await db_session.execute(text("UPDATE phone_text_holds SET unreadable_at = now() WHERE id = :i"), {"i": fresh})
    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(text("UPDATE phone_text_holds SET unreadable_at = NULL WHERE id = :i"),
                                     {"i": fresh})


# =========================================================================== G-8: an index for the ceiling count


async def test_the_order_ceiling_count_uses_an_index(owner_conn):
    """Data I-3: the count on every family order creation must not scan ``orders``."""
    import uuid

    from app.messaging.ceiling import order_ceiling_query
    from app.security import contacts
    query = order_ceiling_query(uuid.uuid4(), contacts.phone_digests(VICTIM))
    compiled = query.compile(compile_kwargs={"literal_binds": True})
    await owner_conn.execute(text("SET enable_seqscan = off"))
    try:
        plan = "\n".join(r[0] for r in (await owner_conn.execute(text(f"EXPLAIN {compiled}"))).all())
    finally:
        await owner_conn.execute(text("SET enable_seqscan = on"))
    assert "ix_orders_sender_phone_created" in plan, plan


# =========================================================================== G-9: one bad row never stops the sweep


async def test_one_unreadable_hold_row_never_stops_the_summary_sweep(client, make_member_key, owner_conn, monkeypatch,
                                                                     caplog):
    """Data I-4 (DONT-DO #41 repeat): the bad row is skipped (id + error class logged, stamped for the operator); the
    good phone still gets its summary."""
    from app.cli import _phone_text_status
    from app.security import contacts
    f = await family_world(client, make_member_key, owner_conn)
    o = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=FAMILY_PHONE)))["id"]
    _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0)
    await age(owner_conn, o, 25)
    await sweep()
    await move_holds_back(owner_conn)
    hf, ef = contacts.current_fingerprints()
    bad = (await owner_conn.execute(text(
        "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
        "enc_key_fp, held_on) VALUES (:s, 'deadbeef', 'not-a-fernet-token', '+91******99', :hf, :ef, current_date - 3) "
        "RETURNING id"), {"s": f.app.member_id, "hf": hf, "ef": ef})).scalar_one()
    _set(monkeypatch, PHONE_SUMMARY_HOUR_IST=0)
    result = await sweep()
    assert result["summaries"] == 1
    assert [t for t, _b in await messages_to(FAMILY_PHONE)].count("PHONE_DAILY_SUMMARY") == 1
    assert (await owner_conn.execute(text("SELECT unreadable_at IS NOT NULL FROM phone_text_holds WHERE id = :i"),
                                     {"i": bad})).scalar_one()
    assert str(bad) in caplog.text and "DecryptionError" in caplog.text and "not-a-fernet" not in caplog.text
    rows = await _phone_text_status()
    assert any(r[-1] == "unreadable" for r in rows), rows
    assert (await sweep())["summaries"] == 0             # skipped from now on, never retried into a crash


# =========================================================================== G-11: India's date at any hour


@pytest.mark.parametrize(("moment", "adult"), [("2026-11-26T18:29:59+00:00", False),   # 23:59:59 on 26 Nov in India
                                               ("2026-11-26T18:30:01+00:00", True),    # 00:00:01 on 27 Nov in India
                                               ("2026-11-27T05:00:00+00:00", True),
                                               ("2026-11-26T05:00:00+00:00", False)])
async def test_the_eighteenth_birthday_follows_indias_date_on_both_sides_of_1830_utc(
        client, make_member_key, owner_conn, monkeypatch, moment, adult):
    """Spec I-7 / data M-4 (G-11): a frozen database moment, so the UTC-date mistake is caught at ANY hour."""
    import sqlalchemy as sa

    from app.orders import family
    frozen = datetime.fromisoformat(moment)
    monkeypatch.setattr(family, "_clock", lambda: sa.literal(frozen, sa.DateTime(timezone=True)))
    f = await family_world(client, make_member_key, owner_conn)
    payload = family_body("ASK_PATIENT", birth_date="2008-11-27", age=None, phone=VICTIM)
    r = await place_family(client, f.app, payload, expect=201 if adult else 422)
    if not adult:
        assert r["detail"]["code"] == "MINOR_NEEDS_GUARDIAN"


async def test_india_date_at_a_fixed_moment(db_session):
    import sqlalchemy as sa

    from app.orders.family import india_date_at
    at = lambda s: sa.literal(datetime.fromisoformat(s), sa.DateTime(timezone=True))  # noqa: E731
    assert str(await india_date_at(db_session, at("2026-11-26T19:00:00+00:00"))) == "2026-11-27"
    assert str(await india_date_at(db_session, at("2026-11-26T18:00:00+00:00"))) == "2026-11-26"


# =========================================================================== G-12: the minors


async def test_lab_facing_errors_name_the_app_on_family_orders(client, make_member_key, owner_conn, monkeypatch):
    """Spec M-2: ORDER_CLOSED and TOO_MANY_CHANGES say "the app", never "the clinic", on a family order."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM)))["id"]
    await _lab(client, f.near, order_id, "accept", "sample-collected")
    first = await add_report(client, H(f.near), order_id, ["CBC"])
    _set(monkeypatch, REPORT_CHANGES_PER_ORDER_PER_DAY=0)
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{first['id']}/withdraw",
                          json={"reason": "WRONG_FILE"}, headers=H(f.near))
    assert r.status_code == 429 and "clinic" not in r.json()["detail"]["message"] and "app" in r.json()["detail"][
        "message"], r.text
    other = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM, ref="np")))["id"]
    await _lab(client, f.near, other, "accept", "sample-collected")
    for code in ("CBC", "HBA1C", "LIPID"):
        r = await client.post(f"/api/v1/lab/orders/{other}/tests/{code}/not-performed",
                              json={"reason": "SAMPLE_UNSUITABLE"}, headers=H(f.near))
        assert r.status_code == 200, r.text
    assert (await owner_conn.execute(text("SELECT status::text FROM orders WHERE id = :o"), {"o": other})
            ).scalar_one() == "CLOSED_NOT_PERFORMED"
    from tests.results_helpers import upload
    r = await upload(client, H(f.near), other, expect=409)            # the upload is refused before the body is read
    assert r["detail"]["code"] == "ORDER_CLOSED"
    assert "clinic" not in r["detail"]["message"] and "app" in r["detail"]["message"], r


async def test_the_family_apps_cancel_and_resend_need_x_actor_id(client, make_member_key, owner_conn):
    """Spec M-3: §4.3 "who" for the family app's cancel and resend."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM)))["id"]
    for url, payload in ((f"/api/v1/orders/{order_id}/resend-link", {}), (f"/api/v1/orders/{order_id}/cancel", {})):
        r = await client.post(url, json=payload, headers=fam_headers(f.app, None))
        assert r.status_code == 422 and r.json()["detail"]["code"] == "ACTOR_REQUIRED", (url, r.text)


@pytest.mark.parametrize("relationship", ["PARENT", "SPOUSE", "GRANDPARENT"])
async def test_a_minor_cannot_be_the_account_holders_parent_spouse_or_grandparent(client, make_member_key, owner_conn,
                                                                                 relationship):
    """Spec M-4."""
    f = await family_world(client, make_member_key, owner_conn)
    r = await place_family(client, f.app, family_body("ASK_PATIENT", relationship=relationship,
                                                      basis="PARENT_OR_GUARDIAN_OF_MINOR", age=9, phone=VICTIM),
                           expect=422)
    assert r["detail"]["code"] == "RELATIONSHIP_NOT_POSSIBLE"


async def test_a_minor_ordering_as_self_is_422_never_500(client, make_member_key, owner_conn):
    """Data M-4 (mutation M27): the API refuses it (the database CHECK is only the backstop)."""
    f = await family_world(client, make_member_key, owner_conn)
    r = await place_family(client, f.app, family_body("ASK_PATIENT", relationship="SELF",
                                                      basis="PARENT_OR_GUARDIAN_OF_MINOR", age=15, phone=VICTIM),
                           expect=422)
    assert r["detail"]["code"] == "MINOR_NEEDS_GUARDIAN"


async def test_the_minor_flag_and_self_only_rule_are_rechecked_at_send(client, make_member_key, owner_conn):
    """Data M-4 (mutation M22 survived): a rule tightened after the order was placed applies when it is sent."""
    f = await family_world(client, make_member_key, owner_conn)
    kid = (await place_family(client, f.app, family_body("ASK_PATIENT", relationship="CHILD",
                                                         basis="PARENT_OR_GUARDIAN_OF_MINOR", age=9, phone=VICTIM,
                                                         ref="kid")))["id"]
    rel = (await _adult_relative(client, f, phone="+919812377110"))["id"]
    await owner_conn.execute(text("UPDATE catalogue_tests SET family_rule = 'ADULTS_ONLY' WHERE code = 'CBC'"))
    r = await client.post(f"/api/v1/orders/{kid}/lab-choice", json={"lab_id": str(f.near.member_id)},
                          headers=fam_headers(f.app))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "TEST_NOT_FOR_MINORS", r.text
    await owner_conn.execute(text("UPDATE catalogue_tests SET family_rule = 'SELF_ONLY' WHERE code = 'CBC'"))
    r = await client.post(f"/api/v1/orders/{rel}/lab-choice", json={"lab_id": str(f.near.member_id)},
                          headers=fam_headers(f.app))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "TEST_ONLY_FOR_SELF", r.text


async def test_lab_texts_do_not_assume_a_dashboard(client, make_member_key, owner_conn):
    """Spec M-6: an API-only lab may have no dashboard sign-in."""
    from app.messaging import templates
    for text_ in (templates.critical_no_doctor_lab("App"), templates.critical_no_doctor_lab_reminder("App")):
        assert "dashboard or" in text_ and "lab software" in text_


@pytest.mark.parametrize("at_days", [31, 365 * 70])
async def test_consent_time_has_a_lower_bound(client, make_member_key, owner_conn, at_days):
    """Security M-1: no more than 30 days before the order, and never before the patient's birth date."""
    f = await family_world(client, make_member_key, owner_conn)
    payload = family_body("ASK_PATIENT", phone=VICTIM)
    payload["family"]["consent"]["recorded_at"] = (datetime.now(timezone.utc) - timedelta(days=at_days)).isoformat()
    r = await place_family(client, f.app, payload, expect=422)
    assert r["detail"]["code"] == "CONSENT_TIME_INVALID"


async def test_consent_time_before_the_patients_birth_is_refused(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    born = (datetime.now(timezone.utc) - timedelta(days=3)).date()
    payload = family_body("ASK_PATIENT", relationship="CHILD", basis="PARENT_OR_GUARDIAN_OF_MINOR",
                          birth_date=born.isoformat(), age=None, phone=VICTIM)
    payload["family"]["consent"]["recorded_at"] = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    r = await place_family(client, f.app, payload, expect=422)
    assert r["detail"]["code"] == "CONSENT_TIME_INVALID"


def test_lab_and_clinic_names_in_texts_get_the_identifier_check():
    """Security M-2 (NB-021, DONT-DO #60): a phone number hidden in a lab's name never reaches a patient's text."""
    from app.messaging import templates
    assert templates.lab_name("Call 98765 43210 Labs") == "the lab"
    assert templates.doctor_name("Ravi 98765 43210") == "Your doctor"
    assert templates.lab_name("City Labs - Koramangala") == "City Labs - Koramangala"


def test_the_settings_repr_never_shows_a_secret():
    """Security M-3 (NB-021, DONT-DO #59)."""
    from app.config import get_settings
    s = get_settings()
    shown = repr(s) + str(s)
    for value in (s.PII_HMAC_KEY, s.PII_ENCRYPTION_KEY, s.AUDIT_REF_KEY, s.STORAGE_SECRET_KEY, s.STORAGE_ACCESS_KEY):
        if value:
            assert value not in shown
    password = re.search(r"://[^:]+:([^@]+)@", s.DATABASE_URL)
    assert password is None or password.group(1) not in shown


@pytest.mark.parametrize("url, password", [
    ("postgresql+asyncpg://network_app:p@ss:w0rd@db.internal:5432/order_network", "p@ss:w0rd"),
    ("postgresql+asyncpg://:only-a-password@db.internal/order_network", "only-a-password"),
    ("https://user:a/b@c?d@minio.internal:9000", "a/b@c?d"),
])
def test_a_url_password_is_masked_whatever_characters_it_holds(url, password):
    """Push security review (redaction differential): a password containing '@', ':' or '/', or a URL with an empty
    user name, is still masked whole — nothing after the user name and before the host is ever shown."""
    from app.config import get_settings
    shown = repr(get_settings().model_copy(update={"DATABASE_URL": url}))
    assert password not in shown
    for piece in password.replace("@", " ").replace(":", " ").replace("/", " ").replace("?", " ").split():
        if len(piece) >= 3:
            assert piece not in shown, piece
    assert "db.internal" in shown or "minio.internal" in shown


async def test_the_family_app_may_rechoose_one_orders_lab_at_most_three_times(client, make_member_key, owner_conn):
    """Security M-5."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM)))["id"]
    url = f"/api/v1/orders/{order_id}/lab-choice"
    for lab in (f.mid, f.near, f.mid):
        r = await client.post(url, json={"lab_id": str(lab.member_id)}, headers=fam_headers(f.app))
        assert r.status_code == 200, r.text
    r = await client.post(url, json={"lab_id": str(f.near.member_id)}, headers=fam_headers(f.app))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "TOO_MANY_LAB_CHANGES", r.text


async def test_a_held_reminder_is_recorded_as_held_not_sent(client, make_member_key, owner_conn, monkeypatch):
    """Data M-1: the event log and the app's webhook never say "reminder sent" for a held text."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM)))["id"]
    _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0)
    await age(owner_conn, order_id, 25)
    assert (await sweep())["reminded"] == 1
    kinds = (await owner_conn.execute(text("SELECT kind::text FROM order_events WHERE order_id = :o ORDER BY seq"),
                                      {"o": order_id})).scalars().all()
    assert kinds == ["STATUS_CHANGED", "REMINDER_HELD"], kinds


def test_every_patient_template_needs_a_sender_in_the_database_check():
    """G-1: the migration's frozen list equals the code's — a new patient template must join the trigger (0048; since
    plan WEB B1a the latest list is 0076's, which adds PATIENT_NEW_LINK)."""
    import importlib.util
    from pathlib import Path

    from app.messaging.ceiling import PATIENT_TEMPLATES
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0076_patient_self_links.py"
    spec = importlib.util.spec_from_file_location("m0047", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert set(module.PATIENT_TEMPLATES) == {t.value for t in PATIENT_TEMPLATES}


async def test_the_0043_downgrade_refuses_plainly_when_family_orders_exist(client, make_member_key, owner_conn):
    """Data M-7 (round 1) / data M-3 (round 2): going below 0043 with a family order says so in plain words — BEFORE the
    first downgrade step runs, so nothing is lost on the way (round 2: 0048..0044 had already been undone, the senders
    of patient texts lost), and no later migration's trigger is silently rebuilt in the middle of the session."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    from app.db import dispose_engines
    from tests.conftest import TEST_MIGRATION_DATABASE_URL
    f = await family_world(client, make_member_key, owner_conn)
    await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM))
    senders = "SELECT count(*) FROM outgoing_messages WHERE sender_member_id IS NOT NULL"
    trigger_fn = "SELECT oid FROM pg_proc WHERE proname = 'outgoing_messages_patient_sender'"
    before = (await count(owner_conn, senders), await count(owner_conn, trigger_fn))
    await dispose_engines()
    env = {**os.environ, "MIGRATION_DATABASE_URL": TEST_MIGRATION_DATABASE_URL}
    run = lambda *a: subprocess.run([sys.executable, "-m", "alembic", *a],  # noqa: E731
                                    cwd=str(Path(__file__).resolve().parents[1]), env=env, capture_output=True,
                                    text=True, timeout=300)
    try:
        down = run("downgrade", "0042_family_catalogue")
        assert down.returncode != 0
        assert "family orders" in down.stderr and "Reset the dev volume" in down.stderr, down.stderr[-1500:]
        current = run("current")
        assert "(head)" in current.stdout, current.stdout     # not one step was undone
    finally:
        up = run("upgrade", "head")
        await dispose_engines()
    assert up.returncode == 0, up.stderr[-1500:]
    assert await count(owner_conn, "SELECT count(*) FROM orders WHERE clinic_member_id IS NULL") == 1
    assert (await count(owner_conn, senders), await count(owner_conn, trigger_fn)) == before


async def _legacy_patient_text(owner_conn) -> object:
    """A patient text written BEFORE migration 0047 (no sender), delivered two days ago — the state of the dev database
    after the upgrade. Whatever guard 0047 installs is set aside for this one owner-role insert only."""
    from app.security import contacts, crypto
    p = contacts.protect_phone(VICTIM)
    hf, ef = contacts.current_fingerprints()
    has_check = (await owner_conn.execute(text(
        "SELECT count(*) FROM pg_constraint WHERE conname = 'ck_outgoing_messages_patient_sender'"))).scalar_one()
    if has_check:
        check = (await owner_conn.execute(text(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_outgoing_messages_patient_sender'"
        ))).scalar_one().replace(" NOT VALID", "")
        await owner_conn.execute(text("ALTER TABLE outgoing_messages DROP CONSTRAINT ck_outgoing_messages_patient_sender"))
    else:
        await owner_conn.execute(text("ALTER TABLE outgoing_messages DISABLE TRIGGER trg_outgoing_messages_patient_sender"))
    try:
        row = (await owner_conn.execute(text(
            "INSERT INTO outgoing_messages (template, channel, destination_digest, destination_encrypted, "
            "destination_mask, body_encrypted, hmac_key_fp, enc_key_fp, status, created_at, delivered_at) VALUES "
            "('ORDER_LINK', 'SMS', :d, :e, :m, :b, :h, :f, 'DELIVERED', now() - interval '2 days', "
            "now() - interval '2 days') RETURNING id"),
            {"d": p.digest, "e": p.encrypted, "m": p.mask, "b": crypto.encrypt("old link onp_x"), "h": hf, "f": ef})
        ).scalar_one()
    finally:
        if has_check:
            await owner_conn.execute(text(f"ALTER TABLE outgoing_messages ADD CONSTRAINT "
                                          f"ck_outgoing_messages_patient_sender {check} NOT VALID"))
        else:
            await owner_conn.execute(text(
                "ALTER TABLE outgoing_messages ENABLE TRIGGER trg_outgoing_messages_patient_sender"))
    return row


async def test_older_patient_texts_without_a_sender_can_still_be_redacted_and_delivered(owner_conn, db_session):
    """Found by the live check after the round-1 fixes: the NOT VALID sender CHECK also applied to UPDATES, so the
    worker's redaction of every pre-0047 patient text failed each sweep (and a queued one could never be delivered).
    Only NEW patient texts must name their sender."""
    from sqlalchemy.exc import DBAPIError

    from app.messaging.service import redact_old_secret_bodies
    old = await _legacy_patient_text(owner_conn)
    assert await redact_old_secret_bodies(db_session, 24) == 1
    await db_session.commit()
    assert (await owner_conn.execute(text("SELECT redacted_at IS NOT NULL FROM outgoing_messages WHERE id = :i"),
                                     {"i": old})).scalar_one()
    from app.security import contacts, crypto
    p = contacts.protect_phone(VICTIM)
    hf, ef = contacts.current_fingerprints()
    with pytest.raises(DBAPIError):                    # a NEW patient text without its sender is still refused
        async with db_session.begin_nested():
            await db_session.execute(text(
                "INSERT INTO outgoing_messages (template, channel, destination_digest, destination_encrypted, "
                "destination_mask, body_encrypted, hmac_key_fp, enc_key_fp) VALUES ('ORDER_LINK', 'SMS', :d, :e, :m, "
                ":b, :h, :f)"), {"d": p.digest, "e": p.encrypted, "m": p.mask, "b": crypto.encrypt("x"), "h": hf,
                                 "f": ef})
