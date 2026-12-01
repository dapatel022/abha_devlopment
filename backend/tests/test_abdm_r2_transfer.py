"""Plan 06 review round 2 — consent, B8 and the transfer (fix list Q-13, Q-14; security minors M-1, M-4, M-6, M-10,
M-11 (R-T03, R-T12); data minor M-5).

Q-13: the check before each page also confirms that the page's REPORT is still the current, not-withdrawn version — a
report withdrawn (or corrected) while a transfer runs is skipped, never pushed, and the notify says why.
Q-14: B8 is a hard gate in code: outside local/test ABDM cannot start unless the callback-token verifier, the consent
artefact signature verifier and the token replay store are all set (and Part B has confirmed ABDM's formats); an
artefact whose signature was not verified is stored but never served; a replayed token with another body is dropped.

Each test was written BEFORE its fix and seen to fail on the code before it (round2-red.log)."""

from __future__ import annotations

import base64
import json
import time
import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.abdm_helpers import HFR_A, drain
from tests.results_helpers import H
from tests.test_abdm_r1_transfer import _bundles, _grant, _hi, _linked, _notify, _revoke, _transfer


# ================================================================================================ Q-13
async def test_a_report_withdrawn_between_pages_is_never_pushed(client, make_member_key, owner_conn, fake_gateway,
                                                                monkeypatch):
    """Q-13 / security I-1 (the reviewer's probe): two report chains, two pages; after page 1 the lab withdraws report 2
    as WRONG_PATIENT → page 2 is never pushed, and the notify names the reason for that care context."""
    from app.abdm import inbox, transfer
    w, order_id, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812336001", chains=2)
    await _grant(fake_gateway, [cc], consent_id="r2-wd")
    await drain()
    txn = await _hi(fake_gateway, "r2-wd")
    await inbox.run_once()
    real_push = transfer.push_page
    pushed: list[int] = []

    async def push_then_withdraw(url, body):
        status = await real_push(url, body)
        pushed.append(body["pageNumber"])
        if body["pageNumber"] == 1:
            r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{w.second['id']}/withdraw",
                                  json={"reason": "WRONG_PATIENT"}, headers=H(w.near))
            assert r.status_code == 200, r.text
        return status
    monkeypatch.setattr(transfer, "push_page", push_then_withdraw)
    await transfer.run_once()
    assert pushed == [1]
    assert len(_bundles(fake_gateway, txn)) == 1
    await drain()
    [status] = _notify(fake_gateway)
    assert [s["description"] for s in status["statusResponses"]] == ["REPORT_NOT_CURRENT"]
    items = (await owner_conn.execute(text(
        "SELECT i.hi_status::text, i.reason::text FROM abdm_hi_transfer_items i JOIN abdm_hi_transfers t ON "
        "t.id = i.transfer_id WHERE t.transaction_id = :t"), {"t": txn})).all()
    assert [tuple(i) for i in items] == [("ERRORED", "REPORT_NOT_CURRENT")]
    del _rep


async def test_a_report_withdrawn_after_the_build_is_never_pushed(client, make_member_key, owner_conn, fake_gateway,
                                                                  monkeypatch):
    """Q-13 (the reviewer's second probe): one page; the report is withdrawn after the bundles were built, before the
    push → nothing pushed."""
    from app.abdm import bundles, inbox, transfer
    w, order_id, rep, cc = await _linked(client, make_member_key, owner_conn, "+919812336002")
    await _grant(fake_gateway, [cc], consent_id="r2-wd2")
    await drain()
    txn = await _hi(fake_gateway, "r2-wd2")
    await inbox.run_once()
    real_render = bundles.render

    async def render_then_withdraw(items):
        out = await real_render(items)
        r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{rep['id']}/withdraw",
                              json={"reason": "WRONG_PATIENT"}, headers=H(w.near))
        assert r.status_code == 200, r.text
        return out
    monkeypatch.setattr(bundles, "render", render_then_withdraw)
    await transfer.run_once()
    assert _bundles(fake_gateway, txn) == []
    assert (await _transfer(owner_conn, txn))["status"] in ("TRANSFERRED", "FAILED")


async def test_the_page_is_built_before_its_check(client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    """Data M-5: build the page, THEN run the check, then push — a change while the page is being encrypted is seen."""
    from app.abdm import inbox, transfer
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812336003")
    await _grant(fake_gateway, [cc], consent_id="r2-order")
    await drain()
    await _hi(fake_gateway, "r2-order")
    await inbox.run_once()
    calls: list[str] = []
    real_page, real_check = transfer._page, transfer._check

    def page(*a, **k):
        calls.append("page")
        return real_page(*a, **k)

    async def check(*a, **k):
        calls.append("check")
        return await real_check(*a, **k)
    monkeypatch.setattr(transfer, "_page", page)
    monkeypatch.setattr(transfer, "_check", check)
    await transfer.run_once()
    assert calls == ["check", "page", "check"]          # pick-up check, then build → check → push


# ================================================================================================ R-T03, R-T12 (security M-11)
async def test_a_lab_no_longer_served_at_pick_up_ends_the_transfer_failed_before_any_page(
        client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    """R-T03 (security M-11: a real survivor): the transfer-level check at pick-up — the lab lost its approved HFR id
    while the request was queued → FAILED at once, every care context LAB_NOT_SERVED, no report read."""
    from app.abdm import bundles, inbox, transfer
    w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812336011")
    await _grant(fake_gateway, [cc], consent_id="r2-rt03")
    await drain()
    txn = await _hi(fake_gateway, "r2-rt03")
    await inbox.run_once()
    await owner_conn.execute(text("UPDATE members SET verification_status = 'REJECTED' WHERE id = :m"),
                             {"m": w.near.member_id})
    read: list = []
    monkeypatch.setattr(bundles, "render", lambda items: read.append(items))
    await transfer.run_once()
    t = await _transfer(owner_conn, txn)
    assert t["status"] == "FAILED" and read == []
    await drain()
    [status] = _notify(fake_gateway)
    assert [s["description"] for s in status["statusResponses"]] == ["LAB_NOT_SERVED"]


async def test_a_consent_that_expired_while_queued_reads_no_report(client, make_member_key, owner_conn,
                                                                   fake_gateway, monkeypatch):
    """R-T12 (security M-11: a real survivor): the pick-up check stops a transfer whose consent expired while it was
    queued BEFORE any report file is read."""
    from app.abdm import bundles, inbox, transfer
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812336012")
    await _grant(fake_gateway, [cc], consent_id="r2-rt12")
    await drain()
    txn = await _hi(fake_gateway, "r2-rt12")
    await inbox.run_once()
    await owner_conn.execute(text("ALTER TABLE abdm_consent_artefacts DISABLE TRIGGER USER"))
    try:
        await owner_conn.execute(text("UPDATE abdm_consent_artefacts SET data_erase_at = now() - interval '1 second' "
                                      "WHERE consent_id = 'r2-rt12'"))
    finally:
        await owner_conn.execute(text("ALTER TABLE abdm_consent_artefacts ENABLE TRIGGER USER"))
    read: list = []
    monkeypatch.setattr(bundles, "render", lambda items: read.append(items))
    await transfer.run_once()
    assert read == [] and (await _transfer(owner_conn, txn))["status"] == "FAILED"


# ================================================================================================ Q-14
def _prod(**over):
    from app.config import Settings, get_settings
    base = get_settings().model_dump()
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    spki = base64.b64encode(key.public_key().public_bytes(serialization.Encoding.DER,
                                                          serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
    values = dict(base)
    values.update(ENVIRONMENT="production", ABDM_ENABLED=True, ABDM_CLIENT_ID="c", ABDM_CLIENT_SECRET="s",
                  ABDM_CALLBACK_PUBLIC_BASE_URL="https://bridge.example.in/abdm", ABDM_CALLBACK_TOKEN_VERIFY="JWT",
                  ABDM_CALLBACK_TOKEN_ISSUER="https://iss", ABDM_CALLBACK_TOKEN_AUDIENCE="aud",
                  ABDM_CALLBACK_TOKEN_PUBLIC_KEYS=spki, ABDM_CONSENT_SIGNATURE_VERIFY="RS256",
                  ABDM_CONSENT_SIGNATURE_PUBLIC_KEYS=spki, ABDM_TOKEN_REPLAY_STORE="DATABASE")
    values.update(over)
    return Settings(_env_file=None, **values)


def test_abdm_cannot_start_outside_local_and_test_until_part_b_confirms_the_formats(monkeypatch):
    """Q-14 / security I-2 (the reviewer's settings probe): even with a JWT verifier, an artefact signature key and the
    replay store configured, ABDM refuses to start in production or staging until Part B confirms ABDM's formats."""
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)     # a production service refuses to start with it
    with pytest.raises(ValidationError, match="B8"):
        _prod()
    with pytest.raises(ValidationError, match="B8"):
        _prod(ENVIRONMENT="staging")


@pytest.mark.parametrize("missing", [
    {"ABDM_CALLBACK_TOKEN_VERIFY": "PRESENCE"},
    {"ABDM_CONSENT_SIGNATURE_VERIFY": "NONE"},
    {"ABDM_CONSENT_SIGNATURE_PUBLIC_KEYS": ""},
    {"ABDM_TOKEN_REPLAY_STORE": "OFF"},
])
def test_each_missing_b8_piece_refuses_startup_outside_local_and_test(monkeypatch, missing):
    """Q-14: with Part B's confirmation switched on (as Part B will), each missing piece still refuses."""
    import app.config
    monkeypatch.setattr(app.config, "ABDM_B8_FORMATS_CONFIRMED", True)
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    _prod()                                           # all present: starts
    with pytest.raises(ValidationError):
        _prod(**missing)


async def test_an_artefact_whose_signature_does_not_verify_serves_nothing(client, make_member_key, owner_conn,
                                                                          fake_gateway):
    """Q-14: the artefact is stored (its signature marked unverified) but every request on it is refused."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812336021")
    fake_gateway.state.consent_signature_override = "not-a-valid-signature"
    await _grant(fake_gateway, [cc], consent_id="r2-unsigned")
    await drain()
    verified = (await owner_conn.execute(text("SELECT signature_verified FROM abdm_consent_artefacts WHERE "
                                              "consent_id = 'r2-unsigned'"))).scalar_one()
    assert verified is False
    txn = await _hi(fake_gateway, "r2-unsigned")
    await drain()
    assert _bundles(fake_gateway, txn) == []
    t = await _transfer(owner_conn, txn)
    assert (t["status"], t["refuse_code"]) == ("REFUSED", "CONSENT_UNVERIFIED")


async def test_a_genuinely_signed_artefact_is_verified_and_served(client, make_member_key, owner_conn,
                                                                  fake_gateway):
    """Q-14 (the seam with the fake gateway's own keys): the fake signs the consent detail; we verify and serve."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812336022")
    await _grant(fake_gateway, [cc], consent_id="r2-signed")
    await drain()
    assert (await owner_conn.execute(text("SELECT signature_verified FROM abdm_consent_artefacts WHERE consent_id = "
                                          "'r2-signed'"))).scalar_one() is True
    txn = await _hi(fake_gateway, "r2-signed")
    await drain()
    assert len(_bundles(fake_gateway, txn)) == 1


async def test_a_replayed_token_with_another_body_is_dropped(fake_gateway, make_member_key, owner_conn):
    """Q-14 / security I-4 replay: a genuine token seen once with one body is dropped with another body (within its
    lifetime) — TOKEN_REPLAYED, metadata only, nothing processed."""
    from tests.test_abdm_r1_callbacks import CONSENT_PATH, _post
    from tests.test_abdm_r1_callbacks import _lab as lab
    await lab(make_member_key, owner_conn)
    token = fake_gateway.state.callback_token()
    first = {"notification": {"status": "REVOKED", "consentId": "consent-replay-1"}}
    forged = {"notification": {"status": "REVOKED", "consentId": "consent-replay-2"}}
    assert await _post(fake_gateway, CONSENT_PATH, first, token=token) == 202
    assert await _post(fake_gateway, CONSENT_PATH, forged, token=token) == 202
    rows = (await owner_conn.execute(text("SELECT status::text, drop_reason::text FROM abdm_callbacks WHERE kind = "
                                          "'CONSENT_HIP_NOTIFY' ORDER BY received_at, id"))).all()
    assert [tuple(r) for r in rows] == [("PENDING", None), ("DROPPED", "TOKEN_REPLAYED")]


async def test_the_same_token_and_body_again_is_not_a_replay(fake_gateway, make_member_key, owner_conn):
    """Q-14: ABDM re-delivering the same callback (same token, same body) is a repeat, not a forgery."""
    from tests.test_abdm_r1_callbacks import CONSENT_PATH, _post
    from tests.test_abdm_r1_callbacks import _lab as lab
    await lab(make_member_key, owner_conn)
    token = fake_gateway.state.callback_token()
    body = {"notification": {"status": "REVOKED", "consentId": "consent-replay-3"}}
    rid = str(uuid.uuid4())
    assert await _post(fake_gateway, CONSENT_PATH, body, token=token, request_id=rid) == 202
    assert await _post(fake_gateway, CONSENT_PATH, body, token=token, request_id=rid) == 202
    rows = (await owner_conn.execute(text("SELECT status::text FROM abdm_callbacks WHERE kind = 'CONSENT_HIP_NOTIFY'"))
            ).scalars().all()
    assert rows == ["PENDING"]


# ================================================================================================ security minors
async def test_a_revocation_is_recorded_while_the_labs_hfr_id_is_not_in_force(client, make_member_key, owner_conn,
                                                                              fake_gateway):
    """Security M-1 (the reviewer's probe): the HFR id is briefly released; the patient's REVOKE arrives then → it is
    recorded against the artefact; the HFR id comes back; the HIU asks again → refused, nothing served."""
    w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812336031")
    await _grant(fake_gateway, [cc], consent_id="r2-lost")
    await drain()
    await owner_conn.execute(text("UPDATE members SET hfr_id = NULL WHERE id = :m"), {"m": w.near.member_id})
    await _revoke(fake_gateway, "r2-lost")
    await drain()
    events = (await owner_conn.execute(text("SELECT status::text FROM abdm_consent_events WHERE consent_id = "
                                            "'r2-lost' ORDER BY 1"))).scalars().all()
    assert events == ["GRANTED", "REVOKED"]
    await owner_conn.execute(text("UPDATE members SET hfr_id = :h WHERE id = :m"), {"h": HFR_A, "m": w.near.member_id})
    txn = await _hi(fake_gateway, "r2-lost")
    await drain()
    assert _bundles(fake_gateway, txn) == []
    assert (await _transfer(owner_conn, txn))["status"] == "REFUSED"


async def test_the_hiu_is_never_told_the_patient_said_no(client, make_member_key, owner_conn, fake_gateway):
    """Security M-6: a "no" after linking → the HIU's notify says NOT_AVAILABLE, never DECLINED (or NOT_AGREED)."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812336041")
    await _grant(fake_gateway, [cc], consent_id="r2-no")
    await drain()
    from tests.test_patient_links import open_order
    patient = await open_order(client, "+919812336041")
    assert (await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)).status_code == 200
    txn = await _hi(fake_gateway, "r2-no")
    await drain()
    assert _bundles(fake_gateway, txn) == []
    [status] = _notify(fake_gateway)
    assert [s["description"] for s in status["statusResponses"]] == ["NOT_AVAILABLE"]
    reason = (await owner_conn.execute(text(
        "SELECT i.reason::text FROM abdm_hi_transfer_items i JOIN abdm_hi_transfers t ON t.id = i.transfer_id WHERE "
        "t.transaction_id = :t"), {"t": txn})).scalar_one()
    assert reason == "DECLINED"                        # our own record keeps the true reason


async def test_a_queued_transfer_needs_its_artefact(make_member_key, owner_conn, db_session):
    """Security M-10: the service role cannot queue a transfer with no artefact behind it."""
    from tests.catalogue_helpers import receivable_lab
    lab = await receivable_lab(make_member_key, owner_conn, "Transfer Lab – TEST ONLY")
    nested = await db_session.begin_nested()
    with pytest.raises(DBAPIError):
        await db_session.execute(text(
            "INSERT INTO abdm_hi_transfers (transaction_id, consent_id, lab_member_id, status, deadline_at) VALUES "
            "('x-r2', 'no-such', :lab, 'QUEUED', now() + interval '1 hour')"), {"lab": lab.member_id})
    await nested.rollback()


@pytest.mark.parametrize("value", ["0.0.0.0/0", "10.0.0.0/8", "proxy.internal", "999.1.1.1"])
def test_trusted_proxies_must_be_addresses(value, monkeypatch):
    """Security M-10: a CIDR range or a name never matches an exact peer address — refused at start, not ignored."""
    from app.config import Settings, get_settings
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    with pytest.raises(ValidationError, match="ABDM_TRUSTED_PROXIES"):
        Settings(_env_file=None, **{**get_settings().model_dump(), "ABDM_TRUSTED_PROXIES": value})


@pytest.mark.parametrize("claim", ["exp", "iat"])
@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
async def test_a_non_finite_time_in_a_token_is_refused(fake_gateway, make_member_key, owner_conn, claim, value):
    """Security M-4: ``exp`` / ``iat`` of NaN or ±infinity → BAD_TOKEN (a NaN exp never expired; a NaN iat skipped the
    lifetime check)."""
    from app.abdm.tokens import JwtVerifier

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    s = fake_gateway.state
    now = int(time.time())
    claims = {"iss": s.token_issuer, "aud": s.token_audience, "iat": now, "exp": now + 300, "jti": str(uuid.uuid4())}
    raw = json.dumps(claims).replace(f'"{claim}": {claims[claim]}', f'"{claim}": {value}')
    head = b64(json.dumps({"alg": "RS256", "typ": "JWT", "kid": "fake-1"}).encode())
    payload = b64(raw.encode())
    sig = s.callback_key.sign(f"{head}.{payload}".encode(), padding.PKCS1v15(), hashes.SHA256())
    from app.abdm.models import AbdmDropReason
    assert await JwtVerifier().verify(f"{head}.{payload}.{b64(sig)}") == AbdmDropReason.BAD_TOKEN
