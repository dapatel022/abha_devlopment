"""India member profiles (design §7.2), doctors, evidence metadata, protected contacts (plan 02 task 4)."""

import uuid

import pytest
from sqlalchemy import text

from app.security import contacts, crypto

LAB_PROFILE = {
    "legal_name": "Sahyadri Test Diagnostics – TEST ONLY",
    "address": {"line1": "12 Karve Road", "line2": "Near Test Chowk", "city": "Pune", "district": "Pune",
                "state": "MH", "pincode": "411004"},
    "ce_registration": {"number": "MH/CE/2024/00123", "state": "MH"},
    "location": {"latitude": 18.5074, "longitude": 73.8077},
    "opening_hours": [{"day": "MON", "opens": "07:00", "closes": "20:00"},
                      {"day": "SUN", "opens": "08:00", "closes": "13:00"}],
    "nabl_number": "MC-1234",
    "hfr_id": "IN2710000001",
}
CLINIC_PROFILE = {"address": {"line1": "4 Test Lane", "city": "Nashik", "state": "MH", "pincode": "422001"}}
DOCTOR = {"full_name": "Dr. Test Rao", "council": "SMC-MH", "registration_number": "2004/01/0123"}


def H(key):
    return {"X-API-Key": key.raw}


OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:test"}  # noqa: E731


async def _approve(owner_conn, member_id):
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED', verified_at = now(), "
                                  "verified_by = 'ops:test' WHERE id = :id"), {"id": member_id})


# ------------------------------------------------------------------ contacts
@pytest.mark.parametrize("raw", ["+91 98765 43210", "098765-43210", "9876543210", "91 9876543210", "(987) 654 3210"])
def test_normalise_phone_accepts_indian_mobiles(raw):
    assert contacts.normalise_phone(raw) == "+919876543210"


@pytest.mark.parametrize("raw", ["12345", "5876543210", "+1 415 555 0100", "98765432101", "", "९८७६५४३२१०"])
def test_normalise_phone_refuses_everything_else(raw):
    with pytest.raises(ValueError):
        contacts.normalise_phone(raw)


def test_normalise_email():
    assert contacts.normalise_email("  Asha.K@Example.IN ") == "asha.k@example.in"
    for bad in ("no-at-sign", "a@b", "two@@x.in", "a b@x.in"):
        with pytest.raises(ValueError):
            contacts.normalise_email(bad)


def test_protected_phone_has_no_plaintext():
    p = contacts.protect_phone("+919876543210")
    assert len(p.digest) == 64 and "9876543210" not in p.digest + p.encrypted
    assert crypto.decrypt(p.encrypted) == "+919876543210" and p.mask == "******3210"
    assert p.digest in contacts.phone_digests("+919876543210")
    assert contacts.protect_phone("+919876543210").digest == p.digest       # deterministic lookup
    assert contacts.protect_email("asha@example.in").mask == "a***@example.in"
    assert contacts.protect_email("asha@example.in").digest != contacts.protect_phone("+919876543210").digest


# ------------------------------------------------------------------ profiles
async def test_lab_profile_round_trip(client, make_member_key, owner_conn):
    lab = await make_member_key("LAB", "Sahyadri Test Diagnostics – TEST ONLY")
    r = await client.patch("/api/v1/members/me", json=LAB_PROFILE, headers=H(lab))
    assert r.status_code == 200, r.text
    me = (await client.get("/api/v1/members/me", headers=H(lab))).json()
    assert me["address"] == LAB_PROFILE["address"]
    assert me["ce_registration"] == LAB_PROFILE["ce_registration"]
    assert me["location"] == LAB_PROFILE["location"]
    assert me["opening_hours"] == LAB_PROFILE["opening_hours"]
    assert me["nabl_number"] == "MC-1234" and me["hfr_id"] == "IN2710000001"
    assert me["accepting_orders"] is False and me["missing_fields"] == []
    row = (await owner_conn.execute(text(
        "SELECT address_line1, pincode, state, ce_registration_number, latitude::text, longitude::text, "
        "opening_hours FROM members WHERE id = :id"), {"id": lab.member_id})).one()
    assert tuple(row)[:6] == ("12 Karve Road", "411004", "MH", "MH/CE/2024/00123", "18.507400", "73.807700")
    assert row.opening_hours == LAB_PROFILE["opening_hours"]


async def test_missing_fields_per_kind(client, make_member_key):
    lab = await make_member_key("LAB", "Empty Lab – TEST ONLY")
    clinic = await make_member_key("CLINIC", "Empty Clinic – TEST ONLY")
    app = await make_member_key("APP", "Empty App – TEST ONLY")
    assert (await client.get("/api/v1/members/me", headers=H(lab))).json()["missing_fields"] == [
        "address_line1", "city", "state", "pincode", "ce_registration_number", "ce_registration_state",
        "location", "opening_hours"]
    assert (await client.get("/api/v1/members/me", headers=H(clinic))).json()["missing_fields"] == [
        "address_line1", "city", "state", "pincode", "doctors"]
    assert (await client.get("/api/v1/members/me", headers=H(app))).json()["missing_fields"] == [
        "app_kind", "webhook_url"]
    await client.patch("/api/v1/members/me", json=CLINIC_PROFILE, headers=H(clinic))
    await client.post("/api/v1/members/me/doctors", json=DOCTOR, headers=H(clinic))
    assert (await client.get("/api/v1/members/me", headers=H(clinic))).json()["missing_fields"] == []
    r = await client.patch("/api/v1/members/me", json={"app_kind": "PHR", "webhook_url": "https://app.test/hooks"},
                           headers=H(app))
    assert r.status_code == 200 and r.json()["missing_fields"] == []


async def test_lab_fields_refused_for_clinic(client, make_member_key):
    clinic = await make_member_key("CLINIC", "Clinic – TEST ONLY")
    r = await client.patch("/api/v1/members/me", json={"nabl_number": "MC-1"}, headers=H(clinic))
    assert r.status_code == 422 and r.json()["detail"] == {
        "code": "FIELD_NOT_FOR_KIND", "message": "This field does not apply to this kind of member",
        "field": "nabl_number"}


@pytest.mark.parametrize("patch,field", [
    ({"location": {"latitude": 51.5, "longitude": -0.12}}, "location.latitude"),
    ({"address": {"line1": "x road", "city": "Pune", "state": "XX", "pincode": "411004"}}, "address.state"),
    ({"address": {"line1": "x road", "city": "Pune", "state": "MH", "pincode": "011004"}}, "address.pincode"),
    ({"opening_hours": [{"day": "MON", "opens": "20:00", "closes": "07:00"}]}, "opening_hours.0"),
    ({"hfr_id": "12345"}, "hfr_id"),
    ({"legal_name": None}, "legal_name"),
])
async def test_invalid_lab_values_are_422(client, make_member_key, patch, field):
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    r = await client.patch("/api/v1/members/me", json=patch, headers=H(lab))
    assert r.status_code == 422 and r.json()["detail"]["field"] == field, r.text


async def test_webhook_must_be_https(client, make_member_key):
    app = await make_member_key("APP", "App – TEST ONLY")
    r = await client.patch("/api/v1/members/me", json={"webhook_url": "http://app.test/hooks"}, headers=H(app))
    assert r.status_code == 422 and r.json()["detail"]["field"] == "webhook_url"
    ok = await client.patch("/api/v1/members/me", json={"webhook_url": "http://localhost:9000/hooks"}, headers=H(app))
    assert ok.status_code == 200  # ENVIRONMENT=test allows localhost


async def test_address_with_phone_number_is_400(client, make_member_key):
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    r = await client.patch("/api/v1/members/me", json={"address": {
        "line1": "call 98765 43210", "city": "Pune", "state": "MH", "pincode": "411004"}}, headers=H(lab))
    assert r.status_code == 400 and r.json()["detail"]["code"] == "IDENTIFIER_NOT_ALLOWED"
    assert "98765" not in r.text


async def test_pending_member_can_complete_profile(client, make_member_key):
    """R-02: PENDING members complete their own profile."""
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    me = (await client.get("/api/v1/members/me", headers=H(lab))).json()
    assert me["verification_status"] == "PENDING"
    assert (await client.patch("/api/v1/members/me", json=LAB_PROFILE, headers=H(lab))).status_code == 200


async def test_identity_change_after_approval_requires_reverification(client, make_member_key, owner_conn):
    """Review round 1 (V-C1): the member stays APPROVED for existing work (R-01); only new business stops."""
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    await client.patch("/api/v1/members/me", json=LAB_PROFILE, headers=H(lab))
    await _approve(owner_conn, lab.member_id)
    moved = {**LAB_PROFILE["address"], "line1": "99 New Road"}
    r = await client.patch("/api/v1/members/me", json={"address": moved}, headers=H(lab))
    assert r.status_code == 200 and r.json()["verification_status"] == "APPROVED"
    assert r.json()["reverification_required"] is True and r.json()["reverification_fields"] == ["address_line1"]
    row = (await owner_conn.execute(text("SELECT verified_by, reverification_required_at FROM members "
                                         "WHERE id = :id"), {"id": lab.member_id})).one()
    assert row.verified_by == "ops:test" and row.reverification_required_at is not None
    audit = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'member.reverification_required' AND subject_id = :id"),
        {"id": str(lab.member_id)})).scalar_one()
    assert audit == {"changed_fields": ["address_line1"]}


async def test_non_identity_change_keeps_approval(client, make_member_key, owner_conn):
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    await client.patch("/api/v1/members/me", json=LAB_PROFILE, headers=H(lab))
    await _approve(owner_conn, lab.member_id)
    r = await client.patch("/api/v1/members/me", json={
        "opening_hours": [{"day": "TUE", "opens": "09:00", "closes": "17:00"}]}, headers=H(lab))
    assert r.status_code == 200 and r.json()["verification_status"] == "APPROVED"
    assert r.json()["reverification_required"] is False
    audit = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'member.profile_updated' AND subject_id = :id "
        "ORDER BY occurred_at DESC LIMIT 1"), {"id": str(lab.member_id)})).scalar_one()
    assert audit == {"changed_fields": ["opening_hours"]}


# ------------------------------------------------------------------ doctors
async def test_doctor_add_and_duplicate_registration_is_409(client, make_member_key, owner_conn):
    clinic = await make_member_key("CLINIC", "Clinic – TEST ONLY")
    r = await client.post("/api/v1/members/me/doctors", json={**DOCTOR, "hpr_id": "71-1234-5678-9012"},
                          headers=H(clinic))
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["verification_status"] == "PENDING" and doc["hpr_id"] == "71123456789012" and doc["has_login"] is False
    row = (await owner_conn.execute(text("SELECT full_name, council, registration_number, member_id FROM doctors "
                                         "WHERE id = :id"), {"id": doc["id"]})).one()
    assert tuple(row) == ("Dr. Test Rao", "SMC-MH", "2004/01/0123", clinic.member_id)
    dup = await client.post("/api/v1/members/me/doctors", json=DOCTOR, headers=H(clinic))
    assert dup.status_code == 409 and dup.json()["detail"]["code"] == "DOCTOR_EXISTS"


async def test_doctors_only_for_clinics(client, make_member_key):
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    r = await client.post("/api/v1/members/me/doctors", json=DOCTOR, headers=H(lab))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "WRONG_MEMBER_KIND"


@pytest.mark.parametrize("council", ["MCI", "SMC-XX", "smc-mh", "SMC-MHX"])
async def test_unknown_council_is_422(client, make_member_key, council):
    clinic = await make_member_key("CLINIC", "Clinic – TEST ONLY")
    r = await client.post("/api/v1/members/me/doctors", json={**DOCTOR, "council": council}, headers=H(clinic))
    assert r.status_code == 422 and r.json()["detail"]["field"] == "council"


async def test_member_sees_only_its_own_doctors(client, make_member_key):
    a = await make_member_key("CLINIC", "Clinic A – TEST ONLY")
    b = await make_member_key("CLINIC", "Clinic B – TEST ONLY")
    await client.post("/api/v1/members/me/doctors", json=DOCTOR, headers=H(a))
    assert len((await client.get("/api/v1/members/me/doctors", headers=H(a))).json()["items"]) == 1
    assert (await client.get("/api/v1/members/me/doctors", headers=H(b))).json()["items"] == []


async def test_audit_never_holds_registration_numbers(client, make_member_key, owner_conn):
    clinic = await make_member_key("CLINIC", "Clinic – TEST ONLY")
    await client.post("/api/v1/members/me/doctors", json={**DOCTOR, "hpr_id": "71123456789012"}, headers=H(clinic))
    await client.patch("/api/v1/members/me", json={**CLINIC_PROFILE, "hfr_id": "IN2710000001"}, headers=H(clinic))
    dump = (await owner_conn.execute(text("SELECT string_agg(row_to_json(a)::text, ' ') FROM audit_events a")))\
        .scalar_one()
    for value in ("2004/01/0123", "71123456789012", "IN2710000001", "Test Rao", "Test Lane", "422001"):
        assert value not in dump


# ------------------------------------------------------------------ evidence
async def test_evidence_metadata_is_stored(client, make_member_key, owner_conn):
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    body = {"kind": "CE_REGISTRATION", "document_name": "ce-certificate.pdf", "content_type": "application/pdf",
            "size_bytes": 182_000, "sha256": "a" * 64}
    r = await client.post("/api/v1/members/me/evidence", json=body, headers=H(lab))
    assert r.status_code == 201, r.text
    listed = (await client.get("/api/v1/members/me/evidence", headers=H(lab))).json()["items"]
    assert [e["id"] for e in listed] == [r.json()["id"]]
    row = (await owner_conn.execute(text("SELECT kind, document_name, size_bytes, added_by_actor_type "
                                         "FROM member_evidence WHERE id = :id"), {"id": r.json()["id"]})).one()
    assert tuple(row) == ("CE_REGISTRATION", "ce-certificate.pdf", 182_000, "API_KEY")


async def test_evidence_name_with_phone_is_400(client, make_member_key):
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    r = await client.post("/api/v1/members/me/evidence", json={
        "kind": "OTHER", "document_name": "owner 9876543210.pdf", "content_type": "application/pdf",
        "size_bytes": 10}, headers=H(lab))
    assert r.status_code == 400 and r.json()["detail"]["code"] == "IDENTIFIER_NOT_ALLOWED"


async def test_evidence_for_another_clinics_doctor_is_404(client, make_member_key):
    a = await make_member_key("CLINIC", "Clinic A – TEST ONLY")
    b = await make_member_key("CLINIC", "Clinic B – TEST ONLY")
    doctor = (await client.post("/api/v1/members/me/doctors", json=DOCTOR, headers=H(a))).json()
    r = await client.post("/api/v1/members/me/evidence", json={
        "kind": "MEDICAL_COUNCIL_REGISTRATION", "doctor_id": doctor["id"], "document_name": "reg.pdf",
        "content_type": "application/pdf", "size_bytes": 10}, headers=H(b))
    assert r.status_code == 404 and r.json()["detail"]["code"] == "DOCTOR_NOT_FOUND"


async def test_evidence_rows_are_append_only_for_the_app_role(owner_conn):
    allowed = (await owner_conn.execute(text(
        "SELECT has_table_privilege('network_app', 'member_evidence', 'UPDATE'), "
        "has_table_privilege('network_app', 'member_evidence', 'DELETE'), "
        "has_table_privilege('network_app', 'doctors', 'DELETE')"))).one()
    assert tuple(allowed) == (False, False, False)


# ------------------------------------------------------------------ operator view
async def test_operator_sees_full_profile_with_doctors_and_evidence(client, operator_key, make_member_key):
    clinic = await make_member_key("CLINIC", "Clinic – TEST ONLY")
    await client.post("/api/v1/members/me/doctors", json=DOCTOR, headers=H(clinic))
    r = await client.post(f"/api/v1/admin/members/{clinic.member_id}/evidence", json={
        "kind": "OTHER", "document_name": "operator-call-notes.pdf", "content_type": "application/pdf",
        "size_bytes": 5}, headers=OP(operator_key))
    assert r.status_code == 201
    view = (await client.get(f"/api/v1/admin/members/{clinic.member_id}", headers=OP(operator_key))).json()
    assert view["profile"]["id"] == str(clinic.member_id)
    assert [d["full_name"] for d in view["doctors"]] == ["Dr. Test Rao"]
    assert view["evidence"][0]["added_by_actor_type"] == "API_KEY"
    missing = await client.get(f"/api/v1/admin/members/{uuid.uuid4()}", headers=OP(operator_key))
    assert missing.status_code == 404


# ------------------------------------------------------------------ security review fixes (2026-11-24)
@pytest.mark.parametrize("patch,column,old", [
    ({"webhook_url": "https://elsewhere.test/hooks"}, "webhook_url", "https://app.test/hooks"),
    ({"abdm_client_id": "OTHER_CLIENT"}, "abdm_client_id", "SBX_CLIENT"),
])
async def test_new_data_destination_waits_for_operator_approval(client, make_member_key, owner_conn, patch, column,
                                                                old):
    """Webhooks will carry order and result data. Review round 1 (V-C1): the new value is held as PENDING and
    the approved one keeps being used until the operator approves; the app keeps working meanwhile."""
    app = await make_member_key("APP", "App – TEST ONLY")
    await client.patch("/api/v1/members/me", json={"app_kind": "EHR", "webhook_url": "https://app.test/hooks",
                                                   "abdm_client_id": "SBX_CLIENT"}, headers=H(app))
    await _approve(owner_conn, app.member_id)
    r = await client.patch("/api/v1/members/me", json=patch, headers=H(app))
    assert r.status_code == 200 and r.json()["verification_status"] == "APPROVED"
    assert r.json()[column] == old and r.json()[f"pending_{column}"] == patch[column]
    # Review round 2 (R2-I5): a held change also sets the marker, so the operator sees it and new business waits.
    assert r.json()["reverification_required"] is True and r.json()["reverification_fields"] == [column]
    stored = (await owner_conn.execute(text(f"SELECT {column}, pending_{column} FROM members WHERE id = :id"),
                                       {"id": app.member_id})).one()
    assert tuple(stored) == (old, patch[column])


@pytest.mark.parametrize("kind", ["HFR_LOOKUP", "HPR_LOOKUP"])
async def test_members_cannot_record_registry_lookups(client, make_member_key, kind):
    clinic = await make_member_key("CLINIC", "Clinic – TEST ONLY")
    doctor = (await client.post("/api/v1/members/me/doctors", json=DOCTOR, headers=H(clinic))).json()
    r = await client.post("/api/v1/members/me/evidence", json={
        "kind": kind, "doctor_id": doctor["id"] if kind == "HPR_LOOKUP" else None, "document_name": "lookup.pdf",
        "content_type": "application/pdf", "size_bytes": 10}, headers=H(clinic))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "EVIDENCE_KIND_OPERATOR_ONLY"


async def test_evidence_records_who_supplied_it(client, operator_key, make_member_key, owner_conn):
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    mine = await client.post("/api/v1/members/me/evidence", json={
        "kind": "CE_REGISTRATION", "document_name": "ce.pdf", "content_type": "application/pdf",
        "size_bytes": 10}, headers=H(lab))
    ops = await client.post(f"/api/v1/admin/members/{lab.member_id}/evidence", json={
        "kind": "HFR_LOOKUP", "document_name": "hfr-registry-lookup.pdf", "content_type": "application/pdf",
        "size_bytes": 10}, headers=OP(operator_key))
    assert mine.status_code == 201 and mine.json()["source"] == "MEMBER"
    assert ops.status_code == 201 and ops.json()["source"] == "OPERATOR"
    view = (await client.get(f"/api/v1/admin/members/{lab.member_id}", headers=OP(operator_key))).json()
    assert {(e["kind"], e["source"]) for e in view["evidence"]} == {("CE_REGISTRATION", "MEMBER"),
                                                                    ("HFR_LOOKUP", "OPERATOR")}
    stored = dict((await owner_conn.execute(text("SELECT kind::text, source::text FROM member_evidence"))).all())
    assert stored == {"CE_REGISTRATION": "MEMBER", "HFR_LOOKUP": "OPERATOR"}
    audit = (await owner_conn.execute(text(
        "SELECT detail->>'source' FROM audit_events WHERE action = 'evidence.added' ORDER BY occurred_at"))).scalars()
    assert list(audit) == ["MEMBER", "OPERATOR"]
