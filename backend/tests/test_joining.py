"""Joining: invite links, nominations, public sign-up, staff invites (design §7.1; plan 02 task 6)."""

import asyncio
import re
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.test_people import B, latest_message_body, make_user, sign_in

LAB_PHONE, LAB_PHONE_TYPED = "+919000001001", "90000 01001"
ADMIN_PHONE = "+919000001002"
STAFF_PHONE = "+919000001003"
OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:test"}  # noqa: E731
H = lambda k: {"X-API-Key": k.raw}  # noqa: E731

LAB_JOIN = {
    "kind": "LAB", "legal_name": "Sahyadri Test Diagnostics – TEST ONLY",
    "address": {"line1": "12 Karve Road", "city": "Pune", "state": "MH", "pincode": "411004"},
    "ce_registration": {"number": "MH/CE/2024/00123", "state": "MH"},
    "location": {"latitude": 18.5074, "longitude": 73.8077},
    "opening_hours": [{"day": "MON", "opens": "07:00", "closes": "20:00"}],
    "admin": {"full_name": "Asha Test", "phone": "90000 01002"},
}
CLINIC_JOIN = {
    "kind": "CLINIC", "legal_name": "Rao Test Clinic – TEST ONLY",
    "address": {"line1": "4 Test Lane", "city": "Nashik", "state": "MH", "pincode": "422001"},
    "doctors": [{"full_name": "Dr. Test Rao", "council": "SMC-MH", "registration_number": "2004/01/0123"}],
    "admin": {"full_name": "Ravi Test", "phone": "90000 01002"},
}


async def latest_token(destination: str) -> str:
    return re.search(r"/join#(oni_[A-Za-z0-9_-]+)", await latest_message_body(destination)).group(1)


async def invite_lab(client, operator_key, phone=LAB_PHONE_TYPED, kind="LAB", name="Sahyadri Test Diagnostics"):
    r = await client.post("/api/v1/admin/invites", json={"kind": kind, "legal_name": f"{name} – TEST ONLY",
                                                         "channel": "SMS", "destination": phone},
                          headers=OP(operator_key))
    assert r.status_code == 201, r.text
    return r.json()


# ------------------------------------------------------------------ operator invite → link → submit
async def test_operator_invite_creates_pending_member_and_captured_message(client, operator_key, owner_conn):
    body = await invite_lab(client, operator_key)
    assert set(body) == {"member_id", "invite_id", "expires_at", "destination_mask"}
    assert body["destination_mask"] == "******1001" and "oni_" not in str(body)
    member = (await owner_conn.execute(text(
        "SELECT verification_status, channel_confirmed_at, contact_channel, contact_phone_mask, contact_phone_digest "
        "FROM members WHERE id = :id"), {"id": body["member_id"]})).one()
    assert member.verification_status == "PENDING" and member.channel_confirmed_at is None
    assert member.contact_channel == "SMS" and member.contact_phone_mask == "******1001"
    text_ = await latest_message_body(LAB_PHONE)
    assert "http://localhost:5173/join#oni_" in text_ and "14 days" in text_
    import app.outbox.handlers  # noqa: F401
    from app.outbox.worker import run_once
    await run_once()
    status = (await owner_conn.execute(text("SELECT status FROM outgoing_messages"))).scalar_one()
    assert status == "DELIVERED"
    invite = (await owner_conn.execute(text(
        "SELECT expires_at - created_at AS ttl, token_hash, used_at FROM member_invites"))).one()
    assert invite.ttl.days == 14 and len(invite.token_hash) == 64 and invite.used_at is None


async def test_peek_does_not_consume(client, operator_key):
    await invite_lab(client, operator_key)
    token = await latest_token(LAB_PHONE)
    for _ in range(2):
        r = await client.post("/api/v1/public/invites/peek", json={"token": token})
        assert r.status_code == 200
    assert r.json() == {"purpose": "MEMBER_JOIN", "member_kind": "LAB",
                        "legal_name": "Sahyadri Test Diagnostics – TEST ONLY", "destination_mask": "******1001",
                        "expires_at": r.json()["expires_at"], "role": None}


async def test_submit_confirms_channel_and_stores_profile(client, operator_key, owner_conn):
    invited = await invite_lab(client, operator_key)
    token = await latest_token(LAB_PHONE)
    r = await client.post("/api/v1/public/invites/complete", json={"token": token, "data": LAB_JOIN})
    assert r.status_code == 200, r.text
    assert r.json()["member_id"] == invited["member_id"] and r.json()["channel_confirmed"] is True
    row = (await owner_conn.execute(text(
        "SELECT channel_confirmed_at, address_line1, ce_registration_number, opening_hours, verification_status "
        "FROM members WHERE id = :id"), {"id": invited["member_id"]})).one()
    assert row.channel_confirmed_at and row.address_line1 == "12 Karve Road"
    assert row.ce_registration_number == "MH/CE/2024/00123" and row.verification_status == "PENDING"
    admin = (await owner_conn.execute(text(
        "SELECT u.full_name, u.phone_mask, m.role FROM users u JOIN memberships m ON m.user_id = u.id "
        "WHERE m.member_id = :id"), {"id": invited["member_id"]})).one()
    assert tuple(admin) == ("Asha Test", "******1002", "LAB_ADMIN")
    joined = (await owner_conn.execute(text(
        "SELECT actor_type, detail FROM audit_events WHERE action = 'member.joined'"))).one()
    assert joined.actor_type == "LINK" and joined.detail == {"invite_id": invited["invite_id"], "channel": "SMS"}
    again = await client.post("/api/v1/public/invites/complete", json={"token": token, "data": LAB_JOIN})
    assert again.status_code == 404 and again.json()["detail"]["code"] == "INVITE_NOT_FOUND"
    assert (await client.post("/api/v1/public/invites/peek", json={"token": token})).status_code == 404
    # the admin can now sign in by phone OTP and sees the PENDING lab (R-02)
    session = await sign_in(client, "90000 01002", ADMIN_PHONE)
    # the form named a phone the link was not sent to: that person accepts explicitly (review round 1)
    assert session["memberships"] == []
    await client.post(f"/api/v1/auth/pending-memberships/{session['pending_memberships'][0]['id']}/accept",
                      headers=B(session["session_token"]))
    me = await client.get("/api/v1/members/me", headers=B(session["session_token"]))
    assert me.json()["id"] == invited["member_id"] and me.json()["missing_fields"] == []


async def test_clinic_join_creates_doctors(client, operator_key, owner_conn):
    invited = await invite_lab(client, operator_key, kind="CLINIC", name="Rao Test Clinic")
    r = await client.post("/api/v1/public/invites/complete", json={"token": await latest_token(LAB_PHONE), "data": CLINIC_JOIN})
    assert r.status_code == 200, r.text
    doctors = (await owner_conn.execute(text("SELECT full_name, verification_status FROM doctors "
                                             "WHERE member_id = :id"), {"id": invited["member_id"]})).all()
    assert [tuple(d) for d in doctors] == [("Dr. Test Rao", "PENDING")]


async def test_app_join_has_no_dashboard_user(client, operator_key, owner_conn):
    await invite_lab(client, operator_key, kind="APP", name="Family Test App")
    r = await client.post("/api/v1/public/invites/complete", json={"token": await latest_token(LAB_PHONE), "data": {
        "kind": "APP", "legal_name": "Family Test App – TEST ONLY", "app_kind": "PHR",
        "webhook_url": "https://family.test/hooks"}})
    assert r.status_code == 200, r.text
    assert (await owner_conn.execute(text("SELECT count(*) FROM users"))).scalar_one() == 0


async def test_invite_submit_is_single_use_under_concurrency(client, operator_key):
    await invite_lab(client, operator_key)
    token = await latest_token(LAB_PHONE)
    results = await asyncio.gather(*[client.post("/api/v1/public/invites/complete", json={"token": token, "data": LAB_JOIN})
                                     for _ in range(3)])
    assert sorted(r.status_code for r in results) == [200, 404, 404]


async def test_failed_submit_does_not_use_up_the_link(client, operator_key):
    await invite_lab(client, operator_key)
    token = await latest_token(LAB_PHONE)
    bad = await client.post("/api/v1/public/invites/complete", json={"token": token, "data": {**LAB_JOIN, "location": {"latitude": 1,
                                                                                               "longitude": 1}}})
    assert bad.status_code == 422
    assert (await client.post("/api/v1/public/invites/complete", json={"token": token, "data": LAB_JOIN})).status_code == 200


async def test_expired_invite_is_404(client, operator_key, owner_conn):
    await invite_lab(client, operator_key)
    token = await latest_token(LAB_PHONE)
    await owner_conn.execute(text("UPDATE member_invites SET expires_at = now() - interval '1 second'"))
    assert (await client.post("/api/v1/public/invites/peek", json={"token": token})).status_code == 404
    assert (await client.post("/api/v1/public/invites/complete", json={"token": token, "data": LAB_JOIN})).status_code == 404


@pytest.mark.parametrize("token", ["oni_" + "x" * 43, "not-a-token", "oni_short"])
async def test_unknown_tokens_all_look_the_same(client, token):
    r = await client.post("/api/v1/public/invites/peek", json={"token": token})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "INVITE_NOT_FOUND"


async def test_kind_mismatch_is_422(client, operator_key):
    await invite_lab(client, operator_key)
    r = await client.post("/api/v1/public/invites/complete", json={"token": await latest_token(LAB_PHONE), "data": CLINIC_JOIN})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "KIND_MISMATCH"


async def test_invite_destination_must_fit_channel(client, operator_key):
    r = await client.post("/api/v1/admin/invites", json={"kind": "LAB", "legal_name": "Lab – TEST ONLY",
                                                         "channel": "EMAIL", "destination": "9000001001"},
                          headers=OP(operator_key))
    assert r.status_code == 422 and r.json()["detail"]["field"] == "destination" and "9000001001" not in r.text
    ok = await client.post("/api/v1/admin/invites", json={"kind": "LAB", "legal_name": "Lab – TEST ONLY",
                                                          "channel": "EMAIL", "destination": "Lab@Example.IN"},
                           headers=OP(operator_key))
    assert ok.status_code == 201 and ok.json()["destination_mask"] == "l***@example.in"


async def test_reissue_burns_the_old_link(client, operator_key, owner_conn):
    invited = await invite_lab(client, operator_key)
    old = await latest_token(LAB_PHONE)
    r = await client.post(f"/api/v1/admin/members/{invited['member_id']}/reissue-invite", headers=OP(operator_key))
    assert r.status_code == 200 and r.json()["destination_mask"] == "******1001"
    new = await latest_token(LAB_PHONE)
    assert new != old
    assert (await client.post("/api/v1/public/invites/peek", json={"token": old})).status_code == 404
    assert (await client.post("/api/v1/public/invites/complete", json={"token": new, "data": LAB_JOIN})).status_code == 200
    again = await client.post(f"/api/v1/admin/members/{invited['member_id']}/reissue-invite",
                              headers=OP(operator_key))
    assert again.status_code == 409 and again.json()["detail"]["code"] == "CHANNEL_ALREADY_CONFIRMED"


# ------------------------------------------------------------------ nominations
async def _approved(make_member_key, owner_conn, kind="CLINIC", name="Nominating Clinic – TEST ONLY"):
    key = await make_member_key(kind, name)
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED' WHERE id = :id"),
                             {"id": key.member_id})
    return key


async def test_nomination_records_nominator(client, make_member_key, owner_conn):
    clinic = await _approved(make_member_key, owner_conn)
    r = await client.post("/api/v1/members/me/nominations", json={
        "kind": "LAB", "legal_name": "Nominated Lab – TEST ONLY", "channel": "SMS", "destination": LAB_PHONE_TYPED},
        headers=H(clinic))
    assert r.status_code == 201, r.text
    row = (await owner_conn.execute(text("SELECT nominated_by_member_id FROM members WHERE id = :id"),
                                    {"id": r.json()["member_id"]})).scalar_one()
    assert row == clinic.member_id
    audit = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'member.invited'")))\
        .scalar_one()
    assert audit == {"kind": "LAB", "channel": "SMS", "invite_id": r.json()["invite_id"], "nominated": True}


async def test_pending_member_cannot_nominate(client, make_member_key):
    clinic = await make_member_key("CLINIC", "Pending Clinic – TEST ONLY")
    r = await client.post("/api/v1/members/me/nominations", json={
        "kind": "LAB", "legal_name": "Lab – TEST ONLY", "channel": "SMS", "destination": LAB_PHONE_TYPED},
        headers=H(clinic))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBER_NOT_APPROVED"


async def test_nominations_are_labs_or_clinics_only(client, make_member_key, owner_conn):
    clinic = await _approved(make_member_key, owner_conn)
    r = await client.post("/api/v1/members/me/nominations", json={
        "kind": "APP", "legal_name": "App – TEST ONLY", "channel": "SMS", "destination": LAB_PHONE_TYPED},
        headers=H(clinic))
    assert r.status_code == 422


# ------------------------------------------------------------------ public sign-up
async def test_public_sign_up_is_generic_and_limited(client, owner_conn):
    body = {"kind": "LAB", "legal_name": "Self Signed Lab – TEST ONLY", "channel": "SMS",
            "destination": LAB_PHONE_TYPED}
    for _ in range(4):
        r = await client.post("/api/v1/public/sign-up", json=body)
        assert r.status_code == 202 and r.json() == {"status": "accepted"}
    assert (await owner_conn.execute(text("SELECT count(*) FROM members"))).scalar_one() == 3
    audit = (await owner_conn.execute(text(
        "SELECT DISTINCT actor_type FROM audit_events WHERE action = 'member.signed_up'"))).scalars().all()
    assert audit == ["PUBLIC"]
    token = await latest_token(LAB_PHONE)
    assert (await client.post("/api/v1/public/invites/complete", json={"token": token, "data": {
        **LAB_JOIN, "legal_name": "Self Signed Lab – TEST ONLY"}})).status_code == 200


async def test_public_sign_up_global_cap(client, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "SIGNUP_MAX_PER_HOUR", 2)
    for i in range(2):
        r = await client.post("/api/v1/public/sign-up", json={
            "kind": "LAB", "legal_name": f"Lab {i} – TEST ONLY", "channel": "SMS", "destination": f"900000200{i}"})
        assert r.status_code == 202
    r = await client.post("/api/v1/public/sign-up", json={
        "kind": "LAB", "legal_name": "Lab 9 – TEST ONLY", "channel": "SMS", "destination": "9000002009"})
    assert r.status_code == 429 and r.json()["detail"]["code"] == "SIGN_UP_BUSY"


# ------------------------------------------------------------------ staff invites
async def _approved_lab_with_admin(make_member_key, owner_conn):
    lab = await _approved(make_member_key, owner_conn, "LAB", "Staffing Lab – TEST ONLY")
    await make_user(lab.member_id, role="LAB_ADMIN", phone=ADMIN_PHONE, full_name="Asha Admin")
    return lab


async def test_staff_invite_accept_and_sign_in(client, make_member_key, owner_conn):
    lab = await _approved_lab_with_admin(make_member_key, owner_conn)
    admin = (await sign_in(client, "9000001002", ADMIN_PHONE))["session_token"]
    r = await client.post("/api/v1/members/me/staff-invites", json={
        "role": "LAB_STAFF", "full_name": "Sam Staff", "phone": "90000 01003"}, headers=B(admin))
    assert r.status_code == 201, r.text
    token = await latest_token(STAFF_PHONE)
    peek = (await client.post("/api/v1/public/invites/peek", json={"token": token})).json()
    assert peek["purpose"] == "STAFF_JOIN" and peek["role"] == "LAB_STAFF"
    accepted = await client.post("/api/v1/public/invites/complete", json={"token": token, "data": {"accept": True}})
    assert accepted.status_code == 200, accepted.text
    staff = (await sign_in(client, "9000001003", STAFF_PHONE))
    assert [m["role"] for m in staff["memberships"]] == ["LAB_STAFF"]
    me = await client.get("/api/v1/members/me", headers=B(staff["session_token"]))
    assert me.json()["id"] == str(lab.member_id)


async def test_staff_cannot_invite_staff(client, make_member_key, owner_conn):
    lab = await _approved(make_member_key, owner_conn, "LAB", "Lab – TEST ONLY")
    await make_user(lab.member_id, role="LAB_STAFF", phone=ADMIN_PHONE)
    staff = (await sign_in(client, "9000001002", ADMIN_PHONE))["session_token"]
    r = await client.post("/api/v1/members/me/staff-invites", json={
        "role": "LAB_STAFF", "full_name": "Other Staff", "phone": "9000001003"}, headers=B(staff))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "ROLE_NOT_ALLOWED"


async def test_staff_role_must_fit_kind(client, make_member_key, owner_conn):
    lab = await _approved(make_member_key, owner_conn, "LAB", "Lab – TEST ONLY")
    r = await client.post("/api/v1/members/me/staff-invites", json={
        "role": "CLINIC_STAFF", "full_name": "Sam Staff", "phone": "9000001003"}, headers=H(lab))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ROLE_NOT_FOR_KIND"


async def test_doctor_invite_links_the_doctor_record(client, make_member_key, owner_conn):
    clinic = await _approved(make_member_key, owner_conn)
    doctor = (await client.post("/api/v1/members/me/doctors", json=CLINIC_JOIN["doctors"][0],
                                headers=H(clinic))).json()
    r = await client.post("/api/v1/members/me/staff-invites", json={
        "role": "DOCTOR", "full_name": "Dr. Test Rao", "phone": "9000001003", "doctor_id": doctor["id"]},
        headers=H(clinic))
    assert r.status_code == 201, r.text
    await client.post("/api/v1/public/invites/complete", json={"token": await latest_token(STAFF_PHONE), "data": {"accept": True}})
    linked = (await owner_conn.execute(text(
        "SELECT d.user_id = u.id FROM doctors d, users u WHERE d.id = :id AND u.phone_mask = '******1003'"),
        {"id": doctor["id"]})).scalar_one()
    assert linked is True
    doctors = (await client.get("/api/v1/members/me/doctors", headers=H(clinic))).json()["items"]
    assert doctors[0]["has_login"] is True


async def test_pending_member_cannot_invite_staff(client, make_member_key):
    lab = await make_member_key("LAB", "Pending Lab – TEST ONLY")
    r = await client.post("/api/v1/members/me/staff-invites", json={
        "role": "LAB_STAFF", "full_name": "Sam Staff", "phone": "9000001003"}, headers=H(lab))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBER_NOT_APPROVED"


# ------------------------------------------------------------------ nothing leaks
async def test_no_plaintext_phone_or_token_in_any_table(client, operator_key, owner_conn):
    await invite_lab(client, operator_key)
    token = await latest_token(LAB_PHONE)
    await client.post("/api/v1/public/invites/complete", json={"token": token, "data": LAB_JOIN})
    tables = (await owner_conn.execute(text(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))).scalars().all()
    for table in tables:
        for secret in (token, "9000001001", "9000001002"):
            hits = (await owner_conn.execute(text(
                f'SELECT count(*) FROM "{table}" t WHERE strpos(row_to_json(t)::text, :s) > 0'), {"s": secret}))\
                .scalar_one()
            assert hits == 0, (table, secret[:5])


def test_only_the_member_itself_can_confirm_a_channel():
    """No operator route sets channel_confirmed_at: the only assignment of a real value is the
    member completing its own link (design §7.3 check 2)."""
    app_dir = Path(__file__).resolve().parents[1] / "app"
    setters = [str(p.relative_to(app_dir)) for p in app_dir.rglob("*.py")
               if re.search(r"channel_confirmed_at\s*=(?!=)\s*(?!None\b)\S", p.read_text())]
    assert setters == ["joining/service.py"]
