"""Regression tests for the round-1 independent review findings (R1-xx in the ledger)."""

import logging
import uuid

import pytest
from fastapi import APIRouter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import DbSession

OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:test"}  # noqa: E731


# ---------------------------------------------------------------- R1-01 commit before response
async def test_commit_failure_is_a_500_not_a_201(client, operator_key, monkeypatch):
    async def _boom(self):
        raise RuntimeError("commit failed")

    monkeypatch.setattr(AsyncSession, "commit", _boom)
    r = await client.post("/api/v1/admin/members", json={"kind": "LAB", "legal_name": "Commit Lab – TEST ONLY"},
                          headers=OP(operator_key))
    assert r.status_code == 500
    assert r.json()["detail"]["code"] == "INTERNAL_ERROR"


# ---------------------------------------------------------------- R1-02 no values in logs
_leak = APIRouter()
SENTINEL = "98765-43210-SENTINEL"


@_leak.get("/_probe/leak")
async def _leaky(db: DbSession):
    await db.execute(text("SELECT CAST(:v AS uuid)"), {"v": SENTINEL})


async def test_db_error_through_the_api_logs_no_values(client, caplog):
    client._transport.app.include_router(_leak)
    caplog.set_level(logging.DEBUG)
    r = await client.get("/_probe/leak")
    assert r.status_code == 500 and r.json()["detail"]["code"] == "INTERNAL_ERROR"
    assert SENTINEL not in caplog.text
    assert SENTINEL not in r.text
    assert "DataError" in caplog.text or "InvalidTextRepresentation" in caplog.text  # still diagnosable


async def test_access_log_has_no_query_string(client, operator_key, caplog):
    caplog.set_level(logging.INFO)
    await client.get("/api/v1/members/me?api_key=onk_secretvalue123", headers={"X-API-Key": "nope"})
    app_lines = [r.getMessage() for r in caplog.records if r.name.startswith("app")]
    assert any("/api/v1/members/me 401" in line for line in app_lines)
    assert not any("onk_secretvalue123" in line for line in app_lines)


async def test_unknown_json_key_is_not_echoed(client, operator_key):
    r = await client.post("/api/v1/admin/members", json={"kind": "LAB", "legal_name": "Echo Lab", "9876543210": 1},
                          headers=OP(operator_key))
    assert r.status_code == 422 and "9876543210" not in r.text


async def test_crafted_cursor_is_422_not_500(client, operator_key):
    import base64
    cursor = base64.urlsafe_b64encode(f"0001-01-01T00:00:00+14:00|{uuid.uuid4()}".encode()).decode().rstrip("=")
    r = await client.get(f"/api/v1/admin/members?after={cursor}", headers=OP(operator_key))
    assert r.status_code == 422


# ---------------------------------------------------------------- R1-03 / R1-04 identifier guard
import hashlib  # noqa: E402
import secrets  # noqa: E402

from app.audit.service import AuditPolicyError, AuditService, assert_clean_payload, assert_no_identifier  # noqa: E402
from app.security.crypto import subject_ref  # noqa: E402


@pytest.mark.parametrize("payload", [
    {"local_patient_id": "9876543210"},
    {"order_id": "91-2345-6789-0123"},
    {"subject_id": "rahul@abdm"},
    {"note": "rahul.sharma@abdm"},
    {"note": "test.user@sbx"},
    {"note": "1234.5678.9012"},
    {"note": "1234/5678/9012"},
    {"note": "987 654 3210"},
    {"note": "+91 9876 543 210"},
    {"note": "98765.43210"},
    {"note": "९८७६५४३२१०"},
    {"note": "９８７６５４３２１０"},
    {"aadhar": "x"}, {"mobile_number": "x"}, {"patientPhone": "x"}, {"full_name": "x"}, {"guardian_email": "x"},
])
def test_guard_refuses_real_identifier_shapes_and_keys(payload):
    with pytest.raises(AuditPolicyError):
        assert_clean_payload(payload)


def test_guard_does_not_fire_on_the_services_own_values():
    for _ in range(3000):
        assert_clean_payload({
            "patient_ref": subject_ref(str(uuid.uuid4()), secrets.token_hex(8)),
            "report_sha256": hashlib.sha256(secrets.token_bytes(16)).hexdigest(),
            "event_id": str(uuid.uuid4()),
        })


@pytest.mark.parametrize("payload", [
    {"dates": "2026-01-15 2026-01-16"},
    {"ratio": 73.85674370000001},
    {"when": "2026-11-23T16:12:57.116616Z"},
    {"count": 1234567},
])
def test_guard_allows_ordinary_values(payload):
    assert_clean_payload(payload)


async def test_record_refuses_identifier_in_subject_id_and_actor(db_session):
    service = AuditService(db_session)
    common = dict(actor_key_id=None, actor_type="SYSTEM", action="x.y", subject_type="patient")
    with pytest.raises(AuditPolicyError):
        await service.record(**common, actor_user_id=None, subject_id="9876543210")
    with pytest.raises(AuditPolicyError):
        await service.record(**common, actor_user_id="98765 43210", subject_id=str(uuid.uuid4()))


_policy = APIRouter()


@_policy.get("/_probe/policy")
async def _raise_policy():
    assert_no_identifier("9876543210", "note")


async def test_uncaught_policy_error_is_a_generic_500_without_the_value(client):
    # Round 2 changed this: an AuditPolicyError reaching the top is a server bug (500, logged).
    # Caller-supplied values are answered with 400 at the edge (see test_legal_name_with_mobile_number_is_400).
    client._transport.app.include_router(_policy)
    r = await client.get("/_probe/policy")
    assert r.status_code == 500 and r.json()["detail"]["code"] == "INTERNAL_ERROR"
    assert "9876543210" not in r.text


async def test_legal_name_with_mobile_number_is_400(client, operator_key):
    r = await client.post("/api/v1/admin/members", json={"kind": "LAB", "legal_name": "Lab 98765 43210"},
                          headers=OP(operator_key))
    assert r.status_code == 400 and r.json()["detail"]["code"] == "IDENTIFIER_NOT_ALLOWED"


# ---------------------------------------------------------------- R1-07 / R1-12 database guarantees
from sqlalchemy.exc import DBAPIError, IntegrityError  # noqa: E402


async def _one_audit_row(db_session):
    event = await AuditService(db_session).record(
        actor_key_id=None, actor_type="SYSTEM", actor_user_id=None, action="probe.row",
        subject_type="probe", subject_id=str(uuid.uuid4()))
    await db_session.commit()
    return event


async def test_owner_cannot_delete_audit_rows(db_session, owner_conn):
    event = await _one_audit_row(db_session)
    with pytest.raises(DBAPIError, match="append-only"):
        await owner_conn.execute(text("DELETE FROM audit_events WHERE id = :id"), {"id": event.id})


async def test_owner_cannot_truncate_audit(db_session, owner_conn):
    await _one_audit_row(db_session)
    with pytest.raises(DBAPIError, match="append-only"):
        await owner_conn.execute(text("TRUNCATE audit_events"))


async def test_audit_time_comes_from_the_database_clock(db_session, owner_conn):
    from datetime import datetime, timezone
    event = await _one_audit_row(db_session)
    await owner_conn.execute(text("SELECT 1"))
    stored = (await owner_conn.execute(text("SELECT occurred_at, now() - occurred_at < interval '1 minute' AS fresh "
                                            "FROM audit_events WHERE id = :id"), {"id": event.id})).one()
    assert stored.fresh is True
    from app.audit.models import AuditEvent
    backdated = AuditEvent(actor_type="SYSTEM", action="probe.backdate", subject_type="probe",
                           subject_id=str(uuid.uuid4()), detail={},
                           occurred_at=datetime(2001, 1, 1, tzinfo=timezone.utc))
    db_session.add(backdated)
    await db_session.commit()
    year = (await owner_conn.execute(text("SELECT extract(year FROM occurred_at) FROM audit_events WHERE id = :id"),
                                     {"id": backdated.id})).scalar_one()
    assert int(year) >= 2026


async def test_member_key_without_member_is_impossible(db_session):
    from app.auth.models import ApiKey, KeyRole, generate_api_key
    _, prefix, digest = generate_api_key()
    db_session.add(ApiKey(role=KeyRole.MEMBER, member_id=None, name="bad", key_prefix=prefix, key_hash=digest))
    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_revoked_key_cannot_be_active(member_key, owner_conn):
    with pytest.raises(IntegrityError):
        await owner_conn.execute(text("UPDATE api_keys SET revoked_at = now() WHERE id = :id"), {"id": member_key.id})


async def test_rows_get_server_defaults(owner_conn):
    row = (await owner_conn.execute(text(
        "INSERT INTO members (kind, legal_name) VALUES ('LAB', 'Raw Insert Lab – TEST ONLY') "
        "RETURNING id, verification_status, created_at, updated_at"))).one()
    assert row.id and row.verification_status == "PENDING" and row.created_at and row.updated_at


#: The ONLY privileges the service role may hold on each table. A new table must be added here
#: deliberately, so a forgotten REVOKE on an append-only table fails the suite.
APP_ROLE_ALLOWLIST = {
    "audit_events": {"SELECT", "INSERT"},
    "members": {"SELECT", "INSERT", "UPDATE"},
    "api_keys": {"SELECT", "INSERT"},  # UPDATE only on chosen columns (migration 0007)
    "outbox_events": {"SELECT", "INSERT", "UPDATE", "DELETE"},
    "idempotency_keys": {"SELECT", "INSERT", "UPDATE"},  # retention job will run as the owner (NB-004)
    "doctors": {"SELECT", "INSERT", "UPDATE"},
    "member_evidence": {"SELECT", "INSERT"},  # evidence is a record: never changed or removed
    # Plan 05 review round 2 (H-5): column UPDATE only — delivery, redaction, key rotation (trigger); never DELETE.
    "outgoing_messages": {"SELECT", "INSERT"},
    "key_fingerprints": {"SELECT"},                # round 2 (security M-1): the OWNER registers key fingerprints
    "users": {"SELECT", "INSERT", "UPDATE"},
    "memberships": {"SELECT", "INSERT", "UPDATE"},
    "otp_challenges": {"SELECT", "INSERT", "UPDATE"},
    "user_sessions": {"SELECT", "INSERT", "UPDATE"},
    "member_invites": {"SELECT", "INSERT", "UPDATE"},
    "app_authorisations": {"SELECT", "INSERT", "UPDATE"},
    # Plan 03: retired / withdrawn / removed, never deleted.
    "catalogue_tests": {"SELECT", "INSERT", "UPDATE"},
    "catalogue_panel_items": {"SELECT", "INSERT"},  # a panel's meaning never changes (new code instead)
    "lab_test_offers": {"SELECT", "INSERT", "UPDATE"},
    "pincode_centroids": {"SELECT", "INSERT", "UPDATE"},  # reference data, reloaded by the CLI
    "doctor_lab_shortlist": {"SELECT", "INSERT", "UPDATE"},
    # Plan 04A: nothing deleted; history and price snapshots never rewritten.
    "patients": {"SELECT", "INSERT", "UPDATE"},
    "orders": {"SELECT", "INSERT", "UPDATE"},
    "order_items": {"SELECT", "INSERT"},
    "order_sends": {"SELECT", "INSERT", "UPDATE"},  # a send is ENDED (declined, moved, cancelled), never removed
    "order_send_prices": {"SELECT", "INSERT"},
    "order_events": {"SELECT", "INSERT"},  # append-only (trigger as well)
    "patient_links": {"SELECT", "INSERT", "UPDATE"},
    "patient_sessions": {"SELECT", "INSERT", "UPDATE"},
    "order_code_attempts": {"SELECT", "INSERT"},
    "member_webhook_secrets": {"SELECT", "INSERT", "UPDATE"},  # revoked, never deleted
    # the delivery log: kept (retention: NB-004). Plan 07 round 1 (security M-1): column UPDATE only, with a trigger.
    "webhook_deliveries": {"SELECT", "INSERT"},
    # Plan 04B: results. Values and ABHA agreements are never rewritten (trigger as well); nothing is deleted.
    # Round 1 (security M-4): UPDATE only on named COLUMNS (test_results_schema lists them), none table-wide.
    "report_files": {"SELECT", "INSERT"},          # column UPDATE: key rotation re-wraps the data key
    "order_reports": {"SELECT", "INSERT"},         # column UPDATE: superseded by a correction
    "order_report_tests": {"SELECT", "INSERT"},    # column UPDATE: no longer current
    "result_values": {"SELECT", "INSERT"},
    "critical_alerts": {"SELECT", "INSERT"},       # column UPDATE: acknowledged / escalated
    # Plan 05 (NB-017): column UPDATE only — the count, the summary stamp and key rotation's columns; never DELETE.
    "phone_text_holds": {"SELECT", "INSERT"},
    "phone_text_hold_orders": {"SELECT", "INSERT"},   # review round 3 (J-3): which orders a held text was about
    "abha_agreements": {"SELECT", "INSERT"},
    "file_links": {"SELECT", "INSERT"},            # column UPDATE: uses counted
    "order_tests_not_performed": {"SELECT", "INSERT"},  # ruling O-1; column UPDATE: cleared once (D-4, trigger)
    "order_report_repeats": {"SELECT", "INSERT"},       # round 2 (N-2): append-only
    "critical_alert_contacts": {"SELECT", "INSERT"},    # round 2 (D-1, N-12): append-only
    # Plan 07 (money): append-only documents and ledger; column UPDATE only on lab_billing_accounts(gstin) and
    # document_counters(next_no), each with its trigger (DONT-DO #53). Nothing deleted (tax records, Q-A8).
    "billing_price_lists": {"SELECT", "INSERT"},
    "lab_billing_accounts": {"SELECT", "INSERT"},
    "lab_plan_assignments": {"SELECT", "INSERT"},
    "usage_events": {"SELECT", "INSERT"},
    "statements": {"SELECT", "INSERT"},
    "statement_lines": {"SELECT", "INSERT"},
    "credit_notes": {"SELECT", "INSERT"},
    "statement_usage": {"SELECT", "INSERT"},
    "document_counters": {"SELECT", "INSERT"},
    "payments": {"SELECT", "INSERT"},
    "billing_reminders": {"SELECT", "INSERT"},
    # Plan 07 review round 1 (K-6): plan 06's own fact that a report chain reached ABHA — append-only.
    "abha_publications": {"SELECT", "INSERT"},
    # Plan 07 review round 2: TDS awaiting its certificate (append-only, spec M-5); the issue marks and the issue
    # policy are the OWNER's (L-5) — the service role holds no privilege at all on them (empty set).
    "tds_awaited": {"SELECT", "INSERT"},
    "billing_issue_marks": set(),
    "billing_issue_policy": set(),
    # Plan 07 review round 3 (N-5): the waiver marks are the OWNER's too.
    "billing_credit_marks": set(),
    # Plan 06 (migration 0057): the ABDM connector's tables — INSERT and SELECT; UPDATE only on chosen columns (each
    # guarded by its trigger), never DELETE.
    **{t: {"SELECT", "INSERT"} for t in (
        "abdm_requests", "abdm_callbacks", "abdm_host_pauses", "abdm_link_tokens", "abdm_patient_refs",
        "abdm_care_contexts", "abdm_care_context_events", "abdm_consent_artefacts", "abdm_consent_events",
        "abdm_hi_transfers", "abdm_hi_transfer_items", "abha_verifications", "abha_verification_attempts",
        "lab_abdm_profiles")},
    # Plan 06 review round 1 (0064): every dropped callback counted per minute — metadata only; the retention sweep
    # deletes rows older than a day (its trigger refuses younger ones); UPDATE only on count.
    "abdm_callback_drop_counts": {"SELECT", "INSERT", "DELETE"},
    # Plan 06 review round 2 (Q-14): the token replay store — expired rows only may be deleted (its trigger).
    "abdm_callback_tokens_seen": {"SELECT", "INSERT", "DELETE"},
    # Plan 06 review round 1 (0066): what a verified discovery offered — insert-only.
    "abdm_discovery_matches": {"SELECT", "INSERT"},
    # Plan 06 review round 3 (0075, S-1): a released ABHA binding (sender's correction or the operator's wrong-ABHA
    # route) — insert-only; the migration guard refuses a downgrade that would lose these rows.
    "abha_binding_releases": {"SELECT", "INSERT"},
}


async def test_app_role_privileges_match_the_allowlist(owner_conn):
    rows = (await owner_conn.execute(text(
        "SELECT table_name, privilege_type FROM information_schema.role_table_grants "
        "WHERE grantee = 'network_app' AND table_schema = 'public'"))).all()
    actual: dict[str, set[str]] = {}
    for table, privilege in rows:
        actual.setdefault(table, set()).add(privilege)
    tables = set((await owner_conn.execute(text(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
    ))).scalars().all())
    assert tables == set(APP_ROLE_ALLOWLIST), "new table: add it to APP_ROLE_ALLOWLIST deliberately"
    assert actual == {table: granted for table, granted in APP_ROLE_ALLOWLIST.items() if granted}


# ---------------------------------------------------------------- R1-06 / R1-09 / R1-13 / M-4 auth
async def test_last_used_at_is_recorded_on_first_use(client, member_key, owner_conn):
    await client.get("/api/v1/members/me", headers={"X-API-Key": member_key.raw})
    used = (await owner_conn.execute(text("SELECT last_used_at FROM api_keys WHERE id = :id"),
                                     {"id": member_key.id})).scalar_one()
    assert used is not None


async def test_request_does_not_wait_on_a_locked_key_row(client, member_key):
    import asyncio
    import time

    from tests.conftest import _owner_engine
    engine = _owner_engine()
    async with engine.connect() as conn:
        await conn.begin()
        await conn.execute(text("SELECT 1 FROM api_keys WHERE id = :id FOR UPDATE"), {"id": member_key.id})
        started = time.perf_counter()
        r = await asyncio.wait_for(client.get("/api/v1/members/me", headers={"X-API-Key": member_key.raw}), 5)
        elapsed = time.perf_counter() - started
        await conn.rollback()
    await engine.dispose()
    assert r.status_code == 200 and elapsed < 2


async def test_keys_of_rejected_members_are_refused(client, member_key, owner_conn):
    """Plan 02 / R-01: a SUSPENDED member's key still reads its own profile (tests/test_status_split.py)."""
    await owner_conn.execute(text("UPDATE members SET verification_status = 'REJECTED' WHERE id = :id"),
                             {"id": member_key.member_id})
    r = await client.get("/api/v1/members/me", headers={"X-API-Key": member_key.raw})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBER_REJECTED"


_STATES = {"SUSPENDED": "verification_status = 'APPROVED', suspended_at = now(), suspension_reason = 'COMPLAINT'",
           "REJECTED": "verification_status = 'REJECTED'"}


@pytest.mark.parametrize("status", ["SUSPENDED", "REJECTED"])
async def test_no_new_keys_for_suspended_or_rejected_members(client, operator_key, member_key, owner_conn, status):
    await owner_conn.execute(text(f"UPDATE members SET {_STATES[status]} WHERE id = :id"),
                             {"id": member_key.member_id})
    r = await client.post(f"/api/v1/admin/members/{member_key.member_id}/api-keys", json={"name": "x"},
                          headers=OP(operator_key))
    # Review round 2 (R2-I1): the operator route now sends a key-claim link, refused for these members.
    assert r.status_code == 409 and r.json()["detail"]["code"] == "CLAIM_NOT_POSSIBLE"


async def test_admin_actions_must_name_the_person(client, operator_key):
    r = await client.post("/api/v1/admin/members", json={"kind": "LAB", "legal_name": "No Actor Lab"},
                          headers={"X-API-Key": operator_key.raw})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "ACTOR_REQUIRED"


async def test_audit_rows_record_the_door(client, operator_key, owner_conn):
    r = await client.post("/api/v1/admin/members", json={"kind": "LAB", "legal_name": "Door Lab – TEST ONLY"},
                          headers=OP(operator_key))
    door = (await owner_conn.execute(text("SELECT actor_type FROM audit_events WHERE subject_id = :id"),
                                     {"id": r.json()["id"]})).scalar_one()
    assert door == "API_KEY"


def _cli(*args):
    import os
    import subprocess
    import sys
    from pathlib import Path
    return subprocess.run([sys.executable, "-m", "app.cli", *args], cwd=str(Path(__file__).resolve().parents[1]),
                          env=dict(os.environ), capture_output=True, text=True)


def test_cli_refuses_identifier_in_key_name():
    result = _cli("create-operator-key", "--name", "asha 98765 43210", "--actor", "ops:test")
    assert result.returncode != 0 and "onk_" not in result.stdout


async def test_cli_writes_its_audit_row(owner_conn):
    result = _cli("create-operator-key", "--name", "audit-check", "--actor", "ops:asha")
    assert result.returncode == 0, result.stderr
    row = (await owner_conn.execute(text(
        "SELECT actor_type, actor_user_id, detail->>'role' AS role FROM audit_events "
        "WHERE action = 'api_key.created' ORDER BY occurred_at DESC LIMIT 1"))).one()
    assert tuple(row) == ("CLI", "ops:asha", "OPERATOR")


def test_cli_reports_and_requeues_outbox():
    status = _cli("outbox-status")
    assert status.returncode == 0 and "FAILED" in status.stdout
    requeue = _cli("outbox-requeue", "--actor", "ops:test")
    assert requeue.returncode == 0 and "requeued" in requeue.stdout


# ---------------------------------------------------------------- R1-07 / R1-10 / R1-11 / M-5 configuration
_GOOD_FERNET = "ZmDfcTF7_60GrrY167zsiPd67pEvs0aGOv2oasOM1Pg="


def _settings(monkeypatch, **overrides):
    from app.config import Settings
    for name in ("PII_HMAC_KEY", "PII_ENCRYPTION_KEY", "AUDIT_REF_KEY", "MIGRATION_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    values = dict(DATABASE_URL="postgresql+asyncpg://u:p@h/x", PII_HMAC_KEY="a" * 64,
                  PII_ENCRYPTION_KEY=_GOOD_FERNET, AUDIT_REF_KEY="b" * 64, ENVIRONMENT="local")
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_the_service_starts_without_owner_credentials(monkeypatch):
    s = _settings(monkeypatch)
    assert not hasattr(s, "MIGRATION_DATABASE_URL")


def test_audit_ref_key_is_required_and_separate(monkeypatch):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        _settings(monkeypatch, AUDIT_REF_KEY=None)
    with pytest.raises(ValidationError):
        _settings(monkeypatch, AUDIT_REF_KEY="a" * 64)  # must differ from PII_HMAC_KEY


def test_subject_ref_survives_pii_key_rotation_and_has_unambiguous_encoding(monkeypatch):
    from app.config import get_settings
    from app.security import crypto
    before = crypto.subject_ref("m1", "p1")
    monkeypatch.setattr(get_settings(), "PII_HMAC_KEY", "z" * 64)
    assert crypto.subject_ref("m1", "p1") == before
    assert crypto.subject_ref("a:b", "c") != crypto.subject_ref("a", "b:c")


def test_subject_refs_includes_previous_audit_key(monkeypatch):
    from app.config import get_settings
    from app.security import crypto
    old = crypto.subject_ref("m1", "p1")
    settings = get_settings()
    monkeypatch.setattr(settings, "AUDIT_REF_KEYS_RETIRED", [settings.AUDIT_REF_KEY])
    monkeypatch.setattr(settings, "AUDIT_REF_KEY", "n" * 64)
    refs = crypto.subject_refs("m1", "p1")
    assert refs[0] == crypto.subject_ref("m1", "p1") and refs[1] == old


@pytest.mark.parametrize("test_url,real_url,ok", [
    ("postgresql+asyncpg://o:p@h:5450/order_network_test", "postgresql+asyncpg://o:p@h:5450/order_network", True),
    ("postgresql+asyncpg://o:p@h:5450/order_network", "postgresql+asyncpg://o:p@h:5450/order_network", False),
    ("postgresql+asyncpg://o:p@h:5450/production_test", "postgresql+asyncpg://o:p@h:5450/production_test", False),
    ("postgresql+asyncpg://o:p@h:5450/order_network", None, False),
])
def test_test_suite_refuses_a_non_test_database(test_url, real_url, ok):
    from tests.conftest import is_safe_test_database
    assert is_safe_test_database(test_url, real_url) is ok


async def test_interactive_docs_are_off_in_production_but_public_schema_is_published(monkeypatch):
    import httpx

    from app.config import get_settings
    from app.main import create_app
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "production")
    app = create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/docs")).status_code == 404
        schema = await c.get("/api/v1/openapi.json")
        assert schema.status_code == 200
        assert not any(p.startswith("/api/v1/admin") for p in schema.json()["paths"])
