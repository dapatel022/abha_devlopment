"""Web code review round 2 — the backend half (coordinator rulings Z-5, Z-8, Z-13; wording API2-10 / UX2-15; API2-12).

* Z-8: ONE rule for "critical result unacknowledged" — a withdrawn report's alert is not open in the clinic's list row,
  its order answer, ``/seq``, the ``critical`` filter or the counts.
* Z-5: the lab's list marks and filters critical (open alert on this lab's reports) and overdue orders with the SAME
  clauses as its counts; the lab's order answer carries the clinic's registered contact phone only while an alert is open.
* Z-13: self-requested link texts bounded across orders: 4 per (sender, clinic, phone) per India day, 6 per order for
  its lifetime; the operator sees self links per sender per India day; the audit row names the order's sender.
* API2-10 / UX2-15: the texts say only what works.
* API2-12: invite and key-claim links are texted in the fragment form; the GET-by-path token routes are retired.

Each test names the code change ("mutation") it kills."""

from __future__ import annotations

import asyncio
import re

from sqlalchemy import text

from tests.orders_helpers import B, H, body, key_headers, place, world
from tests.results_helpers import add_report, at_sample
from tests.test_web_alert_counts import sampled
from tests.test_web_self_link_base import age_self_links, new_link_texts, self_link, self_links
from tests.test_web_self_link_find import find, ref_of

LAB = "/api/v1/lab/orders"
MIDNIGHT_IST = "(date_trunc('day', now() AT TIME ZONE 'Asia/Kolkata') AT TIME ZONE 'Asia/Kolkata')"


async def _withdraw(client, w, order_id, report_id, reason="WRONG_PATIENT"):
    r = await client.post(f"{LAB}/{order_id}/reports/{report_id}/withdraw", json={"reason": reason},
                          headers=H(w.near))
    assert r.status_code == 200, r.text
    return r.json()


# ===================================================================================================== Z-8 (API2-1)
async def test_withdrawn_critical_is_not_unacknowledged_anywhere(client, make_member_key, owner_conn):
    """A critical report withdrawn as entered in error before anyone acknowledged it: the clinic's list row, the order
    answer, ``/seq``, the ``critical=true`` total and both alert counts all say "not open". *Kills:* ``_open_critical``
    counting every alert with ``acknowledged_at IS NULL`` (the copied rule)."""
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone="+919812369001")
    rep = await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    clinic = key_headers(w.clinic)

    async def everywhere() -> tuple:
        items = (await client.get("/api/v1/orders", params={"limit": 100}, headers=clinic)).json()["items"]
        [row] = [o for o in items if o["id"] == order_id]
        one = (await client.get(f"/api/v1/orders/{order_id}", headers=clinic)).json()
        seq = (await client.get(f"/api/v1/orders/{order_id}/seq", headers=clinic)).json()
        total = (await client.get("/api/v1/orders", params={"critical": "true", "limit": 1}, headers=clinic)
                 ).json()["total"]
        counts = (await client.get("/api/v1/orders/alert-counts", headers=clinic)).json()
        lab = (await client.get(f"{LAB}/alert-counts", headers=H(w.near))).json()
        return (row["critical_unacknowledged"], one["critical_unacknowledged"], seq["critical_unacknowledged"], total,
                counts["critical_unacknowledged"], lab["critical_open"])

    assert await everywhere() == (True, True, True, 1, 1, 1)
    await _withdraw(client, w, order_id, rep["id"])
    assert await everywhere() == (False, False, False, 0, 0, 0)


# ============================================================================================ Z-5 (API2-7, UX2-6/7)
async def test_lab_list_marks_and_filters_critical_and_overdue(client, make_member_key, owner_conn):
    """Each lab list row carries ``short_ref``, ``critical_open``, ``overdue`` and ``no_doctor``; ``critical=true`` and
    ``overdue=true`` list exactly those orders and their totals equal the lab's alert counts (one rule). *Kills:* a
    summary without the marks, a filter of its own drifting from the counts, an acknowledged alert still listed."""
    from tests.family_helpers import family_body, family_world, place_family
    f = await family_world(client, make_member_key, owner_conn)
    w = f
    crit = await sampled(client, w, w.doctor_id, "+919812369011")
    await add_report(client, H(w.near), crit, ["CBC"], critical=True)
    overdue = await sampled(client, w, w.doctor_id, "+919812369012")
    await owner_conn.execute(text("UPDATE orders SET stall_alerted_at = now() WHERE id = :o"), {"o": overdue})
    plain = (await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                             phone="+919812369013")))["id"]
    fam = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone="+919812369014")))["id"]

    page = (await client.get(LAB, params={"limit": 100}, headers=H(w.near))).json()["items"]
    rows = {o["id"]: o for o in page}
    assert set(rows) == {crit, overdue, plain, fam}
    for order_id, row in rows.items():
        assert row["short_ref"] == ref_of(order_id), row
        assert row["critical_open"] is (order_id == crit), row
        assert row["overdue"] is (order_id == overdue), row
        assert row["no_doctor"] is (order_id == fam), row

    counts = (await client.get(f"{LAB}/alert-counts", headers=H(w.near))).json()
    for flag, expected in (("critical", crit), ("overdue", overdue)):
        listed = (await client.get(LAB, params={flag: "true", "limit": 100}, headers=H(w.near))).json()
        assert [o["id"] for o in listed["items"]] == [expected], flag
        assert listed["total"] == counts[f"{flag}_open" if flag == "critical" else flag] == 1, flag
    # the doctor acknowledges: the critical filter is empty, as the count is
    r = await client.post(f"/api/v1/orders/{crit}/critical-alerts/acknowledge", headers=key_headers(w.clinic))
    assert r.status_code == 200, r.text
    listed = (await client.get(LAB, params={"critical": "true"}, headers=H(w.near))).json()
    assert listed["total"] == 0 == (await client.get(f"{LAB}/alert-counts", headers=H(w.near))).json()["critical_open"]
    assert (await client.get(LAB, params={"critical": "false", "limit": 100}, headers=H(w.near))).json()["total"] == 4


async def test_clinic_phone_only_while_an_alert_is_open(client, make_member_key, owner_conn):
    """The lab's order answer carries the CLINIC's registered contact phone while a critical alert on it is open — null
    before, after the acknowledgement and for a withdrawn report's alert; never the doctor's personal phone. *Kills:*
    a phone shown always, kept after the acknowledgement, or taken from the doctor's login."""
    from tests.test_plan04b_round2 import _set_contact_phone
    from tests.test_shortlist import doctor_session
    w = await world(client, make_member_key, owner_conn)
    clinic_phone = "+919812369101"
    await _set_contact_phone(owner_conn, w.clinic.member_id, clinic_phone)
    doctor_id, session = await doctor_session(client, owner_conn, w.clinic.member_id, "9000086201", "KA/R2/1")
    order_id = await sampled(client, w, doctor_id, "+919812369102")

    async def view():
        r = await client.get(f"{LAB}/{order_id}", headers=H(w.near))
        assert r.status_code == 200, r.text
        assert "9000086201" not in r.text           # the doctor's own login phone, never
        return r.json()

    before = await view()
    assert "clinic_phone" in before and before["clinic_phone"] is None
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    assert (await view())["clinic_phone"] == clinic_phone
    r = await client.post(f"/api/v1/orders/{order_id}/critical-alerts/acknowledge", headers=B(session))
    assert r.status_code == 200, r.text
    assert (await view())["clinic_phone"] is None
    # a second order: its critical report withdrawn before anyone acknowledged — the alert is not open
    other = await sampled(client, w, doctor_id, "+919812369103")
    rep = await add_report(client, H(w.near), other, ["CBC"], critical=True)
    assert (await client.get(f"{LAB}/{other}", headers=H(w.near))).json()["clinic_phone"] == clinic_phone
    after = await _withdraw(client, w, other, rep["id"])
    assert after["clinic_phone"] is None
    assert (await client.get(f"{LAB}/{other}", headers=H(w.near))).json()["clinic_phone"] is None


async def test_clinic_phone_follows_this_labs_alerts_only(client, make_member_key, owner_conn):
    """The phone follows an open alert on THIS lab's reports (the rule of the lab's count and filter), not any lab's.
    The state — an open alert from the near lab's report on an order now at the mid lab — is CONSTRUCTED by moving the
    order's lab in the database (no API path is known to reach it: an order leaves a lab only after that lab's reports
    are withdrawn, whose alerts are closed); it pins the scope. *Kills:* ``critical.open_clause()`` (any lab's alert)."""
    from tests.test_plan04b_round2 import _set_contact_phone
    w = await world(client, make_member_key, owner_conn)
    await _set_contact_phone(owner_conn, w.clinic.member_id, "+919812369111")
    order_id = await sampled(client, w, w.doctor_id, "+919812369112")
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    assert (await client.get(f"{LAB}/{order_id}", headers=H(w.near))).json()["clinic_phone"] == "+919812369111"
    await owner_conn.execute(text("UPDATE orders SET lab_member_id = :m WHERE id = :o"),
                             {"m": w.mid.member_id, "o": order_id})
    r = await client.get(f"{LAB}/{order_id}", headers=H(w.mid))
    assert r.status_code == 200, r.text
    assert r.json()["clinic_phone"] is None


# ===================================================================================================== Z-13 (SEC2-1)
async def _orders_on(client, w, phone: str, n: int, headers=None, payload=None) -> list[str]:
    return [(await place(client, headers or key_headers(w.clinic), payload or body(w.doctor_id, phone=phone)))["id"]
            for _ in range(n)]


async def test_find_texts_one_phone_at_most_4_a_day_across_one_senders_orders(client, make_member_key, owner_conn):
    """One sender, six orders on one phone, ``find`` on each: four ``PATIENT_NEW_LINK`` texts, the rest nothing — every
    answer the same 202; the same sender's order to ANOTHER phone still gets its link. *Kills:* per-order limits only;
    a budget per sender that ignores the phone."""
    phone = "+919812369201"
    w = await world(client, make_member_key, owner_conn)
    orders = await _orders_on(client, w, phone, 6)
    for order_id in orders:
        await find(client, phone, ref_of(order_id))
    assert len(await new_link_texts(phone)) == 4
    assert [await self_links(owner_conn, o) for o in orders] == [1, 1, 1, 1, 0, 0]
    [elsewhere] = await _orders_on(client, w, "+919812369202", 1)
    await find(client, "+919812369202", ref_of(elsewhere))
    assert len(await new_link_texts("+919812369202")) == 1


async def test_find_on_another_senders_order_is_not_blocked_by_the_first_senders_budget(client, make_member_key,
                                                                                         owner_conn):
    """Clinic A used up its 4 on a phone: clinic B's order, an EHR's order for clinic A, and the same EHR's order for
    clinic B on that phone each still get their link (DONT-DO #62; H-1: two clinics behind one EHR are two buckets).
    *Kills:* a phone-keyed counter; a counter per sender that ignores the clinic."""
    from tests.test_plan05_round2 import _ehr_world
    phone = "+919812369211"
    w, clinic_b, doctor_b, ehr = await _ehr_world(client, make_member_key, owner_conn)
    for order_id in await _orders_on(client, w, phone, 5):
        await find(client, phone, ref_of(order_id))
    assert len(await new_link_texts(phone)) == 4
    ehr_h = {**H(ehr), "X-Actor-Id": "ehr-user-1"}
    b_own = await place(client, key_headers(clinic_b), body(doctor_b, phone=phone))
    ehr_a = await _orders_on(client, w, phone, 5, ehr_h, {**body(w.doctor_id, phone=phone),
                                                          "clinic_id": str(w.clinic.member_id)})
    ehr_b = await place(client, ehr_h, {**body(doctor_b, phone=phone), "clinic_id": str(clinic_b.member_id)})
    await find(client, phone, ref_of(b_own["id"]))
    assert len(await new_link_texts(phone)) == 5
    for order_id in ehr_a:                                  # the EHR for clinic A: its own 4
        await find(client, phone, ref_of(order_id))
    assert len(await new_link_texts(phone)) == 9
    await find(client, phone, ref_of(ehr_b["id"]))          # the same EHR for clinic B: not blocked by clinic A's
    assert len(await new_link_texts(phone)) == 10


async def test_sender_phone_budget_is_per_india_day(client, make_member_key, owner_conn):
    """The budget is the India day on the database clock (DONT-DO #64): four links 1 minute before India midnight are
    YESTERDAY's — a fifth order's link goes; moved to 1 minute after midnight they are TODAY's — refused. *Kills:* a
    rolling 24 hours; a UTC day."""
    phone = "+919812369221"
    w = await world(client, make_member_key, owner_conn)
    orders = await _orders_on(client, w, phone, 6)
    for order_id in orders[:5]:
        await find(client, phone, ref_of(order_id))
    assert [await self_links(owner_conn, o) for o in orders] == [1, 1, 1, 1, 0, 0]
    await owner_conn.execute(text(f"UPDATE patient_links SET created_at = {MIDNIGHT_IST} - interval '1 minute' "
                                  "WHERE order_id = ANY(:o) AND requested_by_patient"), {"o": orders[:4]})
    await find(client, phone, ref_of(orders[4]))
    assert await self_links(owner_conn, orders[4]) == 1
    usable = (await owner_conn.execute(text(f"SELECT {MIDNIGHT_IST} + interval '1 minute' < now() - interval "
                                            "'11 minutes'"))).scalar_one()
    if usable:
        await owner_conn.execute(text(f"UPDATE patient_links SET created_at = {MIDNIGHT_IST} + interval '1 minute' "
                                      "WHERE order_id = ANY(:o) AND requested_by_patient"), {"o": orders[:4]})
        await find(client, phone, ref_of(orders[5]))
        assert await self_links(owner_conn, orders[5]) == 0


async def test_self_links_per_order_lifetime_cap(client, make_member_key, owner_conn):
    """At most 6 self links per order over its lifetime, whatever the days: the 7th, on a new India day, sends nothing.
    *Kills:* the daily counters alone (a 90-day results window farmed every day)."""
    phone = "+919812369231"
    w = await world(client, make_member_key, owner_conn)
    [order_id] = await _orders_on(client, w, phone, 1)
    for _ in range(6):
        assert await self_link(order_id)
        await age_self_links(owner_conn, order_id, 25 * 60)          # every earlier link on an earlier India day
    assert not await self_link(order_id)
    assert await self_links(owner_conn, order_id) == 6
    assert len(await new_link_texts(phone)) == 6


async def test_concurrent_self_links_cannot_both_pass_the_sender_budget(client, make_member_key, owner_conn,
                                                                        monkeypatch):
    """Two presses on two orders of one sender and phone at the same moment, with one link left in the budget: one
    link, not two (an advisory lock per (sender, clinic, phone)). *Kills:* the count without the lock."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "PATIENT_SELF_LINKS_PER_SENDER_PHONE_PER_INDIA_DAY", 1)
    phone = "+919812369241"
    w = await world(client, make_member_key, owner_conn)
    a, b = await _orders_on(client, w, phone, 2)
    for _ in range(3):
        sent = await asyncio.gather(self_link(a), self_link(b))
        assert sorted(sent) == [False, True], sent
        await owner_conn.execute(text("DELETE FROM patient_links WHERE order_id = ANY(:o) AND requested_by_patient"),
                                 {"o": [a, b]})


async def test_self_link_audit_names_the_orders_sender(client, make_member_key, owner_conn):
    """The audit row of a self link names the order's sender and clinic (ids only). *Kills:* an anonymous row."""
    phone = "+919812369251"
    w = await world(client, make_member_key, owner_conn)
    [order_id] = await _orders_on(client, w, phone, 1)
    await find(client, phone, ref_of(order_id))
    detail = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = "
                                            "'order.link_self_requested' AND subject_id = :o"), {"o": order_id})
              ).scalar_one()
    assert detail == {"order_id": order_id, "purpose": "CHOICE", "via": "FIND",
                      "sender_member_id": str(w.clinic.member_id), "clinic_member_id": str(w.clinic.member_id)}
    # Round 3 (AA-8): the order's lab is named when it has one (none chosen here; the audit leaves out empty fields —
    # test_web_r3_backend.test_self_link_records_its_door_and_the_orders_lab names it).


async def test_operator_text_status_counts_self_links_per_sender_per_india_day(client, make_member_key, owner_conn,
                                                                               operator_key):
    """``GET /admin/texts/phone-status`` gains ``self_links``: counts per (sender, India day) — no phone digest, no
    order — and the CLI prints the same rows. *Kills:* a sender farming ``find`` invisible to the operator."""
    from tests.test_lab_list import approved_clinic
    from tests.test_shortlist import add_doctor
    from tests.test_web_operator_views import _cli, op
    w = await world(client, make_member_key, owner_conn)
    clinic_b = await approved_clinic(make_member_key, owner_conn, "Clinic B - TEST ONLY")
    doctor_b = await add_doctor(owner_conn, clinic_b.member_id, registration="KA/R2/B")
    for order_id in await _orders_on(client, w, "+919812369261", 2):
        await find(client, "+919812369261", ref_of(order_id))
    b = await place(client, key_headers(clinic_b), body(doctor_b, phone="+919812369262"))
    await find(client, "+919812369262", ref_of(b["id"]))
    today = (await owner_conn.execute(text("SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date::text"))).scalar_one()
    r = await client.get("/api/v1/admin/texts/phone-status", headers=op(operator_key))
    assert r.status_code == 200, r.text
    rows = r.json()["self_links"]
    assert {(x["sender_member_id"], x["india_day"], x["self_links"]) for x in rows} == {
        (str(w.clinic.member_id), today, 2), (str(clinic_b.member_id), today, 1)}
    # Round 3 (API3-7, AA-8): per clinic too, and how many came through FIND — still counts and ids only.
    assert all(set(x) == {"sender_member_id", "clinic_member_id", "india_day", "self_links", "found"} for x in rows)
    cli = _cli("phone-text-status")
    assert cli.returncode == 0, cli.stderr
    assert f"self links\tsender {w.clinic.member_id}\t{today}\t2" in cli.stdout


# ======================================================================================= wording (API2-10, UX2-15)
async def test_patient_new_link_says_the_link_can_still_be_used(client, make_member_key, owner_conn):
    """UX2-15: the text never tells a person who did not ask to ignore their only working link. *Kills:* the old
    "ignore this message" sentence (DONT-DO #70)."""
    phone = "+919812369301"
    w = await world(client, make_member_key, owner_conn)
    [order_id] = await _orders_on(client, w, phone, 1)
    await find(client, phone, ref_of(order_id))
    [sent] = await new_link_texts(phone)
    assert sent.endswith("If you did not ask for it, you can still use this link; your earlier link no longer works. "
                         "Never share it."), sent
    assert "ignore" not in sent.lower()


def test_summary_texts_never_send_the_reader_to_a_button_they_may_not_reach():
    """API2-10: a text cannot rely on the order page (it opens only through the link the reader may have lost; a live
    page has no such button). The summary names who sends a new link; the page itself still names its button.
    *Kills:* the button instruction left in the texts."""
    from app.messaging import templates
    for o in (templates.Orderer(doctor="Dr. Rao"), templates.Orderer(app="Family App"),
              templates.Orderer(app="Family App", relative=True)):
        for kind in ("choose", "not_accepted", "results", "results_partial"):
            line = templates.summary_line(kind, "ABCD-EFGH", o, "City Lab", live_link=False)
            assert templates.SELF_SERVICE_BUTTON not in line and "order page" not in line, (kind, line)
            assert "for a new" in line or "to get a new" in line, (kind, line)
        assert templates.SELF_SERVICE_BUTTON in templates.get_new_link(o)        # the page's sentence keeps it


# ====================================================================================================== API2-12
async def test_invite_and_key_claim_texts_carry_the_token_in_the_fragment(client, operator_key):
    """``/join#oni_…`` and ``/claim-key#oni_…``: the token never reaches a server or a proxy log in a request line.
    *Kills:* the path form ``/join/<token>``."""
    from tests.test_joining import LAB_PHONE, invite_lab
    from tests.test_people import latest_message_body
    from tests.test_plan02_round2 import approved_app_with_contact
    await invite_lab(client, operator_key)
    invite = await latest_message_body(LAB_PHONE)
    assert re.search(r"/join#oni_[A-Za-z0-9_-]{20,}", invite) and "/join/" not in invite, invite
    member_id = await approved_app_with_contact(client, operator_key, "9000086301")
    r = await client.post(f"/api/v1/admin/members/{member_id}/api-keys", json={"name": "r2 fragment"},
                          headers={"X-API-Key": operator_key.raw, "X-Actor-Id": "ops:r2"})
    assert r.status_code == 201, r.text
    claim = await latest_message_body("+919000086301")
    assert re.search(r"/claim-key#oni_[A-Za-z0-9_-]{20,}", claim) and "/claim-key/" not in claim, claim


async def test_get_by_path_token_routes_are_retired(client, operator_key):
    """``GET /public/invites/{token}`` and ``GET /public/api-key-claims/{token}`` no longer answer with the invite; the
    body routes still do (the retired GET used nothing up). *Kills:* the GET routes left in place."""
    from app.main import create_app
    from tests.abdm_helpers import all_routes
    from tests.test_joining import LAB_PHONE, invite_lab, latest_token
    await invite_lab(client, operator_key)
    token = await latest_token(LAB_PHONE)
    for path in (f"/api/v1/public/invites/{token}", f"/api/v1/public/api-key-claims/{token}"):
        r = await client.get(path)
        assert r.status_code == 405, (path, r.status_code)       # the path answers only its retired POST (API3-5)
        assert "legal_name" not in r.text and "destination_mask" not in r.text
    peek = await client.post("/api/v1/public/invites/peek", json={"token": token})
    assert peek.status_code == 200 and peek.json()["purpose"] == "MEMBER_JOIN"
    gets = {r.path for r in all_routes(create_app()) if "GET" in (getattr(r, "methods", None) or ())}
    assert "/api/v1/public/invites/{token}" not in gets and "/api/v1/public/api-key-claims/{token}" not in gets
