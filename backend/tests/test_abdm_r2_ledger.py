"""Plan 06 review round 2 — the ledger, the receiver and the loop (fix list Q-7, Q-12; data minors M-1, M-3, M-4;
security minor M-3; data survivors D2-01, D2-03, D2-07, D2-08, D2-09, D2-10, D2-12, D2-14, D2-21, D2-22, D2-27).

Each test was written BEFORE its fix (or, for a surviving mutant, seen to pass with the mutant applied) — round2-red.log."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.abdm_helpers import HFR_A, drain, insert_callback, insert_request, ledger, move_ledger_due


async def _pause(owner_conn, host="gateway", **cols):
    await owner_conn.execute(text("INSERT INTO abdm_host_pauses (host) VALUES (:h) ON CONFLICT (host) DO NOTHING"),
                             {"h": host})
    await owner_conn.execute(text("ALTER TABLE abdm_host_pauses DISABLE TRIGGER USER"))
    try:
        sets = ", ".join(f"{k} = :{k}" for k in cols)
        await owner_conn.execute(text(f"UPDATE abdm_host_pauses SET paused_until = NULL, {sets} WHERE host = :h"),
                                 {"h": host, **cols})
    finally:
        await owner_conn.execute(text("ALTER TABLE abdm_host_pauses ENABLE TRIGGER USER"))


async def _pause_row(owner_conn, host="gateway"):
    return (await owner_conn.execute(text(
        "SELECT consecutive_1022, consecutive_timeouts, reason_code, paused_until > now() AS on, "
        "extract(epoch FROM paused_until - now()) AS left FROM abdm_host_pauses WHERE host = :h"), {"h": host})
    ).mappings().one()


# ================================================================================================ Q-7
@pytest.mark.parametrize("n", [30, 40, 100])
async def test_the_timeout_back_off_never_overflows(owner_conn, fake_gateway, no_publish_gates, n):
    """Q-7 / data I-1: with the timeout counter at 30, 40 and 100 a further timeout records a pause at its maximum —
    no "integer out of range"."""
    from app.abdm import backoff
    from app.config import get_settings
    from app.db import SessionLocal
    await _pause(owner_conn, consecutive_timeouts=n)
    async with SessionLocal() as db, db.begin():
        await backoff.record_timeout(db, "gateway")
    row = await _pause_row(owner_conn)
    assert row["on"] and abs(float(row["left"]) - get_settings().ABDM_BACKOFF_MAX_SECONDS) < 5


@pytest.mark.parametrize("n", [30, 40, 100])
async def test_the_throttle_back_off_never_overflows(owner_conn, fake_gateway, no_publish_gates, n):
    """Q-7: the same for ABDM-1022 — and the dispatcher sends nothing more while paused."""
    from app.abdm import dispatcher
    await _pause(owner_conn, consecutive_1022=n)
    ids = [await insert_request(owner_conn, op="LINK_CARE_CONTEXT") for _ in range(3)]
    await fake_gateway.control.post("/_control/error-next", json={"op": "LINK_CARE_CONTEXT", "http_status": 429,
                                                                  "code": "ABDM-1022", "times": 50})
    await dispatcher.run_once()
    assert len(fake_gateway.received("LINK_CARE_CONTEXT")) == 1          # paused after the first throttle
    row = await _pause_row(owner_conn)
    assert row["on"]
    statuses = (await owner_conn.execute(text("SELECT status::text FROM abdm_requests WHERE id = ANY(:i)"),
                                         {"i": ids})).scalars().all()
    assert set(statuses) == {"QUEUED"}


async def test_a_throttled_abha_code_request_is_a_clean_answer_never_a_500(client, make_member_key, owner_conn,
                                                                          fake_gateway):
    """Q-7: ``send_sync`` meeting 1022 with the ABHA host's counter at its old overflow point → 503, never 500."""
    from tests.abdm_helpers import abdm_order, patient_answers
    phone = "+919812337001"
    await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone)
    first = await client.post("/api/v1/patient/order/abha/verify/start", json={"method": "ABHA_NUMBER"},
                              headers=patient)
    assert first.status_code == 200, first.text          # ABDM's certificate is cached now (a success resets counts)
    await _pause(owner_conn, host="abha", consecutive_1022=1022)
    await fake_gateway.control.post("/_control/error-next", json={"op": "ABHA_LOGIN_OTP", "http_status": 429,
                                                                  "code": "ABDM-1022", "times": 1})
    r = await client.post("/api/v1/patient/order/abha/verify/start", json={"method": "ABHA_NUMBER"}, headers=patient)
    # A throttled code request looks like "no code sent" (review C-7: the same answer as an ABHA ABDM does not know) —
    # what matters here is a clean answer and a recorded pause, never a 500.
    assert r.status_code in (200, 502, 503), r.text
    row = await _pause_row(owner_conn, host="abha")
    assert row["on"]


# ================================================================================================ data M-1, M-4
async def test_an_answer_after_the_last_attempt_timed_out_is_processed(client, make_member_key, owner_conn,
                                                                       fake_gateway, monkeypatch):
    """Data M-1: ABDM took the last attempt but our read timed out (FAILED, NO_ANSWER); its answer then arrives — it
    is processed, never dropped UNKNOWN_REQUEST with the care context stuck."""
    from app.config import get_settings
    from tests.abdm_helpers import abdm_order, patient_answers, patient_verifies
    monkeypatch.setattr(get_settings(), "ABDM_MAX_ATTEMPTS", 1)
    phone = "+919812337011"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone)
    await fake_gateway.control.post("/_control/chaos", json={"hold": True})
    await patient_verifies(client, patient)
    await drain()                                              # token request sent, its answer held
    [token] = await ledger(owner_conn, "GENERATE_LINK_TOKEN")
    await owner_conn.execute(text("UPDATE abdm_requests SET status = 'FAILED', last_error = 'NO_ANSWER' WHERE id = :i"),
                             {"i": token["id"]})              # the last attempt's read timed out
    await fake_gateway.control.post("/_control/release")
    await drain()
    assert (await ledger(owner_conn, "GENERATE_LINK_TOKEN"))[0]["status"] == "ANSWERED"
    state = (await owner_conn.execute(text("SELECT state::text FROM abdm_care_contexts WHERE order_id = :o"),
                                      {"o": order_id})).scalar_one()
    assert state == "LINKED"


async def test_an_answer_for_a_row_whose_worker_died_is_matched_once_its_lease_expired(
        fake_gateway, make_member_key, owner_conn, no_publish_gates):
    """Data M-4: the row is SENDING with an EXPIRED lease (its worker died after sending; the host is paused, so it is
    not re-sent) → the answer is processed in one pass, not retried every second."""
    from app.abdm import inbox
    from tests.test_abdm_r1_callbacks import _lab
    await _lab(make_member_key, owner_conn)
    rid = await insert_request(owner_conn, status="SENDING", attempts=1)
    await owner_conn.execute(text("ALTER TABLE abdm_requests DISABLE TRIGGER USER"))
    try:
        await owner_conn.execute(text("UPDATE abdm_requests SET leased_until = now() - interval '1 second' WHERE id = :i"),
                                 {"i": rid})
    finally:
        await owner_conn.execute(text("ALTER TABLE abdm_requests ENABLE TRIGGER USER"))
    await _pause(owner_conn, consecutive_1022=1)
    await owner_conn.execute(text("UPDATE abdm_host_pauses SET paused_until = now() + interval '10 minutes'"))
    await fake_gateway.control.post("/_control/callback", json={
        "kind": "ON_CARECONTEXT", "hip": HFR_A, "body": {"status": "SUCCESS", "response": {"requestId": str(rid)}}})
    await inbox.run_once()
    assert (await owner_conn.execute(text("SELECT status::text FROM abdm_callbacks WHERE response_request_id = :i"),
                                     {"i": rid})).scalar_one() == "DONE"
    assert (await owner_conn.execute(text("SELECT status::text FROM abdm_requests WHERE id = :i"), {"i": rid})
            ).scalar_one() == "ANSWERED"


# ================================================================================================ data M-3
async def test_three_1016s_in_a_row_pause_the_host_for_clock_skew(fake_gateway, owner_conn, no_publish_gates):
    """Data M-3 (data Q-3): a persistent ABDM-1016 across rows → after three in a row the whole host pauses, reason
    CLOCK_SKEW, and the operator status says so."""
    from app.abdm import backoff, dispatcher
    from app.db import SessionLocal
    for _ in range(4):
        await insert_request(owner_conn, op="CONSENT_ON_NOTIFY")
    await fake_gateway.control.post("/_control/error-next", json={"op": "CONSENT_ON_NOTIFY", "http_status": 404,
                                                                  "code": "ABDM-1016", "times": 200})
    await dispatcher.run_once()
    assert len(fake_gateway.received("CONSENT_ON_NOTIFY")) == 3
    row = await _pause_row(owner_conn)
    assert row["on"] and row["reason_code"] == "CLOCK_SKEW"
    async with SessionLocal() as s:
        assert (await backoff.host_status(s))["gateway"] == "CLOCK_SKEW"


# ================================================================================================ D2 survivors
async def test_throttles_never_count_against_the_retry_budget(fake_gateway, owner_conn, no_publish_gates,
                                                              monkeypatch):
    """D2-01: a row throttled twice then answered 503 still retries (attempts − throttles < ABDM_MAX_ATTEMPTS)."""
    from app.abdm import dispatcher
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_MAX_ATTEMPTS", 3)
    rid = await insert_request(owner_conn, op="LINK_CARE_CONTEXT")
    await fake_gateway.control.post("/_control/error-next", json={"op": "LINK_CARE_CONTEXT", "http_status": 429,
                                                                  "code": "ABDM-1022", "times": 2})
    for _ in range(2):
        await move_ledger_due(owner_conn)
        await dispatcher.run_once()
    await fake_gateway.control.post("/_control/error-next", json={"op": "LINK_CARE_CONTEXT", "http_status": 503,
                                                                  "code": "", "times": 1})
    await move_ledger_due(owner_conn)
    await dispatcher.run_once()
    row = (await owner_conn.execute(text("SELECT status::text, attempts, throttles FROM abdm_requests WHERE id = :i"),
                                    {"i": rid})).one()
    assert tuple(row) == ("QUEUED", 3, 2)


async def test_the_throttle_cap_counts_from_the_first_throttle(fake_gateway, owner_conn, no_publish_gates):
    """D2-03: ``throttled_since`` keeps the FIRST throttle — a row throttled for two hours ends EXPIRED_THROTTLED even
    though each new throttle is recent."""
    from app.abdm import dispatcher
    rid = await insert_request(owner_conn, op="LINK_CARE_CONTEXT")
    await fake_gateway.control.post("/_control/error-next", json={"op": "LINK_CARE_CONTEXT", "http_status": 429,
                                                                  "code": "ABDM-1022", "times": 5})
    await dispatcher.run_once()
    await owner_conn.execute(text("ALTER TABLE abdm_requests DISABLE TRIGGER USER"))
    try:
        await owner_conn.execute(text("UPDATE abdm_requests SET throttled_since = throttled_since - interval "
                                      "'119 minutes' WHERE id = :i"), {"i": rid})
    finally:
        await owner_conn.execute(text("ALTER TABLE abdm_requests ENABLE TRIGGER USER"))
    await move_ledger_due(owner_conn)
    await dispatcher.run_once()                      # throttled again: the first throttle's time is kept
    await owner_conn.execute(text("ALTER TABLE abdm_requests DISABLE TRIGGER USER"))
    try:
        await owner_conn.execute(text("UPDATE abdm_requests SET throttled_since = throttled_since - interval "
                                      "'2 minutes' WHERE id = :i"), {"i": rid})
    finally:
        await owner_conn.execute(text("ALTER TABLE abdm_requests ENABLE TRIGGER USER"))
    await move_ledger_due(owner_conn)
    await dispatcher.run_once()
    assert (await owner_conn.execute(text("SELECT status::text FROM abdm_requests WHERE id = :i"), {"i": rid})
            ).scalar_one() == "EXPIRED_THROTTLED"


async def test_an_answer_or_a_success_ends_the_timeout_streak(owner_conn, fake_gateway, no_publish_gates):
    """D2-07 / D2-08: one timeout, then ABDM ANSWERS (an error answer, or a success) → the streak starts again: one
    more timeout does not pause the host."""
    from app.abdm import backoff
    from app.abdm.errors import AbdmAction, AbdmError
    from app.db import SessionLocal
    for answer in (AbdmError(code="ABDM-1022", http_status=429, action=AbdmAction.BACKOFF), None):
        await _pause(owner_conn, consecutive_timeouts=0, consecutive_1022=0)
        async with SessionLocal() as db, db.begin():
            await backoff.record_timeout(db, "gateway")
            await backoff.record_outcome(db, "gateway", answer)
        await owner_conn.execute(text("UPDATE abdm_host_pauses SET paused_until = NULL"))
        async with SessionLocal() as db, db.begin():
            await backoff.record_timeout(db, "gateway")
        row = await _pause_row(owner_conn)
        assert row["consecutive_timeouts"] == 1 and not row["on"], answer


async def test_an_answer_for_a_request_never_sent_is_dropped(fake_gateway, make_member_key, owner_conn,
                                                             no_publish_gates):
    """D2-12: a QUEUED row with no attempt has no answer to receive — UNKNOWN_REQUEST, the row stays QUEUED."""
    from tests.test_abdm_r1_callbacks import _lab
    await _lab(make_member_key, owner_conn)
    rid = await insert_request(owner_conn, status="QUEUED", attempts=0)
    await fake_gateway.control.post("/_control/callback", json={
        "kind": "ON_CARECONTEXT", "hip": HFR_A, "body": {"status": "SUCCESS", "response": {"requestId": str(rid)}}})
    cb = (await owner_conn.execute(text("SELECT status::text, drop_reason::text FROM abdm_callbacks WHERE "
                                        "response_request_id = :i"), {"i": rid})).one()
    assert tuple(cb) == ("DROPPED", "UNKNOWN_REQUEST")
    assert (await owner_conn.execute(text("SELECT status::text FROM abdm_requests WHERE id = :i"), {"i": rid})
            ).scalar_one() == "QUEUED"


def test_the_nearest_untrusted_forwarded_hop_is_the_source(monkeypatch):
    """D2-14: behind a trusted proxy the source is the NEAREST untrusted hop (from the right) — never the leftmost,
    which the caller writes."""
    from starlette.requests import Request

    from app.abdm.callbacks import source_address
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_TRUSTED_PROXIES", ["10.0.0.5"])
    scope = {"type": "http", "client": ("10.0.0.5", 1234), "headers": [
        (b"x-forwarded-for", b"203.0.113.66, 198.51.100.9")], "method": "POST", "path": "/"}
    assert source_address(Request(scope)) == "198.51.100.9"


async def test_a_missed_bridge_check_keeps_the_first_time_it_was_missed(client, make_member_key, owner_conn,
                                                                        fake_gateway):
    """D2-21: a lab absent from ABDM's list for 4 days, checked again and still absent → still "missing since 4 days"
    (the grace period runs from the FIRST miss)."""
    from app.abdm.readiness import run_bridge_check
    from app.db import SessionLocal
    from tests.abdm_helpers import ready_lab
    from tests.catalogue_helpers import receivable_lab
    lab = await receivable_lab(make_member_key, owner_conn, "Bridge Lab – TEST ONLY")
    await ready_lab(owner_conn, lab.member_id)
    await owner_conn.execute(text("UPDATE lab_abdm_profiles SET bridge_is_hip = false, bridge_missing_since = now() - "
                                  "interval '4 days' WHERE lab_member_id = :m"), {"m": lab.member_id})
    await fake_gateway.control.post("/_control/bridge-services", json={"services": []})
    async with SessionLocal() as db, db.begin():
        await run_bridge_check(db)
    days = (await owner_conn.execute(text("SELECT extract(epoch FROM now() - bridge_missing_since) / 86400 FROM "
                                          "lab_abdm_profiles WHERE lab_member_id = :m"), {"m": lab.member_id})
            ).scalar_one()
    assert float(days) > 3.9


async def test_drop_counts_younger_than_their_retention_are_kept(owner_conn):
    """D2-22: the purge deletes drop counts OLDER than ABDM_DROP_COUNTS_RETENTION_DAYS only."""
    from app.abdm import retention
    for age in ("1 day", "31 days"):
        await owner_conn.execute(text(
            "INSERT INTO abdm_callback_drop_counts (minute, kind, reason, count) VALUES (date_trunc('minute', now() - "
            f"interval '{age}'), 'DISCOVER', 'BAD_TOKEN', 1)"))
    await retention.purge()
    ages = (await owner_conn.execute(text("SELECT extract(day FROM now() - minute)::int FROM "
                                          "abdm_callback_drop_counts"))).scalars().all()
    assert ages == [1]


async def test_the_production_loop_runs_transfers_discoveries_and_the_purge(client, make_member_key, owner_conn,
                                                                            fake_gateway, monkeypatch):
    """D2-09 / D2-10 / D2-27 (data I-6): ``worker.run`` — the PRODUCTION loop, not the tests' drain — processes a
    queued transfer, a DISCOVER and a retention purge."""
    from app.abdm import inbox, retention
    from app.abdm import worker as abdm_worker
    from app.config import get_settings
    from tests.test_abdm_discovery import _order
    from tests.test_abdm_r1_transfer import _bundles, _grant, _hi, _linked
    monkeypatch.setattr(get_settings(), "ABDM_POLL_SECONDS", 0.05)
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812337101")
    await _grant(fake_gateway, [cc], consent_id="r2-loop")
    await drain()
    txn = await _hi(fake_gateway, "r2-loop")
    await inbox.run_once(exclude=inbox.DISCOVERY_KINDS)           # the request is queued as a transfer
    phone = "+919812337102"
    await _order(client, make_member_key, owner_conn, phone, verify=False, hip="LabB NET", hfr="IN2910000002")
    await fake_gateway.control.post("/_control/discover", json={
        "hip_id": "IN2910000002", "abha_address": "loop.r2@sbx", "name": "Meena Test", "gender": "F",
        "year_of_birth": 1984, "mobile": phone[-10:], "abha_number": "91-2345-6789-0123"})
    old = await insert_callback(owner_conn, kind="DISCOVER", status="DONE", body='{"patient": {"name": "X"}}')
    await owner_conn.execute(text("ALTER TABLE abdm_callbacks DISABLE TRIGGER trg_abdm_callbacks_legal"))
    try:
        await owner_conn.execute(text("UPDATE abdm_callbacks SET received_at = now() - interval '8 days' WHERE id = :i"),
                                 {"i": old})
    finally:
        await owner_conn.execute(text("ALTER TABLE abdm_callbacks ENABLE TRIGGER trg_abdm_callbacks_legal"))
    retention.reset_for_tests()
    before = len(fake_gateway.received("ON_DISCOVER"))
    stop = asyncio.Event()
    task = asyncio.create_task(abdm_worker.run(stop))
    for _ in range(200):
        await asyncio.sleep(0.05)
        purged = (await owner_conn.execute(text("SELECT body_encrypted IS NULL FROM abdm_callbacks WHERE id = :i"),
                                           {"i": old})).scalar_one()
        if _bundles(fake_gateway, txn) and len(fake_gateway.received("ON_DISCOVER")) > before and purged:
            break
    stop.set()
    await asyncio.wait_for(task, 5)
    assert len(_bundles(fake_gateway, txn)) == 1
    assert len(fake_gateway.received("ON_DISCOVER")) == before + 1
    assert purged


# ================================================================================================ security M-3
async def test_the_service_role_cannot_blank_link_confirm_evidence_or_fresh_bodies(fake_gateway, owner_conn,
                                                                                  db_session):
    """Security M-3: the purge rule in the database is the purge — DISCOVER / LINK_INIT bodies older than a day only;
    a LINK_CONFIRM body (the evidence behind an ABHA-app link) and any fresh body never."""
    young = await insert_callback(owner_conn, kind="DISCOVER", status="DONE", body="{}")
    confirm = await insert_callback(owner_conn, kind="LINK_CONFIRM", status="DONE", body="{}")
    old_confirm = await insert_callback(owner_conn, kind="LINK_CONFIRM", status="DONE", body="{}")
    old = await insert_callback(owner_conn, kind="DISCOVER", status="DONE", body="{}")
    await owner_conn.execute(text("ALTER TABLE abdm_callbacks DISABLE TRIGGER trg_abdm_callbacks_legal"))
    try:
        await owner_conn.execute(text("UPDATE abdm_callbacks SET received_at = now() - interval '8 days' WHERE id IN "
                                      "(:a, :b)"), {"a": old, "b": old_confirm})
    finally:
        await owner_conn.execute(text("ALTER TABLE abdm_callbacks ENABLE TRIGGER trg_abdm_callbacks_legal"))
    purge = ("UPDATE abdm_callbacks SET body_encrypted = NULL, body_sha256 = NULL, body_purged_at = now() WHERE id = "
             ":i")
    for refused in (young, confirm, old_confirm):
        nested = await db_session.begin_nested()
        with pytest.raises(DBAPIError):
            await db_session.execute(text(purge), {"i": refused})
        await nested.rollback()
    nested = await db_session.begin_nested()
    await db_session.execute(text(purge), {"i": old})
    await nested.rollback()
