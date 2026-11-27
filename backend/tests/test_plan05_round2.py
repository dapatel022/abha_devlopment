"""Plan 05 review round 2 (three reviewers; coordinator rulings H-1..H-9 and the minors in ``fix-r2.md``). Each test
reproduces one finding and was watched failing before the fix (RED log in
``.superpowers/sdd/2026-11-27-plan-05-family-orders/round2-red.log``)."""

from __future__ import annotations

import asyncio
import re

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.family_helpers import (
    FAMILY_PHONE,
    fam_headers,
    family_body,
    family_world,
    move_holds_back,
    place_family,
)
from tests.orders_helpers import H, body, count, key_headers, messages_to, place
from tests.results_helpers import add_report, correct, move_alert_clock
from tests.test_order_timers import age, sweep
from tests.test_patient_links import open_order

VICTIM = "+919812378101"
OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:asha"}  # noqa: E731
LAB_PHONE = "+918040001234"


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


async def _choose(client, app, order_id, lab, expect=200):
    r = await client.post(f"/api/v1/orders/{order_id}/lab-choice", json={"lab_id": str(lab.member_id)},
                          headers=fam_headers(app))
    assert r.status_code == expect, r.text
    return r.json()


async def _adult_relative(client, f, mode="ASK_PATIENT", lab=None, basis="ADULT_PATIENT_AGREED", phone=VICTIM,
                          expect=201, ref="parent-1", **extra):
    return await place_family(client, f.app, family_body(mode, lab, relationship="PARENT", basis=basis, ref=ref,
                                                         phone=phone, **extra), expect=expect)


async def _redeem(client, lab, phone):
    code = re.search(r"code is ([A-Z0-9-]+)\.", [b for t, b in await messages_to(phone) if t == "ORDER_CODE"][-1]
                     ).group(1)
    r = await client.post("/api/v1/lab/order-codes/otp", json={"code": code}, headers=H(lab))
    assert r.status_code == 202, r.text
    otp = re.search(r"\b(\d{6})\b", [b for t, b in await messages_to(phone) if t == "OTP"][-1]).group(1)
    r = await client.post("/api/v1/lab/order-codes/redeem", json={"code": code, "challenge_id": r.json()["challenge_id"],
                                                                   "otp": otp}, headers=H(lab))
    assert r.status_code == 200, r.text


async def _register_fingerprint(owner_conn, fingerprint, kind):
    """Register ``fingerprint`` as the CURRENT key of its kind (S-2: a rotation goes only to the current key)."""
    await _set_current(owner_conn, fingerprint, kind)


async def _ehr_world(client, make_member_key, owner_conn):
    from tests.orders_helpers import approved_app, authorise, world
    from tests.test_lab_list import approved_clinic
    from tests.test_shortlist import add_doctor
    w = await world(client, make_member_key, owner_conn)
    clinic_b = await approved_clinic(make_member_key, owner_conn, "Clinic B - TEST ONLY")
    doctor_b = await add_doctor(owner_conn, clinic_b.member_id, registration="KA/ORD/B")
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "Shared EHR - TEST ONLY")
    await authorise(owner_conn, w.clinic.member_id, ehr.member_id)
    await authorise(owner_conn, clinic_b.member_id, ehr.member_id)
    return w, clinic_b, doctor_b, ehr


# =========================================================================== H-1: an EHR's doctor orders per clinic


async def test_two_clinics_behind_one_ehr_never_use_up_each_others_link_budget(client, make_member_key, owner_conn,
                                                                              monkeypatch):
    """Security I-1 (H-1): clinic A's orders through EHR E leave clinic B's resend through E — and with B's own key —
    at 202."""
    _set(monkeypatch, PATIENT_LINKS_PER_PHONE_PER_DAY=3)
    w, clinic_b, doctor_b, ehr = await _ehr_world(client, make_member_key, owner_conn)
    ehr_h = {**H(ehr), "X-Actor-Id": "ehr-user-1"}
    b_order = await place(client, ehr_h, {**body(doctor_b, phone=VICTIM), "clinic_id": str(clinic_b.member_id)})
    for _ in range(3):        # clinic A, through the same EHR, to the same phone
        await place(client, ehr_h, {**body(w.doctor_id, phone=VICTIM), "clinic_id": str(w.clinic.member_id)})
    r = await client.post(f"/api/v1/orders/{b_order['id']}/resend-link", json={}, headers=ehr_h)
    assert r.status_code == 202, r.text
    r = await client.post(f"/api/v1/orders/{b_order['id']}/resend-link", json={}, headers=key_headers(clinic_b))
    assert r.status_code == 202, r.text


async def test_two_clinics_behind_one_ehr_never_hold_each_others_routine_texts(client, make_member_key, owner_conn,
                                                                              monkeypatch):
    """Security I-1 (H-1): clinic A's texts through E fill A's budget only; clinic B's reminder (through E) still goes,
    and the hold row names clinic A."""
    w, clinic_b, doctor_b, ehr = await _ehr_world(client, make_member_key, owner_conn)
    ehr_h = {**H(ehr), "X-Actor-Id": "ehr-user-1"}
    a_orders = [(await place(client, ehr_h, {**body(w.doctor_id, phone=VICTIM),
                                             "clinic_id": str(w.clinic.member_id)}))["id"] for _ in range(3)]
    b_order = (await place(client, ehr_h, {**body(doctor_b, phone=VICTIM), "clinic_id": str(clinic_b.member_id)}))["id"]
    _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=3)          # A: 3 links (full); B: 1 link
    await age(owner_conn, a_orders[0], 25)
    await age(owner_conn, b_order, 25)
    await sweep()
    reminders = [b for t, b in await messages_to(VICTIM) if t == "ORDER_REMINDER"]
    assert len(reminders) == 1, reminders                         # B's went, A's was held
    holds = (await owner_conn.execute(text("SELECT sender_member_id, clinic_member_id FROM phone_text_holds"))).all()
    assert [tuple(h) for h in holds] == [(ehr.member_id, w.clinic.member_id)], holds
    # B's budget fills too (link, reminder, a second link): B's next routine text is held on B's OWN row, never added to
    # A's — one summary per clinic, each in its clinic's name.
    b_two = (await place(client, ehr_h, {**body(doctor_b, phone=VICTIM), "clinic_id": str(clinic_b.member_id)}))["id"]
    await age(owner_conn, b_two, 25)
    await sweep()
    holds = (await owner_conn.execute(text("SELECT clinic_member_id, held_count FROM phone_text_holds"))).all()
    assert sorted(map(tuple, holds), key=str) == sorted([(w.clinic.member_id, 1), (clinic_b.member_id, 1)], key=str), holds


# =========================================================================== H-2: SELF_ONLY cannot be escaped


async def test_a_patient_ref_keeps_the_relationship_of_its_first_order(client, make_member_key, owner_conn):
    """Security I-2 (H-2): the adult daughter cannot become SELF for a pregnancy test."""
    from tests.catalogue_helpers import price
    f = await family_world(client, make_member_key, owner_conn)
    await price(client, f.near, "BHCG", 40_000)
    daughter = dict(relationship="CHILD", basis="ADULT_PATIENT_AGREED", ref="daughter", age=24, phone=VICTIM,
                    account="acct-parent")
    await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, **daughter))
    flipped = {**daughter, "relationship": "SELF", "basis": "SELF"}
    r = await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, tests=["BHCG"], **flipped), expect=422)
    assert r["detail"]["code"] == "RELATIONSHIP_CHANGED", r
    await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, **daughter))      # same relationship: fine
    assert await count(owner_conn, "SELECT count(*) FROM orders WHERE family_relationship = 'SELF'") == 0


async def test_an_account_has_at_most_one_self_patient(client, make_member_key, owner_conn):
    """Security I-2 (H-2): one SELF per (app, account); another account of the same app has its own."""
    f = await family_world(client, make_member_key, owner_conn)
    acct = dict(account="acct-0001", phone=VICTIM)
    await place_family(client, f.app, family_body("ASK_PATIENT", ref="me", **acct))
    r = await place_family(client, f.app, family_body("ASK_PATIENT", ref="someone-else", **acct), expect=422)
    assert r["detail"]["code"] == "SELF_ALREADY_RECORDED", r
    await place_family(client, f.app, family_body("ASK_PATIENT", ref="me", **acct))                # the same ref: ok
    await place_family(client, f.app, family_body("ASK_PATIENT", ref="me", account="acct-0002", phone=VICTIM))


async def test_two_new_self_patients_at_once_give_one_201_and_one_422_never_500(client, make_member_key, owner_conn):
    """H-2: the database decides a race (unique index), and the loser gets the same 422."""
    f = await family_world(client, make_member_key, owner_conn)

    async def one(ref, n):
        r = await client.post("/api/v1/orders", json=family_body("ASK_PATIENT", ref=ref, phone=VICTIM,
                                                                 account="acct-0001"),
                              headers={**fam_headers(f.app), "Idempotency-Key": f"self-race-{n:04d}"})
        return r.status_code, (r.json().get("detail") or {}).get("code") if r.status_code != 201 else None
    got = sorted(await asyncio.gather(one("me-a", 1), one("me-b", 2)), key=lambda x: x[0])
    assert got == [(201, None), (422, "SELF_ALREADY_RECORDED")], got


async def test_the_database_keeps_one_relationship_per_patient_and_one_self_per_account(client, make_member_key,
                                                                                       owner_conn, db_session):
    """H-2 in the database, as the service role: a patient's relationship never changes, an order carries its
    patient's relationship, and an account holds one SELF."""
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("ASK_PATIENT", ref="me", phone=VICTIM))
    kid = await place_family(client, f.app, family_body("ASK_PATIENT", ref="kid", relationship="CHILD",
                                                        basis="PARENT_OR_GUARDIAN_OF_MINOR", age=9, phone=VICTIM))
    patient = (await owner_conn.execute(text("SELECT patient_id FROM orders WHERE id = :o"), {"o": kid["id"]})
               ).scalar_one()
    # The patient record itself carries the relationship of its first order (a missing column must not pass this test).
    assert (await owner_conn.execute(text("SELECT family_relationship::text FROM patients WHERE id = :p"),
                                     {"p": patient})).scalar_one() == "CHILD"
    async with db_session.begin_nested():                  # control: the service role may update the record otherwise
        await db_session.execute(text("UPDATE patients SET full_name = full_name WHERE id = :p"), {"p": patient})
    for sql in ("UPDATE patients SET family_relationship = 'SELF' WHERE id = :p",
                "UPDATE patients SET family_relationship = NULL WHERE id = :p",
                "UPDATE orders SET family_relationship = 'SELF' WHERE patient_id = :p"):
        with pytest.raises(DBAPIError):
            async with db_session.begin_nested():
                await db_session.execute(text(sql), {"p": patient})
    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(text(
                "INSERT INTO patients (owner_member_id, sender_ref, family_account_ref, patient_scope, full_name, sex, "
                "age_years, family_relationship) SELECT owner_member_id, 'second-me', family_account_ref, patient_scope, "
                "'X', sex, 40, 'SELF' FROM patients WHERE id = (SELECT patient_id FROM orders WHERE id = :o)"),
                {"o": o["id"]})


# =========================================================================== H-3: the holder's choice vs the app's cancel


async def test_the_app_cannot_cancel_after_the_phone_holder_chose_a_lab_through_the_link(client, make_member_key,
                                                                                       owner_conn):
    """Security I-3 / spec I-2 (H-3): the holder chose MID; the app's cancel → 409 PHONE_HOLDER_DECIDED; the holder can
    still cancel through the link."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await _adult_relative(client, f))["id"]
    patient = await open_order(client, VICTIM)
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(f.mid.member_id)}, headers=patient)
    assert r.status_code == 200, r.text
    r = await client.post(f"/api/v1/orders/{order_id}/cancel", json={}, headers=fam_headers(f.app))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PHONE_HOLDER_DECIDED", r.text
    assert (await owner_conn.execute(text("SELECT status::text FROM orders WHERE id = :o"), {"o": order_id})
            ).scalar_one() == "SENT"
    r = await client.post("/api/v1/patient/order/cancel", headers=patient)
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED", r.text


async def test_the_app_cannot_cancel_an_order_the_phone_holder_redeemed_and_the_lab_accepted(client, make_member_key,
                                                                                           owner_conn):
    """Security I-3 probe G3b (H-3): code + OTP at FAR, FAR accepts; the app's cancel → 409."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await _adult_relative(client, f, "DECIDE_LATER", basis="LAWFUL_GUARDIAN_OF_ADULT"))["id"]
    await _redeem(client, f.far, VICTIM)
    await _lab(client, f.far, order_id, "accept")
    r = await client.post(f"/api/v1/orders/{order_id}/cancel", json={}, headers=fam_headers(f.app))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PHONE_HOLDER_DECIDED", r.text


async def test_the_block_lifts_when_the_holders_lab_declines(client, make_member_key, owner_conn):
    """H-3: after the holder's lab declines, the holder's choice no longer exists — the app may propose a lab again (the
    holder is texted), and may cancel what it chose."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await _adult_relative(client, f))["id"]
    patient = await open_order(client, VICTIM)
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(f.mid.member_id)}, headers=patient)
    assert r.status_code == 200, r.text
    await _decline(client, f.mid, order_id)
    before = len(await messages_to(VICTIM))
    await _choose(client, f.app, order_id, f.near)
    after = await messages_to(VICTIM)
    assert [t for t, _b in after[before:]] == ["ORDER_SENT"], after[before:]
    r = await client.post(f"/api/v1/orders/{order_id}/cancel", json={}, headers=fam_headers(f.app))
    assert r.status_code == 200, r.text


async def test_self_and_child_orders_stay_cancellable_by_the_app(client, make_member_key, owner_conn):
    """H-3 applies to adult relatives only: on the account holder's own order the holder IS the app's user."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM)))["id"]
    patient = await open_order(client, VICTIM)
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(f.mid.member_id)}, headers=patient)
    assert r.status_code == 200, r.text
    r = await client.post(f"/api/v1/orders/{order_id}/cancel", json={}, headers=fam_headers(f.app))
    assert r.status_code == 200, r.text


# =========================================================================== H-4: a text budget for the app's own actions


async def test_a_family_app_cannot_cause_more_than_20_non_result_texts_to_one_phone_a_day(client, make_member_key,
                                                                                         owner_conn):
    """Security I-4 (H-4): orders, resends and cancels by one app to a stranger's phone — at most 20 texts; the action
    that would exceed it gets 429 TOO_MANY_TEXTS_FOR_PHONE."""
    f = await family_world(client, make_member_key, owner_conn)
    statuses = []
    for n in range(11):
        r = await client.post("/api/v1/orders", json=family_body("ASK_PATIENT", phone=VICTIM, ref=f"s{n}",
                                                                 account=f"acct-spray-{n}"),
                              headers={**fam_headers(f.app), "Idempotency-Key": f"h4-spray-{n:03d}"})
        statuses.append(("order", r.status_code, (r.json().get("detail") or {}).get("code")
                         if r.status_code != 201 else None))
        if r.status_code != 201:
            continue
        oid = r.json()["id"]
        for _ in range(2):
            rr = await client.post(f"/api/v1/orders/{oid}/resend-link", json={}, headers=fam_headers(f.app))
            statuses.append(("resend", rr.status_code, (rr.json().get("detail") or {}).get("code")
                             if rr.status_code != 202 else None))
        rc = await client.post(f"/api/v1/orders/{oid}/cancel", json={}, headers=fam_headers(f.app))
        statuses.append(("cancel", rc.status_code, (rc.json().get("detail") or {}).get("code")
                         if rc.status_code != 200 else None))
    sent = [t for t, _b in await messages_to(VICTIM)]
    assert len(sent) <= 20, (len(sent), statuses)
    assert any(s[1] == 429 and s[2] == "TOO_MANY_TEXTS_FOR_PHONE" for s in statuses), statuses


async def test_an_action_refused_by_the_text_budget_stores_nothing(client, make_member_key, owner_conn, monkeypatch):
    """H-4: "refuse rather than drop" — the refused order, resend or lab choice writes no row and sends no text."""
    _set(monkeypatch, APP_TEXTS_PER_PHONE_PER_DAY=2)
    f = await family_world(client, make_member_key, owner_conn)
    first = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p1")))["id"]
    r = await client.post(f"/api/v1/orders/{first}/resend-link", json={}, headers=fam_headers(f.app))
    assert r.status_code == 202, r.text                                    # 2 texts: the budget is used up
    orders_before = await count(owner_conn, "SELECT count(*) FROM orders")
    links_before = await count(owner_conn, "SELECT count(*) FROM patient_links")
    r = await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM, ref="p2"), expect=429)
    assert r["detail"]["code"] == "TOO_MANY_TEXTS_FOR_PHONE"
    r = await client.post(f"/api/v1/orders/{first}/resend-link", json={}, headers=fam_headers(f.app))
    assert r.status_code == 429 and r.json()["detail"]["code"] == "TOO_MANY_TEXTS_FOR_PHONE", r.text
    assert await count(owner_conn, "SELECT count(*) FROM orders") == orders_before
    assert await count(owner_conn, "SELECT count(*) FROM patient_links") == links_before
    assert len(await messages_to(VICTIM)) == 2
    # An action that sends no text (the app chooses a lab on the account holder's own order) is never refused by it.
    await _choose(client, f.app, first, f.near)


async def test_lab_and_result_texts_are_never_refused_or_counted_by_the_app_budget(client, make_member_key, owner_conn,
                                                                                  monkeypatch):
    """H-4: texts the lab or results cause always go — a decline's "choose again", results."""
    _set(monkeypatch, APP_TEXTS_PER_PHONE_PER_DAY=1)
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM)))["id"]   # the 1 text
    patient = await open_order(client, VICTIM)
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(f.near.member_id)}, headers=patient)
    assert r.status_code == 200, r.text
    await _decline(client, f.near, order_id)
    patient = await open_order(client, VICTIM)          # the decline texted a NEW link (older sessions end)
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(f.mid.member_id)}, headers=patient)
    assert r.status_code == 200, r.text
    await _lab(client, f.mid, order_id, "accept", "sample-collected")
    await add_report(client, H(f.mid), order_id, ["CBC", "HBA1C", "LIPID"])
    sent = [t for t, _b in await messages_to(VICTIM)]
    assert "ORDER_CHOOSE_AGAIN" in sent and "RESULT_READY" in sent, sent


async def test_clinic_orders_are_never_refused_by_the_app_text_budget(client, make_member_key, owner_conn, monkeypatch):
    """H-4 / G-1: a doctor's orders stay exempt (a registered doctor is accountable)."""
    _set(monkeypatch, APP_TEXTS_PER_PHONE_PER_DAY=2)
    f = await family_world(client, make_member_key, owner_conn)
    for _ in range(5):
        await place(client, key_headers(f.clinic), body(f.doctor_id, phone=VICTIM))
    assert [t for t, _b in await messages_to(VICTIM)].count("ORDER_LINK") == 5


# =========================================================================== H-5: the history of sent texts


async def _sent_text(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM))
    await messages_to(VICTIM)                                   # delivered by the worker (a legal update)
    return f, (await owner_conn.execute(text("SELECT id FROM outgoing_messages WHERE template = 'ORDER_LINK'"))
               ).scalar_one()


async def test_the_record_of_sent_texts_cannot_be_rewritten_by_the_service_role(client, make_member_key, owner_conn,
                                                                               db_session):
    """Security I-5 / data I-1 (DONT-DO #53 repeat): each forbidden change refused as network_app (data probe Q11 too)."""
    from app.security import contacts, crypto
    f, mid = await _sent_text(client, make_member_key, owner_conn)
    other = contacts.protect_phone("+919812378199")
    forbidden = (
        "UPDATE outgoing_messages SET sender_member_id = NULL WHERE id = :i",
        "UPDATE outgoing_messages SET sender_member_id = :other_member WHERE id = :i",
        "UPDATE outgoing_messages SET clinic_member_id = :other_member WHERE id = :i",
        "UPDATE outgoing_messages SET created_at = now() - interval '2 days' WHERE id = :i",
        "UPDATE outgoing_messages SET template = 'OTP' WHERE id = :i",
        "UPDATE outgoing_messages SET channel = 'EMAIL' WHERE id = :i",
        "UPDATE outgoing_messages SET destination_mask = 'x' WHERE id = :i",
        "UPDATE outgoing_messages SET destination_digest = :d WHERE id = :i",
        "UPDATE outgoing_messages SET destination_digest = :d, destination_encrypted = :e, hmac_key_fp = 'kf_forged00000',"
        " enc_key_fp = 'kf_forged00001' WHERE id = :i",
        "UPDATE outgoing_messages SET body_encrypted = :b WHERE id = :i",
        "UPDATE outgoing_messages SET status = 'QUEUED' WHERE id = :i",
        "UPDATE outgoing_messages SET delivered_at = now() - interval '1 day' WHERE id = :i",
        "UPDATE outgoing_messages SET provider = 'other' WHERE id = :i",
        "UPDATE outgoing_messages SET redacted_at = now() WHERE id = :i",
        "DELETE FROM outgoing_messages WHERE id = :i",
    )
    params = {"i": mid, "other_member": f.near.member_id, "d": other.digest, "e": other.encrypted,
              "b": crypto.encrypt("rewritten")}
    for sql in forbidden:
        with pytest.raises(DBAPIError):
            async with db_session.begin_nested():
                await db_session.execute(text(sql), params)
    # Legal: redaction (round 3, security M-1: the body BLANKED with its stamp, once), then a rotation to a REGISTERED key.
    async with db_session.begin_nested():
        await db_session.execute(text("UPDATE outgoing_messages SET body_encrypted = NULL, redacted_at = now() "
                                      "WHERE id = :i"), params)
    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(text("UPDATE outgoing_messages SET redacted_at = NULL WHERE id = :i"), params)
    await _register_fingerprint(owner_conn, "kf_rotated00000", "ENCRYPTION")
    async with db_session.begin_nested():
        await db_session.execute(text("UPDATE outgoing_messages SET enc_key_fp = 'kf_rotated00000' "
                                      "WHERE id = :i"), params)        # a blank body stays blank (round 3)


async def test_the_service_role_may_update_only_the_columns_the_code_writes(owner_conn):
    """H-5: the grant is exactly delivery, redaction and key rotation."""
    rows = (await owner_conn.execute(text(
        "SELECT column_name FROM information_schema.column_privileges WHERE grantee = 'network_app' AND "
        "privilege_type = 'UPDATE' AND table_name = 'outgoing_messages' ORDER BY 1"))).scalars().all()
    assert rows == sorted(["body_encrypted", "delivered_at", "destination_digest", "destination_encrypted",
                           "enc_key_fp", "hmac_key_fp", "provider", "redacted_at", "status"]), rows


async def test_an_older_text_without_a_sender_cannot_be_rewritten_either(owner_conn, db_session):
    """Data probe Q11 on a pre-0047 row (no sender): an earlier created_at or another template is refused; delivery
    and redaction still work (DONT-DO #65)."""
    from tests.test_plan05_round1 import _legacy_patient_text
    old = await _legacy_patient_text(owner_conn)
    for sql in ("UPDATE outgoing_messages SET created_at = created_at - interval '1 day' WHERE id = :i",
                "UPDATE outgoing_messages SET template = 'OTP' WHERE id = :i",
                "UPDATE outgoing_messages SET sender_member_id = (SELECT id FROM members LIMIT 1) WHERE id = :i"):
        with pytest.raises(DBAPIError):
            async with db_session.begin_nested():
                await db_session.execute(text(sql), {"i": old})
    from app.messaging.service import redact_old_secret_bodies
    assert await redact_old_secret_bodies(db_session, 24) == 1


# =========================================================================== M-1 (security): forged key fingerprints


async def test_a_held_text_row_moves_to_another_phone_only_with_a_registered_key(client, make_member_key, owner_conn,
                                                                               db_session):
    """Security M-1 / data M-6: a "rotation" to a fingerprint the system does not know is refused."""
    from app.security import contacts
    f = await family_world(client, make_member_key, owner_conn)
    p = contacts.protect_phone(VICTIM)
    hf, ef = contacts.current_fingerprints()
    await owner_conn.execute(text(
        "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
        "enc_key_fp, held_on) VALUES (:s, :d, :e, :m, :h, :f, current_date - 1)"),
        {"s": f.app.member_id, "d": p.digest, "e": p.encrypted, "m": p.mask, "h": hf, "f": ef})
    other = contacts.protect_phone("+919812378199")
    for sql in ("UPDATE phone_text_holds SET phone_digest = :d, phone_encrypted = :e, hmac_key_fp = 'kf_forged00000'",
                "UPDATE phone_text_holds SET phone_encrypted = :e, enc_key_fp = 'kf_forged00001'",
                "UPDATE phone_text_holds SET clinic_member_id = :c"):
        with pytest.raises(DBAPIError):
            async with db_session.begin_nested():
                await db_session.execute(text(sql), {"d": other.digest, "e": other.encrypted, "c": f.clinic.member_id})
    await _register_fingerprint(owner_conn, "kf_rotated00000", "ENCRYPTION")
    async with db_session.begin_nested():
        await db_session.execute(text("UPDATE phone_text_holds SET phone_encrypted = :e, enc_key_fp = 'kf_rotated00000'"),
                                 {"e": p.encrypted})


async def test_the_service_role_cannot_register_a_key_fingerprint(db_session, owner_conn):
    """Security M-1: only the owner role writes the registered fingerprints (the service role may read them)."""
    await db_session.execute(text("SELECT count(*) FROM key_fingerprints"))      # exists and readable
    await db_session.commit()
    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(text("INSERT INTO key_fingerprints (fingerprint, key_kind) VALUES "
                                          "('kf_forged00000', 'HMAC')"))


async def test_a_readable_held_row_is_stamped_unreadable_only_by_the_sweeps_failure_path(client, make_member_key,
                                                                                       owner_conn, db_session):
    """Data M-6: a plain UPDATE that silences a good row's summary for ever is refused."""
    from app.security import contacts
    f = await family_world(client, make_member_key, owner_conn)
    p = contacts.protect_phone(VICTIM)
    hf, ef = contacts.current_fingerprints()
    await owner_conn.execute(text(
        "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
        "enc_key_fp, held_on) VALUES (:s, :d, :e, :m, :h, :f, current_date - 1)"),
        {"s": f.app.member_id, "d": p.digest, "e": p.encrypted, "m": p.mask, "h": hf, "f": ef})
    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(text("UPDATE phone_text_holds SET unreadable_at = now()"))


# =========================================================================== H-6: the critical text says what kind of report


async def _family_order_at_sample(client, f, owner_conn, phone=VICTIM, **kw):
    from tests.test_family_critical import _lab_phone
    await _lab_phone(owner_conn, f.near.member_id)
    order_id = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=phone, **kw)))["id"]
    await _lab(client, f.near, order_id, "accept", "sample-collected")
    return order_id


async def test_a_critical_correction_on_a_family_order_says_the_report_was_corrected(client, make_member_key,
                                                                                    owner_conn):
    """Spec I-1 (H-6): a corrected critical report is never an identical second alarm."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = await _family_order_at_sample(client, f, owner_conn)
    report = await add_report(client, H(f.near), order_id, ["CBC", "HBA1C", "LIPID"], critical=True)
    await correct(client, H(f.near), order_id, report["id"], tests=["CBC", "HBA1C", "LIPID"], critical=True)
    texts = [b for t, b in await messages_to(VICTIM) if t == "CRITICAL_RESULT_PATIENT"]
    assert len(texts) == 2, texts
    assert "corrected" not in texts[0].lower() and "corrected" in texts[1].lower(), texts
    assert texts[0].split("onp_")[0] != texts[1].split("onp_")[0]


@pytest.mark.parametrize(("reported", "not_done", "line"), [
    (["CBC"], [], "the rest will follow"),
    (["CBC", "HBA1C", "LIPID"], [], "are ready"),
    (["CBC", "HBA1C"], ["LIPID"], "could not be done"),
])
async def test_the_critical_text_says_the_reports_state(client, make_member_key, owner_conn, reported, not_done, line):
    """Spec I-1 (H-6): complete; some results, the rest will follow; some tests could not be done."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = await _family_order_at_sample(client, f, owner_conn)
    for code in not_done:
        r = await client.post(f"/api/v1/lab/orders/{order_id}/tests/{code}/not-performed",
                              json={"reason": "SAMPLE_UNSUITABLE"}, headers=H(f.near))
        assert r.status_code == 200, r.text
    await add_report(client, H(f.near), order_id, reported, critical=True)
    [critical] = [b for t, b in await messages_to(VICTIM) if t == "CRITICAL_RESULT_PATIENT"]
    assert line in critical, critical
    for leaked in ("CBC", "Haemoglobin", "Asha"):
        assert leaked not in critical


async def test_a_doctors_order_still_gets_the_doctor_order_texts_on_a_critical_correction(client, make_member_key,
                                                                                         owner_conn, monkeypatch):
    """H-6: nothing changes for a clinic's order — the patient gets "corrected", never the family critical text."""
    from tests.results_helpers import at_sample
    _set(monkeypatch, RESULT_TEXT_MERGE_MINUTES=0)            # the correction is texted at once, not merged
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=VICTIM)
    report = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"], critical=True)
    await correct(client, H(w.near), order_id, report["id"], tests=["CBC", "HBA1C", "LIPID"], critical=True)
    sent = [t for t, _b in await messages_to(VICTIM)]
    assert sent == ["ORDER_SENT", "RESULT_READY", "RESULT_CORRECTED"], sent


# =========================================================================== H-7: the 3-move cap counts real moves


async def test_the_three_move_cap_counts_only_moves_away_from_the_apps_own_lab(client, make_member_key, owner_conn):
    """Security M-2 / spec M-2 (H-7): the first choice after DECIDE_LATER and choices after a decline are not moves."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await place_family(client, f.app, family_body("DECIDE_LATER", phone=VICTIM)))["id"]
    for lab in (f.near, f.mid, f.far):                 # choose, the lab declines — three times: no move yet
        await _choose(client, f.app, order_id, lab)
        await _decline(client, lab, order_id)
    await _choose(client, f.app, order_id, f.near)     # the old code refused this 4th choice
    for lab in (f.mid, f.far, f.near):                 # three real moves
        await _choose(client, f.app, order_id, lab)
    r = await _choose(client, f.app, order_id, f.mid, expect=409)
    assert r["detail"]["code"] == "TOO_MANY_LAB_CHANGES"
    assert "moved" in r["detail"]["message"] and "changed 3 times" not in r["detail"]["message"], r


async def test_the_phone_holders_own_moves_never_use_up_the_apps_allowance(client, make_member_key, owner_conn):
    """Data M-4 (mutation N17 survived): the holder moving away from the app's lab is not the app's move."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM)))["id"]
    r = await client.post(f"/api/v1/orders/{order_id}/resend-link", json={}, headers=fam_headers(f.app))
    assert r.status_code == 202, r.text
    patient = await open_order(client, VICTIM)
    for _ in range(3):
        r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(f.mid.member_id)}, headers=patient)
        assert r.status_code == 200, r.text            # the holder leaves the app's lab NEAR ...
        await _choose(client, f.app, order_id, f.near)  # ... the app leaves the holder's lab MID: not counted
    await _choose(client, f.app, order_id, f.mid)      # the app's first real move


# =========================================================================== H-8: the summary never points at a dead link


@pytest.mark.parametrize("case", ["expired_results_link", "expired_choice_link", "never_had_a_link"])
async def test_the_morning_summary_never_points_at_a_dead_link(client, make_member_key, owner_conn, monkeypatch, case):
    """Spec M-3 (H-8): the summary makes no "open the latest link" promise; it says how to get a new one."""
    from app.messaging import ceiling
    f = await family_world(client, make_member_key, owner_conn)
    if case == "never_had_a_link":            # an app-chosen order for the account holder: no link was ever texted
        order_id = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM)))["id"]
        await _lab(client, f.near, order_id, "accept")
        assert await messages_to(VICTIM) == []
        _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0)
        await owner_conn.execute(text("UPDATE orders SET status_changed_at = now() - interval '100 hours' WHERE id = :o"),
                                 {"o": order_id})
    elif case == "expired_choice_link":
        order_id = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM)))["id"]
        await owner_conn.execute(text("UPDATE patient_links SET expires_at = now() - interval '1 minute' "
                                      "WHERE order_id = :o"), {"o": order_id})
        _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0)
        await age(owner_conn, order_id, 25)
    else:
        order_id = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM)))["id"]
        await _lab(client, f.near, order_id, "accept", "sample-collected")
        await add_report(client, H(f.near), order_id, ["CBC"])
        await owner_conn.execute(text("UPDATE patient_links SET expires_at = now() - interval '1 minute' "
                                      "WHERE order_id = :o"), {"o": order_id})
        _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0, RESULT_TEXTS_PER_ORDER_PER_DAY=10)
        await owner_conn.execute(text("UPDATE orders SET status_changed_at = now() - interval '200 hours', "
                                      "result_progress_at = now() - interval '200 hours' WHERE id = :o"), {"o": order_id})
    await sweep()
    assert await count(owner_conn, "SELECT count(*) FROM phone_text_holds") == 1, case
    await move_holds_back(owner_conn)
    _set(monkeypatch, PHONE_SUMMARY_HOUR_IST=0)
    from app.db import SessionLocal
    async with SessionLocal() as s, s.begin():
        assert await ceiling.send_morning_summaries(s) == 1
    [summary] = [b for t, b in await messages_to(VICTIM) if t == "PHONE_DAILY_SUMMARY"]
    assert "latest link" not in summary and "link we sent" not in summary, summary
    # Review round 3 (J-3): the test passed for the wrong reason — it asserted "new link" in exactly the state where the
    # API refuses one. Now it FOLLOWS the instruction the summary gives for this order's state.
    if case == "never_had_a_link":            # at the lab: the lab is named, no link is promised (the resend is a 409)
        assert "new link" not in summary and "please visit" in summary, summary
        r = await client.post(f"/api/v1/orders/{order_id}/resend-link", json={}, headers=fam_headers(f.app))
        assert r.status_code == 409, r.text
    elif case == "expired_choice_link":       # waiting for a lab: the account holder gets a new link from the app
        assert "open Family App - TEST ONLY to get a new link" in summary, summary
        r = await client.post(f"/api/v1/orders/{order_id}/resend-link", json={}, headers=fam_headers(f.app))
        assert r.status_code == 202, r.text
    else:                                     # results, link expired: a new RESULTS link, which the app can send
        assert "open Family App - TEST ONLY to get a new results link" in summary, summary
        r = await client.post(f"/api/v1/orders/{order_id}/resend-link", json={"purpose": "RESULT"},
                              headers=fam_headers(f.app))
        assert r.status_code == 202, r.text


def test_the_clinic_summary_makes_no_link_promise_either():
    """H-8, as replaced by round 3 (J-3): held texts with no order recorded (older rows) get an instruction that works in
    every state — contact the lab or whoever ordered — and never a link promise."""
    from app.messaging import templates
    clinic = templates.phone_daily_summary([])
    family = templates.phone_daily_summary([], app="Family App - TEST ONLY")
    assert "latest link" not in clinic and "new link" not in clinic and "contact the lab or your clinic" in clinic
    assert "new link" not in family and "the person who ordered the tests through Family App - TEST ONLY" in family


# =========================================================================== H-9: the operator's closure, worded truthfully


async def test_operator_reason_codes_say_what_the_operator_can_do(client, make_member_key, owner_conn, operator_key):
    """Spec M-4 (H-9): the operator cannot phone a patient whose number they never see."""
    from tests.test_family_critical import _lab_phone
    f = await family_world(client, make_member_key, owner_conn)
    await _lab_phone(owner_conn, f.near.member_id)
    order_id = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM)))["id"]
    await _lab(client, f.near, order_id, "accept", "sample-collected")
    await add_report(client, H(f.near), order_id, ["CBC"], critical=True)
    url = f"/api/v1/admin/critical-alerts/{order_id}/patient-contacted"
    r = await client.post(url, json={"reason": "OPERATOR_PHONED_PATIENT"}, headers=OP(operator_key))
    assert r.status_code == 422, r.text
    r = await client.post(url, json={"reason": "OPERATOR_CONFIRMED_LAB_REACHED_PATIENT"}, headers=OP(operator_key))
    assert r.status_code == 200, r.text
    from app.results.critical import OPERATOR_CONTACT_REASONS
    assert "OPERATOR_REACHED_ACCOUNT_HOLDER" in OPERATOR_CONTACT_REASONS


async def test_the_operator_list_shows_the_alert_kind(client, make_member_key, owner_conn, operator_key):
    """Spec M-4 (H-9): the operator sees which alerts they may close (NO_DOCTOR) and which the clinic closes."""
    from tests.results_helpers import at_sample
    from tests.test_family_critical import _lab_phone
    f = await family_world(client, make_member_key, owner_conn)
    await _lab_phone(owner_conn, f.near.member_id)
    fam = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM)))["id"]
    await _lab(client, f.near, fam, "accept", "sample-collected")
    await add_report(client, H(f.near), fam, ["CBC"], critical=True)
    w, doc = await at_sample(client, make_member_key, owner_conn, phone="+919812378102")
    await add_report(client, H(w.near), doc, ["CBC"], critical=True)
    await move_alert_clock(owner_conn, "UPDATE critical_alerts SET escalate_due_at = now() - interval '1 minute'", {})
    await sweep()
    await move_alert_clock(owner_conn, "UPDATE critical_alerts SET unreached_at = now(), escalated_at = NULL", {})
    items = {i["order_id"]: i for i in (await client.get("/api/v1/admin/critical-alerts",
                                                         headers=OP(operator_key))).json()["items"]}
    assert items[fam]["kind"] == "NO_DOCTOR" and items[doc]["kind"] == "DOCTOR_ORDER", items


# =========================================================================== minors (security)


@pytest.mark.parametrize("name", ["Lab 1800 123 4567", "Lab 1800-123-4567", "Lab 1860.500.1234", "Lab 18001234567",
                                  "Ring 080 4567 8901 Labs", "Lab 080-45678901", "Lab 98765 43210",
                                  "Lab 4567890 Diagnostics"])
def test_names_with_a_phone_like_number_are_never_texted(name):
    """Security M-3: toll-free, landline and any 7+ digit run (spaces, dashes, dots between groups)."""
    from app.messaging import templates
    assert templates.safe_name(name) is None, name


@pytest.mark.parametrize("name", ["City Labs - Koramangala", "Lab 24x7", "Sector 21 Diagnostics", "Lab 123456",
                                  "Thyrocare 2 Labs"])
def test_ordinary_names_with_short_numbers_still_pass(name):
    from app.messaging import templates
    assert templates.safe_name(name) == name


async def test_a_second_app_users_acknowledgement_is_recorded_and_audited(client, make_member_key, owner_conn):
    """Security M-4: the second person's statement that they saw the critical result is not lost."""
    from tests.test_family_critical import _lab_phone
    f = await family_world(client, make_member_key, owner_conn)
    await _lab_phone(owner_conn, f.near.member_id)
    order_id = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM)))["id"]
    await _lab(client, f.near, order_id, "accept", "sample-collected")
    await add_report(client, H(f.near), order_id, ["CBC"], critical=True)
    for actor in ("acct-holder-7", "someone-else"):
        r = await client.post(f"/api/v1/orders/{order_id}/critical-alerts/acknowledge",
                              headers=fam_headers(f.app, actor))
        assert r.status_code == 200 and r.json()["recorded_as"] == "SEEN_IN_APP", r.text
    actors = (await owner_conn.execute(text(
        "SELECT actor_user_id FROM audit_events WHERE action = 'critical.seen_in_app' AND subject_id = :o "
        "ORDER BY occurred_at, id"), {"o": order_id})).scalars().all()
    assert actors == ["acct-holder-7", "someone-else"], actors


# =========================================================================== minors (spec)


async def test_the_holder_text_says_plainly_what_happened_and_that_the_code_no_longer_works(client, make_member_key,
                                                                                          owner_conn):
    """Spec M-1: "Open this link to see it, choose another lab or cancel it", and the voided code is named."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await _adult_relative(client, f, "DECIDE_LATER"))["id"]
    await _choose(client, f.app, order_id, f.near)
    sent = [b for t, b in await messages_to(VICTIM) if t == "ORDER_SENT"][-1]
    assert "no longer works" in sent and "Open this link to see it" in sent, sent
    other = "+919812378103"
    await _adult_relative(client, f, "CHOSEN_IN_APP", f.mid, phone=other, account="acct-other")
    created = [b for t, b in await messages_to(other) if t == "ORDER_SENT"][-1]
    assert "code" not in created and "Open this link to see it" in created, created


async def test_the_reminder_held_webhook_is_signed_and_carries_ids_only(client, make_member_key, owner_conn,
                                                                       monkeypatch):
    """Spec M-5: event type ``order.reminder_held``, the payload allow-list, the signature."""
    from tests.test_webhooks import Receiver, drain, new_secret, set_webhook, verify
    f = await family_world(client, make_member_key, owner_conn)
    async with Receiver() as hook:
        await set_webhook(owner_conn, f.app.member_id, hook.url)
        secret = await new_secret(client, f.app)
        order_id = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=VICTIM)))["id"]
        _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0)
        await age(owner_conn, order_id, 25)
        await sweep()
        await drain(1.5)
        got = [verify(secret, h, raw) for h, raw in hook.requests]
    [held] = [e for e in got if e["type"] == "order.reminder_held"]
    assert held["order_id"] == order_id and held["status"] == "AWAITING_PATIENT_CHOICE"
    from app.payloads import WebhookOrderEvent
    assert set(held) <= set(WebhookOrderEvent.model_fields), set(held) - set(WebhookOrderEvent.model_fields)
    for _h, raw in hook.requests:
        assert b"Asha" not in raw and VICTIM[-10:].encode() not in raw and b"acct-" not in raw


# =========================================================================== data findings


async def test_a_stamped_unreadable_row_is_never_read_again_and_the_good_phones_still_get_summaries(
        client, make_member_key, owner_conn, monkeypatch, caplog):
    """Data I-2 (mutation N29 survived): after the bad row is stamped, a NEW good row of another phone is summarised
    on the next sweep, and the bad row is not read (nor logged) again."""
    from app.security import contacts
    f = await family_world(client, make_member_key, owner_conn)
    hf, ef = contacts.current_fingerprints()
    bad = (await owner_conn.execute(text(
        "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
        "enc_key_fp, held_on) VALUES (:s, 'deadbeef', 'not-a-fernet-token', '+91******99', :hf, :ef, current_date - 3) "
        "RETURNING id"), {"s": f.app.member_id, "hf": hf, "ef": ef})).scalar_one()
    _set(monkeypatch, PHONE_SUMMARY_HOUR_IST=0)
    await sweep()
    assert (await owner_conn.execute(text("SELECT unreadable_at IS NOT NULL FROM phone_text_holds WHERE id = :i"),
                                     {"i": bad})).scalar_one()
    p = contacts.protect_phone(FAMILY_PHONE)
    await owner_conn.execute(text(
        "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
        "enc_key_fp, held_on) VALUES (:s, :d, :e, :m, :h, :f, current_date - 2)"),
        {"s": f.app.member_id, "d": p.digest, "e": p.encrypted, "m": p.mask, "h": hf, "f": ef})
    caplog.clear()
    await sweep()
    assert [t for t, _b in await messages_to(FAMILY_PHONE)] == ["PHONE_DAILY_SUMMARY"]
    assert str(bad) not in caplog.text, caplog.text


async def test_phone_text_status_counts_and_lists_every_unreadable_row_first(client, make_member_key, owner_conn):
    """Data I-2 (probe Q13): one bad row older than 250 newer rows is still shown, with the total count."""
    from app.cli import _phone_text_status, _unreadable_hold_count
    from app.security import contacts
    f = await family_world(client, make_member_key, owner_conn)
    hf, ef = contacts.current_fingerprints()
    await owner_conn.execute(text(
        "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
        "enc_key_fp, held_on, unreadable_at) VALUES (:s, 'deadbeef', 'garbage', '+91******99', :h, :f, "
        "current_date - 3, now())"), {"s": f.app.member_id, "h": hf, "f": ef})
    await owner_conn.execute(text(
        "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
        "enc_key_fp, held_on, summary_sent_at) SELECT :s, md5(g::text), 'x', '+91******00', :h, :f, current_date - 1, "
        "now() FROM generate_series(1, 250) g"), {"s": f.app.member_id, "h": hf, "f": ef})
    rows = await _phone_text_status()
    assert rows[0][-1] == "unreadable", rows[:2]
    assert await _unreadable_hold_count() == 1


async def test_a_backlog_never_texts_one_sender_and_phone_two_summaries_in_a_day(client, make_member_key, owner_conn,
                                                                                monkeypatch):
    """Data M-1 (probe Q6): holds of one (sender, phone) split across batches → one summary."""
    from app.messaging import ceiling
    from app.security import contacts
    f = await family_world(client, make_member_key, owner_conn)
    hf, ef = contacts.current_fingerprints()
    rows = [("+919812378301", 4), ("+919812378302", 3), ("+919812378303", 3), ("+919812378301", 2)]
    for phone, days in rows:
        p = contacts.protect_phone(phone)
        await owner_conn.execute(text(
            "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
            "enc_key_fp, held_on) VALUES (:s, :d, :e, :m, :h, :f, current_date - CAST(:days AS integer))"),
            {"s": f.app.member_id, "d": p.digest, "e": p.encrypted, "m": p.mask, "h": hf, "f": ef, "days": days})
    monkeypatch.setattr(ceiling, "SUMMARY_BATCH", 2)
    _set(monkeypatch, PHONE_SUMMARY_HOUR_IST=0)
    for _ in range(3):
        await sweep()
    assert await count(owner_conn, "SELECT count(*) FROM phone_text_holds WHERE summary_sent_at IS NULL") == 0
    assert [t for t, _b in await messages_to("+919812378301")].count("PHONE_DAILY_SUMMARY") == 1
    # A row of the same (sender, phone) that reaches a LATER sweep on the same India day (a late commit, a concurrent
    # sweep) is stamped, not texted again — whatever the batch size.
    p = contacts.protect_phone("+919812378301")
    await owner_conn.execute(text(
        "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
        "enc_key_fp, held_on) VALUES (:s, :d, :e, :m, :h, :f, current_date - 1)"),
        {"s": f.app.member_id, "d": p.digest, "e": p.encrypted, "m": p.mask, "h": hf, "f": ef})
    await sweep()
    assert await count(owner_conn, "SELECT count(*) FROM phone_text_holds WHERE summary_sent_at IS NULL") == 0
    assert [t for t, _b in await messages_to("+919812378301")].count("PHONE_DAILY_SUMMARY") == 1


async def test_one_failing_summary_group_never_stops_the_others(client, make_member_key, owner_conn, monkeypatch,
                                                               caplog):
    """Data M-7 (probe Q14): queueing one phone's summary fails → only that group is skipped (and reported)."""
    from app.messaging import service
    from app.security import contacts
    f = await family_world(client, make_member_key, owner_conn)
    hf, ef = contacts.current_fingerprints()
    for i in range(3):
        p = contacts.protect_phone(f"+91981237840{i}")
        await owner_conn.execute(text(
            "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
            "enc_key_fp, held_on) VALUES (:s, :d, :e, :m, :h, :f, current_date - 2)"),
            {"s": f.app.member_id, "d": p.digest, "e": p.encrypted, "m": p.mask, "h": hf, "f": ef})
    real = service.queue_message

    async def flaky(db, **kw):
        if kw["destination"].endswith("8400"):
            raise RuntimeError("provider rejected this number")
        return await real(db, **kw)
    monkeypatch.setattr(service, "queue_message", flaky)
    _set(monkeypatch, PHONE_SUMMARY_HOUR_IST=0)
    assert (await sweep())["summaries"] == 2
    assert await count(owner_conn, "SELECT count(*) FROM outgoing_messages WHERE template = 'PHONE_DAILY_SUMMARY'") == 2
    # Review round 3 (data M-6): "8400" alone also occurs by chance in the logged row UUIDs (a flaky failure); the
    # phone's full digits and its mask are what must never be logged.
    assert "RuntimeError" in caplog.text
    assert "9812378400" not in caplog.text and "******8400" not in caplog.text and "+91981237" not in caplog.text


async def test_rotation_skips_and_reports_unreadable_held_rows_and_converts_the_rest(client, make_member_key,
                                                                                   owner_conn):
    """Data M-2 (probe Q7b): one stamped unreadable hold no longer stops rotation for every later table."""
    from app.security import contacts
    from tests.test_rotation import _cli, _new_keys, _register
    f = await family_world(client, make_member_key, owner_conn)
    from tests.test_webhooks import new_secret
    await new_secret(client, f.app)                       # member_webhook_secrets: a table after phone_text_holds
    hf, ef = contacts.current_fingerprints()
    await owner_conn.execute(text(
        "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
        "enc_key_fp, held_on, unreadable_at) VALUES (:s, 'deadbeef', 'not-a-fernet-token', '+91******99', :h, :f, "
        "current_date - 3, now())"), {"s": f.app.member_id, "h": hf, "f": ef})
    keys = _register(_new_keys())
    rotated = _cli("rotate-pii-keys", **keys)
    assert rotated.returncode == 0, rotated.stderr[-800:]
    assert "unreadable" in rotated.stdout and "skipped" in rotated.stdout, rotated.stdout
    verified = _cli("rotate-pii-keys", "--verify", **keys)
    assert verified.returncode == 0, verified.stdout
    from app.security import crypto
    new_enc = crypto.key_fingerprint(keys["PII_ENCRYPTION_KEY"])
    assert await count(owner_conn, "SELECT count(*) FROM member_webhook_secrets WHERE enc_key_fp <> :f",
                       f=new_enc) == 0


async def test_rotation_refuses_a_target_key_that_is_not_registered(client, operator_key, member_key):
    """Security M-1: the rotation names the missing step instead of failing half-way on the trigger."""
    from tests.test_rotation import _cli, _new_keys
    result = _cli("rotate-pii-keys", **_new_keys())
    assert result.returncode != 0 and "register-key-fingerprints" in (result.stdout + result.stderr)


async def test_a_later_partial_result_after_the_results_link_expired_is_never_held(client, make_member_key,
                                                                                  owner_conn, monkeypatch):
    """Data M-4 (mutation N12 survived): with the first RESULT link expired, the next text carrying a results link is
    the patient's only way in — essential, even above the sender's ceiling."""
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM)))["id"]
    await _lab(client, f.near, order_id, "accept", "sample-collected")
    await add_report(client, H(f.near), order_id, ["CBC"])
    await owner_conn.execute(text("UPDATE patient_links SET expires_at = now() - interval '1 minute' "
                                  "WHERE order_id = :o"), {"o": order_id})
    _set(monkeypatch, PATIENT_TEXTS_PER_PHONE_PER_DAY=0, RESULT_TEXTS_PER_ORDER_PER_DAY=10)
    await add_report(client, H(f.near), order_id, ["HBA1C"])
    assert [t for t, _b in await messages_to(VICTIM)].count("RESULT_READY") == 2
    assert await count(owner_conn, "SELECT count(*) FROM phone_text_holds") == 0


async def test_seen_in_the_app_is_set_once_and_together_as_the_service_role(client, make_member_key, owner_conn,
                                                                           db_session):
    """Data M-4 (mutation T5 survived): the service role cannot rewrite or clear who saw a critical result."""
    from tests.test_family_critical import _lab_phone
    f = await family_world(client, make_member_key, owner_conn)
    await _lab_phone(owner_conn, f.near.member_id)
    order_id = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=VICTIM)))["id"]
    await _lab(client, f.near, order_id, "accept", "sample-collected")
    await add_report(client, H(f.near), order_id, ["CBC"], critical=True)
    with pytest.raises(DBAPIError):                         # set one without the other
        async with db_session.begin_nested():
            await db_session.execute(text("UPDATE critical_alerts SET seen_in_app_at = now() WHERE order_id = :o"),
                                     {"o": order_id})
    async with db_session.begin_nested():                   # legal: both, once, from NULL
        await db_session.execute(text("UPDATE critical_alerts SET seen_in_app_at = now(), seen_in_app_by = 'a' "
                                      "WHERE order_id = :o"), {"o": order_id})
    for sql in ("UPDATE critical_alerts SET seen_in_app_by = 'b' WHERE order_id = :o",
                "UPDATE critical_alerts SET seen_in_app_at = now() + interval '1 hour' WHERE order_id = :o",
                "UPDATE critical_alerts SET seen_in_app_at = NULL, seen_in_app_by = NULL WHERE order_id = :o"):
        with pytest.raises(DBAPIError):
            async with db_session.begin_nested():
                await db_session.execute(text(sql), {"o": order_id})


async def test_the_role_and_kind_check_on_critical_alerts_is_validated(owner_conn):
    """Data M-5: a real check (validated), not one that bites only the next update of an old row."""
    assert (await owner_conn.execute(text(
        "SELECT convalidated FROM pg_constraint WHERE conname = 'ck_critical_alerts_role_kind'"))).scalar_one() is True


# =========================================================================== automated security review of round 2


@pytest.mark.parametrize("name", ["Lab 1800,123,4567", "Lab 1800&123&4567", "Lab 1800'123'4567",
                                  "Lab 1800 123 4567", "Lab 98765 43210", "Ring 080 4567 8901 Labs",
                                  "Lab 18001234567", "Lab 1860.500.1234"])
def test_a_name_with_more_than_six_digits_in_total_is_never_texted(name):
    """S-1 (security M-3 not closed): the digit count is TOTAL, whatever separates the groups."""
    from app.messaging import templates
    assert templates.safe_name(name) is None, name


def test_a_name_with_a_few_digits_is_still_texted():
    from app.messaging import templates
    assert templates.safe_name("Lab 24x7 Unit 2") == "Lab 24x7 Unit 2"


async def _set_current(owner_conn, fingerprint, kind):
    """S-2: the owner marks ONE fingerprint per key kind as current (what register-key-fingerprints does)."""
    await owner_conn.execute(text("INSERT INTO key_fingerprints (fingerprint, key_kind) VALUES (:f, :k) "
                                  "ON CONFLICT DO NOTHING"), {"f": fingerprint, "k": kind})
    await owner_conn.execute(text("UPDATE key_fingerprints SET is_current = (fingerprint = :f) WHERE key_kind = :k"),
                             {"f": fingerprint, "k": kind})


async def test_a_protected_value_moves_only_to_the_current_key_and_then_stays(client, make_member_key, owner_conn,
                                                                            db_session):
    """S-2 (security M-1 not closed): a compromised service role cannot bounce a row between a retired and the current
    key to swap in another row's phone. Only a move FROM a non-current TO the current fingerprint is a rotation; a row
    on the current key keeps its digest, ciphertext and fingerprints until the next rotation."""
    from app.security import contacts
    f, mid = await _sent_text(client, make_member_key, owner_conn)
    p = contacts.protect_phone(VICTIM)
    other = contacts.protect_phone("+919812378199")
    hf, ef = contacts.current_fingerprints()
    hold = (await owner_conn.execute(text(
        "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
        "enc_key_fp, held_on) VALUES (:s, :d, :e, :m, :h, 'kf_retired00000', current_date - 1) RETURNING id"),
        {"s": f.app.member_id, "d": p.digest, "e": p.encrypted, "m": p.mask, "h": hf})).scalar_one()
    await owner_conn.execute(text("INSERT INTO key_fingerprints (fingerprint, key_kind) VALUES "
                                  "('kf_retired00000', 'ENCRYPTION'), ('kf_retired00001', 'HMAC')"))
    await _set_current(owner_conn, ef, "ENCRYPTION")
    await _set_current(owner_conn, hf, "HMAC")
    hold_sql = "UPDATE phone_text_holds SET phone_encrypted = :e, enc_key_fp = :fp WHERE id = :i"
    text_sql = ("UPDATE outgoing_messages SET destination_digest = :d, destination_encrypted = :e, hmac_key_fp = :fp "
                "WHERE id = :i")
    refused = (
        (hold_sql, {"e": other.encrypted, "fp": "kf_retired00001", "i": hold}),   # to a registered, retired fingerprint
        (text_sql, {"d": other.digest, "e": other.encrypted, "fp": "kf_retired00001", "i": mid}),  # current → retired
    )
    for sql, params in refused:
        with pytest.raises(DBAPIError):
            async with db_session.begin_nested():
                await db_session.execute(text(sql), params)
    async with db_session.begin_nested():                       # the rotation path: retired → current
        await db_session.execute(text(hold_sql), {"e": p.encrypted, "fp": ef, "i": hold})
    for sql, params in ((hold_sql, {"e": other.encrypted, "fp": "kf_retired00000", "i": hold}),   # back again
                        ("UPDATE phone_text_holds SET phone_encrypted = :e WHERE id = :i",       # frozen on current
                         {"e": other.encrypted, "i": hold})):
        with pytest.raises(DBAPIError):
            async with db_session.begin_nested():
                await db_session.execute(text(sql), params)


async def test_register_key_fingerprints_marks_exactly_one_current_key_per_kind(client, operator_key, member_key,
                                                                               owner_conn):
    """S-2: the owner's CLI sets which fingerprint is current; the previous keys are registered as not current, and the
    database holds one current fingerprint per kind."""
    from app.security import crypto
    from tests.test_rotation import _new_keys, _register
    keys = _register(_new_keys())
    rows = dict((await owner_conn.execute(text(
        "SELECT key_kind, fingerprint FROM key_fingerprints WHERE is_current"))).all())
    assert rows == {"HMAC": crypto.key_fingerprint(keys["PII_HMAC_KEY"]),
                    "ENCRYPTION": crypto.key_fingerprint(keys["PII_ENCRYPTION_KEY"])}, rows
    assert await count(owner_conn, "SELECT count(*) FROM key_fingerprints WHERE NOT is_current") == 2
    with pytest.raises(DBAPIError):
        await owner_conn.execute(text("UPDATE key_fingerprints SET is_current = true"))
