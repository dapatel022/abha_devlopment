"""Member status split (verification separate from suspension) and rulings R-01 / R-02."""

from fastapi import APIRouter
from sqlalchemy import text

from app.auth.deps import MemberCaller, MemberOnboardingCaller, NewBusinessCaller

_probe = APIRouter()


@_probe.get("/_probe/onboarding")
async def _onboarding(caller: MemberOnboardingCaller):
    return {"ok": True}


@_probe.get("/_probe/existing-work")
async def _existing(caller: MemberCaller):
    return {"ok": True}


@_probe.get("/_probe/new-business")
async def _new(caller: NewBusinessCaller):
    return {"ok": True, "suspended": caller.suspended}


def _H(key):
    return {"X-API-Key": key.raw}


async def _set(owner_conn, member_id, *, verification=None, suspended=None):
    if verification is not None:
        await owner_conn.execute(text("UPDATE members SET verification_status = :v WHERE id = :id"),
                                 {"v": verification, "id": member_id})
    if suspended is True:
        await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' "
                                      "WHERE id = :id"), {"id": member_id})
    if suspended is False:
        await owner_conn.execute(text("UPDATE members SET suspended_at = NULL, suspension_reason = NULL "
                                      "WHERE id = :id"), {"id": member_id})


async def test_status_column_is_gone_and_split_columns_exist(owner_conn):
    cols = set((await owner_conn.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'members'"))).scalars())
    assert "status" not in cols
    assert {"verification_status", "verified_at", "verified_by", "verification_note", "suspended_at",
            "suspension_reason", "channel_confirmed_at"} <= cols
    types = set((await owner_conn.execute(text("SELECT typname FROM pg_type WHERE typname = 'member_status'")))
                .scalars())
    assert types == set()


async def test_suspended_member_can_continue_existing_work(client, member_key, owner_conn):
    """R-01: suspension stops NEW business only."""
    client._transport.app.include_router(_probe)
    await _set(owner_conn, member_key.member_id, verification="APPROVED", suspended=True)
    assert (await client.get("/api/v1/members/me", headers=_H(member_key))).status_code == 200
    assert (await client.get("/_probe/onboarding", headers=_H(member_key))).status_code == 200
    assert (await client.get("/_probe/existing-work", headers=_H(member_key))).status_code == 200
    r = await client.get("/_probe/new-business", headers=_H(member_key))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBER_SUSPENDED"


async def test_approved_unsuspended_member_may_start_new_business(client, member_key, owner_conn):
    client._transport.app.include_router(_probe)
    await _set(owner_conn, member_key.member_id, verification="APPROVED")
    r = await client.get("/_probe/new-business", headers=_H(member_key))
    assert r.status_code == 200 and r.json() == {"ok": True, "suspended": False}


async def test_pending_member_only_reaches_onboarding_routes(client, member_key):
    """R-02: a PENDING member sees and completes only its own profile."""
    client._transport.app.include_router(_probe)
    assert (await client.get("/_probe/onboarding", headers=_H(member_key))).status_code == 200
    for path in ("/_probe/existing-work", "/_probe/new-business"):
        r = await client.get(path, headers=_H(member_key))
        assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBER_NOT_APPROVED", path


async def test_rejected_member_is_refused_everywhere(client, member_key, owner_conn):
    client._transport.app.include_router(_probe)
    await _set(owner_conn, member_key.member_id, verification="REJECTED")
    for path in ("/api/v1/members/me", "/_probe/onboarding", "/_probe/existing-work"):
        r = await client.get(path, headers=_H(member_key))
        assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBER_REJECTED", path


async def test_unsuspending_keeps_approval(client, member_key, owner_conn):
    client._transport.app.include_router(_probe)
    await _set(owner_conn, member_key.member_id, verification="APPROVED", suspended=True)
    await _set(owner_conn, member_key.member_id, suspended=False)
    assert (await client.get("/_probe/new-business", headers=_H(member_key))).status_code == 200
    me = (await client.get("/api/v1/members/me", headers=_H(member_key))).json()
    assert me["verification_status"] == "APPROVED" and me["suspended"] is False


async def test_suspension_needs_a_reason(owner_conn, member_key):
    import pytest
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError):
        await owner_conn.execute(text("UPDATE members SET suspended_at = now() WHERE id = :id"),
                                 {"id": member_key.member_id})


async def test_admin_list_filters_by_split_status(client, operator_key, make_member_key, owner_conn):
    a = await make_member_key("LAB", "Approved Lab – TEST ONLY")
    b = await make_member_key("LAB", "Suspended Lab – TEST ONLY")
    c = await make_member_key("LAB", "Pending Confirmed Lab – TEST ONLY")
    await _set(owner_conn, a.member_id, verification="APPROVED")
    await _set(owner_conn, b.member_id, verification="APPROVED", suspended=True)
    await owner_conn.execute(text("UPDATE members SET channel_confirmed_at = now() WHERE id = :id"),
                             {"id": c.member_id})
    op = {"X-API-Key": operator_key.raw, "X-Actor-Id": "ops:test"}

    async def ids(query):
        r = await client.get(f"/api/v1/admin/members?{query}", headers=op)
        assert r.status_code == 200, r.text
        return {m["id"] for m in r.json()["items"]}

    assert await ids("verification_status=APPROVED") == {str(a.member_id), str(b.member_id)}
    assert await ids("suspended=true") == {str(b.member_id)}
    assert await ids("verification_status=APPROVED&suspended=false") == {str(a.member_id)}
    assert await ids("awaiting_verification=true") == {str(c.member_id)}
    item = next(m for m in (await client.get("/api/v1/admin/members?suspended=true", headers=op)).json()["items"])
    assert set(item) == {"id", "kind", "legal_name", "verification_status", "suspended", "channel_confirmed",
                         "created_at"}
