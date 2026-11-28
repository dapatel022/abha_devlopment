"""Plan 06 task A1: ABDM settings, the error parser, the gateway headers, ABHA id helpers and RSA-OAEP-SHA1 — pure code,
no database and no network (P6-7, P6-8, P6-10, P6-34, P6-35; research §2.2–2.3)."""

from __future__ import annotations

import base64
import json
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from pydantic import SecretStr, ValidationError


# --------------------------------------------------------------------------- the error parser
def test_parse_error_body_shapes():
    from app.abdm.errors import AbdmAction, parse_error
    shapes = [{"error": {"code": "ABDM-1016", "message": "Invalid timestamp"}},
              {"code": "ABDM-1016", "message": "Invalid timestamp"},
              {"errorCode": "ABDM-1016", "errorMessage": "Invalid timestamp"},
              [{"code": "ABDM-1016", "message": "Invalid timestamp"}, {"code": "ABDM-1022", "message": "x"}]]
    for shape in shapes:
        err = parse_error(400, json.dumps(shape).encode())
        assert err is not None and err.code == "ABDM-1016", shape
    for raw in ("ABDM-1016: ", "ABDM-1016:"):
        assert parse_error(400, json.dumps({"code": raw}).encode()).code == "ABDM-1016"
    # The code in the body is read BEFORE the status: a 404 carrying ABDM-1016 asks for a new request id.
    assert parse_error(404, json.dumps({"code": "ABDM-1016"}).encode()).action == AbdmAction.NEW_REQUEST_ID
    assert parse_error(503, None).action == AbdmAction.RETRY
    assert parse_error(503, b"<html>gateway</html>").action == AbdmAction.RETRY
    assert parse_error(400, json.dumps({"code": "ABDM-9999"}).encode()).action == AbdmAction.FIX_REQUEST
    assert parse_error(401, None).action == AbdmAction.FIX_AUTH
    assert parse_error(200, b"{}") is None and parse_error(202, None) is None
    err = parse_error(400, json.dumps({"error": {"code": "ABDM-1016", "message": "Invalid timestamp"}}).encode())
    assert err.http_status == 400 and err.message == "Invalid timestamp"


def test_throttle_codes():
    from app.abdm.errors import AbdmAction, parse_error
    for status in (200, 400, 404, 429, 500, 503):
        assert parse_error(status if status >= 300 else 400, json.dumps({"code": "ABDM-1022"}).encode()).action \
            == AbdmAction.BACKOFF
        assert parse_error(status if status >= 300 else 400, json.dumps({"code": "ABDM-1027"}).encode()).action \
            == AbdmAction.BLOCKED
    for code in ("ABDM-1061", "ABDM-1062", "ABDM-1063", "ABDM-1112"):
        assert parse_error(400, json.dumps({"code": code}).encode()).action == AbdmAction.CANNOT_PROCEED


def test_reused_code_reads_message(monkeypatch):
    """A code reused with different messages: a (code, message-prefix) entry wins over the plain code entry. The
    research names no reused code whose messages need DIFFERENT actions (Ruling A1-2), so the test installs one."""
    from app.abdm import error_codes
    from app.abdm.errors import AbdmAction, parse_error
    monkeypatch.setitem(error_codes.ERROR_ACTIONS, "ABDM-7777", AbdmAction.CANNOT_PROCEED)
    monkeypatch.setitem(error_codes.ERROR_ACTIONS_BY_MESSAGE, ("ABDM-7777", "Please retry"), AbdmAction.RETRY)
    monkeypatch.setitem(error_codes.ERROR_ACTIONS_BY_MESSAGE, ("ABDM-7777", "Token expired"), AbdmAction.FIX_AUTH)
    def action(message):
        return parse_error(400, json.dumps({"code": "ABDM-7777", "message": message}).encode()).action
    assert action("Please retry later") == AbdmAction.RETRY
    assert action("Token expired at 10:00") == AbdmAction.FIX_AUTH
    assert action("Something else") == AbdmAction.CANNOT_PROCEED
    assert action(None) == AbdmAction.CANNOT_PROCEED


# --------------------------------------------------------------------------- headers
def test_timestamp_format():
    from app.abdm.headers import format_timestamp
    moment = datetime(2026, 11, 28, 10, 15, 30, 123400, tzinfo=timezone.utc)
    assert format_timestamp(moment) == "2026-11-28T10:15:30.123Z"
    assert format_timestamp(datetime(2026, 11, 28, 10, 15, 30, tzinfo=timezone.utc)) == "2026-11-28T10:15:30.000Z"
    ist = timezone(timedelta(hours=5, minutes=30))
    assert format_timestamp(datetime(2026, 11, 28, 15, 45, 30, tzinfo=ist)) == "2026-11-28T10:15:30.000Z"
    with pytest.raises(ValueError):
        format_timestamp(datetime(2026, 11, 28, 10, 15, 30))


def test_build_headers():
    from app.abdm.headers import build_headers
    rid = uuid.uuid4()
    session = build_headers(request_id=rid, cm_id="sbx", token=None)
    assert session["REQUEST-ID"] == str(rid) and session["X-CM-ID"] == "sbx"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", session["TIMESTAMP"])
    assert "Authorization" not in session
    assert set(session) == {"REQUEST-ID", "TIMESTAMP", "X-CM-ID"}
    full = build_headers(request_id=rid, cm_id="abdm", token="tok", hip_id="IN1010000001", hiu_id="IN2", link_token="lt",
                         x_token="xt")
    assert full["Authorization"] == "Bearer tok" and full["X-HIP-ID"] == "IN1010000001" and full["X-HIU-ID"] == "IN2"
    assert full["X-LINK-TOKEN"] == "lt" and full["X-token"] == "Bearer xt" and full["X-CM-ID"] == "abdm"


# --------------------------------------------------------------------------- ABHA ids
def _luhn_digit(body: str) -> str:
    total = 0
    for i, ch in enumerate(reversed(body)):
        d = int(ch)
        if i % 2 == 0:
            d *= 2
            d -= 9 if d > 9 else 0
        total += d
    return str((10 - total % 10) % 10)


def test_abha_number_format_and_luhn():
    from app.abdm.abha_ids import format_abha_number, luhn_valid
    assert format_abha_number("91123456789015") == "91-1234-5678-9015"
    assert format_abha_number("91-1234-5678-9015") == "91-1234-5678-9015"
    for bad in ("9112345678901", "911234567890155", "91a2345678901x"):
        with pytest.raises(ValueError):
            format_abha_number(bad)
    good = "9112345678901" + _luhn_digit("9112345678901")
    assert luhn_valid(good)
    changed = good[:5] + str((int(good[5]) + 1) % 10) + good[6:]
    assert not luhn_valid(changed)
    i = next(i for i in range(13) if good[i] != good[i + 1])
    swapped = good[:i] + good[i + 1] + good[i] + good[i + 2:]
    assert not luhn_valid(swapped)
    assert not luhn_valid("") and not luhn_valid("12ab")


def test_abha_address_normalise():
    from app.abdm.abha_ids import mask_abha_address, normalise_abha_address
    assert normalise_abha_address(" Ravi.Kumar@SBX ") == "ravi.kumar@sbx"
    assert normalise_abha_address("ravi_k1@abdm") == "ravi_k1@abdm"
    for bad in ("a@sbx", "ravi@gmail.com", "ravi kumar@abdm", "@sbx", "ravi@", ".ravi@sbx", "r" * 40 + "@sbx",
                "ravi@sbx.in", "ra\x00vi@sbx"):
        with pytest.raises(ValueError):
            normalise_abha_address(bad)
    assert mask_abha_address("ravi.kumar@sbx") == "r*********@sbx"
    assert mask_abha_address("abc@abdm") == "a**@abdm"


def test_protect_abha_address_uses_its_own_purpose():
    from app.abdm.abha_ids import protect_abha_address
    from app.security import crypto
    p = protect_abha_address(" Ravi.Kumar@SBX ")
    assert p.digest == crypto.lookup_digest("ravi.kumar@sbx", purpose="abha_address")
    assert p.digest != crypto.lookup_digest("ravi.kumar@sbx", purpose="abha")
    assert crypto.decrypt(p.encrypted) == "ravi.kumar@sbx" and p.mask == "r*********@sbx"


# --------------------------------------------------------------------------- RSA-OAEP-SHA1
def test_rsa_oaep_sha1_round_trip():
    from app.abdm.rsa_oaep import encrypt_oaep_sha1
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    der = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    bare = base64.b64encode(der).decode()
    pem = key.public_key().public_bytes(serialization.Encoding.PEM,
                                        serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    for public in (bare, pem, f"  {bare}\n"):
        ct = base64.b64decode(encrypt_oaep_sha1("91-1234-5678-9015", public))
        sha1 = padding.OAEP(mgf=padding.MGF1(hashes.SHA1()), algorithm=hashes.SHA1(), label=None)
        assert key.decrypt(ct, sha1) == b"91-1234-5678-9015"
        sha256 = padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)
        with pytest.raises(ValueError):
            key.decrypt(ct, sha256)
    with pytest.raises(ValueError):
        encrypt_oaep_sha1("x", "not a key")


async def test_certificate_cache_fetches_once_per_window():
    from app.abdm.rsa_oaep import CertificateCache
    calls = []
    clock = [1000.0]

    async def fetch(kind):
        calls.append(kind)
        return f"KEY-{kind}-{len(calls)}"
    cache = CertificateCache(fetch, ttl_seconds=3600, clock=lambda: clock[0])
    assert await cache.get("abha") == "KEY-abha-1"
    assert await cache.get("abha") == "KEY-abha-1"
    assert await cache.get("phr") == "KEY-phr-2"
    clock[0] += 3601
    assert await cache.get("abha") == "KEY-abha-3"
    assert calls == ["abha", "phr", "abha"]


# --------------------------------------------------------------------------- settings
def _settings(**overrides):
    from app.config import Settings, get_settings
    base = get_settings().model_dump()
    base.update(overrides)
    return Settings(_env_file=None, **base)


def test_abdm_settings_validator(monkeypatch):
    from app.config import SECRET_SETTINGS, get_settings
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)   # a production service refuses to start with it
    s = _settings()
    assert (s.ABDM_ENVIRONMENT, s.abdm_cm_id, s.abdm_gateway_url) == ("sandbox", "sbx", "https://dev.abdm.gov.in")
    assert s.abdm_abha_url == "https://abhasbx.abdm.gov.in"
    prod = _settings(ABDM_ENVIRONMENT="production")
    assert (prod.abdm_cm_id, prod.abdm_gateway_url) == ("abdm", "https://apis.abdm.gov.in")
    assert _settings(ABDM_GATEWAY_BASE_URL="http://127.0.0.1:9460/").abdm_gateway_url == "http://127.0.0.1:9460"
    # Recommended answers are the defaults (OD6-1..OD6-8).
    assert (s.ABDM_LINK_POLICY, s.ABDM_SMS_NOTIFY_POLICY, s.ABDM_DISCOVERY_POLICY) == (
        "PER_ORDER_AGREEMENT", "AFTER_AGREEMENT", "STRICT_AGREED_ONLY")
    assert (s.ABDM_LINK_QUIET_MINUTES, s.ABDM_WITHDRAWN_SERVE, s.ABHA_CREATION_ENABLED, s.ABDM_REQUIRE_LAB_DPA,
            s.ABDM_STRUCTURED_REPORTS) == (60, "NOTHING", False, True, "WHEN_AVAILABLE")
    ready = {"ABDM_CLIENT_ID": "c", "ABDM_CLIENT_SECRET": "s3cret-value-xyz", "ABDM_CALLBACK_PUBLIC_BASE_URL":
             "https://bridge.example.in/abdm"}
    _settings(ABDM_ENABLED=True, **ready)
    for missing in ready:
        with pytest.raises(ValidationError):
            _settings(ABDM_ENABLED=True, **{k: v for k, v in ready.items() if k != missing})
    prod_env = {"ENVIRONMENT": "production"}
    with pytest.raises(ValidationError, match="ABDM_GATEWAY_BASE_URL"):
        _settings(ABDM_GATEWAY_BASE_URL="http://127.0.0.1:9460", **prod_env)
    with pytest.raises(ValidationError, match="ABDM_ABHA_BASE_URL"):
        _settings(ABDM_ABHA_BASE_URL="http://127.0.0.1:9460", **prod_env)
    with pytest.raises(ValidationError, match="https"):
        _settings(ABDM_CALLBACK_PUBLIC_BASE_URL="http://bridge.example.in/abdm", **prod_env)
    _settings(ABDM_CALLBACK_PUBLIC_BASE_URL="https://bridge.example.in/abdm", **prod_env)
    with pytest.raises(ValidationError, match="ABHA_CREATION_ENABLED"):
        _settings(ABHA_CREATION_ENABLED=True)
    with pytest.raises(ValidationError, match="ABDM_REQUIRE_LAB_DPA"):
        _settings(ABDM_REQUIRE_LAB_DPA=False, **prod_env)
    _settings(ABDM_REQUIRE_LAB_DPA=False)
    with pytest.raises(ValidationError, match="FIDELIUS_CLI_JAR"):
        _settings(FIDELIUS_BACKEND="cli")
    with pytest.raises(ValidationError, match="FIDELIUS_CLI_JAR"):
        _settings(FIDELIUS_BACKEND="cli", FIDELIUS_CLI_JAR="/nonexistent/fidelius.jar")
    for name in ("ABDM_TOKEN_REFRESH_MARGIN_SECONDS", "ABDM_HTTP_TIMEOUT_SECONDS", "ABDM_MAX_ATTEMPTS",
                 "ABDM_CALLBACK_WAIT_MINUTES", "ABDM_BACKOFF_1022_SECONDS", "ABDM_BACKOFF_MAX_SECONDS",
                 "ABDM_BLOCK_1027_HOURS", "ABDM_POLL_SECONDS", "ABDM_DISCOVERY_BUDGET_SECONDS",
                 "ABDM_REORDER_WAIT_SECONDS", "ABDM_TRANSFER_DEADLINE_MINUTES", "ABDM_TRANSFER_MAX_PAGE_BYTES",
                 "ABDM_LINK_TOKEN_TTL_DAYS", "ABDM_CERT_CACHE_SECONDS", "ABHA_VERIFY_OTP_PER_ORDER_PER_DAY",
                 "ABHA_VERIFY_ATTEMPT_MINUTES"):
        with pytest.raises(ValidationError, match=name):
            _settings(**{name: 0})
    with pytest.raises(ValidationError):
        _settings(ABDM_LINK_QUIET_MINUTES=-1)
    _settings(ABDM_LINK_QUIET_MINUTES=0)     # 0 = link at once (OD6-4)
    # The secret: a SecretStr, masked in every repr (NB-021).
    secret = _settings(ABDM_ENABLED=True, **ready)
    assert isinstance(secret.ABDM_CLIENT_SECRET, SecretStr)
    assert "s3cret-value-xyz" not in repr(secret) and "s3cret-value-xyz" not in str(secret)
    assert "ABDM_CLIENT_SECRET" in SECRET_SETTINGS
    assert "s3cret-value-xyz" not in repr(get_settings())
