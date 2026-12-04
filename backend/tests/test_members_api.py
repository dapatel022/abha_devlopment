import uuid

import pytest
from sqlalchemy import text

from app.members.models import Member, MemberKind, VerificationStatus

LAB_NAME = "Sahyadri Test Diagnostics – TEST ONLY"


def H(key, actor="ops:test"):
    return {"X-API-Key": key.raw if hasattr(key, "raw") else key, "X-Actor-Id": actor}


async def _create(client, op, kind="LAB", name=LAB_NAME):
    r = await client.post("/api/v1/admin/members", json={"kind": kind, "legal_name": name}, headers=H(op))
    assert r.status_code == 201, r.text
    return r.json()


async def test_operator_creates_member_and_it_is_stored(client, operator_key, db_session):
    body = await _create(client, operator_key)
    assert body["verification_status"] == "PENDING" and body["suspended"] is False and body["kind"] == "LAB" and body["legal_name"] == LAB_NAME
    row = await db_session.get(Member, uuid.UUID(body["id"]))
    assert row.kind == MemberKind.LAB and row.legal_name == LAB_NAME and row.verification_status == VerificationStatus.PENDING
    assert row.created_at.tzinfo is not None


async def test_legal_name_is_trimmed(client, operator_key):
    body = await _create(client, operator_key, name="  Pune Path Lab – TEST ONLY  ")
    assert body["legal_name"] == "Pune Path Lab – TEST ONLY"


async def test_member_creation_writes_one_audit_row(client, operator_key, owner_conn):
    r = await client.post("/api/v1/admin/members", json={"kind": "CLINIC", "legal_name": "Rao Clinic – TEST ONLY"},
                          headers=H(operator_key, actor="ops:asha"))
    member_id = r.json()["id"]
    rows = (await owner_conn.execute(text(
        "SELECT action, actor_key_id, actor_user_id, member_id::text AS member_id, detail "
        "FROM audit_events WHERE subject_id = :id"), {"id": member_id})).all()
    assert len(rows) == 1
    row = rows[0]
    assert row.action == "member.created" and row.member_id == member_id
    assert row.actor_key_id == operator_key.id and row.actor_user_id == "ops:asha"
    assert row.detail == {"kind": "CLINIC"}


async def test_issued_key_works_and_is_shown_once(client, operator_key, owner_conn):
    """Review round 2 (R2-I1): the operator authorises; the key is shown once, to whoever opens the claim link
    sent to the member's confirmed contact — never in the operator's response."""
    import re

    from tests.test_people import latest_message_body
    from tests.test_plan02_round2 import approved_app_with_contact
    member_id = await approved_app_with_contact(client, operator_key, "9000003301")
    r = await client.post(f"/api/v1/admin/members/{member_id}/api-keys", json={"name": "lab system"},
                          headers=H(operator_key))
    assert r.status_code == 201 and "onk_" not in r.text
    claim = re.search(r"/claim-key#(oni_[A-Za-z0-9_-]+)", await latest_message_body("+919000003301")).group(1)
    issued = (await client.post("/api/v1/public/api-key-claims/collect", json={"token": claim, "claim": True})).json()
    assert issued["key"].startswith("onk_") and issued["key_prefix"] == issued["key"][:12]
    me = await client.get("/api/v1/members/me", headers=H(issued["key"]))
    assert me.status_code == 200 and me.json()["id"] == member_id
    listing = await client.get("/api/v1/admin/members", headers=H(operator_key))
    assert issued["key"] not in listing.text
    audit = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'api_key.created' AND subject_id = :id"),
        {"id": issued["id"]})).scalar_one()
    assert audit == {"key_id": issued["id"], "key_prefix": issued["key_prefix"], "role": "MEMBER"}


async def test_member_sees_only_itself(client, make_member_key):
    a = await make_member_key("CLINIC", "Clinic A – TEST ONLY")
    b = await make_member_key("LAB", "Lab B – TEST ONLY")
    me = await client.get("/api/v1/members/me", headers=H(a))
    assert me.json()["id"] == str(a.member_id) and me.json()["id"] != str(b.member_id)
    for method, path in [
        ("GET", "/api/v1/admin/members"),
        ("POST", "/api/v1/admin/members"),
        ("POST", f"/api/v1/admin/members/{b.member_id}/api-keys"),
        ("POST", f"/api/v1/admin/api-keys/{b.id}/revoke"),
    ]:
        r = await client.request(method, path, headers=H(a), json={"kind": "LAB", "legal_name": "x" * 5, "name": "x"})
        assert r.status_code == 403, (method, path, r.status_code)


async def test_revoked_key_is_refused_immediately(client, operator_key, member_key, owner_conn):
    assert (await client.get("/api/v1/members/me", headers=H(member_key))).status_code == 200
    r = await client.post(f"/api/v1/admin/api-keys/{member_key.id}/revoke", headers=H(operator_key))
    assert r.status_code == 200 and r.json()["revoked_at"]
    assert (await client.get("/api/v1/members/me", headers=H(member_key))).status_code == 401
    row = (await owner_conn.execute(text("SELECT is_active, revoked_at FROM api_keys WHERE id = :id"),
                                    {"id": member_key.id})).one()
    assert row.is_active is False and row.revoked_at is not None


async def test_revoke_is_idempotent_and_audited_once(client, operator_key, member_key, owner_conn):
    first = await client.post(f"/api/v1/admin/api-keys/{member_key.id}/revoke", headers=H(operator_key))
    second = await client.post(f"/api/v1/admin/api-keys/{member_key.id}/revoke", headers=H(operator_key))
    assert second.status_code == 200 and second.json()["revoked_at"] == first.json()["revoked_at"]
    count = (await owner_conn.execute(text(
        "SELECT count(*) FROM audit_events WHERE action = 'api_key.revoked' AND subject_id = :id"),
        {"id": str(member_key.id)})).scalar_one()
    assert count == 1


async def test_unknown_member_for_key_issue_is_404(client, operator_key):
    r = await client.post(f"/api/v1/admin/members/{uuid.uuid4()}/api-keys", json={"name": "x"},
                          headers=H(operator_key))
    assert r.status_code == 404 and r.json()["detail"]["code"] == "MEMBER_NOT_FOUND"


async def test_unknown_key_revoke_is_404(client, operator_key):
    r = await client.post(f"/api/v1/admin/api-keys/{uuid.uuid4()}/revoke", headers=H(operator_key))
    assert r.status_code == 404 and r.json()["detail"]["code"] == "API_KEY_NOT_FOUND"


async def test_malformed_id_is_422_not_500(client, operator_key):
    r = await client.post("/api/v1/admin/members/not-a-uuid/api-keys", json={"name": "x"}, headers=H(operator_key))
    assert r.status_code == 422


async def test_list_filters_and_paginates(client, operator_key):
    for i in range(53):
        await _create(client, operator_key, kind="LAB", name=f"Lab {i:02d} – TEST ONLY")
    for i in range(2):
        await _create(client, operator_key, kind="CLINIC", name=f"Clinic {i} – TEST ONLY")
    first = (await client.get("/api/v1/admin/members?kind=LAB", headers=H(operator_key))).json()
    assert len(first["items"]) == 50 and first["next_after"]
    second = (await client.get(f"/api/v1/admin/members?kind=LAB&after={first['next_after']}",
                               headers=H(operator_key))).json()
    assert len(second["items"]) == 3 and second["next_after"] is None
    ids = [m["id"] for m in first["items"] + second["items"]]
    assert len(set(ids)) == 53
    clinics = (await client.get("/api/v1/admin/members?kind=CLINIC&verification_status=PENDING", headers=H(operator_key))).json()
    assert len(clinics["items"]) == 2


async def test_bad_pagination_cursor_is_422(client, operator_key):
    r = await client.get("/api/v1/admin/members?after=garbage", headers=H(operator_key))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize("name", ["call 98765 43210", "card 91-2345-6789-0123"])
async def test_key_name_with_identifier_is_refused(client, operator_key, member_key, name, owner_conn):
    r = await client.post(f"/api/v1/admin/members/{member_key.member_id}/api-keys", json={"name": name},
                          headers=H(operator_key))
    assert r.status_code == 400 and r.json()["detail"]["code"] == "IDENTIFIER_NOT_ALLOWED"
    count = (await owner_conn.execute(text("SELECT count(*) FROM api_keys WHERE name = :n"), {"n": name})).scalar_one()
    assert count == 0


async def test_unknown_fields_are_rejected(client, operator_key):
    r = await client.post("/api/v1/admin/members", json={"kind": "LAB", "legal_name": LAB_NAME, "status": "APPROVED"},
                          headers=H(operator_key))
    assert r.status_code == 422
