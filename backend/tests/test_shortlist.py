"""Plan 03 task 5: a doctor's personal shortlist of trusted labs (design §5). It MARKS entries in the lab list and
never changes their order; it belongs to one doctor in one clinic."""

from sqlalchemy import text

from tests.catalogue_helpers import H
from tests.test_lab_list import (
    KORAMANGALA,
    TESTS,
    _three_labs,
    approved_app,
    approved_clinic,
    authorise,
    lab_list,
)
from tests.test_people import B, make_user, sign_in


async def add_doctor(owner_conn, clinic_id, registration="KA/1"):
    return (await owner_conn.execute(text(
        "INSERT INTO doctors (member_id, full_name, council, registration_number, verification_status) "
        "VALUES (:m, 'Dr. Test Rao', 'NMC', :r, 'APPROVED') RETURNING id"), {"m": clinic_id, "r": registration})
    ).scalar_one()


async def doctor_session(client, owner_conn, clinic_id, phone, registration="KA/1", role="DOCTOR"):
    doctor_id = await add_doctor(owner_conn, clinic_id, registration)
    user_id, _ = await make_user(clinic_id, role=role, phone="+91" + phone, full_name="Dr. Test Rao")
    await owner_conn.execute(text("UPDATE doctors SET user_id = :u, first_login_linked_at = now() WHERE id = :d"),
                             {"u": user_id, "d": doctor_id})
    return doctor_id, (await sign_in(client, phone, "+91" + phone))["session_token"]


async def test_doctor_shortlists_a_lab(client, make_member_key, owner_conn):
    _near, _mid, far = await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    doctor_id, session = await doctor_session(client, owner_conn, clinic.member_id, "9000050301")
    r = await client.post("/api/v1/lab-shortlist", json={"lab_id": str(far.member_id)},
                          headers={**B(session), "Idempotency-Key": "shortlist-001"})
    assert r.status_code == 201, r.text
    assert r.json()["lab_id"] == str(far.member_id) and r.json()["doctor_id"] == str(doctor_id)
    again = await client.post("/api/v1/lab-shortlist", json={"lab_id": str(far.member_id)}, headers=B(session))
    assert again.status_code == 201 and again.json()["id"] == r.json()["id"]  # already there: the same entry
    listed = (await client.get("/api/v1/lab-shortlist", headers=B(session))).json()
    assert [i["lab_id"] for i in listed["items"]] == [str(far.member_id)]
    assert listed["items"][0]["can_receive_orders"] is True
    audits = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'shortlist.added'"))).scalars().all()
    assert audits == [{"entry_id": r.json()["id"], "doctor_id": str(doctor_id), "lab_member_id": str(far.member_id)}]


async def test_shortlist_marks_but_never_reorders(client, make_member_key, owner_conn):
    near, mid, far = await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    _doctor_id, session = await doctor_session(client, owner_conn, clinic.member_id, "9000050311")
    params = {"tests": TESTS, "pincode": KORAMANGALA}
    before = {sort: [i["lab_id"] for i in (await lab_list(client, B(session), sort=sort, **params))["items"]]
              for sort in ("distance", "price")}
    for lab in (far, mid):  # the farthest and the most expensive
        await client.post("/api/v1/lab-shortlist", json={"lab_id": str(lab.member_id)}, headers=B(session))
    for sort in ("distance", "price"):
        body = await lab_list(client, B(session), sort=sort, **params)
        assert [i["lab_id"] for i in body["items"]] == before[sort]
        marks = {i["lab_id"]: i["doctor_shortlisted"] for i in body["items"]}
        assert marks == {str(near.member_id): False, str(mid.member_id): True, str(far.member_id): True}
    # Without a doctor, entries carry no mark at all.
    assert {i["doctor_shortlisted"] for i in (await lab_list(client, clinic, **params))["items"]} == {None}


async def test_staff_see_marks_but_cannot_edit(client, make_member_key, owner_conn):
    _near, _mid, far = await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    doctor_id, doctor = await doctor_session(client, owner_conn, clinic.member_id, "9000050321")
    await client.post("/api/v1/lab-shortlist", json={"lab_id": str(far.member_id)}, headers=B(doctor))
    await make_user(clinic.member_id, role="CLINIC_STAFF", phone="+919000050322", full_name="Staff Test")
    staff = (await sign_in(client, "9000050322", "+919000050322"))["session_token"]
    r = await client.post("/api/v1/lab-shortlist", json={"lab_id": str(far.member_id), "doctor_id": str(doctor_id)},
                          headers=B(staff))
    assert r.status_code == 403
    r = await client.post(f"/api/v1/lab-shortlist/{far.member_id}/remove", headers=B(staff))
    assert r.status_code == 403
    body = await lab_list(client, B(staff), tests=TESTS, pincode=KORAMANGALA, doctor_id=str(doctor_id))
    assert {i["lab_id"]: i["doctor_shortlisted"] for i in body["items"]}[str(far.member_id)] is True


async def test_admin_who_is_not_a_doctor_cannot_edit(client, make_member_key, owner_conn):
    _near, _mid, far = await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    await make_user(clinic.member_id, role="CLINIC_ADMIN", phone="+919000050331", full_name="Admin Test")
    admin = (await sign_in(client, "9000050331", "+919000050331"))["session_token"]
    r = await client.post("/api/v1/lab-shortlist", json={"lab_id": str(far.member_id)}, headers=B(admin))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "NOT_A_DOCTOR"
    # A self-linked admin (the solo doctor-admin) is a doctor.
    _doctor_id, linked = await doctor_session(client, owner_conn, clinic.member_id, "9000050332", "KA/2",
                                              role="CLINIC_ADMIN")
    r = await client.post("/api/v1/lab-shortlist", json={"lab_id": str(far.member_id)}, headers=B(linked))
    assert r.status_code == 201, r.text


async def test_clinic_key_names_the_doctor(client, make_member_key, owner_conn):
    _near, _mid, far = await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    other = await approved_clinic(make_member_key, owner_conn, "Other Clinic – TEST ONLY")
    doctor_id = await add_doctor(owner_conn, clinic.member_id)
    other_doctor = await add_doctor(owner_conn, other.member_id, "KA/9")
    r = await client.post("/api/v1/lab-shortlist", json={"lab_id": str(far.member_id)}, headers=H(clinic))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "DOCTOR_REQUIRED"
    r = await client.post("/api/v1/lab-shortlist", json={"lab_id": str(far.member_id), "doctor_id": str(other_doctor)},
                          headers=H(clinic))
    assert r.status_code == 404 and r.json()["detail"]["code"] == "DOCTOR_NOT_FOUND"
    r = await client.post("/api/v1/lab-shortlist", json={"lab_id": str(far.member_id), "doctor_id": str(doctor_id)},
                          headers=H(clinic))
    assert r.status_code == 201
    listed = await client.get("/api/v1/lab-shortlist", params={"doctor_id": str(doctor_id)}, headers=H(clinic))
    assert [i["lab_id"] for i in listed.json()["items"]] == [str(far.member_id)]
    # Another clinic's key cannot read this doctor's shortlist.
    r = await client.get("/api/v1/lab-shortlist", params={"doctor_id": str(doctor_id)}, headers=H(other))
    assert r.status_code == 404


async def test_app_needs_authorisation(client, make_member_key, owner_conn):
    _near, _mid, far = await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    doctor_id = await add_doctor(owner_conn, clinic.member_id)
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR App – TEST ONLY")
    body = {"lab_id": str(far.member_id), "doctor_id": str(doctor_id), "clinic_id": str(clinic.member_id)}
    r = await client.post("/api/v1/lab-shortlist", json=body, headers=H(ehr))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "APP_NOT_AUTHORISED"
    await authorise(owner_conn, clinic.member_id, ehr.member_id)
    assert (await client.post("/api/v1/lab-shortlist", json=body, headers=H(ehr))).status_code == 201
    phr = await approved_app(make_member_key, owner_conn, "PHR", "Family App – TEST ONLY")
    assert (await client.post("/api/v1/lab-shortlist", json=body, headers=H(phr))).status_code == 403
    # The app sees the mark when it asks for that doctor.
    marks = await lab_list(client, ehr, tests=TESTS, pincode=KORAMANGALA, clinic_id=str(clinic.member_id),
                           doctor_id=str(doctor_id))
    assert {i["lab_id"]: i["doctor_shortlisted"] for i in marks["items"]}[str(far.member_id)] is True


async def test_only_approved_labs_can_be_shortlisted(client, make_member_key, owner_conn):
    clinic = await approved_clinic(make_member_key, owner_conn)
    _doctor_id, session = await doctor_session(client, owner_conn, clinic.member_id, "9000050341")
    pending_lab = await make_member_key("LAB", "Pending Lab – TEST ONLY")
    r = await client.post("/api/v1/lab-shortlist", json={"lab_id": str(pending_lab.member_id)}, headers=B(session))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "LAB_NOT_AVAILABLE"
    r = await client.post("/api/v1/lab-shortlist", json={"lab_id": str(clinic.member_id)}, headers=B(session))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "LAB_NOT_AVAILABLE"


async def test_remove_and_per_doctor_scope(client, make_member_key, owner_conn):
    _near, _mid, far = await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    _a, doc_a = await doctor_session(client, owner_conn, clinic.member_id, "9000050351", "KA/A")
    doc_b_id, doc_b = await doctor_session(client, owner_conn, clinic.member_id, "9000050352", "KA/B")
    await client.post("/api/v1/lab-shortlist", json={"lab_id": str(far.member_id)}, headers=B(doc_a))
    assert (await client.get("/api/v1/lab-shortlist", headers=B(doc_b))).json()["items"] == []
    marks = await lab_list(client, B(doc_b), tests=TESTS, pincode=KORAMANGALA)
    assert {i["doctor_shortlisted"] for i in marks["items"]} == {False}
    # Doctor B cannot act as doctor A by naming A's record.
    r = await client.get("/api/v1/lab-shortlist", params={"doctor_id": str(_a)}, headers=B(doc_b))
    assert r.status_code == 403
    removed = await client.post(f"/api/v1/lab-shortlist/{far.member_id}/remove", headers=B(doc_a))
    assert removed.status_code == 200 and removed.json()["removed"] is True
    assert (await client.get("/api/v1/lab-shortlist", headers=B(doc_a))).json()["items"] == []
    readd = await client.post("/api/v1/lab-shortlist", json={"lab_id": str(far.member_id)}, headers=B(doc_a))
    assert readd.status_code == 201
    rows = (await owner_conn.execute(text("SELECT count(*), count(removed_at) FROM doctor_lab_shortlist"))).one()
    assert tuple(rows) == (2, 1)  # removed, never deleted
    assert (await owner_conn.execute(text(
        "SELECT has_table_privilege('network_app', 'doctor_lab_shortlist', 'DELETE')"))).scalar_one() is False
    assert doc_b_id


async def test_list_marks_use_the_same_gate_as_the_shortlist(client, make_member_key, owner_conn, operator_key):
    """Automated commit review (2026-11-25): the list's marks must not be a side door to a colleague's shortlist.
    One gate (shortlist.resolve_doctor) for reading marks and for editing."""
    _near, _mid, far = await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    doc_a_id, doc_a = await doctor_session(client, owner_conn, clinic.member_id, "9000050361", "KA/A")
    _doc_b_id, doc_b = await doctor_session(client, owner_conn, clinic.member_id, "9000050362", "KA/B")
    await client.post("/api/v1/lab-shortlist", json={"lab_id": str(far.member_id)}, headers=B(doc_a))
    params = {"tests": TESTS, "pincode": KORAMANGALA}
    r = await client.get("/api/v1/lab-list", params={**params, "doctor_id": str(doc_a_id)}, headers=B(doc_b))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "NOT_YOUR_DOCTOR_RECORD", r.text
    # Another clinic's key naming this doctor: not found (no cross-clinic reads).
    other = await approved_clinic(make_member_key, owner_conn, "Other Clinic – TEST ONLY")
    r = await client.get("/api/v1/lab-list", params={**params, "doctor_id": str(doc_a_id)}, headers=H(other))
    assert r.status_code == 404
    # A family app has no doctors; the operator does not read doctors' shortlists.
    phr = await approved_app(make_member_key, owner_conn, "PHR", "Family App – TEST ONLY")
    r = await client.get("/api/v1/lab-list", params={**params, "doctor_id": str(doc_a_id)}, headers=H(phr))
    assert r.status_code == 403
    r = await client.get("/api/v1/lab-list", params={**params, "doctor_id": str(doc_a_id)},
                         headers={"X-API-Key": operator_key.raw, "X-Actor-Id": "ops:test"})
    assert r.status_code == 403
    # The clinic's own key may name its doctor (its EHR acting for the doctor).
    marks = await lab_list(client, clinic, doctor_id=str(doc_a_id), **params)
    assert {i["lab_id"]: i["doctor_shortlisted"] for i in marks["items"]}[str(far.member_id)] is True
