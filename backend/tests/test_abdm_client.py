"""Plan 06 task A3: the operations table, the session, the request ledger, the dispatcher and the back-off — against
the FAKE gateway (P6-3, P6-7, P6-8, P6-9, P6-10, P6-32). Nothing here reaches a real ABDM host."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid

import pytest
from sqlalchemy import text

from tests.abdm_helpers import HFR_A, ledger, move_ledger_due

TS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z")


pytestmark = pytest.mark.usefixtures("no_publish_gates")


async def _queue(op="LINK_CARE_CONTEXT", body=None, **kw):
    from app.abdm.ledger import queue_call
    from app.abdm.operations import Op
    from app.db import SessionLocal
    async with SessionLocal() as s:
        row = await queue_call(s, Op(op), body or {"abhaAddress": "meena.test@sbx", "count": 1},
                               facility_id=kw.pop("facility_id", HFR_A), **kw)
        await s.commit()
        return row.id


async def _error_next(fake, op, status, code=None, times=1):
    r = await fake.control.post("/_control/error-next", json={"op": op, "http_status": status, "code": code,
                                                              "times": times})
    assert r.status_code == 200


def test_operations_table_is_complete():
    from app.abdm.operations import CALLBACK_PATHS, NO_RETRY, RESPONSE_KINDS, SPECS, CallbackKind, Op
    assert set(SPECS) == set(Op)
    seen = set()
    for op, spec in SPECS.items():
        assert (spec.method, spec.path) not in seen, op
        seen.add((spec.method, spec.path))
        if spec.mode == "callback":
            assert spec.answer_kind is not None and spec.answer_kind in CALLBACK_PATHS, op
        if spec.retry == "NEVER":
            assert spec.mode == "sync", op
        assert spec.path.startswith("/api/hiecm/" if spec.host == "gateway" else "/abha/api/v3/"), op
    assert {op for op, s in SPECS.items() if s.retry == "NEVER"} == NO_RETRY
    assert {Op.ABHA_LOGIN_OTP, Op.ABHA_LOGIN_VERIFY, Op.ABHA_VERIFY_USER, Op.PHR_LOGIN_OTP,
                        Op.PHR_LOGIN_VERIFY} == NO_RETRY
    assert set(CALLBACK_PATHS) == set(CallbackKind)
    assert all(p.startswith("/api/v3/") for p in CALLBACK_PATHS.values())
    assert set(CallbackKind) >= RESPONSE_KINDS
    assert SPECS[Op.LINK_CARE_CONTEXT].path == "/api/hiecm/hip/v3/link/carecontext"
    assert SPECS[Op.LINK_CARE_CONTEXT].facility_header == "hip"
    assert SPECS[Op.LINK_CARE_CONTEXT].answer_kind == CallbackKind.ON_CARECONTEXT
    assert CALLBACK_PATHS[CallbackKind.ON_CARECONTEXT] == "/api/v3/link/on_carecontext"


async def test_session_renewed_from_expires_in(fake_gateway):
    import httpx

    from app.abdm import client
    from app.abdm.session import SessionCache
    fake_gateway.state.expires_in = 120
    clock = [1000.0]
    cache = SessionCache(clock=lambda: clock[0])
    async with httpx.AsyncClient(transport=client.transport(), base_url="http://fake-abdm.test") as http:
        first = await cache.token(http)
        clock[0] += 30
        assert await cache.token(http) == first
        clock[0] += 31
        second = await cache.token(http)
        assert second != first and fake_gateway.state.session_calls == 2
        cache.invalidate()
        results = await asyncio.gather(*(cache.token(http) for _ in range(20)))
        assert len(set(results)) == 1 and fake_gateway.state.session_calls == 3
    body = fake_gateway.received("SESSION")[0]
    assert "Authorization" not in body.headers
    assert body.body == {"clientId": "fake-client", "clientSecret": "fake-client-secret-for-tests",
                         "grantType": "client_credentials"}


async def test_session_token_never_logged_or_stored(fake_gateway, owner_conn, caplog):
    caplog.set_level(logging.DEBUG)
    await _queue()
    from app.abdm import dispatcher
    assert await dispatcher.run_once() == 1
    token = fake_gateway.state.tokens_issued[0]
    assert token and all(token not in r.getMessage() for r in caplog.records)
    assert all("fake-client-secret-for-tests" not in r.getMessage() for r in caplog.records)
    tables = (await owner_conn.execute(text("SELECT tablename FROM pg_tables WHERE tablename LIKE 'abdm\\_%'"))
              ).scalars().all()
    for table in tables:
        dump = (await owner_conn.execute(text(f"SELECT coalesce(string_agg(t::text, ' '), '') FROM {table} t"))
                ).scalar_one()
        assert token not in dump and "fake-client-secret-for-tests" not in dump, table


async def _link_token(owner_conn, make_member_key, value="link-token-xyz"):
    from tests.abdm_helpers import ABHA_ADDRESS, protected
    lab = await make_member_key("LAB", "Token Lab – TEST ONLY")
    a = protected(ABHA_ADDRESS, "abha_address")
    tid = uuid.uuid4()
    await owner_conn.execute(text(
        "INSERT INTO abdm_link_tokens (id, lab_member_id, abha_address_digest, abha_address_encrypted, token_encrypted, "
        "hmac_key_fp, enc_key_fp, expires_at) VALUES (:id, :l, :d, :e, :t, :hf, :ef, now() + interval '180 days')"),
        {"id": tid, "l": lab.member_id, "d": a["digest"], "e": a["encrypted"], "t": protected(value, "abha")["encrypted"],
         "hf": a["hf"], "ef": a["ef"]})
    return tid


async def test_queue_call_then_dispatch_sends_headers(fake_gateway, owner_conn, make_member_key):
    from app.abdm import dispatcher
    rid = await _queue(link_token_id=await _link_token(owner_conn, make_member_key))
    assert await dispatcher.run_once() == 1
    [req] = fake_gateway.received("LINK_CARE_CONTEXT")
    assert req.headers["REQUEST-ID"] == str(rid) and TS.fullmatch(req.headers["TIMESTAMP"])
    assert req.headers["X-CM-ID"] == "sbx" and req.headers["X-HIP-ID"] == HFR_A
    assert req.headers["X-LINK-TOKEN"] == "link-token-xyz"
    assert req.headers["Authorization"].startswith("Bearer fake-token-")
    assert req.body == {"abhaAddress": "meena.test@sbx", "count": 1}
    [row] = await ledger(owner_conn, "LINK_CARE_CONTEXT")
    assert row["status"] in ("ACCEPTED", "ANSWERED") and row["sent_at"] is not None and row["attempts"] == 1
    assert "meena" not in row["body_encrypted"]


async def test_5xx_retries_same_request_id_fresh_timestamp(fake_gateway, owner_conn, monkeypatch):
    from app.abdm import dispatcher
    rid = await _queue()
    await _error_next(fake_gateway, "LINK_CARE_CONTEXT", 503)
    assert await dispatcher.run_once() == 1
    [row] = await ledger(owner_conn)
    assert row["status"] == "QUEUED" and row["attempts"] == 1 and row["http_status"] == 503
    await asyncio.sleep(0.01)
    await move_ledger_due(owner_conn)
    assert await dispatcher.run_once() == 1
    reqs = fake_gateway.received("LINK_CARE_CONTEXT")
    assert [r.headers["REQUEST-ID"] for r in reqs] == [str(rid), str(rid)]
    assert reqs[0].headers["TIMESTAMP"] != reqs[1].headers["TIMESTAMP"]
    [row] = await ledger(owner_conn)
    assert row["status"] in ("ACCEPTED", "ANSWERED") and row["attempts"] == 2


async def test_1016_makes_a_new_request_row(fake_gateway, owner_conn):
    from app.abdm import dispatcher
    rid = await _queue()
    await _error_next(fake_gateway, "LINK_CARE_CONTEXT", 404, "ABDM-1016")
    await dispatcher.run_once()
    rows = await ledger(owner_conn)
    assert rows[0]["id"] == rid and rows[0]["status"] == "FAILED" and rows[0]["error_action"] == "NEW_REQUEST_ID"
    assert rows[0]["error_code"] == "ABDM-1016"
    # The new row (a new REQUEST-ID, the same body) waits ABDM_1016_RETRY_DELAY_SECONDS (review round 1, P-19: a
    # delay, never a storm — changed deliberately from "sent in the same pass"), then goes.
    assert len(rows) == 2 and rows[1]["retry_of_request_id"] == rid and rows[1]["body_sha256"] == rows[0]["body_sha256"]
    assert rows[1]["status"] == "QUEUED" and rows[1]["attempts"] == 0
    await move_ledger_due(owner_conn)
    await dispatcher.run_once()
    rows = await ledger(owner_conn)
    assert rows[1]["status"] in ("ACCEPTED", "ANSWERED")
    sent = fake_gateway.received("LINK_CARE_CONTEXT")
    assert [r.headers["REQUEST-ID"] for r in sent] == [str(rid), str(rows[1]["id"])]


async def test_otp_call_never_retried(fake_gateway, owner_conn):
    from app.abdm.client import send_sync
    from app.abdm.ledger import queue_call
    from app.abdm.operations import Op
    from app.db import SessionLocal
    await _error_next(fake_gateway, "ABHA_LOGIN_OTP", 503)
    result = await send_sync(Op.ABHA_LOGIN_OTP, {"loginId": "secret-otp-material", "loginHint": "abha-number"})
    assert result.error is not None and result.status == 503
    assert len(fake_gateway.received("ABHA_LOGIN_OTP")) == 1
    [row] = await ledger(owner_conn, "ABHA_LOGIN_OTP")
    assert row["status"] == "FAILED" and row["body_encrypted"] is None and row["body_sha256"] is None
    async with SessionLocal() as s:
        with pytest.raises(ValueError):
            await queue_call(s, Op.ABHA_LOGIN_OTP, {"x": 1}, facility_id=None)
    # The worker never picks it up again.
    from app.abdm import dispatcher
    await move_ledger_due(owner_conn)
    assert await dispatcher.run_once() == 0
    assert len(fake_gateway.received("ABHA_LOGIN_OTP")) == 1


async def test_1022_pauses_host_then_resumes(fake_gateway, owner_conn):
    from app.abdm import dispatcher
    await _queue()
    await _error_next(fake_gateway, "LINK_CARE_CONTEXT", 429, "ABDM-1022")
    await dispatcher.run_once()
    pause = (await owner_conn.execute(text("SELECT paused_until - now() AS left, reason_code, consecutive_1022 FROM "
                                           "abdm_host_pauses WHERE host = 'gateway'"))).one()
    assert 55 <= pause.left.total_seconds() <= 61 and pause.reason_code == "ABDM-1022" and pause.consecutive_1022 == 1
    [row] = await ledger(owner_conn)
    assert row["status"] == "QUEUED"
    await owner_conn.execute(text("UPDATE abdm_requests SET available_at = now() - interval '1 second'"))
    assert await dispatcher.run_once() == 0                 # paused: nothing is sent to the gateway
    assert len(fake_gateway.received("LINK_CARE_CONTEXT")) == 1
    await move_ledger_due(owner_conn)
    await _error_next(fake_gateway, "LINK_CARE_CONTEXT", 429, "ABDM-1022")
    await dispatcher.run_once()
    left = (await owner_conn.execute(text("SELECT paused_until - now() FROM abdm_host_pauses WHERE host = 'gateway'"))
            ).scalar_one()
    assert 115 <= left.total_seconds() <= 121             # the second 1022 in a row doubles the pause
    await move_ledger_due(owner_conn)
    await dispatcher.run_once()
    reset = (await owner_conn.execute(text("SELECT paused_until, consecutive_1022 FROM abdm_host_pauses"))).one()
    assert reset.paused_until is None and reset.consecutive_1022 == 0
    [row] = await ledger(owner_conn)
    assert row["status"] in ("ACCEPTED", "ANSWERED")


async def test_1027_blocks_24h_and_shows_blocked(fake_gateway, owner_conn):
    from app.abdm import dispatcher
    from app.abdm.client import send_sync
    from app.abdm.operations import Op
    await _queue()
    await _error_next(fake_gateway, "LINK_CARE_CONTEXT", 429, "ABDM-1027")
    await dispatcher.run_once()
    pause = (await owner_conn.execute(text("SELECT paused_until - now() AS left, reason_code FROM abdm_host_pauses "
                                           "WHERE host = 'gateway'"))).one()
    assert 23.9 * 3600 <= pause.left.total_seconds() <= 24 * 3600 and pause.reason_code == "ABDM-1027"
    before = len(fake_gateway.state.requests)
    result = await send_sync(Op.BRIDGE_SERVICES, None)
    assert result.status == 503 and result.error.code == "ABDM_PAUSED"
    assert len(fake_gateway.state.requests) == before          # the fake was never contacted
    from app.abdm.backoff import host_status
    from app.db import SessionLocal
    async with SessionLocal() as s:
        assert (await host_status(s))["gateway"] == "BLOCKED"


async def test_401_resends_once_with_new_session(fake_gateway, owner_conn):
    from app.abdm import dispatcher
    await _queue()
    await _error_next(fake_gateway, "LINK_CARE_CONTEXT", 401)
    await dispatcher.run_once()
    sent = fake_gateway.received("LINK_CARE_CONTEXT")
    assert len(sent) == 2 and sent[0].headers["Authorization"] != sent[1].headers["Authorization"]
    assert fake_gateway.state.session_calls == 2
    [row] = await ledger(owner_conn)
    assert row["status"] in ("ACCEPTED", "ANSWERED")


async def test_max_attempts_then_failed(fake_gateway, owner_conn, monkeypatch):
    from app.abdm import dispatcher
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_MAX_ATTEMPTS", 3)
    await _queue()
    await _error_next(fake_gateway, "LINK_CARE_CONTEXT", 503, times=10)
    for _ in range(5):
        await move_ledger_due(owner_conn)
        await dispatcher.run_once()
    [row] = await ledger(owner_conn)
    assert row["status"] == "FAILED" and row["attempts"] == 3
    assert len(fake_gateway.received("LINK_CARE_CONTEXT")) == 3


async def test_switch_off_sends_nothing(fake_gateway, owner_conn, monkeypatch):
    from app.abdm import worker
    from app.config import get_settings
    await _queue()
    monkeypatch.setattr(get_settings(), "ABDM_ENABLED", False)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop))
    await asyncio.sleep(0.5)
    stop.set()
    await asyncio.wait_for(task, 5)
    [row] = await ledger(owner_conn)
    assert row["status"] == "QUEUED" and fake_gateway.received("LINK_CARE_CONTEXT") == []


async def test_lost_lease_cannot_record(fake_gateway, owner_conn):
    from app.abdm import dispatcher
    await _queue()
    first = await dispatcher.claim()
    # The lease runs out (a slow or dead worker); a second dispatcher takes the row.
    await owner_conn.execute(text("UPDATE abdm_requests SET leased_until = now() - interval '1 second'"))
    second = await dispatcher.claim()
    assert second is not None and second.attempts == first.attempts + 1
    outcome = await dispatcher.send(first)
    assert await dispatcher.record(first, outcome) is False          # the fencing token is stale
    outcome = await dispatcher.send(second)
    assert await dispatcher.record(second, outcome) is True
    [row] = await ledger(owner_conn)
    assert row["attempts"] == 2 and row["status"] in ("ACCEPTED", "ANSWERED")


async def test_discovery_reply_is_claimed_first(fake_gateway, owner_conn):
    from app.abdm import dispatcher
    await _queue()
    reply = await _queue("ON_DISCOVER", {"transactionId": "t-1"})
    claimed = await dispatcher.claim()
    assert claimed.id == reply


async def test_enqueue_delay_uses_the_database_clock(owner_conn):
    from app.db import SessionLocal
    from app.outbox.service import enqueue
    async with SessionLocal() as s:
        event = await enqueue(s, event_type="abha.publish_requested",
                              payload={"order_id": str(uuid.uuid4()), "report_id": str(uuid.uuid4())},
                              delay_seconds=600)
        await s.commit()
        event_id = event.id
    left = (await owner_conn.execute(text("SELECT available_at - now() FROM outbox_events WHERE id = :i"),
                                     {"i": event_id})).scalar_one()
    assert 590 <= left.total_seconds() <= 601


def test_bodies_are_canonical_json():
    from app.abdm.ledger import canonical
    assert canonical({"b": 1, "a": "x"}) == json.dumps({"a": "x", "b": 1}, separators=(",", ":"))


async def test_one_deadline_for_the_whole_call(fake_gateway, monkeypatch):
    """Task A12 (found by the outage test): a gateway that accepts and then never answers (or drips) cannot hold the
    ABDM loop longer than ABDM_HTTP_TIMEOUT_SECONDS — one deadline over session + request, like the webhook push
    (DONT-DO: httpx's own timeout is per read)."""
    import asyncio
    import time
    import uuid

    import httpx

    from app.abdm import client
    from app.abdm.operations import Op
    from app.config import get_settings

    async def never(request):
        await asyncio.sleep(30)
        return httpx.Response(202)
    monkeypatch.setattr(get_settings(), "ABDM_HTTP_TIMEOUT_SECONDS", 0.3)
    client.set_transport_for_tests(httpx.MockTransport(never))
    started = time.monotonic()
    ex = await client.call(Op.BRIDGE_SERVICES, None, request_id=uuid.uuid4())
    assert time.monotonic() - started < 2.0
    assert ex.status == 0 and ex.error is not None
