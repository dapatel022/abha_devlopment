"""Plan 02 review round 3 (final, 2026-11-25): one regression test per finding. Flows reuse the reviewers' probes
(r3data P9/P10, r3sec P1/P2/P3)."""

import asyncio
import importlib.util
import pathlib
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import text

from tests.test_joining import CLINIC_JOIN, invite_lab, latest_token
from tests.test_people import B, latest_message_body, make_user, sign_in
from tests.test_plan02_round1 import approved
from tests.test_plan02_round2 import approved_app_with_contact, claim_token
from tests.test_profiles import DOCTOR
from tests.test_verification_eligibility import CE_EVIDENCE, approved_clinic_with_doctor, decide

OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:test"}  # noqa: E731
H = lambda k: {"X-API-Key": k.raw}  # noqa: E731


async def _audits(owner_conn, action):
    return list((await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = :a ORDER BY occurred_at"), {"a": action})).scalars())


# =========================================================================== R3-1 concurrent link-me
async def test_concurrent_link_me_on_two_doctors_is_200_and_409(client, make_member_key, owner_conn):
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    for i in range(4):
        d1 = (await client.post("/api/v1/members/me/doctors", json={**DOCTOR, "registration_number": f"A/{i}"},
                                headers=H(clinic))).json()
        d2 = (await client.post("/api/v1/members/me/doctors", json={**DOCTOR, "registration_number": f"B/{i}"},
                                headers=H(clinic))).json()
        phone = f"90000402{i:02d}"
        await make_user(clinic.member_id, role="CLINIC_ADMIN", phone="+91" + phone)
        tok = (await sign_in(client, phone, "+91" + phone))["session_token"]
        rs = await asyncio.gather(client.post(f"/api/v1/members/me/doctors/{d1['id']}/link-me", headers=B(tok)),
                                  client.post(f"/api/v1/members/me/doctors/{d2['id']}/link-me", headers=B(tok)))
        assert sorted(r.status_code for r in rs) == [200, 409], [r.text for r in rs]
        assert {r.json()["detail"]["code"] for r in rs if r.status_code == 409} == {"ALREADY_LINKED"}


# =========================================================================== R3-2 key cooling-off after contact change
async def _operator_chain(client, operator_key, owner_conn):
    """Probe P1: contact change to a number the operator holds → confirm → re-approve."""
    member_id = await approved_app_with_contact(client, operator_key, "9000041001")
    await client.post(f"/api/v1/admin/members/{member_id}/contact-change",
                      json={"channel": "SMS", "destination": "9000041002"}, headers=OP(operator_key))
    assert (await client.post("/api/v1/public/invites/complete",
                              json={"token": await latest_token('+919000041002'), "data": {"confirm": True}})).status_code == 200
    ev = (await client.post(f"/api/v1/admin/members/{member_id}/evidence",
                            json={**CE_EVIDENCE, "kind": "COMPANY_REGISTRATION"}, headers=OP(operator_key))).json()
    assert (await decide(client, operator_key, member_id, evidence_ids=[ev["id"]])).status_code == 200
    return member_id


async def test_no_key_claim_within_the_cooling_off_after_a_contact_change(client, operator_key, owner_conn):
    member_id = await _operator_chain(client, operator_key, owner_conn)
    r = await client.post(f"/api/v1/admin/members/{member_id}/api-keys", json={"name": "x"}, headers=OP(operator_key))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "CONTACT_RECENTLY_CHANGED"
    notice = await latest_message_body("+919000041001")
    assert "was changed" in notice and "72 hours" in notice and "oni_" not in notice


async def test_a_claim_link_issued_before_the_change_cannot_be_used_in_the_window(client, operator_key, owner_conn):
    member_id = await _operator_chain(client, operator_key, owner_conn)
    await owner_conn.execute(text("UPDATE members SET contact_changed_at = now() - interval '73 hours' WHERE id = :i"),
                             {"i": member_id})
    claim = await claim_token(client, operator_key, member_id, "9000041002")
    await owner_conn.execute(text("UPDATE members SET contact_changed_at = now() WHERE id = :i"), {"i": member_id})
    assert (await client.post("/api/v1/public/api-key-claims/collect", json={"token": claim, "claim": True})).status_code == 404


async def test_key_claim_allowed_after_the_cooling_off(client, operator_key, owner_conn):
    member_id = await _operator_chain(client, operator_key, owner_conn)
    await owner_conn.execute(text("UPDATE members SET contact_changed_at = now() - interval '73 hours' WHERE id = :i"),
                             {"i": member_id})
    claim = await claim_token(client, operator_key, member_id, "9000041002")
    assert (await client.post("/api/v1/public/api-key-claims/collect", json={"token": claim, "claim": True})).status_code == 201


async def test_self_service_keys_wait_out_the_cooling_off(client, make_member_key, owner_conn):
    lab = await approved(make_member_key, owner_conn, "LAB", "Lab – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET channel_confirmed_at = now(), contact_changed_at = now() "
                                  "WHERE id = :id"), {"id": lab.member_id})
    await make_user(lab.member_id, role="LAB_ADMIN", phone="+919000041101")
    admin = (await sign_in(client, "9000041101", "+919000041101"))["session_token"]
    r = await client.post("/api/v1/members/me/api-keys", json={"name": "k"}, headers=B(admin))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "CONTACT_RECENTLY_CHANGED"


async def test_self_service_key_rechecks_standing_after_locking(make_member_key, owner_conn):
    """The caller was resolved before a suspension landed: the locked row decides."""
    from app.auth.deps import Caller
    from app.auth.models import KeyRole
    from app.db import SessionLocal
    from app.errors import ApiError
    from app.members.models import MemberKind
    from app.members.service import issue_own_key
    lab = await approved(make_member_key, owner_conn, "LAB", "Lab – TEST ONLY")
    user_id, mid = await make_user(lab.member_id, role="LAB_ADMIN", phone="+919000041201")
    await owner_conn.execute(text("UPDATE members SET channel_confirmed_at = now(), suspended_at = now(), "
                                  "suspension_reason = 'COMPLAINT' WHERE id = :id"), {"id": lab.member_id})
    caller = Caller(key_id=None, role=KeyRole.MEMBER, member_id=lab.member_id, member_kind=MemberKind.LAB,
                    verification_status=None, actor_user_id=str(user_id), user_id=user_id, membership_id=mid,
                    user_role="LAB_ADMIN")
    async with SessionLocal() as s:
        with pytest.raises(ApiError) as e:
            await issue_own_key(s, caller, "k")
    assert e.value.code == "MEMBER_SUSPENDED"


# =========================================================================== R3-3 doctor identity
async def _clinic_with_real_doctor_login(client, operator_key, make_member_key, owner_conn):
    clinic, doctor_id = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn)
    await client.post("/api/v1/members/me/staff-invites", json={
        "role": "DOCTOR", "full_name": "Dr. Test Rao", "phone": "9000041301", "doctor_id": doctor_id}, headers=H(clinic))
    assert (await client.post("/api/v1/public/invites/complete",
                              json={"token": await latest_token('+919000041301'), "data": {"accept": True}})).status_code == 200
    await make_user(clinic.member_id, role="CLINIC_ADMIN", phone="+919000041302", full_name="Admin Person")
    admin = (await sign_in(client, "9000041302", "+919000041302"))["session_token"]
    return clinic, doctor_id, admin


async def test_admin_cannot_take_over_a_doctor_identity(client, operator_key, make_member_key, owner_conn):
    _clinic, doctor_id, admin = await _clinic_with_real_doctor_login(client, operator_key, make_member_key, owner_conn)
    assert (await client.post(f"/api/v1/members/me/doctors/{doctor_id}/unlink", headers=B(admin))).status_code == 200
    r = await client.post(f"/api/v1/members/me/doctors/{doctor_id}/link-me", headers=B(admin))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "DOCTOR_PREVIOUSLY_LINKED"


async def test_a_previously_linked_doctor_is_relinked_by_a_doctor_invite(client, operator_key, make_member_key,
                                                                         owner_conn):
    clinic, doctor_id, admin = await _clinic_with_real_doctor_login(client, operator_key, make_member_key, owner_conn)
    await client.post(f"/api/v1/admin/members/{clinic.member_id}/doctors/{doctor_id}/unlink", headers=OP(operator_key))
    # Plan02-followup (2026-11-25): only to the SAME phone as the doctor's previous login; another phone needs
    # the operator (tests/test_plan02_followup_relink.py).
    r = await client.post("/api/v1/members/me/staff-invites", json={
        "role": "DOCTOR", "full_name": "Dr. Test Rao", "phone": "9000041301", "doctor_id": doctor_id}, headers=B(admin))
    assert r.status_code == 201
    assert (await client.post("/api/v1/public/invites/complete",
                              json={"token": await latest_token('+919000041301'), "data": {"accept": True}})).status_code == 200
    assert (await owner_conn.execute(text("SELECT user_id IS NOT NULL FROM doctors WHERE id = :d"),
                                     {"d": doctor_id})).scalar_one() is True


async def test_every_link_and_unlink_is_audited(client, operator_key, make_member_key, owner_conn):
    # join (proven phone) → JOIN
    await invite_lab(client, operator_key, phone="9000041401", kind="CLINIC", name="Solo Clinic")
    await client.post("/api/v1/public/invites/complete", json={"token": await latest_token('+919000041401'), "data": {
        **CLINIC_JOIN, "legal_name": "Solo Clinic – TEST ONLY",
        "admin": {"full_name": "Dr. Test Rao", "phone": "9000041401", "doctor_index": 0}}})
    # held, then accepted → ACCEPT
    await invite_lab(client, operator_key, phone="9000041402", kind="CLINIC", name="Held Clinic")
    await client.post("/api/v1/public/invites/complete", json={"token": await latest_token('+919000041402'), "data": {
        **CLINIC_JOIN, "legal_name": "Held Clinic – TEST ONLY",
        "admin": {"full_name": "Dr. Test Rao", "phone": "9000041403", "doctor_index": 0}}})
    s = await sign_in(client, "9000041403", "+919000041403")
    await client.post(f"/api/v1/auth/pending-memberships/{s['pending_memberships'][0]['id']}/accept",
                      headers=B(s["session_token"]))
    # staff invite → STAFF_INVITE; unlink → admin; membership revoke → unlinks with an audit
    clinic, doctor_id, admin = await _clinic_with_real_doctor_login(client, operator_key, make_member_key, owner_conn)
    d2 = (await client.post("/api/v1/members/me/doctors", json={**DOCTOR, "registration_number": "S/9"},
                            headers=H(clinic))).json()["id"]
    assert (await client.post(f"/api/v1/members/me/doctors/{d2}/link-me", headers=B(admin))).status_code == 200
    staff_mid = (await owner_conn.execute(text(
        "SELECT m.id FROM memberships m JOIN doctors d ON d.user_id = m.user_id AND d.member_id = m.member_id "
        "WHERE d.id = :d"), {"d": doctor_id})).scalar_one()
    assert (await client.post(f"/api/v1/members/me/memberships/{staff_mid}/revoke",
                              headers=H(clinic))).status_code == 200
    linked = sorted(d["via"] for d in await _audits(owner_conn, "doctor.login_linked"))
    assert linked == ["ACCEPT", "JOIN", "SELF", "STAFF_INVITE"]
    unlinked = [d["via"] for d in await _audits(owner_conn, "doctor.login_unlinked")]
    assert unlinked == ["MEMBERSHIP_REVOKED"]


# =========================================================================== R3-4 webhook host normalisation
@pytest.mark.parametrize("url", [
    "https://127。0。0。1/hook", "https://１２７.0.0.1/x", "https://[64:ff9b::a9fe:a9fe]/x", "https://[::127.0.0.1]/x",
    "https://[::ffff:127.0.0.1]/x", "https://[2002:7f00:1::1]/x", "https://[64:ff9b:1::1]/x", "https://a..b/x",
    "https://[fd00::1]/x", "https://169.254.169.254/x",
])
def test_webhook_unicode_and_embedded_ipv4_forms_are_refused(monkeypatch, url):
    from pydantic import ValidationError

    from app.config import get_settings
    from app.members.profile import ProfileUpdate
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "staging")
    with pytest.raises(ValidationError):
        ProfileUpdate(webhook_url=url)


@pytest.mark.parametrize("url", ["https://face1.be/hooks", "https://bücher.de/x", "https://[2606:4700::1111]/x"])
def test_webhook_real_names_and_global_addresses_are_allowed(monkeypatch, url):
    from app.config import get_settings
    from app.members.profile import ProfileUpdate
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "staging")
    assert ProfileUpdate(webhook_url=url).webhook_url == url


# =========================================================================== R3-5 reissue with an admin present
async def test_no_new_join_link_while_an_admin_exists_even_if_incomplete(client, operator_key, owner_conn):
    invited = await invite_lab(client, operator_key, phone="9000041501", kind="CLINIC", name="Gap Clinic")
    await client.post("/api/v1/public/invites/complete", json={"token": await latest_token('+919000041501'), "data": {
        **CLINIC_JOIN, "legal_name": "Gap Clinic – TEST ONLY", "admin": {"full_name": "Ravi Test", "phone": "9000041501"}}})
    s = await sign_in(client, "9000041501", "+919000041501")
    doctor_id = (await owner_conn.execute(text("SELECT id FROM doctors WHERE member_id = :m"),
                                          {"m": invited["member_id"]})).scalar_one()
    assert (await client.post(f"/api/v1/members/me/doctors/{doctor_id}/deactivate",
                              headers=B(s["session_token"]))).status_code == 200  # profile now "incomplete"
    r = await client.post(f"/api/v1/admin/members/{invited['member_id']}/reissue-invite", headers=OP(operator_key))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "CHANNEL_ALREADY_CONFIRMED"


# =========================================================================== R3-6 who may unlink
@pytest.mark.parametrize("role,expected", [("CLINIC_STAFF", 403), ("DOCTOR", 403), ("CLINIC_ADMIN", 200)])
async def test_unlink_is_for_admins_only(client, operator_key, make_member_key, owner_conn, role, expected):
    clinic, doctor_id = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn)
    other = (await client.post("/api/v1/members/me/doctors", json={**DOCTOR, "registration_number": "U/1"},
                               headers=H(clinic))).json()["id"]
    user_id, _ = await make_user(clinic.member_id, role=role, phone="+919000041601")
    await owner_conn.execute(text("UPDATE doctors SET user_id = :u, first_login_linked_at = now() WHERE id = :d"),
                             {"u": user_id, "d": doctor_id if role == "DOCTOR" else other})
    tok = (await sign_in(client, "9000041601", "+919000041601"))["session_token"]
    r = await client.post(f"/api/v1/members/me/doctors/{doctor_id}/unlink", headers=B(tok))
    assert r.status_code == expected, r.text


# =========================================================================== minors
async def _held_join(client, operator_key, phone_member, phone_admin, name):
    invited = await invite_lab(client, operator_key, phone=phone_member, kind="CLINIC", name=name)
    await client.post("/api/v1/public/invites/complete", json={"token": await latest_token('+91' + phone_member), "data": {
        **CLINIC_JOIN, "legal_name": f"{name} – TEST ONLY",
        "admin": {"full_name": "Dr. Test Rao", "phone": phone_admin, "doctor_index": 0},
        "doctors": [CLINIC_JOIN["doctors"][0], {**CLINIC_JOIN["doctors"][0], "registration_number": "X/2"}]}})
    s = await sign_in(client, phone_admin, "+91" + phone_admin)
    return invited["member_id"], s


@pytest.mark.parametrize("obstacle,reason", [("linked_elsewhere", "ALREADY_LINKED"),
                                             ("deactivated", "DOCTOR_INACTIVE"),
                                             ("previously_linked", "DOCTOR_PREVIOUSLY_LINKED")])
async def test_accept_still_activates_when_the_held_doctor_cannot_be_linked(client, operator_key, owner_conn,
                                                                            obstacle, reason):
    member_id, s = await _held_join(client, operator_key, "9000041701", "9000041702", "Held Clinic")
    held = (await owner_conn.execute(text("SELECT pending_doctor_id FROM memberships WHERE member_id = :m"),
                                     {"m": member_id})).scalar_one()
    if obstacle == "linked_elsewhere":
        await owner_conn.execute(text("UPDATE doctors SET user_id = :u, first_login_linked_at = now() "
                                      "WHERE member_id = :m AND registration_number = 'X/2'"),
                                 {"u": s["user"]["id"], "m": member_id})
    elif obstacle == "deactivated":
        await owner_conn.execute(text("UPDATE doctors SET is_active = false WHERE id = :d"), {"d": held})
    else:
        await owner_conn.execute(text("UPDATE doctors SET first_login_linked_at = now() WHERE id = :d"), {"d": held})
    pid = s["pending_memberships"][0]["id"]
    r = await client.post(f"/api/v1/auth/pending-memberships/{pid}/accept", headers=B(s["session_token"]))
    assert r.status_code == 200, r.text
    row = (await owner_conn.execute(text("SELECT m.activated_at IS NOT NULL, d.user_id IS NULL FROM memberships m, "
                                         "doctors d WHERE m.id = :p AND d.id = :d"), {"p": pid, "d": held})).one()
    assert tuple(row) == (True, True)
    assert [d["reason"] for d in await _audits(owner_conn, "doctor.login_link_skipped")] == [reason]


@pytest.mark.parametrize("action", ["unlink", "deactivate"])
async def test_unlink_and_deactivate_withdraw_a_held_doctor_link(client, operator_key, owner_conn, action):
    member_id, _ = await _held_join(client, operator_key, "9000041801", "9000041802", "Withdraw Clinic")
    held = (await owner_conn.execute(text("SELECT pending_doctor_id FROM memberships WHERE member_id = :m"),
                                     {"m": member_id})).scalar_one()
    path = (f"/api/v1/admin/members/{member_id}/doctors/{held}/unlink" if action == "unlink"
            else f"/api/v1/admin/members/{member_id}/doctors/{held}/deactivate")
    assert (await client.post(path, headers=OP(operator_key))).status_code == 200
    assert (await owner_conn.execute(text("SELECT pending_doctor_id FROM memberships WHERE member_id = :m"),
                                     {"m": member_id})).scalar_one() is None


async def test_migration_0019_names_duplicate_doctor_links(owner_conn):
    path = pathlib.Path(__file__).parent.parent / "alembic" / "versions" / "0019_review_round2.py"
    spec = importlib.util.spec_from_file_location("m0019", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    await owner_conn.execute(text("CREATE TEMP TABLE dup_doctors (member_id uuid, user_id uuid)"))
    m, u = uuid.uuid4(), uuid.uuid4()
    await owner_conn.execute(text("INSERT INTO dup_doctors VALUES (:m, :u), (:m, :u), (:m, NULL), (:m, NULL)"),
                             {"m": m, "u": u})
    found = await owner_conn.run_sync(lambda c: module.duplicate_doctor_links(c, "dup_doctors"))
    assert found == 1
    with pytest.raises(RuntimeError, match="unlink"):
        await owner_conn.run_sync(lambda c: module.refuse_duplicate_doctor_links(c, "dup_doctors"))


_ = timedelta


async def test_a_doctor_login_always_carries_its_first_link_time(make_member_key, owner_conn):
    """R3-3 must not rest on every writer remembering the field: the database refuses a login without it."""
    from sqlalchemy.exc import IntegrityError
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    user_id, _ = await make_user(clinic.member_id, role="DOCTOR", phone="+919000041901")
    with pytest.raises(IntegrityError, match="ck_doctors_login_has_first_link"):
        await owner_conn.execute(text(
            "INSERT INTO doctors (member_id, full_name, council, registration_number, user_id) "
            "VALUES (:m, 'Dr. Test Rao', 'SMC-MH', 'R/1', :u)"), {"m": clinic.member_id, "u": user_id})


@pytest.mark.parametrize("webhook", ["https://metadata.google.internal/x", "https://printer.local/x",
                                     "https://router.home.arpa/x"])
def test_webhook_reserved_internal_names_are_refused(monkeypatch, webhook):
    from pydantic import ValidationError

    from app.config import get_settings
    from app.members.profile import ProfileUpdate
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "staging")
    with pytest.raises(ValidationError):
        ProfileUpdate(webhook_url=webhook)


async def test_outbox_due_time_comes_from_the_database_clock():
    """The worker asks "available_at <= now()" on the DATABASE clock, so the due time must be stamped by the same
    clock. A Python-clock stamp is "in the future" whenever the database VM's clock trails the host's: a one-shot
    run_once then finds nothing (the flaky sign-in failures of 2026-11-25, NB-009)."""
    from app.db import SessionLocal
    from app.outbox.models import OutboxEvent
    from app.outbox.service import enqueue
    async with SessionLocal() as s:
        event = await enqueue(s, event_type="member.created", payload={"member_id": uuid.uuid4(), "kind": "LAB"})
        same = (await s.execute(text("SELECT available_at = now() FROM outbox_events WHERE id = :i"),
                                {"i": event.id})).scalar_one()
        await s.rollback()
    assert same is True
    _ = OutboxEvent
