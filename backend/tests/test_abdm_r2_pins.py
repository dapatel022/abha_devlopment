"""Plan 06 review round 2 — pins for guards the mutation run found unreached through the API.

``discovery.strict_match``'s phone comparison: through ``match`` it only ever sees orders found BY that verified mobile
(the phone look-up), so removing it changes no API answer today (mutant S-strict_phone_off, equivalent through the API).
It is the guard that keeps the demographic path honest if the candidate search ever widens, so it is pinned directly."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from app.abdm import discovery
from app.abdm.discovery import DiscoverRequest


def _order(phone: str = "+919812300401"):
    from app.security import crypto
    return SimpleNamespace(patient_birth_date=date(1984, 5, 1), patient_name="Meena Test",
                           patient_sex=SimpleNamespace(value="FEMALE"), phone_encrypted=crypto.encrypt(phone),
                           abha_digest=None, abha_address_digest=None)


def _req(mobile: str | None) -> DiscoverRequest:
    return DiscoverRequest(abha_address="meena.test@sbx", name="Meena Test", gender="F", year_of_birth=1984,
                           verified_mobile=mobile, abha_number=None)


def test_strict_match_needs_abdms_verified_mobile_to_be_the_orders_phone():
    assert discovery.strict_match(_order(), _req("9812300401")) is True     # looked up at call time (mutants)
    assert discovery.strict_match(_order(), _req("9812399999")) is False
    assert discovery.strict_match(_order(), _req(None)) is False


async def test_a_throttled_row_waits_until_the_hosts_pause_ends(fake_gateway, owner_conn, no_publish_gates):
    """D2-04 (data reviewer, round 2): a 1022 answer sets the ROW's own due time to the host's pause end — so a pause
    lifted early (another call on the host succeeding) never releases the throttled row before its back-off."""
    from sqlalchemy import text

    from app.abdm import dispatcher
    from tests.abdm_helpers import insert_request
    rid = await insert_request(owner_conn, op="LINK_CARE_CONTEXT")
    await fake_gateway.control.post("/_control/error-next", json={"op": "LINK_CARE_CONTEXT", "http_status": 429,
                                                                  "code": "ABDM-1022", "times": 1})
    await dispatcher.run_once()
    row = (await owner_conn.execute(text(
        "SELECT r.status::text, r.available_at > now(), r.available_at = p.paused_until FROM abdm_requests r, "
        "abdm_host_pauses p WHERE r.id = :i AND p.host = 'gateway'"), {"i": rid})).one()
    assert tuple(row) == ("QUEUED", True, True)


async def test_the_worker_runs_every_lane_with_its_own_pass(monkeypatch):
    """D2-09, D2-10, D2-11, D2-27 (data reviewer, round 2): the worker's lanes are exactly outgoing, inbox, discovery,
    transfers and retention; the outgoing lane passes the worker's stop event to the dispatcher (a shutdown never waits
    behind a hung gateway); each lane calls its own pass."""
    import asyncio

    from app.abdm import dispatcher, inbox, retention, transfer, worker
    calls = []

    async def record(name, **kw):
        calls.append((name, kw))
        return 0

    monkeypatch.setattr(dispatcher, "run_once", lambda **kw: record("dispatcher", **kw))
    monkeypatch.setattr(inbox, "run_once", lambda **kw: record("inbox", **kw))
    monkeypatch.setattr(transfer, "run_once", lambda **kw: record("transfer", **kw))
    monkeypatch.setattr(retention, "run_once", lambda **kw: record("retention", **kw))
    stop = asyncio.Event()
    lanes = worker.lanes(stop)
    assert set(lanes) == {"outgoing", "inbox", "discovery", "transfers", "retention", "clock"}   # round 3 (T-3)
    for name in ("outgoing", "inbox", "discovery", "transfers", "retention"):
        await lanes[name]()
    assert calls == [("dispatcher", {"stop": stop}), ("inbox", {"exclude": inbox.DISCOVERY_KINDS}),
                     ("inbox", {"kinds": inbox.DISCOVERY_KINDS, "sweep": False}), ("transfer", {}),
                     ("retention", {})]


async def test_every_reported_order_on_the_phone_is_offered_up_to_the_cap(client, make_member_key, owner_conn,
                                                                           fake_gateway):
    """D2-17 (data reviewer, round 2): with the cap at its default, BOTH reported orders on the phone are offered — the
    cap limits a flood, it never cuts the list to one."""
    from tests.abdm_helpers import ABHA_NUMBER, drain
    from tests.test_abdm_discovery import _cc, _discover, _found, _order
    from tests.test_abdm_r2_discovery import _second_order
    phone = "+919812334089"
    w, older, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    newer = await _second_order(client, w, phone)
    await drain()
    found = _found(await _discover(fake_gateway, mobile=phone[-10:], number=ABHA_NUMBER))
    assert found == [(await _cc(owner_conn, newer))[0], (await _cc(owner_conn, older))[0]]


@pytest.mark.parametrize("offsets", [{"exp": 601}, {"iat": 90, "exp": 400}], ids=["601-seconds", "iat-90s-ahead"])
async def test_a_token_just_past_each_limit_is_refused(fake_gateway, make_member_key, owner_conn, offsets):
    """D2-23, D2-24 (data reviewer, round 2): a token living 601 s (the maximum is 600: exp and iat come from one
    clock, so this is exact) and one issued 90 s in the future (60 s allowed; 90 keeps clear of the sub-second
    rounding of "now") are dropped TOKEN_LIFETIME."""
    import time

    from sqlalchemy import text

    from tests.test_abdm_r1_callbacks import CONSENT_PATH, _lab, _post, _revoke_body, _token
    now = int(time.time())
    await _lab(make_member_key, owner_conn)
    assert await _post(fake_gateway, CONSENT_PATH, _revoke_body("consent-pin"),
                       token=_token(fake_gateway.state, **{k: now + v for k, v in offsets.items()})) == 202
    row = (await owner_conn.execute(text("SELECT status::text, drop_reason::text FROM abdm_callbacks"))).one()
    assert tuple(row) == ("DROPPED", "TOKEN_LIFETIME")


async def test_no_replacement_is_made_for_a_discovery_reply_past_its_budget(owner_conn, no_publish_gates):
    """B-Q10-replace-late: a 1016 on a discovery reply whose DISCOVER arrived past the budget makes NO replacement row
    (the pre-send gate would drop one anyway — this pins the first of the two guards)."""
    from sqlalchemy import text

    from app.abdm import dispatcher
    from app.db import SessionLocal
    from tests.abdm_helpers import insert_callback, insert_request
    cb = await insert_callback(owner_conn, kind="DISCOVER")
    await owner_conn.execute(text("ALTER TABLE abdm_callbacks DISABLE TRIGGER USER"))
    try:
        await owner_conn.execute(text("UPDATE abdm_callbacks SET received_at = now() - interval '1 minute' WHERE id = :c"),
                                 {"c": cb})
    finally:
        await owner_conn.execute(text("ALTER TABLE abdm_callbacks ENABLE TRIGGER USER"))
    late = await insert_request(owner_conn, op="ON_DISCOVER", status="FAILED", attempts=1, answers_callback_id=cb)
    fresh_cb = await insert_callback(owner_conn, kind="DISCOVER")
    fresh = await insert_request(owner_conn, op="ON_DISCOVER", status="FAILED", attempts=1, answers_callback_id=fresh_cb)
    async with SessionLocal() as db:
        assert await dispatcher._may_replace(db, late) is False
        assert await dispatcher._may_replace(db, fresh) is True


async def test_a_self_named_abha_of_another_gender_never_binds(client, make_member_key, owner_conn, fake_gateway):
    """B-Q5-gender-ignored: the same name and year of birth but ABDM's gender is not the order's patient's → refused."""
    from tests.test_abdm_r2_security import _self_name
    r, bound = await _self_name(client, make_member_key, owner_conn, fake_gateway, "+919812337251",
                                profile={"gender": "M"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_PERSON_MISMATCH", r.text   # round 3 (S-1)
    assert bound == 0


@pytest.mark.parametrize("column", ["consecutive_timeouts", "consecutive_1022"])
async def test_the_back_off_exponent_is_capped_even_far_past_a_float(owner_conn, fake_gateway, no_publish_gates,
                                                                     column):
    """B-Q7-exponent-uncapped, B-Q7-1022-uncapped: a counter of 5000 (2^5000 overflows even double precision) still
    records a pause at its maximum — the exponent cap, not floating point alone, keeps the formula finite."""
    from app.abdm import backoff
    from app.abdm.errors import parse_error
    from app.config import get_settings
    from app.db import SessionLocal
    from tests.test_abdm_r2_ledger import _pause, _pause_row
    await _pause(owner_conn, **{column: 5000})
    async with SessionLocal() as db, db.begin():
        if column == "consecutive_timeouts":
            await backoff.record_timeout(db, "gateway")
        else:
            await backoff.record_outcome(db, "gateway", parse_error(429, b'{"error": {"code": "ABDM-1022"}}'))
    row = await _pause_row(owner_conn)
    assert row["on"] and abs(float(row["left"]) - get_settings().ABDM_BACKOFF_MAX_SECONDS) < 5


async def test_q16_the_same_token_and_request_id_with_another_body_is_a_replay(fake_gateway, make_member_key,
                                                                               owner_conn):
    """B-Q16-no-body: the body is part of what the token was used for — same token, kind, headers and request id but
    another body → dropped TOKEN_REPLAYED (recorded), never folded into the earlier callback."""
    import uuid

    from tests.test_abdm_r1_callbacks import CONSENT_PATH, _lab
    from tests.test_abdm_r2_security import _rows, _send
    await _lab(make_member_key, owner_conn)
    token, rid = fake_gateway.state.callback_token(), str(uuid.uuid4())
    for consent in ("pin-body-1", "pin-body-2"):
        body = {"notification": {"status": "REVOKED", "consentId": consent}}
        assert await _send(fake_gateway, CONSENT_PATH, body, token=token, request_id=rid) == 202
    rows = await _rows(owner_conn)
    assert [r[2:] for r in rows] == [("PENDING", None), ("DROPPED", "TOKEN_REPLAYED")]


async def test_q18_a_signed_status_that_is_not_the_envelopes_is_not_verified(client, make_member_key, owner_conn,
                                                                             fake_gateway):
    """B-Q18-status-ignored: a signed detail that says EXPIRED inside an envelope that says GRANTED → not verified,
    nothing served; a signed detail that says GRANTED in a GRANTED envelope → verified."""
    from sqlalchemy import text

    from tests.abdm_helpers import drain
    from tests.test_abdm_r1_transfer import _bundles, _grant, _hi, _linked
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812337131")
    await _grant(fake_gateway, [cc], consent_id="pin-status-bad", detail_status="EXPIRED")
    await _grant(fake_gateway, [cc], consent_id="pin-status-ok", detail_status="GRANTED")
    await drain()
    rows = dict((await owner_conn.execute(text(
        "SELECT consent_id, signature_verified FROM abdm_consent_artefacts WHERE consent_id LIKE 'pin-status-%'"))).all())
    assert rows == {"pin-status-bad": False, "pin-status-ok": True}
    txn = await _hi(fake_gateway, "pin-status-bad")
    await drain()
    assert _bundles(fake_gateway, txn) == []


async def test_q19_no_birth_date_and_no_mobile_in_the_profile_is_refused(client, make_member_key, owner_conn,
                                                                         fake_gateway):
    """B-Q19-no-mobile-ok: an order with only an age and an ABHA profile without a readable mobile → refused
    ABHA_SELF_LINK_NEEDS_DOB (nothing to tie the ABHA to the order's phone)."""
    from tests.test_abdm_r2_security import _self_name
    r, bound = await _self_name(client, make_member_key, owner_conn, fake_gateway, "+919812337261",
                                profile={"mobile": ""}, patient_over=None)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_SELF_LINK_NEEDS_DOB", r.text
    assert bound == 0



def test_q3_only_an_order_with_a_birth_date_and_an_abha_identifier_could_be_discovered():
    """B-Q3-sms-no-identifier, B-Q3-sms-age-only: through the API an order with no ABHA identifier never reaches the
    SMS step (results.abha.why_not stops it first: NO_ABHA_NUMBER), so the rule is pinned directly."""
    from app.abdm.discovery import could_be_discovered
    born, digest = date(1984, 5, 1), "d" * 64
    case = lambda **kw: SimpleNamespace(**{"patient_birth_date": born, "abha_digest": None,  # noqa: E731
                                           "abha_address_digest": None, **kw})
    assert could_be_discovered(case(abha_digest=digest)) is True
    assert could_be_discovered(case(abha_address_digest=digest)) is True
    assert could_be_discovered(case()) is False
    assert could_be_discovered(case(patient_birth_date=None, abha_digest=digest)) is False
