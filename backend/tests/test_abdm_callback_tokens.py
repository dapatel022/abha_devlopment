"""Security review C-1 / C-2 of the callback receiver (coordinator's fix order, during Task A5).

C-1: an unverified callback must never become work outside local/test. A verifier seam checks the callback's bearer
token (RS256 JWT: issuer, audience, expiry, signature against configured public keys or a JWKS); the fake gateway signs
its callbacks with a test key, so the path runs in every test. The service refuses to START with ABDM on and no working
verifier outside local/test. Part B (B8) still has to bind this to ABDM's REAL keys and claims.

C-2: the cheap header checks (bearer, token, facility) run BEFORE the body is read; a declared Content-Length over the cap
is refused unread; the body is read in chunks and reading stops as soon as the cap is passed (TOO_LARGE).
"""

from __future__ import annotations

import base64
import json
import time
import uuid

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from pydantic import ValidationError
from sqlalchemy import text

from tests.abdm_helpers import HFR_A, lab_with_hfr
from tests.catalogue_helpers import receivable_lab

PATH = "/abdm/api/v3/hip/patient/care-context/discover"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _jwt(key, claims: dict, *, alg="RS256", kid="fake-1") -> str:
    head = _b64(json.dumps({"alg": alg, "typ": "JWT", "kid": kid}).encode())
    body = _b64(json.dumps(claims).encode())
    sig = key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256()) if alg == "RS256" else b""
    return f"{head}.{body}.{_b64(sig)}"


def _claims(fake, **over) -> dict:
    now = int(time.time())
    # Review round 2 (Q-14): a jti per token (the replay store refuses a token re-used with another body).
    return {"iss": fake.state.token_issuer, "aud": fake.state.token_audience, "iat": now, "exp": now + 300,
            "jti": str(uuid.uuid4()), **over}


async def _lab(make_member_key, owner_conn):
    lab = await receivable_lab(make_member_key, owner_conn, "Token Lab – TEST ONLY")
    await lab_with_hfr(owner_conn, lab.member_id, HFR_A)


async def _post(fake, authorization: str | None):
    import httpx
    headers = {"REQUEST-ID": str(uuid.uuid4()), "X-HIP-ID": HFR_A}
    if authorization is not None:
        headers["Authorization"] = authorization
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fake.our_app), base_url="http://ours.test") as c:
        r = await c.post(PATH, json={"transactionId": "t-1"}, headers=headers)
    assert r.status_code == 202 and r.content == b""


async def _last(owner_conn):
    return (await owner_conn.execute(text("SELECT status, drop_reason, body_encrypted, bearer_present FROM "
                                          "abdm_callbacks ORDER BY received_at DESC, id DESC LIMIT 1"))).one()


async def test_fake_gateway_callbacks_are_signed_and_verified(fake_gateway, make_member_key, owner_conn):
    await _lab(make_member_key, owner_conn)
    await fake_gateway.control.post("/_control/callback", json={"kind": "DISCOVER", "body": {"transactionId": "t"},
                                                                "hip": HFR_A})
    row = await _last(owner_conn)
    assert (row.status, row.drop_reason) == ("PENDING", None) and row.body_encrypted is not None
    from app.config import get_settings
    assert get_settings().ABDM_CALLBACK_TOKEN_VERIFY == "JWT"


@pytest.mark.parametrize("case", ["none", "empty", "garbage", "wrong_signature", "expired", "wrong_audience",
                                  "wrong_issuer", "alg_none", "unknown_kid_other_key", "not_yet_valid"])
async def test_unverified_callbacks_are_dropped(fake_gateway, make_member_key, owner_conn, case):
    await _lab(make_member_key, owner_conn)
    fake = fake_gateway
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    auth = {
        "none": None,
        "empty": "Bearer ",
        "garbage": "Bearer not-a-jwt",
        "wrong_signature": "Bearer " + _jwt(other, _claims(fake)),
        "expired": "Bearer " + _jwt(fake.state.callback_key, _claims(fake, exp=int(time.time()) - 3600)),
        "wrong_audience": "Bearer " + _jwt(fake.state.callback_key, _claims(fake, aud="someone-else")),
        "wrong_issuer": "Bearer " + _jwt(fake.state.callback_key, _claims(fake, iss="https://evil.example")),
        "alg_none": "Bearer " + _jwt(fake.state.callback_key, _claims(fake), alg="none"),
        "unknown_kid_other_key": "Bearer " + _jwt(other, _claims(fake), kid="other"),
        "not_yet_valid": "Bearer " + _jwt(fake.state.callback_key, _claims(fake, nbf=int(time.time()) + 3600)),
    }[case]
    await _post(fake, auth)
    row = await _last(owner_conn)
    expected = {"none": "NO_BEARER", "empty": "NO_BEARER", "expired": "TOKEN_EXPIRED", "not_yet_valid": "TOKEN_EXPIRED",
                "wrong_audience": "TOKEN_WRONG_AUDIENCE", "wrong_issuer": "TOKEN_WRONG_ISSUER"}.get(case, "BAD_TOKEN")
    assert (row.status, row.drop_reason, row.body_encrypted) == ("DROPPED", expected, None)


async def test_a_valid_token_passes(fake_gateway, make_member_key, owner_conn):
    await _lab(make_member_key, owner_conn)
    await _post(fake_gateway, "Bearer " + _jwt(fake_gateway.state.callback_key, _claims(fake_gateway)))
    assert (await _last(owner_conn)).status == "PENDING"
    # An audience given as a list that contains ours also passes.
    await _post(fake_gateway, "Bearer " + _jwt(fake_gateway.state.callback_key, _claims(
        fake_gateway, aud=["x", fake_gateway.state.token_audience])))
    assert (await _last(owner_conn)).status == "PENDING"


async def test_keys_from_a_jwks(fake_gateway, make_member_key, owner_conn, monkeypatch):
    from app.abdm import tokens
    from app.config import get_settings
    await _lab(make_member_key, owner_conn)
    monkeypatch.setattr(get_settings(), "ABDM_CALLBACK_TOKEN_PUBLIC_KEYS", [])
    monkeypatch.setattr(get_settings(), "ABDM_CALLBACK_JWKS_URL", "http://fake-abdm.test/_test/jwks")
    tokens.reset_cache()
    await _post(fake_gateway, "Bearer " + _jwt(fake_gateway.state.callback_key, _claims(fake_gateway)))
    assert (await _last(owner_conn)).status == "PENDING"
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    await _post(fake_gateway, "Bearer " + _jwt(other, _claims(fake_gateway)))
    assert (await _last(owner_conn)).drop_reason == "BAD_TOKEN"


def _settings(**overrides):
    from app.config import Settings, get_settings
    base = get_settings().model_dump()
    base.update(overrides)
    return Settings(_env_file=None, **base)


def test_startup_refused_outside_local_test_without_a_working_verifier(monkeypatch):
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    from cryptography.hazmat.primitives import serialization
    spki = base64.b64encode(key.public_key().public_bytes(serialization.Encoding.DER,
                                                          serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
    on = {"ENVIRONMENT": "production", "ABDM_ENABLED": True, "ABDM_CLIENT_ID": "c", "ABDM_CLIENT_SECRET": "s",
          "ABDM_CALLBACK_PUBLIC_BASE_URL": "https://bridge.example.in/abdm"}
    with pytest.raises(ValidationError, match="ABDM_CALLBACK_TOKEN_VERIFY"):
        _settings(**on)                                            # presence-only: refused
    with pytest.raises(ValidationError, match="ABDM_CALLBACK_TOKEN"):
        _settings(**on, ABDM_CALLBACK_TOKEN_VERIFY="JWT")          # no issuer / audience / keys
    with pytest.raises(ValidationError, match="ABDM_CALLBACK_TOKEN_PUBLIC_KEYS"):
        _settings(**on, ABDM_CALLBACK_TOKEN_VERIFY="JWT", ABDM_CALLBACK_TOKEN_ISSUER="https://iss",
                  ABDM_CALLBACK_TOKEN_AUDIENCE="aud", ABDM_CALLBACK_TOKEN_PUBLIC_KEYS="bm90LWEta2V5")
    with pytest.raises(ValidationError, match="ABDM_CALLBACK_JWKS_URL"):
        _settings(**on, ABDM_CALLBACK_TOKEN_VERIFY="JWT", ABDM_CALLBACK_TOKEN_ISSUER="https://iss",
                  ABDM_CALLBACK_TOKEN_AUDIENCE="aud", ABDM_CALLBACK_JWKS_URL="http://keys.example.in/jwks")
    # Review round 2 (Q-14 — changed deliberately): a working verifier is now necessary but not enough — the other B8
    # pieces and Part B's confirmation are needed too (test_abdm_r2_transfer); with them, the verifier passes.
    import app.config
    monkeypatch.setattr(app.config, "ABDM_B8_FORMATS_CONFIRMED", True)
    b8 = {"ABDM_CONSENT_SIGNATURE_VERIFY": "RS256", "ABDM_CONSENT_SIGNATURE_PUBLIC_KEYS": spki}
    ok = _settings(**on, **b8, ABDM_CALLBACK_TOKEN_VERIFY="JWT", ABDM_CALLBACK_TOKEN_ISSUER="https://iss",
                   ABDM_CALLBACK_TOKEN_AUDIENCE="aud", ABDM_CALLBACK_TOKEN_PUBLIC_KEYS=spki)
    assert [spki] == ok.ABDM_CALLBACK_TOKEN_PUBLIC_KEYS
    _settings(**on, **b8, ABDM_CALLBACK_TOKEN_VERIFY="JWT", ABDM_CALLBACK_TOKEN_ISSUER="https://iss",
              ABDM_CALLBACK_TOKEN_AUDIENCE="aud", ABDM_CALLBACK_JWKS_URL="https://keys.example.in/jwks")
    # Switched off: nothing is checked. In local/test, presence-only stays possible (the fake gateway, dev).
    _settings(ENVIRONMENT="production")
    _settings(ENVIRONMENT="test", ABDM_ENABLED=True, ABDM_CLIENT_ID="c", ABDM_CLIENT_SECRET="s",
              ABDM_CALLBACK_PUBLIC_BASE_URL="http://127.0.0.1:8300/abdm")


# --------------------------------------------------------------------------------------------- C-2: the size cap
async def _asgi_post(app, headers: dict, chunks: list[bytes]) -> tuple[int, list[int]]:
    """A raw ASGI request, so the test controls Content-Length and chunking; returns (status, bytes handed over)."""
    pending = list(chunks)
    handed: list[int] = []

    async def receive():
        if pending:
            chunk = pending.pop(0)
            handed.append(len(chunk))
            return {"type": "http.request", "body": chunk, "more_body": bool(pending)}
        return {"type": "http.disconnect"}
    sent: list[dict] = []

    async def send(message):
        sent.append(message)
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": PATH, "raw_path": PATH.encode(), "query_string": b"", "root_path": "",
             "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
             "client": ("127.0.0.1", 50000), "server": ("ours.test", 80)}
    await app(scope, receive, send)
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    return status, handed


def _good_headers(fake, **extra) -> dict:
    return {"REQUEST-ID": str(uuid.uuid4()), "X-HIP-ID": HFR_A, "Content-Type": "application/json",
            "Authorization": "Bearer " + _jwt(fake.state.callback_key, _claims(fake)), **extra}


async def test_chunked_body_over_the_cap_stops_reading(fake_gateway, make_member_key, owner_conn):
    await _lab(make_member_key, owner_conn)
    chunks = [b'{"transactionId": "t", "pad": "'] + [b"x" * 65536] * 12 + [b'"}']   # ~786 KB, no Content-Length
    status, handed = await _asgi_post(fake_gateway.our_app, _good_headers(fake_gateway), chunks)
    assert status == 202
    assert sum(handed) <= 256 * 1024 + 65536 + 64          # reading stopped right after the cap was passed
    assert len(handed) < len(chunks)
    row = await _last(owner_conn)
    assert (row.status, row.drop_reason, row.body_encrypted) == ("DROPPED", "TOO_LARGE", None)


async def test_declared_length_over_the_cap_is_refused_unread(fake_gateway, make_member_key, owner_conn):
    await _lab(make_member_key, owner_conn)
    status, handed = await _asgi_post(fake_gateway.our_app, _good_headers(fake_gateway, **{
        "Content-Length": str(300 * 1024)}), [b'{"transactionId": "t"}'])
    assert status == 202 and handed == []
    assert (await _last(owner_conn)).drop_reason == "TOO_LARGE"


async def test_header_checks_run_before_the_body_is_read(fake_gateway, make_member_key, owner_conn):
    await _lab(make_member_key, owner_conn)
    for headers, reason in ((_good_headers(fake_gateway, Authorization=""), "NO_BEARER"),
                            (_good_headers(fake_gateway, Authorization="Bearer garbage"), "BAD_TOKEN"),
                            (_good_headers(fake_gateway, **{"X-HIP-ID": "IN9999999999"}), "FOREIGN_FACILITY")):
        status, handed = await _asgi_post(fake_gateway.our_app, headers, [b'{"transactionId": "t"}'] * 3)
        assert status == 202 and handed == [], reason
        assert (await _last(owner_conn)).drop_reason == reason


# --------------------------------------------------------------------------- review C-4 / C-5 (the verifier itself)
def _raw_jwt(key, header: object, claims: dict) -> str:
    head = _b64(json.dumps(header).encode()) if not isinstance(header, bytes) else _b64(header)
    body = _b64(json.dumps(claims).encode())
    sig = key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{_b64(sig)}"


async def _jwks_mode(monkeypatch):
    from app.abdm import tokens
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_CALLBACK_TOKEN_PUBLIC_KEYS", [])
    monkeypatch.setattr(get_settings(), "ABDM_CALLBACK_JWKS_URL", "http://fake-abdm.test/_test/jwks")
    tokens.reset_cache()


@pytest.mark.parametrize("down", [False, True])
async def test_forged_kids_cause_at_most_one_key_fetch_a_minute(fake_gateway, monkeypatch, down):
    import asyncio

    from app.abdm.models import AbdmDropReason
    from app.abdm.tokens import JwtVerifier
    await _jwks_mode(monkeypatch)
    fake_gateway.state.jwks_down = down
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = [_jwt(other, _claims(fake_gateway), kid=f"kid-{uuid.uuid4().hex}") for _ in range(100)]
    results = await asyncio.gather(*(JwtVerifier().verify(t) for t in forged[:50]))
    results += [await JwtVerifier().verify(t) for t in forged[50:]]
    assert set(results) == {AbdmDropReason.BAD_TOKEN}
    assert fake_gateway.state.jwks_fetches == 1
    # A minute later one more fetch is allowed — still only one for many forged tokens.
    from app.abdm import tokens
    tokens._jwks._fetched -= 61
    await asyncio.gather(*(JwtVerifier().verify(t) for t in forged[:20]))
    assert fake_gateway.state.jwks_fetches == 2
    # A non-string kid never triggers a fetch.
    tokens._jwks._fetched -= 61
    await JwtVerifier().verify(_raw_jwt(other, {"alg": "RS256", "kid": 7}, _claims(fake_gateway)))
    assert fake_gateway.state.jwks_fetches == 2


@pytest.mark.parametrize("header", [{"alg": "RS256", "kid": 7}, {"alg": "RS256", "kid": ["a", "b"]},
                                    {"alg": "RS256", "kid": {"x": 1}}, {"kid": "fake-1"}, {"alg": "none"},
                                    {"alg": ["RS256"]}, b"not json at all", b"[1, 2]", "a string header"])
async def test_malformed_headers_are_bad_token_never_an_error(fake_gateway, make_member_key, owner_conn,
                                                              monkeypatch, header):
    from app.abdm.models import AbdmDropReason
    from app.abdm.tokens import JwtVerifier
    token = _raw_jwt(fake_gateway.state.callback_key, header, _claims(fake_gateway))
    assert await JwtVerifier().verify(token) == AbdmDropReason.BAD_TOKEN
    await _jwks_mode(monkeypatch)
    assert await JwtVerifier().verify(token) == AbdmDropReason.BAD_TOKEN
    await _lab(make_member_key, owner_conn)
    await _post(fake_gateway, "Bearer " + token)          # 202, never a 500
    assert (await _last(owner_conn)).drop_reason == "BAD_TOKEN"


@pytest.mark.parametrize("claims", [[1, 2], "x", {"iss": 5, "aud": {"a": 1}, "exp": "soon"}, {"exp": [1]}])
async def test_malformed_claims_never_raise(fake_gateway, claims):
    from app.abdm.models import AbdmDropReason
    from app.abdm.tokens import JwtVerifier
    head = _b64(json.dumps({"alg": "RS256", "kid": "fake-1"}).encode())
    body = _b64(json.dumps(claims).encode())
    sig = fake_gateway.state.callback_key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    got = await JwtVerifier().verify(f"{head}.{body}.{_b64(sig)}")
    assert isinstance(got, AbdmDropReason)
