"""App-acts-for-clinic authorisation (design §7.2; plan 02 task 8)."""

import uuid

from sqlalchemy import text

from tests.test_people import B, make_user, sign_in

H = lambda k: {"X-API-Key": k.raw}  # noqa: E731
OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:test"}  # noqa: E731


async def approved(make_member_key, owner_conn, kind, name):
    key = await make_member_key(kind, name)
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED' WHERE id = :id"),
                             {"id": key.member_id})
    return key


async def test_clinic_grants_and_app_sees_it(client, make_member_key, owner_conn):
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    app = await approved(make_member_key, owner_conn, "APP", "Test EHR – TEST ONLY")
    directory = (await client.get("/api/v1/directory/apps", headers=H(clinic))).json()["items"]
    assert [a["id"] for a in directory] == [str(app.member_id)]
    r = await client.post("/api/v1/members/me/app-authorisations", json={"app_member_id": str(app.member_id)},
                          headers=H(clinic))
    assert r.status_code == 201, r.text
    grant = r.json()
    assert grant["clinic_member_id"] == str(clinic.member_id) and grant["app_member_id"] == str(app.member_id)
    seen_by_app = (await client.get("/api/v1/members/me/app-authorisations", headers=H(app))).json()["items"]
    assert [g["id"] for g in seen_by_app] == [grant["id"]]
    row = (await owner_conn.execute(text("SELECT granted_by_actor_type, revoked_at FROM app_authorisations")))\
        .one()
    assert tuple(row) == ("API_KEY", None)
    audit = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'app_authorisation.granted'"))).scalar_one()
    assert audit == {"authorisation_id": grant["id"], "clinic_member_id": str(clinic.member_id),
                     "app_member_id": str(app.member_id)}


async def test_clinic_admin_session_can_grant_but_staff_cannot(client, make_member_key, owner_conn):
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    app = await approved(make_member_key, owner_conn, "APP", "Test EHR – TEST ONLY")
    await make_user(clinic.member_id, role="CLINIC_STAFF")
    staff = (await sign_in(client))["session_token"]
    r = await client.post("/api/v1/members/me/app-authorisations", json={"app_member_id": str(app.member_id)},
                          headers=B(staff))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "ROLE_NOT_ALLOWED"


async def test_lab_cannot_grant(client, make_member_key, owner_conn):
    lab = await approved(make_member_key, owner_conn, "LAB", "Lab – TEST ONLY")
    app = await approved(make_member_key, owner_conn, "APP", "Test EHR – TEST ONLY")
    r = await client.post("/api/v1/members/me/app-authorisations", json={"app_member_id": str(app.member_id)},
                          headers=H(lab))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "WRONG_MEMBER_KIND"


async def test_cannot_authorise_a_non_app_or_unapproved_app(client, make_member_key, owner_conn):
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    lab = await approved(make_member_key, owner_conn, "LAB", "Lab – TEST ONLY")
    pending_app = await make_member_key("APP", "Pending App – TEST ONLY")
    for target in (lab.member_id, pending_app.member_id, uuid.uuid4()):
        r = await client.post("/api/v1/members/me/app-authorisations", json={"app_member_id": str(target)},
                              headers=H(clinic))
        assert r.status_code == 404 and r.json()["detail"]["code"] == "APP_NOT_FOUND"


async def test_duplicate_active_grant_is_409(client, make_member_key, owner_conn):
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    app = await approved(make_member_key, owner_conn, "APP", "Test EHR – TEST ONLY")
    body = {"app_member_id": str(app.member_id)}
    assert (await client.post("/api/v1/members/me/app-authorisations", json=body, headers=H(clinic))).status_code == 201
    r = await client.post("/api/v1/members/me/app-authorisations", json=body, headers=H(clinic))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ALREADY_AUTHORISED"


async def test_revoke_and_regrant(client, make_member_key, owner_conn):
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    app = await approved(make_member_key, owner_conn, "APP", "Test EHR – TEST ONLY")
    body = {"app_member_id": str(app.member_id)}
    grant = (await client.post("/api/v1/members/me/app-authorisations", json=body, headers=H(clinic))).json()
    r = await client.post(f"/api/v1/members/me/app-authorisations/{grant['id']}/revoke", headers=H(clinic))
    assert r.status_code == 200 and r.json()["revoked_at"]
    assert (await client.get("/api/v1/members/me/app-authorisations", headers=H(app))).json()["items"] == []
    assert (await client.post("/api/v1/members/me/app-authorisations", json=body, headers=H(clinic))).status_code == 201


async def test_clinic_cannot_revoke_another_clinics_grant(client, make_member_key, owner_conn):
    a = await approved(make_member_key, owner_conn, "CLINIC", "Clinic A – TEST ONLY")
    b = await approved(make_member_key, owner_conn, "CLINIC", "Clinic B – TEST ONLY")
    app = await approved(make_member_key, owner_conn, "APP", "Test EHR – TEST ONLY")
    grant = (await client.post("/api/v1/members/me/app-authorisations", json={"app_member_id": str(app.member_id)},
                               headers=H(a))).json()
    for caller in (b, app):
        r = await client.post(f"/api/v1/members/me/app-authorisations/{grant['id']}/revoke", headers=H(caller))
        assert r.status_code == 404


async def test_suspended_clinic_cannot_grant_but_can_revoke(client, make_member_key, owner_conn):
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    app = await approved(make_member_key, owner_conn, "APP", "Test EHR – TEST ONLY")
    grant = (await client.post("/api/v1/members/me/app-authorisations", json={"app_member_id": str(app.member_id)},
                               headers=H(clinic))).json()
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' "
                                  "WHERE id = :id"), {"id": clinic.member_id})
    other = await approved(make_member_key, owner_conn, "APP", "Other EHR – TEST ONLY")
    r = await client.post("/api/v1/members/me/app-authorisations", json={"app_member_id": str(other.member_id)},
                          headers=H(clinic))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBER_SUSPENDED"
    revoke = await client.post(f"/api/v1/members/me/app-authorisations/{grant['id']}/revoke", headers=H(clinic))
    assert revoke.status_code == 200


async def test_operator_records_authorisation_during_onboarding(client, operator_key, make_member_key, owner_conn):
    clinic = await make_member_key("CLINIC", "Pending Clinic – TEST ONLY")
    app = await approved(make_member_key, owner_conn, "APP", "Test EHR – TEST ONLY")
    r = await client.post("/api/v1/admin/app-authorisations", json={
        "clinic_member_id": str(clinic.member_id), "app_member_id": str(app.member_id)}, headers=OP(operator_key))
    assert r.status_code == 201, r.text
    actor = (await owner_conn.execute(text("SELECT granted_by FROM app_authorisations"))).scalar_one()
    assert actor == "ops:test"
    bad = await client.post("/api/v1/admin/app-authorisations", json={
        "clinic_member_id": str(app.member_id), "app_member_id": str(app.member_id)}, headers=OP(operator_key))
    assert bad.status_code == 422
