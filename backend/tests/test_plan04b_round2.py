"""Plan 04B review round 2: regression tests for every Important finding, the owner rulings D-1..D-7 and N-2, the
minors and the 13 mutation survivors of review-r2-data.md — written BEFORE the fixes (each watched failing). Rulings
are in docs/superpowers/specs/2026-11-26-amendments-results.md."""

from __future__ import annotations

import asyncio
import re
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.orders_helpers import (
    OP,
    B,
    approved_app,
    authorise,
    body,
    count,
    key_headers,
    messages_to,
    place,
    staff_session,
    world,
)
from tests.results_helpers import PDF, H, add_report, at_sample, correct, move_alert_clock, upload, values_for
from tests.test_critical_alerts import DOCTOR_PHONE, _backdate_alert, _critical_order, _sweep
from tests.test_patient_links import open_order
from tests.test_people import make_user, sign_in
from tests.test_shortlist import doctor_session

BACKEND = Path(__file__).resolve().parents[1]


async def _q(owner_conn, sql, **params):
    return (await owner_conn.execute(text(sql), params)).one()


async def _attention(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT attention FROM orders WHERE id = :o"), {"o": order_id})).scalar_one()


async def _status(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": order_id})).scalar_one()


async def _kinds(owner_conn, order_id):
    return list((await owner_conn.execute(text("SELECT kind FROM order_events WHERE order_id = :o ORDER BY seq"),
                                          {"o": order_id})).scalars())


async def _hook_types(owner_conn, order_id):
    return list((await owner_conn.execute(text("SELECT event_type FROM webhook_deliveries WHERE order_id = :o "
                                               "ORDER BY seq"), {"o": order_id})).scalars())


async def _set_contact_phone(owner_conn, member_id, phone):
    from app.security import contacts
    p = contacts.protect_phone(phone)
    hf, ef = contacts.current_fingerprints()
    await owner_conn.execute(text(
        "UPDATE members SET contact_channel = 'SMS', contact_phone_digest = :d, contact_phone_encrypted = :e, "
        "contact_phone_mask = :m, hmac_key_fp = :hf, enc_key_fp = :ef WHERE id = :c"),
        {"d": p.digest, "e": p.encrypted, "m": p.mask, "hf": hf, "ef": ef, "c": member_id})


async def _hooked(client, owner_conn, w):
    """The clinic's software listens (a webhook URL and a secret): result signals are queued for it."""
    from tests.test_webhooks import new_secret, set_webhook
    await set_webhook(owner_conn, w.clinic.member_id, "http://127.0.0.1:9/clinic")
    await new_secret(client, w.clinic)


async def _templates(phone):
    """Message templates to a phone, without the sign-in codes (OTP) a session needed."""
    return [t for t, _b in await messages_to(phone) if t != "OTP"]


def _np(client, headers, order_id, code, reason="SAMPLE_UNSUITABLE", note=None):
    return client.post(f"/api/v1/lab/orders/{order_id}/tests/{code}/not-performed",
                       json={"reason": reason, **({"note": note} if note else {})}, headers=headers)


def _withdraw(client, headers, order_id, report_id, reason="WRONG_PATIENT", note=None):
    return client.post(f"/api/v1/lab/orders/{order_id}/reports/{report_id}/withdraw",
                       json={"reason": reason, **({"note": note} if note else {})}, headers=headers)


# =========================================================================== 1. server-made audit handles (data N-1)

PINNED_BAD_LINK_ID = "e3de17fc-7838-4832-8103-dee0b1f4aec3"     # its digit groups look like an Aadhaar number


@pytest.mark.parametrize("prefix", ["patient_link", "key", "membership"])
def test_server_made_handles_are_never_read_as_identifiers(prefix):
    """Property test over thousands of random UUIDs: about 1.2 % of ``patient_link:<uuid>`` handles were refused by
    the identifier guard (a 500 for that patient for the life of the link)."""
    from app.security.identifiers import assert_no_identifier, looks_like_identifier
    for _ in range(20_000):
        handle = f"{prefix}:{uuid.uuid4()}"
        assert not looks_like_identifier(handle), handle
    assert_no_identifier(f"{prefix}:{PINNED_BAD_LINK_ID}", "actor_user_id")
    # Typed by a caller (X-Actor-Id), the same shape gets no exemption: provenance, never shape.
    assert looks_like_identifier(f"{prefix}:{PINNED_BAD_LINK_ID}", allow_generated=False)
    # And a handle carrying anything but a UUID is scanned as usual.
    assert looks_like_identifier(f"{prefix}:98765 43210")


def test_every_prefixed_handle_in_the_code_is_known():
    """Every ``f"<prefix>:{...}"`` in app/ is either a server-made handle the guard exempts, or not written to a
    guarded field (a lock key, an HMAC input) — a new prefix must be added here deliberately."""
    from app.security.identifiers import GENERATED_HANDLE_PREFIXES
    # advisory-lock keys; OTP HMAC input; plan 05: "acct:" is a family patient's SCOPE key (patients.patient_scope,
    # orders.patient_scope) — never written to a guarded field.
    # plan 06: "missing:" fills abdm_callbacks.request_id of a DROPPED callback that had no REQUEST-ID (never a guarded
    # field).
    not_handles = {"invites", "otp", "uploads", "acct", "missing"}
    found = set()
    for path in (BACKEND / "app").rglob("*.py"):
        found |= set(re.findall(r'f"([a-z_]+):\{', path.read_text()))
    assert found - not_handles <= set(GENERATED_HANDLE_PREFIXES), found


async def test_a_patient_link_whose_id_looks_like_an_aadhaar_still_works(client, make_member_key, owner_conn):
    phone = "+919812302001"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    await owner_conn.execute(text("UPDATE patient_links SET id = :n WHERE order_id = :o AND revoked_at IS NULL"),
                             {"n": PINNED_BAD_LINK_ID, "o": order_id})
    patient = await open_order(client, phone)
    assert (await client.get("/api/v1/patient/order/results", headers=patient)).status_code == 200
    r = await client.post(f"/api/v1/patient/order/results/{rep['id']}/download-link", headers=patient)
    assert r.status_code == 200, r.text
    assert (await client.get(r.json()["url"])).status_code == 200
    assert (await client.get("/api/v1/patient/order/abha", headers=patient)).status_code == 200


# =========================================================================== 2. ABHA ordered by commit (security N-4)


async def test_abha_the_answer_that_commits_last_wins(client, make_member_key, owner_conn, monkeypatch):
    from app.db import SessionLocal
    from app.results import abha
    from tests.test_patient_results import _abha_order
    phone = "+919812302201"
    w, order_id = await _abha_order(client, make_member_key, owner_conn, phone)
    await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    patient = await open_order(client, phone)
    agreed_done = asyncio.Event()
    real_record = abha.record

    async def record(db, patient_, order, agree):
        if not agree:
            await db.execute(text("SELECT 1"))          # the DECLINE transaction has started (now() is fixed)
            await asyncio.wait_for(agreed_done.wait(), 10)   # NB-020 / final check NEW-F: a failed agree() fails fast
        return await real_record(db, patient_, order, agree)

    monkeypatch.setattr(abha, "record", record)

    async def decline():
        return await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)

    async def agree():
        await asyncio.sleep(0.3)
        r = await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=patient)
        agreed_done.set()
        return r

    d, a = await asyncio.gather(decline(), agree())
    assert a.json()["decision"] == "AGREED" and d.json()["decision"] == "DECLINED", (a.text, d.text)
    async with SessionLocal() as s:
        assert await abha.publishable(s, uuid.UUID(order_id)) is False


# =========================================================================== 3. only legal changes (security N-5, data N-5)


async def _as_app_refused(db_session, sql, params, match="check_violation|cannot|only|permission denied"):
    with pytest.raises(Exception, match=match):
        await db_session.execute(text(sql), params)
    await db_session.rollback()


async def test_the_database_refuses_history_rewrites_by_the_service_role(client, make_member_key, owner_conn,
                                                                          db_session):
    w, order_id, _doctor, session = await _critical_order(client, make_member_key, owner_conn)
    await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+919000085001", full_name="Clinic Admin Test")
    rep = await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await _backdate_alert(owner_conn, order_id)
    assert (await _sweep())["escalated"] == 1
    assert (await client.post(f"/api/v1/orders/{order_id}/critical-alerts/acknowledge",
                              headers=B(session))).status_code == 200
    a = {"o": order_id}
    await _as_app_refused(db_session, "UPDATE critical_alerts SET acknowledged_by = 'someone-else', "
                          "acknowledged_role = 'CLINIC_ADMIN' WHERE order_id = :o", a, "cannot be rewritten")
    await _as_app_refused(db_session, "UPDATE critical_alerts SET escalated_to = 7, admins_texted = 7 "
                          "WHERE order_id = :o", a, "cannot be rewritten")
    await _as_app_refused(db_session, "UPDATE critical_alerts SET clinic_contact_texted = true WHERE order_id = :o", a,
                          "cannot be rewritten")
    r = {"r": rep["id"]}
    await _as_app_refused(db_session, "UPDATE order_report_tests SET current = false WHERE report_id = :r", r,
                          "only when its report is superseded or withdrawn")
    await _as_app_refused(db_session, "UPDATE order_reports SET superseded_at = now(), superseded_by_report_id = id "
                          "WHERE id = :r", r, "superseded only by its own correction")
    # Superseded by a report of ANOTHER order.
    w2, other = await at_sample(client, make_member_key, owner_conn, phone="+919812302301")
    rep2 = await add_report(client, H(w2.near), other, ["CBC"])
    await _as_app_refused(db_session, "UPDATE order_reports SET superseded_at = now(), superseded_by_report_id = :x "
                          "WHERE id = :r", {"r": rep["id"], "x": rep2["id"]}, "superseded only by its own correction")
    # A test cannot be reported and not performed at once (except by D-4's explicit path).
    test_id = (await _q(owner_conn, "SELECT i.test_id FROM order_items i JOIN catalogue_tests t ON t.id = i.test_id "
                        "WHERE i.order_id = :o AND t.code = 'CBC'", o=order_id)).test_id
    send = (await _q(owner_conn, "SELECT current_send_id FROM orders WHERE id = :o", o=order_id)).current_send_id
    await _as_app_refused(db_session, "INSERT INTO order_tests_not_performed (order_id, test_id, send_id, "
                          "lab_member_id, reason, recorded_by_actor_type, recorded_by) VALUES (:o, :t, :s, :l, "
                          "'OTHER', 'API_KEY', 'x')", {"o": order_id, "t": test_id, "s": send, "l": w.near.member_id},
                          "both reported and not performed")


async def test_a_not_performed_test_cannot_get_a_current_report_row_directly(client, make_member_key, owner_conn,
                                                                             db_session):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    assert (await _np(client, H(w.near), order_id, "HBA1C")).status_code == 200
    test_id = (await _q(owner_conn, "SELECT i.test_id FROM order_items i JOIN catalogue_tests t ON t.id = i.test_id "
                        "WHERE i.order_id = :o AND t.code = 'HBA1C'", o=order_id)).test_id
    await _as_app_refused(db_session, "INSERT INTO order_report_tests (report_id, order_id, test_id) VALUES "
                          "(:r, :o, :t)", {"r": rep["id"], "o": order_id, "t": test_id},
                          "both reported and not performed")


async def test_owner_cannot_unsupersede_a_report(client, make_member_key, owner_conn):
    """Mutation survivor R20: the 0037 trigger's order_reports branch."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    first = await add_report(client, H(w.near), order_id, ["CBC"])
    await correct(client, H(w.near), order_id, first["id"], tests=["CBC"])
    with pytest.raises(Exception, match="cannot be undone"):
        await owner_conn.execute(text("UPDATE order_reports SET superseded_at = NULL, superseded_by_report_id = NULL "
                                      "WHERE id = :r"), {"r": first["id"]})


# =========================================================================== 4. D-1 the solo-doctor clinic


async def _solo_clinic_order(client, make_member_key, owner_conn, phone="+919812302401"):
    """The ordering doctor is the clinic's only admin and the clinic's phone is the doctor's own."""
    w, order_id, doctor_id, session = await _critical_order(client, make_member_key, owner_conn, phone=phone)
    await owner_conn.execute(text("UPDATE memberships SET role = 'CLINIC_ADMIN' WHERE user_id = (SELECT user_id FROM "
                                  "doctors WHERE id = :d)"), {"d": doctor_id})
    await _set_contact_phone(owner_conn, w.clinic.member_id, "+91" + DOCTOR_PHONE)
    await _set_contact_phone(owner_conn, w.near.member_id, "+919000085101")
    return w, order_id, doctor_id, session


async def test_a_solo_clinic_doctor_is_reminded_the_lab_told_and_the_operator_flagged(client, make_member_key,
                                                                                    owner_conn, operator_key):
    w, order_id, _doctor, session = await _solo_clinic_order(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    assert await _templates("+91" + DOCTOR_PHONE) == ["CRITICAL_RESULT_DOCTOR"]
    await _backdate_alert(owner_conn, order_id)
    assert (await _sweep())["escalated"] == 0                       # nobody else: not "done"
    doctor_texts = await _templates("+91" + DOCTOR_PHONE)
    assert doctor_texts == ["CRITICAL_RESULT_DOCTOR", "CRITICAL_RESULT_DOCTOR_REMINDER"]
    lab_template, lab_text = (await messages_to("+919000085101"))[-1]
    assert lab_template == "CRITICAL_UNREACHED_LAB" and "phone the clinic" in lab_text
    for secret in ("Meena", "CBC", "PLT", "9812302401"):
        assert secret not in lab_text
    flagged = (await client.get("/api/v1/admin/critical-alerts", headers=OP(operator_key))).json()
    assert [i["order_id"] for i in flagged["items"]] == [order_id] and flagged["items"][0]["reason"] == "UNREACHED"
    # The hourly retry texts nobody twice …
    await move_alert_clock(owner_conn, "UPDATE critical_alerts SET unreached_at = now() - interval '61 minutes' "
                                  "WHERE order_id = :o", {"o": order_id})
    assert (await _sweep())["escalated"] == 0
    assert await _templates("+91" + DOCTOR_PHONE) == doctor_texts
    assert await _templates("+919000085101") == ["CRITICAL_UNREACHED_LAB"]
    # … but reaches an admin who appears later, once.
    await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+919000085102", full_name="New Admin Test")
    await move_alert_clock(owner_conn, "UPDATE critical_alerts SET unreached_at = now() - interval '61 minutes' "
                                  "WHERE order_id = :o", {"o": order_id})
    assert (await _sweep())["escalated"] == 1
    assert await _templates("+919000085102") == ["CRITICAL_RESULT_ESCALATION"]
    assert (await _q(owner_conn, "SELECT count(*) AS n FROM critical_alert_contacts c JOIN critical_alerts a ON "
                     "a.id = c.alert_id WHERE a.order_id = :o AND c.kind IN ('DOCTOR', 'DOCTOR_REMINDER')",
                     o=order_id)).n <= 3
    # Acknowledgement stops everything.
    assert (await client.post(f"/api/v1/orders/{order_id}/critical-alerts/acknowledge",
                              headers=B(session))).status_code == 200
    assert (await client.get("/api/v1/admin/critical-alerts", headers=OP(operator_key))).json()["items"] == []


async def test_a_clinic_phone_equal_to_the_doctors_is_not_an_escalation(client, make_member_key, owner_conn):
    """Mutation survivor R16."""
    w, order_id, _doctor, _session = await _solo_clinic_order(client, make_member_key, owner_conn,
                                                             phone="+919812302402")
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await _backdate_alert(owner_conn, order_id)
    await _sweep()
    row = await _q(owner_conn, "SELECT escalated_at IS NULL AS open, clinic_contact_texted, unreached_at IS NOT NULL "
                   "AS unreached FROM critical_alerts WHERE order_id = :o", o=order_id)
    assert (row.open, row.clinic_contact_texted, row.unreached) == (True, False, True)


async def test_unreached_is_recorded_once_per_alert_and_retried_only_hourly(client, make_member_key, owner_conn):
    """Survivors R13 (event at every retry) and R14 (no hourly backoff); data N-8 (one event per ALERT)."""
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn, doctor_login=False)
    await _hooked(client, owner_conn, w)
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await _backdate_alert(owner_conn, order_id)
    assert (await _sweep())["escalated"] == 0
    first = (await _q(owner_conn, "SELECT unreached_at FROM critical_alerts WHERE order_id = :o", o=order_id))
    assert (await _sweep())["escalated"] == 0                       # inside the hour: not selected again
    assert (await _q(owner_conn, "SELECT unreached_at FROM critical_alerts WHERE order_id = :o",
                     o=order_id)).unreached_at == first.unreached_at
    await move_alert_clock(owner_conn, "UPDATE critical_alerts SET unreached_at = now() - interval '61 minutes' "
                                  "WHERE order_id = :o", {"o": order_id})
    await add_report(client, H(w.near), order_id, ["HBA1C"], critical=True)   # a second critical result
    await _backdate_alert(owner_conn, order_id)
    assert (await _sweep())["escalated"] == 0
    assert (await _kinds(owner_conn, order_id)).count("CRITICAL_UNREACHED") == 2   # one per alert, not per sweep
    assert (await _hook_types(owner_conn, order_id)).count("order.critical_unreached") >= 2


async def test_escalation_survives_one_recipient_failing(client, make_member_key, owner_conn):
    """Data N-12: one admin's phone that cannot be decrypted does not stop the others."""
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn)
    broken, _ = await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+919000085201",
                                full_name="Broken Admin Test")
    await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+919000085202", full_name="Good Admin Test")
    await owner_conn.execute(text("UPDATE users SET phone_encrypted = 'not-a-fernet-token' WHERE id = :u"),
                             {"u": broken})
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await _backdate_alert(owner_conn, order_id)
    assert (await _sweep())["escalated"] == 1
    assert await _templates("+919000085202") == ["CRITICAL_RESULT_ESCALATION"]
    outcomes = sorted((await owner_conn.execute(text(
        "SELECT c.outcome FROM critical_alert_contacts c JOIN critical_alerts a ON a.id = c.alert_id "
        "WHERE a.order_id = :o AND c.kind = 'ADMIN'"), {"o": order_id})).scalars())
    assert outcomes == ["FAILED", "QUEUED"]
    assert (await _q(owner_conn, "SELECT escalated_to FROM critical_alerts WHERE order_id = :o",
                     o=order_id)).escalated_to == 1


async def test_after_acknowledgement_the_lab_no_longer_sees_reached_nobody(client, make_member_key, owner_conn):
    """Data N-9."""
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn, doctor_login=False)
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await _sweep()
    assert (await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(w.near))).json()[
        "critical_alert"]["escalation_reached_nobody"] is True
    r = await client.post(f"/api/v1/orders/{order_id}/critical-alerts/acknowledge",
                          headers=key_headers(w.clinic, actor="clinic:dr-desk"))
    assert r.status_code == 200
    assert (await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(w.near))).json()[
        "critical_alert"]["escalation_reached_nobody"] is False


# =========================================================================== 5. D-2 the patient's notice


async def test_the_patient_is_told_the_doctor_was_alerted_only_when_someone_was(client, make_member_key, owner_conn):
    phone = "+919812302501"
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn, doctor_login=False,
                                                     phone=phone)
    await _set_contact_phone(owner_conn, w.near.member_id, "+919000085301")
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await _sweep()
    patient = await open_order(client, phone)
    notice = (await client.get("/api/v1/patient/order/results", headers=patient)).json()["critical_notice"]
    assert "alerted" not in notice and "Please contact your doctor today" in notice
    assert "+919000085301" in notice or "9000085301" in notice
    assert notice.endswith("If you feel unwell, seek care now.")


async def test_the_patient_notice_says_alerted_when_the_doctor_was_texted(client, make_member_key, owner_conn):
    phone = "+919812302502"
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn, phone=phone)
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    patient = await open_order(client, phone)
    notice = (await client.get("/api/v1/patient/order/results", headers=patient)).json()["critical_notice"]
    assert notice.startswith("Your doctor has been alerted") and notice.endswith("If you feel unwell, seek care now.")


# =========================================================================== 6. D-3 withdraw — entered in error


async def test_a_lab_withdraws_a_report_entered_in_error(client, make_member_key, owner_conn, monkeypatch):
    phone = "+919812302601"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    await _hooked(client, owner_conn, w)
    lab = H(w.near)
    rep = await add_report(client, lab, order_id, ["CBC"])
    r = await _withdraw(client, lab, order_id, rep["id"], note="call 98765 43210")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "IDENTIFIER_IN_TEXT"
    r = await _withdraw(client, lab, order_id, rep["id"], note="Another patient's report")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "IN_TESTING" and out["tests_pending"] == ["CBC", "HBA1C", "LIPID"]
    assert await _attention(owner_conn, order_id) == "REPORT_WITHDRAWN"
    assert "REPORT_WITHDRAWN" in await _kinds(owner_conn, order_id)
    assert "order.report_withdrawn" in await _hook_types(owner_conn, order_id)
    assert (await messages_to(phone))[-1][0] == "RESULT_WITHDRAWN"
    clinic = (await client.get(f"/api/v1/orders/{order_id}/results", headers=key_headers(w.clinic))).json()
    withdrawn = clinic["reports"][0]
    assert (withdrawn["status"], withdrawn["withdrawal_reason"], withdrawn["withdrawal_note"]) == (
        "WITHDRAWN", "WRONG_PATIENT", None)                              # round 3 (E-2): a marker for the clinic
    lab_view = (await client.get(f"/api/v1/lab/orders/{order_id}/results", headers=lab)).json()
    assert lab_view["reports"][0]["withdrawal_note"] == "Another patient's report"
    assert (await _withdraw(client, lab, order_id, rep["id"])).status_code == 409
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{rep['id']}/correction", headers=lab,
                          json={"file_id": (await upload(client, lab, order_id))["file_id"], "reason": "OTHER",
                                "values": values_for("CBC")})
    assert r.status_code == 409
    # The tests are pending again: the right report can be added.
    again = await add_report(client, lab, order_id, ["CBC"])
    assert again["version"] == 2 and await _status(owner_conn, order_id) == "REPORT_READY"


async def test_a_withdrawn_report_is_hidden_from_the_patient_and_never_published(client, make_member_key, owner_conn,
                                                                               monkeypatch):
    from app.config import get_settings
    from app.db import SessionLocal
    from app.results import abha
    from tests.test_patient_results import _abha_order
    phone = "+919812302602"
    w, order_id = await _abha_order(client, make_member_key, owner_conn, phone)
    keep = await add_report(client, H(w.near), order_id, ["HBA1C"])
    wrong = await add_report(client, H(w.near), order_id, ["CBC"])
    patient = await open_order(client, phone)
    await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=patient)
    assert (await _withdraw(client, H(w.near), order_id, wrong["id"])).status_code == 200
    patient = await open_order(client, phone) if (await client.get("/api/v1/patient/order/results",
                                                                     headers=patient)).status_code != 200 else patient
    out = (await client.get("/api/v1/patient/order/results", headers=patient)).json()
    assert [r["id"] for r in out["reports"]] == [keep["id"]]
    r = await client.post(f"/api/v1/patient/order/results/{wrong['id']}/download-link", headers=patient)
    assert r.status_code == 404
    monkeypatch.setattr(get_settings(), "ABDM_ENABLED", True)
    async with SessionLocal() as s:
        await abha.publish_requested(s, {"order_id": order_id, "report_id": wrong["id"]})    # no RuntimeError


async def test_withdrawal_after_completion_and_usage_counted_once(client, make_member_key, owner_conn):
    from app.db import SessionLocal
    from app.results.service import completed_orders
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    lab = H(w.near)
    a = await add_report(client, lab, order_id, ["CBC"])
    b = await add_report(client, lab, order_id, ["HBA1C", "LIPID"])
    assert await _status(owner_conn, order_id) == "COMPLETED"
    assert (await _withdraw(client, lab, order_id, b["id"], reason="WRONG_FILE")).json()["status"] == "REPORT_READY"
    assert (await _withdraw(client, lab, order_id, a["id"], reason="DUPLICATE")).json()["status"] == "IN_TESTING"
    await add_report(client, lab, order_id, ["CBC", "HBA1C", "LIPID"])
    assert await _status(owner_conn, order_id) == "COMPLETED"
    async with SessionLocal() as s:
        used = await completed_orders(s, w.near.member_id)
    assert [str(u.order_id) for u in used] == [order_id]               # the FIRST completion, once


# =========================================================================== 7. D-4 / D-5 not performed


async def test_a_lab_may_still_report_a_test_it_marked_not_performed(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await _hooked(client, owner_conn, w)
    lab = H(w.near)
    await add_report(client, lab, order_id, ["CBC"])
    assert (await _np(client, lab, order_id, "HBA1C")).status_code == 200
    out = await add_report(client, lab, order_id, ["HBA1C"])
    assert out["tests"] == ["HBA1C"]
    results = (await client.get(f"/api/v1/orders/{order_id}/results", headers=key_headers(w.clinic))).json()
    assert results["tests_not_performed"] == [] and results["tests_reported"] == ["CBC", "HBA1C"]
    assert "NOT_PERFORMED_CLEARED" in await _kinds(owner_conn, order_id)
    assert "order.test_not_performed_cleared" in await _hook_types(owner_conn, order_id)
    # In a COMPLETED order (completed by a not-performed mark), the late result still arrives; it stays COMPLETED.
    assert (await _np(client, lab, order_id, "LIPID")).json()["status"] == "COMPLETED"
    await add_report(client, lab, order_id, ["LIPID"])
    assert await _status(owner_conn, order_id) == "COMPLETED"
    assert (await _q(owner_conn, "SELECT count(*) AS n FROM order_events WHERE order_id = :o AND kind = "
                     "'STATUS_CHANGED' AND to_status = 'COMPLETED'", o=order_id)).n == 1


async def test_no_test_can_be_done_closes_the_order_not_billable(client, make_member_key, owner_conn):
    from app.db import SessionLocal
    from app.results.service import completed_orders
    phone = "+919812302701"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    lab = H(w.near)
    # Three new samples (the limit), then nothing can be done.
    for _ in range(3):
        assert (await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                                  headers=lab)).status_code == 200
        assert (await client.post(f"/api/v1/lab/orders/{order_id}/sample-collected", headers=lab)).status_code == 200
    for code in ("CBC", "HBA1C"):
        r = await _np(client, lab, order_id, code, reason="TEST_UNAVAILABLE")
        assert r.status_code == 200 and r.json()["status"] == "SAMPLE_COLLECTED", r.text
    r = await _np(client, lab, order_id, "LIPID", reason="TEST_UNAVAILABLE")
    assert r.json()["status"] == "CLOSED_NOT_PERFORMED", r.text
    assert await _attention(owner_conn, order_id) == "TEST_NOT_PERFORMED"
    assert (await messages_to(phone))[-1][0] == "RESULT_NOT_PERFORMED"
    async with SessionLocal() as s:
        assert await completed_orders(s, w.near.member_id) == []
    # Terminal: nothing more.
    assert (await upload(client, lab, order_id, expect=409))["detail"]["code"] == "ORDER_CLOSED"


async def test_completing_by_not_performed_texts_the_patient_once_more(client, make_member_key, owner_conn):
    """Survivor R24, and spec m-2: the text says some tests were not done."""
    phone = "+919812302702"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    await add_report(client, H(w.near), order_id, ["CBC", "HBA1C"])
    before = (await _templates(phone)).count("RESULT_READY")
    assert (await _np(client, H(w.near), order_id, "LIPID")).json()["status"] == "COMPLETED"
    texts = await messages_to(phone)
    assert [t for t, _b in texts].count("RESULT_READY") == before + 1
    assert "could not be done" in texts[-1][1]


async def test_a_non_completing_not_performed_mark_restarts_the_stall_clock(client, make_member_key, owner_conn):
    """Survivor R7 (data Q6)."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"])
    await owner_conn.execute(text("UPDATE orders SET status_changed_at = now() - interval '169 hours' WHERE id = :o"),
                             {"o": order_id})
    assert (await _sweep())["report_overdue"] == 1
    assert (await _np(client, H(w.near), order_id, "HBA1C")).status_code == 200
    assert (await _q(owner_conn, "SELECT stall_alerted_at IS NULL AS fresh FROM orders WHERE id = :o",
                     o=order_id)).fresh is True
    assert (await _sweep())["report_overdue"] == 0
    await owner_conn.execute(text("UPDATE orders SET result_progress_at = now() - interval '169 hours' "
                                  "WHERE id = :o"), {"o": order_id})
    assert (await _sweep())["report_overdue"] == 1


# =========================================================================== 8. D-6 texts that are never dropped


async def test_completion_correction_and_withdrawal_texts_are_always_sent(client, make_member_key, owner_conn,
                                                                         monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "RESULT_TEXTS_PER_ORDER_PER_DAY", 1)
    monkeypatch.setattr(get_settings(), "RESULT_TEXT_MERGE_MINUTES", 0)   # round 3: merging tested in round 3's file
    phone = "+919812302801"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    lab = H(w.near)
    cbc = await add_report(client, lab, order_id, ["CBC"])                        # partial: text 1
    await correct(client, lab, order_id, cbc["id"], tests=["CBC"])               # correction: always
    await add_report(client, lab, order_id, ["HBA1C"])                          # partial: throttled
    last = await add_report(client, lab, order_id, ["LIPID"])                    # completion: always
    assert await _templates(phone) == ["ORDER_SENT", "RESULT_READY", "RESULT_CORRECTED", "RESULT_READY"] or \
        [t for t in await _templates(phone) if t.startswith("RESULT")] == ["RESULT_READY", "RESULT_CORRECTED",
                                                                          "RESULT_READY"]
    assert "ready" in (await messages_to(phone))[-1][1] and "rest will follow" not in (await messages_to(phone))[-1][1]
    await _withdraw(client, lab, order_id, last["id"])
    assert (await messages_to(phone))[-1][0] == "RESULT_WITHDRAWN"


# =========================================================================== 9. D-7 the flag order and clearing


async def test_a_correction_outranks_overdue_and_clears_when_the_clinic_reads_it(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    await owner_conn.execute(text("UPDATE orders SET status_changed_at = now() - interval '169 hours' WHERE id = :o"),
                             {"o": order_id})
    assert (await _sweep())["report_overdue"] == 1
    await correct(client, H(w.near), order_id, rep["id"], tests=["CBC"])
    assert await _attention(owner_conn, order_id) == "REPORT_CORRECTED"
    # The lab reading its own order does not clear it; the clinic reading the results does.
    await client.get(f"/api/v1/lab/orders/{order_id}/results", headers=H(w.near))
    assert await _attention(owner_conn, order_id) == "REPORT_CORRECTED"
    # Round 3 (ruling E-7): an automatic API read clears nothing; a PERSON on the dashboard does.
    assert (await client.get(f"/api/v1/orders/{order_id}/results", headers=key_headers(w.clinic))).status_code == 200
    assert await _attention(owner_conn, order_id) == "REPORT_CORRECTED"
    staff = await staff_session(client, w.clinic.member_id)
    assert (await client.get(f"/api/v1/orders/{order_id}/results", headers=B(staff))).status_code == 200
    assert await _attention(owner_conn, order_id) == "REPORT_OVERDUE"            # the next cause, still unresolved


async def test_not_performed_and_withdrawn_flags_clear_on_review(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    await _np(client, H(w.near), order_id, "HBA1C")
    assert await _attention(owner_conn, order_id) == "TEST_NOT_PERFORMED"
    staff = await staff_session(client, w.clinic.member_id)             # round 3 (E-7): a person reviews
    await client.get(f"/api/v1/orders/{order_id}/results", headers=B(staff))
    assert await _attention(owner_conn, order_id) is None
    await _withdraw(client, H(w.near), order_id, rep["id"])
    assert await _attention(owner_conn, order_id) == "REPORT_WITHDRAWN"
    r = await client.post(f"/api/v1/orders/{order_id}/results/mark-reviewed", headers=key_headers(w.clinic))
    assert r.status_code == 200, r.text                                  # … or the EHR, naming the person
    assert await _attention(owner_conn, order_id) is None


async def test_recollection_clears_only_when_the_sample_is_collected_again(client, make_member_key, owner_conn):
    """Survivor R1 under ruling D-7 (data Q10c)."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    lab = H(w.near)
    await add_report(client, lab, order_id, ["CBC"])
    assert (await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                              headers=lab)).status_code == 200
    assert await _attention(owner_conn, order_id) == "RECOLLECTION_NEEDED"
    await add_report(client, lab, order_id, ["HBA1C"])                     # from the OLD sample
    assert await _attention(owner_conn, order_id) == "RECOLLECTION_NEEDED"
    await client.get(f"/api/v1/orders/{order_id}/results", headers=key_headers(w.clinic))
    assert await _attention(owner_conn, order_id) == "RECOLLECTION_NEEDED"   # reading does not take a sample
    r = await client.post(f"/api/v1/lab/orders/{order_id}/sample-collected", headers=lab)
    assert r.status_code == 200 and r.json()["status"] == "REPORT_READY", r.text
    assert await _attention(owner_conn, order_id) is None
    assert "SAMPLE_RECOLLECTED" in await _kinds(owner_conn, order_id)


async def test_a_timer_failure_never_hides_critical_and_a_retry_keeps_overdue(client, make_member_key, owner_conn,
                                                                             monkeypatch):
    """Data N-4 (Q11a, Q11b)."""
    from app.config import get_settings
    from app.orders import timers
    monkeypatch.setattr(get_settings(), "TIMER_MAX_FAILURES", 2)
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await owner_conn.execute(text("UPDATE orders SET status_changed_at = now() - interval '169 hours' WHERE id = :o"),
                             {"o": order_id})
    await owner_conn.execute(text("UPDATE critical_alerts SET escalate_due_at = now() + interval '1 day' "
                                  "WHERE order_id = :o"), {"o": order_id})
    real = timers._report_overdue

    async def broken(*_a, **_k):
        raise RuntimeError("boom")
    monkeypatch.setattr(timers, "_report_overdue", broken)
    for _ in range(2):
        await _sweep()
    assert await _attention(owner_conn, order_id) == "CRITICAL_RESULT"           # never hidden by TIMER_FAILED
    monkeypatch.setattr(timers, "_report_overdue", real)
    await owner_conn.execute(text("UPDATE orders SET timer_failed_at = now() - interval '2 hours' WHERE id = :o"),
                             {"o": order_id})
    await owner_conn.execute(text("UPDATE critical_alerts SET acknowledged_at = now(), acknowledged_by = 'x', "
                                  "acknowledged_role = 'DOCTOR', acknowledged_by_actor_type = 'API_KEY' "
                                  "WHERE order_id = :o"), {"o": order_id})
    assert (await _sweep())["report_overdue"] == 1
    assert await _attention(owner_conn, order_id) == "REPORT_OVERDUE"            # not lost after the retry


# =========================================================================== 10. N-2 cumulative + correction


async def test_a_correction_marks_every_cumulative_report_that_repeated_the_test(client, make_member_key, owner_conn):
    phone = "+919812303001"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    lab = H(w.near)
    v1 = await add_report(client, lab, order_id, ["CBC"])
    v2 = await add_report(client, lab, order_id, ["CBC", "HBA1C", "LIPID"])
    assert v2["repeated_tests"] == ["CBC"]
    v3 = await correct(client, lab, order_id, v1["id"], tests=["CBC"],
                       values=values_for("CBC", HB={"value_quantity": "7.0", "flag": "CRITICAL_LOW"}))
    for headers, path in ((key_headers(w.clinic), f"/api/v1/orders/{order_id}/results"),
                          (lab, f"/api/v1/lab/orders/{order_id}/results")):
        reports = {r["id"]: r for r in (await client.get(path, headers=headers)).json()["reports"]}
        assert reports[v2["id"]]["repeated_tests"] == ["CBC"]
        marks = reports[v2["id"]]["corrected_later"]
        assert [(m["test"], m["correction_report_id"]) for m in marks] == [("CBC", v3["id"])] and marks[0][
            "corrected_on"]
        assert reports[v3["id"]]["corrected_later"] == []
    patient = await open_order(client, phone)
    preports = {r["id"]: r for r in (await client.get("/api/v1/patient/order/results", headers=patient)).json()[
        "reports"]}
    assert [m["test"] for m in preports[v2["id"]]["corrected_later"]] == ["CBC"]
    # The value shown for CBC is the correction's.
    hb = [v for r in preports.values() for v in r["values"] if v["test_code"] == "HB"]
    assert [v["value_quantity"] for v in hb] == ["7.0"]


async def test_repeat_comparison_covers_unit_flag_range_comparator_and_loinc(client, make_member_key, owner_conn):
    """Survivors R10s, R11s, R12s, R25s; data N-10 (LOINC, and a missing analyte named as missing)."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    lab = H(w.near)
    await add_report(client, lab, order_id, ["CBC"])
    for change in ({"unit": "g/L"}, {"flag": "HIGH"}, {"reference_low": "11.9"}, {"comparator": "<"},
                   {"loinc_code": "1234-5"}):
        r = await add_report(client, lab, order_id, ["CBC", "HBA1C"], values=values_for("CBC", "HBA1C", HB=change),
                             expect=409)
        assert r["detail"]["code"] == "VALUE_DIFFERS" and "HB" in r["detail"]["message"], change
    partial = [v for v in values_for("CBC", "HBA1C") if v["test_code"] != "PLT"]
    r = await add_report(client, lab, order_id, ["CBC", "HBA1C"], values=partial, expect=409)
    assert "PLT" in r["detail"]["message"] and "missing" in r["detail"]["message"]


async def test_an_identical_repeated_critical_value_raises_no_second_alert(client, make_member_key, owner_conn):
    """Data N-11."""
    w, order_id, _doctor, session = await _critical_order(client, make_member_key, owner_conn)
    crit = values_for("CBC", PLT={"value_quantity": 9000, "flag": "CRITICAL_LOW"})
    await add_report(client, H(w.near), order_id, ["CBC"], values=crit)
    await client.post(f"/api/v1/orders/{order_id}/critical-alerts/acknowledge", headers=B(session))
    await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"], critical=True,
                     values=crit + values_for("HBA1C", "LIPID"))
    assert (await _q(owner_conn, "SELECT count(*) AS n FROM critical_alerts WHERE order_id = :o", o=order_id)).n == 1


# =========================================================================== 11. downloads and uploads


async def test_a_download_link_dies_when_the_requester_can_no_longer_see_the_order(client, make_member_key,
                                                                                  owner_conn):
    """Security N-2: the same visibility check as the results page."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    path = f"/api/v1/orders/{order_id}/results/{rep['id']}/download-link"
    await owner_conn.execute(text("UPDATE members SET doctors_see_all_clinic_orders = true WHERE id = :c"),
                             {"c": w.clinic.member_id})
    other_id, other = await doctor_session(client, owner_conn, w.clinic.member_id, "9000086001", "KA/R2/1")
    url = (await client.post(path, headers=B(other))).json()["url"]
    await owner_conn.execute(text("UPDATE members SET doctors_see_all_clinic_orders = false WHERE id = :c"),
                             {"c": w.clinic.member_id})
    assert (await client.get(url)).status_code == 404                   # see-all switched off
    await owner_conn.execute(text("UPDATE members SET doctors_see_all_clinic_orders = true WHERE id = :c"),
                             {"c": w.clinic.member_id})
    url = (await client.post(path, headers=B(other))).json()["url"]
    await owner_conn.execute(text("UPDATE doctors SET is_active = false WHERE id = :d"), {"d": other_id})
    assert (await client.get(url)).status_code == 404                   # doctor record deactivated
    staff = await staff_session(client, w.clinic.member_id)
    url = (await client.post(path, headers=B(staff))).json()["url"]
    assert (await client.get(url)).status_code == 200
    url = (await client.post(path, headers=B(staff))).json()["url"]
    assert (await client.post("/api/v1/auth/sign-out", headers=B(staff))).status_code == 200
    assert (await client.get(url)).status_code == 404                   # signed out


async def test_a_doctor_unlinked_by_the_clinic_loses_the_link(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+919000086101",
                                  full_name="Clinic Admin Test")
    admin = B((await sign_in(client, "9000086101", "+919000086101"))["session_token"])
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    await owner_conn.execute(text("UPDATE members SET doctors_see_all_clinic_orders = true WHERE id = :c"),
                             {"c": w.clinic.member_id})
    other_id, other = await doctor_session(client, owner_conn, w.clinic.member_id, "9000086002", "KA/R2/2")
    url = (await client.post(f"/api/v1/orders/{order_id}/results/{rep['id']}/download-link",
                             headers=B(other))).json()["url"]
    assert (await client.post(f"/api/v1/members/me/doctors/{other_id}/unlink", headers=admin)).status_code == 200
    assert (await client.get(url)).status_code == 404


async def test_a_patient_cannot_download_a_superseded_report_even_with_a_live_old_link(client, make_member_key,
                                                                                    owner_conn):
    """Survivor R18: the superseded check itself (the old link is revived to isolate it)."""
    phone = "+919812303101"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    first = await add_report(client, H(w.near), order_id, ["CBC"])
    patient = await open_order(client, phone)
    url = (await client.post(f"/api/v1/patient/order/results/{first['id']}/download-link",
                             headers=patient)).json()["url"]
    await correct(client, H(w.near), order_id, first["id"], tests=["CBC"])
    await owner_conn.execute(text("UPDATE patient_links SET revoked_at = NULL WHERE order_id = :o"), {"o": order_id})
    await owner_conn.execute(text("UPDATE patient_sessions SET revoked_at = NULL WHERE order_id = :o"),
                             {"o": order_id})
    assert (await client.get(url)).status_code == 404


async def test_the_upload_checks_the_lab_and_order_before_reading_the_body(client, make_member_key, owner_conn,
                                                                          monkeypatch):
    """Security N-1."""
    from starlette.requests import Request

    from app.config import get_settings
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    reads = []
    real_body = Request.body

    async def spy(self):
        reads.append(1)
        return await real_body(self)
    real_stream = Request.stream

    def spy_stream(self):
        reads.append(1)
        return real_stream(self)
    monkeypatch.setattr(Request, "body", spy)
    monkeypatch.setattr(Request, "stream", spy_stream)
    big = PDF + b"0" * (2 * 1024 * 1024)
    r = await client.post(f"/api/v1/lab/orders/{order_id}/report-files", content=big,
                          headers={**key_headers(w.clinic), "Content-Type": "application/pdf"})
    assert r.status_code == 403 and reads == []
    r = await client.post(f"/api/v1/lab/orders/{uuid.uuid4()}/report-files", content=big,
                          headers={**H(w.near), "Content-Type": "application/pdf"})
    assert r.status_code == 404 and reads == []
    monkeypatch.setattr(get_settings(), "REPORT_MAX_BYTES", 1000)
    r = await client.post(f"/api/v1/lab/orders/{order_id}/report-files", content=big,
                          headers={**H(w.near), "Content-Type": "application/pdf"})
    assert r.status_code == 413 and reads == []


async def test_the_unattached_upload_cap_holds_under_concurrency(client, make_member_key, owner_conn, monkeypatch):
    """Data N-6."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "REPORT_UNATTACHED_FILES_PER_ORDER_PER_DAY", 2)
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    answers = await asyncio.gather(*[client.post(f"/api/v1/lab/orders/{order_id}/report-files", content=PDF,
                                                 headers={**H(w.near), "Content-Type": "application/pdf"})
                                     for _ in range(8)])
    assert sorted(a.status_code for a in answers) == [201, 201] + [429] * 6
    assert await count(owner_conn, "SELECT count(*) FROM report_files WHERE order_id = :o", o=order_id) == 2


async def test_the_upload_cap_counts_only_unattached_files(client, make_member_key, owner_conn, monkeypatch):
    """Survivor R19."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "REPORT_UNATTACHED_FILES_PER_ORDER_PER_DAY", 2)
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"])
    await add_report(client, H(w.near), order_id, ["HBA1C"])
    for _ in range(2):
        await upload(client, H(w.near), order_id)


# =========================================================================== 12. acknowledgement doors (spec M-6)


async def test_a_clinic_admin_session_and_an_ehr_naming_the_person_may_acknowledge(client, make_member_key,
                                                                                  owner_conn):
    w = await world(client, make_member_key, owner_conn)
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    await authorise(owner_conn, w.clinic.member_id, ehr.member_id)
    o = await place(client, key_headers(ehr), {**body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                      phone="+919812303201"), "clinic_id": str(w.clinic.member_id)})
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
    first = await add_report(client, H(w.near), o["id"], ["CBC"], critical=True)
    await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+919000086201", full_name="Clinic Admin Test")
    admin = B((await sign_in(client, "9000086201", "+919000086201"))["session_token"])
    ack = f"/api/v1/orders/{o['id']}/critical-alerts/acknowledge"
    assert (await client.post(ack, headers=admin)).json()["acknowledged"] == 1
    assert (await _q(owner_conn, "SELECT acknowledged_role FROM critical_alerts WHERE order_id = :o",
                     o=o["id"])).acknowledged_role == "CLINIC_ADMIN"
    await correct(client, H(w.near), o["id"], first["id"], tests=["CBC"], critical=True)
    r = await client.post(ack, headers=key_headers(ehr, actor="ehr:dr-mehta"))
    assert r.status_code == 200 and r.json()["acknowledged"] == 1
    row = await _q(owner_conn, "SELECT acknowledged_role, acknowledged_by FROM critical_alerts WHERE order_id = :o "
                   "ORDER BY raised_at DESC LIMIT 1", o=o["id"])
    assert (row.acknowledged_role, row.acknowledged_by) == ("API_KEY", "ehr:dr-mehta")


async def test_the_new_signals_reach_the_sender(client, make_member_key, owner_conn):
    """Spec m-7: order.test_not_performed and order.critical_unreached are delivered."""
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn, doctor_login=False)
    await _hooked(client, owner_conn, w)
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await _np(client, H(w.near), order_id, "HBA1C")
    await _backdate_alert(owner_conn, order_id)
    await _sweep()
    types = await _hook_types(owner_conn, order_id)
    assert "order.test_not_performed" in types and "order.critical_unreached" in types


# =========================================================================== 13. migrations round trip (data N-3)


async def test_migrations_0036_to_head_go_down_and_up_again():
    """Data N-3. The types re-created by the round trip get new ids: the pooled connections (which cache type ids) are
    closed before and after, or the next tests would fail on stale caches."""
    import os
    import subprocess
    import sys

    from app.db import dispose_engines
    await dispose_engines()

    from tests.conftest import TEST_MIGRATION_DATABASE_URL
    env = {**os.environ, "MIGRATION_DATABASE_URL": TEST_MIGRATION_DATABASE_URL}
    run = lambda *a: subprocess.run([sys.executable, "-m", "alembic", *a], cwd=str(BACKEND), env=env,  # noqa: E731
                                    capture_output=True, text=True, timeout=300)
    for step in (("downgrade", "0035_plan04a_round3"), ("upgrade", "head"), ("downgrade", "0036_results"),
                 ("upgrade", "head")):
        result = run(*step)
        assert result.returncode == 0, (step, result.stderr[-2000:])
    await dispose_engines()
