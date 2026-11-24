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
    r = await client.post(f"/api/v1/public/invites/{token}", json={
        **LAB_JOIN, "legal_name": "Attacker Lab – TEST ONLY",
        "admin": {"full_name": "Victim Person", "phone": VICTIM_TYPED, "email": ATTACKER_EMAIL}})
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
    accept = await client.post(f"/api/v1/public/invites/{await latest_token(VICTIM)}", json={"accept": True})
    assert accept.status_code == 200
    await _attacker_tries_email_sign_in(client, owner_conn)
    # the victim, by phone, gets in — and only then is the attacker-made membership activated
    session = await sign_in(client, VICTIM_TYPED, VICTIM)
    assert {m["role"] for m in session["memberships"]} == {"DOCTOR", "LAB_ADMIN"}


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
        r = await client.post(f"/api/v1/public/invites/{token}", json={
            **LAB_JOIN, "legal_name": f"Email Lab {i} – TEST ONLY",
            "admin": {"full_name": f"Admin {i}", "phone": f"900000750{i}", "email": "same@lab-mail.test"}})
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


# keep asyncio import used by later batches
_ = asyncio
_ = pytest
