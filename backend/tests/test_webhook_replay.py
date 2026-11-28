"""Plan 07 Task 10 (carry-forward from plan 04A rounds 2/3): a member re-queues its own permanently FAILED webhook
deliveries — one, or up to 200 at once — at most WEBHOOK_MAX_REPLAYS times each, audited (P7-25)."""

from __future__ import annotations

import json
import uuid

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.orders_helpers import B, H, approved_app, authorise, body, key_headers, place, staff_session, world
from tests.results_helpers import lab_staff
from tests.test_webhooks import Receiver, drain, new_secret, set_webhook, verify

BASE = "/api/v1/members/me/webhook-deliveries"


async def _ehr_world(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    await authorise(owner_conn, w.clinic.member_id, ehr.member_id)
    return w, ehr


async def _order(client, w, ehr, phone="+919812309901"):
    return await place(client, key_headers(ehr), {**body(w.doctor_id, phone=phone),
                                                  "clinic_id": str(w.clinic.member_id)})


async def _rows(owner_conn, member_id) -> list:
    return (await owner_conn.execute(text(
        "SELECT id, status::text AS status, attempts, replay_count, last_error, last_status_code FROM "
        "webhook_deliveries WHERE member_id = :m ORDER BY seq"), {"m": member_id})).all()


async def _until_failed(owner_conn, member_id, rounds: int = 4):
    for _ in range(rounds):
        await drain(0.6)
        await owner_conn.execute(text("UPDATE webhook_deliveries SET available_at = now() WHERE member_id = :m AND "
                                      "status = 'PENDING'"), {"m": member_id})


async def _fail(owner_conn, delivery_id):
    """As the receiver refusing for good would leave it (owner SQL: the dispatcher's own path is tested above)."""
    await owner_conn.execute(text("UPDATE webhook_deliveries SET status = 'FAILED', attempts = 3, "
                                  "last_status_code = 400, leased_until = NULL WHERE id = :d"), {"d": delivery_id})


async def test_failed_delivery_is_replayed_and_delivered(client, make_member_key, owner_conn):
    w, ehr = await _ehr_world(client, make_member_key, owner_conn)
    async with Receiver(status=400) as hook:
        await set_webhook(owner_conn, ehr.member_id, hook.url)
        secret = await new_secret(client, ehr)
        await _order(client, w, ehr)
        await _until_failed(owner_conn, ehr.member_id)
        [row] = await _rows(owner_conn, ehr.member_id)
        assert (row.status, row.attempts, row.last_status_code, row.replay_count) == ("FAILED", 3, 400, 0)
        r = await client.post(f"{BASE}/{row.id}/replay", headers=H(ehr))
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "PENDING" and r.json()["replay_count"] == 1
        [again] = await _rows(owner_conn, ehr.member_id)
        assert (again.status, again.attempts, again.replay_count, again.last_error) == ("PENDING", 0, 1, None)
        hook.status = 200
        await drain(1.0)
        [done] = await _rows(owner_conn, ehr.member_id)
        assert (done.status, done.attempts, done.last_status_code) == ("DELIVERED", 1, 200)
        verify(secret, *hook.requests[-1])
    audit = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'webhook.delivery_replayed'"))
             ).scalars().all()
    assert audit == [{"count": 1, "delivery_ids": [str(row.id)]}]
    listed = (await client.get(BASE, headers=H(ehr))).json()["items"]
    assert listed[0]["replay_count"] == 1


async def test_replay_limits_and_scope(client, make_member_key, owner_conn):
    w, ehr = await _ehr_world(client, make_member_key, owner_conn)
    await set_webhook(owner_conn, ehr.member_id, "http://127.0.0.1:9/hook")
    await new_secret(client, ehr)
    await _order(client, w, ehr, phone="+919812309902")
    await _order(client, w, ehr, phone="+919812309903")
    first, second = await _rows(owner_conn, ehr.member_id)
    for n in range(1, 4):
        await _fail(owner_conn, first.id)
        r = await client.post(f"{BASE}/{first.id}/replay", headers=H(ehr))
        assert r.status_code == 200 and r.json()["replay_count"] == n
    await _fail(owner_conn, first.id)
    r = await client.post(f"{BASE}/{first.id}/replay", headers=H(ehr))
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "REPLAY_LIMIT")
    await owner_conn.execute(text("UPDATE webhook_deliveries SET status = 'DELIVERED', delivered_at = now() "
                                  "WHERE id = :d"), {"d": second.id})
    r = await client.post(f"{BASE}/{second.id}/replay", headers=H(ehr))
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "NOT_FAILED")
    other = await client.post(f"{BASE}/{first.id}/replay", headers=H(w.clinic))
    assert (other.status_code, other.json()["detail"]["code"]) == (404, "DELIVERY_NOT_FOUND")
    missing = await client.post(f"{BASE}/{uuid.uuid4()}/replay", headers=H(ehr))
    assert missing.status_code == 404
    clinic_staff = await staff_session(client, w.clinic.member_id)
    lab_bench = await lab_staff(client, w.near.member_id)
    for headers in (B(clinic_staff), lab_bench):
        assert (await client.post(f"{BASE}/replay-failed", headers=headers)).status_code == 403
        assert (await client.post(f"{BASE}/{first.id}/replay", headers=headers)).status_code == 403


async def test_bulk_replay_takes_only_own_failed_rows(client, make_member_key, owner_conn):
    w, ehr = await _ehr_world(client, make_member_key, owner_conn)
    for n in range(3):
        o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                             phone=f"+91981230992{n}"))
        await client.post(f"/api/v1/lab/orders/{o['id']}/accept", headers=H(w.near))
    events = (await owner_conn.execute(text("SELECT id, order_id, seq FROM order_events ORDER BY created_at"))).all()
    assert len(events) >= 6

    async def delivery(member_id, event, status):
        await owner_conn.execute(text(
            "INSERT INTO webhook_deliveries (member_id, event_id, order_id, event_type, seq, payload, status, attempts) "
            "VALUES (:m, :e, :o, 'order.status_changed', :s, CAST(:p AS jsonb), CAST(:st AS webhook_status), 3)"),
            {"m": member_id, "e": event.id, "o": event.order_id, "s": event.seq, "p": json.dumps({"x": 1}),
             "st": status})
    for event, status in zip(events[:4], ("FAILED", "FAILED", "FAILED", "DELIVERED"), strict=True):
        await delivery(ehr.member_id, event, status)
    for event in events[4:6]:
        await delivery(w.near.member_id, event, "FAILED")
    r = await client.post(f"{BASE}/replay-failed", headers=H(ehr))
    assert r.status_code == 200 and r.json() == {"replayed": 3}
    counts = dict((await owner_conn.execute(text(
        "SELECT member_id, count(*) FILTER (WHERE status = 'FAILED') FROM webhook_deliveries GROUP BY member_id"))).all())
    assert counts[ehr.member_id] == 0 and counts[w.near.member_id] == 2
    assert (await client.post(f"{BASE}/replay-failed", headers=H(ehr))).json() == {"replayed": 0}
    audit = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'webhook.delivery_replayed'"))
             ).scalars().all()
    assert len(audit) == 1 and audit[0]["count"] == 3 and len(audit[0]["delivery_ids"]) == 3


async def test_replay_rechecks_authorisation_at_delivery(client, make_member_key, owner_conn):
    w, ehr = await _ehr_world(client, make_member_key, owner_conn)
    async with Receiver(status=200) as hook:
        await set_webhook(owner_conn, ehr.member_id, hook.url)
        await new_secret(client, ehr)
        await _order(client, w, ehr, phone="+919812309931")
        [row] = await _rows(owner_conn, ehr.member_id)
        await _fail(owner_conn, row.id)
        await owner_conn.execute(text("UPDATE app_authorisations SET revoked_at = now() WHERE app_member_id = :a"),
                                 {"a": ehr.member_id})
        assert (await client.post(f"{BASE}/{row.id}/replay", headers=H(ehr))).status_code == 200
        await drain(1.0)
        [after] = await _rows(owner_conn, ehr.member_id)
        assert (after.status, after.last_error) == ("FAILED", "NOT_AUTHORISED") and hook.requests == []


async def test_the_replay_count_is_guarded_by_the_database(client, make_member_key, owner_conn, db_session):
    """DONT-DO #53: the service role may move replay_count only up by one, and only when FAILED goes back to PENDING;
    a FAILED delivery goes back to PENDING only with a replay."""
    w, ehr = await _ehr_world(client, make_member_key, owner_conn)
    await set_webhook(owner_conn, ehr.member_id, "http://127.0.0.1:9/hook")
    await new_secret(client, ehr)
    await _order(client, w, ehr, phone="+919812309941")
    [row] = await _rows(owner_conn, ehr.member_id)
    await _fail(owner_conn, row.id)
    for sql in ("UPDATE webhook_deliveries SET status = 'PENDING' WHERE id = :d",
                "UPDATE webhook_deliveries SET replay_count = replay_count + 2, status = 'PENDING' WHERE id = :d",
                "UPDATE webhook_deliveries SET replay_count = replay_count + 1 WHERE id = :d"):
        try:
            async with db_session.begin_nested():
                await db_session.execute(text(sql), {"d": row.id})
            raise AssertionError(f"allowed: {sql}")
        except DBAPIError as caught:
            assert "replay" in str(caught.orig), str(caught.orig)
    await db_session.execute(text("UPDATE webhook_deliveries SET replay_count = replay_count + 1, status = 'PENDING' "
                                  "WHERE id = :d"), {"d": row.id})
    try:
        async with db_session.begin_nested():
            await db_session.execute(text("UPDATE webhook_deliveries SET replay_count = 0 WHERE id = :d"),
                                     {"d": row.id})
        raise AssertionError("a replay count went down")
    except DBAPIError as caught:
        assert "replay" in str(caught.orig)
