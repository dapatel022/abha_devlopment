"""Key rotation for protected phone/email values (plan-01 carry-forward obligation; plan 02 task 9).

Runs the REAL command line (``python -m app.cli rotate-pii-keys``) as a separate process with the
new keys in its environment, exactly as an operator would.
"""

import os
import secrets
import subprocess
import sys
from pathlib import Path

from cryptography.fernet import Fernet
from sqlalchemy import text

from tests.test_joining import invite_lab
from tests.test_people import make_user

BACKEND = Path(__file__).resolve().parents[1]


def _cli(*args, **env_overrides):
    env = {**os.environ, **env_overrides}
    for name, value in env_overrides.items():
        if value is None:
            env.pop(name, None)
    return subprocess.run([sys.executable, "-m", "app.cli", *args], cwd=str(BACKEND), env=env,
                          capture_output=True, text=True, timeout=120)


def _new_keys():
    from app.config import get_settings
    s = get_settings()
    return {"PII_HMAC_KEY": secrets.token_hex(32), "PII_HMAC_KEY_PREVIOUS": s.PII_HMAC_KEY,
            "PII_ENCRYPTION_KEY": Fernet.generate_key().decode(), "PII_ENCRYPTION_KEY_PREVIOUS": s.PII_ENCRYPTION_KEY}


def _register(keys: dict) -> dict:
    """Review round 2 (security M-1): the target keys' fingerprints are registered by the OWNER role first (the database
    accepts a rotated row only to a registered fingerprint). Returns ``keys`` for the rotation call."""
    from tests.conftest import TEST_MIGRATION_DATABASE_URL
    registered = _cli("register-key-fingerprints", **keys, MIGRATION_DATABASE_URL=TEST_MIGRATION_DATABASE_URL)
    assert registered.returncode == 0, registered.stderr[-800:]
    return keys


def test_every_encrypted_column_is_covered():
    """A new table with a protected value must be added to the rotation, or this fails."""
    import app.models_registry  # noqa: F401
    from app.db import Base
    from app.security.rotation import covered_columns
    encrypted = {(t.name, c.name) for t in Base.metadata.tables.values() for c in t.columns
                 if c.name.endswith("_encrypted")}
    assert encrypted and encrypted == covered_columns()


def test_every_keyed_digest_column_is_rotated_or_listed():
    """Plan 06 review round 3 (data M-2): every KEYED digest column is re-keyed by the rotation (a ciphertext beside it)
    or listed in ``DIGESTS_NOT_ROTATED`` with the reason it cannot be — a digest left on the old key while its row's
    fingerprint claims the new one is never silent."""
    import app.models_registry  # noqa: F401
    from app.db import Base
    from app.security.rotation import DIGESTS_NOT_ROTATED, PROTECTED_TABLES
    digests = {(t.name, c.name) for t in Base.metadata.tables.values() for c in t.columns if c.name.endswith("_digest")}
    rotated = {(t.table, f"{v.prefix}_digest") for t in PROTECTED_TABLES for v in t.values}
    assert ("abha_verification_attempts", "abha_digest") in rotated
    assert digests - rotated == set(DIGESTS_NOT_ROTATED)
    assert all(reason for reason in DIGESTS_NOT_ROTATED.values())


async def _seed(client, operator_key, member_key):
    await make_user(member_key.member_id)                                  # users (phone)
    await invite_lab(client, operator_key)                                 # members, member_invites, messages
    await client.post("/api/v1/auth/otp/request", json={"phone": "9000000101"})  # otp_challenges (+ message)
    import app.outbox.handlers  # noqa: F401
    from app.outbox.worker import run_once
    await run_once()


async def test_rotation_converts_and_lookups_still_work(client, operator_key, member_key, owner_conn, monkeypatch):
    await _seed(client, operator_key, member_key)
    keys = _register(_new_keys())
    before = _cli("rotate-pii-keys", "--verify", **keys)
    assert before.returncode == 1 and "still on an older key" in before.stdout
    rotated = _cli("rotate-pii-keys", **keys)
    assert rotated.returncode == 0, rotated.stderr
    after = _cli("rotate-pii-keys", "--verify", **keys)
    assert after.returncode == 0, after.stdout

    # Now the service runs with ONLY the new keys: everything must still be found and readable.
    from sqlalchemy import select

    from app.config import get_settings
    from app.db import SessionLocal
    from app.members.models import Member
    from app.messaging.models import OutgoingMessage
    from app.people.service import find_user_by_phone
    from app.security import crypto
    settings = get_settings()
    monkeypatch.setattr(settings, "PII_HMAC_KEY", keys["PII_HMAC_KEY"])
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY", keys["PII_ENCRYPTION_KEY"])
    monkeypatch.setattr(settings, "PII_HMAC_KEY_PREVIOUS", None)
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", None)
    async with SessionLocal() as s:
        assert (await find_user_by_phone(s, "+919000000101")) is not None
        for message in (await s.execute(select(OutgoingMessage))).scalars():
            assert crypto.decrypt(message.body_encrypted) and crypto.decrypt(message.destination_encrypted)
        lab = (await s.execute(select(Member).where(Member.contact_phone_encrypted.is_not(None)))).scalar_one()
        assert crypto.decrypt(lab.contact_phone_encrypted) == "+919000001001"
    fps = (await owner_conn.execute(text(
        "SELECT DISTINCT hmac_key_fp, enc_key_fp FROM users UNION SELECT DISTINCT hmac_key_fp, enc_key_fp "
        "FROM outgoing_messages UNION SELECT DISTINCT hmac_key_fp, enc_key_fp FROM member_invites "
        "UNION SELECT DISTINCT hmac_key_fp, enc_key_fp FROM otp_challenges"))).all()
    assert fps == [(crypto.key_fingerprint(keys["PII_HMAC_KEY"]), crypto.key_fingerprint(keys["PII_ENCRYPTION_KEY"]))]


async def test_dry_run_reads_but_writes_nothing(client, operator_key, member_key, owner_conn):
    await _seed(client, operator_key, member_key)
    before = (await owner_conn.execute(text("SELECT phone_digest, phone_encrypted FROM users"))).all()
    result = _cli("rotate-pii-keys", "--dry-run", **_new_keys())
    assert result.returncode == 0 and "dry run OK" in result.stdout
    assert (await owner_conn.execute(text("SELECT phone_digest, phone_encrypted FROM users"))).all() == before


async def test_refuses_without_previous_key(client, operator_key, member_key):
    await _seed(client, operator_key, member_key)
    keys = _new_keys()
    result = _cli("rotate-pii-keys", **{**keys, "PII_HMAC_KEY_PREVIOUS": None, "PII_ENCRYPTION_KEY_PREVIOUS": None})
    assert result.returncode != 0 and "PREVIOUS" in (result.stdout + result.stderr)


async def test_output_never_contains_values(client, operator_key, member_key):
    await _seed(client, operator_key, member_key)
    result = _cli("rotate-pii-keys", **_register(_new_keys()))
    for secret in ("9000000101", "9000001001", "oni_"):
        assert secret not in result.stdout + result.stderr
