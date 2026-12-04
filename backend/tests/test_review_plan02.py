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
        await owner_conn.execute(text("TRUNCATE otp_challenges, outbox_events CASCADE"))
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


# ---------------------------------------------------------------- finding 5: no caller text in our messages
async def test_public_sign_up_message_contains_no_caller_text(client, owner_conn):
    from tests.test_people import latest_message_body
    bait = "Claim your prize reply YES now"
    r = await client.post("/api/v1/public/sign-up", json={"kind": "LAB", "legal_name": bait, "channel": "SMS",
                                                           "destination": "9000003001"})
    assert r.status_code == 202
    body = await latest_message_body("+919000003001")
    assert "/join#oni_" in body
    for word in ("Claim", "prize", "YES"):
        assert word not in body


@pytest.mark.parametrize("name", ["Visit evil.example.com now", "https://evil.example", "Lab www.example.in",
                                  "Pay at lab-pay.in", "mail ops@evil.example"])
@pytest.mark.parametrize("path", ["/api/v1/public/sign-up", "/api/v1/admin/invites"])
async def test_links_are_refused_in_legal_names(client, operator_key, owner_conn, name, path):
    r = await client.post(path, json={"kind": "LAB", "legal_name": name, "channel": "SMS",
                                      "destination": "9000003002"},
                          headers={"X-API-Key": operator_key.raw, "X-Actor-Id": "ops:test"})
    assert r.status_code in (400, 422), r.text
    assert (await owner_conn.execute(text("SELECT count(*) FROM outgoing_messages"))).scalar_one() == 0
    assert (await owner_conn.execute(text("SELECT count(*) FROM outbox_events"))).scalar_one() == 0


@pytest.mark.parametrize("name", ["Dr. Lal Test Labs Ltd. – TEST ONLY", "St.Mary Diagnostics – TEST ONLY",
                                  "A.B.C. Pathology – TEST ONLY"])
async def test_ordinary_names_with_dots_are_allowed(client, operator_key, name):
    r = await client.post("/api/v1/admin/invites", json={"kind": "LAB", "legal_name": name, "channel": "SMS",
                                                         "destination": "9000003003"},
                          headers={"X-API-Key": operator_key.raw, "X-Actor-Id": "ops:test"})
    assert r.status_code == 201, r.text


async def test_invite_to_an_unverified_member_names_no_one(client, operator_key):
    """Follow-up ruling: a member's name appears in a message only once an operator has APPROVED it."""
    from tests.test_people import latest_message_body
    r = await client.post("/api/v1/admin/invites", json={"kind": "LAB", "legal_name": "Pending Name Lab – TEST ONLY",
                                                         "channel": "SMS", "destination": "9000003004"},
                          headers={"X-API-Key": operator_key.raw, "X-Actor-Id": "ops:test"})
    assert r.status_code == 201
    body = await latest_message_body("+919000003004")
    assert "Pending Name" not in body and "/join#oni_" in body


# ---------------------------------------------------------------- follow-up to finding 5: names only when approved
async def _staff_invite_body(client, owner_conn, make_member_key, legal_name, approve=True):
    """Issue a staff invite and return the message text. The name is set behind the validator's back,
    as an older row or a future code path might hold it."""
    from tests.test_people import latest_message_body
    lab = await make_member_key("LAB", "Placeholder Lab – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET legal_name = :n, verification_status = :v WHERE id = :id"),
                             {"n": legal_name, "v": "APPROVED" if approve else "PENDING", "id": lab.member_id})
    if approve:
        r = await client.post("/api/v1/members/me/staff-invites", json=STAFF, headers={"X-API-Key": lab.raw})
        assert r.status_code == 201, r.text
    else:  # an unverified member cannot invite staff through the API; call the service as a later path might
        from app.audit.service import Actor
        from app.db import SessionLocal
        from app.joining.models import InvitePurpose
        from app.joining.service import issue_invite
        from app.members.models import Channel, Member
        async with SessionLocal() as s:
            member = await s.get(Member, lab.member_id)
            await issue_invite(s, Actor("CLI", "ops:test"), purpose=InvitePurpose.STAFF_JOIN, member=member,
                               channel=Channel.SMS, destination="+919000005003", role="LAB_STAFF")
            await s.commit()
    return await latest_message_body("+919000005003")


async def test_unverified_members_name_is_never_sent(client, owner_conn, make_member_key):
    body = await _staff_invite_body(client, owner_conn, make_member_key, "Claim Prize Reply YES", approve=False)
    assert "Claim" not in body and body.startswith("A member of the health order network")


async def test_approved_members_name_is_sent(client, owner_conn, make_member_key):
    body = await _staff_invite_body(client, owner_conn, make_member_key, "Sahyadri Diagnostics (Pune) & Co.")
    assert body.startswith("Sahyadri Diagnostics (Pune) & Co. has added you")


@pytest.mark.parametrize("name", [
    "Visit evil.example",                 # label.label
    "Visit evil．example",                 # full-width dot (NFKC → ".")
    "Visit evil。example",                 # ideographic full stop: not an allowed character
    "Call 9876543 now",                   # 7+ digits
    "Lab_with_underscores",               # not an allowed character
    "x" * 61,                             # too long
    "Pay at evil . example",              # allowed: spaced dots are not a domain...
])
async def test_unsafe_approved_names_fall_back_to_the_fixed_template(client, owner_conn, make_member_key, name):
    body = await _staff_invite_body(client, owner_conn, make_member_key, name)
    if name == "Pay at evil . example":
        assert body.startswith(name)  # ...and it is only ever an operator-approved legal name
    else:
        assert body.startswith("A member of the health order network"), body
        assert name not in body


async def test_indic_names_are_allowed(client, owner_conn, make_member_key):
    body = await _staff_invite_body(client, owner_conn, make_member_key, "सह्याद्री डायग्नोस्टिक्स")
    assert body.startswith("सह्याद्री डायग्नोस्टिक्स has added you")


async def test_invitee_name_typed_by_an_admin_is_not_in_the_message(client, owner_conn, make_member_key):
    body = await _staff_invite_body(client, owner_conn, make_member_key, "Sahyadri Diagnostics")
    assert "Sam Staff" not in body


# ---------------------------------------------------------------- finding 6: the global sign-up cap holds
async def test_global_sign_up_cap_holds_under_concurrency(client, owner_conn, monkeypatch):
    import asyncio

    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "SIGNUP_MAX_PER_HOUR", 3)
    results = await asyncio.gather(*[client.post("/api/v1/public/sign-up", json={
        "kind": "LAB", "legal_name": f"Race Lab {i} – TEST ONLY", "channel": "SMS",
        "destination": f"90000040{i:02d}"}) for i in range(8)])
    assert sorted(r.status_code for r in results) == [202] * 3 + [429] * 5
    assert (await owner_conn.execute(text("SELECT count(*) FROM members"))).scalar_one() == 3


# ---------------------------------------------------------------- finding 7: staff invites die with their inviter
STAFF = {"role": "LAB_STAFF", "full_name": "Sam Staff", "phone": "9000005003"}


async def _lab_with_admins(make_member_key, owner_conn):
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED' WHERE id = :id"),
                             {"id": lab.member_id})
    _, first = await make_user(lab.member_id, role="LAB_ADMIN", phone="+919000005001", full_name="First Admin")
    _, second = await make_user(lab.member_id, role="LAB_ADMIN", phone="+919000005002", full_name="Second Admin")
    return lab, first, second


async def _staff_token():
    from tests.test_joining import latest_token
    return await latest_token("+919000005003")


async def test_staff_invite_refused_when_inviter_no_longer_admin(client, make_member_key, owner_conn):
    _lab, first, _ = await _lab_with_admins(make_member_key, owner_conn)
    admin = (await sign_in(client, "9000005001", "+919000005001"))["session_token"]
    assert (await client.post("/api/v1/members/me/staff-invites", json=STAFF, headers=B(admin))).status_code == 201
    token = await _staff_token()
    # removed behind the API's back: the redemption itself must re-check the inviter
    await owner_conn.execute(text("UPDATE memberships SET revoked_at = now() WHERE id = :id"), {"id": first})
    r = await client.post("/api/v1/public/invites/complete", json={"token": token, "data": {"accept": True}})
    assert r.status_code == 404
    assert (await owner_conn.execute(text("SELECT count(*) FROM memberships WHERE role = 'LAB_STAFF'")))\
        .scalar_one() == 0


async def test_revoking_a_membership_withdraws_its_staff_invites(client, make_member_key, owner_conn):
    _lab, first, _ = await _lab_with_admins(make_member_key, owner_conn)
    admin1 = (await sign_in(client, "9000005001", "+919000005001"))["session_token"]
    await client.post("/api/v1/members/me/staff-invites", json=STAFF, headers=B(admin1))
    token = await _staff_token()
    admin2 = (await sign_in(client, "9000005002", "+919000005002"))["session_token"]
    assert (await client.post(f"/api/v1/members/me/memberships/{first}/revoke", headers=B(admin2))).status_code == 200
    assert (await client.post("/api/v1/public/invites/peek", json={"token": token})).status_code == 404
    revoked = (await owner_conn.execute(text("SELECT revoked_at FROM member_invites WHERE purpose = 'STAFF_JOIN'")))\
        .scalar_one()
    assert revoked is not None


async def test_staff_invite_refused_when_inviting_key_revoked(client, operator_key, make_member_key, owner_conn):
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED' WHERE id = :id"),
                             {"id": lab.member_id})
    assert (await client.post("/api/v1/members/me/staff-invites", json=STAFF,
                              headers={"X-API-Key": lab.raw})).status_code == 201
    token = await _staff_token()
    await client.post(f"/api/v1/admin/api-keys/{lab.id}/revoke",
                      headers={"X-API-Key": operator_key.raw, "X-Actor-Id": "ops:test"})
    assert (await client.post("/api/v1/public/invites/complete", json={"token": token, "data": {"accept": True}})).status_code == 404


async def test_admin_lists_and_revokes_pending_staff_invites(client, make_member_key, owner_conn):
    _lab, _, _ = await _lab_with_admins(make_member_key, owner_conn)
    other = await make_member_key("LAB", "Other Lab – TEST ONLY")
    admin = (await sign_in(client, "9000005001", "+919000005001"))["session_token"]
    invite = (await client.post("/api/v1/members/me/staff-invites", json=STAFF, headers=B(admin))).json()
    token = await _staff_token()
    pending = (await client.get("/api/v1/members/me/staff-invites", headers=B(admin))).json()["items"]
    assert [(p["id"], p["role"], p["destination_mask"]) for p in pending] == [
        (invite["invite_id"], "LAB_STAFF", "******5003")]
    foreign = await client.post(f"/api/v1/members/me/staff-invites/{invite['invite_id']}/revoke",
                                headers={"X-API-Key": other.raw})
    assert foreign.status_code == 404
    r = await client.post(f"/api/v1/members/me/staff-invites/{invite['invite_id']}/revoke", headers=B(admin))
    assert r.status_code == 200
    assert (await client.get("/api/v1/members/me/staff-invites", headers=B(admin))).json()["items"] == []
    assert (await client.post("/api/v1/public/invites/peek", json={"token": token})).status_code == 404
    audit = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'staff_invite.revoked'")))\
        .scalar_one()
    assert audit == {"invite_id": invite["invite_id"]}


async def test_staff_cannot_list_staff_invites(client, make_member_key, owner_conn):
    lab, _, _ = await _lab_with_admins(make_member_key, owner_conn)
    await make_user(lab.member_id, role="LAB_STAFF", phone="+919000005009", full_name="Plain Staff")
    staff = (await sign_in(client, "9000005009", "+919000005009"))["session_token"]
    r = await client.get("/api/v1/members/me/staff-invites", headers=B(staff))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "ROLE_NOT_ALLOWED"
