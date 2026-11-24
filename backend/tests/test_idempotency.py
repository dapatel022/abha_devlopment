"""Idempotency-Key on create endpoints (plan-01 carry-forward: operator retries created duplicates)."""

import asyncio

from sqlalchemy import text

URL = "/api/v1/admin/members"
BODY = {"kind": "LAB", "legal_name": "Retry Lab – TEST ONLY"}


def H(key, idem=None, actor="ops:test"):
    headers = {"X-API-Key": key.raw, "X-Actor-Id": actor}
    if idem:
        headers["Idempotency-Key"] = idem
    return headers


async def _count(owner_conn, sql, **params):
    return (await owner_conn.execute(text(sql), params)).scalar_one()


async def test_same_key_same_body_replays_and_creates_once(client, operator_key, owner_conn):
    first = await client.post(URL, json=BODY, headers=H(operator_key, "retry-0001"))
    second = await client.post(URL, json=BODY, headers=H(operator_key, "retry-0001"))
    assert first.status_code == 201 and second.status_code == 201
    assert first.json() == second.json()
    assert await _count(owner_conn, "SELECT count(*) FROM members") == 1
    assert await _count(owner_conn, "SELECT count(*) FROM audit_events WHERE action = 'member.created'") == 1


async def test_same_key_different_body_is_422(client, operator_key):
    await client.post(URL, json=BODY, headers=H(operator_key, "retry-0002"))
    r = await client.post(URL, json={**BODY, "legal_name": "Other Lab – TEST ONLY"},
                          headers=H(operator_key, "retry-0002"))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"


async def test_keys_are_scoped_per_caller(client, operator_key, owner_conn):
    from tests.conftest import _issue
    other = await _issue("OPERATOR")
    await client.post(URL, json=BODY, headers=H(operator_key, "retry-0003"))
    await client.post(URL, json=BODY, headers=H(other, "retry-0003"))
    assert await _count(owner_conn, "SELECT count(*) FROM members") == 2


async def test_concurrent_duplicates_create_once(client, operator_key, owner_conn):
    results = await asyncio.gather(*[client.post(URL, json=BODY, headers=H(operator_key, "retry-0004"))
                                     for _ in range(3)])
    assert {r.status_code for r in results} == {201}
    assert len({r.json()["id"] for r in results}) == 1
    assert await _count(owner_conn, "SELECT count(*) FROM members") == 1


async def test_failed_request_does_not_burn_the_key(client, operator_key, owner_conn):
    bad = await client.post(URL, json={"kind": "LAB", "legal_name": "call 98765 43210"},
                            headers=H(operator_key, "retry-0005"))
    assert bad.status_code == 400
    good = await client.post(URL, json=BODY, headers=H(operator_key, "retry-0005"))
    assert good.status_code == 201


async def test_key_issue_replay_never_returns_the_secret(client, operator_key, member_key, owner_conn):
    url = f"/api/v1/admin/members/{member_key.member_id}/api-keys"
    first = await client.post(url, json={"name": "lab system"}, headers=H(operator_key, "issue-0001"))
    assert first.status_code == 201
    raw = first.json()["key"]
    replay = await client.post(url, json={"name": "lab system"}, headers=H(operator_key, "issue-0001"))
    assert replay.status_code == 409 and replay.json()["detail"]["code"] == "IDEMPOTENT_REPLAY_HAS_SECRET"
    assert raw not in replay.text
    stored = await _count(owner_conn, "SELECT count(*) FROM idempotency_keys k "
                                      "WHERE strpos(row_to_json(k)::text, :raw) > 0", raw=raw)
    assert stored == 0
    keys = await _count(owner_conn, "SELECT count(*) FROM api_keys WHERE member_id = :m", m=member_key.member_id)
    assert keys == 2  # the fixture's key + exactly one issued here


async def test_no_header_means_no_idempotency(client, operator_key, owner_conn):
    await client.post(URL, json=BODY, headers=H(operator_key))
    await client.post(URL, json=BODY, headers=H(operator_key))
    assert await _count(owner_conn, "SELECT count(*) FROM members") == 2
    assert await _count(owner_conn, "SELECT count(*) FROM idempotency_keys") == 0


async def test_malformed_key_is_422(client, operator_key):
    for bad in ("short", "has space in it", "x" * 101):
        r = await client.post(URL, json=BODY, headers=H(operator_key, bad))
        assert r.status_code == 422 and r.json()["detail"]["code"] == "IDEMPOTENCY_KEY_INVALID", bad
