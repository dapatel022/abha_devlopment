"""Plan 05 review round 3 (three reviewers; coordinator rulings J-1..J-10 and the minors in ``fix-r3.md``). Each test
reproduces one finding and was watched failing before the fix (RED log in
``.superpowers/sdd/2026-11-27-plan-05-family-orders/round3-red.log``); a test that passed on the old code is a
missing-test finding, proven by a killed mutation (ledger)."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.family_helpers import fam_headers, family_body, family_world, move_holds_back, place_family
from tests.orders_helpers import H, body, count, key_headers, latest_link, messages_to, place
from tests.results_helpers import add_report
from tests.test_order_timers import age, sweep
from tests.test_patient_links import open_order

VICTIM = "+919812378501"
APP_NAME = "Family App - TEST ONLY"
RELATIVE = f"the family member who ordered this for you through {APP_NAME}"


def _set(monkeypatch, **values):
    from app.config import get_settings
    for name, value in values.items():
        monkeypatch.setattr(get_settings(), name, value)


async def _lab(client, lab, order_id, *steps):
    for step in steps:
        r = await client.post(f"/api/v1/lab/orders/{order_id}/{step}", headers=H(lab))
        assert r.status_code == 200, (step, r.text)


async def _decline(client, lab, order_id):
    r = await client.post(f"/api/v1/lab/orders/{order_id}/decline", json={"reason": "NO_CAPACITY"}, headers=H(lab))
    assert r.status_code == 200, r.text


async def _status(owner_conn, order_id) -> str:
    return (await owner_conn.execute(text("SELECT status::text FROM orders WHERE id = :o"), {"o": order_id})
            ).scalar_one()


async def _events(owner_conn, order_id) -> list[tuple]:
    return [tuple(r) for r in (await owner_conn.execute(text(
        "SELECT kind::text, reason::text FROM order_events WHERE order_id = :o ORDER BY seq"), {"o": order_id})).all()]


async def _app_texts(owner_conn, app_id, phone=VICTIM) -> int:
    """Texts the APP's own actions caused to ``phone`` (the budget's own count)."""
    from app.security import contacts
    return await count(owner_conn, "SELECT count(*) FROM outgoing_messages WHERE sender_member_id = :a AND "
                       "app_action AND destination_digest = ANY(:d)", a=app_id, d=contacts.phone_digests(phone))


def _relative(mode="ASK_PATIENT", lab=None, ref="parent-1", phone=VICTIM, **kw):
    return family_body(mode, lab, relationship="PARENT", basis="ADULT_PATIENT_AGREED", ref=ref, phone=phone, **kw)


# =========================================================================== J-1: the app's cancel is never refused


async def test_the_apps_cancel_at_its_text_budget_cancels_and_records_the_suppressed_text(client, make_member_key,
                                                                                        owner_conn, monkeypatch):
    """J-1 (security I-1): at the budget the cancel is 200, the order CANCELLED, NO text goes out, the suppression is an
    order event (ids only); the holder's link says the order was cancelled (410 ORDER_CANCELLED); no reminder follows."""
    _set(monkeypatch, APP_TEXTS_PER_PHONE_PER_DAY=2)
    f = await family_world(client, make_member_key, owner_conn)
    a = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p1")))["id"]
    token = await latest_link(VICTIM)                                  # the holder's link to order A
    await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p2"))   # 2 texts: budget used
    before = await messages_to(VICTIM)
    r = await client.post(f"/api/v1/orders/{a}/cancel", json={}, headers=fam_headers(f.app))
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED", r.text
    assert await messages_to(VICTIM) == before                        # no "cancelled" text
    assert (await _events(owner_conn, a))[-1] == ("TEXT_SUPPRESSED", "APP_TEXT_BUDGET")
    r = await client.post("/api/v1/patient-links/peek", json={"token": token})   # the holder opens the link again
    assert r.status_code == 410 and r.json()["detail"]["code"] == "ORDER_CANCELLED", r.text
    await age(owner_conn, a, 25)
    await sweep()
    assert "ORDER_REMINDER" not in [t for t, _b in await messages_to(VICTIM)]


async def test_an_app_chosen_order_with_no_link_is_cancelled_at_the_budget_and_the_lab_cannot_accept_it(
        client, make_member_key, owner_conn, monkeypatch):
    """J-1 (security I-1 scenario 2): the account holder's own order, chosen in the app — no link ever existed."""
    _set(monkeypatch, APP_TEXTS_PER_PHONE_PER_DAY=1)
    f = await family_world(client, make_member_key, owner_conn)
    await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p1"))   # the 1 text
    o = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM, ref="me-2")))["id"]
    assert await count(owner_conn, "SELECT count(*) FROM patient_links WHERE order_id = :o", o=o) == 0
    before = len(await messages_to(VICTIM))
    r = await client.post(f"/api/v1/orders/{o}/cancel", json={}, headers=fam_headers(f.app))
    assert r.status_code == 200, r.text
    assert len(await messages_to(VICTIM)) == before
    assert ("TEXT_SUPPRESSED", "APP_TEXT_BUDGET") in await _events(owner_conn, o)
    r = await client.post(f"/api/v1/lab/orders/{o}/accept", headers=H(f.near))
    assert r.status_code == 404, r.text          # a lab that never accepted forgets a cancelled order (round 2, R2-1)
    assert await _status(owner_conn, o) == "CANCELLED"


async def test_below_the_budget_the_cancelled_text_is_sent_and_counted(client, make_member_key, owner_conn,
                                                                       monkeypatch):
    """J-1: below the budget the "cancelled" text goes and counts as today's."""
    _set(monkeypatch, APP_TEXTS_PER_PHONE_PER_DAY=3)
    f = await family_world(client, make_member_key, owner_conn)
    a = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p1")))["id"]
    r = await client.post(f"/api/v1/orders/{a}/cancel", json={}, headers=fam_headers(f.app))
    assert r.status_code == 200, r.text
    assert [t for t, _b in await messages_to(VICTIM)] == ["ORDER_LINK", "ORDER_CANCELLED"]
    await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p2"))           # the 3rd
    r = await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p3"), expect=429)
    assert r["detail"]["code"] == "TOO_MANY_TEXTS_FOR_PHONE"


async def test_a_family_app_causes_at_most_20_texts_to_one_phone_whatever_it_does(client, make_member_key, owner_conn):
    """J-1 (the 20 stays absolute, measured): orders, lab choices and moves on adult relatives' orders (each texts the
    holder) and cancels by one app → exactly 20 texts; the action at the budget is refused; every cancel is 200 (the
    ones at the budget cancel without a text). (Resends are measured by the round-2 spray test.)"""
    f = await family_world(client, make_member_key, owner_conn)
    ids, refused = [], []
    for n in range(8):
        r = await client.post("/api/v1/orders", json=_relative(ref=f"parent-{n}"),
                              headers={**fam_headers(f.app), "Idempotency-Key": f"j1-spray-{n:03d}"})
        if r.status_code != 201:
            refused.append(("order", r.status_code, r.json()["detail"]["code"]))
            continue
        ids.append(oid := r.json()["id"])
        for what, lab in (("choice", f.near), ("move", f.mid)):
            rc = await client.post(f"/api/v1/orders/{oid}/lab-choice", json={"lab_id": str(lab.member_id)},
                                   headers=fam_headers(f.app))
            if rc.status_code != 200:
                refused.append((what, rc.status_code, rc.json()["detail"]["code"]))
    for oid in ids:
        rc = await client.post(f"/api/v1/orders/{oid}/cancel", json={}, headers=fam_headers(f.app))
        assert rc.status_code == 200, rc.text
    sent = [t for t, _b in await messages_to(VICTIM)]
    assert len(sent) == 20, (len(sent), sent, refused)
    assert refused == [("move", 429, "TOO_MANY_TEXTS_FOR_PHONE"), ("order", 429, "TOO_MANY_TEXTS_FOR_PHONE")], refused
    assert await _app_texts(owner_conn, f.app.member_id) == 20


# =========================================================================== J-2: what never counts against the app


async def test_codes_the_phone_holder_asks_for_never_count_against_the_app(client, make_member_key, owner_conn,
                                                                           monkeypatch):
    """J-2 (security M-6, spec M-1, data M-1): two codes the holder asked for on their own page leave the app's resend at
    202; the app's own next action is refused only by its OWN texts."""
    _set(monkeypatch, APP_TEXTS_PER_PHONE_PER_DAY=2)
    f = await family_world(client, make_member_key, owner_conn)
    a = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p1")))["id"]   # app: 1
    holder = await open_order(client, VICTIM)
    for _ in range(2):
        r = await client.post("/api/v1/patient/order/decide-later", headers=holder)
        assert r.status_code == 200, r.text
    assert [t for t, _b in await messages_to(VICTIM)].count("ORDER_CODE") == 2
    r = await client.post(f"/api/v1/orders/{a}/resend-link", json={}, headers=fam_headers(f.app))
    assert r.status_code == 202, r.text                                                         # app: 2
    r = await client.post(f"/api/v1/orders/{a}/resend-link", json={}, headers=fam_headers(f.app))
    assert r.status_code == 429 and r.json()["detail"]["code"] == "TOO_MANY_TEXTS_FOR_PHONE", r.text


async def test_an_apps_results_link_resend_is_never_counted_or_refused(client, make_member_key, owner_conn,
                                                                      monkeypatch):
    """J-2 (mutation B8): at the budget the app's RESULT resend is 202, and it does not count."""
    _set(monkeypatch, APP_TEXTS_PER_PHONE_PER_DAY=1)
    f = await family_world(client, make_member_key, owner_conn)
    o = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM, ref="me-1")))["id"]
    await _lab(client, f.near, o, "accept", "sample-collected")
    await add_report(client, H(f.near), o, ["CBC", "HBA1C", "LIPID"])
    await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p2"))     # the app's 1 text
    r = await client.post(f"/api/v1/orders/{o}/resend-link", json={"purpose": "RESULT"}, headers=fam_headers(f.app))
    assert r.status_code == 202, r.text
    r = await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p3"), expect=429)
    assert r["detail"]["code"] == "TOO_MANY_TEXTS_FOR_PHONE"
    assert await _app_texts(owner_conn, f.app.member_id) == 1


async def test_after_lab_and_result_texts_the_app_can_still_act(client, make_member_key, owner_conn, monkeypatch):
    """Data I-3 (mutation B3): a decline's "choose again" and the results text never use up the app's budget."""
    _set(monkeypatch, APP_TEXTS_PER_PHONE_PER_DAY=2)
    f = await family_world(client, make_member_key, owner_conn)
    a = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p1")))["id"]   # app: 1
    holder = await open_order(client, VICTIM)
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(f.near.member_id)}, headers=holder)
    assert r.status_code == 200, r.text
    await _decline(client, f.near, a)
    holder = await open_order(client, VICTIM)
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(f.mid.member_id)}, headers=holder)
    assert r.status_code == 200, r.text
    await _lab(client, f.mid, a, "accept", "sample-collected")
    await add_report(client, H(f.mid), a, ["CBC", "HBA1C", "LIPID"])
    assert {"ORDER_CHOOSE_AGAIN", "RESULT_READY"} <= {t for t, _b in await messages_to(VICTIM)}
    await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p2"))           # app: 2
    r = await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p3"), expect=429)
    assert r["detail"]["code"] == "TOO_MANY_TEXTS_FOR_PHONE"


async def test_the_resend_refusal_never_claims_a_link_that_does_not_exist(client, make_member_key, owner_conn,
                                                                         monkeypatch):
    """J-2 / spec M-1: an app-chosen order never had a link — the 429 does not say "the person can still use the
    order's link"; an order with a live link says that link still works."""
    _set(monkeypatch, APP_TEXTS_PER_PHONE_PER_DAY=1)
    f = await family_world(client, make_member_key, owner_conn)
    o = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM, ref="me-1")))["id"]
    a = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p2")))["id"]   # budget used
    r = await client.post(f"/api/v1/orders/{o}/resend-link", json={}, headers=fam_headers(f.app))
    assert r.status_code == 429, r.text
    message = r.json()["detail"]["message"]
    assert "still use" not in message and "still works" not in message, message
    r = await client.post(f"/api/v1/orders/{a}/resend-link", json={}, headers=fam_headers(f.app))
    assert r.status_code == 429 and "still works" in r.json()["detail"]["message"], r.text


# =========================================================================== J-3: every summary instruction works


async def _summary(owner_conn, monkeypatch, phone=VICTIM) -> str:
    from app.db import SessionLocal
    from app.messaging import ceiling
    assert await count(owner_conn, "SELECT count(*) FROM phone_text_holds") >= 1
    await move_holds_back(owner_conn)
    _set(monkeypatch, PHONE_SUMMARY_HOUR_IST=0)
    async with SessionLocal() as s, s.begin():
        assert await ceiling.send_morning_summaries(s) == 1
    [summary] = [b for t, b in await messages_to(phone) if t == "PHONE_DAILY_SUMMARY"]
    return summary


async def _lab_text_name(owner_conn, lab) -> str:
    from app.messaging import templates
    legal = (await owner_conn.execute(text("SELECT legal_name FROM members WHERE id = :m"), {"m": lab.member_id})
             ).scalar_one()
    return templates.lab_name(legal)


async def _held_reminder(owner_conn, monkeypatch, order_id) -> None:
    await owner_conn.execute(text("UPDATE patient_links SET expires_at = now() - interval '1 minute' "
                                  "WHERE order_id = :o"), {"o": order_id})
    _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0)
    await age(owner_conn, order_id, 25)
    await sweep()


async def test_the_summary_for_a_clinic_order_waiting_for_a_lab_says_what_works(client, make_member_key, owner_conn,
                                                                               monkeypatch):
    """J-3: "ask your clinic for a new link" — and the clinic's resend in that state is 202."""
    f = await family_world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(f.clinic), body(f.doctor_id, phone=VICTIM))
    await _held_reminder(owner_conn, monkeypatch, o["id"])
    summary = await _summary(owner_conn, monkeypatch)
    assert f"Lab order {o['short_ref']}" in summary and "ask your clinic for a new link" in summary, summary
    r = await client.post(f"/api/v1/orders/{o['id']}/resend-link", json={}, headers=key_headers(f.clinic))
    assert r.status_code == 202, r.text


async def test_the_summary_for_the_account_holders_order_waiting_for_a_lab_says_what_works(client, make_member_key,
                                                                                          owner_conn, monkeypatch):
    """J-3: the account holder may be told to open the app; the app's resend in that state is 202."""
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM))
    await _held_reminder(owner_conn, monkeypatch, o["id"])
    summary = await _summary(owner_conn, monkeypatch)
    assert f"Lab order {o['short_ref']}" in summary and f"open {APP_NAME} to get a new link" in summary, summary
    r = await client.post(f"/api/v1/orders/{o['id']}/resend-link", json={}, headers=fam_headers(f.app))
    assert r.status_code == 202, r.text


async def test_the_summary_for_an_adult_relatives_order_never_assumes_the_app(client, make_member_key, owner_conn,
                                                                            monkeypatch):
    """J-3 / J-4: the relative ordered nothing — "ask the family member who ordered this for you through <app>"; the
    app's resend in that state is 202."""
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, _relative())
    await _held_reminder(owner_conn, monkeypatch, o["id"])
    summary = await _summary(owner_conn, monkeypatch)
    assert f"ask {RELATIVE} for a new link" in summary, summary
    assert "the app you ordered through" not in summary and "open " not in summary, summary
    r = await client.post(f"/api/v1/orders/{o['id']}/resend-link", json={}, headers=fam_headers(f.app))
    assert r.status_code == 202, r.text


async def test_the_summary_for_an_order_at_its_lab_names_the_lab_and_promises_no_link(client, make_member_key,
                                                                                     owner_conn, monkeypatch):
    """J-3 (spec I-1, the old ``never_had_a_link`` case): ACCEPTED, the stall text held — "visit <lab>" (DONT-DO #70: what
    the stall text said), never a new link (the resend is refused in that state)."""
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM))
    await _lab(client, f.near, o["id"], "accept")
    _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0)
    await age(owner_conn, o["id"], 100)
    await sweep()
    summary = await _summary(owner_conn, monkeypatch)
    lab = await _lab_text_name(owner_conn, f.near)
    assert f"Lab order {o['short_ref']} is at {lab}" in summary and f"please visit {lab}" in summary, summary
    assert "new link" not in summary, summary
    r = await client.post(f"/api/v1/orders/{o['id']}/resend-link", json={}, headers=fam_headers(f.app))
    assert r.status_code == 409, r.text                     # why the summary must not promise one


async def test_the_summary_for_an_order_in_testing_names_the_lab(client, make_member_key, owner_conn, monkeypatch):
    """J-3: sample taken, the "taking longer" text held — "contact <lab>", never a new link."""
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM))
    await _lab(client, f.near, o["id"], "accept", "sample-collected")
    _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0)
    await owner_conn.execute(text("UPDATE orders SET status_changed_at = now() - interval '200 hours', "
                                  "result_progress_at = now() - interval '200 hours' WHERE id = :o"), {"o": o["id"]})
    await sweep()
    summary = await _summary(owner_conn, monkeypatch)
    lab = await _lab_text_name(owner_conn, f.near)
    assert f"Lab order {o['short_ref']}" in summary and f"contact {lab}" in summary, summary
    assert "new link" not in summary, summary


async def _held_partial(client, f, owner_conn, monkeypatch) -> dict:
    o = await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM))
    await _lab(client, f.near, o["id"], "accept", "sample-collected")
    await add_report(client, H(f.near), o["id"], ["CBC"])                 # the first results link (never held)
    _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0, RESULT_TEXTS_PER_ORDER_PER_DAY=10)
    await add_report(client, H(f.near), o["id"], ["HBA1C"])               # a later partial: routine, held
    assert await count(owner_conn, "SELECT count(*) FROM phone_text_holds") == 1
    return o


async def test_the_summary_for_results_with_a_live_link_points_at_that_link(client, make_member_key, owner_conn,
                                                                           monkeypatch):
    """J-3: results ready, the link G-2 guaranteed still works — "use the results link we sent you", and it opens."""
    f = await family_world(client, make_member_key, owner_conn)
    o = await _held_partial(client, f, owner_conn, monkeypatch)
    summary = await _summary(owner_conn, monkeypatch)
    assert f"Lab order {o['short_ref']}" in summary and "use the results link we sent you" in summary, summary
    assert "the rest will follow" in summary, summary                         # DONT-DO #70: a partial report
    r = await client.post("/api/v1/patient-links/peek", json={"token": await latest_link(VICTIM)})
    assert r.status_code == 200, r.text


async def test_the_summary_for_results_whose_link_expired_asks_for_a_new_one_that_is_sent(client, make_member_key,
                                                                                         owner_conn, monkeypatch):
    """J-3: the results link expired — "open <app> to get a new results link"; the app's RESULT resend is 202."""
    f = await family_world(client, make_member_key, owner_conn)
    o = await _held_partial(client, f, owner_conn, monkeypatch)
    await owner_conn.execute(text("UPDATE patient_links SET expires_at = now() - interval '1 minute' WHERE order_id = :o"),
                             {"o": o["id"]})
    summary = await _summary(owner_conn, monkeypatch)
    assert f"open {APP_NAME} to get a new results link" in summary, summary
    assert "link we sent" not in summary, summary
    r = await client.post(f"/api/v1/orders/{o['id']}/resend-link", json={"purpose": "RESULT"},
                          headers=fam_headers(f.app))
    assert r.status_code == 202, r.text


# =========================================================================== J-4: texts to an adult relative


def test_texts_to_an_adult_relative_say_who_ordered():
    """J-4 (spec M-2): every "ask about" phrase for an adult relative's order."""
    from app.messaging import templates
    o = templates.Orderer(app=APP_NAME, relative=True)
    assert templates.ask_about(o) == RELATIVE
    for words in (templates.order_expired("2 Dec 2026", o), templates.order_stalled("City Lab", o),
                  templates.result_overdue("City Lab", o), templates.paused_notice(o), templates.order_paused(o),
                  templates.order_paused_not_accepted("City Lab", o), templates.order_paused_lab_cannot("City Lab", o)):
        assert RELATIVE in words and "the app you ordered through" not in words, words
    holder = templates.Orderer(app=APP_NAME)
    assert templates.ask_about(holder) == "the app you ordered through"


async def test_an_adult_relatives_expiry_text_says_who_ordered(client, make_member_key, owner_conn):
    """J-4 through the real path: the relative's order closes unchosen."""
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, _relative())
    await age(owner_conn, o["id"], 24 * 9)
    await sweep()
    [expired] = [b for t, b in await messages_to(VICTIM) if t == "ORDER_EXPIRED"]
    assert RELATIVE in expired and "the app you ordered through" not in expired, expired


# =========================================================================== J-5: no promise of an operator


async def test_relationship_changed_promises_no_operator_correction(client, make_member_key, owner_conn):
    """J-5 (spec M-3): nobody can correct a relationship today — the message says to use a new reference."""
    f = await family_world(client, make_member_key, owner_conn)
    kid = dict(relationship="CHILD", basis="ADULT_PATIENT_AGREED", ref="daughter", age=24, phone=VICTIM)
    await place_family(client, f.app, family_body("ASK_PATIENT", **kid))
    r = await place_family(client, f.app, family_body("ASK_PATIENT", **{**kid, "relationship": "PARENT"}), expect=422)
    assert r["detail"]["code"] == "RELATIONSHIP_CHANGED"
    assert "operator" not in r["detail"]["message"] and "new patient reference" in r["detail"]["message"], r


# =========================================================================== J-6: the critical text's true length


def test_sms_segments_counts_gsm7_and_ucs2():
    from app.messaging.templates import sms_segments
    assert sms_segments("a" * 160) == ("GSM-7", 160, 1)
    assert sms_segments("a" * 161) == ("GSM-7", 161, 2)
    assert sms_segments("a" * 306) == ("GSM-7", 306, 2)
    assert sms_segments("a" * 307) == ("GSM-7", 307, 3)
    assert sms_segments("€" * 80) == ("GSM-7", 160, 1)              # an extension character takes two septets
    assert sms_segments("अ" * 70) == ("UCS-2", 70, 1)
    assert sms_segments("अ" * 71) == ("UCS-2", 71, 2)


@pytest.mark.parametrize("lab", ["Lab", "L" * 60])
def test_the_family_critical_text_fits_three_sms_segments_in_every_state(lab):
    """J-6 (spec I-3): measured, not guessed — the shortest and the longest allowed lab name, every report state, a
    40-character web address; the facts DONT-DO #70 protects are all still there."""
    from app.joining.service import MESSAGE_NAME_MAX
    from app.messaging import templates
    assert len("L" * 60) == MESSAGE_NAME_MAX
    url = "https://" + "x" * 32 + "/o#onp_" + "A" * 43
    for corrected in (False, True):
        for complete, not_done in ((False, False), (True, False), (True, True)):
            body_text = templates.critical_patient(lab, "+918040001234", "1A2B-3C4D", url, corrected=corrected,
                                                   complete=complete, some_not_done=not_done)
            encoding, _chars, segments = templates.sms_segments(body_text)
            assert encoding == "GSM-7" and segments <= 3, (corrected, complete, not_done, len(body_text))
            assert "1A2B-3C4D" in body_text and url in body_text and "8040001234" in body_text
            assert ("corrected" in body_text) == corrected
            assert ("the rest will follow" in body_text) == (not complete)
            assert ("Some tests could not be done" in body_text) == not_done


# =========================================================================== J-7: a downgrade refuses before its first step


def test_a_downgrade_to_base_resolves_to_every_step():
    """J-7 (data I-1): alembic passes None for ``base``; the guard must still see the whole path."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from app.migration_guard import downgrade_path
    from tests.test_plan04b_round2 import BACKEND
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))
    head = script.get_current_head()
    for destination in (None, "base"):
        path = downgrade_path(script, head, destination)
        assert path[0] == head and path[-1].startswith("0001") and "0043_family_orders" in path, destination


async def test_downgrades_to_base_0048_and_minus_one_refuse_before_any_step(client, make_member_key, owner_conn):
    """J-7 (data I-1, M-3): with a family order, a clinic's text (clinic id), a current key fingerprint: every target
    refuses BEFORE its first step — version unchanged, nothing lost."""
    import os
    import subprocess
    import sys

    from app.db import dispose_engines
    from app.security import contacts
    from tests.conftest import TEST_MIGRATION_DATABASE_URL
    from tests.test_plan04b_round2 import BACKEND
    f = await family_world(client, make_member_key, owner_conn)
    await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM))
    await place(client, key_headers(f.clinic), body(f.doctor_id, phone=VICTIM))
    hf, ef = contacts.current_fingerprints()
    await owner_conn.execute(text("INSERT INTO key_fingerprints (fingerprint, key_kind, is_current) VALUES "
                                  "(:h, 'HMAC', true), (:e, 'ENCRYPTION', true)"), {"h": hf, "e": ef})
    probes = ("SELECT count(*) FROM outgoing_messages WHERE sender_member_id IS NOT NULL",
              "SELECT count(*) FROM outgoing_messages WHERE clinic_member_id IS NOT NULL",
              "SELECT count(*) FROM key_fingerprints WHERE is_current",
              "SELECT count(*) FROM pg_trigger WHERE tgname = 'trg_outgoing_messages_legal'",
              "SELECT version_num FROM alembic_version")

    async def state():
        return [(await owner_conn.execute(text(sql))).scalar_one() for sql in probes]
    before = await state()
    await dispose_engines()
    env = {**os.environ, "MIGRATION_DATABASE_URL": TEST_MIGRATION_DATABASE_URL}
    run = lambda *a: subprocess.run([sys.executable, "-m", "alembic", *a], cwd=str(BACKEND), env=env,  # noqa: E731
                                    capture_output=True, text=True, timeout=300)
    try:
        # Plan 07: "-1" was 0051 (whose data the probes create); billing migrations now sit above it, so the relative
        # target counts down to and including 0051 (a "-N" target all the same).
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        from app.migration_guard import downgrade_path
        script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))
        minus = f"-{len(downgrade_path(script, script.get_current_head(), '0050_current_key_fingerprint'))}"
        for target in ("base", "0048", minus):
            down = run("downgrade", target)
            assert down.returncode != 0, target
            assert "Nothing was downgraded" in down.stderr, (target, down.stderr[-1500:])
            assert await state() == before, target
    finally:
        up = run("upgrade", "head")
        await dispose_engines()
    assert up.returncode == 0, up.stderr[-1500:]


# =========================================================================== J-8: a failing summary group is retried


async def _hold(owner_conn, sender_id, phone, *, days=2, clinic_id=None, enc_key=None, stamped=False) -> object:
    """A held-text row as the ceiling writes it (optionally encrypted under ANOTHER key)."""
    from cryptography.fernet import Fernet

    from app.security import contacts, crypto
    p = contacts.protect_phone(phone)
    hf, ef = contacts.current_fingerprints()
    encrypted = p.encrypted
    if enc_key is not None:
        encrypted, ef = Fernet(enc_key.encode()).encrypt(phone.encode()).decode(), crypto.key_fingerprint(enc_key)
    return (await owner_conn.execute(text(
        "INSERT INTO phone_text_holds (sender_member_id, clinic_member_id, phone_digest, phone_encrypted, phone_mask, "
        "hmac_key_fp, enc_key_fp, held_on, unreadable_at) VALUES (:s, :c, :d, :e, :m, :h, :f, "
        "current_date - CAST(:days AS integer), CASE WHEN :st THEN now() END) RETURNING id"),
        {"s": sender_id, "c": clinic_id, "d": p.digest, "e": encrypted, "m": p.mask, "h": hf, "f": ef, "days": days,
         "st": stamped})).scalar_one()


async def _row(owner_conn, hold_id):
    return (await owner_conn.execute(text(
        "SELECT unreadable_at IS NOT NULL AS stamped, summary_sent_at IS NOT NULL AS sent "
        "FROM phone_text_holds WHERE id = :i"), {"i": hold_id})).one()


async def _attempts(owner_conn, hold_id) -> int:
    return (await owner_conn.execute(text("SELECT summary_attempts FROM phone_text_holds WHERE id = :i"),
                                     {"i": hold_id})).scalar_one()


async def test_a_transient_failure_leaves_the_group_for_the_next_sweep(client, make_member_key, owner_conn,
                                                                      monkeypatch):
    """J-8 (data I-2 scenario A): one queueing failure — the group is NOT stamped, its attempt is counted, and the next
    sweep sends the summary."""
    from app.messaging import service
    f = await family_world(client, make_member_key, owner_conn)
    blip = await _hold(owner_conn, f.app.member_id, "+919812378601")
    await _hold(owner_conn, f.app.member_id, "+919812378602")
    real, failures = service.queue_message, []

    async def flaky(db, **kw):
        if kw["destination"].endswith("8601") and not failures:
            failures.append(1)
            raise ConnectionResetError("provider blip")
        return await real(db, **kw)
    monkeypatch.setattr(service, "queue_message", flaky)
    _set(monkeypatch, PHONE_SUMMARY_HOUR_IST=0)
    assert (await sweep())["summaries"] == 1
    row = await _row(owner_conn, blip)
    assert (row.stamped, row.sent) == (False, False), row
    assert await _attempts(owner_conn, blip) == 1
    assert (await sweep())["summaries"] == 1
    assert [t for t, _b in await messages_to("+919812378601")] == ["PHONE_DAILY_SUMMARY"]


async def test_a_group_that_keeps_failing_is_stamped_after_five_attempts(client, make_member_key, owner_conn,
                                                                        monkeypatch):
    """J-8: the give-up point — stamped (and reported) only on the 5th failed attempt."""
    from app.messaging import service
    f = await family_world(client, make_member_key, owner_conn)
    bad = await _hold(owner_conn, f.app.member_id, "+919812378611")
    real = service.queue_message

    async def always(db, **kw):
        if kw["destination"].endswith("8611"):
            raise RuntimeError("provider refuses this number")
        return await real(db, **kw)
    monkeypatch.setattr(service, "queue_message", always)
    _set(monkeypatch, PHONE_SUMMARY_HOUR_IST=0)
    for attempt in range(1, 5):
        await sweep()
        assert not (await _row(owner_conn, bad)).stamped, attempt
        assert await _attempts(owner_conn, bad) == attempt
    await sweep()
    assert (await _row(owner_conn, bad)).stamped
    assert await _attempts(owner_conn, bad) == 5


async def test_a_row_on_a_key_the_process_has_not_loaded_is_never_stamped_and_is_summarised_once_it_is(
        client, make_member_key, owner_conn, monkeypatch):
    """J-8 (data I-2 scenario B): a worker started without the previous key — nothing is stamped, the row is counted
    and reported as "key not available"; after the key is configured, the summary goes out."""
    from cryptography.fernet import Fernet
    f = await family_world(client, make_member_key, owner_conn)
    other_key = Fernet.generate_key().decode()
    row_id = await _hold(owner_conn, f.app.member_id, "+919812378621", enc_key=other_key)
    _set(monkeypatch, PHONE_SUMMARY_HOUR_IST=0)
    await sweep()
    row = await _row(owner_conn, row_id)
    assert (row.stamped, row.sent) == (False, False), row
    from app.cli import _key_not_loaded_hold_count
    assert await _key_not_loaded_hold_count() == 1
    _set(monkeypatch, PII_ENCRYPTION_KEY_PREVIOUS=other_key)
    assert (await sweep())["summaries"] == 1
    assert (await _row(owner_conn, row_id)).sent


async def test_a_second_sweep_skips_at_once_while_one_runs(client, make_member_key, owner_conn, monkeypatch):
    """J-8: one sweep at a time — a sweep started while another holds the sweep lock does nothing (no read, no stamp);
    the row waits for the next sweep."""
    from app.db import SessionLocal
    from app.messaging import ceiling
    f = await family_world(client, make_member_key, owner_conn)
    await _hold(owner_conn, f.app.member_id, "+919812378631")
    _set(monkeypatch, PHONE_SUMMARY_HOUR_IST=0)
    async with SessionLocal() as first, first.begin():
        assert await ceiling.send_morning_summaries(first) == 1
        late = await _hold(owner_conn, f.app.member_id, "+919812378632")      # committed while the first runs
        async with SessionLocal() as second, second.begin():
            assert await ceiling.send_morning_summaries(second) == 0
        row = await _row(owner_conn, late)
        assert (row.stamped, row.sent) == (False, False), row
    assert (await sweep())["summaries"] == 1


async def test_two_sweeps_at_once_over_crossing_groups_never_deadlock_or_stamp(client, make_member_key, owner_conn,
                                                                              monkeypatch):
    """J-8 (data I-2 scenario C): groups whose rows cross batches, two sweeps at once — every group summarised once,
    nothing stamped."""
    from app.db import SessionLocal
    from app.messaging import ceiling
    f = await family_world(client, make_member_key, owner_conn)
    phones = [f"+9198123787{n:02d}" for n in range(12)]
    for days, phone in enumerate(phones + phones[::-1]):
        await _hold(owner_conn, f.app.member_id, phone, days=30 - days)
    monkeypatch.setattr(ceiling, "SUMMARY_BATCH", 6)
    _set(monkeypatch, PHONE_SUMMARY_HOUR_IST=0)

    async def run():
        async with SessionLocal() as s, s.begin():
            return await ceiling.send_morning_summaries(s)
    for _ in range(6):
        await asyncio.gather(run(), run())
    assert await count(owner_conn, "SELECT count(*) FROM phone_text_holds WHERE unreadable_at IS NOT NULL") == 0
    assert await count(owner_conn, "SELECT count(*) FROM phone_text_holds WHERE summary_sent_at IS NULL") == 0
    assert await count(owner_conn, "SELECT count(*) FROM outgoing_messages WHERE template = 'PHONE_DAILY_SUMMARY'") \
        == len(phones)


async def test_the_owner_can_clear_an_unreadable_stamp_and_the_next_sweep_retries(client, make_member_key, owner_conn,
                                                                                 monkeypatch):
    """J-8: the way back (DONT-DO #41) — an owner-credential CLI command, audited, clears chosen rows."""
    from app.cli import _clear_unreadable_holds
    f = await family_world(client, make_member_key, owner_conn)
    row_id = await _hold(owner_conn, f.app.member_id, "+919812378641")
    await owner_conn.execute(text("ALTER TABLE phone_text_holds DISABLE TRIGGER trg_phone_text_holds_legal"))
    try:   # stamped by an earlier failure (e.g. before a misconfigured key was fixed)
        await owner_conn.execute(text("UPDATE phone_text_holds SET unreadable_at = now(), summary_attempts = 5 "
                                      "WHERE id = :i"), {"i": row_id})
    finally:
        await owner_conn.execute(text("ALTER TABLE phone_text_holds ENABLE TRIGGER trg_phone_text_holds_legal"))
    assert await _clear_unreadable_holds(ids=[str(row_id)], fingerprint=None, actor="ops:asha") == 1
    assert not (await _row(owner_conn, row_id)).stamped
    assert await _attempts(owner_conn, row_id) == 0
    assert await count(owner_conn, "SELECT count(*) FROM audit_events WHERE action = 'held_texts.unreadable_cleared' "
                       "AND actor_user_id = 'ops:asha'") == 1
    _set(monkeypatch, PHONE_SUMMARY_HOUR_IST=0)
    assert (await sweep())["summaries"] == 1


async def test_the_service_role_cannot_clear_a_stamp_or_lower_the_attempts(client, make_member_key, owner_conn,
                                                                          db_session):
    """J-8: only the owner clears a stamp; the attempt count only grows for the service role."""
    f = await family_world(client, make_member_key, owner_conn)
    row_id = await _hold(owner_conn, f.app.member_id, "+919812378651")
    stamped = await _hold(owner_conn, f.app.member_id, "+919812378652", stamped=True)
    await owner_conn.execute(text("UPDATE phone_text_holds SET summary_attempts = 2 WHERE id = :i"), {"i": row_id})
    async with db_session.begin_nested():                                     # control: growing is allowed
        await db_session.execute(text("UPDATE phone_text_holds SET summary_attempts = 3 WHERE id = :i"), {"i": row_id})
    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(text("UPDATE phone_text_holds SET summary_attempts = 0 WHERE id = :i"),
                                     {"i": row_id})
    row_id = stamped
    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(text("UPDATE phone_text_holds SET unreadable_at = NULL WHERE id = :i"),
                                     {"i": row_id})


# =========================================================================== J-9: the surviving mutations


async def test_parallel_app_actions_never_slip_past_the_text_budget(client, make_member_key, owner_conn, monkeypatch):
    """Data I-3 (mutation B2, probe R2): budget 3, one text used, 4 creates and 4 resends at once → exactly 3 texts."""
    _set(monkeypatch, APP_TEXTS_PER_PHONE_PER_DAY=3)
    f = await family_world(client, make_member_key, owner_conn)
    first = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p0", account="a0")))["id"]
    calls = []
    for i in range(4):
        calls.append(client.post("/api/v1/orders", json=family_body("ASK_PATIENT", phone=VICTIM, ref=f"p{i + 1}",
                                                                    account=f"a{i + 1}"),
                                 headers={**fam_headers(f.app), "Idempotency-Key": f"j9-b2-{i:04d}"}))
        calls.append(client.post(f"/api/v1/orders/{first}/resend-link", json={}, headers=fam_headers(f.app)))
    await asyncio.gather(*calls)
    assert len(await messages_to(VICTIM)) == 3


async def test_an_adult_relatives_lab_choice_at_the_budget_is_refused_and_changes_nothing(client, make_member_key,
                                                                                         owner_conn, monkeypatch):
    """Data I-3 (mutation B20): the holder would be texted — the app's own action, refused at its budget."""
    _set(monkeypatch, APP_TEXTS_PER_PHONE_PER_DAY=1)
    f = await family_world(client, make_member_key, owner_conn)
    o = (await place_family(client, f.app, _relative()))["id"]                  # the 1 text
    r = await client.post(f"/api/v1/orders/{o}/lab-choice", json={"lab_id": str(f.near.member_id)},
                          headers=fam_headers(f.app))
    assert r.status_code == 429 and r.json()["detail"]["code"] == "TOO_MANY_TEXTS_FOR_PHONE", r.text
    assert await _status(owner_conn, o) == "AWAITING_PATIENT_CHOICE"
    assert len(await messages_to(VICTIM)) == 1


async def test_the_free_choice_after_a_decline_stays_free_after_three_real_moves(client, make_member_key, owner_conn):
    """Data M-2 (mutation B9): the 3-move cap counts moves only; a choice from "waiting" after a decline is not one."""
    f = await family_world(client, make_member_key, owner_conn)
    o = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM)))["id"]
    for lab in (f.mid, f.far, f.near):                                          # three real moves
        r = await client.post(f"/api/v1/orders/{o}/lab-choice", json={"lab_id": str(lab.member_id)},
                              headers=fam_headers(f.app))
        assert r.status_code == 200, r.text
    await _decline(client, f.near, o)
    r = await client.post(f"/api/v1/orders/{o}/lab-choice", json={"lab_id": str(f.mid.member_id)},
                          headers=fam_headers(f.app))
    assert r.status_code == 200, r.text


async def test_two_clinics_behind_one_ehr_each_get_their_own_summary(client, make_member_key, owner_conn, monkeypatch):
    """Data M-2 (mutation B21): clinic A's summary to a phone never stands in for clinic B's."""
    from tests.test_plan05_round2 import _ehr_world
    w, clinic_b, _doctor_b, ehr = await _ehr_world(client, make_member_key, owner_conn)
    await _hold(owner_conn, ehr.member_id, VICTIM, clinic_id=w.clinic.member_id)
    await _hold(owner_conn, ehr.member_id, VICTIM, clinic_id=clinic_b.member_id)
    _set(monkeypatch, PHONE_SUMMARY_HOUR_IST=0)
    assert (await sweep())["summaries"] == 2
    clinics = (await owner_conn.execute(text("SELECT clinic_member_id FROM outgoing_messages WHERE template = "
                                             "'PHONE_DAILY_SUMMARY'"))).scalars().all()
    assert sorted(map(str, clinics)) == sorted([str(w.clinic.member_id), str(clinic_b.member_id)])


async def test_a_summarised_hold_cannot_be_stamped_unreadable_even_with_the_mark(client, make_member_key, owner_conn,
                                                                               db_session):
    """Data M-2 (mutation T13): the trigger refuses a stamp on a row whose summary went out, mark or not."""
    f = await family_world(client, make_member_key, owner_conn)
    row_id = await _hold(owner_conn, f.app.member_id, "+919812378661")
    await owner_conn.execute(text("UPDATE phone_text_holds SET summary_sent_at = now() WHERE id = :i"), {"i": row_id})
    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(text("SELECT set_config('app.unreadable_hold', :i, true)"), {"i": str(row_id)})
            await db_session.execute(text("UPDATE phone_text_holds SET unreadable_at = now() WHERE id = :i"),
                                     {"i": row_id})


# =========================================================================== J-10: one SELF per account, really tested


async def test_the_one_self_index_alone_refuses_a_second_self_patient(client, make_member_key, owner_conn, db_session):
    """J-10 (data I-4): an INSERT that lets ``patient_scope`` be generated fails ONLY because of the index."""
    from sqlalchemy.exc import IntegrityError
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("ASK_PATIENT", ref="me", phone=VICTIM))
    with pytest.raises(IntegrityError) as refused:
        async with db_session.begin_nested():
            await db_session.execute(text(
                "INSERT INTO patients (owner_member_id, sender_ref, family_account_ref, full_name, sex, age_years, "
                "family_relationship) SELECT owner_member_id, 'second-me', family_account_ref, 'X', sex, 40, 'SELF' "
                "FROM patients WHERE id = (SELECT patient_id FROM orders WHERE id = :o)"), {"o": o["id"]})
    assert "uq_patients_one_self" in str(refused.value.orig), refused.value


async def test_a_second_self_patient_waits_for_the_first_and_is_refused(client, make_member_key, owner_conn):
    """J-10: two sessions — the first SELF patient is not yet committed, so the pre-check cannot see it; only the index
    makes the second wait and fail (422), never a second SELF."""
    from app.db import SessionLocal
    from app.errors import ApiError
    from app.orders.schemas import PatientIn
    from app.orders.service import _patient_for
    from app.orders.states import Relationship
    f = await family_world(client, make_member_key, owner_conn)
    data = lambda ref: PatientIn(ref=ref, full_name="Asha Family", phone=VICTIM, sex="FEMALE", age_years=40)  # noqa: E731
    async with SessionLocal() as first, SessionLocal() as second:
        async with first.begin():
            await _patient_for(first, f.app.member_id, None, data("me-a"), "acct-race", Relationship.SELF)
            waiting = asyncio.create_task(_second(second, f.app.member_id, data("me-b")))
            await asyncio.sleep(0.5)
            assert not waiting.done()                                       # blocked on the unique index
        with pytest.raises(ApiError) as refused:
            await waiting
    assert refused.value.code == "SELF_ALREADY_RECORDED"
    assert await count(owner_conn, "SELECT count(*) FROM patients WHERE family_relationship = 'SELF' AND "
                       "family_account_ref = 'acct-race'") == 1


async def _second(session, owner_id, data):
    from app.orders.service import _patient_for
    from app.orders.states import Relationship
    async with session.begin():
        return await _patient_for(session, owner_id, None, data, "acct-race", Relationship.SELF)


async def test_six_new_self_patients_at_once_give_one_201(client, make_member_key, owner_conn):
    """J-10: an N-way race through the API — one 201, five 422, never two SELF patients."""
    f = await family_world(client, make_member_key, owner_conn)

    async def one(n):
        r = await client.post("/api/v1/orders", json=family_body("ASK_PATIENT", ref=f"me-{n}", phone=VICTIM,
                                                                 account="acct-six"),
                              headers={**fam_headers(f.app), "Idempotency-Key": f"j10-six-{n:04d}"})
        return r.status_code
    got = sorted(await asyncio.gather(*[one(n) for n in range(6)]))
    assert got == [201, 422, 422, 422, 422, 422], got
    assert await count(owner_conn, "SELECT count(*) FROM patients WHERE family_relationship = 'SELF' AND "
                       "family_account_ref = 'acct-six'") == 1


# =========================================================================== security minors


async def _queued_text(owner_conn, template="ORDER_LINK", status="QUEUED", sender=None):
    from app.security import contacts, crypto
    p = contacts.protect_phone(VICTIM)
    hf, ef = contacts.current_fingerprints()
    await owner_conn.execute(text("ALTER TABLE outgoing_messages DISABLE TRIGGER trg_outgoing_messages_patient_sender"))
    try:
        return (await owner_conn.execute(text(
            "INSERT INTO outgoing_messages (template, channel, destination_digest, destination_encrypted, "
            "destination_mask, body_encrypted, hmac_key_fp, enc_key_fp, status, sender_member_id, delivered_at) VALUES "
            "(CAST(:t AS message_template), 'SMS', :d, :e, :m, :b, :h, :f, CAST(:s AS message_status), :snd, "
            "CASE WHEN :s = 'DELIVERED' THEN now() END) RETURNING id"),
            {"t": template, "d": p.digest, "e": p.encrypted, "m": p.mask, "b": crypto.encrypt("text onp_x"), "h": hf,
             "f": ef, "s": status, "snd": sender})).scalar_one()
    finally:
        await owner_conn.execute(text("ALTER TABLE outgoing_messages ENABLE TRIGGER trg_outgoing_messages_patient_sender"))


async def test_a_redaction_only_blanks_a_delivered_secret_text(owner_conn, db_session):
    """Security M-1: as the service role — a queued text cannot be "redacted" (re-worded before sending); a redaction
    sets NO new body (the stored body becomes NULL: the fixed marker); a delivered non-secret text is never redacted;
    the provider path (delivered and redacted in one update) works; a blanked body is never filled again."""
    from app.security import crypto
    queued = await _queued_text(owner_conn)
    delivered = await _queued_text(owner_conn, status="DELIVERED")
    cancelled = await _queued_text(owner_conn, template="ORDER_CANCELLED", status="DELIVERED")
    forged = crypto.encrypt("PHISH: pay at http://evil.example")
    for sql in ("UPDATE outgoing_messages SET body_encrypted = NULL, redacted_at = now() WHERE id = :i",
                "UPDATE outgoing_messages SET body_encrypted = :b, redacted_at = now() WHERE id = :i"):
        with pytest.raises(DBAPIError):
            async with db_session.begin_nested():
                await db_session.execute(text(sql), {"i": queued, "b": forged})
    async with db_session.begin_nested():               # the provider path: delivered and blanked at once
        await db_session.execute(text("UPDATE outgoing_messages SET status = 'DELIVERED', delivered_at = now(), "
                                      "provider = 'sms-x', body_encrypted = NULL, redacted_at = now() WHERE id = :i"),
                                 {"i": queued})
    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(text("UPDATE outgoing_messages SET body_encrypted = :b WHERE id = :i"),
                                     {"i": queued, "b": forged})
    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(text("UPDATE outgoing_messages SET body_encrypted = :b, redacted_at = now() "
                                          "WHERE id = :i"), {"i": delivered, "b": forged})
    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(text("UPDATE outgoing_messages SET body_encrypted = NULL, redacted_at = now() "
                                          "WHERE id = :i"), {"i": cancelled})


async def test_redaction_is_allowed_exactly_for_the_secret_templates(owner_conn, db_session):
    """Security M-1 / DONT-DO #56: the database's list of secret templates is the code's list — every template tried."""
    from app.messaging.models import MessageTemplate
    from app.messaging.templates import SECRET_TEMPLATES
    allowed = set()
    rows = {template: await _queued_text(owner_conn, template=template.value, status="DELIVERED")
            for template in MessageTemplate}                 # every row first: no owner DDL while the session holds locks
    for template, row in rows.items():
        try:
            async with db_session.begin_nested():
                await db_session.execute(text("UPDATE outgoing_messages SET body_encrypted = NULL, redacted_at = now() "
                                              "WHERE id = :i"), {"i": row})
            allowed.add(template)
        except DBAPIError:
            pass
    assert allowed == set(SECRET_TEMPLATES), allowed ^ set(SECRET_TEMPLATES)


async def test_the_worker_redacts_by_blanking_the_body_and_readers_show_the_marker(client, make_member_key, owner_conn,
                                                                                 db_session):
    """Security M-1: ``redact_old_secret_bodies`` stores NULL (the fixed marker); every reader shows the marker; an
    older text with no sender still redacts (DONT-DO #65)."""
    from app.cli import _message_text
    from app.messaging.service import redact_old_secret_bodies
    from app.messaging.templates import REDACTED_BODY
    old = await _queued_text(owner_conn, status="DELIVERED")
    await owner_conn.execute(text("ALTER TABLE outgoing_messages DISABLE TRIGGER trg_outgoing_messages_legal"))
    try:
        await owner_conn.execute(text("UPDATE outgoing_messages SET created_at = now() - interval '3 days'"))
    finally:
        await owner_conn.execute(text("ALTER TABLE outgoing_messages ENABLE TRIGGER trg_outgoing_messages_legal"))
    assert await redact_old_secret_bodies(db_session, 24) == 1
    await db_session.commit()
    assert (await owner_conn.execute(text("SELECT body_encrypted IS NULL AND redacted_at IS NOT NULL FROM "
                                          "outgoing_messages WHERE id = :i"), {"i": old})).scalar_one()
    assert await _message_text(str(old)) == REDACTED_BODY
    assert [b for _t, b in await messages_to(VICTIM)] == [REDACTED_BODY]


async def test_a_temporary_table_cannot_shadow_the_key_fingerprints_in_a_trigger(client, make_member_key, owner_conn,
                                                                                db_session):
    """Security M-2: on the test database the service role may create temporary tables; a temporary
    ``key_fingerprints`` naming a forged fingerprint "current" must not let a held text move to another phone."""
    from app.security import contacts
    f = await family_world(client, make_member_key, owner_conn)
    row_id = await _hold(owner_conn, f.app.member_id, "+919812378671")
    other = contacts.protect_phone("+919812378672")
    await db_session.execute(text("CREATE TEMPORARY TABLE key_fingerprints (fingerprint varchar(16), key_kind "
                                  "varchar(16), is_current boolean) ON COMMIT DROP"))
    await db_session.execute(text("INSERT INTO key_fingerprints VALUES ('feedfacefeedface', 'HMAC', true), "
                                  "('cafebabecafebabe', 'ENCRYPTION', true)"))
    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(text(
                "UPDATE phone_text_holds SET phone_digest = :d, phone_encrypted = :e, hmac_key_fp = 'feedfacefeedface', "
                "enc_key_fp = 'cafebabecafebabe' WHERE id = :i"), {"d": other.digest, "e": other.encrypted, "i": row_id})
