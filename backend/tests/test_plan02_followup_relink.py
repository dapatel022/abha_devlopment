"""Plan 02 follow-up (2026-11-25, automated commit review): a clinic admin must not be able to re-link a doctor
record that HAD a login to a phone the admin holds (unlink the real doctor → DOCTOR staff invite to a second SIM →
accept → "be" that doctor). Rule (R3-3 as amended): a re-link by the member's own admin or key goes only to the SAME
person as the doctor's previous login (same phone); any other phone needs an invite issued by the operator. Every
re-link is audited; a re-link to a different person tells the previous login's phone (fixed text, no link)."""

from sqlalchemy import text

from tests.test_joining import latest_token
from tests.test_people import B, latest_message_body, make_user, sign_in
from tests.test_plan02_round3 import _clinic_with_real_doctor_login

OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:test"}  # noqa: E731
H = lambda k: {"X-API-Key": k.raw}  # noqa: E731
REAL_DOCTOR_PHONE = "9000041301"  # _clinic_with_real_doctor_login's doctor


async def _unlinked(client, operator_key, make_member_key, owner_conn):
    clinic, doctor_id, admin = await _clinic_with_real_doctor_login(client, operator_key, make_member_key, owner_conn)
    assert (await client.post(f"/api/v1/members/me/doctors/{doctor_id}/unlink", headers=B(admin))).status_code == 200
    return clinic, doctor_id, admin


def _invite(doctor_id, phone):
    return {"role": "DOCTOR", "full_name": "Dr. Test Rao", "phone": phone, "doctor_id": doctor_id}


async def _linked_user(owner_conn, doctor_id):
    return (await owner_conn.execute(text("SELECT user_id FROM doctors WHERE id = :d"), {"d": doctor_id})).scalar_one()


async def test_admin_cannot_relink_a_doctor_to_another_phone(client, operator_key, make_member_key, owner_conn):
    _clinic, doctor_id, admin = await _unlinked(client, operator_key, make_member_key, owner_conn)
    r = await client.post("/api/v1/members/me/staff-invites", json=_invite(doctor_id, "9000041399"), headers=B(admin))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "DOCTOR_RELINK_NEEDS_OPERATOR", r.text
    assert await _linked_user(owner_conn, doctor_id) is None


async def test_clinic_key_cannot_relink_a_doctor_to_another_phone(client, operator_key, make_member_key, owner_conn):
    clinic, doctor_id, _admin = await _unlinked(client, operator_key, make_member_key, owner_conn)
    r = await client.post("/api/v1/members/me/staff-invites", json=_invite(doctor_id, "9000041398"), headers=H(clinic))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "DOCTOR_RELINK_NEEDS_OPERATOR"


async def test_admin_can_relink_the_same_phone(client, operator_key, make_member_key, owner_conn):
    _clinic, doctor_id, admin = await _unlinked(client, operator_key, make_member_key, owner_conn)
    before = await owner_conn.execute(text("SELECT previous_user_id FROM doctors WHERE id = :d"), {"d": doctor_id})
    previous = before.scalar_one()
    assert previous is not None
    r = await client.post("/api/v1/members/me/staff-invites", json=_invite(doctor_id, REAL_DOCTOR_PHONE),
                          headers=B(admin))
    assert r.status_code == 201, r.text
    assert (await client.post("/api/v1/public/invites/complete",
                              json={"token": await latest_token('+91' + REAL_DOCTOR_PHONE), "data": {"accept": True}})).status_code == 200
    assert await _linked_user(owner_conn, doctor_id) == previous
    relinks = list((await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'doctor.login_relinked'"))).scalars())
    assert relinks == [{"doctor_id": doctor_id, "via": "STAFF_INVITE", "same_person": True}]


async def test_a_pending_invite_dies_if_the_doctor_is_relinked_meanwhile(client, operator_key, make_member_key,
                                                                         owner_conn):
    """Defence in depth at acceptance: an admin invite issued for the previous login's phone cannot be redeemed by
    a different person, even if the doctor's history changed between issue and acceptance."""
    _clinic, doctor_id, admin = await _unlinked(client, operator_key, make_member_key, owner_conn)
    assert (await client.post("/api/v1/members/me/staff-invites", json=_invite(doctor_id, REAL_DOCTOR_PHONE),
                              headers=B(admin))).status_code == 201
    # The record's previous login is now someone else (as if another link/unlink cycle happened).
    other_user, _ = await make_user(None, role="OPERATOR", phone="+919000041397", full_name="Someone Else")
    await owner_conn.execute(text("UPDATE doctors SET previous_user_id = :u WHERE id = :d"),
                             {"u": other_user, "d": doctor_id})
    r = await client.post("/api/v1/public/invites/complete",
                          json={"token": await latest_token('+91' + REAL_DOCTOR_PHONE), "data": {"accept": True}})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "DOCTOR_RELINK_NEEDS_OPERATOR"
    assert await _linked_user(owner_conn, doctor_id) is None


async def test_operator_can_relink_to_a_new_phone_and_the_old_phone_is_told(client, operator_key, make_member_key,
                                                                            owner_conn):
    clinic, doctor_id, _admin = await _unlinked(client, operator_key, make_member_key, owner_conn)
    r = await client.post(f"/api/v1/admin/members/{clinic.member_id}/doctors/{doctor_id}/login-invites",
                          json={"full_name": "Dr. Test Rao", "phone": "9000041396"}, headers=OP(operator_key))
    assert r.status_code == 201, r.text
    assert set(r.json()) == {"invite_id", "role", "expires_at", "destination_mask"}
    assert (await client.post("/api/v1/public/invites/complete",
                              json={"token": await latest_token('+919000041396'), "data": {"accept": True}})).status_code == 200
    new_user = await _linked_user(owner_conn, doctor_id)
    assert new_user is not None
    relinks = list((await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'doctor.login_relinked'"))).scalars())
    assert relinks == [{"doctor_id": doctor_id, "via": "OPERATOR", "same_person": False}]
    notice = await latest_message_body("+91" + REAL_DOCTOR_PHONE)
    assert "linked to another phone" in notice and "/join/" not in notice and "oni_" not in notice
    # The new person can now sign in as that doctor.
    s = await sign_in(client, "9000041396", "+919000041396")
    assert s["session_token"]


async def test_operator_login_invite_only_for_doctor_records_without_a_login(client, operator_key, make_member_key,
                                                                             owner_conn):
    clinic, doctor_id, _admin = await _clinic_with_real_doctor_login(client, operator_key, make_member_key, owner_conn)
    r = await client.post(f"/api/v1/admin/members/{clinic.member_id}/doctors/{doctor_id}/login-invites",
                          json={"full_name": "Dr. Test Rao", "phone": "9000041395"}, headers=OP(operator_key))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "DOCTOR_HAS_LOGIN"


async def test_operator_login_invite_needs_an_operator(client, operator_key, make_member_key, owner_conn):
    clinic, doctor_id, _admin = await _unlinked(client, operator_key, make_member_key, owner_conn)
    r = await client.post(f"/api/v1/admin/members/{clinic.member_id}/doctors/{doctor_id}/login-invites",
                          json={"full_name": "Dr. Test Rao", "phone": "9000041394"}, headers=H(clinic))
    assert r.status_code == 403


async def test_a_doctor_without_a_recorded_previous_login_needs_the_operator(client, operator_key, make_member_key,
                                                                             owner_conn):
    """Rows unlinked before this fix have no previous_user_id: the admin path refuses (safe default)."""
    _clinic, doctor_id, admin = await _unlinked(client, operator_key, make_member_key, owner_conn)
    await owner_conn.execute(text("UPDATE doctors SET previous_user_id = NULL WHERE id = :d"), {"d": doctor_id})
    r = await client.post("/api/v1/members/me/staff-invites", json=_invite(doctor_id, REAL_DOCTOR_PHONE),
                          headers=B(admin))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "DOCTOR_RELINK_NEEDS_OPERATOR"


async def test_first_link_of_a_never_linked_doctor_is_unchanged(client, operator_key, make_member_key, owner_conn):
    from tests.test_verification_eligibility import approved_clinic_with_doctor
    clinic, doctor_id = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn)
    r = await client.post("/api/v1/members/me/staff-invites", json=_invite(doctor_id, "9000041393"), headers=H(clinic))
    assert r.status_code == 201
    assert (await client.post("/api/v1/public/invites/complete",
                              json={"token": await latest_token('+919000041393'), "data": {"accept": True}})).status_code == 200
    assert (await owner_conn.execute(text(
        "SELECT count(*) FROM audit_events WHERE action = 'doctor.login_relinked'"))).scalar_one() == 0
