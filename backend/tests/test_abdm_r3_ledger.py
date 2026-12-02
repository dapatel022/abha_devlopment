"""Plan 06 review round 3 — the ledger, the host state, the replay store, signatures and transfers (fix list D-1, D-2,
T-2, T-3, the round-3 data minors M-3/M-4/M-5 and the security minors M-4/M-6).

- D-1: an answer to a LAST attempt whose read timed out (or met a proxy's 504) is processed — driven through the REAL
  transport (ABDM takes the request, our side sees the failure), never by setting the row's state by hand.
- D-2: a success clears the ABDM-1016 streak (D3-03); an expired replay-store token is purged on the next pass (D3-13);
  a report CORRECTED between pages is never pushed (D3-22 = T-4 report_current_ignores_superseded).
- T-2: a consent detail signed by another key, changed after signing, or "signed" with random bytes is stored
  unverified and serves nothing.
- T-3: the replay store keeps a token until greatest(exp, now) + the token's maximum lifetime + leeway + 5 minutes on the
  DATABASE clock; a token already expired by the database clock is refused; a host/database clock gap beyond the leeway
  is an operator alert, recorded once per episode.
- Data M-3/M-5: the inline ABHA calls count timeouts and 1016s into the host's state and fail fast while it is paused;
  the 1016 streak is "in a row" (any other answer resets it) and fenced to the claim.
- Security M-4: the HIU is told TRANSFERRED only when at least one page went. M-6 / data M-4: settings refused at start.

Each test was written BEFORE its fix and run on the code before it (round3-red.log)."""

from __future__ import annotations

import base64
import os
import time as _time
import types
import uuid

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import text

from tests.abdm_helpers import drain, insert_request, ledger


class _AnswerThenFail(httpx.AsyncBaseTransport):
    """ABDM TAKES the request (the fake answers it and will call back) but our side sees a failure: a read timeout or a
    front proxy's 504 (the data reviewer's probe P1a/P1b)."""

    def __init__(self, inner, path, mode):
        self.inner, self.path, self.mode = inner, path, mode

    async def handle_async_request(self, request):
        response = await self.inner.handle_async_request(request)
        if request.url.path.endswith(self.path):
            await response.aread()
            if self.mode == "timeout":
                raise httpx.ReadTimeout("read timed out", request=request)
            return httpx.Response(504, content=b"<html>Gateway Time-out</html>", request=request)
        return response


# ================================================================================================ D-1
@pytest.mark.parametrize("mode", ["timeout", "504"])
async def test_d1_an_answer_to_a_last_attempt_with_no_answer_is_processed(client, make_member_key, owner_conn,
                                                                           fake_gateway, monkeypatch, mode):
    from app.abdm import client as abdm_client
    from app.abdm import dispatcher, inbox
    from app.abdm.operations import SPECS, Op
    from app.config import get_settings
    from app.outbox.worker import run_once
    from tests.abdm_helpers import abdm_order, patient_answers, patient_verifies
    phone = "+919812342001" if mode == "timeout" else "+919812342002"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone)
    monkeypatch.setattr(get_settings(), "ABDM_MAX_ATTEMPTS", 1)
    abdm_client.set_transport_for_tests(_AnswerThenFail(abdm_client.transport(), SPECS[Op.GENERATE_LINK_TOKEN].path,
                                                        mode))
    await patient_verifies(client, patient)
    for _ in range(5):
        await run_once()
    await dispatcher.run_once()
    [row] = await ledger(owner_conn, "GENERATE_LINK_TOKEN")
    assert (row["status"], row["attempts"], row["last_error"]) == ("FAILED", 1, "NO_ANSWER")
    await inbox.run_once()
    callbacks = (await owner_conn.execute(text("SELECT status::text, drop_reason::text FROM abdm_callbacks WHERE kind = "
                                               "'ON_GENERATE_TOKEN'"))).all()
    assert [tuple(c) for c in callbacks] == [("DONE", None)]
    await drain()
    assert (await owner_conn.execute(text("SELECT state::text FROM abdm_care_contexts WHERE order_id = :o"),
                                     {"o": order_id})).scalar_one() == "LINKED"


async def test_d1_an_abdm_error_answer_is_not_no_answer(fake_gateway, owner_conn, no_publish_gates, monkeypatch):
    """A refusal ABDM itself answered (a 400 with its code) is an answer — never NO_ANSWER."""
    from app.abdm import dispatcher
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_MAX_ATTEMPTS", 1)
    rid = await insert_request(owner_conn, op="CONSENT_ON_NOTIFY")
    await fake_gateway.control.post("/_control/error-next", json={"op": "CONSENT_ON_NOTIFY", "http_status": 400,
                                                                  "code": "ABDM-1001", "times": 1})
    await dispatcher.run_once()
    row = (await owner_conn.execute(text("SELECT status::text, last_error FROM abdm_requests WHERE id = :i"),
                                    {"i": rid})).one()
    assert tuple(row) == ("FAILED", None)


# ================================================================================================ D3-03, M-5
async def _pause_row(owner_conn, host="gateway"):
    return (await owner_conn.execute(text(
        "SELECT consecutive_1016, paused_until > now() AS on FROM abdm_host_pauses WHERE host = :h"), {"h": host})
    ).mappings().one_or_none()


async def _errors(fake, op, status, code, times=1):
    await fake.control.post("/_control/error-next", json={"op": op, "http_status": status, "code": code, "times": times})


async def test_d3_03_a_success_clears_the_1016_streak(fake_gateway, owner_conn, no_publish_gates):
    """Two 1016s, a success, then one 1016 → no pause (a success ends the streak)."""
    from app.abdm import dispatcher
    for _ in range(4):
        await insert_request(owner_conn, op="CONSENT_ON_NOTIFY")
    await _errors(fake_gateway, "CONSENT_ON_NOTIFY", 404, "ABDM-1016", 2)
    await dispatcher.run_once(limit=2)
    await dispatcher.run_once(limit=1)                         # success
    await _errors(fake_gateway, "CONSENT_ON_NOTIFY", 404, "ABDM-1016", 1)
    await dispatcher.run_once(limit=1)
    row = await _pause_row(owner_conn)
    assert row["consecutive_1016"] == 1 and not row["on"]


async def test_m5_any_other_answer_ends_the_1016_streak(fake_gateway, owner_conn, no_publish_gates):
    """1016, 400, 1016, 1016 → not three in a row: no pause."""
    from app.abdm import dispatcher
    for _ in range(4):
        await insert_request(owner_conn, op="CONSENT_ON_NOTIFY")
    for status, code in ((404, "ABDM-1016"), (400, "ABDM-1001"), (404, "ABDM-1016"), (404, "ABDM-1016")):
        await _errors(fake_gateway, "CONSENT_ON_NOTIFY", status, code)
        await dispatcher.run_once(limit=1)
    row = await _pause_row(owner_conn)
    assert row["consecutive_1016"] == 2 and not row["on"]


async def test_m5_a_1016_recorded_after_the_lease_was_lost_counts_nothing(fake_gateway, owner_conn, no_publish_gates):
    """The 1016 increment is fenced to the claim: a worker whose row was taken by another (its lease ran out) writes
    nothing — not even the streak."""
    from app.abdm import dispatcher
    from app.abdm.client import Exchange
    from app.abdm.errors import parse_error
    await insert_request(owner_conn, op="CONSENT_ON_NOTIFY")
    first = await dispatcher.claim()
    await owner_conn.execute(text("ALTER TABLE abdm_requests DISABLE TRIGGER USER"))
    try:                                                       # time passes: the first lease ran out
        await owner_conn.execute(text("UPDATE abdm_requests SET leased_until = now() - interval '1 second'"))
    finally:
        await owner_conn.execute(text("ALTER TABLE abdm_requests ENABLE TRIGGER USER"))
    second = await dispatcher.claim()
    assert second is not None and second.attempts == first.attempts + 1
    body = b'{"error": {"code": "ABDM-1016", "message": "x"}}'
    assert await dispatcher.record(first, Exchange(404, body, parse_error(404, body))) is False
    row = await _pause_row(owner_conn)
    assert row is None or row["consecutive_1016"] == 0


# ================================================================================================ data M-3
async def test_m3_inline_abha_calls_count_timeouts_and_fail_fast_while_paused(client, make_member_key, owner_conn,
                                                                             fake_gateway, monkeypatch):
    from app.abdm import client as abdm_client
    from app.abdm.operations import SPECS
    from app.config import get_settings
    from tests.abdm_helpers import abdm_order
    from tests.test_patient_links import open_order
    s = get_settings()
    for name in ("ABHA_VERIFY_OTP_PER_ORDER_PER_DAY", "ABHA_VERIFY_PATIENT_OTP_PER_ABHA_PER_DAY",
                 "ABHA_VERIFY_PATIENT_OTP_PER_PHONE_PER_ABHA_PER_DAY"):
        monkeypatch.setattr(s, name, 50)
    abha_paths = {spec.path for spec in SPECS.values() if spec.host == "abha"}
    calls = []

    class Hung(httpx.AsyncBaseTransport):
        def __init__(self, inner):
            self.inner = inner

        async def handle_async_request(self, request):
            if any(request.url.path.endswith(p) for p in abha_paths):
                calls.append(request.url.path)
                raise httpx.ReadTimeout("hung", request=request)
            return await self.inner.handle_async_request(request)
    phone = "+919812342011"
    await abdm_order(client, make_member_key, owner_conn, phone)
    abdm_client.set_transport_for_tests(Hung(abdm_client.transport()))
    patient = await open_order(client, phone)
    for _ in range(s.ABDM_TIMEOUT_PAUSE_AFTER):
        r = await client.post("/api/v1/patient/order/abha/verify/start", json={"method": "ABHA_NUMBER"},
                              headers=patient)
        assert r.status_code in (502, 503), r.text
    seen = len(calls)
    r = await client.post("/api/v1/patient/order/abha/verify/start", json={"method": "ABHA_NUMBER"}, headers=patient)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "ABHA_SERVICE_UNAVAILABLE", r.text
    assert "few minutes" in r.json()["detail"]["message"]
    assert len(calls) == seen                                  # failed fast: nothing sent to the hung host
    row = (await owner_conn.execute(text("SELECT reason_code FROM abdm_host_pauses WHERE host = 'abha'"))).scalar_one()
    assert row == "TIMEOUT"


async def test_m3_inline_abha_1016s_pause_the_host_for_clock_skew(client, make_member_key, owner_conn, fake_gateway,
                                                                  monkeypatch):
    from app.config import get_settings
    from tests.abdm_helpers import abdm_order
    from tests.test_patient_links import open_order
    s = get_settings()
    for name in ("ABHA_VERIFY_OTP_PER_ORDER_PER_DAY", "ABHA_VERIFY_PATIENT_OTP_PER_ABHA_PER_DAY",
                 "ABHA_VERIFY_PATIENT_OTP_PER_PHONE_PER_ABHA_PER_DAY"):
        monkeypatch.setattr(s, name, 50)
    phone = "+919812342012"
    await abdm_order(client, make_member_key, owner_conn, phone)
    await _errors(fake_gateway, "ABHA_CERT", 404, "ABDM-1016", s.ABDM_CLOCK_SKEW_AFTER)
    patient = await open_order(client, phone)
    for _ in range(s.ABDM_CLOCK_SKEW_AFTER):
        await client.post("/api/v1/patient/order/abha/verify/start", json={"method": "ABHA_NUMBER"}, headers=patient)
    row = (await owner_conn.execute(text("SELECT reason_code, paused_until > now() FROM abdm_host_pauses WHERE host = "
                                         "'abha'"))).one()
    assert tuple(row) == ("CLOCK_SKEW", True)


# ================================================================================================ T-3
def _send_token(fake, token, body, rid=None):
    from tests.test_abdm_r1_callbacks import CONSENT_PATH
    from tests.test_abdm_r2_security import _send
    return _send(fake, CONSENT_PATH, body, token=token, request_id=rid or str(uuid.uuid4()))


async def _callback_row(owner_conn, rid):
    r = (await owner_conn.execute(text("SELECT status::text, drop_reason::text FROM abdm_callbacks WHERE request_id = "
                                       ":r"), {"r": rid})).first()
    return tuple(r) if r else None


async def test_t3_a_token_is_kept_while_the_api_could_still_accept_it(fake_gateway, make_member_key, owner_conn):
    from app.config import get_settings
    from tests.test_abdm_r1_callbacks import _lab, _token
    await _lab(make_member_key, owner_conn)
    s = get_settings()
    exp = int(_time.time()) + 120
    await _send_token(fake_gateway, _token(fake_gateway.state, exp=exp),
                      {"notification": {"status": "REVOKED", "consentId": "t3-keep"}})
    kept = (await owner_conn.execute(text(
        "SELECT extract(epoch FROM expires_at) - :exp FROM abdm_callback_tokens_seen ORDER BY first_seen_at DESC "
        "LIMIT 1"), {"exp": exp})).scalar_one()
    wanted = s.ABDM_CALLBACK_TOKEN_MAX_LIFETIME_SECONDS + s.ABDM_CALLBACK_TOKEN_LEEWAY_SECONDS + 300
    assert abs(float(kept) - wanted) < 3
    # A token whose exp just passed (inside the leeway) is kept from NOW, not from its exp (greatest(exp, now)).
    await _send_token(fake_gateway, _token(fake_gateway.state, iat=int(_time.time()) - 100, exp=int(_time.time()) - 20),
                      {"notification": {"status": "REVOKED", "consentId": "t3-keep-late"}})
    from_now = (await owner_conn.execute(text(
        "SELECT extract(epoch FROM expires_at - now()) FROM abdm_callback_tokens_seen ORDER BY first_seen_at DESC "
        "LIMIT 1"))).scalar_one()
    assert abs(float(from_now) - wanted) < 3


async def test_t3_with_the_host_clock_behind_a_token_expired_by_the_database_clock_is_refused(
        fake_gateway, make_member_key, owner_conn, monkeypatch):
    """Security I-4 (the reviewer's skew probe): the host runs 300 s behind the database. A token the host still
    accepts but that expired by the DATABASE clock is refused (TOKEN_EXPIRED) — so the same token with another body can
    never be accepted after the store forgot it."""
    from app.abdm import retention, tokens
    from tests.test_abdm_r1_callbacks import _lab, _token
    await _lab(make_member_key, owner_conn)
    real = _time.time()
    monkeypatch.setattr(tokens, "time", types.SimpleNamespace(time=lambda: _time.time() - 300,
                                                               monotonic=_time.monotonic))
    t = _token(fake_gateway.state, iat=int(real) - 400, exp=int(real) - 100)
    r1, r2 = str(uuid.uuid4()), str(uuid.uuid4())
    await _send_token(fake_gateway, t, {"notification": {"status": "REVOKED", "consentId": "skew-1"}}, r1)
    retention.reset_for_tests()
    await retention.purge()
    await _send_token(fake_gateway, t, {"notification": {"status": "REVOKED", "consentId": "skew-FORGED"}}, r2)
    assert await _callback_row(owner_conn, r1) == ("DROPPED", "TOKEN_EXPIRED")
    assert await _callback_row(owner_conn, r2) == ("DROPPED", "TOKEN_EXPIRED")


async def test_d3_13_an_expired_token_is_purged_on_the_next_pass(fake_gateway, make_member_key, owner_conn):
    """D3-13: a remembered token whose time is up goes on the next retention pass; a live one stays."""
    from app.abdm import retention
    from tests.test_abdm_r1_callbacks import _lab, _token
    await _lab(make_member_key, owner_conn)
    for cid in ("old", "live"):
        await _send_token(fake_gateway, _token(fake_gateway.state),
                          {"notification": {"status": "REVOKED", "consentId": f"d313-{cid}"}})
    rows = (await owner_conn.execute(text("SELECT token_sha256 FROM abdm_callback_tokens_seen ORDER BY first_seen_at "
                                          "DESC LIMIT 2"))).scalars().all()
    await owner_conn.execute(text("ALTER TABLE abdm_callback_tokens_seen DISABLE TRIGGER USER"))
    try:                                                       # time passes for the older one only
        await owner_conn.execute(text("UPDATE abdm_callback_tokens_seen SET expires_at = now() - interval '1 second' "
                                      "WHERE token_sha256 = :t"), {"t": rows[1]})
    finally:
        await owner_conn.execute(text("ALTER TABLE abdm_callback_tokens_seen ENABLE TRIGGER USER"))
    retention.reset_for_tests()
    await retention.run_once()
    left = set((await owner_conn.execute(text("SELECT token_sha256 FROM abdm_callback_tokens_seen WHERE token_sha256 = "
                                              "ANY(:t)"), {"t": list(rows)})).scalars())
    assert left == {rows[0]}


async def test_t3_a_clock_gap_is_one_operator_alert_per_episode(owner_conn, monkeypatch, operator_key, client):
    from app.abdm import clock
    monkeypatch.setattr(clock, "host_time", lambda: _time.time() - 300)
    for _ in range(3):
        await clock.check(force=True)
    detected = (await owner_conn.execute(text("SELECT count(*) FROM audit_events WHERE action = "
                                              "'abdm.clock_skew_detected'"))).scalar_one()
    status = await client.get("/api/v1/admin/abdm/status", headers={"X-API-Key": operator_key.raw,
                                                                    "X-Actor-Id": "ops:test"})
    assert status.json()["clock_skew"] is True
    monkeypatch.setattr(clock, "host_time", _time.time)
    for _ in range(2):
        await clock.check(force=True)
    cleared = (await owner_conn.execute(text("SELECT count(*) FROM audit_events WHERE action = "
                                             "'abdm.clock_skew_cleared'"))).scalar_one()
    assert (detected, cleared) == (1, 1)


def test_t3_the_token_lifetime_setting_is_bounded():
    """The database refuses a replay-store row more than 3 hours out (0075), so the setting that sizes it is bounded."""
    from app.config import Settings, get_settings
    with pytest.raises(ValidationError, match="ABDM_CALLBACK_TOKEN_MAX_LIFETIME_SECONDS"):
        Settings(_env_file=None, **{**get_settings().model_dump(), "ABDM_CALLBACK_TOKEN_MAX_LIFETIME_SECONDS": 3601})


# ================================================================================================ T-2
async def _artefact(owner_conn, consent_id):
    return (await owner_conn.execute(text("SELECT signature_verified FROM abdm_consent_artefacts WHERE consent_id = :c"),
                                     {"c": consent_id})).scalar_one()


@pytest.mark.parametrize("how", ["other-key", "changed-after-signing", "random-bytes"])
async def test_t2_a_bad_signature_serves_nothing(client, make_member_key, owner_conn, fake_gateway, how):
    from cryptography.hazmat.primitives.asymmetric import rsa

    from tests.test_abdm_r1_transfer import _bundles, _grant, _hi, _linked, _transfer
    phone = {"other-key": "+919812342021", "changed-after-signing": "+919812342022",
             "random-bytes": "+919812342023"}[how]
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, phone)
    consent_id = f"t2-{how}"
    extra = {}
    if how == "other-key":
        real = fake_gateway.state.consent_key
        fake_gateway.state.consent_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    elif how == "random-bytes":
        fake_gateway.state.consent_signature_override = base64.b64encode(os.urandom(256)).decode()
    else:
        extra = {"tamper_after_signing": True}
    await _grant(fake_gateway, [cc], consent_id=consent_id, **extra)
    if how == "other-key":
        fake_gateway.state.consent_key = real
    fake_gateway.state.consent_signature_override = None
    await drain()
    assert await _artefact(owner_conn, consent_id) is False
    txn = await _hi(fake_gateway, consent_id)
    await drain()
    t = await _transfer(owner_conn, txn)
    assert t["status"] == "REFUSED" and t["refuse_code"] == "CONSENT_UNVERIFIED"
    assert _bundles(fake_gateway, txn) == []


async def test_t2_a_good_signature_still_verifies(client, make_member_key, owner_conn, fake_gateway):
    from tests.test_abdm_r1_transfer import _grant, _linked
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812342024")
    await _grant(fake_gateway, [cc], consent_id="t2-good")
    await drain()
    assert await _artefact(owner_conn, "t2-good") is True


# ================================================================================================ D3-22, security M-4
async def test_d3_22_a_report_corrected_between_pages_is_never_pushed(client, make_member_key, owner_conn,
                                                                     fake_gateway, monkeypatch):
    """D3-22 / T-4 report_current_ignores_superseded (the data reviewer's P5): a report CORRECTED after page 1 was
    pushed — page 2 (its values from before the correction) is never pushed; the notify says REPORT_NOT_CURRENT."""
    from app.abdm import inbox, transfer
    from tests.results_helpers import H, correct
    from tests.test_abdm_r1_transfer import _bundles, _grant, _hi, _linked, _notify
    w, order_id, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812342031", chains=2)
    await _grant(fake_gateway, [cc], consent_id="r3-corr")
    await drain()
    txn = await _hi(fake_gateway, "r3-corr")
    await inbox.run_once()
    real_push = transfer.push_page
    pushed: list[int] = []

    async def push_then_correct(url, body):
        status = await real_push(url, body)
        pushed.append(body["pageNumber"])
        if body["pageNumber"] == 1:
            await correct(client, H(w.near), order_id, w.second["id"], tests=["HBA1C", "LIPID"])
        return status
    monkeypatch.setattr(transfer, "push_page", push_then_correct)
    await transfer.run_once()
    await drain()
    assert pushed == [1] and len(_bundles(fake_gateway, txn)) == 1
    descriptions = [s["description"] for n in _notify(fake_gateway) for s in n["statusResponses"]]
    assert "REPORT_NOT_CURRENT" in descriptions


async def test_m4_the_hiu_is_told_failed_when_no_page_went(client, make_member_key, owner_conn, fake_gateway,
                                                           monkeypatch):
    """Security M-4: every page was skipped (its report was corrected after the plan was made) → FAILED, never
    TRANSFERRED; the item says why."""
    from app.abdm import inbox, transfer
    from tests.results_helpers import H, correct
    from tests.test_abdm_r1_transfer import _bundles, _grant, _hi, _linked, _notify, _transfer
    w, order_id, rep, cc = await _linked(client, make_member_key, owner_conn, "+919812342032")
    await _grant(fake_gateway, [cc], consent_id="r3-none")
    await drain()
    txn = await _hi(fake_gateway, "r3-none")
    await inbox.run_once()
    real_prepare = transfer._prepare

    async def prepare_then_correct(transfer_id):
        plan = await real_prepare(transfer_id)
        await correct(client, H(w.near), order_id, rep["id"], tests=["CBC", "HBA1C", "LIPID"])
        return plan
    monkeypatch.setattr(transfer, "_prepare", prepare_then_correct)
    await transfer.run_once()
    monkeypatch.setattr(transfer, "_prepare", real_prepare)
    await drain()
    assert _bundles(fake_gateway, txn) == []
    assert (await _transfer(owner_conn, txn))["status"] == "FAILED"
    [note] = [n for n in _notify(fake_gateway)][-1:]
    assert note["sessionStatus"] == "FAILED"
    assert [s["description"] for s in note["statusResponses"]] == ["REPORT_NOT_CURRENT"]


# ================================================================================================ settings
def test_m6_abdm_production_only_with_a_production_environment(monkeypatch):
    from app.config import Settings, get_settings
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    with pytest.raises(ValidationError, match="ABDM_ENVIRONMENT=production"):
        Settings(_env_file=None, **{**get_settings().model_dump(), "ENVIRONMENT": "test",
                                    "ABDM_ENVIRONMENT": "production"})


@pytest.mark.parametrize("minutes, ok", [(1440, True), (1441, False)])
def test_m4_the_discovery_link_window_fits_the_databases_day(minutes, ok):
    from app.config import Settings, get_settings
    values = {**get_settings().model_dump(), "ABDM_DISCOVERY_LINK_WINDOW_MINUTES": minutes}
    if ok:
        assert minutes == Settings(_env_file=None, **values).ABDM_DISCOVERY_LINK_WINDOW_MINUTES
    else:
        with pytest.raises(ValidationError, match="ABDM_DISCOVERY_LINK_WINDOW_MINUTES"):
            Settings(_env_file=None, **values)


# ================================================================================================ found by the live check
async def test_a_gateway_that_forgot_our_session_never_turns_into_code_not_accepted(client, make_member_key, owner_conn,
                                                                                    fake_gateway):
    """Found by round 3's live check (abdm-check step 21 after the fake restarted): the gateway forgot our session, the
    never-retried OTP request got 401 — the patient was told a code was sent ("same answer") and then "code not
    accepted", and the dead session stayed cached for every later request. Now: a 401 is answered "try again" (it says
    nothing about the ABHA) and the session is renewed, so the next request works."""
    from tests.abdm_helpers import abdm_order
    from tests.test_patient_links import open_order
    phone = "+919812342041"
    await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/abha/verify/start", json={"method": "ABHA_NUMBER"}, headers=patient)
    assert r.status_code == 200, r.text                        # the session (and the certificate) are cached now
    fake_gateway.state.tokens_issued.clear()                   # the gateway restarted and forgot our session
    r = await client.post("/api/v1/patient/order/abha/verify/start", json={"method": "ABHA_NUMBER"}, headers=patient)
    assert r.status_code == 502 and r.json()["detail"]["code"] == "ABDM_ERROR", r.text
    r = await client.post("/api/v1/patient/order/abha/verify/start", json={"method": "ABHA_NUMBER"}, headers=patient)
    assert r.status_code == 200, r.text
    r = await client.post("/api/v1/patient/order/abha/verify/confirm",
                          json={"attempt_id": r.json()["attempt_id"], "otp": "123456"}, headers=patient)
    assert r.status_code == 200, r.text
