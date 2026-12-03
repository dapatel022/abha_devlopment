"""Regression tests for the round-2 independent review findings (R2-xx in the ledger)."""

import asyncio
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text

BACKEND = Path(__file__).resolve().parents[1]
OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:test"}  # noqa: E731


# ---------------------------------------------------------------- R2-01 last_used_at
async def test_burst_on_a_stale_key_does_not_exhaust_the_pool(client, make_member_key, owner_conn):
    key = await make_member_key("LAB", "Burst Lab – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED' WHERE id = :id"), {"id": key.member_id})
    started = time.perf_counter()
    responses = await asyncio.gather(*[
        client.get("/api/v1/members/me", headers={"X-API-Key": key.raw}) for _ in range(20)])
    elapsed = time.perf_counter() - started
    assert [r.status_code for r in responses] == [200] * 20
    assert elapsed < 2.5


async def test_last_used_at_is_kept_even_when_the_request_fails(client, operator_key, owner_conn):
    r = await client.get("/api/v1/members/me", headers={"X-API-Key": operator_key.raw})  # 403 → rollback
    assert r.status_code == 403
    fresh = (await owner_conn.execute(text(
        "SELECT now() - last_used_at < interval '1 minute' FROM api_keys WHERE id = :id"),
        {"id": operator_key.id})).scalar_one()
    assert fresh is True


# ---------------------------------------------------------------- R2-02 credentials
def test_settings_have_no_owner_credentials():
    from app.config import Settings
    assert "MIGRATION_DATABASE_URL" not in Settings.model_fields


def test_service_refuses_owner_url_in_its_environment_outside_local(monkeypatch):
    from pydantic import ValidationError

    from app.config import Settings
    monkeypatch.setenv("MIGRATION_DATABASE_URL", "postgresql+asyncpg://network_owner:x@h/db")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ENVIRONMENT="production", DATABASE_URL="postgresql+asyncpg://a:b@h/db",
                 PII_HMAC_KEY="a" * 64, PII_ENCRYPTION_KEY="ZmDfcTF7_60GrrY167zsiPd67pEvs0aGOv2oasOM1Pg=",
                 AUDIT_REF_KEY="b" * 64)


def test_migrations_run_without_any_service_secret():
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PII_", "AUDIT_REF_", "DATABASE_URL"))}
    env["MIGRATION_DATABASE_URL"] = os.environ["TEST_MIGRATION_DATABASE_URL"]
    env["ORDER_NETWORK_NO_ENV_FILE"] = "1"
    result = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=str(BACKEND), env=env,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-500:]


# ---------------------------------------------------------------- R2-06 secrets in startup errors
def test_bad_key_value_is_not_printed_in_startup_errors(monkeypatch):
    from pydantic import ValidationError

    from app.config import Settings
    secret = "f" * 31
    with pytest.raises(ValidationError) as err:
        Settings(_env_file=None, ENVIRONMENT="local", DATABASE_URL="postgresql+asyncpg://a:b@h/db",
                 PII_HMAC_KEY=secret, PII_ENCRYPTION_KEY="ZmDfcTF7_60GrrY167zsiPd67pEvs0aGOv2oasOM1Pg=",
                 AUDIT_REF_KEY="b" * 64)
    assert secret not in str(err.value)


@pytest.mark.parametrize("field,value", [
    ("PII_HMAC_KEY", "x" * 64),                 # not hex
    ("PII_HMAC_KEY", "ab" * 15),                # 15 bytes
    ("PII_ENCRYPTION_KEY", " ZmDfcTF7_60GrrY167zsiPd67pEvs0aGOv2oasOM1Pg="),
    ("ENVIRONMENT", None),                      # required: no fail-open default
])
def test_settings_reject_weak_or_missing_values(monkeypatch, field, value):
    from pydantic import ValidationError

    from app.config import Settings
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    values = dict(ENVIRONMENT="local", DATABASE_URL="postgresql+asyncpg://a:b@h/db", PII_HMAC_KEY="a" * 64,
                  PII_ENCRYPTION_KEY="ZmDfcTF7_60GrrY167zsiPd67pEvs0aGOv2oasOM1Pg=", AUDIT_REF_KEY="b" * 64)
    if value is None:
        values.pop(field)
    else:
        values[field] = value
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **values)


def test_previous_key_must_differ_from_current():
    from pydantic import ValidationError

    from app.config import Settings
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ENVIRONMENT="local", DATABASE_URL="postgresql+asyncpg://a:b@h/db",
                 PII_HMAC_KEY="a" * 64, PII_HMAC_KEY_PREVIOUS="a" * 64,
                 PII_ENCRYPTION_KEY="ZmDfcTF7_60GrrY167zsiPd67pEvs0aGOv2oasOM1Pg=", AUDIT_REF_KEY="b" * 64)


# ---------------------------------------------------------------- R2-05 member status
from fastapi import APIRouter, Depends  # noqa: E402

from app.auth.deps import Caller, require_caller  # noqa: E402

_any = APIRouter()


@_any.get("/_probe/any")
async def _any_route(caller: Caller = Depends(require_caller)):
    return {"ok": True}


async def test_rejected_member_is_refused_on_every_route(client, member_key, owner_conn):
    """Plan 02 / R-01 changed this test: a SUSPENDED member is no longer refused everywhere (it may
    continue existing work, tests/test_status_split.py); a REJECTED one still is."""
    client._transport.app.include_router(_any)
    await owner_conn.execute(text("UPDATE members SET verification_status = 'REJECTED' WHERE id = :id"),
                             {"id": member_key.member_id})
    r = await client.get("/_probe/any", headers={"X-API-Key": member_key.raw})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBER_REJECTED"


async def test_unverified_members_are_denied_by_default(member_key):
    from fastapi import HTTPException  # noqa: F401

    from app.auth.deps import Caller, require_member
    from app.auth.models import KeyRole
    from app.errors import ApiError
    from app.members.models import MemberKind, VerificationStatus
    pending = Caller(key_id=member_key.id, role=KeyRole.MEMBER, member_id=member_key.member_id,
                     member_kind=MemberKind.LAB, verification_status=VerificationStatus.PENDING, actor_user_id=None)
    with pytest.raises(ApiError) as err:
        await require_member(pending)
    assert err.value.code == "MEMBER_NOT_APPROVED"


async def test_pending_member_can_still_see_itself(client, member_key):
    r = await client.get("/api/v1/members/me", headers={"X-API-Key": member_key.raw})
    assert r.status_code == 200 and r.json()["verification_status"] == "PENDING"


async def test_concurrent_revokes_write_one_audit_row(client, operator_key, member_key, owner_conn):
    path = f"/api/v1/admin/api-keys/{member_key.id}/revoke"
    results = await asyncio.gather(*[client.post(path, headers=OP(operator_key)) for _ in range(5)])
    assert all(r.status_code == 200 for r in results)
    count = (await owner_conn.execute(text(
        "SELECT count(*) FROM audit_events WHERE action = 'api_key.revoked' AND subject_id = :id"),
        {"id": str(member_key.id)})).scalar_one()
    assert count == 1


# ---------------------------------------------------------------- R2-03 outbox
from app.db import SessionLocal  # noqa: E402
from app.outbox import worker  # noqa: E402
from app.outbox.models import OutboxEvent, OutboxStatus  # noqa: E402
from app.outbox.service import enqueue  # noqa: E402


async def _event(event_type="test.event") -> uuid.UUID:
    async with SessionLocal() as s:
        e = await enqueue(s, event_type=event_type, payload={"order_id": str(uuid.uuid4())})
        await s.commit()
        return e.id


async def _row(event_id):
    async with SessionLocal() as s:
        return await s.get(OutboxEvent, event_id)


@pytest.fixture
def handlers(monkeypatch):
    registry: dict = {}
    monkeypatch.setattr(worker, "HANDLERS", registry)
    return registry


async def test_exhausted_event_is_failed_not_claimed_again(handlers, owner_conn):
    calls = []

    @worker.register("test.event")
    async def _h(session, event):
        calls.append(1)

    event_id = await _event()
    await owner_conn.execute(text(f"UPDATE outbox_events SET attempts = {worker.MAX_ATTEMPTS}"))
    await worker.run_once()
    row = await _row(event_id)
    assert calls == [] and row.status == OutboxStatus.FAILED and row.last_error == "ATTEMPTS_EXHAUSTED"


async def test_handler_transaction_outlives_the_handler_timeout(handlers):
    seen = {}

    @worker.register("test.event")
    async def _h(session, event):
        seen["idle"] = (await session.execute(text("SHOW idle_in_transaction_session_timeout"))).scalar_one()

    await _event()
    await worker.run_once()
    import re
    number, unit = re.fullmatch(r"(\d+)(ms|s|min|h)", seen["idle"]).groups()
    seconds = int(number) * {"ms": 0.001, "s": 1, "min": 60, "h": 3600}[unit]
    assert seconds > worker.HANDLER_TIMEOUT_SECONDS


async def test_failure_bookkeeping_never_touches_a_finished_event(handlers):
    event_id = await _event()
    async with SessionLocal() as s:
        await s.execute(text("UPDATE outbox_events SET status = 'DONE', attempts = 3 WHERE id = :id"), {"id": event_id})
        await s.commit()
    await worker._record_failure(event_id, 3, "TimeoutError")
    row = await _row(event_id)
    assert row.status == OutboxStatus.DONE and row.last_error is None


async def test_worker_stops_between_events(handlers):
    stop = asyncio.Event()

    @worker.register("test.event")
    async def _h(session, event):
        stop.set()

    for _ in range(5):
        await _event()
    assert await worker.run_once(stop=stop) == 1


# ---------------------------------------------------------------- R2-04 logging
async def test_access_line_uses_the_route_template_not_the_raw_path(client, caplog):
    import logging
    caplog.set_level(logging.INFO)
    member = str(uuid.uuid4())
    await client.post(f"/api/v1/admin/members/{member}/api-keys", json={"name": "x"}, headers={"X-API-Key": "no"})
    lines = [r.getMessage() for r in caplog.records if r.name == "app.access"]
    assert any("/api/v1/admin/members/{member_id}/api-keys 401" in line for line in lines)
    assert not any(member in line for line in lines)


def test_real_api_process_writes_timestamped_access_lines(tmp_path):
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = dict(os.environ)
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory", "--host",
                             "127.0.0.1", "--port", str(port), "--no-access-log"], cwd=str(BACKEND), env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.monotonic() + 60            # a deadline, not a count: a loaded host starts slowly
        while True:
            try:
                httpx.get(f"http://127.0.0.1:{port}/health", timeout=2)
                break
            except httpx.HTTPError:
                if time.monotonic() > deadline or proc.poll() is not None:
                    raise
                time.sleep(0.2)
        httpx.get(f"http://127.0.0.1:{port}/api/v1/members/me?api_key=onk_hidden", timeout=2)
    finally:
        proc.terminate()
        out, _ = proc.communicate(timeout=10)
    access = [line for line in out.splitlines() if "app.access" in line]
    assert any("GET /api/v1/members/me 401" in line for line in access), out[-800:]
    assert all(line[:4].isdigit() for line in access)          # starts with a timestamp
    assert "onk_hidden" not in out


# ---------------------------------------------------------------- R2-08 identifier guard
from app.audit.service import AuditPolicyError, assert_clean_payload  # noqa: E402
from app.security import crypto  # noqa: E402
from app.security.identifiers import looks_like_identifier  # noqa: E402


@pytest.mark.parametrize("key", ["patientName", "fullName", "firstName", "patient_id", "localPatientId", "mrn",
                                 "uhid", "otpCode", "whatsapp", "msisdn", "contact", "guardian-name"])
def test_person_keys_are_refused_in_any_spelling(key):
    with pytest.raises(AuditPolicyError):
        assert_clean_payload({key: "x"})


@pytest.mark.parametrize("value", ["98 76 54 32 10", "(987) 654-3210", "+91 (987) 654-3210", "1234,5678,9012",
                                   "1234—5678—9012", "1234−5678−9012", "98765​43210", "9876_543_210",
                                   "rahul@ndhm", "asha.k@example.com", 9876543210.0,
                                   "98765432109876543210aaaaaaaaaaaa", "234567890124"])
def test_more_identifier_shapes_are_refused(value):
    assert looks_like_identifier(value)


def test_payload_key_names_are_checked_for_identifiers():
    with pytest.raises(AuditPolicyError):
        assert_clean_payload({"9876543210": 1})


def test_actor_with_email_is_refused_by_the_api_guard():
    assert looks_like_identifier("user@example.com")


@pytest.mark.parametrize("value", ["202611230001", "8901234567893", "1732380000000", "2026-11-23 2026-11-24"])
def test_ordinary_reference_numbers_are_allowed(value):
    assert not looks_like_identifier(value)


def test_generated_references_are_never_refused():
    for _ in range(20000):
        assert not looks_like_identifier(crypto.subject_ref(str(uuid.uuid4()), uuid.uuid4().hex))
        assert not looks_like_identifier(crypto.key_fingerprint(uuid.uuid4().hex * 2))
    assert crypto.subject_ref("m", "p").startswith("sr_")
    assert crypto.key_fingerprint("a" * 64).startswith("kf_")


_internal = APIRouter()


@_internal.get("/_probe/internal-policy")
async def _internal_policy():
    assert_clean_payload({"note": "9876543210"})


async def test_policy_violation_by_server_code_is_a_logged_500(client, caplog):
    import logging
    caplog.set_level(logging.WARNING)
    client._transport.app.include_router(_internal)
    r = await client.get("/_probe/internal-policy")
    assert r.status_code == 500 and r.json()["detail"]["code"] == "INTERNAL_ERROR"
    assert "AuditPolicyError" in caplog.text and "9876543210" not in caplog.text


# ---------------------------------------------------------------- R2-09 / R2-10 schema
async def test_models_match_the_migrations(owner_conn):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    import app.models_registry  # noqa: F401
    from app.db import Base

    def _diff(sync_conn):
        ctx = MigrationContext.configure(sync_conn, opts={"compare_type": True, "compare_server_default": True})
        return compare_metadata(ctx, Base.metadata)

    diff = await owner_conn.run_sync(_diff)
    assert diff == [], diff


def test_downgrade_is_refused_outside_local_and_test():
    env = dict(os.environ, ENVIRONMENT="staging", MIGRATION_DATABASE_URL=os.environ["TEST_MIGRATION_DATABASE_URL"])
    result = subprocess.run([sys.executable, "-m", "alembic", "downgrade", "-1"], cwd=str(BACKEND), env=env,
                            capture_output=True, text=True)
    assert result.returncode != 0 and "downgrade" in result.stderr.lower()


# ---------------------------------------------------------------- R2-11 guards without tests + minors
async def test_statement_timeout_is_set_on_service_sessions(db_session):
    assert (await db_session.execute(text("SHOW statement_timeout"))).scalar_one() == "10s"


async def test_naive_cursor_is_422(client, operator_key):
    import base64
    cursor = base64.urlsafe_b64encode(f"2026-11-23T10:00:00|{uuid.uuid4()}".encode()).decode().rstrip("=")
    r = await client.get(f"/api/v1/admin/members?after={cursor}", headers=OP(operator_key))
    assert r.status_code == 422


async def test_at_sign_in_actor_header_is_400(client, member_key):
    r = await client.get("/api/v1/members/me", headers={"X-API-Key": member_key.raw, "X-Actor-Id": "a@b"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "ACTOR_INVALID"


@pytest.mark.parametrize("name", ["Lab\x00 One", "Lab\x07 Two"])
async def test_control_characters_are_422_not_500(client, operator_key, name):
    r = await client.post("/api/v1/admin/members", json={"kind": "LAB", "legal_name": name}, headers=OP(operator_key))
    assert r.status_code == 422


async def test_malformed_json_has_no_character_offset_field(client, operator_key):
    r = await client.post("/api/v1/admin/members", content=b'{"kind": "LAB", "legal_name": ',
                          headers={**OP(operator_key), "Content-Type": "application/json"})
    assert r.status_code == 422 and r.json()["detail"]["field"] is None


async def test_public_schema_is_published_without_admin_routes(client):
    r = await client.get("/api/v1/openapi.json")
    assert r.status_code == 200
    paths = r.json()["paths"]
    assert "/api/v1/members/me" in paths and not any(p.startswith("/api/v1/admin") for p in paths)


async def test_app_role_cannot_delete_keys_or_members(owner_conn):
    privileges = (await owner_conn.execute(text(
        "SELECT has_table_privilege('network_app', 'api_keys', 'DELETE'), "
        "has_table_privilege('network_app', 'members', 'DELETE')"))).one()
    assert tuple(privileges) == (False, False)


async def test_record_read_is_stored_with_access_read(db_session, owner_conn):
    from app.audit.service import AuditService
    event = await AuditService(db_session).record_read(
        actor_key_id=None, actor_type="SYSTEM", actor_user_id=None, action="member.viewed",
        subject_type="member", subject_id=str(uuid.uuid4()))
    await db_session.commit()
    stored = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE id = :id"),
                                       {"id": event.id})).scalar_one()
    assert stored == {"access": "READ"}


def test_cli_operator_key_requires_a_named_actor():
    result = subprocess.run([sys.executable, "-m", "app.cli", "create-operator-key", "--name", "x"],
                            cwd=str(BACKEND), env=dict(os.environ), capture_output=True, text=True)
    assert result.returncode != 0 and "--actor" in result.stderr
