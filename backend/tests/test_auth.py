import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.auth.deps import Caller, require_caller, require_member, require_operator
from app.auth.models import ApiKey, KeyRole, generate_api_key
from app.members.models import Member, MemberKind

_probe = APIRouter()


def _as_json(c: Caller) -> dict:
    return {"key_id": str(c.key_id), "role": c.role.value,
            "member_id": str(c.member_id) if c.member_id else None, "actor": c.actor_user_id}


@_probe.post("/_probe/caller")
async def _caller(c: Caller = Depends(require_caller)):
    return _as_json(c)


@_probe.get("/_probe/operator")
async def _operator(c: Caller = Depends(require_operator)):
    return _as_json(c)


@_probe.get("/_probe/member")
async def _member(c: Caller = Depends(require_member)):
    return _as_json(c)


@pytest.fixture
async def probe_client(client):
    client._transport.app.include_router(_probe)
    return client


async def test_missing_key_is_401(probe_client):
    r = await probe_client.post("/_probe/caller")
    assert r.status_code == 401 and r.json()["detail"]["code"] == "INVALID_API_KEY"


async def test_unknown_key_is_401(probe_client):
    r = await probe_client.post("/_probe/caller", headers={"X-API-Key": "onk_not-a-real-key"})
    assert r.status_code == 401 and r.json()["detail"]["code"] == "INVALID_API_KEY"


async def test_operator_key_passes_require_operator(probe_client, operator_key):
    r = await probe_client.get("/_probe/operator", headers={"X-API-Key": operator_key.raw, "X-Actor-Id": "ops:t"})
    assert r.status_code == 200 and r.json()["role"] == "OPERATOR" and r.json()["member_id"] is None


async def test_member_key_is_forbidden_on_operator_route(probe_client, member_key):
    r = await probe_client.get("/_probe/operator", headers={"X-API-Key": member_key.raw})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "FORBIDDEN"


async def test_operator_key_is_forbidden_on_member_route(probe_client, operator_key):
    r = await probe_client.get("/_probe/member", headers={"X-API-Key": operator_key.raw})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "FORBIDDEN"


async def test_caller_scope_comes_from_key_not_request(probe_client, member_key):
    other = str(uuid.uuid4())
    r = await probe_client.post(f"/_probe/caller?member_id={other}", json={"member_id": other},
                                headers={"X-API-Key": member_key.raw, "X-Member-Id": other})
    assert r.status_code == 200 and r.json()["member_id"] == str(member_key.member_id)


async def test_actor_header_is_recorded(probe_client, member_key):
    r = await probe_client.post("/_probe/caller", headers={"X-API-Key": member_key.raw, "X-Actor-Id": "dr-rao"})
    assert r.json()["actor"] == "dr-rao"


@pytest.mark.parametrize("actor", ["91-2345-6789-0123", "9876543210"])
async def test_identifier_in_actor_header_is_400(probe_client, member_key, actor):
    r = await probe_client.post("/_probe/caller", headers={"X-API-Key": member_key.raw, "X-Actor-Id": actor})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "ACTOR_INVALID"
    assert actor not in r.text


async def test_overlong_actor_header_is_400(probe_client, member_key):
    r = await probe_client.post("/_probe/caller", headers={"X-API-Key": member_key.raw, "X-Actor-Id": "a" * 200})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "ACTOR_INVALID"


async def test_inactive_key_is_401(probe_client, member_key, owner_conn):
    await owner_conn.execute(text("UPDATE api_keys SET is_active = false WHERE id = :id"), {"id": member_key.id})
    r = await probe_client.post("/_probe/caller", headers={"X-API-Key": member_key.raw})
    assert r.status_code == 401


async def test_raw_key_is_never_stored(member_key, owner_conn):
    rows = (await owner_conn.execute(text("SELECT row_to_json(k)::text FROM api_keys k"))).scalars().all()
    assert rows and all(member_key.raw not in r for r in rows)


def test_generate_api_key_shape():
    raw, prefix, digest = generate_api_key()
    assert raw.startswith("onk_") and len(raw) >= 40
    assert prefix == raw[:12] and len(digest) == 64 and raw not in digest


async def test_check_constraint_operator_has_no_member(db_session):
    member = Member(kind=MemberKind.LAB, legal_name="Check Lab – TEST ONLY")
    db_session.add(member)
    await db_session.flush()
    _, prefix, digest = generate_api_key()
    db_session.add(ApiKey(role=KeyRole.OPERATOR, member_id=member.id, name="bad",
                          key_prefix=prefix, key_hash=digest))
    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_cli_creates_working_operator_key(probe_client):
    backend = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, "-m", "app.cli", "create-operator-key", "--name", "cli-test", "--actor", "ops:test"],
                            cwd=str(backend), env=dict(os.environ), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    raw = next(line for line in result.stdout.splitlines() if line.startswith("onk_"))
    r = await probe_client.get("/_probe/operator", headers={"X-API-Key": raw, "X-Actor-Id": "ops:t"})
    assert r.status_code == 200
