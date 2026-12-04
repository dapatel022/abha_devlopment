"""Plan 02 review round 1 (3 independent reviewers, 2026-11-24): one regression test per finding.

IDs: S-* security reviewer, D-* data/reliability reviewer, V-* spec/vision reviewer.
"""

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.test_joining import LAB_JOIN, invite_lab, latest_token
from tests.test_people import B, latest_message_body, make_user, sign_in

BACKEND = Path(__file__).resolve().parents[1]
OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:test"}  # noqa: E731
H = lambda k: {"X-API-Key": k.raw}  # noqa: E731
VICTIM, VICTIM_TYPED = "+919000007001", "9000007001"
ATTACKER_EMAIL = "attacker@evil-mail.test"


async def run_worker():
    import app.outbox.handlers  # noqa: F401
    from app.outbox.worker import run_once
    await run_once()


async def message_count(owner_conn, to_email=None):
    if to_email is None:
        return (await owner_conn.execute(text("SELECT count(*) FROM outgoing_messages"))).scalar_one()
    from app.security import contacts
    return (await owner_conn.execute(text(
        "SELECT count(*) FROM outgoing_messages WHERE destination_digest = ANY(:d)"),
        {"d": contacts.email_digests(ATTACKER_EMAIL)})).scalar_one()


async def approved(make_member_key, owner_conn, kind, name):
    key = await make_member_key(kind, name)
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED' WHERE id = :id"),
                             {"id": key.member_id})
    return key


# =========================================================================== S-C1 account pre-takeover
async def _attacker_joins_naming_the_victim(client, operator_key):
    await invite_lab(client, operator_key, phone="9000007100", name="Attacker Lab")
    token = await latest_token("+919000007100")
    r = await client.post("/api/v1/public/invites/complete", json={"token": token, "data": {
        **LAB_JOIN, "legal_name": "Attacker Lab – TEST ONLY",
        "admin": {"full_name": "Victim Person", "phone": VICTIM_TYPED, "email": ATTACKER_EMAIL}}})
    assert r.status_code == 200, r.text


async def _attacker_tries_email_sign_in(client, owner_conn):
    r = await client.post("/api/v1/auth/otp/request", json={"email": ATTACKER_EMAIL})
    assert r.status_code == 202
    await run_worker()
    assert await message_count(owner_conn, ATTACKER_EMAIL) == 0      # no code is ever sent there
    for code in ("000000", "123456"):
        v = await client.post("/api/v1/auth/otp/verify", json={"challenge_id": r.json()["challenge_id"],
                                                               "code": code})
        assert v.status_code == 401


async def test_unconfirmed_email_never_signs_in_even_after_victim_gets_real_memberships(
        client, operator_key, make_member_key, owner_conn):
    await _attacker_joins_naming_the_victim(client, operator_key)
    # the join named a phone the link did not prove: that membership awaits the person's own sign-in
    pending = (await owner_conn.execute(text(
        "SELECT activated_at FROM memberships m JOIN users u ON u.id = m.user_id WHERE u.phone_mask = '******7001'")))\
        .scalar_one()
    assert pending is None
    # later the victim is genuinely invited as a DOCTOR by a real clinic and accepts
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Real Clinic – TEST ONLY")
    doctor = (await client.post("/api/v1/members/me/doctors", json={
        "full_name": "Dr. Victim", "council": "SMC-MH", "registration_number": "V/1"}, headers=H(clinic))).json()
    r = await client.post("/api/v1/members/me/staff-invites", json={
        "role": "DOCTOR", "full_name": "Dr. Victim", "phone": VICTIM_TYPED, "doctor_id": doctor["id"]},
        headers=H(clinic))
    assert r.status_code == 201
    accept = await client.post("/api/v1/public/invites/complete", json={"token": await latest_token(VICTIM), "data": {"accept": True}})
    assert accept.status_code == 200
    await _attacker_tries_email_sign_in(client, owner_conn)
    # the victim, by phone, gets in: the real DOCTOR membership is usable; the attacker-made one only
    # waits for the victim's explicit choice (review round 1 follow-up)
    session = await sign_in(client, VICTIM_TYPED, VICTIM)
    assert [m["role"] for m in session["memberships"]] == ["DOCTOR"]
    assert [m["role"] for m in session["pending_memberships"]] == ["LAB_ADMIN"]


async def test_operator_user_variant_cannot_be_taken_over(client, operator_key, owner_conn):
    await _attacker_joins_naming_the_victim(client, operator_key)
    result = subprocess.run([sys.executable, "-m", "app.cli", "create-operator-user", "--full-name", "Victim",
                             "--phone", VICTIM_TYPED, "--actor", "ops:test"], cwd=str(BACKEND),
                            env=dict(os.environ), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    await _attacker_tries_email_sign_in(client, owner_conn)
    active = (await owner_conn.execute(text(
        "SELECT activated_at FROM memberships WHERE role = 'OPERATOR'"))).scalar_one()
    assert active is None  # the CLI did not prove the phone either


async def test_ensure_user_never_attaches_an_email_to_an_existing_person(client, owner_conn, member_key):
    await make_user(member_key.member_id, phone=VICTIM)
    from app.audit.service import Actor
    from app.db import SessionLocal
    from app.people.service import ensure_user
    async with SessionLocal() as s:
        _user, created = await ensure_user(s, Actor("CLI", "ops:test"), full_name="X", phone=VICTIM,
                                          email=ATTACKER_EMAIL)
        await s.commit()
    assert created is False
    assert (await owner_conn.execute(text("SELECT email_digest FROM users"))).scalar_one() is None


# =========================================================================== email confirmation + email OTP (V-I8)
async def test_email_sign_in_end_to_end_after_confirmation(client, member_key, owner_conn):
    await make_user(member_key.member_id, phone="+919000007200")
    session = (await sign_in(client, "9000007200", "+919000007200"))["session_token"]
    r = await client.post("/api/v1/auth/email/confirmation-request", json={"email": "Asha@Clinic-Mail.test"},
                          headers=B(session))
    assert r.status_code == 202, r.text
    code = await _latest_code("asha@clinic-mail.test")
    bad = await client.post("/api/v1/auth/email/confirm", json={"challenge_id": r.json()["challenge_id"],
                                                                 "code": "000000" if code != "000000" else "111111"},
                            headers=B(session))
    assert bad.status_code == 401
    ok = await client.post("/api/v1/auth/email/confirm", json={"challenge_id": r.json()["challenge_id"],
                                                               "code": code}, headers=B(session))
    assert ok.status_code == 200 and ok.json() == {"email_mask": "a***@clinic-mail.test", "confirmed": True}
    await client.post("/api/v1/auth/sign-out", headers=B(session))
    # now sign in by EMAIL OTP through the public API
    req = await client.post("/api/v1/auth/otp/request", json={"email": "asha@clinic-mail.test"})
    assert req.status_code == 202
    email_code = await _latest_code("asha@clinic-mail.test")
    v = await client.post("/api/v1/auth/otp/verify", json={"challenge_id": req.json()["challenge_id"],
                                                           "code": email_code})
    assert v.status_code == 200
    me = await client.get("/api/v1/members/me", headers=B(v.json()["session_token"]))
    assert me.status_code == 200 and me.json()["id"] == str(member_key.member_id)
    stored = (await owner_conn.execute(text("SELECT email_confirmed_at, email_mask FROM users"))).one()
    assert stored.email_confirmed_at and stored.email_mask == "a***@clinic-mail.test"


async def _latest_code(destination):
    import re
    return re.search(r"\b(\d{6})\b", await latest_message_body(destination)).group(1)


async def test_confirming_an_email_someone_else_confirmed_is_refused(client, make_member_key, owner_conn):
    a = await make_member_key("LAB", "Lab A – TEST ONLY")
    b = await make_member_key("LAB", "Lab B – TEST ONLY")
    await make_user(a.member_id, phone="+919000007301", full_name="Person A")
    await make_user(b.member_id, phone="+919000007302", full_name="Person B")
    for phone in ("9000007301", "9000007302"):
        token = (await sign_in(client, phone, "+91" + phone))["session_token"]
        r = await client.post("/api/v1/auth/email/confirmation-request", json={"email": "shared@mail.test"},
                              headers=B(token))
        code = await _latest_code("shared@mail.test")
        confirm = await client.post("/api/v1/auth/email/confirm", json={"challenge_id": r.json()["challenge_id"],
                                                                         "code": code}, headers=B(token))
        if phone.endswith("301"):
            assert confirm.status_code == 200
        else:
            assert confirm.status_code == 409 and confirm.json()["detail"]["code"] == "EMAIL_IN_USE"


# =========================================================================== S-I1 / D-I1
async def test_join_with_admin_email_already_used_is_not_500_and_reveals_nothing(client, operator_key, owner_conn):
    answers = []
    for i, phone in enumerate(("9000007401", "9000007402")):
        await invite_lab(client, operator_key, phone=phone, name=f"Email Lab {i}")
        token = await latest_token("+91" + phone)
        r = await client.post("/api/v1/public/invites/complete", json={"token": token, "data": {
            **LAB_JOIN, "legal_name": f"Email Lab {i} – TEST ONLY",
            "admin": {"full_name": f"Admin {i}", "phone": f"900000750{i}", "email": "same@lab-mail.test"}}})
        assert r.status_code == 200, r.text
        answers.append({k: v for k, v in r.json().items() if k != "member_id"})
    assert answers[0] == answers[1]


# =========================================================================== S-I2 idempotency per membership
async def test_idempotency_is_scoped_per_membership(client, make_member_key, owner_conn):
    a = await approved(make_member_key, owner_conn, "CLINIC", "Clinic A – TEST ONLY")
    b = await approved(make_member_key, owner_conn, "CLINIC", "Clinic B – TEST ONLY")
    _, ma = await make_user(a.member_id, role="CLINIC_ADMIN")
    _, mb = await make_user(b.member_id, role="CLINIC_ADMIN")
    token = (await sign_in(client))["session_token"]
    body = {"full_name": "Dr. Same", "council": "NMC", "registration_number": "S/1"}
    first = await client.post("/api/v1/members/me/doctors", json=body,
                              headers={**B(token, ma), "Idempotency-Key": "same-key-001"})
    second = await client.post("/api/v1/members/me/doctors", json=body,
                               headers={**B(token, mb), "Idempotency-Key": "same-key-001"})
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] != second.json()["id"]
    owners = set((await owner_conn.execute(text("SELECT member_id FROM doctors"))).scalars())
    assert owners == {a.member_id, b.member_id}


# =========================================================================== OTP expiry starts when issued
async def test_otp_expiry_starts_when_the_worker_issues_the_code(client, member_key, owner_conn):
    await make_user(member_key.member_id)
    await client.post("/api/v1/auth/otp/request", json={"phone": "9000000101"})
    await owner_conn.execute(text("UPDATE otp_challenges SET created_at = now() - interval '4 minutes', "
                                  "expires_at = now() + interval '1 minute'"))
    await run_worker()
    left = (await owner_conn.execute(text("SELECT extract(epoch FROM expires_at - now()) FROM otp_challenges")))\
        .scalar_one()
    assert 290 <= left <= 300


# =========================================================================== global default-deny on writes
async def test_every_write_route_in_the_app_denies_staff_sessions_by_default(client, make_member_key, owner_conn):
    from app.auth.deps import write_roles_of
    lab = await approved(make_member_key, owner_conn, "LAB", "Lab – TEST ONLY")
    await make_user(lab.member_id, role="LAB_STAFF")
    token = (await sign_in(client))["session_token"]
    routes = []
    for entry in client._transport.app.routes:
        routes.extend(getattr(getattr(entry, "original_router", None), "routes", None) or [entry])
    checked = 0
    for route in routes:
        path = getattr(route, "path", "")
        for method in sorted(set(getattr(route, "methods", None) or ()) - {"GET", "HEAD", "OPTIONS"}):
            if "LAB_STAFF" in write_roles_of(route.endpoint):
                continue  # explicitly open to every role (public, sign-in, sign-out)
            url = path
            for param in ("member_id", "membership_id", "authorisation_id", "invite_id", "key_id", "doctor_id"):
                url = url.replace("{" + param + "}", str(uuid.uuid4()))
            url = url.replace("{token}", "oni_" + "x" * 43)
            r = await client.request(method, url, json={}, headers=B(token))
            assert r.status_code == 403 and r.json()["detail"]["code"] == "ROLE_NOT_ALLOWED", (method, path, r.text)
            checked += 1
    assert checked >= 20


async def test_public_and_sign_in_routes_still_work_with_a_stray_session(client, make_member_key, owner_conn):
    lab = await approved(make_member_key, owner_conn, "LAB", "Lab – TEST ONLY")
    await make_user(lab.member_id, role="LAB_STAFF")
    token = (await sign_in(client))["session_token"]
    assert (await client.post("/api/v1/auth/sign-out", headers=B(token))).status_code == 200


# =========================================================================== test database guard
def test_a_second_test_session_is_refused_while_one_runs():
    env = {k: v for k, v in os.environ.items() if k not in ("MIGRATION_DATABASE_URL", "DATABASE_URL", "ENVIRONMENT")}
    result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                             "tests/test_settings_and_health.py::test_health_returns_ok"],
                            cwd=str(BACKEND), env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode != 0 and "another test session" in (result.stdout + result.stderr)


# =========================================================================== batch 2: members
from tests.test_profiles import CLINIC_PROFILE, DOCTOR, LAB_PROFILE  # noqa: E402
from tests.test_status_split import _probe  # noqa: E402
from tests.test_verification_eligibility import (  # noqa: E402
    CE_EVIDENCE,
    approved_clinic_with_doctor,
    complete_lab,
    decide,
    eligibility,
    receivable_lab,
    sendable,
    version,
)


async def test_reverification_keeps_existing_work_but_stops_new_business(client, operator_key, make_member_key,
                                                                         owner_conn):
    """V-C1: a lab fixing a typo can still report results for accepted orders (R-01)."""
    client._transport.app.include_router(_probe)
    lab = await receivable_lab(client, make_member_key, owner_conn, operator_key)
    moved = {**LAB_PROFILE["address"], "line1": "13 Karve Road"}
    assert (await client.patch("/api/v1/members/me", json={"address": moved}, headers=H(lab))).status_code == 200
    assert (await client.get("/_probe/existing-work", headers=H(lab))).status_code == 200
    r = await client.get("/_probe/new-business", headers=H(lab))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBER_REVERIFICATION_REQUIRED"
    assert await eligibility(client, lab) == {"can_receive_orders": False, "can_send_orders": None,
                                              "reasons": ["REVERIFICATION_REQUIRED"]}
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.members.eligibility import lab_can_receive_clause
    from app.members.models import Member
    async with SessionLocal() as s:
        assert (await s.execute(select(Member.id).where(lab_can_receive_clause()))).scalars().all() == []
    evidence = (await client.post("/api/v1/members/me/evidence", json=CE_EVIDENCE, headers=H(lab))).json()
    assert (await decide(client, operator_key, lab.member_id, evidence_ids=[evidence["id"]])).status_code == 200
    assert (await eligibility(client, lab))["can_receive_orders"] is True


async def test_location_and_pincode_are_identity(client, operator_key, make_member_key, owner_conn):
    """V-I1: location decides list order (§5), so it needs the operator again."""
    lab = await receivable_lab(client, make_member_key, owner_conn, operator_key)
    r = await client.patch("/api/v1/members/me", json={"location": {"latitude": 18.6, "longitude": 73.9}},
                           headers=H(lab))
    assert r.json()["reverification_fields"] == ["location"]
    from tests.test_profiles import LAB_PROFILE
    r = await client.patch("/api/v1/members/me", json={"address": {**LAB_PROFILE["address"], "pincode": "411005"}},
                           headers=H(lab))
    assert r.json()["reverification_fields"] == ["location", "pincode"]  # review round 2: pincode covered too


async def test_pending_webhook_is_applied_only_by_operator_approval(client, operator_key, make_member_key,
                                                                    owner_conn):
    app = await make_member_key("APP", "Test EHR – TEST ONLY")
    await client.patch("/api/v1/members/me", json={"app_kind": "EHR", "webhook_url": "https://ehr.test/old"},
                       headers=H(app))
    evidence = (await client.post(f"/api/v1/admin/members/{app.member_id}/evidence", json={
        **CE_EVIDENCE, "kind": "COMPANY_REGISTRATION"}, headers=OP(operator_key))).json()
    assert (await decide(client, operator_key, app.member_id, evidence_ids=[evidence["id"]])).status_code == 200
    await client.patch("/api/v1/members/me", json={"webhook_url": "https://ehr.test/new"}, headers=H(app))
    view = (await client.get(f"/api/v1/admin/members/{app.member_id}", headers=OP(operator_key))).json()
    assert view["profile"]["webhook_url"] == "https://ehr.test/old"
    assert view["profile"]["pending_webhook_url"] == "https://ehr.test/new"
    assert (await decide(client, operator_key, app.member_id, evidence_ids=[evidence["id"]])).status_code == 200
    me = (await client.get("/api/v1/members/me", headers=H(app))).json()
    assert me["webhook_url"] == "https://ehr.test/new" and me["pending_webhook_url"] is None


async def test_reject_is_only_for_pending_members(client, operator_key, make_member_key, owner_conn):
    lab = await receivable_lab(client, make_member_key, owner_conn, operator_key)
    r = await decide(client, operator_key, lab.member_id, decision="REJECT", note="Changed our mind")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "REJECT_ONLY_PENDING"


async def test_approve_refuses_if_profile_changed_since_viewed(client, operator_key, make_member_key, owner_conn):
    """D-I4: the operator approves exactly what it saw."""
    lab, evidence_id = await complete_lab(client, make_member_key, owner_conn)
    seen = await version(client, operator_key, lab.member_id)
    await client.patch("/api/v1/members/me", json={"ce_registration": {"number": "MH/CE/9999", "state": "MH"}},
                       headers=H(lab))
    r = await decide(client, operator_key, lab.member_id, evidence_ids=[evidence_id], profile_version=seen)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PROFILE_CHANGED"
    r = await decide(client, operator_key, lab.member_id, evidence_ids=[evidence_id])
    assert r.status_code == 200


async def test_doctor_decision_also_checks_the_version(client, operator_key, make_member_key, owner_conn):
    clinic = await make_member_key("CLINIC", "Clinic – TEST ONLY")
    doctor = (await client.post("/api/v1/members/me/doctors", json=DOCTOR, headers=H(clinic))).json()
    lookup = (await client.post(f"/api/v1/admin/members/{clinic.member_id}/evidence", json={
        "kind": "HPR_LOOKUP", "doctor_id": doctor["id"], "document_name": "hpr.pdf",
        "content_type": "application/pdf", "size_bytes": 5}, headers=OP(operator_key))).json()
    r = await client.post(f"/api/v1/admin/members/{clinic.member_id}/doctors/{doctor['id']}/verification", json={
        "decision": "APPROVE", "note": "NMC checked", "evidence_ids": [lookup["id"]], "profile_version": 1},
        headers=OP(operator_key))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PROFILE_CHANGED"


# ---------------------------------------------------------------- V-I2 + sendable negatives (V-I7)
async def _approved_app(owner_conn, make_member_key, kind="EHR", name="Test EHR – TEST ONLY"):
    app = await make_member_key("APP", name)
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED', channel_confirmed_at = now(), "
                                  "app_kind = :k WHERE id = :id"), {"k": kind, "id": app.member_id})
    return app


@pytest.mark.parametrize("kind,expected", [("PHR", {"ok": True, "reasons": []}),
                                           ("EHR", {"ok": False, "reasons": ["CLINIC_REQUIRED"]}),
                                           ("EMR", {"ok": False, "reasons": ["CLINIC_REQUIRED"]})])
async def test_only_family_apps_send_without_a_clinic(client, make_member_key, owner_conn, kind, expected):
    app = await _approved_app(owner_conn, make_member_key, kind)
    assert await sendable(client, app) == expected


async def _authorised(client, operator_key, make_member_key, owner_conn):
    clinic, doctor_id = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn)
    app = await _approved_app(owner_conn, make_member_key)
    await client.post("/api/v1/members/me/app-authorisations", json={"app_member_id": str(app.member_id)},
                      headers=H(clinic))
    return clinic, doctor_id, app


# Review round 2 (R2-I7): the "authorised app is still bound by the clinic and doctor" negatives are now produced
# through the real API (suspend, channel revoke, doctor deactivate, re-verification) in
# tests/test_plan02_round2.py::test_authorised_app_is_bound_by_clinic_and_doctor_via_the_api.


async def test_clinic_naming_another_clinic_is_refused(client, operator_key, make_member_key, owner_conn):
    clinic, doctor_id = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn)
    other, _ = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn,
                                                 "Other Clinic – TEST ONLY")
    assert await sendable(client, clinic, clinic_id=str(other.member_id), doctor_id=doctor_id) == {
        "ok": False, "reasons": ["NOT_YOUR_CLINIC"]}


async def test_clinic_without_an_approved_doctor_cannot_send(client, operator_key, make_member_key, owner_conn):
    """Through the API (R2-I7): a second doctor is still PENDING, the approved one is deactivated."""
    clinic, doctor_id = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn)
    assert (await client.post("/api/v1/members/me/doctors", json={
        "full_name": "Dr. Test Two", "council": "SMC-MH", "registration_number": "R2/7"},
        headers=H(clinic))).status_code == 201
    assert (await client.post(f"/api/v1/members/me/doctors/{doctor_id}/deactivate",
                              headers=H(clinic))).status_code == 200
    assert await eligibility(client, clinic) == {"can_receive_orders": None, "can_send_orders": False,
                                                 "reasons": ["NO_APPROVED_DOCTOR"]}


# ---------------------------------------------------------------- V-I5 doctors deactivate / re-invite
async def test_doctor_deactivate_reactivate(client, operator_key, make_member_key, owner_conn):
    clinic, doctor_id = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn)
    r = await client.post(f"/api/v1/members/me/doctors/{doctor_id}/deactivate", headers=H(clinic))
    assert r.status_code == 200 and r.json()["is_active"] is False
    assert (await sendable(client, clinic, doctor_id=doctor_id))["reasons"] == ["DOCTOR_INACTIVE"]
    r = await client.post(f"/api/v1/admin/members/{clinic.member_id}/doctors/{doctor_id}/reactivate",
                          headers=OP(operator_key))
    assert r.status_code == 200 and r.json()["is_active"] is True
    assert (await sendable(client, clinic, doctor_id=doctor_id))["ok"] is True
    actions = (await owner_conn.execute(text(
        "SELECT action FROM audit_events WHERE action LIKE 'doctor.%activated' ORDER BY occurred_at"))).scalars().all()
    assert actions == ["doctor.deactivated", "doctor.reactivated"]


async def test_revoking_a_doctors_login_allows_a_new_invite(client, make_member_key, owner_conn):
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    doctor = (await client.post("/api/v1/members/me/doctors", json=DOCTOR, headers=H(clinic))).json()
    invite = {"role": "DOCTOR", "full_name": "Dr. Test Rao", "phone": "9000007601", "doctor_id": doctor["id"]}
    await client.post("/api/v1/members/me/staff-invites", json=invite, headers=H(clinic))
    await client.post("/api/v1/public/invites/complete", json={"token": await latest_token('+919000007601'), "data": {"accept": True}})
    membership = (await owner_conn.execute(text("SELECT id FROM memberships WHERE role = 'DOCTOR'"))).scalar_one()
    await make_user(clinic.member_id, role="CLINIC_ADMIN", phone="+919000007602")
    admin = (await sign_in(client, "9000007602", "+919000007602"))["session_token"]
    await client.post(f"/api/v1/members/me/memberships/{membership}/revoke", headers=B(admin))
    assert (await owner_conn.execute(text("SELECT user_id FROM doctors"))).scalar_one() is None
    # Plan02-followup: the clinic may re-invite only the previous login's phone; another phone needs the operator.
    other = await client.post("/api/v1/members/me/staff-invites", json={**invite, "phone": "9000007603"},
                              headers=H(clinic))
    assert other.status_code == 409 and other.json()["detail"]["code"] == "DOCTOR_RELINK_NEEDS_OPERATOR"
    again = await client.post("/api/v1/members/me/staff-invites", json=invite, headers=H(clinic))
    assert again.status_code == 201


# ---------------------------------------------------------------- V-I6 solo doctor-admin
async def test_join_can_link_the_admin_to_a_doctor_record(client, operator_key, owner_conn):
    from tests.test_joining import CLINIC_JOIN
    await invite_lab(client, operator_key, phone="9000007701", kind="CLINIC", name="Solo Clinic")
    r = await client.post("/api/v1/public/invites/complete", json={"token": await latest_token('+919000007701'), "data": {
        **CLINIC_JOIN, "legal_name": "Solo Clinic – TEST ONLY",
        "admin": {"full_name": "Dr. Test Rao", "phone": "9000007701", "doctor_index": 0}}})
    assert r.status_code == 200, r.text
    session = await sign_in(client, "9000007701", "+919000007701")
    from app.auth.deps import Caller
    from app.auth.models import KeyRole
    from app.db import SessionLocal
    from app.members.models import MemberKind
    from app.members.service import doctor_for_caller
    m = session["memberships"][0]
    caller = Caller(key_id=None, role=KeyRole.MEMBER, member_id=uuid.UUID(m["member_id"]),
                    member_kind=MemberKind.CLINIC, verification_status=None, actor_user_id=None,
                    user_id=uuid.UUID(session["user"]["id"]), membership_id=uuid.UUID(m["id"]),
                    user_role="CLINIC_ADMIN")  # round 2: only DOCTOR or a linked admin is "the doctor"
    async with SessionLocal() as s:
        doctor = await doctor_for_caller(s, caller)
    assert doctor is not None and doctor.full_name == "Dr. Test Rao"


async def test_admin_can_link_themselves_to_a_doctor_later(client, make_member_key, owner_conn):
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    doctor = (await client.post("/api/v1/members/me/doctors", json=DOCTOR, headers=H(clinic))).json()
    user_id, _ = await make_user(clinic.member_id, role="CLINIC_ADMIN", phone="+919000007801")
    admin = (await sign_in(client, "9000007801", "+919000007801"))["session_token"]
    r = await client.post(f"/api/v1/members/me/doctors/{doctor['id']}/link-me", headers=B(admin))
    assert r.status_code == 200 and r.json()["has_login"] is True
    assert (await owner_conn.execute(text("SELECT user_id FROM doctors"))).scalar_one() == user_id
    key = await client.post(f"/api/v1/members/me/doctors/{doctor['id']}/link-me", headers=H(clinic))
    assert key.status_code == 403 and key.json()["detail"]["code"] == "SESSION_REQUIRED"


# ---------------------------------------------------------------- NABL flag, webhook addresses
async def test_nabl_is_accredited_only_when_the_operator_checked_it(client, operator_key, make_member_key, owner_conn):
    lab, _ = await complete_lab(client, make_member_key, owner_conn)
    assert (await client.get("/api/v1/members/me", headers=H(lab))).json()["nabl_verified"] is False
    other = (await client.post("/api/v1/members/me/evidence", json=CE_EVIDENCE, headers=H(lab))).json()
    url = f"/api/v1/admin/members/{lab.member_id}/nabl-verification"
    r = await client.post(url, json={"evidence_ids": [other["id"]],
                                     "profile_version": await version(client, operator_key, lab.member_id)},
                          headers=OP(operator_key))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "EVIDENCE_REQUIRED"
    nabl = (await client.post("/api/v1/members/me/evidence", json={**CE_EVIDENCE, "kind": "NABL_CERTIFICATE"},
                              headers=H(lab))).json()
    r = await client.post(url, json={"evidence_ids": [nabl["id"]],
                                     "profile_version": await version(client, operator_key, lab.member_id)},
                          headers=OP(operator_key))
    assert r.status_code == 200
    assert (await client.get("/api/v1/members/me", headers=H(lab))).json()["nabl_verified"] is True
    await client.patch("/api/v1/members/me", json={"nabl_number": "MC-9999"}, headers=H(lab))
    assert (await client.get("/api/v1/members/me", headers=H(lab))).json()["nabl_verified"] is False


@pytest.mark.parametrize("url", ["https://10.0.0.5/hook", "https://127.0.0.1/hook", "https://169.254.169.254/x",
                                 "https://localhost/hook", "https://[::1]/hook", "https://224.0.0.1/x",
                                 "https://0.0.0.0/x"])
def test_webhook_to_internal_addresses_is_refused_outside_local(monkeypatch, url):
    from pydantic import ValidationError

    from app.config import get_settings
    from app.members.profile import ProfileUpdate
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "staging")
    with pytest.raises(ValidationError):
        ProfileUpdate(webhook_url=url)
    assert ProfileUpdate(webhook_url="https://ehr.example/hooks").webhook_url


_ = asyncio
_ = CLINIC_PROFILE


# ---------------------------------------------------------------- follow-up: accepting a membership is explicit
async def _pending_admin(client, operator_key):
    """A join names a phone the link did not prove → that person's membership is pending."""
    await _attacker_joins_naming_the_victim(client, operator_key)
    return await sign_in(client, VICTIM_TYPED, VICTIM)


async def test_sign_in_does_not_activate_a_pending_membership(client, operator_key, owner_conn):
    session = await _pending_admin(client, operator_key)
    assert session["memberships"] == [] and len(session["pending_memberships"]) == 1
    assert (await owner_conn.execute(text("SELECT activated_at FROM memberships"))).scalar_one() is None
    r = await client.get("/api/v1/members/me", headers=B(session["session_token"]))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "NO_MEMBERSHIP"
    pending_id = session["pending_memberships"][0]["id"]
    r = await client.get("/api/v1/members/me", headers=B(session["session_token"], pending_id))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBERSHIP_NOT_ACCEPTED"


async def test_accept_activates_only_that_membership(client, operator_key, make_member_key, owner_conn):
    session = await _pending_admin(client, operator_key)
    token, pending_id = session["session_token"], session["pending_memberships"][0]["id"]
    r = await client.post(f"/api/v1/auth/pending-memberships/{pending_id}/accept", headers=B(token))
    assert r.status_code == 200 and r.json()["role"] == "LAB_ADMIN"
    assert (await client.get("/api/v1/members/me", headers=B(token))).status_code == 200
    audit = (await owner_conn.execute(text("SELECT actor_type FROM audit_events WHERE action = 'membership.accepted'")))\
        .scalar_one()
    assert audit == "DASHBOARD_USER"
    again = await client.post(f"/api/v1/auth/pending-memberships/{pending_id}/accept", headers=B(token))
    assert again.status_code == 404


async def test_another_person_cannot_accept_it(client, operator_key, make_member_key, owner_conn):
    session = await _pending_admin(client, operator_key)
    pending_id = session["pending_memberships"][0]["id"]
    other = await approved(make_member_key, owner_conn, "LAB", "Other Lab – TEST ONLY")
    await make_user(other.member_id, phone="+919000007901", full_name="Someone Else")
    stranger = (await sign_in(client, "9000007901", "+919000007901"))["session_token"]
    r = await client.post(f"/api/v1/auth/pending-memberships/{pending_id}/accept", headers=B(stranger))
    assert r.status_code == 404
    assert (await owner_conn.execute(text("SELECT activated_at FROM memberships WHERE id = :id"),
                                     {"id": pending_id})).scalar_one() is None


async def test_declined_membership_stays_unusable(client, operator_key, owner_conn):
    session = await _pending_admin(client, operator_key)
    token, pending_id = session["session_token"], session["pending_memberships"][0]["id"]
    r = await client.post(f"/api/v1/auth/pending-memberships/{pending_id}/decline", headers=B(token))
    assert r.status_code == 200
    assert (await client.post(f"/api/v1/auth/pending-memberships/{pending_id}/accept",
                              headers=B(token))).status_code == 404
    me = (await client.get("/api/v1/auth/me", headers=B(token))).json()
    assert me["memberships"] == [] and me["pending_memberships"] == []
    row = (await owner_conn.execute(text("SELECT activated_at, revoked_at FROM memberships"))).one()
    assert row.activated_at is None and row.revoked_at is not None


# =========================================================================== batch 3: joining
async def test_complete_and_reissue_concurrently_never_500(client, operator_key, owner_conn):
    """D-I3: both paths lock the MEMBER first, then its invites — no deadlock, no 500."""
    for i in range(5):
        invited = await invite_lab(client, operator_key, phone=f"90000080{i:02d}", name=f"Race Lab {i}")
        token = await latest_token(f"+9190000080{i:02d}")
        results = await asyncio.gather(
            client.post("/api/v1/public/invites/complete", json={"token": token, "data": {**LAB_JOIN, "legal_name": f"Race Lab {i} – TEST ONLY"}}),
            client.post(f"/api/v1/admin/members/{invited['member_id']}/reissue-invite", headers=OP(operator_key)))
        statuses = {r.status_code for r in results}
        assert 500 not in statuses, [r.text for r in results]


# ---------------------------------------------------------------- V-I3 self-service API keys
async def test_admin_session_issues_lists_and_revokes_its_members_keys(client, make_member_key, owner_conn):
    lab = await approved(make_member_key, owner_conn, "LAB", "Lab – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET channel_confirmed_at = now() WHERE id = :id"),
                             {"id": lab.member_id})  # round 2 (R2-C1): a new key needs a confirmed contact
    await make_user(lab.member_id, role="LAB_ADMIN", phone="+919000008101")
    admin = (await sign_in(client, "9000008101", "+919000008101"))["session_token"]
    r = await client.post("/api/v1/members/me/api-keys", json={"name": "lab system"}, headers=B(admin))
    assert r.status_code == 201 and r.json()["key"].startswith("onk_")
    raw, key_id = r.json()["key"], r.json()["id"]
    assert (await client.get("/api/v1/members/me", headers={"X-API-Key": raw})).json()["id"] == str(lab.member_id)
    listed = (await client.get("/api/v1/members/me/api-keys", headers=B(admin))).json()["items"]
    assert key_id in {k["id"] for k in listed} and raw not in str(listed)
    assert (await client.delete(f"/api/v1/members/me/api-keys/{key_id}", headers=B(admin))).status_code == 200
    assert (await client.get("/api/v1/members/me", headers={"X-API-Key": raw})).status_code == 401
    stored = (await owner_conn.execute(text("SELECT count(*) FROM api_keys k WHERE strpos(row_to_json(k)::text, :r) > 0"),
                                       {"r": raw})).scalar_one()
    assert stored == 0


async def test_keys_cannot_be_issued_by_staff_keys_or_pending_members(client, make_member_key, owner_conn):
    lab = await approved(make_member_key, owner_conn, "LAB", "Lab – TEST ONLY")
    await make_user(lab.member_id, role="LAB_STAFF", phone="+919000008201")
    staff = (await sign_in(client, "9000008201", "+919000008201"))["session_token"]
    assert (await client.post("/api/v1/members/me/api-keys", json={"name": "x"}, headers=B(staff))).status_code == 403
    r = await client.post("/api/v1/members/me/api-keys", json={"name": "x"}, headers=H(lab))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "SESSION_REQUIRED"
    pending = await make_member_key("LAB", "Pending Lab – TEST ONLY")
    await make_user(pending.member_id, role="LAB_ADMIN", phone="+919000008202")
    padmin = (await sign_in(client, "9000008202", "+919000008202"))["session_token"]
    r = await client.post("/api/v1/members/me/api-keys", json={"name": "x"}, headers=B(padmin))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBER_NOT_APPROVED"


async def test_another_members_key_cannot_be_revoked(client, make_member_key, owner_conn):
    a = await approved(make_member_key, owner_conn, "LAB", "Lab A – TEST ONLY")
    b = await approved(make_member_key, owner_conn, "LAB", "Lab B – TEST ONLY")
    await make_user(a.member_id, role="LAB_ADMIN", phone="+919000008301")
    admin = (await sign_in(client, "9000008301", "+919000008301"))["session_token"]
    assert (await client.delete(f"/api/v1/members/me/api-keys/{b.id}", headers=B(admin))).status_code == 404


async def test_app_collects_its_key_through_a_claim_link_the_operator_never_sees(client, operator_key, owner_conn):
    await invite_lab(client, operator_key, phone="9000008401", kind="APP", name="Claim EHR")
    token = await latest_token("+919000008401")
    join = await client.post("/api/v1/public/invites/complete", json={"token": token, "data": {
        "kind": "APP", "legal_name": "Claim EHR – TEST ONLY", "app_kind": "EHR", "webhook_url": "https://ehr.test/h"}})
    member_id = join.json()["member_id"]
    evidence = (await client.post(f"/api/v1/admin/members/{member_id}/evidence", json={
        **CE_EVIDENCE, "kind": "COMPANY_REGISTRATION"}, headers=OP(operator_key))).json()
    assert (await decide(client, operator_key, member_id, evidence_ids=[evidence["id"]])).status_code == 200
    r = await client.post(f"/api/v1/admin/members/{member_id}/api-key-claims", json={"name": "ehr production"},
                          headers=OP(operator_key))
    assert r.status_code == 201 and "oni_" not in r.text and "onk_" not in r.text
    import re
    claim_text = await latest_message_body("+919000008401")
    claim = re.search(r"/claim-key#(oni_[A-Za-z0-9_-]+)", claim_text).group(1)
    assert "Claim EHR" not in claim_text  # fixed wording only
    peek = await client.post("/api/v1/public/api-key-claims/peek", json={"token": claim})
    assert peek.status_code == 200 and peek.json()["key_name"] == "ehr production"
    got = await client.post("/api/v1/public/api-key-claims/collect", json={"token": claim, "claim": True})
    assert got.status_code == 201 and got.json()["key"].startswith("onk_")
    me = await client.get("/api/v1/members/me", headers={"X-API-Key": got.json()["key"]})
    assert me.json()["id"] == member_id
    assert (await client.post("/api/v1/public/api-key-claims/collect", json={"token": claim, "claim": True})).status_code == 404
    # a claim token is not an invite token and vice versa
    assert (await client.post("/api/v1/public/invites/peek", json={"token": claim})).status_code == 404


async def test_claim_link_needs_an_approved_app_with_a_confirmed_contact(client, operator_key, make_member_key):
    app = await make_member_key("APP", "Pending App – TEST ONLY")
    r = await client.post(f"/api/v1/admin/members/{app.member_id}/api-key-claims", json={"name": "k"},
                          headers=OP(operator_key))
    assert r.status_code == 409


# ---------------------------------------------------------------- V-I4 contact change and re-join
async def test_clinic_can_reconfirm_after_channel_revocation(client, operator_key, owner_conn):
    from tests.test_joining import CLINIC_JOIN
    invited = await invite_lab(client, operator_key, phone="9000008501", kind="CLINIC", name="Rao Test Clinic")
    first = await latest_token("+919000008501")
    assert (await client.post("/api/v1/public/invites/complete", json={"token": first, "data": CLINIC_JOIN})).status_code == 200
    await client.post(f"/api/v1/admin/members/{invited['member_id']}/channel/revoke", headers=OP(operator_key))
    r = await client.post(f"/api/v1/admin/members/{invited['member_id']}/reissue-invite", headers=OP(operator_key))
    assert r.status_code == 200
    again = await client.post("/api/v1/public/invites/complete", json={"token": await latest_token('+919000008501'), "data": CLINIC_JOIN})
    assert again.status_code == 200, again.text
    assert (await owner_conn.execute(text("SELECT count(*) FROM doctors"))).scalar_one() == 1


async def test_contact_change_is_confirmed_only_by_the_new_destination(client, operator_key, owner_conn):
    created = (await client.post("/api/v1/admin/members", json={"kind": "LAB", "legal_name": "No Contact Lab"},
                                 headers=OP(operator_key))).json()
    r = await client.post(f"/api/v1/admin/members/{created['id']}/contact-change", json={
        "channel": "SMS", "destination": "9000008601"}, headers=OP(operator_key))
    assert r.status_code == 201 and "oni_" not in r.text
    before = (await owner_conn.execute(text("SELECT contact_phone_mask, channel_confirmed_at FROM members "
                                            "WHERE id = :id"), {"id": created["id"]})).one()
    assert tuple(before) == (None, None)  # nothing changes until the new destination confirms
    token = await latest_token("+919000008601")
    peek = (await client.post("/api/v1/public/invites/peek", json={"token": token})).json()
    assert peek["purpose"] == "CONTACT_CHANGE"
    done = await client.post("/api/v1/public/invites/complete", json={"token": token, "data": {"confirm": True}})
    assert done.status_code == 200 and done.json()["channel_confirmed"] is True
    after = (await owner_conn.execute(text("SELECT contact_channel, contact_phone_mask, channel_confirmed_at "
                                           "FROM members WHERE id = :id"), {"id": created["id"]})).one()
    assert after.contact_channel == "SMS" and after.contact_phone_mask == "******8601" and after.channel_confirmed_at
    assert (await owner_conn.execute(text(
        "SELECT count(*) FROM audit_events WHERE action = 'member.contact_changed'"))).scalar_one() == 1


# ---------------------------------------------------------------- per-member daily invite caps
async def test_staff_invites_and_nominations_are_capped_per_member_per_day(client, make_member_key, owner_conn,
                                                                          monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "MEMBER_INVITES_PER_DAY", 2)
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET channel_confirmed_at = now() WHERE id = :id"),
                             {"id": clinic.member_id})
    codes = []
    for i in range(3):
        r = await client.post("/api/v1/members/me/staff-invites", json={
            "role": "CLINIC_STAFF", "full_name": "Staff Person", "phone": f"90000087{i:02d}"}, headers=H(clinic))
        codes.append(r.status_code)
    assert codes == [201, 201, 429]
    r = await client.post("/api/v1/members/me/nominations", json={
        "kind": "LAB", "legal_name": "Some Lab – TEST ONLY", "channel": "SMS", "destination": "9000008799"},
        headers=H(clinic))
    assert r.status_code == 429 and r.json()["detail"]["code"] == "TOO_MANY_INVITES"
