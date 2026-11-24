import pytest
from pydantic import ValidationError

from app.config import Settings

_URLS = {
    "DATABASE_URL": "postgresql+asyncpg://u:p@localhost/x",
    "MIGRATION_DATABASE_URL": "postgresql+asyncpg://u:p@localhost/x",
}
_GOOD_FERNET = "ZmDfcTF7_60GrrY167zsiPd67pEvs0aGOv2oasOM1Pg="


def _clear_keys(monkeypatch):
    for name in ("PII_HMAC_KEY", "PII_ENCRYPTION_KEY", "PII_HMAC_KEY_PREVIOUS", "PII_ENCRYPTION_KEY_PREVIOUS"):
        monkeypatch.delenv(name, raising=False)


def test_settings_refuse_to_load_without_keys(monkeypatch):
    _clear_keys(monkeypatch)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **_URLS)


def test_settings_reject_a_non_fernet_encryption_key(monkeypatch):
    _clear_keys(monkeypatch)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, PII_HMAC_KEY="a" * 64, PII_ENCRYPTION_KEY="not-a-fernet-key", **_URLS)


def test_settings_reject_a_short_hmac_key(monkeypatch):
    _clear_keys(monkeypatch)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, PII_HMAC_KEY="short", PII_ENCRYPTION_KEY=_GOOD_FERNET, **_URLS)


def test_settings_reject_whitespace_around_a_key(monkeypatch):
    _clear_keys(monkeypatch)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, PII_HMAC_KEY=" " + "a" * 64, PII_ENCRYPTION_KEY=_GOOD_FERNET, **_URLS)


def test_settings_accept_good_keys_and_default_abdm_off(monkeypatch):
    _clear_keys(monkeypatch)
    s = Settings(_env_file=None, PII_HMAC_KEY="a" * 64, PII_ENCRYPTION_KEY=_GOOD_FERNET,
                 AUDIT_REF_KEY="b" * 64, **_URLS)
    assert s.ABDM_ENABLED is False
    assert s.SERVICE_NAME == "order-network"


async def test_health_returns_ok(client):
    r = await client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


async def test_validation_error_does_not_echo_input(client, operator_key):
    long_name = "Z" * 300
    r = await client.post("/api/v1/admin/members", json={"kind": "LAB", "legal_name": long_name},
                          headers={"X-API-Key": operator_key.raw, "X-Actor-Id": "ops:test"})
    assert r.status_code == 422
    assert long_name not in r.text
    assert r.json()["detail"] == {"code": "VALIDATION_ERROR", "message": "Request is not valid",
                                  "field": "legal_name"}
