"""Operator verification with evidence, suspension, the lab's accepting switch, and the live
"can receive orders" (design §7.3) and "sendable" (design §7.2) answers (plan 02 task 7)."""

import uuid

import pytest
from sqlalchemy import func, select, text

from tests.test_people import B, make_user, sign_in
from tests.test_profiles import CLINIC_PROFILE, DOCTOR, LAB_PROFILE

H = lambda k: {"X-API-Key": k.raw}  # noqa: E731
OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:test"}  # noqa: E731
CE_EVIDENCE = {"kind": "CE_REGISTRATION", "document_name": "ce.pdf", "content_type": "application/pdf",
               "size_bytes": 100}


_hfr_ids = iter(range(10_000_000, 99_999_999))


async def complete_lab(client, make_member_key, owner_conn, name="Lab – TEST ONLY"):
    lab = await make_member_key("LAB", name)
    # Plan 06 review round 1 (P-5): one approved lab per HFR id — each test lab gets its own.
    profile = {**LAB_PROFILE, "hfr_id": f"IN27{next(_hfr_ids):08d}"}
    assert (await client.patch("/api/v1/members/me", json=profile, headers=H(lab))).status_code == 200
    evidence = (await client.post("/api/v1/members/me/evidence", json=CE_EVIDENCE, headers=H(lab))).json()
    await owner_conn.execute(text("UPDATE members SET channel_confirmed_at = now() WHERE id = :id"),
                             {"id": lab.member_id})
    return lab, evidence["id"]


async def version(client, operator_key, member_id):
    """The profile version the operator saw (review round 1, D-I4: decisions name it)."""
    r = await client.get(f"/api/v1/admin/members/{member_id}", headers=OP(operator_key))
    return r.json()["profile_version"] if r.status_code == 200 else 1


async def decide(client, operator_key, member_id, decision="APPROVE", evidence_ids=(), note="Checked state CE register",
                 profile_version=None):
    if profile_version is None:
        profile_version = await version(client, operator_key, member_id)
    return await client.post(f"/api/v1/admin/members/{member_id}/verification", json={
        "decision": decision, "note": note, "evidence_ids": list(evidence_ids), "profile_version": profile_version},
        headers=OP(operator_key))


async def receivable_lab(client, make_member_key, owner_conn, operator_key, name="Lab – TEST ONLY"):
    lab, evidence_id = await complete_lab(client, make_member_key, owner_conn, name)
    assert (await decide(client, operator_key, lab.member_id, evidence_ids=[evidence_id])).status_code == 200
    r = await client.put("/api/v1/members/me/accepting-orders", json={"accepting": True}, headers=H(lab))
    assert r.status_code == 200, r.text
    # Plan 03: a lab with no priced test is incomplete and cannot receive (design §7.2, carry-forward).
    from tests.catalogue_helpers import load_seed, price
    await load_seed()
    await price(client, lab, "CBC", 30_000)
    return lab


async def eligibility(client, key):
    r = await client.get("/api/v1/members/me/eligibility", headers=H(key) if hasattr(key, "raw") else key)
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ verification
async def test_approval_requires_evidence_and_complete_profile(client, operator_key, make_member_key, owner_conn):
    empty = await make_member_key("LAB", "Empty Lab – TEST ONLY")
    r = await decide(client, operator_key, empty.member_id)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PROFILE_INCOMPLETE"
    lab, evidence_id = await complete_lab(client, make_member_key, owner_conn)
    r = await decide(client, operator_key, lab.member_id)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "EVIDENCE_REQUIRED"
    _other_lab, other_evidence = await complete_lab(client, make_member_key, owner_conn, "Other Lab – TEST ONLY")
    r = await decide(client, operator_key, lab.member_id, evidence_ids=[other_evidence])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "EVIDENCE_REQUIRED"
    r = await decide(client, operator_key, lab.member_id, evidence_ids=[evidence_id])
    assert r.status_code == 200 and r.json()["verification_status"] == "APPROVED"
    row = (await owner_conn.execute(text("SELECT verified_by, verification_note, verified_at FROM members "
                                         "WHERE id = :id"), {"id": lab.member_id})).one()
    assert row.verified_by == "ops:test" and row.verification_note == "Checked state CE register" and row.verified_at
    audit = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'member.verification_decided'"))).scalar_one()
    assert audit == {"decision": "APPROVE", "evidence_count": 1}


async def test_verification_note_never_in_audit(client, operator_key, make_member_key, owner_conn):
    lab, evidence_id = await complete_lab(client, make_member_key, owner_conn)
    await decide(client, operator_key, lab.member_id, evidence_ids=[evidence_id], note="Spoke to Mr Kulkarni")
    dump = (await owner_conn.execute(text("SELECT string_agg(row_to_json(a)::text, ' ') FROM audit_events a")))\
        .scalar_one()
    assert "Kulkarni" not in dump


async def test_note_is_required_and_guarded(client, operator_key, make_member_key, owner_conn):
    lab, evidence_id = await complete_lab(client, make_member_key, owner_conn)
    r = await decide(client, operator_key, lab.member_id, evidence_ids=[evidence_id], note="")
    assert r.status_code == 422
    r = await decide(client, operator_key, lab.member_id, evidence_ids=[evidence_id], note="owner 9876543210")
    assert r.status_code == 400 and r.json()["detail"]["code"] == "IDENTIFIER_NOT_ALLOWED"


async def test_rejection_needs_no_evidence_and_refuses_the_member(client, operator_key, make_member_key):
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    r = await decide(client, operator_key, lab.member_id, decision="REJECT", note="Not a registered lab")
    assert r.status_code == 200 and r.json()["verification_status"] == "REJECTED"
    assert (await client.get("/api/v1/members/me", headers=H(lab))).status_code == 403


async def test_doctor_verification_needs_that_doctors_evidence(client, operator_key, make_member_key, owner_conn):
    clinic = await make_member_key("CLINIC", "Clinic – TEST ONLY")
    doctor = (await client.post("/api/v1/members/me/doctors", json=DOCTOR, headers=H(clinic))).json()
    url = f"/api/v1/admin/members/{clinic.member_id}/doctors/{doctor['id']}/verification"
    member_evidence = (await client.post("/api/v1/members/me/evidence", json={**CE_EVIDENCE, "kind": "OTHER"},
                                         headers=H(clinic))).json()
    r = await client.post(url, json={"decision": "APPROVE", "note": "NMC register checked",
                                     "evidence_ids": [member_evidence["id"]],
                                     "profile_version": await version(client, operator_key, clinic.member_id)},
                          headers=OP(operator_key))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "EVIDENCE_REQUIRED"
    lookup = (await client.post(f"/api/v1/admin/members/{clinic.member_id}/evidence", json={
        "kind": "HPR_LOOKUP", "doctor_id": doctor["id"], "document_name": "hpr.pdf",
        "content_type": "application/pdf", "size_bytes": 5}, headers=OP(operator_key))).json()
    r = await client.post(url, json={"decision": "APPROVE", "note": "NMC register checked",
                                     "evidence_ids": [lookup["id"]],
                                     "profile_version": await version(client, operator_key, clinic.member_id)},
                          headers=OP(operator_key))
    assert r.status_code == 200 and r.json()["verification_status"] == "APPROVED"
    audit = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'doctor.verification_decided'"))).scalar_one()
    assert audit == {"doctor_id": doctor["id"], "decision": "APPROVE", "evidence_count": 1}
    other = await client.post(f"/api/v1/admin/members/{uuid.uuid4()}/doctors/{doctor['id']}/verification",
                              json={"decision": "REJECT", "note": "x x", "profile_version": 1},
                              headers=OP(operator_key))
    assert other.status_code == 404


# ------------------------------------------------------------------ can receive orders (§7.3)
async def test_can_receive_needs_all_four(client, operator_key, make_member_key, owner_conn):
    lab = await receivable_lab(client, make_member_key, owner_conn, operator_key)
    assert await eligibility(client, lab) == {"can_receive_orders": True, "can_send_orders": None, "reasons": []}


@pytest.mark.parametrize("sql,reason", [
    ("verification_status = 'PENDING'", "NOT_APPROVED"),
    ("channel_confirmed_at = NULL", "CHANNEL_NOT_CONFIRMED"),
    ("accepting_orders = false", "NOT_ACCEPTING_ORDERS"),
    ("suspended_at = now(), suspension_reason = 'COMPLAINT'", "SUSPENDED"),
])
async def test_each_gate_alone_stops_receiving(client, operator_key, make_member_key, owner_conn, sql, reason):
    lab = await receivable_lab(client, make_member_key, owner_conn, operator_key)
    await owner_conn.execute(text(f"UPDATE members SET {sql} WHERE id = :id"), {"id": lab.member_id})
    assert await eligibility(client, lab) == {"can_receive_orders": False, "can_send_orders": None,
                                              "reasons": [reason]}


async def test_suspension_flips_can_receive_and_back(client, operator_key, make_member_key, owner_conn):
    lab = await receivable_lab(client, make_member_key, owner_conn, operator_key)
    r = await client.post(f"/api/v1/admin/members/{lab.member_id}/suspend", json={"reason": "COMPLAINT"},
                          headers=OP(operator_key))
    assert r.status_code == 200 and r.json()["suspended"] is True
    assert (await eligibility(client, lab))["reasons"] == ["SUSPENDED"]
    assert (await client.get("/api/v1/members/me", headers=H(lab))).status_code == 200  # R-01
    r = await client.post(f"/api/v1/admin/members/{lab.member_id}/unsuspend", headers=OP(operator_key))
    assert r.status_code == 200 and r.json()["suspended"] is False and r.json()["verification_status"] == "APPROVED"
    assert (await eligibility(client, lab))["can_receive_orders"] is True
    actions = (await owner_conn.execute(text(
        "SELECT action, detail FROM audit_events WHERE action LIKE 'member.%suspended' ORDER BY occurred_at"))).all()
    # Plan 07 review round 1 (security M-6): a LAB's suspension records its billing stage at that moment.
    assert [(a.action, a.detail) for a in actions] == [("member.suspended", {"reason": "COMPLAINT",
                                                                             "billing_stage": "CLEAR"}),
                                                       # review round 3 (spec M-4): the lifting names the reason
                                                       # lifted, the lab's billing stage and its unpaid money
                                                       ("member.unsuspended", {"lifted_reason": "COMPLAINT",
                                                                               "billing_stage": "CLEAR",
                                                                               "unpaid_paise": 0})]


async def test_rejected_member_never_receives(client, operator_key, make_member_key, owner_conn):
    lab, _ = await complete_lab(client, make_member_key, owner_conn)  # REJECT only from PENDING (review round 1)
    assert (await decide(client, operator_key, lab.member_id, decision="REJECT",
                         note="Licence withdrawn")).status_code == 200
    view = (await client.get(f"/api/v1/admin/members/{lab.member_id}", headers=OP(operator_key))).json()
    assert view["eligibility"] == {"can_receive_orders": False, "can_send_orders": None,
                                   "reasons": ["NOT_APPROVED", "NOT_ACCEPTING_ORDERS", "NO_PRICED_TESTS"]}


async def test_can_receive_clause_matches_function(client, operator_key, make_member_key, owner_conn):
    from app.db import SessionLocal
    from app.members.eligibility import lab_can_receive, lab_can_receive_clause, priced_test_count
    from app.members.models import Member
    labs = [await receivable_lab(client, make_member_key, owner_conn, operator_key, f"Lab {i} – TEST ONLY")
            for i in range(4)]
    await owner_conn.execute(text("UPDATE members SET accepting_orders = false WHERE id = :id"),
                             {"id": labs[1].member_id})
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'OTHER' "
                                  "WHERE id = :id"), {"id": labs[2].member_id})
    await make_member_key("CLINIC", "Clinic – TEST ONLY")
    async with SessionLocal() as s:
        in_sql = set((await s.execute(select(Member.id).where(lab_can_receive_clause()))).scalars())
        in_python = {m.id for m in (await s.execute(select(Member))).scalars() if lab_can_receive(
            m, priced_tests=await priced_test_count(s, m.id)).ok}
        assert in_sql == in_python == {labs[0].member_id, labs[3].member_id}
        assert (await s.execute(select(func.count()).select_from(Member))).scalar_one() == 5


async def test_staff_cannot_toggle_accepting_orders(client, operator_key, make_member_key, owner_conn):
    lab = await receivable_lab(client, make_member_key, owner_conn, operator_key)
    await make_user(lab.member_id, role="LAB_STAFF")
    staff = (await sign_in(client))["session_token"]
    r = await client.put("/api/v1/members/me/accepting-orders", json={"accepting": False}, headers=B(staff))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "ROLE_NOT_ALLOWED"
    assert (await eligibility(client, B(staff)))["can_receive_orders"] is True


async def test_accepting_switch_is_for_labs_and_audited(client, operator_key, make_member_key, owner_conn):
    lab = await receivable_lab(client, make_member_key, owner_conn, operator_key)
    await client.put("/api/v1/members/me/accepting-orders", json={"accepting": False}, headers=H(lab))
    changes = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'member.accepting_orders_changed' ORDER BY occurred_at")))\
        .scalars().all()
    assert changes == [{"accepting": True}, {"accepting": False}]
    clinic = await make_member_key("CLINIC", "Clinic – TEST ONLY")
    r = await client.put("/api/v1/members/me/accepting-orders", json={"accepting": True}, headers=H(clinic))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "WRONG_MEMBER_KIND"


async def test_channel_cannot_be_confirmed_by_operator_but_can_be_revoked(client, operator_key, make_member_key,
                                                                         owner_conn):
    lab = await receivable_lab(client, make_member_key, owner_conn, operator_key)
    r = await client.post(f"/api/v1/admin/members/{lab.member_id}/channel/revoke", headers=OP(operator_key))
    assert r.status_code == 200 and r.json()["channel_confirmed"] is False
    assert (await eligibility(client, lab))["reasons"] == ["CHANNEL_NOT_CONFIRMED"]
    for path in ("channel/confirm", "channel"):
        r = await client.post(f"/api/v1/admin/members/{lab.member_id}/{path}", headers=OP(operator_key))
        assert r.status_code in (404, 405)


# ------------------------------------------------------------------ sendable (§7.2)
async def approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn, name="Clinic – TEST ONLY"):
    clinic = await make_member_key("CLINIC", name)
    await client.patch("/api/v1/members/me", json=CLINIC_PROFILE, headers=H(clinic))
    doctor = (await client.post("/api/v1/members/me/doctors", json=DOCTOR, headers=H(clinic))).json()
    evidence = (await client.post("/api/v1/members/me/evidence", json={**CE_EVIDENCE, "kind": "OTHER"},
                                  headers=H(clinic))).json()
    await owner_conn.execute(text("UPDATE members SET channel_confirmed_at = now() WHERE id = :id"),
                             {"id": clinic.member_id})
    assert (await decide(client, operator_key, clinic.member_id, evidence_ids=[evidence["id"]])).status_code == 200
    await owner_conn.execute(text("UPDATE doctors SET verification_status = 'APPROVED' WHERE id = :id"),
                             {"id": doctor["id"]})
    return clinic, doctor["id"]


async def sendable(client, key, **params):
    r = await client.get("/api/v1/members/me/sendability", params=params, headers=H(key))
    assert r.status_code == 200, r.text
    return r.json()


async def test_clinic_sendability_rules(client, operator_key, make_member_key, owner_conn):
    clinic, doctor_id = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn)
    assert await sendable(client, clinic, doctor_id=doctor_id) == {"ok": True, "reasons": []}
    assert await eligibility(client, clinic) == {"can_receive_orders": None, "can_send_orders": True, "reasons": []}
    assert (await sendable(client, clinic))["reasons"] == ["DOCTOR_REQUIRED"]
    _other, other_doctor = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn,
                                                            "Other Clinic – TEST ONLY")
    assert (await sendable(client, clinic, doctor_id=other_doctor))["reasons"] == ["DOCTOR_NOT_IN_CLINIC"]
    await owner_conn.execute(text("UPDATE doctors SET verification_status = 'PENDING' WHERE id = :id"),
                             {"id": doctor_id})
    assert (await sendable(client, clinic, doctor_id=doctor_id))["reasons"] == ["DOCTOR_NOT_APPROVED"]
    await owner_conn.execute(text("UPDATE doctors SET verification_status = 'APPROVED' WHERE id = :id"),
                             {"id": doctor_id})
    # Review round 2 (R2-I2): clinics never pay, so NON_PAYMENT is refused for them; COMPLAINT is a real reason.
    assert (await client.post(f"/api/v1/admin/members/{clinic.member_id}/suspend", json={"reason": "COMPLAINT"},
                              headers=OP(operator_key))).status_code == 200
    assert await sendable(client, clinic, doctor_id=doctor_id) == {"ok": False, "reasons": ["SUSPENDED"]}


async def test_app_sendable_only_with_authorisation(client, operator_key, make_member_key, owner_conn):
    clinic, doctor_id = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn)
    app = await make_member_key("APP", "Test EHR – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED', channel_confirmed_at = now() "
                                  "WHERE id = :id"), {"id": app.member_id})
    params = {"clinic_id": str(clinic.member_id), "doctor_id": doctor_id}
    assert await sendable(client, app, **params) == {"ok": False, "reasons": ["APP_NOT_AUTHORISED"]}
    grant = (await client.post("/api/v1/members/me/app-authorisations",
                               json={"app_member_id": str(app.member_id)}, headers=H(clinic))).json()
    assert await sendable(client, app, **params) == {"ok": True, "reasons": []}
    await client.post(f"/api/v1/members/me/app-authorisations/{grant['id']}/revoke", headers=H(clinic))
    assert await sendable(client, app, **params) == {"ok": False, "reasons": ["APP_NOT_AUTHORISED"]}
    # review round 1 (V-I2): only a family (PHR) app may send without naming a clinic
    assert await sendable(client, app) == {"ok": False, "reasons": ["CLINIC_REQUIRED"]}


async def test_unauthorised_app_learns_nothing_about_a_clinic(client, operator_key, make_member_key, owner_conn):
    clinic, doctor_id = await approved_clinic_with_doctor(client, operator_key, make_member_key, owner_conn)
    await client.post(f"/api/v1/admin/members/{clinic.member_id}/suspend", json={"reason": "OTHER"},
                      headers=OP(operator_key))
    app = await make_member_key("APP", "Test EHR – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED', channel_confirmed_at = now() "
                                  "WHERE id = :id"), {"id": app.member_id})
    for clinic_id in (clinic.member_id, uuid.uuid4()):
        assert await sendable(client, app, clinic_id=str(clinic_id), doctor_id=doctor_id) == {
            "ok": False, "reasons": ["APP_NOT_AUTHORISED"]}


async def test_labs_are_never_senders(client, operator_key, make_member_key, owner_conn):
    lab = await receivable_lab(client, make_member_key, owner_conn, operator_key)
    assert await sendable(client, lab) == {"ok": False, "reasons": ["NOT_A_SENDER"]}
