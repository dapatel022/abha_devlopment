"""Plan 06 task A4: the callback receiver (fail closed, dedupe, 202 at once) and the inbox (P6-4, P6-5, P6-21). The
callbacks come from the FAKE gateway's chaos controls; only the malformed ones are hand-built. The real handlers arrive
in Tasks A9–A11, so these tests register a recording stub per kind and remove it afterwards."""

from __future__ import annotations

import time
import uuid
from contextlib import contextmanager

import pytest
from sqlalchemy import text

from tests.abdm_helpers import ABHA_ADDRESS, HFR_A, HFR_B, lab_with_hfr, ledger
from tests.catalogue_helpers import receivable_lab

PATH = "/abdm/api/v3/link/on_carecontext"


@contextmanager
def stub(kind: str):
    from app.abdm import inbox
    from app.abdm.operations import CallbackKind
    seen: list[dict] = []
    previous = inbox.HANDLERS.get(CallbackKind(kind))

    async def handler(db, row, body):
        seen.append(body)
    inbox.HANDLERS[CallbackKind(kind)] = handler
    try:
        yield seen
    finally:
        if previous is None:
            inbox.HANDLERS.pop(CallbackKind(kind), None)
        else:
            inbox.HANDLERS[CallbackKind(kind)] = previous


async def _labs(make_member_key, owner_conn):
    a = await receivable_lab(make_member_key, owner_conn, "Callback Lab A – TEST ONLY")
    b = await receivable_lab(make_member_key, owner_conn, "Callback Lab B – TEST ONLY")
    await lab_with_hfr(owner_conn, a.member_id, HFR_A)
    await lab_with_hfr(owner_conn, b.member_id, HFR_B)
    return a, b


pytestmark = pytest.mark.usefixtures("no_publish_gates")


async def _queue_and_send(op="LINK_CARE_CONTEXT", facility=HFR_A):
    from app.abdm import dispatcher
    from app.abdm.ledger import queue_call
    from app.abdm.operations import Op
    from app.db import SessionLocal
    async with SessionLocal() as s:
        row = await queue_call(s, Op(op), {"abhaAddress": ABHA_ADDRESS, "count": 1}, facility_id=facility)
        await s.commit()
        rid = row.id
    await dispatcher.run_once()
    return rid


async def _callbacks(owner_conn):
    return list((await owner_conn.execute(text("SELECT * FROM abdm_callbacks ORDER BY received_at, id"))).mappings())


async def test_valid_callback_202_stored_encrypted_then_processed(fake_gateway, make_member_key, owner_conn):
    from app.abdm import inbox
    await _labs(make_member_key, owner_conn)
    with stub("ON_CARECONTEXT") as seen:
        rid = await _queue_and_send()
        [cb] = await _callbacks(owner_conn)
        assert cb["status"] == "PENDING" and cb["kind"] == "ON_CARECONTEXT" and cb["response_request_id"] == rid
        assert cb["facility_header"] == HFR_A and cb["bearer_present"] is True
        assert ABHA_ADDRESS not in cb["body_encrypted"] and cb["body_sha256"]
        assert [c[3] for c in fake_gateway.state.callbacks_sent] == [202]
        assert await inbox.run_once() == 1
        [cb] = await _callbacks(owner_conn)
        assert cb["status"] == "DONE" and cb["processed_at"] is not None
        assert seen and seen[0]["abhaAddress"] == ABHA_ADDRESS
        [row] = await ledger(owner_conn)
        assert row["status"] == "ANSWERED" and row["answered_by_callback_id"] == cb["id"]
        assert row["answer_status"] == "SUCCESS"
    # The receiver answers at once (it stores, never processes): timed on a second, foreign callback.
    started = time.perf_counter()
    r = await fake_gateway.control.post("/_control/callback", json={
        "kind": "DISCOVER", "body": {"transactionId": "t-x"}, "hip": HFR_A})
    assert r.json()["status"] == 202 and time.perf_counter() - started < 0.5


async def test_repeat_callback_changes_nothing(fake_gateway, make_member_key, owner_conn):
    await _labs(make_member_key, owner_conn)
    await fake_gateway.control.post("/_control/chaos", json={"duplicate": 3})
    with stub("ON_CARECONTEXT"):
        await _queue_and_send()
        assert [c[3] for c in fake_gateway.state.callbacks_sent] == [202, 202, 202, 202]
        assert len(await _callbacks(owner_conn)) == 1
        from app.abdm import inbox
        await inbox.run_once()
        before = await _callbacks(owner_conn)
        # The same callback again, later: 202, nothing written, nothing changed.
        path, headers, body, _ = fake_gateway.state.callbacks_sent[0]
        import httpx
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_gateway.our_app),
                                     base_url="http://ours.test") as ours:
            r = await ours.post("/abdm" + path, json=body, headers=headers)
        assert r.status_code == 202 and r.content == b""
        assert await _callbacks(owner_conn) == before
        [row] = await ledger(owner_conn)
        assert row["status"] == "ANSWERED"


async def test_foreign_facility_dropped_without_body(fake_gateway, make_member_key, owner_conn):
    await _labs(make_member_key, owner_conn)
    await fake_gateway.control.post("/_control/chaos", json={"foreign_hip": "IN9999999999"})
    with stub("ON_CARECONTEXT") as seen:
        await _queue_and_send()
        [cb] = await _callbacks(owner_conn)
        assert (cb["status"], cb["drop_reason"], cb["body_encrypted"], cb["body_sha256"]) == (
            "DROPPED", "FOREIGN_FACILITY", None, None)
        assert cb["facility_header"] == "IN9999999999"
        from app.abdm import inbox
        await inbox.run_once()
        assert seen == []
    [row] = await ledger(owner_conn)
    assert row["status"] == "ACCEPTED" and row["answered_by_callback_id"] is None
    # No reply call went back to the fake for it (only our one LINK_CARE_CONTEXT request).
    assert [r.op for r in fake_gateway.state.requests if r.op != "SESSION"] == ["LINK_CARE_CONTEXT"]


async def test_missing_bearer_dropped(fake_gateway, make_member_key, owner_conn):
    await _labs(make_member_key, owner_conn)
    await fake_gateway.control.post("/_control/chaos", json={"drop_bearer": True})
    await _queue_and_send()
    [cb] = await _callbacks(owner_conn)
    assert (cb["status"], cb["drop_reason"], cb["bearer_present"], cb["body_encrypted"]) == (
        "DROPPED", "NO_BEARER", False, None)


async def test_unknown_request_id_dropped(fake_gateway, make_member_key, owner_conn):
    from app.abdm import inbox
    await _labs(make_member_key, owner_conn)
    body = {"abhaAddress": ABHA_ADDRESS, "status": "SUCCESS", "response": {"requestId": str(uuid.uuid4())}}
    await fake_gateway.control.post("/_control/callback", json={"kind": "ON_CARECONTEXT", "body": body, "hip": HFR_A})
    [cb] = await _callbacks(owner_conn)
    assert (cb["status"], cb["drop_reason"]) == ("DROPPED", "UNKNOWN_REQUEST")
    with stub("ON_CARECONTEXT"):
        rid = await _queue_and_send()
        await inbox.run_once()
    body["response"]["requestId"] = str(rid)
    await fake_gateway.control.post("/_control/callback", json={"kind": "ON_CARECONTEXT", "body": body, "hip": HFR_A})
    last = (await _callbacks(owner_conn))[-1]
    assert (last["status"], last["drop_reason"]) == ("DROPPED", "ALREADY_ANSWERED")


async def test_facility_mismatch_dropped(fake_gateway, make_member_key, owner_conn):
    await _labs(make_member_key, owner_conn)
    await fake_gateway.control.post("/_control/chaos", json={"foreign_hip": HFR_B})   # lab B is approved too
    await _queue_and_send()
    [cb] = await _callbacks(owner_conn)
    assert (cb["status"], cb["drop_reason"], cb["body_encrypted"]) == ("DROPPED", "FACILITY_MISMATCH", None)


async def test_bad_and_oversized_bodies(fake_gateway, make_member_key, owner_conn):
    await _labs(make_member_key, owner_conn)
    r = await fake_gateway.control.post("/_control/callback", json={"kind": "DISCOVER", "raw": "{not json", "hip": HFR_A})
    assert r.json()["status"] == 202
    r = await fake_gateway.control.post("/_control/callback", json={
        "kind": "DISCOVER", "body": {"transactionId": "t", "padding": "x" * 300_000}, "hip": HFR_A})
    assert r.json()["status"] == 202
    r = await fake_gateway.control.post("/_control/callback", json={"kind": "DISCOVER", "raw": "[1, 2]", "hip": HFR_A})
    assert r.json()["status"] == 202
    reasons = [(c["status"], c["drop_reason"], c["body_encrypted"]) for c in await _callbacks(owner_conn)]
    assert reasons == [("DROPPED", "BAD_BODY", None), ("DROPPED", "TOO_LARGE", None), ("DROPPED", "BAD_BODY", None)]


async def test_reordered_callbacks_each_matched_to_its_request(fake_gateway, make_member_key, owner_conn):
    from app.abdm import inbox
    await _labs(make_member_key, owner_conn)
    await fake_gateway.control.post("/_control/chaos", json={"hold": True})
    with stub("CONTEXT_ON_NOTIFY"):
        first = await _queue_and_send("CONTEXT_NOTIFY")
        second = await _queue_and_send("CONTEXT_NOTIFY")
        assert (await fake_gateway.control.post("/_control/release", json={"reverse": True})).json()["released"] == 2
        cbs = await _callbacks(owner_conn)
        assert [c["response_request_id"] for c in cbs] == [second, first]
        await inbox.run_once()
    rows = {r["id"]: r for r in await ledger(owner_conn)}
    by_cb = {c["id"]: c["response_request_id"] for c in await _callbacks(owner_conn)}
    for rid in (first, second):
        assert rows[rid]["status"] == "ANSWERED" and by_cb[rows[rid]["answered_by_callback_id"]] == rid


async def test_switch_off_404_and_nothing_stored(client, owner_conn, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_ENABLED", False)
    r = await client.post(PATH, json={"response": {"requestId": str(uuid.uuid4())}},
                          headers={"REQUEST-ID": str(uuid.uuid4()), "Authorization": "Bearer x", "X-HIP-ID": HFR_A})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "ABDM_OFF"
    assert (await owner_conn.execute(text("SELECT count(*) FROM abdm_callbacks"))).scalar_one() == 0


async def test_callback_routes_not_under_api_v1_and_not_in_openapi(client):
    from app.abdm.operations import CALLBACK_PATHS
    from app.main import create_app
    from tests.abdm_helpers import all_routes
    app = create_app()
    paths = {getattr(r, "path", "") for r in all_routes(app)}
    for path in CALLBACK_PATHS.values():
        assert "/abdm" + path in paths
        assert ("/api/v1" + path) not in paths
    schema = (await client.get("/api/v1/openapi.json")).json()
    assert not any(p.startswith("/abdm") for p in schema["paths"])


async def test_no_answer_sweep(fake_gateway, make_member_key, owner_conn):
    from app.abdm import inbox
    await _labs(make_member_key, owner_conn)
    await fake_gateway.control.post("/_control/chaos", json={"hold": True})       # the answer never comes
    await _queue_and_send()
    [row] = await ledger(owner_conn)
    assert row["status"] == "ACCEPTED"
    await owner_conn.execute(text("UPDATE abdm_requests SET sent_at = now() - interval '31 minutes'"))
    await inbox.run_once()
    [row] = await ledger(owner_conn)
    assert row["status"] == "NO_ANSWER"


async def test_handler_failure_retries_then_fails(fake_gateway, make_member_key, owner_conn, monkeypatch):
    from app.abdm import inbox
    from app.abdm.operations import CallbackKind
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_MAX_ATTEMPTS", 2)
    await _labs(make_member_key, owner_conn)

    async def broken(db, row, body):
        raise RuntimeError("boom")
    monkeypatch.setitem(inbox.HANDLERS, CallbackKind.DISCOVER, broken)
    await fake_gateway.control.post("/_control/callback", json={"kind": "DISCOVER", "body": {"transactionId": "t"},
                                                                "hip": HFR_A})
    for _ in range(3):
        await inbox.run_once()
        await owner_conn.execute(text("UPDATE abdm_callbacks SET available_at = now() - interval '1 second'"))
    [cb] = await _callbacks(owner_conn)
    assert (cb["status"], cb["attempts"], cb["last_error"]) == ("FAILED", 2, "RuntimeError")


async def test_retry_later_waits(fake_gateway, make_member_key, owner_conn, monkeypatch):
    from app.abdm import inbox
    from app.abdm.operations import CallbackKind
    await _labs(make_member_key, owner_conn)
    calls = []

    async def later(db, row, body):
        calls.append(1)
        if len(calls) == 1:
            inbox.retry_later(row, 5)
    monkeypatch.setitem(inbox.HANDLERS, CallbackKind.DISCOVER, later)
    await fake_gateway.control.post("/_control/callback", json={"kind": "DISCOVER", "body": {"transactionId": "t"},
                                                                "hip": HFR_A})
    await inbox.run_once()
    [cb] = await _callbacks(owner_conn)
    assert cb["status"] == "PENDING"
    assert await inbox.run_once() == 0                     # not due yet (5 s)
    await owner_conn.execute(text("UPDATE abdm_callbacks SET available_at = now() - interval '1 second'"))
    await inbox.run_once()
    [cb] = await _callbacks(owner_conn)
    assert cb["status"] == "DONE" and len(calls) == 2
