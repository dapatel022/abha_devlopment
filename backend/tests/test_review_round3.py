"""Regression tests for the round-3 independent review findings (R3-xx in the ledger)."""

import asyncio
import logging
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from fastapi import APIRouter
from pydantic import ValidationError
from sqlalchemy import text

BACKEND = Path(__file__).resolve().parents[1]
FERNET = "ZmDfcTF7_60GrrY167zsiPd67pEvs0aGOv2oasOM1Pg="
OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:test"}  # noqa: E731


def _settings(env_file=None, **overrides):
    from app.config import Settings
    values = dict(ENVIRONMENT="local", DATABASE_URL="postgresql+asyncpg://network_app:x@h/db",
                  PII_HMAC_KEY="a" * 64, PII_ENCRYPTION_KEY=FERNET, AUDIT_REF_KEY="b" * 64)
    values.update(overrides)
    return Settings(_env_file=env_file, **values)


# ---------------------------------------------------------------- R3-01 owner role
async def test_database_role_check_refuses_the_owner_role():
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.db import DatabaseRoleError, verify_database_role
    owner = create_async_engine(os.environ["TEST_MIGRATION_DATABASE_URL"])
    try:
        with pytest.raises(DatabaseRoleError):
            await verify_database_role(owner)
    finally:
        await owner.dispose()


async def test_database_role_check_accepts_the_app_role():
    from app.db import get_engine, verify_database_role
    await verify_database_role(get_engine())


async def test_ready_reports_a_wrong_database_role(client, monkeypatch):
    import app.db as db

    async def _wrong(engine):
        raise db.DatabaseRoleError("owns tables")

    monkeypatch.setattr(db, "verify_database_role", _wrong)
    r = await client.get("/ready")
    assert r.status_code == 503 and r.json() == {"status": "not_ready", "reason": "database_role"}


@pytest.mark.parametrize("name", ["MIGRATION_DATABASE_URL", "NETWORK_OWNER_PASSWORD", "POSTGRES_PASSWORD"])
def test_owner_values_in_the_env_file_are_refused(tmp_path, name):
    from app.config import ForbiddenServiceSecretError
    env_file = tmp_path / ".env"
    env_file.write_text(f"{name}=s3cret-value\n")
    with pytest.raises(ForbiddenServiceSecretError) as err:
        _settings(env_file=env_file)
    assert name in str(err.value) and "s3cret-value" not in str(err.value)


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize("name", ["MIGRATION_DATABASE_URL", "NETWORK_OWNER_PASSWORD", "POSTGRES_PASSWORD"])
def test_owner_values_in_the_environment_are_refused(monkeypatch, environment, name):
    monkeypatch.setenv(name, "something")
    with pytest.raises(ValidationError):
        _settings(ENVIRONMENT=environment)


# ---------------------------------------------------------------- R3-02 newline keys
@pytest.mark.parametrize("field", ["PII_HMAC_KEY", "AUDIT_REF_KEY"])
def test_key_with_trailing_newline_is_refused(field):
    with pytest.raises(ValidationError):
        _settings(**{field: ("c" * 64) + "\n"})


# ---------------------------------------------------------------- R3-03 raw path in the error log
_boom = APIRouter()


@_boom.get("/_probe/invites/{token}")
async def _raise(token: str):
    raise RuntimeError("boom")


async def test_error_log_line_uses_the_route_template(client, caplog):
    caplog.set_level(logging.INFO)
    client._transport.app.include_router(_boom)
    r = await client.get("/_probe/invites/SECRET-TOKEN-9876543210")
    assert r.status_code == 500
    app_text = "\n".join(rec.getMessage() for rec in caplog.records if rec.name.startswith("app"))
    assert "/_probe/invites/{token}" in app_text and "SECRET-TOKEN" not in app_text


# ---------------------------------------------------------------- R3-04 body size
async def test_oversized_body_is_refused_before_it_is_read(client, operator_key):
    big = b'{"kind": "LAB", "legal_name": "' + b"x" * (1_100_000) + b'"}'
    r = await client.post("/api/v1/admin/members", content=big,
                          headers={**OP(operator_key), "Content-Type": "application/json"})
    assert r.status_code == 413


# ---------------------------------------------------------------- R3-05 client-side timeouts
async def test_engines_have_client_side_timeouts():
    from app.db import get_bookkeeping_engine, get_engine
    for engine in (get_engine(), get_bookkeeping_engine()):
        async with engine.connect() as conn:
            raw = (await conn.get_raw_connection()).driver_connection
            assert raw._config.command_timeout and raw._config.command_timeout > 0


# ---------------------------------------------------------------- R3-06 downgrade guard
def test_downgrade_through_the_python_api_is_refused_outside_local():
    code = ("from alembic.config import Config; from alembic import command; "
            "command.downgrade(Config('alembic.ini'), '-1')")
    env = dict(os.environ, ENVIRONMENT="staging", MIGRATION_DATABASE_URL=os.environ["TEST_MIGRATION_DATABASE_URL"])
    result = subprocess.run([sys.executable, "-c", code], cwd=str(BACKEND), env=env, capture_output=True, text=True)
    assert result.returncode != 0 and "downgrade" in result.stderr.lower()


def test_every_dropping_downgrade_calls_the_shared_guard():
    for path in sorted((BACKEND / "alembic" / "versions").glob("*.py")):
        source = path.read_text()
        body = source[source.index("def downgrade"):]
        if "drop_table" in body or "drop_column" in body:
            assert "refuse_destructive_downgrade()" in body, path.name


# ---------------------------------------------------------------- R3-07 / R3-08 guard
from app.security.identifiers import AuditPolicyError, assert_clean_payload, looks_like_identifier  # noqa: E402


@pytest.mark.parametrize("actor", ["sr_98765432109876543210987654321098", "kf_919876543210",
                                   "00000000-0000-4000-8000-919876543210"])
async def test_generated_shapes_are_not_exempt_for_caller_input(client, member_key, actor):
    r = await client.get("/api/v1/members/me", headers={"X-API-Key": member_key.raw, "X-Actor-Id": actor})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "ACTOR_INVALID"


@pytest.mark.parametrize("value", ["98765  43210", "98765 - 43210", "1234  5678  9012", "1234|5678|9012",
                                   "1234:5678:9012", "98765­43210", "rahul＠abdm", "asha＠example.com",
                                   "⁹⁸⁷⁶⁵⁴³²¹⁰", "sr_9876543210-abc", "9" * 64])
def test_more_disguised_identifiers_are_refused(value):
    assert looks_like_identifier(value)


@pytest.mark.parametrize("key", ["guardian", "relation", "home_address", "lab_address", "address_line1",
                                 "location", "lat", "lng", "ip_address", "otpCode", "otp_hash"])
def test_more_person_keys_are_refused(key):
    with pytest.raises(AuditPolicyError):
        assert_clean_payload({key: "x"})


@pytest.mark.parametrize("key", ["lab_name", "facility_name", "panel_name", "drug_name", "file_name",
                                 "slot_preference", "slot_period"])
def test_ordinary_keys_are_allowed(key):
    assert_clean_payload({key: "CBC"})


# ---------------------------------------------------------------- R3-09 audit key ring
def test_subject_refs_cover_every_retired_audit_key(monkeypatch):
    from app.config import get_settings
    from app.security import crypto
    settings = get_settings()
    first = crypto.subject_ref("m", "p")
    monkeypatch.setattr(settings, "AUDIT_REF_KEYS_RETIRED", [settings.AUDIT_REF_KEY])
    monkeypatch.setattr(settings, "AUDIT_REF_KEY", "d" * 64)
    second = crypto.subject_ref("m", "p")
    monkeypatch.setattr(settings, "AUDIT_REF_KEYS_RETIRED", [settings.AUDIT_REF_KEYS_RETIRED[0], "d" * 64])
    monkeypatch.setattr(settings, "AUDIT_REF_KEY", "e" * 64)
    refs = crypto.subject_refs("m", "p")
    assert refs[0] == crypto.subject_ref("m", "p") and set(refs[1:]) == {first, second}


def test_retired_audit_keys_are_parsed_from_a_list():
    s = _settings(AUDIT_REF_KEYS_RETIRED="c" * 64 + "," + "d" * 64)
    assert s.AUDIT_REF_KEYS_RETIRED == ["c" * 64, "d" * 64]


# ---------------------------------------------------------------- R3-10 route inventory
PUBLIC_ROUTES = {"/health", "/ready", "/api/v1/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}


def test_every_route_requires_a_caller_or_is_explicitly_public():
    from fastapi.routing import APIRoute

    from app.auth.deps import require_caller
    from app.main import create_app

    def _depends_on_caller(dependant) -> bool:
        return any(d.call is require_caller or _depends_on_caller(d) for d in dependant.dependencies)

    for route in create_app().routes:
        if isinstance(route, APIRoute) and route.path not in PUBLIC_ROUTES:
            assert _depends_on_caller(route.dependant), f"{route.path} has no caller dependency"


def test_any_caller_alias_is_gone():
    import app.auth.deps as deps
    assert not hasattr(deps, "AnyCaller")


_member_route = APIRouter()


async def test_member_caller_alias_requires_approval(client, member_key):
    from app.auth.deps import MemberCaller

    @_member_route.get("/_probe/member-only")
    async def _only(caller: MemberCaller):
        return {"ok": True}

    client._transport.app.include_router(_member_route)
    r = await client.get("/_probe/member-only", headers={"X-API-Key": member_key.raw})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBER_NOT_APPROVED"


# ---------------------------------------------------------------- R3-11 names
@pytest.mark.parametrize("name", ["Lab‮TSET", "Lab Two", "Lab\x85Three", "Lab⁦X⁩"])
async def test_display_spoofing_characters_are_refused(client, operator_key, name):
    r = await client.post("/api/v1/admin/members", json={"kind": "LAB", "legal_name": name}, headers=OP(operator_key))
    assert r.status_code == 422


async def test_indic_names_are_accepted_and_nfc_normalised(client, operator_key):
    name = "श्री लैब‍ – TEST ONLY"
    r = await client.post("/api/v1/admin/members", json={"kind": "LAB", "legal_name": name}, headers=OP(operator_key))
    assert r.status_code == 201
    import unicodedata
    assert r.json()["legal_name"] == unicodedata.normalize("NFC", name)


# ---------------------------------------------------------------- R3-12 key integrity in the database
@pytest.mark.parametrize("column,value", [("role", "'OPERATOR'"), ("key_hash", "'00'"), ("member_id", "NULL")])
async def test_app_role_cannot_rewrite_key_identity(member_key, column, value):
    from app.db import SessionLocal
    async with SessionLocal() as s:
        with pytest.raises(Exception, match=r"permission denied|immutable"):
            await s.execute(text(f"UPDATE api_keys SET {column} = {value} WHERE id = :id"), {"id": member_key.id})


# ---------------------------------------------------------------- R3-13 parity incl. checks and enums
async def test_check_constraints_and_enum_labels_match_the_models(owner_conn):
    from sqlalchemy import CheckConstraint, Enum

    import app.models_registry  # noqa: F401
    from app.db import Base
    model_checks = {c.name for t in Base.metadata.tables.values() for c in t.constraints
                    if isinstance(c, CheckConstraint)}
    db_checks = set((await owner_conn.execute(text(
        "SELECT conname FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace "
        "WHERE contype = 'c' AND nspname = 'public'"))).scalars().all())
    assert model_checks == db_checks
    model_enums = {col.type.name: list(col.type.enums) for t in Base.metadata.tables.values()
                   for col in t.columns if isinstance(col.type, Enum)}
    for name, labels in model_enums.items():
        db_labels = (await owner_conn.execute(text(
            "SELECT enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid WHERE typname = :n "
            "ORDER BY enumsortorder"), {"n": name})).scalars().all()
        assert db_labels == labels, name


# ---------------------------------------------------------------- R3-14 database-level timeouts
async def test_database_has_timeout_defaults(owner_conn):
    settings = (await owner_conn.execute(text(
        "SELECT unnest(setconfig) FROM pg_db_role_setting s JOIN pg_database d ON d.oid = s.setdatabase "
        "WHERE d.datname = current_database() AND s.setrole = 0"))).scalars().all()
    assert any(s.startswith("statement_timeout=") for s in settings)
    assert any(s.startswith("idle_in_transaction_session_timeout=") for s in settings)


# ---------------------------------------------------------------- R3-17 surviving sabotages
from app.db import SessionLocal  # noqa: E402
from app.outbox import worker  # noqa: E402
from app.outbox.models import OutboxEvent  # noqa: E402
from app.outbox.service import enqueue  # noqa: E402


async def _event() -> uuid.UUID:
    async with SessionLocal() as s:
        e = await enqueue(s, event_type="test.event", payload={"order_id": str(uuid.uuid4())})
        await s.commit()
        return e.id


async def test_failure_bookkeeping_with_a_stale_token_changes_nothing():
    event_id = await _event()
    async with SessionLocal() as s:
        await s.execute(text("UPDATE outbox_events SET attempts = 2 WHERE id = :id"), {"id": event_id})
        await s.commit()
    await worker._record_failure(event_id, 1, "TimeoutError")
    async with SessionLocal() as s:
        row = await s.get(OutboxEvent, event_id)
    assert row.last_error is None and row.attempts == 2


async def test_claim_skips_a_locked_event_instead_of_waiting(monkeypatch, owner_conn):
    from tests.conftest import _owner_engine
    monkeypatch.setattr(worker, "HANDLERS", {})
    done = []

    @worker.register("test.event")
    async def _h(session, event):
        done.append(event.id)

    first = await _event()
    second = await _event()
    engine = _owner_engine()
    async with engine.connect() as conn:
        await conn.begin()
        await conn.execute(text("SELECT 1 FROM outbox_events WHERE id = :id FOR UPDATE"), {"id": first})
        handled = await asyncio.wait_for(worker.run_once(batch_size=1), 3)
        await conn.rollback()
    await engine.dispose()
    assert handled == 1 and done == [second]


def test_outbox_requeue_names_the_person():
    result = subprocess.run([sys.executable, "-m", "app.cli", "outbox-requeue"], cwd=str(BACKEND),
                            env=dict(os.environ), capture_output=True, text=True)
    assert result.returncode != 0 and "--actor" in result.stderr
