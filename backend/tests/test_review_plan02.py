"""Regression tests for the automated security review of plan 02 (findings 3 and 4, 2026-11-24).

Findings 1 and 2 are pinned in tests/test_profiles.py (identity reset on webhook change; evidence source).
"""

import uuid

import pytest
from sqlalchemy import text

from tests.test_people import B, make_user, sign_in

DOCTOR = {"full_name": "Dr. Test Rao", "council": "SMC-MH", "registration_number": "2004/01/0123"}
EVIDENCE = {"kind": "OTHER", "document_name": "x.pdf", "content_type": "application/pdf", "size_bytes": 10}
WRITES = [("PATCH", "/api/v1/members/me", {"legal_name": "Renamed – TEST ONLY"}),
          ("POST", "/api/v1/members/me/doctors", DOCTOR),
          ("POST", "/api/v1/members/me/evidence", EVIDENCE)]


# ---------------------------------------------------------------- finding 3: staff cannot write member data
@pytest.mark.parametrize("kind,role", [("LAB", "LAB_STAFF"), ("CLINIC", "CLINIC_STAFF"), ("CLINIC", "DOCTOR")])
@pytest.mark.parametrize("method,path,body", WRITES)
async def test_non_admin_session_cannot_write_member_data(client, make_member_key, kind, role, method, path, body):
    member = await make_member_key(kind, "Member – TEST ONLY")
    await make_user(member.member_id, role=role)
    token = (await sign_in(client))["session_token"]
    assert (await client.get("/api/v1/members/me", headers=B(token))).status_code == 200  # reading is fine
    r = await client.request(method, path, json=body, headers=B(token))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "ROLE_NOT_ALLOWED", (role, path, r.text)


@pytest.mark.parametrize("method,path,body", WRITES)
async def test_admin_session_and_api_key_can_write(client, make_member_key, method, path, body):
    session_clinic = await make_member_key("CLINIC", "Clinic S – TEST ONLY")
    key_clinic = await make_member_key("CLINIC", "Clinic K – TEST ONLY")
    await make_user(session_clinic.member_id, role="CLINIC_ADMIN")
    token = (await sign_in(client))["session_token"]
    for headers in (B(token), {"X-API-Key": key_clinic.raw}):
        r = await client.request(method, path, json=body, headers=headers)
        assert r.status_code in (200, 201), (path, r.text)


async def test_every_write_route_under_members_me_denies_staff_by_default(client, make_member_key):
    """Deny by default: a new write route that forgets to name its roles still refuses staff."""
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    await make_user(lab.member_id, role="LAB_STAFF")
    token = (await sign_in(client))["session_token"]
    app = client._transport.app
    routes = []
    for entry in app.routes:  # FastAPI 0.165 nests included routers
        routes.extend(getattr(getattr(entry, "original_router", None), "routes", None) or [entry])
    checked = 0
    for route in routes:
        path = getattr(route, "path", "")
        if not path.startswith("/api/v1/members/me"):
            continue
        for method in sorted(set(getattr(route, "methods", ())) - {"GET", "HEAD", "OPTIONS"}):
            from app.auth.deps import write_roles_of
            if write_roles_of(route.endpoint) & {"LAB_STAFF"}:
                continue  # explicitly opened to staff
            url = path.replace("{membership_id}", str(uuid.uuid4())).replace("{authorisation_id}", str(uuid.uuid4()))
            r = await client.request(method, url, json={}, headers=B(token))
            assert r.status_code == 403 and r.json()["detail"]["code"] == "ROLE_NOT_ALLOWED", (method, path)
            checked += 1
    assert checked >= 3


# ---------------------------------------------------------------- finding 4: OTP request reveals nothing
async def _request_state(owner_conn):
    challenges = (await owner_conn.execute(text(
        "SELECT user_id, code_hash FROM otp_challenges"))).all()
    events = (await owner_conn.execute(text("SELECT event_type, payload FROM outbox_events"))).all()
    messages = (await owner_conn.execute(text("SELECT count(*) FROM outgoing_messages"))).scalar_one()
    return challenges, events, messages


async def test_otp_request_does_identical_work_for_known_and_unknown_numbers(client, member_key, owner_conn):
    await make_user(member_key.member_id)
    states, bodies = [], []
    for phone in ("9000000101", "9000000999"):  # the first has an account, the second does not
        await owner_conn.execute(text("TRUNCATE otp_challenges, outbox_events"))
        r = await client.post("/api/v1/auth/otp/request", json={"phone": phone})
        assert r.status_code == 202
        bodies.append(r.json())
        challenges, events, messages = await _request_state(owner_conn)
        assert [tuple(c) for c in challenges] == [(None, None)]           # nothing decided in the request
        assert [e.event_type for e in events] == ["otp.requested"]
        assert events[0].payload == {"challenge_id": r.json()["challenge_id"]}
        assert messages == 0
        states.append(len(challenges))
    assert set(bodies[0]) == set(bodies[1]) and bodies[0]["expires_in_seconds"] == bodies[1]["expires_in_seconds"]


async def test_worker_sends_a_code_only_to_known_numbers(client, member_key, owner_conn):
    import app.outbox.handlers  # noqa: F401
    from app.outbox.worker import run_once
    user_id, _ = await make_user(member_key.member_id)
    known = (await client.post("/api/v1/auth/otp/request", json={"phone": "9000000101"})).json()["challenge_id"]
    unknown = (await client.post("/api/v1/auth/otp/request", json={"phone": "9000000999"})).json()["challenge_id"]
    await run_once()
    rows = {str(r.id): r for r in (await owner_conn.execute(text(
        "SELECT id, user_id, code_hash FROM otp_challenges"))).all()}
    assert rows[known].user_id == user_id and len(rows[known].code_hash) == 64
    assert rows[unknown].user_id is None and rows[unknown].code_hash is None
    assert (await owner_conn.execute(text("SELECT count(*) FROM outgoing_messages"))).scalar_one() == 1
    statuses = set((await owner_conn.execute(text("SELECT status FROM outbox_events"))).scalars())
    assert statuses == {"DONE"}
    await run_once()  # a repeated delivery of the same event changes nothing
    assert (await owner_conn.execute(text("SELECT count(*) FROM outgoing_messages"))).scalar_one() == 1


async def test_worker_does_not_issue_a_code_for_an_expired_challenge(client, member_key, owner_conn):
    import app.outbox.handlers  # noqa: F401
    from app.outbox.worker import run_once
    await make_user(member_key.member_id)
    await client.post("/api/v1/auth/otp/request", json={"phone": "9000000101"})
    await owner_conn.execute(text("UPDATE otp_challenges SET expires_at = now() - interval '1 second'"))
    await run_once()
    assert (await owner_conn.execute(text("SELECT count(*) FROM outgoing_messages"))).scalar_one() == 0
