"""Web code review round 3 — the backend items (coordinator rulings AA-8, AA-9; SEC3-3, SEC3-4, API3-3, API3-5, API3-7).

* AA-8 / SEC3-3: ``renew`` (the patient's own earlier link) never draws on the per-(sender, clinic, phone) India-day
  bucket — only the per-order limits; ``find`` keeps every limit.
* AA-8 / SEC3-4 / API3-7: the operator's text-status page counts self links per (sender, CLINIC, India day) with how
  many came through FIND, FIND per LAB, and the phones swept across senders (mask only).
* API3-3: an IN_TESTING order whose every report was withdrawn carries its results summary (the clinic's page offers
  the RESULT link the route sends then).
* AA-9 / API3-5: the path-form POST token routes are retired (405 ``ROUTE_RETIRED``; the token is not used up).

Each test names the code change ("mutation") it kills."""

from __future__ import annotations

from sqlalchemy import text

from tests.orders_helpers import body, key_headers, latest_link, place, world
from tests.results_helpers import H, add_report, at_sample
from tests.test_web_self_link_base import new_link_texts, self_links
from tests.test_web_self_link_find import find, ref_of
from tests.test_web_self_link_renew import expire_links, renew


async def _orders_on(client, w, phone: str, n: int, headers=None, payload=None) -> list[str]:
    return [(await place(client, headers or key_headers(w.clinic), payload or body(w.doctor_id, phone=phone)))["id"]
            for _ in range(n)]


# ============================================================================================ AA-8 (SEC3-3)
async def test_renew_is_not_blocked_by_find_using_the_sender_bucket(client, make_member_key, owner_conn):
    """Four ``find`` calls on four orders of one sender fill that sender's day bucket for the phone; the patient's own
    "Text me a new link" (``renew``, holding the fifth order's expired link) still gets a link, recorded as RENEW.
    *Kills:* renew checked against the sender bucket (SEC3-3: anyone holding references could block the patient)."""
    phone = "+919812370101"
    w = await world(client, make_member_key, owner_conn)
    found = await _orders_on(client, w, phone, 4)
    [mine] = await _orders_on(client, w, phone, 1)
    old = await latest_link(phone)                              # the fifth order's own link, texted at placement
    for order_id in found:
        await find(client, phone, ref_of(order_id))
    assert [await self_links(owner_conn, o) for o in found] == [1, 1, 1, 1]
    await expire_links(owner_conn, mine)
    await renew(client, old)
    assert await self_links(owner_conn, mine) == 1
    assert len(await new_link_texts(phone)) == 5
    via = (await owner_conn.execute(text("SELECT self_via FROM patient_links WHERE order_id = :o AND "
                                         "requested_by_patient"), {"o": mine})).scalar_one()
    assert via == "RENEW"


async def test_find_still_keeps_the_sender_bucket_and_renews_never_count_in_it(client, make_member_key, owner_conn):
    """Guard: a renew on one order does not use the bucket, and ``find`` still stops at 4 for the sender and phone.
    *Kills:* the bucket dropped for FIND too; renews counted in the bucket (they would block a later ``find``)."""
    phone = "+919812370111"
    w = await world(client, make_member_key, owner_conn)
    [renewed] = await _orders_on(client, w, phone, 1)
    old = await latest_link(phone)
    await expire_links(owner_conn, renewed)
    await renew(client, old)
    assert await self_links(owner_conn, renewed) == 1
    orders = await _orders_on(client, w, phone, 5)
    for order_id in orders:
        await find(client, phone, ref_of(order_id))
    assert [await self_links(owner_conn, o) for o in orders] == [1, 1, 1, 1, 0]


async def test_self_link_records_its_door_and_the_orders_lab(client, make_member_key, owner_conn):
    """The link row and the audit row name the door (FIND) and the order's lab at that moment (ids only). *Kills:* a
    row without the lab (a lab's sweep invisible), the audit without it."""
    phone = "+919812370121"
    w = await world(client, make_member_key, owner_conn)
    order = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone))
    await find(client, phone, ref_of(order["id"]))
    row = (await owner_conn.execute(text("SELECT self_via, self_lab_member_id::text FROM patient_links WHERE order_id = "
                                         ":o AND requested_by_patient"), {"o": order["id"]})).one()
    assert tuple(row) == ("FIND", str(w.near.member_id))
    detail = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = "
                                            "'order.link_self_requested' AND subject_id = :o"), {"o": order["id"]})
              ).scalar_one()
    assert detail["via"] == "FIND" and detail["lab_member_id"] == str(w.near.member_id)


async def test_the_database_refuses_a_door_on_a_link_the_patient_did_not_ask_for(client, make_member_key, owner_conn,
                                                                                  db_session):
    """``self_via`` / ``self_lab_member_id`` only on a self-requested link — as the service role; two CHECKs, created
    VALID (DONT-DO #65)."""
    import pytest
    from sqlalchemy.exc import DBAPIError
    phone = "+919812370131"
    w = await world(client, make_member_key, owner_conn)
    [order_id] = await _orders_on(client, w, phone, 1)
    for sql, rule in (("UPDATE patient_links SET self_via = 'FIND' WHERE order_id = :o", "ck_patient_links_self_via"),
                      ("UPDATE patient_links SET self_lab_member_id = :lab WHERE order_id = :o",
                       "ck_patient_links_self_lab")):
        nested = await db_session.begin_nested()
        with pytest.raises(DBAPIError, match=rule):
            await db_session.execute(text(sql), {"o": order_id, "lab": str(w.near.member_id)})
        await nested.rollback()
    valid = (await owner_conn.execute(text("SELECT bool_and(convalidated) FROM pg_constraint WHERE conname IN "
                                           "('ck_patient_links_self_via', 'ck_patient_links_self_lab')"))).scalar_one()
    assert valid is True


# ============================================================================================ AA-8 (SEC3-4, API3-7)
async def _two_clinics(client, make_member_key, owner_conn):
    from tests.test_lab_list import approved_clinic
    from tests.test_shortlist import add_doctor
    w = await world(client, make_member_key, owner_conn)
    clinic_b = await approved_clinic(make_member_key, owner_conn, "Clinic B R3 - TEST ONLY")
    doctor_b = await add_doctor(owner_conn, clinic_b.member_id, registration="KA/R3/B")
    return w, clinic_b, doctor_b


async def _status(client, operator_key) -> dict:
    from tests.test_web_operator_views import op
    r = await client.get("/api/v1/admin/texts/phone-status", headers=op(operator_key))
    assert r.status_code == 200, r.text
    return r.json()


async def _today(owner_conn) -> str:
    return (await owner_conn.execute(text("SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date::text"))).scalar_one()


async def test_operator_sees_a_phone_swept_across_senders(client, make_member_key, owner_conn, operator_key):
    """Three self links from clinic A's orders and two from clinic B's on one phone (each under its sender's budget of
    4): the phone shows up once — its MASK, 5 links, 2 senders — and a phone with only 2 links does not. *Kills:* counts
    per sender only (a sweep across senders invisible); the full number or digest shown."""
    from tests.test_web_operator_views import _cli
    phone = "+919812370201"
    w, clinic_b, doctor_b = await _two_clinics(client, make_member_key, owner_conn)
    a_orders = await _orders_on(client, w, phone, 3)
    for order_id in a_orders:
        await find(client, phone, ref_of(order_id))
    for _ in range(2):
        b = await place(client, key_headers(clinic_b), body(doctor_b, phone=phone))
        await find(client, phone, ref_of(b["id"]))
    for order_id in await _orders_on(client, w, "+919812370202", 2):
        await find(client, "+919812370202", ref_of(order_id))
    out = await _status(client, operator_key)
    today = await _today(owner_conn)
    mask = (await owner_conn.execute(text("SELECT phone_mask FROM orders WHERE id = :o"), {"o": a_orders[0]})
            ).scalar_one()
    mine = [p for p in out["self_link_phones"] if p["india_day"] == today and p["phone_mask"] == mask]
    assert mine == [{"phone_mask": mask, "india_day": today, "self_links": 5, "senders": 2}]
    # The phone with 2 links (within one sender's budget) is not listed (kills a threshold of "any link").
    other = (await owner_conn.execute(text("SELECT phone_mask FROM orders WHERE phone_digest = (SELECT phone_digest FROM "
                                           "orders o JOIN patient_links pl ON pl.order_id = o.id WHERE pl.requested_by_patient "
                                           "AND o.phone_mask <> :m AND o.sender_member_id = :s ORDER BY pl.created_at DESC "
                                           "LIMIT 1) LIMIT 1"), {"m": mask, "s": str(w.clinic.member_id)})).scalar_one()
    assert other not in [p["phone_mask"] for p in out["self_link_phones"] if p["india_day"] == today]
    assert all(set(p) == {"phone_mask", "india_day", "self_links", "senders"} for p in out["self_link_phones"])
    assert "9812370201" not in str(out) and "9812370202" not in str(out)
    cli = _cli("phone-text-status")
    assert cli.returncode == 0, cli.stderr
    assert f"self links on one phone\t{mask}\t{today}\t5\tsenders 2" in cli.stdout


async def test_operator_sees_find_volume_by_lab(client, make_member_key, owner_conn, operator_key):
    """One lab, orders from two senders on three phones, ``find`` on each: one row for the lab with 3 (SEC3-4: a lab's
    sweep spread over many senders adds up); the senders' rows name their clinic and how many came through FIND
    (API3-7). *Kills:* no per-lab count; the lab taken from the order later instead of at the request."""
    w, clinic_b, doctor_b = await _two_clinics(client, make_member_key, owner_conn)
    a1 = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                         phone="+919812370211"))
    a2 = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                         phone="+919812370212"))
    b1 = await place(client, key_headers(clinic_b), body(doctor_b, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                         phone="+919812370213"))
    for order, phone in ((a1, "+919812370211"), (a2, "+919812370212"), (b1, "+919812370213")):
        await find(client, phone, ref_of(order["id"]))
    # The order later moves to another lab: the count stays with the lab that held it when the link was asked for.
    await owner_conn.execute(text("UPDATE orders SET lab_member_id = :far WHERE id = :o"),
                             {"far": str(w.far.member_id), "o": a1["id"]})
    out = await _status(client, operator_key)
    today = await _today(owner_conn)
    labs = {(x["lab_member_id"], x["india_day"]): x["found"] for x in out["self_link_labs"]}
    assert labs[(str(w.near.member_id), today)] == 3
    assert (str(w.far.member_id), today) not in labs
    senders = {(x["sender_member_id"], x["clinic_member_id"], x["india_day"]): (x["self_links"], x["found"])
               for x in out["self_links"]}
    assert senders[(str(w.clinic.member_id), str(w.clinic.member_id), today)] == (2, 2)
    assert senders[(str(clinic_b.member_id), str(clinic_b.member_id), today)] == (1, 1)


async def test_operator_self_link_rows_split_two_clinics_behind_one_ehr(client, make_member_key, owner_conn,
                                                                        operator_key):
    """API3-7: an EHR serving two clinics — the budget is per clinic, so is the row: two rows, one per clinic. *Kills:*
    the grouping by sender only."""
    from tests.test_plan05_round2 import _ehr_world
    w, clinic_b, doctor_b, ehr = await _ehr_world(client, make_member_key, owner_conn)
    ehr_h = {**H(ehr), "X-Actor-Id": "ehr-user-1"}
    for clinic, doctor, phone in ((w.clinic, w.doctor_id, "+919812370221"), (clinic_b, doctor_b, "+919812370222")):
        o = await place(client, ehr_h, {**body(doctor, phone=phone), "clinic_id": str(clinic.member_id)})
        await find(client, phone, ref_of(o["id"]))
    out = await _status(client, operator_key)
    today = await _today(owner_conn)
    rows = {(x["clinic_member_id"], x["self_links"]) for x in out["self_links"]
            if x["sender_member_id"] == str(ehr.member_id) and x["india_day"] == today}
    assert rows == {(str(w.clinic.member_id), 1), (str(clinic_b.member_id), 1)}


# ============================================================================================ API3-3
async def test_in_testing_order_carries_its_results_summary_after_every_report_was_withdrawn(client, make_member_key,
                                                                                              owner_conn):
    """The only report withdrawn: the order is back IN_TESTING, the route sends a RESULT link (``had_reports``), and the
    order's answer now carries the summary the clinic's page reads (count 1, nothing current). Before any report an
    IN_TESTING order carries none. *Kills:* a summary only in REPORT_READY/COMPLETED (the page could never offer it)."""
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone="+919812370301", status="IN_TESTING")
    clinic = key_headers(w.clinic)
    assert (await client.get(f"/api/v1/orders/{order_id}", headers=clinic)).json()["results"] is None
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{rep['id']}/withdraw",
                          json={"reason": "WRONG_PATIENT"}, headers=H(w.near))
    assert r.status_code == 200, r.text
    one = (await client.get(f"/api/v1/orders/{order_id}", headers=clinic)).json()
    assert one["status"] == "IN_TESTING"
    assert one["results"]["report_count"] == 1 and one["results"]["current_report_ids"] == []
    sent = await client.post(f"/api/v1/orders/{order_id}/resend-link", json={"purpose": "RESULT"}, headers=clinic)
    assert sent.status_code == 202, sent.text


# ============================================================================================ AA-9 (API3-5)
async def test_path_form_post_token_routes_are_retired(client, operator_key):
    """``POST /public/invites/{token}`` and ``POST /public/api-key-claims/{token}`` answer 405 ROUTE_RETIRED naming the
    body route, and use nothing up: the same invite still completes through the body route. *Kills:* the path routes
    left in place (a token in the request line reaches proxy and access logs)."""
    from tests.test_joining import LAB_JOIN, LAB_PHONE, invite_lab, latest_token
    await invite_lab(client, operator_key)
    token = await latest_token(LAB_PHONE)
    for path, payload in ((f"/api/v1/public/invites/{token}", LAB_JOIN),
                          (f"/api/v1/public/api-key-claims/{token}", {"claim": True})):
        r = await client.post(path, json=payload)
        assert r.status_code == 405, (path, r.status_code, r.text)
        assert r.json()["detail"]["code"] == "ROUTE_RETIRED", r.text
        assert ("/public/invites/complete" if "invites" in path else "/public/api-key-claims/collect") in r.text
        assert "legal_name" not in r.text and "key" not in r.json()
    done = await client.post("/api/v1/public/invites/complete", json={"token": token, "data": LAB_JOIN})
    assert done.status_code == 200, done.text
