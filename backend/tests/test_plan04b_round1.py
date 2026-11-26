"""Plan 04B review round 1: regression tests for every Critical / Important finding and the minors fixed now, written
BEFORE the fixes (each was watched failing). Coordinator rulings O-1..O-6 are in
docs/superpowers/specs/2026-11-26-amendments-results.md."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import text

from tests.orders_helpers import (
    B,
    approved_app,
    authorise,
    body,
    count,
    key_headers,
    messages_to,
    place,
    world,
)
from tests.results_helpers import PDF, H, add_report, at_sample, correct, lab_staff, upload, values_for
from tests.test_critical_alerts import _backdate_alert, _critical_order, _sweep
from tests.test_patient_links import open_order
from tests.test_people import make_user


async def _q(owner_conn, sql, **params):
    return (await owner_conn.execute(text(sql), params)).one()


async def _attention(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT attention FROM orders WHERE id = :o"), {"o": order_id})).scalar_one()


# =========================================================================== C-1 — no big body parsed before sign-in


@pytest.mark.parametrize("content_type, payload", [
    ("application/json", b"[" + b"[]," * (700 * 1024) + b"[]]"),
    ("application/x-www-form-urlencoded", b"a=" + b"b" * (2 * 1024 * 1024)),
])
async def test_a_raised_limit_route_never_reads_a_json_or_form_body(client, monkeypatch, content_type, payload):
    import app.errors as errors
    calls: list[int] = []
    real = errors._has_nul
    monkeypatch.setattr(errors, "_has_nul", lambda v: calls.append(1) or real(v))
    import json as jsonlib
    parsed: list[int] = []
    orig = jsonlib.loads
    monkeypatch.setattr(jsonlib, "loads", lambda *a, **k: parsed.append(1) or orig(*a, **k))
    assert len(payload) > 1_048_576
    order_id = uuid.uuid4()
    # No credentials at all: refused before the body is read or parsed.
    r = await client.post(f"/api/v1/lab/orders/{order_id}/report-files", content=payload,
                          headers={"Content-Type": content_type})
    during = (list(calls), list(parsed))                                # before the test itself parses the answer
    assert r.status_code == 415 and r.json()["detail"]["code"] == "REPORT_NOT_PDF", r.text
    assert during == ([], [])


async def test_only_the_upload_route_raises_the_body_limit():
    from app.main import create_app
    app = create_app()
    raised = []

    def walk(routes):
        for route in routes:
            limit = getattr(route, "max_body_size", None)
            if limit is not None and limit > 1_048_576:
                raised.append(route.path)
            inner = getattr(route, "original_router", None) or getattr(route, "routes", None)
            if inner is not None and inner is not routes:
                walk(getattr(inner, "routes", inner))
    walk(app.routes)
    assert raised == ["/api/v1/lab/orders/{order_id}/report-files"], raised


# =========================================================================== I-1 — ABHA: the latest answer wins


async def test_abha_latest_answer_wins_and_a_withdrawal_leaves_nothing_to_publish(client, make_member_key, owner_conn,
                                                                                  monkeypatch):
    from app.config import get_settings
    from app.db import SessionLocal
    from app.results import abha
    phone = "+919812301001"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone,
                                  patient={"full_name": "Meena Test", "phone": phone, "age_years": 42, "sex": "FEMALE",
                                           "abha_number": "91-2345-6789-0123"})
    await owner_conn.execute(text("UPDATE members SET hfr_id = 'IN2910000001' WHERE id = :m"), {"m": w.near.member_id})
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    patient = await open_order(client, phone)
    ask = (await client.get("/api/v1/patient/order/abha", headers=patient)).json()
    assert ask["abha_mask"] == "XXXX-XXXX-XX-0123"                      # minor (spec M-11): which ABHA number
    await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=patient)
    got = (await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)).json()
    assert (got["decision"], got["publish_status"]) == ("DECLINED", "NOT_REQUESTED")
    # Publish state is not stored on the append-only rows (it could never follow "latest wins").
    columns = set((await owner_conn.execute(text("SELECT column_name FROM information_schema.columns WHERE "
                                                 "table_name = 'abha_agreements'"))).scalars())
    assert "publish_status" not in columns
    async with SessionLocal() as s:
        assert await abha.publishable(s, uuid.UUID(order_id)) is False
    # The handler re-checks the LATEST answer at send time: with ABDM switched on it still publishes nothing.
    monkeypatch.setattr(get_settings(), "ABDM_ENABLED", True)
    async with SessionLocal() as s:
        await abha.publish_requested(s, {"order_id": order_id, "report_id": rep["id"]})   # no RuntimeError


# =========================================================================== I-2 — the download re-checks the requester


async def _ehr_order(client, make_member_key, owner_conn, phone):
    w = await world(client, make_member_key, owner_conn)
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    await authorise(owner_conn, w.clinic.member_id, ehr.member_id)
    o = await place(client, key_headers(ehr), {**body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone),
                                                "clinic_id": str(w.clinic.member_id)})
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
    rep = await add_report(client, H(w.near), o["id"], ["CBC", "HBA1C", "LIPID"])
    return w, ehr, o["id"], rep


async def _link(client, path, headers):
    r = await client.post(path, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["url"]


async def test_a_download_link_dies_with_the_credential_that_asked(client, make_member_key, owner_conn):
    w, ehr, order_id, rep = await _ehr_order(client, make_member_key, owner_conn, "+919812301011")
    path = f"/api/v1/orders/{order_id}/results/{rep['id']}/download-link"
    # The clinic de-authorises the EHR: its link stops at once.
    url = await _link(client, path, key_headers(ehr))
    await owner_conn.execute(text("UPDATE app_authorisations SET revoked_at = now() WHERE app_member_id = :a"),
                             {"a": ehr.member_id})
    assert (await client.get(url)).status_code == 404
    # A revoked key's link stops.
    url = await _link(client, path, key_headers(w.clinic))
    await owner_conn.execute(text("UPDATE api_keys SET is_active = false, revoked_at = now() WHERE id = :k"),
                             {"k": w.clinic.id})
    assert (await client.get(url)).status_code == 404
    # A dashboard membership revoked after the link was issued.
    staff = await lab_staff(client, w.near.member_id)
    url = await _link(client, f"/api/v1/lab/orders/{order_id}/results/{rep['id']}/download-link", staff)
    assert (await client.get(url)).status_code == 200
    await owner_conn.execute(text("UPDATE memberships SET revoked_at = now() WHERE member_id = :m AND role = "
                                  "'LAB_STAFF'"), {"m": w.near.member_id})
    assert (await client.get(url)).status_code == 404


async def test_a_patient_download_link_dies_with_the_patients_link(client, make_member_key, owner_conn):
    phone = "+919812301021"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    patient = await open_order(client, phone)
    url = await _link(client, f"/api/v1/patient/order/results/{rep['id']}/download-link", patient)
    assert (await client.get(url)).status_code == 200
    await add_report(client, H(w.near), order_id, ["HBA1C"])            # a new RESULT link replaces the old one
    assert (await client.get(url)).status_code == 404


# =========================================================================== I-3 — no connection held during the storage check


async def test_the_download_holds_no_connection_or_lock_while_it_checks_storage(client, make_member_key, owner_conn,
                                                                                 monkeypatch):
    from app.db import get_engine
    from app.storage import s3
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    url = await _link(client, f"/api/v1/orders/{order_id}/results/{rep['id']}/download-link", key_headers(w.clinic))
    seen = []
    real = s3.S3Client.head

    async def watched(self, key):
        seen.append(get_engine().pool.checkedout())
        seen.append((await owner_conn.execute(text(
            "SELECT count(*) FROM pg_locks l JOIN pg_class c ON c.oid = l.relation WHERE c.relname = 'file_links' "
            "AND l.mode = 'RowShareLock'"))).scalar_one())
        return await real(self, key)

    monkeypatch.setattr(s3.S3Client, "head", watched)
    r = await client.get(url)
    assert r.status_code == 200 and r.content == PDF
    assert seen == [0, 0], seen
    assert (await _q(owner_conn, "SELECT uses FROM file_links")).uses == 1     # still counted and audited


# =========================================================================== I-4 — the database ties files and children to their order


async def test_a_file_of_another_order_of_the_same_lab_is_refused(client, make_member_key, owner_conn):
    w, order_x = await at_sample(client, make_member_key, owner_conn, phone="+919812301031")
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                        phone="+919812301032"))
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
    file_of_y = (await upload(client, H(w.near), o["id"]))["file_id"]
    r = await add_report(client, H(w.near), order_x, ["CBC"], file_id=file_of_y, expect=404)
    assert r["detail"]["code"] == "FILE_NOT_FOUND"


async def test_a_file_older_than_the_attach_window_is_refused(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    file_id = (await upload(client, H(w.near), order_id))["file_id"]
    await owner_conn.execute(text("UPDATE report_files SET created_at = now() - interval '25 hours' WHERE id = :f"),
                             {"f": file_id})
    r = await add_report(client, H(w.near), order_id, ["CBC"], file_id=file_id, expect=409)
    assert r["detail"]["code"] == "FILE_EXPIRED"


async def test_the_database_ties_a_reports_file_tests_and_alerts_to_its_order(client, make_member_key, owner_conn):
    w, order_x = await at_sample(client, make_member_key, owner_conn, phone="+919812301041")
    rep = await add_report(client, H(w.near), order_x, ["CBC"])
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                        phone="+919812301042"))
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
    other_file = (await upload(client, H(w.near), o["id"]))["file_id"]
    send = (await _q(owner_conn, "SELECT current_send_id FROM orders WHERE id = :o", o=order_x)).current_send_id
    with pytest.raises(Exception, match="fk_order_reports_file_order_lab"):
        await owner_conn.execute(text(
            "INSERT INTO order_reports (order_id, send_id, lab_member_id, version, file_id, kind, created_by_actor_type, "
            "created_by, door) VALUES (:o, :s, :l, 9, :f, 'ORIGINAL', 'API_KEY', 'x', 'API')"),
            {"o": order_x, "s": send, "l": w.near.member_id, "f": other_file})
    test_id = (await _q(owner_conn, "SELECT test_id FROM order_items WHERE order_id = :o AND position = 1",
                        o=o["id"])).test_id
    with pytest.raises(Exception, match="fk_order_report_tests_report_order"):
        await owner_conn.execute(text("INSERT INTO order_report_tests (report_id, order_id, test_id) "
                                      "VALUES (:r, :o, :t)"), {"r": rep["id"], "o": o["id"], "t": test_id})
    with pytest.raises(Exception, match="fk_critical_alerts_report_order"):
        await owner_conn.execute(text("INSERT INTO critical_alerts (order_id, report_id, escalate_due_at, doctor_id) "
                                      "VALUES (:o, :r, now(), :d)"), {"o": o["id"], "r": rep["id"], "d": w.doctor_id})


# =========================================================================== I-5 — column-level grants


async def test_the_service_role_may_change_only_the_columns_that_change(client, make_member_key, owner_conn, db_session):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    forbidden = [
        ("UPDATE order_reports SET file_id = file_id WHERE id = :r", {"r": rep["id"]}),
        ("UPDATE order_reports SET critical = false WHERE id = :r", {"r": rep["id"]}),
        ("UPDATE order_reports SET comment = 'x' WHERE id = :r", {"r": rep["id"]}),
        ("UPDATE report_files SET object_key = 'report-files/x' WHERE id = :f", {"f": rep["file_id"]}),
        ("UPDATE report_files SET sha256 = :h WHERE id = :f", {"f": rep["file_id"], "h": "1" * 64}),
        ("UPDATE order_report_tests SET test_id = test_id WHERE report_id = :r", {"r": rep["id"]}),
        ("UPDATE result_values SET unit = 'x' WHERE report_id = :r", {"r": rep["id"]}),
        ("UPDATE critical_alerts SET report_id = report_id WHERE order_id = :o", {"o": order_id}),
        ("UPDATE file_links SET token_hash = token_hash", {}),
    ]
    for sql, params in forbidden:
        with pytest.raises(Exception, match="permission denied"):
            await db_session.execute(text(sql), params)
        await db_session.rollback()
    # Allowed columns, one way only (trigger): a current test may stop being current — only once its report is
    # superseded or withdrawn (round 2) — never come back; an acknowledgement is never erased.
    await owner_conn.execute(text("UPDATE order_reports SET withdrawn_at = now(), withdrawal_reason = 'DUPLICATE', "
                                  "withdrawn_by = 'x', withdrawn_by_actor_type = 'API_KEY' WHERE id = :r"),
                             {"r": rep["id"]})
    await owner_conn.execute(text("UPDATE order_report_tests SET current = false WHERE report_id = :r"),
                             {"r": rep["id"]})
    with pytest.raises(Exception, match="only from true to false"):
        await owner_conn.execute(text("UPDATE order_report_tests SET current = true WHERE report_id = :r"),
                                 {"r": rep["id"]})
    await owner_conn.execute(text("UPDATE critical_alerts SET acknowledged_at = now(), acknowledged_by = 'x', "
                                  "acknowledged_role = 'DOCTOR', acknowledged_by_actor_type = 'API_KEY' "
                                  "WHERE order_id = :o"), {"o": order_id})
    with pytest.raises(Exception, match="cannot be undone"):
        await owner_conn.execute(text("UPDATE critical_alerts SET acknowledged_at = NULL, acknowledged_by = NULL, "
                                      "acknowledged_role = NULL WHERE order_id = :o"), {"o": order_id})


# =========================================================================== I-6 — O-1: a test NOT PERFORMED


async def test_a_pending_test_can_be_marked_not_performed_and_the_order_completes(client, make_member_key, owner_conn):
    phone = "+919812301051"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    lab = H(w.near)
    url = f"/api/v1/lab/orders/{order_id}/tests/HBA1C/not-performed"
    # (Round 2, ruling D-5: a test may be marked not performed before anything is reported — see round-2 tests.)
    await add_report(client, lab, order_id, ["CBC"])
    r = await client.post(f"/api/v1/lab/orders/{order_id}/tests/CBC/not-performed", json={"reason": "OTHER"},
                          headers=lab)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "TEST_ALREADY_REPORTED"
    r = await client.post(url, json={"reason": "OTHER", "note": "call 98765 43210"}, headers=lab)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "IDENTIFIER_IN_TEXT"
    r = await client.post(url, json={"reason": "SAMPLE_UNSUITABLE", "note": "Haemolysed twice"}, headers=lab)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "REPORT_READY" and out["tests_pending"] == ["LIPID"]
    assert out["tests_not_performed"] == [{"code": "HBA1C", "reason": "SAMPLE_UNSUITABLE", "note": "Haemolysed twice",
                                           "at": out["tests_not_performed"][0]["at"]}]
    assert await _attention(owner_conn, order_id) == "TEST_NOT_PERFORMED"               # the doctor is told
    # (Round 2, ruling D-4: the lab may still report HBA1C, which clears the mark — see the round-2 tests.)
    await add_report(client, lab, order_id, ["LIPID"])                                   # → COMPLETED
    assert (await _q(owner_conn, "SELECT status FROM orders WHERE id = :o", o=order_id)).status == "COMPLETED"
    results = (await client.get(f"/api/v1/orders/{order_id}/results", headers=H(w.clinic))).json()
    assert results["complete"] is True and results["tests_pending"] == []
    assert [t["code"] for t in results["tests_not_performed"]] == ["HBA1C"]
    kinds = (await owner_conn.execute(text("SELECT kind FROM order_events WHERE order_id = :o ORDER BY seq"),
                                      {"o": order_id})).scalars().all()
    assert "TEST_NOT_PERFORMED" in kinds


async def test_marking_the_last_pending_test_not_performed_completes_the_order(client, make_member_key, owner_conn):
    phone = "+919812301052"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    await add_report(client, H(w.near), order_id, ["CBC", "HBA1C"])
    r = await client.post(f"/api/v1/lab/orders/{order_id}/tests/LIPID/not-performed",
                          json={"reason": "PATIENT_DID_NOT_RETURN"}, headers=H(w.near))
    assert r.status_code == 200 and r.json()["status"] == "COMPLETED", r.text
    assert await _attention(owner_conn, order_id) == "TEST_NOT_PERFORMED"
    assert await count(owner_conn, "SELECT count(*) FROM order_events WHERE order_id = :o AND kind = 'STATUS_CHANGED' "
                                   "AND to_status = 'COMPLETED'", o=order_id) == 1
    assert (await messages_to(phone))[-1][0] == "RESULT_READY"
    types = (await owner_conn.execute(text("SELECT kind FROM order_events WHERE order_id = :o ORDER BY seq DESC "
                                           "LIMIT 1"), {"o": order_id})).scalar_one()
    assert types == "TEST_NOT_PERFORMED"


# =========================================================================== I-7 + I-9 — O-2 / O-6: what the patient sees


async def test_the_patient_sees_only_current_reports_with_a_correction_line(client, make_member_key, owner_conn):
    phone = "+919812301061"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    first = await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    fixed = await correct(client, H(w.near), order_id, first["id"], reason="TRANSCRIPTION_ERROR",
                          note="Unit typed wrong", tests=["CBC"])
    patient = await open_order(client, phone)
    out = (await client.get("/api/v1/patient/order/results", headers=patient)).json()
    assert [r["id"] for r in out["reports"]] == [fixed["id"]]
    assert out["reports"][0]["correction"]["reason"] == "TRANSCRIPTION_ERROR"
    # Round 3 (ruling E-1): a fixed sentence per reason, never the lab's note.
    assert out["reports"][0]["correction"]["text"] == "A typing error was corrected." and \
        out["reports"][0]["correction"]["corrected_on"] and "Unit typed wrong" not in str(out)
    # The clinic's alert workflow is never shown; a plain line instead.
    assert "critical_alerts" not in out and "escalate_due_at" not in str(out)
    # Round 2 (ruling D-2): nobody was alerted here (no doctor login, no software, no admin) — the plain notice.
    assert out["critical_notice"].startswith("One result needs a doctor's attention soon. Please contact your doctor "
                                             "today.") and out["critical_notice"].endswith("seek care now.")
    assert set(out["reports"][0]) >= {"id", "version", "tests", "critical", "values", "created_at", "correction"}
    r = await client.post(f"/api/v1/patient/order/results/{first['id']}/download-link", headers=patient)
    assert r.status_code == 404                                         # the superseded file is not the patient's
    doctor = (await client.get(f"/api/v1/orders/{order_id}/results", headers=H(w.clinic))).json()
    assert len(doctor["reports"]) == 2                                  # the clinic keeps the full history


# =========================================================================== I-8 — escalation that reaches nobody


async def test_escalation_skips_the_ordering_doctor_and_revoked_admins(client, make_member_key, owner_conn):
    from tests.test_critical_alerts import DOCTOR_PHONE
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn)
    await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+91" + DOCTOR_PHONE, full_name="Dr. Test Rao")
    await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+919000084011", full_name="Revoked Admin Test")
    await owner_conn.execute(text(
        "UPDATE memberships SET revoked_at = now() WHERE user_id = (SELECT id FROM users WHERE full_name = "
        "'Revoked Admin Test')"))
    await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+919000084012", full_name="Active Admin Test")
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await _backdate_alert(owner_conn, order_id)
    assert (await _sweep())["escalated"] == 1
    assert [t for t, _b in await messages_to("+919000084012")] == ["CRITICAL_RESULT_ESCALATION"]
    assert not [t for t, _b in await messages_to("+919000084011") if t.startswith("CRITICAL")]
    assert [t for t, _b in await messages_to("+91" + DOCTOR_PHONE) if t.startswith("CRITICAL")] == \
        ["CRITICAL_RESULT_DOCTOR"]                                       # texted once, when raised
    assert (await _q(owner_conn, "SELECT escalated_to FROM critical_alerts WHERE order_id = :o",
                     o=order_id)).escalated_to == 1


async def test_escalation_falls_back_to_the_clinics_contact_phone(client, make_member_key, owner_conn):
    from app.security import contacts
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn, doctor_login=False)
    p = contacts.protect_phone("+919000084021")
    hf, ef = contacts.current_fingerprints()
    await owner_conn.execute(text(
        "UPDATE members SET contact_channel = 'SMS', contact_phone_digest = :d, contact_phone_encrypted = :e, "
        "contact_phone_mask = :m, hmac_key_fp = :hf, enc_key_fp = :ef WHERE id = :c"),
        {"d": p.digest, "e": p.encrypted, "m": p.mask, "hf": hf, "ef": ef, "c": w.clinic.member_id})
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    assert (await _sweep())["escalated"] == 1
    template, sms = (await messages_to("+919000084021"))[-1]
    assert template == "CRITICAL_RESULT_ESCALATION"
    assert "could not be reached directly" in sms and "30 minutes" not in sms     # the at-once path says so
    assert (await _q(owner_conn, "SELECT escalated_to, escalated_at IS NOT NULL AS done FROM critical_alerts "
                     "WHERE order_id = :o", o=order_id))._tuple() == (1, True)


async def test_an_escalation_that_reaches_nobody_is_never_counted_as_done(client, make_member_key, owner_conn):
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn, doctor_login=False)
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    assert (await _sweep())["escalated"] == 0
    row = await _q(owner_conn, "SELECT escalated_at, unreached_at IS NOT NULL AS unreached FROM critical_alerts "
                   "WHERE order_id = :o", o=order_id)
    assert row.escalated_at is None and row.unreached is True
    lab = (await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(w.near))).json()
    assert lab["critical_alert"]["escalation_reached_nobody"] is True       # the lab knows to phone the clinic
    from tests.test_rotation import _cli
    out = _cli("critical-alert-status")
    assert out.returncode == 0 and order_id in out.stdout and "unreached\t1" in out.stdout
    kinds = (await owner_conn.execute(text("SELECT kind FROM order_events WHERE order_id = :o ORDER BY seq"),
                                      {"o": order_id})).scalars().all()
    assert kinds[-1] == "CRITICAL_UNREACHED"
    assert (await _sweep())["escalated"] == 0                                 # not re-texted every sweep
    assert kinds.count("CRITICAL_UNREACHED") == 1


# =========================================================================== I-10 — stall clock and the attention flag


async def test_a_later_partial_report_restarts_the_stall_clock_in_report_ready(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"])
    await owner_conn.execute(text("UPDATE orders SET status_changed_at = now() - interval '169 hours' WHERE id = :o"),
                             {"o": order_id})
    assert (await _sweep())["report_overdue"] == 1                          # REPORT_READY is covered (M10)
    await add_report(client, H(w.near), order_id, ["HBA1C"])
    lab = (await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(w.near))).json()
    assert lab["overdue"] is False and await _attention(owner_conn, order_id) is None
    assert (await _sweep())["report_overdue"] == 0                          # a fresh wait
    await owner_conn.execute(text("UPDATE orders SET status_changed_at = now() - interval '400 hours', "
                                  "result_progress_at = now() - interval '169 hours' WHERE id = :o"), {"o": order_id})
    assert (await _sweep())["report_overdue"] == 1                          # LIPID still pending: told again


async def test_a_recollection_after_a_partial_report_restarts_the_stall_clock(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"])
    await owner_conn.execute(text("UPDATE orders SET status_changed_at = now() - interval '168 hours' WHERE id = :o"),
                             {"o": order_id})
    r = await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                          headers=H(w.near))
    assert r.status_code == 200
    assert (await _sweep())["report_overdue"] == 0


async def test_acknowledging_restores_the_flag_the_alert_was_hiding(client, make_member_key, owner_conn):
    w, order_id, _doctor, session = await _critical_order(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await owner_conn.execute(text("UPDATE orders SET status_changed_at = now() - interval '169 hours' WHERE id = :o"),
                             {"o": order_id})
    await owner_conn.execute(text("UPDATE critical_alerts SET escalate_due_at = now() + interval '1 day' "
                                  "WHERE order_id = :o"), {"o": order_id})
    assert (await _sweep())["report_overdue"] == 1
    assert await _attention(owner_conn, order_id) == "CRITICAL_RESULT"
    assert (await client.post(f"/api/v1/orders/{order_id}/critical-alerts/acknowledge",
                              headers=B(session))).status_code == 200
    assert await _attention(owner_conn, order_id) == "REPORT_OVERDUE"


async def test_a_later_normal_report_keeps_the_critical_flag(client, make_member_key, owner_conn):
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await add_report(client, H(w.near), order_id, ["HBA1C"])
    assert await _attention(owner_conn, order_id) == "CRITICAL_RESULT"


# =========================================================================== I-11 — O-3: cumulative final reports


async def test_a_cumulative_final_report_may_repeat_identical_values(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"])
    changed = values_for("CBC", "HBA1C", "LIPID", HB={"value_quantity": "14.2"})
    r = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"], values=changed, expect=409)
    assert r["detail"]["code"] == "VALUE_DIFFERS" and "HB" in r["detail"]["message"]
    assert "correction" in r["detail"]["message"]
    same = values_for("CBC", "HBA1C", "LIPID", HB={"value_quantity": "13.5"})   # 13.5 == 13.50: not a change
    out = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"], values=same)
    assert out["tests"] == ["HBA1C", "LIPID"] and out["repeated_tests"] == ["CBC"] and out["completes_order"] is True
    assert (await _q(owner_conn, "SELECT status FROM orders WHERE id = :o", o=order_id)).status == "COMPLETED"


# =========================================================================== minors


async def test_unit_refuses_a_phone_number(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    r = await add_report(client, H(w.near), order_id, ["CBC"], values=values_for("CBC", HB={"unit": "9876543210"}),
                         expect=422)
    assert r["detail"]["code"] == "IDENTIFIER_IN_TEXT"


async def test_unattached_uploads_are_capped(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "REPORT_UNATTACHED_FILES_PER_ORDER_PER_DAY", 2)
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    for _ in range(2):
        await upload(client, H(w.near), order_id)
    r = await upload(client, H(w.near), order_id, expect=429)
    assert r["detail"]["code"] == "TOO_MANY_UPLOADS"


async def test_automatic_result_texts_are_capped_and_never_use_the_clinics_resend_cap(client, make_member_key,
                                                                                     owner_conn, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "RESULT_TEXTS_PER_ORDER_PER_DAY", 2)
    monkeypatch.setattr(get_settings(), "RESULT_TEXT_MERGE_MINUTES", 0)   # round 3: merging tested in round 3's file
    phone = "+919812301071"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    for _ in range(4):                       # corrections are always texted (round 2, ruling D-6) …
        rep = await correct(client, H(w.near), order_id, rep["id"], tests=["CBC"])
    await add_report(client, H(w.near), order_id, ["HBA1C"])                # … a further PARTIAL report is not
    texts = [t for t, _b in await messages_to(phone) if t.startswith("RESULT_")]
    assert texts == ["RESULT_READY"] + ["RESULT_CORRECTED"] * 4              # the reports are stored; partials capped
    r = await client.post(f"/api/v1/orders/{order_id}/resend-link", headers=key_headers(w.clinic))
    assert r.status_code == 202, r.text                                    # the clinic can still resend


async def test_pdf_answers_carry_a_sandbox_policy(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    url = await _link(client, f"/api/v1/orders/{order_id}/results/{rep['id']}/download-link", key_headers(w.clinic))
    r = await client.get(url)
    assert r.headers["content-security-policy"] == "sandbox; default-src 'none'"
    assert r.headers["referrer-policy"] == "no-referrer"


async def test_report_routes_honour_an_idempotency_key(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    file_id = (await upload(client, H(w.near), order_id))["file_id"]
    payload = {"file_id": file_id, "tests": ["CBC"], "values": values_for("CBC")}
    headers = {**H(w.near), "Idempotency-Key": "report-retry-0001"}
    first = await client.post(f"/api/v1/lab/orders/{order_id}/reports", json=payload, headers=headers)
    again = await client.post(f"/api/v1/lab/orders/{order_id}/reports", json=payload, headers=headers)
    assert first.status_code == again.status_code == 201 and first.json() == again.json()
    assert await count(owner_conn, "SELECT count(*) FROM order_reports WHERE order_id = :o", o=order_id) == 1
    stored = (await _q(owner_conn, "SELECT response_body::text AS b FROM idempotency_keys WHERE route LIKE '%/reports'")).b
    assert "13.5" not in stored and "g/dL" not in stored                   # no values in the idempotency table
    # Without the key, a retry says plainly that it already worked, and names the report.
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports", json=payload, headers=H(w.near))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "FILE_ALREADY_USED"
    assert first.json()["id"] in r.json()["detail"]["message"]


async def test_error_messages_name_the_test(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    r = await add_report(client, H(w.near), order_id, ["TSH"], values=[], expect=422)
    assert "TSH" in r["detail"]["message"]
    await add_report(client, H(w.near), order_id, ["CBC"])
    r = await add_report(client, H(w.near), order_id, ["HBA1C"], values=[{"test_code": "HB", "value_quantity": 1}],
                         expect=422)
    assert "HB" in r["detail"]["message"]


async def test_concurrent_reports_on_the_last_tests_complete_once(client, make_member_key, owner_conn):
    """Reviewer probe P1, kept as a regression test."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"])
    f1 = (await upload(client, H(w.near), order_id))["file_id"]
    f2 = (await upload(client, H(w.near), order_id))["file_id"]

    async def post(tests, fid):
        return await client.post(f"/api/v1/lab/orders/{order_id}/reports", headers=H(w.near),
                                 json={"file_id": fid, "tests": tests, "values": values_for(*tests)})
    r1, r2 = await asyncio.gather(post(["HBA1C"], f1), post(["LIPID"], f2))
    assert {r1.status_code, r2.status_code} == {201}
    assert await count(owner_conn, "SELECT count(*) FROM order_events WHERE order_id = :o AND kind = 'STATUS_CHANGED' "
                                   "AND to_status = 'COMPLETED'", o=order_id) == 1


# =========================================================================== reviewer probes kept as regression tests


async def _post(client, headers, order_id, tests, file_id):
    return await client.post(f"/api/v1/lab/orders/{order_id}/reports", headers=headers,
                             json={"file_id": file_id, "tests": tests, "values": values_for(*tests)})


async def test_two_concurrent_reports_of_the_same_test_store_one(client, make_member_key, owner_conn):
    """Probe P2."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    f1 = (await upload(client, H(w.near), order_id))["file_id"]
    f2 = (await upload(client, H(w.near), order_id))["file_id"]
    r1, r2 = await asyncio.gather(_post(client, H(w.near), order_id, ["CBC"], f1),
                                  _post(client, H(w.near), order_id, ["CBC"], f2))
    assert sorted([r1.status_code, r2.status_code]) == [201, 409]


async def test_one_file_in_two_concurrent_reports_is_attached_once(client, make_member_key, owner_conn):
    """Probe P2b."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    f1 = (await upload(client, H(w.near), order_id))["file_id"]
    r1, r2 = await asyncio.gather(_post(client, H(w.near), order_id, ["CBC"], f1),
                                  _post(client, H(w.near), order_id, ["HBA1C"], f1))
    assert sorted([r1.status_code, r2.status_code]) == [201, 409]


async def test_two_concurrent_corrections_of_one_report_store_one(client, make_member_key, owner_conn):
    """Probe P3."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    first = await add_report(client, H(w.near), order_id, ["CBC"])
    files = [(await upload(client, H(w.near), order_id))["file_id"] for _ in range(2)]

    async def fix(fid):
        return await client.post(f"/api/v1/lab/orders/{order_id}/reports/{first['id']}/correction", headers=H(w.near),
                                 json={"file_id": fid, "reason": "VALUE_ERROR", "values": values_for("CBC")})
    r1, r2 = await asyncio.gather(fix(files[0]), fix(files[1]))
    assert sorted([r1.status_code, r2.status_code]) == [201, 409]


async def test_an_acknowledgement_racing_the_escalation_succeeds(client, make_member_key, owner_conn):
    """Probe P4: whichever transaction wins, the acknowledgement is recorded and nothing is undone."""
    w, order_id, _doctor, session = await _critical_order(client, make_member_key, owner_conn)
    await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+919000089011", full_name="Clinic Admin Test")
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await _backdate_alert(owner_conn, order_id)
    ack, _swept = await asyncio.gather(
        client.post(f"/api/v1/orders/{order_id}/critical-alerts/acknowledge", headers=B(session)), _sweep())
    assert ack.status_code == 200
    row = await _q(owner_conn, "SELECT acknowledged_at IS NOT NULL AS acked FROM critical_alerts WHERE order_id = :o",
                   o=order_id)
    assert row.acked is True and await _attention(owner_conn, order_id) is None


async def test_a_correction_to_a_normal_value_keeps_the_alert_open(client, make_member_key, owner_conn):
    """Probe P9: the doctor must still acknowledge what they were alerted about."""
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn)
    first = await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await correct(client, H(w.near), order_id, first["id"], tests=["CBC"])
    assert (await _q(owner_conn, "SELECT count(*) AS n FROM critical_alerts WHERE order_id = :o AND "
                     "acknowledged_at IS NULL", o=order_id)).n == 1
    assert await _attention(owner_conn, order_id) == "CRITICAL_RESULT"
