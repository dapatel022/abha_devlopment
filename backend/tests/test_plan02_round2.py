"""Plan 02 review round 2 (3 reviewers + automated security review, 2026-11-25): one regression test per finding.
Several flows are taken from the reviewers' probes (P6–P11, P18)."""

import asyncio
import re

import pytest
from sqlalchemy import text

from tests.test_joining import CLINIC_JOIN, LAB_JOIN, invite_lab, latest_token
from tests.test_people import B, latest_message_body, make_user, sign_in
from tests.test_plan02_round1 import approved
from tests.test_profiles import DOCTOR, LAB_PROFILE
from tests.test_verification_eligibility import (
    CE_EVIDENCE,
    approved_clinic_with_doctor,
    complete_lab,
    decide,
    eligibility,
    receivable_lab,
    sendable,
    version,
)

OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:test"}  # noqa: E731
H = lambda k: {"X-API-Key": k.raw}  # noqa: E731


def _name(phone):
    return "Probe EHR " + "".join(chr(65 + int(c)) for c in phone[-3:])


async def approved_app_with_contact(client, operator_key, phone, app_kind="EHR"):
    await invite_lab(client, operator_key, phone=phone, kind="APP", name=_name(phone))
    token = await latest_token("+91" + phone)
    join = await client.post("/api/v1/public/invites/complete", json={"token": token, "data": {
        "kind": "APP", "legal_name": _name(phone) + " – TEST ONLY", "app_kind": app_kind,
        "webhook_url": "https://ehr.test/h"}})
    assert join.status_code == 200, join.text
    member_id = join.json()["member_id"]
    evidence = (await client.post(f"/api/v1/admin/members/{member_id}/evidence", json={
        **CE_EVIDENCE, "kind": "COMPANY_REGISTRATION"}, headers=OP(operator_key))).json()
    assert (await decide(client, operator_key, member_id, evidence_ids=[evidence["id"]])).status_code == 200
    return member_id


async def claim_token(client, operator_key, member_id, phone, route="api-key-claims"):
    r = await client.post(f"/api/v1/admin/members/{member_id}/{route}", json={"name": "probe"},
                          headers=OP(operator_key))
    assert r.status_code == 201, r.text
    return re.search(r"/claim-key#(oni_[A-Za-z0-9_-]+)", await latest_message_body("+91" + phone)).group(1)


async def app_key(client, operator_key, phone):
    member_id = await approved_app_with_contact(client, operator_key, phone)
    claim = await claim_token(client, operator_key, member_id, phone)
    r = await client.post("/api/v1/public/api-key-claims/collect", json={"token": claim, "claim": True})
    assert r.status_code == 201
    return member_id, r.json()["key"]


# =========================================================================== R2-C1 key-claim links
async def test_claim_link_dies_when_the_contact_changes(client, operator_key):
    member_id = await approved_app_with_contact(client, operator_key, "9000019501")
    claim = await claim_token(client, operator_key, member_id, "9000019501")
    await client.post(f"/api/v1/admin/members/{member_id}/contact-change", json={
        "channel": "SMS", "destination": "9000019502"}, headers=OP(operator_key))
    assert (await client.post("/api/v1/public/invites/complete",
                              json={"token": await latest_token('+919000019502'), "data": {"confirm": True}})).status_code == 200
    assert (await client.post("/api/v1/public/api-key-claims/collect", json={"token": claim, "claim": True})).status_code == 404


async def test_claim_link_dies_when_the_channel_is_revoked(client, operator_key):
    member_id = await approved_app_with_contact(client, operator_key, "9000019601")
    claim = await claim_token(client, operator_key, member_id, "9000019601")
    await client.post(f"/api/v1/admin/members/{member_id}/channel/revoke", headers=OP(operator_key))
    assert (await client.post("/api/v1/public/api-key-claims/collect", json={"token": claim, "claim": True})).status_code == 404


@pytest.mark.parametrize("how", ["suspend", "reverify"])
async def test_claim_refused_while_new_business_is_stopped(client, operator_key, how):
    member_id = await approved_app_with_contact(client, operator_key, "9000019701")
    claim = await claim_token(client, operator_key, member_id, "9000019701")
    if how == "suspend":
        await client.post(f"/api/v1/admin/members/{member_id}/suspend", json={"reason": "OTHER"},
                          headers=OP(operator_key))
    else:
        await client.post(f"/api/v1/admin/members/{member_id}/contact-change", json={
            "channel": "SMS", "destination": "9000019702"}, headers=OP(operator_key))
        await client.post("/api/v1/public/invites/complete", json={"token": await latest_token('+919000019702'), "data": {"confirm": True}})
    assert (await client.post("/api/v1/public/api-key-claims/collect", json={"token": claim, "claim": True})).status_code == 404


async def test_self_service_keys_need_new_business_standing(client, make_member_key, owner_conn):
    lab = await approved(make_member_key, owner_conn, "LAB", "Lab – TEST ONLY")
    await make_user(lab.member_id, role="LAB_ADMIN", phone="+919000019801")
    admin = (await sign_in(client, "9000019801", "+919000019801"))["session_token"]
    r = await client.post("/api/v1/members/me/api-keys", json={"name": "k"}, headers=B(admin))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "CHANNEL_NOT_CONFIRMED"
    await owner_conn.execute(text("UPDATE members SET channel_confirmed_at = now(), suspended_at = now(), "
                                  "suspension_reason = 'COMPLAINT' WHERE id = :id"), {"id": lab.member_id})
    r = await client.post("/api/v1/members/me/api-keys", json={"name": "k"}, headers=B(admin))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "MEMBER_SUSPENDED"


# =========================================================================== R2-C2 decisions bump the version
async def test_concurrent_reject_and_approve_on_one_version_only_one_wins(client, operator_key, make_member_key,
                                                                          owner_conn):
    for i in range(4):
        lab, ev = await complete_lab(client, make_member_key, owner_conn, f"AR Lab {chr(65 + i)} – TEST ONLY")
        seen = await version(client, operator_key, lab.member_id)
        calls = [decide(client, operator_key, lab.member_id, decision="REJECT", note="Not a lab", profile_version=seen),
                 decide(client, operator_key, lab.member_id, evidence_ids=[ev], profile_version=seen)]
        rs = await asyncio.gather(*(calls if i % 2 else reversed(calls)))
        assert sorted(r.status_code for r in rs) == [200, 409], [r.text for r in rs]


async def test_stale_approve_after_reject_is_409(client, operator_key, make_member_key, owner_conn):
    lab, ev = await complete_lab(client, make_member_key, owner_conn)
    seen = await version(client, operator_key, lab.member_id)
    assert (await decide(client, operator_key, lab.member_id, decision="REJECT", note="Not a lab",
                         profile_version=seen)).status_code == 200
    r = await decide(client, operator_key, lab.member_id, evidence_ids=[ev], profile_version=seen)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PROFILE_CHANGED"


# =========================================================================== R2-I1 operator never sees a member key
async def test_operator_key_route_sends_a_claim_link_instead_of_a_key(client, operator_key):
    member_id = await approved_app_with_contact(client, operator_key, "9000020001")
    r = await client.post(f"/api/v1/admin/members/{member_id}/api-keys", json={"name": "ops issued"},
                          headers=OP(operator_key))
    assert r.status_code == 201 and "onk_" not in r.text and "oni_" not in r.text
    assert set(r.json()) == {"member_id", "claim_id", "expires_at", "destination_mask"}
    claim = re.search(r"/claim-key#(oni_[A-Za-z0-9_-]+)", await latest_message_body("+919000020001")).group(1)
    got = await client.post("/api/v1/public/api-key-claims/collect", json={"token": claim, "claim": True})
    assert got.status_code == 201 and got.json()["key"].startswith("onk_")


async def test_operator_key_route_refuses_pending_members(client, operator_key, member_key):
    r = await client.post(f"/api/v1/admin/members/{member_key.member_id}/api-keys", json={"name": "x"},
                          headers=OP(operator_key))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "CLAIM_NOT_POSSIBLE"


async def test_contact_change_warns_the_old_contact_and_needs_reverification(client, operator_key, owner_conn):
    member_id = await approved_app_with_contact(client, operator_key, "9000020101")
    r = await client.post(f"/api/v1/admin/members/{member_id}/contact-change", json={
        "channel": "SMS", "destination": "9000020102"}, headers=OP(operator_key))
    assert r.status_code == 201
    warning = await latest_message_body("+919000020101")
    assert "being changed" in warning and "oni_" not in warning
    await client.post("/api/v1/public/invites/complete", json={"token": await latest_token('+919000020102'), "data": {"confirm": True}})
    view = (await client.get(f"/api/v1/admin/members/{member_id}", headers=OP(operator_key))).json()
    assert view["profile"]["reverification_required"] is True and view["profile"]["reverification_fields"] == ["contact"]
    detail = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'member.contact_change_requested'"))).scalar_one()
    assert detail["old_contact_notified"] is True


# =========================================================================== R2-I2 NON_PAYMENT only for labs
@pytest.mark.parametrize("kind", ["CLINIC", "APP"])
async def test_non_payment_suspension_is_only_for_labs(client, operator_key, make_member_key, kind):
    member = await make_member_key(kind, "Never Pays – TEST ONLY")
    r = await client.post(f"/api/v1/admin/members/{member.member_id}/suspend", json={"reason": "NON_PAYMENT"},
                          headers=OP(operator_key))
    assert r.status_code == 422 and r.json()["detail"]["field"] == "reason"


async def test_labs_can_be_suspended_for_non_payment(client, operator_key, make_member_key):
    """SUPERSEDED by plan 07 ruling P7-19 (OD7-5): suspension for non-payment is OFF by default (the setting
    BILLING_NON_PAYMENT_SUSPENSION_ALLOWED); when switched on, only for a lab past its grace period with money owed
    (tests/test_billing_dues.py). The name is kept so the history shows the ruling."""
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    r = await client.post(f"/api/v1/admin/members/{lab.member_id}/suspend", json={"reason": "NON_PAYMENT"},
                          headers=OP(operator_key))
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "NON_PAYMENT_SUSPENSION_OFF")


# =========================================================================== R2-I3 doctor links
async def test_join_doctor_link_waits_for_acceptance_and_decline_leaves_it_free(client, operator_key, owner_conn):
    invited = await invite_lab(client, operator_key, phone="9000020201", kind="CLINIC", name="Decline Clinic")
    j = await client.post("/api/v1/public/invites/complete", json={"token": await latest_token('+919000020201'), "data": {
        **CLINIC_JOIN, "legal_name": "Decline Clinic – TEST ONLY",
        "admin": {"full_name": "Wrong Person", "phone": "9000020202", "doctor_index": 0}}})
    assert j.status_code == 200
    assert (await owner_conn.execute(text("SELECT user_id FROM doctors"))).scalar_one() is None
    s = await sign_in(client, "9000020202", "+919000020202")
    pid = s["pending_memberships"][0]["id"]
    assert (await client.post(f"/api/v1/auth/pending-memberships/{pid}/decline",
                              headers=B(s["session_token"]))).status_code == 200
    assert (await owner_conn.execute(text("SELECT user_id FROM doctors"))).scalar_one() is None
    await client.post(f"/api/v1/admin/members/{invited['member_id']}/channel/revoke", headers=OP(operator_key))
    await client.post(f"/api/v1/admin/members/{invited['member_id']}/reissue-invite", headers=OP(operator_key))
    again = await client.post("/api/v1/public/invites/complete", json={"token": await latest_token('+919000020201'), "data": {
        **CLINIC_JOIN, "legal_name": "Decline Clinic – TEST ONLY",
        "admin": {"full_name": "Dr. Test Rao", "phone": "9000020201", "doctor_index": 0}}})
    assert again.status_code == 200, again.text
    assert (await owner_conn.execute(text("SELECT user_id IS NOT NULL FROM doctors"))).scalar_one() is True


async def test_accepting_links_the_held_doctor(client, operator_key, owner_conn):
    await invite_lab(client, operator_key, phone="9000020301", kind="CLINIC", name="Accept Clinic")
    await client.post("/api/v1/public/invites/complete", json={"token": await latest_token('+919000020301'), "data": {
        **CLINIC_JOIN, "legal_name": "Accept Clinic – TEST ONLY",
        "admin": {"full_name": "Dr. Test Rao", "phone": "9000020302", "doctor_index": 0}}})
    s = await sign_in(client, "9000020302", "+919000020302")
    await client.post(f"/api/v1/auth/pending-memberships/{s['pending_memberships'][0]['id']}/accept",
                      headers=B(s["session_token"]))
    assert (await owner_conn.execute(text("SELECT user_id = :u FROM doctors"),
                                     {"u": s["user"]["id"]})).scalar_one() is True


async def test_one_person_one_doctor_per_clinic(client, make_member_key, owner_conn):
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    d1 = (await client.post("/api/v1/members/me/doctors", json=DOCTOR, headers=H(clinic))).json()
    d2 = (await client.post("/api/v1/members/me/doctors", json={**DOCTOR, "registration_number": "OTHER/2"},
                            headers=H(clinic))).json()
    user_id, _ = await make_user(clinic.member_id, role="CLINIC_ADMIN", phone="+919000020401")
    admin = (await sign_in(client, "9000020401", "+919000020401"))["session_token"]
    assert (await client.post(f"/api/v1/members/me/doctors/{d1['id']}/link-me", headers=B(admin))).status_code == 200
    r = await client.post(f"/api/v1/members/me/doctors/{d2['id']}/link-me", headers=B(admin))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ALREADY_LINKED"
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError):
        await owner_conn.execute(text("UPDATE doctors SET user_id = :u, first_login_linked_at = now() WHERE id = :d"),
                                 {"u": user_id, "d": d2["id"]})


async def test_doctor_link_can_be_removed_by_admin_and_operator(client, operator_key, make_member_key, owner_conn):
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    doctor = (await client.post("/api/v1/members/me/doctors", json=DOCTOR, headers=H(clinic))).json()
    await make_user(clinic.member_id, role="CLINIC_ADMIN", phone="+919000020501")
    admin = (await sign_in(client, "9000020501", "+919000020501"))["session_token"]
    await client.post(f"/api/v1/members/me/doctors/{doctor['id']}/link-me", headers=B(admin))
    r = await client.post(f"/api/v1/members/me/doctors/{doctor['id']}/unlink", headers=B(admin))
    assert r.status_code == 200 and r.json()["has_login"] is False
    # Review round 3 (R3-3): a doctor that had a login cannot be self-linked again; use a fresh doctor record.
    again = await client.post(f"/api/v1/members/me/doctors/{doctor['id']}/link-me", headers=B(admin))
    assert again.status_code == 409 and again.json()["detail"]["code"] == "DOCTOR_PREVIOUSLY_LINKED"
    fresh = (await client.post("/api/v1/members/me/doctors", json={**DOCTOR, "registration_number": "F/1"},
                               headers=H(clinic))).json()
    assert (await client.post(f"/api/v1/members/me/doctors/{fresh['id']}/link-me", headers=B(admin))).status_code == 200
    r = await client.post(f"/api/v1/admin/members/{clinic.member_id}/doctors/{fresh['id']}/unlink",
                          headers=OP(operator_key))
    assert r.status_code == 200 and r.json()["has_login"] is False
    assert (await owner_conn.execute(text(
        "SELECT count(*) FROM audit_events WHERE action = 'doctor.login_unlinked'"))).scalar_one() == 2


@pytest.mark.parametrize("role,expected", [("CLINIC_STAFF", False), ("CLINIC_ADMIN", True), ("DOCTOR", True)])
async def test_doctor_for_caller_only_for_doctors_and_linked_admins(make_member_key, owner_conn, role, expected):
    from app.auth.deps import Caller
    from app.auth.models import KeyRole
    from app.db import SessionLocal
    from app.members.models import MemberKind
    from app.members.service import doctor_for_caller
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    user_id, mid = await make_user(clinic.member_id, role=role, phone="+919000020601")
    await owner_conn.execute(text(
        "INSERT INTO doctors (member_id, full_name, council, registration_number, user_id, first_login_linked_at) "
        "VALUES (:m, 'Dr. Test Rao', 'SMC-MH', 'R/1', :u, now())"), {"m": clinic.member_id, "u": user_id})
    caller = Caller(key_id=None, role=KeyRole.MEMBER, member_id=clinic.member_id, member_kind=MemberKind.CLINIC,
                    verification_status=None, actor_user_id=None, user_id=user_id, membership_id=mid, user_role=role)
    async with SessionLocal() as s:
        assert ((await doctor_for_caller(s, caller)) is not None) is expected


async def test_pending_membership_does_not_count_as_still_a_member(client, make_member_key, owner_conn):
    """Revoking the accepted membership unlinks the doctor even if a not-accepted one remains."""
    from app.audit.service import Actor
    from app.db import SessionLocal
    from app.members.models import Member
    from app.people import service
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    user_id, staff_mid = await make_user(clinic.member_id, role="CLINIC_STAFF", phone="+919000020701")
    async with SessionLocal() as s:
        user = await service.find_user_by_phone(s, "+919000020701")
        await service.add_membership(s, Actor("CLI", "ops:test"), user, await s.get(Member, clinic.member_id),
                                     "DOCTOR", active=False)
        await s.commit()
    await owner_conn.execute(text(
        "INSERT INTO doctors (member_id, full_name, council, registration_number, user_id, first_login_linked_at) "
        "VALUES (:m, 'Dr. Test Rao', 'SMC-MH', 'R/1', :u, now())"), {"m": clinic.member_id, "u": user_id})
    r = await client.post(f"/api/v1/members/me/memberships/{staff_mid}/revoke", headers=H(clinic))
    assert r.status_code == 200, r.text
    assert (await owner_conn.execute(text("SELECT user_id FROM doctors"))).scalar_one() is None


# =========================================================================== R2-I4 contact change before join
async def test_member_whose_contact_changed_before_joining_can_still_join(client, operator_key, owner_conn):
    invited = await invite_lab(client, operator_key, phone="9000020801", name="Wrong Number Lab")
    mid = invited["member_id"]
    await client.post(f"/api/v1/admin/members/{mid}/contact-change", json={
        "channel": "SMS", "destination": "9000020802"}, headers=OP(operator_key))
    assert (await client.post("/api/v1/public/invites/complete",
                              json={"token": await latest_token('+919000020802'), "data": {"confirm": True}})).status_code == 200
    r = await client.post(f"/api/v1/admin/members/{mid}/reissue-invite", headers=OP(operator_key))
    assert r.status_code == 200, r.text
    join = await client.post("/api/v1/public/invites/complete", json={"token": await latest_token('+919000020802'), "data": {
        **LAB_JOIN, "legal_name": "Wrong Number Lab – TEST ONLY",
        "admin": {"full_name": "Asha Test", "phone": "9000020802"}}})
    assert join.status_code == 200
    session = await sign_in(client, "9000020802", "+919000020802")
    assert [m["role"] for m in session["memberships"]] == ["LAB_ADMIN"]  # proven by the link: usable


# =========================================================================== R2-I5 held webhook change
async def test_reverting_a_held_webhook_clears_it(client, operator_key):
    _, key = await app_key(client, operator_key, "9000020901")
    h = {"X-API-Key": key}
    r = await client.patch("/api/v1/members/me", json={"webhook_url": "https://evil.test/x"}, headers=h)
    # Plan 04A round 1 (I1): held, visible to the operator by its own pending value — no re-verification marker.
    assert r.json()["pending_webhook_url"] == "https://evil.test/x" and r.json()["reverification_required"] is False
    r = await client.patch("/api/v1/members/me", json={"webhook_url": "https://ehr.test/h"}, headers=h)
    assert r.json()["pending_webhook_url"] is None and r.json()["reverification_required"] is False


async def test_a_held_webhook_change_waits_for_the_operator_without_stopping_business(client, operator_key):
    """Plan 04A round 1 (I1, supersedes R2-I5's marker): the old URL keeps working; business continues."""
    member_id, key = await app_key(client, operator_key, "9000021001")
    h = {"X-API-Key": key}
    await client.patch("/api/v1/members/me", json={"webhook_url": "https://ehr.test/new"}, headers=h)
    r = await client.get("/api/v1/members/me/sendability", headers=h)
    assert "REVERIFICATION_REQUIRED" not in r.json()["reasons"]
    view = (await client.get(f"/api/v1/admin/members/{member_id}", headers=OP(operator_key))).json()
    assert (view["profile"]["webhook_url"], view["profile"]["pending_webhook_url"]) == (
        "https://ehr.test/h", "https://ehr.test/new")


# =========================================================================== R2-I6 an app lists its clinics' doctors
async def test_authorised_app_lists_the_clinics_doctors_only_while_authorised(client, operator_key, make_member_key,
                                                                              owner_conn):
    clinic, doctor_id = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn)
    _, key = await app_key(client, operator_key, "9000021101")
    url = f"/api/v1/members/me/authorised-clinics/{clinic.member_id}/doctors"
    assert (await client.get(url, headers={"X-API-Key": key})).status_code == 404
    from app.db import SessionLocal  # noqa: F401
    app_id = (await client.get("/api/v1/members/me", headers={"X-API-Key": key})).json()["id"]
    grant = (await client.post("/api/v1/members/me/app-authorisations", json={"app_member_id": app_id},
                               headers=H(clinic))).json()
    r = await client.get(url, headers={"X-API-Key": key})
    assert r.status_code == 200
    assert r.json()["items"] == [{"id": doctor_id, "full_name": "Dr. Test Rao", "council": "SMC-MH",
                                  "registration_number": "2004/01/0123"}]
    await client.post(f"/api/v1/members/me/app-authorisations/{grant['id']}/revoke", headers=H(clinic))
    assert (await client.get(url, headers={"X-API-Key": key})).status_code == 404


# =========================================================================== R2-I7 negatives through the API
async def _authorised_through_api(client, operator_key, make_member_key, owner_conn):
    clinic, doctor_id = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn)
    app_id, key = await app_key(client, operator_key, "9000021201")
    await client.post("/api/v1/members/me/app-authorisations", json={"app_member_id": app_id}, headers=H(clinic))
    return clinic, doctor_id, app_id, key


@pytest.mark.parametrize("action,reason", [
    ("suspend_clinic", "SUSPENDED"), ("revoke_clinic_channel", "CHANNEL_NOT_CONFIRMED"),
    ("suspend_app", "SUSPENDED"), ("deactivate_doctor", "DOCTOR_INACTIVE"),
    ("reverify_clinic", "REVERIFICATION_REQUIRED"),
])
async def test_authorised_app_is_bound_by_clinic_and_doctor_via_the_api(client, operator_key, make_member_key,
                                                                        owner_conn, action, reason):
    clinic, doctor_id, app_id, key = await _authorised_through_api(client, operator_key, make_member_key, owner_conn)
    url = f"/api/v1/members/me/sendability?clinic_id={clinic.member_id}&doctor_id={doctor_id}"
    assert (await client.get(url, headers={"X-API-Key": key})).json() == {"ok": True, "reasons": []}
    calls = {
        "suspend_clinic": ("POST", f"/api/v1/admin/members/{clinic.member_id}/suspend", {"reason": "COMPLAINT"}, OP),
        "revoke_clinic_channel": ("POST", f"/api/v1/admin/members/{clinic.member_id}/channel/revoke", None, OP),
        "suspend_app": ("POST", f"/api/v1/admin/members/{app_id}/suspend", {"reason": "OTHER"}, OP),
        "deactivate_doctor": ("POST", f"/api/v1/members/me/doctors/{doctor_id}/deactivate", None, "clinic"),
        "reverify_clinic": ("PATCH", "/api/v1/members/me", {"legal_name": "Renamed Clinic – TEST ONLY"}, "clinic"),
    }
    method, path, body, who = calls[action]
    headers = H(clinic) if who == "clinic" else who(operator_key)
    assert (await client.request(method, path, json=body, headers=headers)).status_code == 200
    assert (await client.get(url, headers={"X-API-Key": key})).json() == {"ok": False, "reasons": [reason]}


async def test_unapproved_clinic_recorded_by_operator_is_not_sendable(client, operator_key, make_member_key):
    clinic = await make_member_key("CLINIC", "Pending Clinic – TEST ONLY")
    doctor = (await client.post("/api/v1/members/me/doctors", json=DOCTOR, headers=H(clinic))).json()
    app_id, key = await app_key(client, operator_key, "9000021301")
    await client.post("/api/v1/admin/app-authorisations", json={"clinic_member_id": str(clinic.member_id),
                                                               "app_member_id": app_id}, headers=OP(operator_key))
    r = await client.get(f"/api/v1/members/me/sendability?clinic_id={clinic.member_id}&doctor_id={doctor['id']}",
                         headers={"X-API-Key": key})
    assert r.json()["ok"] is False and "NOT_APPROVED" in r.json()["reasons"]


async def test_clinic_whose_only_doctor_is_deactivated_cannot_send(client, operator_key, make_member_key, owner_conn):
    clinic, doctor_id = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn)
    await client.post(f"/api/v1/members/me/doctors/{doctor_id}/deactivate", headers=H(clinic))
    assert await eligibility(client, clinic) == {"can_receive_orders": None, "can_send_orders": False,
                                                 "reasons": ["NO_APPROVED_DOCTOR"]}


# =========================================================================== minors
@pytest.mark.parametrize("url", ["https://2130706433/x", "https://0x7f.0.0.1/x", "https://127.1/x", "https://0/x",
                                 "https://localhost./x", "https://100.64.0.1/x", "https://0177.0.0.1/x"])
def test_webhook_numeric_and_cgnat_forms_are_refused(monkeypatch, url):
    from pydantic import ValidationError

    from app.config import get_settings
    from app.members.profile import ProfileUpdate
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "staging")
    with pytest.raises(ValidationError):
        ProfileUpdate(webhook_url=url)


async def test_suspended_or_reverifying_apps_are_not_in_the_directory_or_grantable(client, operator_key,
                                                                                    make_member_key, owner_conn):
    clinic = await approved(make_member_key, owner_conn, "CLINIC", "Clinic – TEST ONLY")
    app_id, key = await app_key(client, operator_key, "9000021401")
    # An identity change (the legal name) still sets the re-verification marker (plan 04A round 1, I1).
    r = await client.patch("/api/v1/members/me", json={"legal_name": "Renamed EHR – TEST ONLY"},
                           headers={"X-API-Key": key})
    assert r.json()["reverification_required"] is True
    assert (await client.get("/api/v1/directory/apps", headers=H(clinic))).json()["items"] == []
    r = await client.post("/api/v1/members/me/app-authorisations", json={"app_member_id": app_id}, headers=H(clinic))
    assert r.status_code == 404


async def test_pincode_is_identity(client, operator_key, make_member_key, owner_conn):
    lab = await receivable_lab(client, make_member_key, owner_conn, operator_key)
    r = await client.patch("/api/v1/members/me", json={"address": {**LAB_PROFILE["address"], "pincode": "411005"}},
                           headers=H(lab))
    assert r.json()["reverification_fields"] == ["pincode"]


async def test_active_keys_per_member_are_capped_and_listing_is_bounded(client, make_member_key, owner_conn,
                                                                        monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "MAX_ACTIVE_KEYS_PER_MEMBER", 2)
    lab = await approved(make_member_key, owner_conn, "LAB", "Lab – TEST ONLY")  # already holds the fixture key
    await owner_conn.execute(text("UPDATE members SET channel_confirmed_at = now() WHERE id = :id"),
                             {"id": lab.member_id})
    await make_user(lab.member_id, role="LAB_ADMIN", phone="+919000021501")
    admin = (await sign_in(client, "9000021501", "+919000021501"))["session_token"]
    assert (await client.post("/api/v1/members/me/api-keys", json={"name": "a"}, headers=B(admin))).status_code == 201
    r = await client.post("/api/v1/members/me/api-keys", json={"name": "b"}, headers=B(admin))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "TOO_MANY_KEYS"


_ = sendable


@pytest.mark.parametrize("url", ["https://face1.be/hooks", "https://ab12.cafe/x", "https://hooks.ehr.test/x"])
def test_webhook_hex_looking_domain_names_are_allowed(monkeypatch, url):
    from app.config import get_settings
    from app.members.profile import ProfileUpdate
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "staging")
    assert ProfileUpdate(webhook_url=url).webhook_url == url
