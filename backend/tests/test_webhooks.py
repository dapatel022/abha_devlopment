"""Plan 04A task 5: signed webhooks (design §10) — HMAC with a timestamp, event id + per-order sequence, at-least-once,
per-destination isolation, the SSRF check on the RESOLVED address at delivery time, retries, a delivery log."""

import asyncio
import hashlib
import hmac
import json
import socket
import time

import pytest
from sqlalchemy import text

from tests.orders_helpers import H, approved_app, authorise, body, key_headers, place, world


class Receiver:
    """A tiny HTTP/1.1 server on 127.0.0.1 (allowed as a webhook target only in local/test)."""

    def __init__(self, status=200, delay=0.0, headers=None):
        self.status, self.delay, self.extra = status, delay, headers or {}
        self.requests: list[tuple[dict, bytes]] = []
        self.server = None

    async def _handle(self, reader, writer):
        head = await reader.readuntil(b"\r\n\r\n")
        lines = head.decode().split("\r\n")
        headers = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:] if line)}
        data = await reader.readexactly(int(headers.get("content-length", "0")))
        self.requests.append((headers, data))
        if self.delay:
            await asyncio.sleep(self.delay)
        extra = "".join(f"{k}: {v}\r\n" for k, v in self.extra.items())
        writer.write(f"HTTP/1.1 {self.status} X\r\nContent-Length: 2\r\n{extra}Connection: close\r\n\r\nok".encode())
        await writer.drain()
        writer.close()

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}/hook"
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()


async def set_webhook(owner_conn, member_id, url):
    await owner_conn.execute(text("UPDATE members SET webhook_url = :u WHERE id = :m"), {"u": url, "m": member_id})


async def new_secret(client, key) -> str:
    r = await client.post("/api/v1/members/me/webhook-secret", headers=H(key))
    assert r.status_code == 201, r.text
    return r.json()["secret"]


async def drain(seconds=3.0):
    from app.webhooks.dispatcher import run
    stop = asyncio.Event()
    task = asyncio.create_task(run(stop, idle=0.05))
    await asyncio.sleep(seconds)
    stop.set()
    await asyncio.wait_for(task, 30)          # NB-020: a stuck dispatcher fails the test instead of stalling the suite


def verify(secret: str, headers: dict, raw: bytes, *, window=300) -> dict:
    parts = dict(p.split("=", 1) for p in headers["x-network-signature"].split(","))
    assert abs(time.time() - int(parts["t"])) < window  # the receiver's replay window
    expected = hmac.new(secret.encode(), f"{parts['t']}.".encode() + raw, hashlib.sha256).hexdigest()
    assert hmac.compare_digest(expected, parts["v1"])
    return json.loads(raw)


async def test_sender_and_lab_receive_signed_events_without_patient_data(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    await authorise(owner_conn, w.clinic.member_id, ehr.member_id)
    async with Receiver() as ehr_hook, Receiver() as lab_hook:
        await set_webhook(owner_conn, ehr.member_id, ehr_hook.url)
        await set_webhook(owner_conn, w.near.member_id, lab_hook.url)
        ehr_secret, lab_secret = await new_secret(client, ehr), await new_secret(client, w.near)
        o = await place(client, key_headers(ehr), {**body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near),
                                                    "clinic_id": str(w.clinic.member_id)})
        await client.post(f"/api/v1/lab/orders/{o['id']}/accept", headers=H(w.near))
        await drain(1.5)
        got = [verify(ehr_secret, h, raw) for h, raw in ehr_hook.requests]
        assert [(e["seq"], e["status"]) for e in sorted(got, key=lambda e: e["seq"])] == [(1, "SENT"), (2, "ACCEPTED")]
        first = sorted(got, key=lambda e: e["seq"])[0]
        assert first["order_id"] == o["id"] and first["type"] == "order.status_changed"
        assert first["lab_id"] == str(w.near.member_id) and first["previous_status"] is None
        assert ehr_hook.requests[0][0]["x-network-event-id"] == first["id"]
        lab_got = [verify(lab_secret, h, raw) for h, raw in lab_hook.requests]
        assert sorted(e["status"] for e in lab_got) == ["ACCEPTED", "SENT"]
        for _h, raw in ehr_hook.requests + lab_hook.requests:
            assert b"Meena" not in raw and b"9812300001" not in raw and b"phone" not in raw
        # A wrong secret does not verify.
        with pytest.raises(AssertionError):
            verify(lab_secret, *ehr_hook.requests[0])
    rows = (await owner_conn.execute(text("SELECT status, attempts, last_status_code FROM webhook_deliveries"))).all()
    assert {tuple(r) for r in rows} == {("DELIVERED", 1, 200)} and len(rows) == 4


async def test_secret_is_shown_once_stored_encrypted_and_rotates(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    first = await new_secret(client, w.clinic)
    assert first.startswith("whsec_")
    stored = (await owner_conn.execute(text("SELECT secret_encrypted FROM member_webhook_secrets"))).scalar_one()
    assert first not in stored
    second = await new_secret(client, w.clinic)
    assert second != first
    active = (await owner_conn.execute(text("SELECT count(*) FROM member_webhook_secrets WHERE revoked_at IS NULL")))\
        .scalar_one()
    assert active == 1
    async with Receiver() as hook:
        await set_webhook(owner_conn, w.clinic.member_id, hook.url)
        await place(client, key_headers(w.clinic), body(w.doctor_id))
        await drain(1.0)
        verify(second, *hook.requests[0])
        with pytest.raises(AssertionError):
            verify(first, *hook.requests[0])
    audits = (await owner_conn.execute(text("SELECT detail::text FROM audit_events WHERE action = "
                                            "'webhook_secret.created'"))).scalars().all()
    assert len(audits) == 2 and all("whsec_" not in a for a in audits)


async def test_no_url_or_no_secret_means_no_delivery(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    await place(client, key_headers(w.clinic), body(w.doctor_id))                  # no URL, no secret
    async with Receiver() as hook:
        await set_webhook(owner_conn, w.clinic.member_id, hook.url)
        await place(client, key_headers(w.clinic), body(w.doctor_id))              # URL, no secret
    assert (await owner_conn.execute(text("SELECT count(*) FROM webhook_deliveries"))).scalar_one() == 0


async def test_one_slow_member_does_not_delay_another(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    await authorise(owner_conn, w.clinic.member_id, ehr.member_id)
    async with Receiver(delay=2.5) as slow, Receiver() as fast:
        await set_webhook(owner_conn, w.clinic.member_id, slow.url)
        await set_webhook(owner_conn, ehr.member_id, fast.url)
        await new_secret(client, w.clinic)
        await new_secret(client, ehr)
        for _ in range(3):  # three events for the slow clinic first, then three for the fast app
            await place(client, key_headers(w.clinic), body(w.doctor_id))
        for _ in range(3):
            await place(client, key_headers(ehr), {**body(w.doctor_id), "clinic_id": str(w.clinic.member_id)})
        from app.webhooks.dispatcher import run
        stop = asyncio.Event()
        task = asyncio.create_task(run(stop, idle=0.05))
        await asyncio.sleep(1.2)
        delivered = dict((await owner_conn.execute(text(
            "SELECT member_id, count(*) FILTER (WHERE status = 'DELIVERED') FROM webhook_deliveries "
            "GROUP BY member_id"))).all())
        assert delivered[ehr.member_id] == 3          # the fast member got everything already
        assert delivered.get(w.clinic.member_id, 0) == 0
        assert len(slow.requests) == 1                # at most ONE in flight per member
        stop.set()
        await asyncio.wait_for(task, 30)      # NB-020: never an unbounded wait


async def _deliver_to(owner_conn, client, w, url, monkeypatch, addresses):
    from app.webhooks import dispatcher

    async def fake_getaddrinfo(host, port, *a, **k):
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))
                for ip in addresses]
    monkeypatch.setattr(dispatcher, "_getaddrinfo", fake_getaddrinfo)
    await set_webhook(owner_conn, w.clinic.member_id, url)
    await place(client, key_headers(w.clinic), body(w.doctor_id))
    await drain(0.6)
    return (await owner_conn.execute(text("SELECT status, attempts, last_error, last_status_code "
                                          "FROM webhook_deliveries ORDER BY created_at DESC LIMIT 1"))).one()


@pytest.mark.parametrize("address", ["10.0.0.5", "127.0.0.1", "169.254.169.254", "100.64.1.1", "::1",
                                     "::ffff:127.0.0.1", "64:ff9b::a9fe:a9fe", "fd00::1", "224.0.0.1", "0.0.0.0"])
async def test_resolved_private_addresses_are_refused_at_delivery(client, make_member_key, owner_conn, monkeypatch,
                                                                  address):
    w = await world(client, make_member_key, owner_conn)
    await new_secret(client, w.clinic)
    row = await _deliver_to(owner_conn, client, w, "https://hooks.example.org/x", monkeypatch, ["93.184.216.34",
                                                                                               address])
    assert (row.status, row.last_error, row.last_status_code) == ("PENDING", "PRIVATE_ADDRESS", None)


async def test_plain_http_is_refused_except_to_this_machine_in_test(client, make_member_key, owner_conn, monkeypatch):
    w = await world(client, make_member_key, owner_conn)
    await new_secret(client, w.clinic)
    row = await _deliver_to(owner_conn, client, w, "http://hooks.example.org/x", monkeypatch, ["93.184.216.34"])
    assert row.last_error == "NOT_HTTPS"


async def test_failures_retry_with_backoff_then_succeed_and_redirects_are_not_followed(client, make_member_key,
                                                                                       owner_conn, caplog):
    w = await world(client, make_member_key, owner_conn)
    await new_secret(client, w.clinic)
    async with Receiver(status=500) as hook:
        await set_webhook(owner_conn, w.clinic.member_id, hook.url)
        await place(client, key_headers(w.clinic), body(w.doctor_id))
        await drain(0.6)
        row = (await owner_conn.execute(text("SELECT id, status, attempts, last_status_code, "
                                             "available_at > now() + interval '20 seconds' AS later "
                                             "FROM webhook_deliveries"))).one()
        assert (row.status, row.attempts, row.last_status_code, row.later) == ("PENDING", 1, 500, True)
        hook.status = 302
        hook.extra = {"Location": "http://169.254.169.254/latest"}
        await owner_conn.execute(text("UPDATE webhook_deliveries SET available_at = now()"))
        await drain(0.6)
        row = (await owner_conn.execute(text("SELECT status, attempts, last_status_code FROM webhook_deliveries")))\
            .one()
        assert tuple(row) == ("PENDING", 2, 302) and len(hook.requests) == 2   # the redirect was not followed
        hook.status, hook.extra = 204, {}
        await owner_conn.execute(text("UPDATE webhook_deliveries SET available_at = now()"))
        await drain(0.6)
        row = (await owner_conn.execute(text("SELECT status, attempts, last_status_code, delivered_at IS NOT NULL "
                                             "FROM webhook_deliveries"))).one()
        assert tuple(row) == ("DELIVERED", 3, 204, True)
        # Every attempt carried the SAME event id (receivers de-duplicate on it).
        assert len({h["x-network-event-id"] for h, _b in hook.requests}) == 1
    logged = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("app.webhooks"))
    assert "webhook delivery" in logged and "127.0.0.1" not in logged and "Meena" not in logged


async def test_attempts_are_bounded(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "WEBHOOK_MAX_ATTEMPTS", 2)
    w = await world(client, make_member_key, owner_conn)
    await new_secret(client, w.clinic)
    async with Receiver(status=503) as hook:
        await set_webhook(owner_conn, w.clinic.member_id, hook.url)
        await place(client, key_headers(w.clinic), body(w.doctor_id))
        for _ in range(2):
            await owner_conn.execute(text("UPDATE webhook_deliveries SET available_at = now()"))
            await drain(0.5)
    row = (await owner_conn.execute(text("SELECT status, attempts FROM webhook_deliveries"))).one()
    assert tuple(row) == ("FAILED", 2)


async def test_deliveries_are_listed_for_the_member_without_bodies(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    await new_secret(client, w.clinic)
    async with Receiver() as hook:
        await set_webhook(owner_conn, w.clinic.member_id, hook.url)
        o = await place(client, key_headers(w.clinic), body(w.doctor_id))
        await drain(0.6)
    r = await client.get("/api/v1/members/me/webhook-deliveries", headers=H(w.clinic))
    assert r.status_code == 200
    [item] = r.json()["items"]
    assert item["order_id"] == o["id"] and item["status"] == "DELIVERED" and item["last_status_code"] == 200
    assert "payload" not in item and "url" not in item
    assert (await client.get("/api/v1/members/me/webhook-deliveries", headers=H(w.near))).json()["items"] == []


async def test_labs_and_clinics_may_now_hold_a_webhook_url(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    r = await client.patch("/api/v1/members/me", json={"webhook_url": "https://lis.example.org/hooks"},
                           headers=H(w.near))
    assert r.status_code == 200, r.text
    held = (await owner_conn.execute(text("SELECT webhook_url, pending_webhook_url FROM members WHERE id = :m"),
                                     {"m": w.near.member_id})).one()
    assert tuple(held) == (None, "https://lis.example.org/hooks")  # an approved member's change waits (plan 02)
