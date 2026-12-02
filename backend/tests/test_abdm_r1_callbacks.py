"""Plan 06 review round 1 — the receiver, the ledger's matching and the ABDM loop (fix list P-12, P-13, P-16, P-19, data
K03/K05/D4/D6/D8/D13/D14/D16, security minors: per-address limit, capped drop rows, trust_env, the inbox's fence).

Each test was written BEFORE its fix and seen to fail on the code before it (round1-red.log)."""

from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid
from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import text

from app.abdm.headers import format_timestamp
from tests.abdm_helpers import (
    HFR_A,
    HFR_B,
    abdm_order,
    drain,
    insert_callback,
    insert_request,
    lab_with_hfr,
    ledger,
    move_ledger_due,
    patient_answers,
    patient_verifies,
)
from tests.catalogue_helpers import receivable_lab


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _token(state, **claims) -> str:
    """A token signed with the fake's TEST key, with exactly these claims (None removes a claim)."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    now = int(time.time())
    body = {"iss": state.token_issuer, "aud": state.token_audience, "iat": now, "exp": now + 300,
            "jti": str(uuid.uuid4())}             # review round 2 (Q-14): one token per callback
    body.update(claims)
    body = {k: v for k, v in body.items() if v is not None}
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT", "kid": "fake-1"}).encode())
    payload = _b64(json.dumps(body).encode())
    sig = state.callback_key.sign(f"{head}.{payload}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{payload}.{_b64(sig)}"


async def _post(fake, path: str, body: dict, *, request_id: str | None = None, hip: str = HFR_A,
                token: str | None = "SIGNED", client_ip: str = "203.0.113.7") -> int:
    headers = {"REQUEST-ID": request_id or str(uuid.uuid4()), "TIMESTAMP": format_timestamp(datetime.now(timezone.utc)),
               "X-CM-ID": "sbx", "X-HIP-ID": hip, "Content-Type": "application/json"}
    if token == "SIGNED":
        headers["Authorization"] = "Bearer " + fake.state.callback_token()
    elif token:
        headers["Authorization"] = "Bearer " + token
    transport = httpx.ASGITransport(app=fake.our_app, client=(client_ip, 4321))
    async with httpx.AsyncClient(transport=transport, base_url="http://ours.test") as c:
        r = await c.post("/abdm" + path, content=json.dumps(body).encode(), headers=headers)
    return r.status_code


CONSENT_PATH = "/api/v3/consent/request/hip/notify"


def _revoke_body(consent_id: str) -> dict:
    return {"notification": {"consentId": consent_id, "status": "REVOKED"}}


async def _lab(make_member_key, owner_conn, hfr=HFR_A, name="R1 Callback Lab – TEST ONLY"):
    import app.abdm.worker  # noqa: F401 — every inbox handler registered, as in the worker process
    lab = await receivable_lab(make_member_key, owner_conn, name)
    await lab_with_hfr(owner_conn, lab.member_id, hfr)
    return lab


async def _events(owner_conn, consent_id):
    return (await owner_conn.execute(text("SELECT status::text FROM abdm_consent_events WHERE consent_id = :c "
                                          "ORDER BY seq"), {"c": consent_id})).scalars().all()


# ================================================================================================ P-12
async def test_an_unauthenticated_post_never_uses_up_a_request_id(fake_gateway, make_member_key, owner_conn):
    """P-12 / security I-3 / data D3: a post with no token and request id X, then ABDM's genuine REVOKE with X."""
    from app.abdm import inbox
    await _lab(make_member_key, owner_conn)
    rid = str(uuid.uuid4())
    assert await _post(fake_gateway, CONSENT_PATH, _revoke_body("consent-p12"), request_id=rid, token=None) == 202
    assert await _post(fake_gateway, CONSENT_PATH, _revoke_body("consent-p12"), request_id=rid) == 202
    await inbox.run_once()
    assert await _events(owner_conn, "consent-p12") == ["REVOKED"]


async def test_abdms_retry_after_a_temporary_drop_is_processed(fake_gateway, make_member_key, owner_conn):
    """P-12: dropped FOREIGN_FACILITY (the lab's HFR id was approved a minute later); ABDM re-sends with the SAME id."""
    from app.abdm import inbox
    lab = await _lab(make_member_key, owner_conn, hfr=HFR_A)
    rid = str(uuid.uuid4())
    assert await _post(fake_gateway, CONSENT_PATH, _revoke_body("consent-p12b"), request_id=rid, hip=HFR_B) == 202
    await lab_with_hfr(owner_conn, lab.member_id, HFR_B)
    assert await _post(fake_gateway, CONSENT_PATH, _revoke_body("consent-p12b"), request_id=rid, hip=HFR_B) == 202
    await inbox.run_once()
    assert await _events(owner_conn, "consent-p12b") == ["REVOKED"]


async def test_dropped_rows_are_capped_and_counted_per_minute(fake_gateway, make_member_key, owner_conn,
                                                             monkeypatch):
    """Security minor / data M-10: drops keep at most ABDM_DROPPED_ROWS_PER_MINUTE metadata rows a minute per reason;
    every drop is counted (minute, kind, reason)."""
    from app.config import get_settings
    await _lab(make_member_key, owner_conn)
    monkeypatch.setattr(get_settings(), "ABDM_DROPPED_ROWS_PER_MINUTE", 5)
    monkeypatch.setattr(get_settings(), "ABDM_CALLBACK_FAILED_PER_IP_PER_MINUTE", 1000)
    for _ in range(30):
        assert await _post(fake_gateway, CONSENT_PATH, _revoke_body("c"), token=None) == 202
    rows = (await owner_conn.execute(text("SELECT count(*) FROM abdm_callbacks WHERE status = 'DROPPED'"))).scalar_one()
    counted = (await owner_conn.execute(text(
        "SELECT sum(count) FROM abdm_callback_drop_counts WHERE reason = 'NO_BEARER' AND kind = 'CONSENT_HIP_NOTIFY'"))
    ).scalar_one()
    assert (rows, counted) == (5, 30)


async def test_a_valid_revoke_is_processed_after_a_thousand_bad_posts_from_its_address(fake_gateway, make_member_key,
                                                                                       owner_conn, monkeypatch):
    """Coordinator ruling C-12: the limit never drops a post whose token is valid — genuine ABDM traffic shares its
    source with attackers (a proxy, ABDM's few gateway addresses). Junk past the limit only costs no rows."""
    from app.abdm import callbacks, inbox
    from app.config import get_settings
    await _lab(make_member_key, owner_conn)
    monkeypatch.setattr(get_settings(), "ABDM_CALLBACK_FAILED_PER_IP_PER_MINUTE", 3)
    # one minute for the whole loop: a slow machine crossing a minute boundary would reset the limit (seen once: 6 rows)
    monkeypatch.setattr(callbacks, "_minute", lambda: 1)
    for _ in range(1000):
        await _post(fake_gateway, CONSENT_PATH, _revoke_body("c"), token="garbage.token.here", client_ip="198.51.100.9")
    assert await _post(fake_gateway, CONSENT_PATH, _revoke_body("consent-c12"), client_ip="198.51.100.9") == 202
    await inbox.run_once()
    assert await _events(owner_conn, "consent-c12") == ["REVOKED"]
    rows = (await owner_conn.execute(text("SELECT count(*) FROM abdm_callbacks WHERE status = 'DROPPED'"))).scalar_one()
    counts = dict((await owner_conn.execute(text(
        "SELECT reason, sum(count) FROM abdm_callback_drop_counts GROUP BY reason"))).all())
    assert rows == 3 and counts == {"BAD_TOKEN": 3, "RATE_LIMITED": 997}


async def test_the_limit_keys_on_the_forwarded_address_only_behind_a_trusted_proxy(fake_gateway, make_member_key,
                                                                                   owner_conn, monkeypatch):
    """C-12: X-Forwarded-For counts only when the connecting hop is a configured trusted proxy; the proxy's own address
    (no forwarded hop) is never limited (fail open); a forged X-Forwarded-For from an untrusted hop is ignored."""
    from app.abdm.callbacks import source_address
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_TRUSTED_PROXIES", ["10.0.0.1"])

    class _Req:
        def __init__(self, peer, xff=None):
            self.client = type("C", (), {"host": peer})() if peer else None
            self.headers = {"x-forwarded-for": xff} if xff else {}
    assert source_address(_Req("10.0.0.1", "198.51.100.9")) == "198.51.100.9"
    assert source_address(_Req("10.0.0.1", "198.51.100.9, 10.0.0.1")) == "198.51.100.9"
    assert source_address(_Req("10.0.0.1")) is None                     # the proxy itself: not limited
    assert source_address(_Req("203.0.113.5", "198.51.100.9")) == "203.0.113.5"   # a forged header is ignored
    assert source_address(_Req(None)) is None
    assert source_address(_Req("10.0.0.1", "not-an-address")) is None


# ================================================================================================ P-13
@pytest.mark.parametrize("offsets", [
    {"exp": 10 * 365 * 86_400},                     # a ten-year token
    {"iat": 120, "exp": 300},                       # issued in the future
    {"iat": None},                                  # no iat at all
], ids=["ten-years", "future-iat", "no-iat"])
async def test_tokens_must_be_short_lived(fake_gateway, make_member_key, owner_conn, offsets):
    now = int(time.time())                          # at run time, not at collection
    claims = {k: (None if v is None else now + v) for k, v in offsets.items()}
    await _lab(make_member_key, owner_conn)
    assert await _post(fake_gateway, CONSENT_PATH, _revoke_body("consent-p13"),
                       token=_token(fake_gateway.state, **claims)) == 202
    row = (await owner_conn.execute(text("SELECT status::text, drop_reason::text FROM abdm_callbacks"))).one()
    assert tuple(row) == ("DROPPED", "TOKEN_LIFETIME")


async def test_a_ten_minute_token_is_accepted(fake_gateway, make_member_key, owner_conn):
    await _lab(make_member_key, owner_conn)
    now = int(time.time())
    await _post(fake_gateway, CONSENT_PATH, _revoke_body("consent-p13b"),
                token=_token(fake_gateway.state, iat=now - 30, exp=now + 570))
    row = (await owner_conn.execute(text("SELECT status::text FROM abdm_callbacks"))).scalar_one()
    assert row == "PENDING"


def test_abdm_cannot_be_enabled_outside_local_and_test_before_b8(monkeypatch):
    """P-13: until B8 a replayed real token could forge an HI request — so ABDM stays impossible to enable outside
    local/test with presence-only tokens (C-1's startup refusal, re-tested here on purpose: already true before)."""
    from pydantic import ValidationError

    from tests.test_abdm_callback_tokens import _settings
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    with pytest.raises(ValidationError, match="ABDM_CALLBACK_TOKEN_VERIFY=JWT"):
        _settings(ENVIRONMENT="production", ABDM_ENABLED=True, ABDM_CLIENT_ID="x", ABDM_CLIENT_SECRET="y",
                  ABDM_CALLBACK_PUBLIC_BASE_URL="https://ours.example/abdm", ABDM_CALLBACK_TOKEN_VERIFY="PRESENCE")


# ================================================================================================ P-16
class _AnswerThenTimeout(httpx.AsyncBaseTransport):
    """Forwards to the fake (which posts its callback in-line and it is fully received), then our deadline passes for
    one op: raised at once, never waited for — a 1-second deadline that also covered the in-line callback cancelled
    the callback itself whenever the host took over a second to take it (coordinator's full runs, 2026-12-02)."""

    def __init__(self, inner, op_path: str):
        self.inner, self.op_path, self.hit = inner, op_path, 0

    async def handle_async_request(self, request):
        response = await self.inner.handle_async_request(request)
        if request.url.path == self.op_path and self.hit == 0:
            self.hit += 1
            raise TimeoutError                  # what asyncio.timeout raises when ABDM_HTTP_TIMEOUT_SECONDS passes
        return response


async def test_an_answer_that_arrives_during_the_retry_wait_is_processed_once(client, make_member_key, owner_conn,
                                                                              fake_gateway, monkeypatch):
    """P-16 / data D4: ABDM took GENERATE_LINK_TOKEN and answered, but our read timed out (the row waits to retry).
    The answer is still matched and processed, the retry is cancelled, its body is kept."""
    from app.abdm import client as abdm_client
    from app.abdm import dispatcher, inbox
    from app.abdm.operations import SPECS, Op
    from app.outbox.worker import run_once
    _w, _order_id, _rep = await abdm_order(client, make_member_key, owner_conn, "+919812321001")
    patient = await patient_answers(client, "+919812321001")
    abdm_client.set_transport_for_tests(_AnswerThenTimeout(abdm_client.transport(),
                                                           SPECS[Op.GENERATE_LINK_TOKEN].path))
    await patient_verifies(client, patient)
    for _ in range(5):
        await run_once()
    await dispatcher.run_once()
    await inbox.run_once()
    [row] = await ledger(owner_conn, "GENERATE_LINK_TOKEN")
    assert row["status"] == "ANSWERED"
    cb = (await owner_conn.execute(text("SELECT status::text, body_encrypted IS NOT NULL FROM abdm_callbacks WHERE "
                                        "kind = 'ON_GENERATE_TOKEN'"))).one()
    assert tuple(cb) == ("DONE", True)
    await move_ledger_due(owner_conn)
    await dispatcher.run_once()
    assert len(fake_gateway.received("GENERATE_LINK_TOKEN")) == 1                      # never sent again
    assert (await owner_conn.execute(text("SELECT count(*) FROM abdm_link_tokens"))).scalar_one() == 1


async def test_a_callback_of_another_kind_changes_nothing(client, make_member_key, owner_conn, fake_gateway):
    """P-16 / data D6: an ON_CARECONTEXT naming our GENERATE_LINK_TOKEN request is dropped KIND_MISMATCH: the care
    context is never marked LINKED and the patient never reads "added"."""
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, "+919812321011")
    patient = await patient_answers(client, "+919812321011")
    await fake_gateway.control.post("/_control/chaos", json={"hold": True})
    await patient_verifies(client, patient)
    await drain()
    [tok] = await ledger(owner_conn, "GENERATE_LINK_TOKEN")
    assert tok["status"] == "ACCEPTED"
    await fake_gateway.control.post("/_control/chaos", json={"hold": False})
    await fake_gateway.control.post("/_control/callback", json={
        "kind": "ON_CARECONTEXT", "hip": HFR_A, "body": {"status": "SUCCESS", "response": {"requestId": str(tok["id"])}}})
    await drain()
    dropped = (await owner_conn.execute(text("SELECT drop_reason::text, body_encrypted IS NULL, attempts FROM "
                                             "abdm_callbacks WHERE kind = 'ON_CARECONTEXT'"))).one()
    # dropped AT RECEIPT (mutant R-K01): never stored with a body, never processed
    assert tuple(dropped) == ("KIND_MISMATCH", True, 0)
    state = (await owner_conn.execute(text("SELECT state::text FROM abdm_care_contexts WHERE order_id = :o"),
                                      {"o": order_id})).scalar_one()
    assert state != "LINKED"
    view = (await client.get("/api/v1/patient/order/abha", headers=patient)).json()
    assert view["publish_status"] != "ADDED"
    [tok] = await ledger(owner_conn, "GENERATE_LINK_TOKEN")
    assert tok["status"] == "ACCEPTED"


async def test_a_callback_for_a_request_still_sending_waits_one_second(fake_gateway, make_member_key, owner_conn,
                                                                     no_publish_gates):
    """Data K03 (ledger Ruling A4-3): our "accepted" bookkeeping has not committed yet → retried in 1 s, not dropped."""
    from app.abdm import inbox
    await _lab(make_member_key, owner_conn)
    rid = await insert_request(owner_conn, status="SENDING", attempts=1)
    await fake_gateway.control.post("/_control/callback", json={
        "kind": "ON_CARECONTEXT", "hip": HFR_A, "body": {"status": "SUCCESS", "response": {"requestId": str(rid)}}})
    await inbox.run_once()
    cb = (await owner_conn.execute(text("SELECT status::text, available_at > now() FROM abdm_callbacks"))).one()
    assert tuple(cb) == ("PENDING", True)
    await owner_conn.execute(text("UPDATE abdm_requests SET status = 'ACCEPTED' WHERE id = :i"), {"i": rid})
    await owner_conn.execute(text("UPDATE abdm_callbacks SET available_at = now() - interval '1 second'"))
    await inbox.run_once()
    assert (await owner_conn.execute(text("SELECT status::text FROM abdm_callbacks"))).scalar_one() == "DONE"
    assert (await owner_conn.execute(text("SELECT status::text FROM abdm_requests"))).scalar_one() == "ANSWERED"


async def test_a_callback_whose_request_failed_after_receipt_is_dropped(fake_gateway, make_member_key, owner_conn,
                                                                       no_publish_gates):
    """Data K05: the row turned FAILED (or NO_ANSWER) between receipt and processing → dropped, nothing changes."""
    from app.abdm import inbox
    await _lab(make_member_key, owner_conn)
    for final in ("FAILED", "NO_ANSWER"):
        rid = await insert_request(owner_conn, status="ACCEPTED", attempts=1)
        await fake_gateway.control.post("/_control/callback", json={
            "kind": "ON_CARECONTEXT", "hip": HFR_A,
            "body": {"status": "SUCCESS", "response": {"requestId": str(rid)}}})
        await owner_conn.execute(text("UPDATE abdm_requests SET status = :s WHERE id = :i"), {"s": final, "i": rid})
        await inbox.run_once()
        cb = (await owner_conn.execute(text("SELECT status::text, drop_reason::text FROM abdm_callbacks WHERE "
                                            "response_request_id = :i"), {"i": rid})).one()
        assert tuple(cb) == ("DROPPED", "UNKNOWN_REQUEST")
        assert (await owner_conn.execute(text("SELECT status::text FROM abdm_requests WHERE id = :i"), {"i": rid})
                ).scalar_one() == final


async def test_the_inbox_commits_nothing_when_its_final_fence_fails(fake_gateway, make_member_key, owner_conn,
                                                                   monkeypatch):
    """Security minor M-7: a handler that outlived its lease (another worker re-claimed the row) commits nothing."""
    from app.abdm import inbox
    from app.abdm.models import AbdmConsentEvent, ConsentStatus
    from app.abdm.operations import CallbackKind
    await _lab(make_member_key, owner_conn)

    async def slow(db, row, body):
        db.add(AbdmConsentEvent(consent_id="consent-fence", status=ConsentStatus.REVOKED, callback_id=row.id))
        await db.flush()
        await owner_conn.execute(text("UPDATE abdm_callbacks SET attempts = attempts + 1 WHERE id = :i"),
                                 {"i": row.id})          # a second worker re-claimed it meanwhile
    monkeypatch.setitem(inbox.HANDLERS, CallbackKind.SMS_ON_NOTIFY, slow)
    await insert_callback(owner_conn, kind="SMS_ON_NOTIFY", body="{}")
    await inbox.run_once()
    assert await _events(owner_conn, "consent-fence") == []


# ================================================================================================ P-19
class _Hung(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request):
        await asyncio.sleep(3600)


async def test_a_hung_gateway_never_holds_the_inbox(owner_conn, monkeypatch, no_publish_gates, fake_gateway):
    """P-19 / data D8: twelve due outgoing rows hang (1 s deadline each); a callback that needs no gateway call is
    processed within 1 s, and the loop stops promptly."""
    from app.abdm import client as abdm_client
    from app.abdm import inbox
    from app.abdm import worker as abdm_worker
    from app.abdm.operations import CallbackKind
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_HTTP_TIMEOUT_SECONDS", 1.0)
    abdm_client.set_transport_for_tests(_Hung())
    for _ in range(12):
        await insert_request(owner_conn, op="CONSENT_ON_NOTIFY")
    done = []

    async def handler(db, row, body):
        done.append(time.monotonic())
    monkeypatch.setitem(inbox.HANDLERS, CallbackKind.SMS_ON_NOTIFY, handler)
    stop = asyncio.Event()
    task = asyncio.create_task(abdm_worker.run(stop))
    await asyncio.sleep(0.5)
    t0 = time.monotonic()
    await insert_callback(owner_conn, kind="SMS_ON_NOTIFY", body="{}")
    for _ in range(100):
        if done:
            break
        await asyncio.sleep(0.05)
    t_stop = time.monotonic()
    stop.set()
    await asyncio.wait_for(task, timeout=20)
    assert done and done[0] - t0 < 1.0
    assert time.monotonic() - t_stop < 2.5


async def test_timeouts_pause_the_host_and_a_pass_takes_at_most_n_rows(owner_conn, monkeypatch, no_publish_gates,
                                                                       fake_gateway):
    """P-19: two timeouts in a row pause the gateway host (with back-off); one pass sends at most
    ABDM_DISPATCH_ROWS_PER_PASS rows."""
    from app.abdm import backoff, dispatcher
    from app.abdm import client as abdm_client
    from app.config import get_settings
    from app.db import SessionLocal
    monkeypatch.setattr(get_settings(), "ABDM_HTTP_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(get_settings(), "ABDM_DISPATCH_ROWS_PER_PASS", 3)
    abdm_client.set_transport_for_tests(_Hung())
    for _ in range(6):
        await insert_request(owner_conn, op="CONSENT_ON_NOTIFY")
    assert await dispatcher.run_once() <= 3
    async with SessionLocal() as s:
        assert (await backoff.host_status(s))["gateway"] == "PAUSED"
    sent = (await owner_conn.execute(text("SELECT count(*) FROM abdm_requests WHERE attempts > 0"))).scalar_one()
    assert sent == 2                                   # paused after the second timeout: the third row waits


async def test_one_dispatcher_pass_sends_at_most_n_rows(owner_conn, monkeypatch, no_publish_gates, fake_gateway):
    """P-19 (mutant R-K06): with a healthy gateway one pass sends exactly ABDM_DISPATCH_ROWS_PER_PASS rows; the rest
    wait for the next pass (the other lanes are never starved by a long queue)."""
    from app.abdm import dispatcher
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_DISPATCH_ROWS_PER_PASS", 3)
    for _ in range(6):
        await insert_request(owner_conn, op="CONSENT_ON_NOTIFY")
    assert await dispatcher.run_once() == 3
    sent = (await owner_conn.execute(text("SELECT count(*) FROM abdm_requests WHERE attempts > 0"))).scalar_one()
    assert sent == 3


async def test_genuine_callbacks_never_count_towards_the_failed_post_limit(client, owner_conn, fake_gateway,
                                                                          monkeypatch, no_publish_gates):
    """C-12 (mutant R-C02): only FAILED posts count towards a source's limit — after many genuine callbacks from one
    address, a broken post from it is still recorded (not silenced)."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_CALLBACK_FAILED_PER_IP_PER_MINUTE", 2)
    for n in range(4):
        r = await fake_gateway.control.post("/_control/consent/revoke", json={"consent_id": f"c13-{n}",
                                                                             "hip_id": HFR_A})
        assert r.status_code == 200 and r.json()["status"] == 202
    r = await client.post("/abdm/api/v3/consent/request/hip/notify", content=b"{}",
                          headers={"REQUEST-ID": "11111111-1111-4111-8111-111111111111", "X-HIP-ID": HFR_A})
    assert r.status_code == 202
    reasons = (await owner_conn.execute(text("SELECT drop_reason::text FROM abdm_callbacks WHERE request_id = "
                                             "'11111111-1111-4111-8111-111111111111'"))).scalars().all()
    assert reasons == ["NO_BEARER"]


async def test_sustained_throttling_never_uses_up_attempts(fake_gateway, owner_conn, no_publish_gates, monkeypatch):
    """P-19 / data D13: ABDM-1022 again and again: the row waits (never FAILED ATTEMPTS_EXHAUSTED); past the overall
    cap it ends EXPIRED_THROTTLED for the operator."""
    from app.abdm import dispatcher
    rid = await insert_request(owner_conn, op="LINK_CARE_CONTEXT")
    await fake_gateway.control.post("/_control/error-next", json={"op": "LINK_CARE_CONTEXT", "http_status": 429,
                                                                  "code": "ABDM-1022", "times": 20})
    for _ in range(12):
        await move_ledger_due(owner_conn)
        await dispatcher.run_once()
    row = (await owner_conn.execute(text("SELECT status::text, last_error FROM abdm_requests WHERE id = :i"),
                                    {"i": rid})).one()
    assert row[0] == "QUEUED" and row[1] != "ATTEMPTS_EXHAUSTED"
    await owner_conn.execute(text("UPDATE abdm_requests SET throttled_since = now() - interval '3 hours' WHERE id = :i"),
                             {"i": rid})
    await move_ledger_due(owner_conn)
    await dispatcher.run_once()
    assert (await owner_conn.execute(text("SELECT status::text FROM abdm_requests WHERE id = :i"), {"i": rid})
            ).scalar_one() == "EXPIRED_THROTTLED"


async def test_a_persistent_1016_sends_at_most_twice(fake_gateway, owner_conn, no_publish_gates):
    """P-19 / data D14: one replacement row per original, with a delay, then CLOCK_SKEW for the operator — never a
    storm."""
    from app.abdm import dispatcher
    await insert_request(owner_conn, op="LINK_CARE_CONTEXT")
    await fake_gateway.control.post("/_control/error-next", json={"op": "LINK_CARE_CONTEXT", "http_status": 404,
                                                                  "code": "ABDM-1016", "times": 200})
    for _ in range(5):
        await dispatcher.run_once()
    await move_ledger_due(owner_conn)
    for _ in range(5):
        await dispatcher.run_once()
    rows = await ledger(owner_conn, "LINK_CARE_CONTEXT")
    assert len(fake_gateway.received("LINK_CARE_CONTEXT")) == 2 and len(rows) == 2
    assert [r["status"] for r in rows] == ["FAILED", "FAILED"] and rows[1]["last_error"] == "CLOCK_SKEW"


async def test_the_operator_can_retry_a_failed_row_only_once(client, operator_key, owner_conn, no_publish_gates):
    """Data M-6: two retries of one FAILED row (two idempotency keys) make ONE new row."""
    rid = await insert_request(owner_conn, op="LINK_CARE_CONTEXT", status="FAILED", attempts=1)
    headers = {"X-API-Key": operator_key.raw, "X-Actor-Id": "ops:test"}
    first = await client.post(f"/api/v1/admin/abdm/requests/{rid}/retry",
                              headers={**headers, "Idempotency-Key": str(uuid.uuid4())})
    second = await client.post(f"/api/v1/admin/abdm/requests/{rid}/retry",
                               headers={**headers, "Idempotency-Key": str(uuid.uuid4())})
    assert first.status_code == 201, first.text
    assert second.status_code == 409 and second.json()["detail"]["code"] == "ALREADY_RETRIED"
    assert (await owner_conn.execute(text("SELECT count(*) FROM abdm_requests WHERE retry_of_request_id = :i"),
                                     {"i": rid})).scalar_one() == 1


class _Drip(httpx.AsyncByteStream):
    async def __aiter__(self):
        for ch in b'{"keys": []}' + b" " * 8:
            await asyncio.sleep(0.4)
            yield bytes([ch])


async def test_a_dripping_jwks_respects_one_deadline(monkeypatch):
    """P-19 / data D16 (DONT-DO #C2): ONE deadline for the whole JWKS fetch, not a per-read timeout."""
    from app.abdm import client as abdm_client
    from app.abdm import tokens
    from app.config import get_settings
    s = get_settings()
    for name, value in (("ABDM_CALLBACK_TOKEN_VERIFY", "JWT"), ("ABDM_CALLBACK_TOKEN_ISSUER", "iss"),
                        ("ABDM_CALLBACK_TOKEN_AUDIENCE", "aud"), ("ABDM_CALLBACK_TOKEN_PUBLIC_KEYS", []),
                        ("ABDM_CALLBACK_JWKS_URL", "http://jwks.test/keys"), ("ABDM_HTTP_TIMEOUT_SECONDS", 1.0)):
        monkeypatch.setattr(s, name, value)
    abdm_client.set_transport_for_tests(httpx.MockTransport(lambda r: httpx.Response(200, stream=_Drip())))
    tokens.reset_cache()
    now = int(time.time())
    token = ".".join([_b64(json.dumps({"alg": "RS256", "kid": "k-new"}).encode()),
                      _b64(json.dumps({"iss": "iss", "aud": "aud", "iat": now, "exp": now + 60}).encode()),
                      _b64(b"x" * 256)])
    t0 = time.monotonic()
    try:
        reason = await tokens.verifier().verify(token)
    finally:
        abdm_client.set_transport_for_tests(None)
        tokens.reset_cache()
    assert time.monotonic() - t0 < 1.8 and reason == "BAD_TOKEN"


def test_the_abdm_client_ignores_proxy_environment_variables(monkeypatch):
    """Security minor M-6: a stray HTTPS_PROXY never carries ABHA traffic; a proxy is used only when set explicitly."""
    from app.abdm import client as abdm_client
    from app.config import get_settings
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:9")
    assert abdm_client._http().trust_env is False
    monkeypatch.setattr(get_settings(), "ABDM_HTTP_PROXY", "http://127.0.0.1:3128")
    assert abdm_client._http().trust_env is False and abdm_client.proxy() == "http://127.0.0.1:3128"


async def test_discovery_bodies_are_purged_after_the_retention_period(fake_gateway, make_member_key, owner_conn):
    """Security minor M-4 (DPDP data minimisation): a processed DISCOVER / LINK_INIT body (whoever searched: name,
    gender, birth year, mobile, ABHA address) is removed after ABDM_DISCOVERY_RETENTION_DAYS; the metadata stays; a
    younger one and other kinds keep theirs. NOTE: written after its code (round1-red.log); proven by a mutation."""
    from app.abdm import retention
    old = await insert_callback(owner_conn, kind="DISCOVER", status="DONE", body='{"patient": {"name": "X"}}')
    young = await insert_callback(owner_conn, kind="LINK_INIT", status="DONE", body="{}")
    consent = await insert_callback(owner_conn, kind="CONSENT_HIP_NOTIFY", status="DONE", body="{}")
    await owner_conn.execute(text("ALTER TABLE abdm_callbacks DISABLE TRIGGER trg_abdm_callbacks_legal"))
    try:
        await owner_conn.execute(text("UPDATE abdm_callbacks SET received_at = now() - interval '8 days' "
                                      "WHERE id IN (:a, :c)"), {"a": old, "c": consent})
    finally:
        await owner_conn.execute(text("ALTER TABLE abdm_callbacks ENABLE TRIGGER trg_abdm_callbacks_legal"))
    assert await retention.purge() >= 1
    rows = {r[0]: (r[1], r[2]) for r in (await owner_conn.execute(text(
        "SELECT id, body_encrypted IS NULL, body_purged_at IS NOT NULL FROM abdm_callbacks"))).all()}
    assert rows[old] == (True, True) and rows[young] == (False, False) and rows[consent] == (False, False)
