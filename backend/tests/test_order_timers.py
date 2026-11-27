"""Plan 04A task 6: order timers (design §4.3: reminder after 24 h, EXPIRED after 7 days, SENT not accepted after 24 h —
configuration, not code), run by the worker on the DATABASE clock, idempotent; and the purge of message bodies that
carried a live link, code or OTP (carry-forward)."""

import typing

from sqlalchemy import text

from tests.orders_helpers import H, body, count, key_headers, messages_to, place, world


async def age(owner_conn, order_id, hours):
    """The controllable clock: move the order's last status change into the past (the database compares with now())."""
    await owner_conn.execute(text("UPDATE orders SET status_changed_at = now() - make_interval(hours => :h) "
                                  "WHERE id = :o"), {"h": hours, "o": order_id})


async def sweep():
    from app.orders.timers import sweep as run_sweep
    return await run_sweep()


async def test_reminder_once_per_wait_then_expiry(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300301"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    assert (await sweep())["reminded"] == 0                       # not yet due
    await age(owner_conn, o["id"], 25)
    assert (await sweep())["reminded"] == 1
    assert (await sweep())["reminded"] == 0                       # once per wait, however often the worker runs
    templates = [t for t, _b in await messages_to(phone)]
    assert templates == ["ORDER_LINK", "ORDER_REMINDER"]
    row = (await owner_conn.execute(text("SELECT status, attention, reminded_at IS NOT NULL AS reminded FROM orders "
                                         "WHERE id = :o"), {"o": o["id"]})).one()
    assert tuple(row) == ("AWAITING_PATIENT_CHOICE", "AWAITING_PATIENT_TOO_LONG", True)
    listed = (await client.get("/api/v1/orders", params={"attention": "true"}, headers=H(w.clinic))).json()
    assert [i["id"] for i in listed["items"]] == [o["id"]]       # the note to the clinic
    await age(owner_conn, o["id"], 169)
    result = await sweep()
    assert result["expired"] == 1 and result["reminded"] == 0
    assert (await sweep())["expired"] == 0
    events = (await owner_conn.execute(text("SELECT seq, kind, to_status, reason, door FROM order_events "
                                            "WHERE order_id = :o ORDER BY seq"), {"o": o["id"]})).all()
    assert [tuple(e) for e in events] == [(1, "STATUS_CHANGED", "AWAITING_PATIENT_CHOICE", None, "API"),
                                          (2, "REMINDER_SENT", "AWAITING_PATIENT_CHOICE", None, "SYSTEM"),
                                          (3, "STATUS_CHANGED", "EXPIRED", "NO_CHOICE_IN_TIME", "SYSTEM")]
    assert [t for t, _b in await messages_to(phone)][-1] == "ORDER_EXPIRED"


async def test_the_wait_restarts_when_the_status_changes(client, make_member_key, owner_conn):
    """A decline puts the order back to the patient: a new wait, a new reminder."""
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                        phone="+919812300311"))
    await client.post(f"/api/v1/lab/orders/{o['id']}/decline", json={"reason": "OTHER"}, headers=H(w.near))
    assert (await sweep())["reminded"] == 0
    await age(owner_conn, o["id"], 30)
    assert (await sweep())["reminded"] == 1


async def test_sent_but_not_accepted_alerts_clinic_and_patient_once(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300321"
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone))
    await age(owner_conn, o["id"], 23)
    assert (await sweep())["not_accepted"] == 0
    await age(owner_conn, o["id"], 25)
    assert (await sweep())["not_accepted"] == 1
    assert (await sweep())["not_accepted"] == 0
    row = (await owner_conn.execute(text("SELECT status, attention, lab_member_id FROM orders WHERE id = :o"),
                                    {"o": o["id"]})).one()
    assert tuple(row) == ("SENT", "NOT_ACCEPTED_IN_TIME", w.near.member_id)  # still at the lab: it may still accept
    template, text_ = (await messages_to(phone))[-1]
    assert template == "ORDER_CHOOSE_AGAIN" and "has not accepted your lab order yet" in text_
    event = (await owner_conn.execute(text("SELECT kind, lab_member_id FROM order_events WHERE order_id = :o "
                                           "ORDER BY seq DESC LIMIT 1"), {"o": o["id"]})).one()
    assert tuple(event) == ("NOT_ACCEPTED_ALERT", w.near.member_id)
    # Accepting clears the flag; a SENT order never expires by itself.
    await client.post(f"/api/v1/lab/orders/{o['id']}/accept", headers=H(w.near))
    assert (await owner_conn.execute(text("SELECT attention FROM orders WHERE id = :o"), {"o": o["id"]}))\
        .scalar_one() is None


async def test_timers_are_configuration(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ORDER_REMINDER_AFTER_HOURS", 1)
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone="+919812300331"))
    await age(owner_conn, o["id"], 2)
    assert (await sweep())["reminded"] == 1


async def test_secret_bodies_are_redacted_after_the_retention_time(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300341"
    await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    await messages_to(phone)
    assert (await sweep())["redacted"] == 0
    # Plan 05 review round 2 (H-5): a sent text keeps its creation time for good — the owner pauses the legal-change
    # trigger for this one statement only (like move_holds_back / move_alert_clock).
    await owner_conn.execute(text("ALTER TABLE outgoing_messages DISABLE TRIGGER trg_outgoing_messages_legal"))
    try:
        await owner_conn.execute(text("UPDATE outgoing_messages SET created_at = now() - interval '25 hours' "
                                      "WHERE id = (SELECT id FROM outgoing_messages ORDER BY created_at LIMIT 1)"))
    finally:
        await owner_conn.execute(text("ALTER TABLE outgoing_messages ENABLE TRIGGER trg_outgoing_messages_legal"))
    assert (await sweep())["redacted"] == 1
    bodies = await messages_to(phone)
    assert "onp_" not in bodies[0][1] and "redacted" in bodies[0][1]
    assert "onp_" in bodies[1][1]          # the recent one is still readable in the local inbox
    assert await count(owner_conn, "SELECT count(*) FROM outgoing_messages WHERE redacted_at IS NOT NULL") == 1


async def test_a_real_provider_never_keeps_a_secret_body(client, member_key, owner_conn, monkeypatch):
    """Before MESSAGING_PROVIDER leaves "capture": any other adapter's copy is redacted right after sending."""
    from app.messaging import service as messaging

    class FakeSms:
        name = "fake-sms"
        sent: typing.ClassVar[list] = []

        async def send(self, message, destination, body_):
            self.sent.append(body_)

    monkeypatch.setattr(messaging, "get_adapter", lambda: FakeSms())
    from tests.test_people import PHONE, latest_message_body, make_user
    await make_user(member_key.member_id)
    await client.post("/api/v1/auth/otp/request", json={"phone": PHONE})
    stored = await latest_message_body(PHONE)
    assert FakeSms.sent and "code is" in FakeSms.sent[-1]  # the provider got the real text …
    assert "redacted" in stored                              # … the database keeps only the marker
