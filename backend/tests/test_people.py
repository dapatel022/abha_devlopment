"""People, memberships, phone-OTP sign-in and dashboard sessions — the second door (plan 02 task 5)."""

import asyncio
import re
import uuid

import pytest
from sqlalchemy import text

PHONE = "+919000000101"
PHONE_TYPED = "90000 00101"


async def make_user(member_id=None, role="LAB_ADMIN", phone=PHONE, full_name="Asha Test", email=None):
    """Create a person + membership directly through the service (invites arrive in task 6)."""
    from app.audit.service import Actor
    from app.db import SessionLocal
    from app.members.models import Member
    from app.people import service

    async with SessionLocal() as s:
        user, _ = await service.ensure_user(s, Actor("CLI", "ops:test"), full_name=full_name, phone=phone, email=email)
        member = await s.get(Member, member_id) if member_id else None
        membership = await service.add_membership(s, Actor("CLI", "ops:test"), user, member, role, active=True)
        await s.commit()
        return user.id, membership.id


async def latest_message_body(destination: str) -> str:
    """Runs the outbox worker first: since the security review (finding 4) the WORKER decides whether
    a sign-in code is generated and sent."""
    from sqlalchemy import select

    import app.outbox.handlers  # noqa: F401 — registers otp.requested and message.requested
    from app.db import SessionLocal
    from app.messaging.models import OutgoingMessage
    from app.outbox.worker import run_once
    from app.security import contacts
    await run_once()
    digests = contacts.phone_digests(destination) if destination.startswith("+") else contacts.email_digests(destination)
    async with SessionLocal() as s:
        msg = (await s.execute(select(OutgoingMessage).where(OutgoingMessage.destination_digest.in_(digests))
                               .order_by(OutgoingMessage.created_at.desc()).limit(1))).scalar_one()
        return msg.body_text()        # the fixed marker once redacted (round 3, security M-1)


async def latest_otp(destination: str = PHONE) -> str:
    return re.search(r"\b(\d{6})\b", await latest_message_body(destination)).group(1)


async def sign_in(client, phone=PHONE_TYPED, destination=PHONE):
    r = await client.post("/api/v1/auth/otp/request", json={"phone": phone})
    assert r.status_code == 202, r.text
    code = await latest_otp(destination)
    v = await client.post("/api/v1/auth/otp/verify", json={"challenge_id": r.json()["challenge_id"], "code": code})
    assert v.status_code == 200, v.text
    return v.json()


def B(token, membership_id=None):
    headers = {"Authorization": f"Bearer {token}"}
    if membership_id:
        headers["X-Membership-Id"] = str(membership_id)
    return headers


# ------------------------------------------------------------------ messaging
async def test_captured_message_is_delivered_by_the_worker_and_encrypted_at_rest(client, member_key, owner_conn):
    from app.outbox.worker import run_once
    await make_user(member_key.member_id)
    await client.post("/api/v1/auth/otp/request", json={"phone": PHONE_TYPED})
    assert (await owner_conn.execute(text("SELECT count(*) FROM outgoing_messages"))).scalar_one() == 0
    import app.outbox.handlers  # noqa: F401 — registers otp.requested and message.requested
    await run_once()
    row = (await owner_conn.execute(text(
        "SELECT id, status, template, destination_mask, body_encrypted FROM outgoing_messages"))).one()
    assert row.template == "OTP" and row.destination_mask == "******0101"
    assert "0000000101" not in row.body_encrypted
    delivered = (await owner_conn.execute(text(
        "SELECT status, provider, delivered_at FROM outgoing_messages WHERE id = :id"), {"id": row.id})).one()
    assert delivered.status == "DELIVERED" and delivered.provider == "local-capture" and delivered.delivered_at
    event = (await owner_conn.execute(text(
        "SELECT status, payload FROM outbox_events WHERE event_type = 'message.requested'"))).one()
    assert (await owner_conn.execute(text(
        "SELECT status FROM outbox_events WHERE event_type = 'otp.requested'"))).scalar_one() == "DONE"
    assert event.status == "DONE" and event.payload == {"message_id": str(row.id)}


# ------------------------------------------------------------------ sign-in
async def test_otp_sign_in_round_trip(client, member_key, owner_conn):
    user_id, membership_id = await make_user(member_key.member_id)
    body = await sign_in(client)
    assert body["session_token"].startswith("ons_")
    assert body["user"] == {"id": str(user_id), "full_name": "Asha Test", "phone_mask": "******0101"}
    assert [m["id"] for m in body["memberships"]] == [str(membership_id)]
    assert body["memberships"][0]["role"] == "LAB_ADMIN" and body["memberships"][0]["member_kind"] == "LAB"
    me = await client.get("/api/v1/auth/me", headers=B(body["session_token"]))
    assert me.status_code == 200 and me.json()["user"]["id"] == str(user_id)
    profile = await client.get("/api/v1/members/me", headers=B(body["session_token"]))
    assert profile.status_code == 200 and profile.json()["id"] == str(member_key.member_id)
    confirmed = (await owner_conn.execute(text("SELECT phone_confirmed_at, last_sign_in_at FROM users WHERE id = :id"),
                                          {"id": user_id})).one()
    assert confirmed.phone_confirmed_at and confirmed.last_sign_in_at


async def test_otp_is_single_use(client, member_key):
    await make_user(member_key.member_id)
    r = await client.post("/api/v1/auth/otp/request", json={"phone": PHONE_TYPED})
    payload = {"challenge_id": r.json()["challenge_id"], "code": await latest_otp()}
    results = await asyncio.gather(*[client.post("/api/v1/auth/otp/verify", json=payload) for _ in range(3)])
    assert sorted(r.status_code for r in results) == [200, 401, 401]


async def test_wrong_code_attempts_survive_the_failed_request(client, member_key, owner_conn):
    await make_user(member_key.member_id)
    r = await client.post("/api/v1/auth/otp/request", json={"phone": PHONE_TYPED})
    challenge, code = r.json()["challenge_id"], await latest_otp()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        bad = await client.post("/api/v1/auth/otp/verify", json={"challenge_id": challenge, "code": wrong})
        assert bad.status_code == 401 and bad.json()["detail"]["code"] == "OTP_INVALID"
    attempts = (await owner_conn.execute(text("SELECT attempts FROM otp_challenges WHERE id = :id"),
                                         {"id": challenge})).scalar_one()
    assert attempts == 5
    late = await client.post("/api/v1/auth/otp/verify", json={"challenge_id": challenge, "code": code})
    assert late.status_code == 401


async def test_expired_otp_is_401(client, member_key, owner_conn):
    await make_user(member_key.member_id)
    r = await client.post("/api/v1/auth/otp/request", json={"phone": PHONE_TYPED})
    code = await latest_otp()  # the worker issues the code first
    await owner_conn.execute(text("UPDATE otp_challenges SET expires_at = now() - interval '1 second'"))
    v = await client.post("/api/v1/auth/otp/verify", json={"challenge_id": r.json()["challenge_id"], "code": code})
    assert v.status_code == 401


async def test_unknown_phone_looks_identical(client, member_key, owner_conn):
    await make_user(member_key.member_id)
    known = await client.post("/api/v1/auth/otp/request", json={"phone": PHONE_TYPED})
    unknown = await client.post("/api/v1/auth/otp/request", json={"phone": "+91 90000 00999"})
    assert known.status_code == unknown.status_code == 202
    assert set(known.json()) == set(unknown.json()) and known.json()["expires_in_seconds"] == 300
    await latest_message_body(PHONE)  # runs the worker
    assert (await owner_conn.execute(text("SELECT count(*) FROM outgoing_messages"))).scalar_one() == 1
    v = await client.post("/api/v1/auth/otp/verify", json={"challenge_id": unknown.json()["challenge_id"],
                                                           "code": "123456"})
    assert v.status_code == 401


async def test_user_without_membership_gets_no_code(client, owner_conn):
    from app.audit.service import Actor
    from app.db import SessionLocal
    from app.people import service
    async with SessionLocal() as s:
        await service.ensure_user(s, Actor("CLI", "ops:test"), full_name="No Member", phone=PHONE)
        await s.commit()
    r = await client.post("/api/v1/auth/otp/request", json={"phone": PHONE_TYPED})
    assert r.status_code == 202
    import app.outbox.handlers  # noqa: F401
    from app.outbox.worker import run_once
    await run_once()
    assert (await owner_conn.execute(text("SELECT count(*) FROM outgoing_messages"))).scalar_one() == 0


async def test_otp_rate_limit_per_destination(client, member_key):
    await make_user(member_key.member_id)
    for _ in range(3):
        assert (await client.post("/api/v1/auth/otp/request", json={"phone": PHONE_TYPED})).status_code == 202
    fourth = await client.post("/api/v1/auth/otp/request", json={"phone": PHONE_TYPED})
    assert fourth.status_code == 429 and fourth.json()["detail"]["code"] == "TOO_MANY_OTP_REQUESTS"
    for _ in range(3):
        await client.post("/api/v1/auth/otp/request", json={"phone": "9000000999"})
    unknown = await client.post("/api/v1/auth/otp/request", json={"phone": "9000000999"})
    assert unknown.status_code == 429  # identical for numbers nobody holds


async def test_otp_and_session_stored_only_as_hashes(client, member_key, owner_conn):
    await make_user(member_key.member_id)
    r = await client.post("/api/v1/auth/otp/request", json={"phone": PHONE_TYPED})
    code = await latest_otp()
    v = await client.post("/api/v1/auth/otp/verify", json={"challenge_id": r.json()["challenge_id"], "code": code})
    token = v.json()["session_token"]
    for table in ("otp_challenges", "user_sessions", "users", "memberships", "audit_events", "outbox_events"):
        for secret in (token, "9000000101", "+919000000101"):
            hits = (await owner_conn.execute(text(
                f"SELECT count(*) FROM {table} t WHERE strpos(row_to_json(t)::text, :s) > 0"), {"s": secret}))\
                .scalar_one()
            assert hits == 0, (table, secret[:6])
    code_hash = (await owner_conn.execute(text("SELECT code_hash FROM otp_challenges"))).scalar_one()
    assert len(code_hash) == 64 and code not in code_hash


@pytest.mark.parametrize("code", ["12345", "1234567", "abcdef", "12 456"])
async def test_malformed_code_is_422(client, code):
    r = await client.post("/api/v1/auth/otp/verify", json={"challenge_id": str(uuid.uuid4()), "code": code})
    assert r.status_code == 422


# ------------------------------------------------------------------ the session door
async def test_session_door_audits_dashboard_user(client, member_key, owner_conn):
    user_id, _ = await make_user(member_key.member_id)
    token = (await sign_in(client))["session_token"]
    r = await client.patch("/api/v1/members/me", json={"nabl_number": "MC-77"}, headers=B(token))
    assert r.status_code == 200
    row = (await owner_conn.execute(text(
        "SELECT actor_type, actor_user_id, actor_key_id FROM audit_events WHERE action = 'member.profile_updated'")))\
        .one()
    assert tuple(row) == ("DASHBOARD_USER", str(user_id), None)
    signed_in = (await owner_conn.execute(text(
        "SELECT actor_type, actor_user_id, detail->>'channel' AS channel FROM audit_events "
        "WHERE action = 'user.signed_in'"))).one()
    assert tuple(signed_in) == ("DASHBOARD_USER", str(user_id), "SMS")


async def test_x_actor_id_is_ignored_for_dashboard_users(client, member_key, owner_conn):
    user_id, _ = await make_user(member_key.member_id)
    token = (await sign_in(client))["session_token"]
    await client.patch("/api/v1/members/me", json={"nabl_number": "MC-78"},
                       headers={**B(token), "X-Actor-Id": "someone-else"})
    actor = (await owner_conn.execute(text(
        "SELECT actor_user_id FROM audit_events WHERE action = 'member.profile_updated'"))).scalar_one()
    assert actor == str(user_id)


async def test_membership_header_cannot_widen_scope(client, make_member_key):
    mine = await make_member_key("LAB", "My Lab – TEST ONLY")
    other = await make_member_key("LAB", "Other Lab – TEST ONLY")
    await make_user(mine.member_id)
    _, other_membership = await make_user(other.member_id, phone="+919000000202", full_name="Other Person")
    token = (await sign_in(client))["session_token"]
    r = await client.get("/api/v1/members/me", headers=B(token, other_membership))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBERSHIP_NOT_YOURS"
    bad = await client.get("/api/v1/members/me", headers=B(token, "not-a-uuid"))
    assert bad.status_code == 400


async def test_person_in_two_members_must_choose(client, make_member_key):
    a = await make_member_key("LAB", "Lab A – TEST ONLY")
    b = await make_member_key("CLINIC", "Clinic B – TEST ONLY")
    _, ma = await make_user(a.member_id, role="LAB_STAFF")
    _, mb = await make_user(b.member_id, role="CLINIC_ADMIN")
    body = await sign_in(client)
    assert len(body["memberships"]) == 2
    token = body["session_token"]
    r = await client.get("/api/v1/members/me", headers=B(token))
    assert r.status_code == 400 and r.json()["detail"]["code"] == "MEMBERSHIP_REQUIRED"
    assert (await client.get("/api/v1/members/me", headers=B(token, ma))).json()["id"] == str(a.member_id)
    assert (await client.get("/api/v1/members/me", headers=B(token, mb))).json()["id"] == str(b.member_id)


async def test_revoked_membership_is_refused_immediately(client, make_member_key, owner_conn):
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    await make_user(lab.member_id, role="LAB_ADMIN")
    _, staff_membership = await make_user(lab.member_id, role="LAB_STAFF", phone="+919000000303",
                                          full_name="Staff Person")
    admin = (await sign_in(client))["session_token"]
    staff = (await sign_in(client, "9000000303", "+919000000303"))["session_token"]
    assert (await client.get("/api/v1/members/me", headers=B(staff))).status_code == 200
    listed = (await client.get("/api/v1/members/me/memberships", headers=B(admin))).json()["items"]
    assert {m["role"] for m in listed} == {"LAB_ADMIN", "LAB_STAFF"}
    assert all("phone_mask" in m and "9000000303" not in str(m) for m in listed)
    r = await client.post(f"/api/v1/members/me/memberships/{staff_membership}/revoke", headers=B(admin))
    assert r.status_code == 200
    after = await client.get("/api/v1/members/me", headers=B(staff))
    assert after.status_code == 403 and after.json()["detail"]["code"] == "NO_MEMBERSHIP"


async def test_staff_cannot_manage_memberships(client, make_member_key):
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    _, admin_membership = await make_user(lab.member_id, role="LAB_ADMIN", phone="+919000000404",
                                          full_name="Admin Person")
    await make_user(lab.member_id, role="LAB_STAFF")
    staff = (await sign_in(client))["session_token"]
    r = await client.post(f"/api/v1/members/me/memberships/{admin_membership}/revoke", headers=B(staff))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "ROLE_NOT_ALLOWED"
    assert (await client.get("/api/v1/members/me/memberships", headers=B(staff))).status_code == 403


async def test_admin_cannot_revoke_another_members_membership(client, make_member_key):
    a = await make_member_key("LAB", "Lab A – TEST ONLY")
    b = await make_member_key("LAB", "Lab B – TEST ONLY")
    await make_user(a.member_id)
    _, foreign = await make_user(b.member_id, phone="+919000000505", full_name="Other Person")
    token = (await sign_in(client))["session_token"]
    r = await client.post(f"/api/v1/members/me/memberships/{foreign}/revoke", headers=B(token))
    assert r.status_code == 404


async def test_sign_out_revokes(client, member_key):
    await make_user(member_key.member_id)
    token = (await sign_in(client))["session_token"]
    assert (await client.post("/api/v1/auth/sign-out", headers=B(token))).status_code == 200
    r = await client.get("/api/v1/members/me", headers=B(token))
    assert r.status_code == 401 and r.json()["detail"]["code"] == "INVALID_SESSION"


async def test_expired_session_is_401(client, member_key, owner_conn):
    await make_user(member_key.member_id)
    token = (await sign_in(client))["session_token"]
    await owner_conn.execute(text("UPDATE user_sessions SET expires_at = now() - interval '1 second'"))
    assert (await client.get("/api/v1/auth/me", headers=B(token))).status_code == 401


async def test_both_doors_at_once_is_400(client, member_key):
    await make_user(member_key.member_id)
    token = (await sign_in(client))["session_token"]
    r = await client.get("/api/v1/members/me", headers={**B(token), "X-API-Key": member_key.raw})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "AMBIGUOUS_CREDENTIALS"


@pytest.mark.parametrize("header", ["Bearer onk_notasession", "Basic abc", "Bearer ", "ons_missing_scheme"])
async def test_malformed_authorization_is_401(client, header):
    r = await client.get("/api/v1/members/me", headers={"Authorization": header})
    assert r.status_code == 401


async def test_rejected_members_membership_is_refused(client, member_key, owner_conn):
    await make_user(member_key.member_id)
    token = (await sign_in(client))["session_token"]
    await owner_conn.execute(text("UPDATE members SET verification_status = 'REJECTED' WHERE id = :id"),
                             {"id": member_key.member_id})
    r = await client.get("/api/v1/members/me", headers=B(token))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBER_REJECTED"


async def test_operator_user_can_use_admin_routes(client, owner_conn):
    import os
    import subprocess
    import sys
    from pathlib import Path
    result = subprocess.run([sys.executable, "-m", "app.cli", "create-operator-user", "--full-name", "Ops Person",
                             "--phone", "9000000606", "--actor", "ops:test"],
                            cwd=str(Path(__file__).resolve().parents[1]), env=dict(os.environ),
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "9000000606" not in result.stdout + result.stderr and "******0606" in result.stdout
    signed = await sign_in(client, "9000000606", "+919000000606")
    token = signed["session_token"]
    # the CLI did not prove the phone: the operator role waits for this person's explicit acceptance
    assert signed["memberships"] == [] and [m["role"] for m in signed["pending_memberships"]] == ["OPERATOR"]
    accepted = await client.post(f"/api/v1/auth/pending-memberships/{signed['pending_memberships'][0]['id']}/accept",
                                 headers=B(token))
    assert accepted.status_code == 200
    r = await client.post("/api/v1/admin/members", json={"kind": "LAB", "legal_name": "Ops Lab – TEST ONLY"},
                          headers=B(token))
    assert r.status_code == 201
    row = (await owner_conn.execute(text(
        "SELECT actor_type, actor_key_id FROM audit_events WHERE action = 'member.created'"))).one()
    assert tuple(row) == ("DASHBOARD_USER", None)
    me = await client.get("/api/v1/members/me", headers=B(token))
    assert me.status_code == 403


async def test_role_must_fit_member_kind(member_key):
    from app.errors import ApiError
    with pytest.raises(ApiError) as err:
        await make_user(member_key.member_id, role="CLINIC_ADMIN")
    assert err.value.code == "ROLE_NOT_FOR_KIND"


async def test_app_role_privileges_on_people_tables(owner_conn):
    rows = (await owner_conn.execute(text(
        "SELECT t, has_table_privilege('network_app', t, 'DELETE') FROM unnest(ARRAY['users', 'memberships', "
        "'user_sessions', 'otp_challenges', 'outgoing_messages']) AS t"))).all()
    assert all(not can_delete for _, can_delete in rows)
