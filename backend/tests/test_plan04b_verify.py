"""Plan 04B, focused verification after round 3: the 2 blocking items (security NEW-1 / B-1, NEW-2 / B-2), rulings
F-1..F-3 and the minors — written BEFORE the fixes. Reports: .superpowers/sdd/2026-11-26-plan-04b-results/verify-*.md."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from tests.orders_helpers import key_headers, messages_to
from tests.results_helpers import H, add_report, at_sample, correct, upload, values_for
from tests.test_patient_links import open_order
from tests.test_plan04b_round2 import _as_app_refused, _np, _withdraw

REASONS = ("WRONG_PATIENT", "WRONG_ORDER", "WRONG_FILE", "DUPLICATE", "OTHER")


async def _status(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": order_id})).scalar_one()


async def _move_to_mid(client, w, order_id, phone):
    """Lab A (near) asks for a new sample, cannot take it and releases; the patient picks lab B (mid), which collects."""
    lab = H(w.near)
    assert (await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                              headers=lab)).status_code == 200
    assert (await client.post(f"/api/v1/lab/orders/{order_id}/release", json={"reason": "TEST_NOT_AVAILABLE"},
                              headers=lab)).status_code == 200
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.mid.member_id)}, headers=patient)
    assert r.status_code == 200, r.text
    for step in ("accept", "sample-collected"):
        r = await client.post(f"/api/v1/lab/orders/{order_id}/{step}", headers=H(w.mid))
        assert r.status_code == 200, (step, r.text)


# =========================================================================== B-1 another lab's withdrawn report


async def test_a_second_lab_never_sees_the_first_labs_withdrawn_report(client, make_member_key, owner_conn):
    phone = "+919812306101"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    a, b = H(w.near), H(w.mid)
    rep = await add_report(client, a, order_id, ["CBC"], comment="Sunita Devi tube",
                           values=values_for("CBC", HB={"comment": "Ramesh value", "value_quantity": "4.7531"}))
    early = (await client.post(f"/api/v1/lab/orders/{order_id}/results/{rep['id']}/download-link", headers=a)
             ).json()["url"]
    assert (await _withdraw(client, a, order_id, rep["id"], note="Report belonged to Ramesh Kumar")).status_code == 200
    await _move_to_mid(client, w, order_id, phone)
    # Lab B: a marker only, no file, no link.
    out = (await client.get(f"/api/v1/lab/orders/{order_id}/results", headers=b)).json()
    marker = next(r for r in out["reports"] if r["id"] == rep["id"])
    assert (marker["status"], marker["values"], marker["file_id"], marker["comment"], marker["withdrawal_note"]) == (
        "WITHDRAWN", [], None, None, None), marker
    assert "Ramesh" not in str(out) and "Sunita" not in str(out) and "4.7531" not in str(out)
    r = await client.post(f"/api/v1/lab/orders/{order_id}/results/{rep['id']}/download-link", headers=b)
    assert r.status_code == 404, r.text
    view = (await client.get(f"/api/v1/lab/orders/{order_id}", headers=b)).json()
    assert view["critical_alert"] is None and "Ramesh" not in str(view)
    assert (await client.get(f"/api/v1/lab/reports/{rep['id']}", headers=b)).status_code == 404
    # Lab A keeps its own report (ruling F-4): by its id, whole, with a fresh link; its earlier link still works.
    assert (await client.get(f"/api/v1/lab/orders/{order_id}/results", headers=a)).status_code == 404
    own = await client.get(f"/api/v1/lab/reports/{rep['id']}", headers=a)
    assert own.status_code == 200, own.text
    own = own.json()
    assert (own["status"], own["withdrawal_note"], own["comment"]) == (
        "WITHDRAWN", "Report belonged to Ramesh Kumar", "Sunita Devi tube")
    assert "4.7531" in str(own["values"])
    r = await client.post(f"/api/v1/lab/reports/{rep['id']}/download-link", headers=a)
    assert r.status_code == 200, r.text
    assert (await client.get(r.json()["url"])).status_code == 200
    assert (await client.get(early)).status_code == 200


async def test_a_lab_reads_only_its_own_reports_by_id(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    assert (await client.get(f"/api/v1/lab/reports/{rep['id']}", headers=H(w.near))).status_code == 200
    for other in (H(w.mid), key_headers(w.clinic)):
        r = await client.get(f"/api/v1/lab/reports/{rep['id']}", headers=other)
        assert r.status_code in (403, 404), r.text


# =========================================================================== B-2 no 5xx after any withdrawal


async def test_a_restored_version_can_be_corrected_again(client, make_member_key, owner_conn):
    phone = "+919812306201"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    lab = H(w.near)
    v1 = await add_report(client, lab, order_id, ["CBC"])
    v2 = await correct(client, lab, order_id, v1["id"], tests=["CBC"])
    assert (await _withdraw(client, lab, order_id, v2["id"], reason="WRONG_FILE")).status_code == 200
    v3 = await correct(client, lab, order_id, v1["id"], tests=["CBC"],
                       values=values_for("CBC", HB={"value_quantity": "8.8"}))
    assert v3["corrects_report_id"] == v1["id"]
    rows = (await client.get(f"/api/v1/lab/orders/{order_id}/results", headers=lab)).json()["reports"]
    assert {r["id"]: r["status"] for r in rows} == {v1["id"]: "SUPERSEDED", v2["id"]: "WITHDRAWN",
                                                    v3["id"]: "CURRENT"}
    patient = await open_order(client, phone)
    out = (await client.get("/api/v1/patient/order/results", headers=patient)).json()
    assert [r["id"] for r in out["reports"]] == [v3["id"]]


async def test_every_report_action_after_every_withdrawal_answers_without_a_server_error(client, make_member_key,
                                                                                        owner_conn, monkeypatch):
    """Property-style (B-2): for each withdrawal reason, on an original and on a correction, then every report action
    on every report of the order — never a 5xx."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "REPORT_CHANGES_PER_ORDER_PER_DAY", 1000)
    phones = iter(range(9812306300, 9812306399))
    for reason in REASONS:
        for on_correction in (False, True):
            w, order_id = await at_sample(client, make_member_key, owner_conn, phone=f"+91{next(phones)}")
            lab = H(w.near)
            v1 = await add_report(client, lab, order_id, ["CBC"])
            await add_report(client, lab, order_id, ["HBA1C"])
            target = (await correct(client, lab, order_id, v1["id"], tests=["CBC"]))["id"] if on_correction \
                else v1["id"]
            r = await _withdraw(client, lab, order_id, target, reason=reason)
            assert r.status_code == 200, (reason, on_correction, r.text)
            reports = (await client.get(f"/api/v1/lab/orders/{order_id}/results", headers=lab)).json()["reports"]
            for rep in reports:
                for code_set in (["CBC"], ["HBA1C"]):
                    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{rep['id']}/correction",
                                          headers=lab, json={"file_id": (await upload(client, lab, order_id))["file_id"],
                                                             "reason": "OTHER", "tests": code_set,
                                                             "values": values_for(*code_set)})
                    assert r.status_code < 500, (reason, on_correction, "correct", rep["version"], r.text)
                for again in REASONS:
                    r = await _withdraw(client, lab, order_id, rep["id"], reason=again)
                    assert r.status_code < 500, (reason, on_correction, "withdraw", again, r.text)
            for codes in (["CBC"], ["LIPID"], ["CBC", "HBA1C", "LIPID"]):
                r = await client.post(f"/api/v1/lab/orders/{order_id}/reports", headers=lab,
                                      json={"file_id": (await upload(client, lab, order_id))["file_id"],
                                            "tests": codes, "values": values_for(*codes)})
                assert r.status_code < 500, (reason, on_correction, "report", codes, r.text)
            for path, body in (("recollection-needed", {"reason": "OTHER"}), ("tests/LIPID/not-performed",
                                                                                {"reason": "OTHER"})):
                r = await client.post(f"/api/v1/lab/orders/{order_id}/{path}", headers=lab, json=body)
                assert r.status_code < 500, (reason, on_correction, path, r.text)


# =========================================================================== F-1 / F-2 / F-3


async def test_a_wrong_patient_withdrawal_is_never_refused_by_the_daily_cap(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    lab = H(w.near)
    cbc = await add_report(client, lab, order_id, ["CBC"])
    hba = await add_report(client, lab, order_id, ["HBA1C"])
    for _ in range(4):
        cbc = await correct(client, lab, order_id, cbc["id"], tests=["CBC"])
    assert (await _withdraw(client, lab, order_id, hba["id"], reason="WRONG_PATIENT")).status_code == 200  # 5th
    r = await correct(client, lab, order_id, cbc["id"], tests=["CBC"], expect=429)     # it still counts
    assert r["detail"]["code"] == "TOO_MANY_CHANGES"
    assert (await _withdraw(client, lab, order_id, cbc["id"], reason="DUPLICATE")).status_code == 429
    assert (await _withdraw(client, lab, order_id, cbc["id"], reason="WRONG_ORDER")).status_code == 200


async def test_a_withdrawal_text_is_never_merged(client, make_member_key, owner_conn):
    phone = "+919812306401"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])        # completion: texted
    assert (await _withdraw(client, H(w.near), order_id, rep["id"])).status_code == 200   # seconds later
    template, sms = (await messages_to(phone))[-1]
    assert template == "RESULT_WITHDRAWN" and "issued in error" in sms


async def test_value_and_range_text_are_short(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    lab = H(w.near)

    async def report(**hb):
        return await client.post(f"/api/v1/lab/orders/{order_id}/reports", headers=lab,
                                 json={"file_id": (await upload(client, lab, order_id))["file_id"], "tests": ["CBC"],
                                       "values": values_for("CBC", HB=hb)})
    assert (await report(value_text="x" * 41, value_quantity=None)).status_code == 422
    assert (await report(reference_text="y" * 61)).status_code == 422
    r = await report(value_text="x" * 40, value_quantity=None, reference_text="y" * 60)
    assert r.status_code == 201, r.text


# =========================================================================== minors


async def test_the_database_refuses_a_move_back_while_results_are_current(client, make_member_key, owner_conn):
    """Data N-2: the trigger checks the DATA, not the caller's word."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    await owner_conn.execute(text("SELECT set_config('order_network.transition_via', 'WITHDRAWAL', false)"))
    try:
        with pytest.raises(Exception, match="current report"):
            await owner_conn.execute(text("UPDATE orders SET status = 'IN_TESTING' WHERE id = :o"), {"o": order_id})
        with pytest.raises(Exception, match="pending"):
            await owner_conn.execute(text("UPDATE orders SET status = 'REPORT_READY' WHERE id = :o"),
                                     {"o": order_id})
    finally:
        await owner_conn.execute(text("SELECT set_config('order_network.transition_via', '', false)"))
    assert await _status(owner_conn, order_id) == "COMPLETED"


async def test_the_mark_after_a_restore_says_withdrawn_with_the_withdrawal_date(client, make_member_key, owner_conn):
    """Data N-3."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    lab = H(w.near)
    v1 = await add_report(client, lab, order_id, ["CBC"])
    v2 = await correct(client, lab, order_id, v1["id"], tests=["CBC"],
                       values=values_for("CBC", HB={"value_quantity": "7.0"}))
    v3 = await add_report(client, lab, order_id, ["CBC", "HBA1C"],
                          values=values_for("CBC", "HBA1C", HB={"value_quantity": "7.0"}))
    await _withdraw(client, lab, order_id, v2["id"], reason="WRONG_FILE")
    withdrawn_at = (await owner_conn.execute(text("SELECT withdrawn_at FROM order_reports WHERE id = :r"),
                                             {"r": v2["id"]})).scalar_one()
    rows = (await client.get(f"/api/v1/lab/orders/{order_id}/results", headers=lab)).json()["reports"]
    mark = next(r for r in rows if r["id"] == v3["id"])["corrected_later"]
    assert [(m["test"], m["change"], m["correction_report_id"]) for m in mark] == [("CBC", "WITHDRAWN", v1["id"])]
    from datetime import datetime
    assert datetime.fromisoformat(mark[0]["corrected_on"]) == withdrawn_at


async def test_a_mark_is_cleared_only_by_a_report_of_that_test(client, make_member_key, owner_conn, db_session):
    """Security M-2 remainder."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await _np(client, H(w.near), order_id, "LIPID")
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    await _as_app_refused(db_session, "UPDATE order_tests_not_performed SET cleared_at = now(), cleared_by_report_id ="
                          " :r WHERE order_id = :o", {"r": rep["id"], "o": order_id}, "that test")
    # The real path still clears it.
    await add_report(client, H(w.near), order_id, ["LIPID"])
    assert (await owner_conn.execute(text("SELECT cleared_at IS NOT NULL FROM order_tests_not_performed WHERE "
                                          "order_id = :o"), {"o": order_id})).scalar_one() is True


async def test_a_resend_on_a_closed_order_says_why(client, make_member_key, owner_conn):
    """Spec m-V4."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    for code in ("CBC", "HBA1C", "LIPID"):
        await _np(client, H(w.near), order_id, code)
    r = await client.post(f"/api/v1/orders/{order_id}/resend-link", headers=key_headers(w.clinic))
    assert r.status_code == 409 and "could be performed" in r.json()["detail"]["message"], r.text


def test_abha_texts_speak_of_the_orders_results():
    """Spec m-V4: one answer covers the order's results, so no sentence says "this report"."""
    from app.results import abha
    texts = [abha.QUESTION, *abha._NOT_POSSIBLE.values(), *(abha._message(d) for d in (None, *abha.AbhaDecision))]
    assert not [t for t in texts if "this report" in t or "Your report" in t], texts
    assert "this report" not in (abha.__doc__ or "")


# =========================================================================== final check (NEW-A..F, survivors)


async def _attention(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT attention FROM orders WHERE id = :o"), {"o": order_id})).scalar_one()


async def test_no_lab_read_ever_clears_the_clinics_flags(client, make_member_key, owner_conn):
    """NEW-A (E-7): only a person on the CLINIC side answers flags. Every lab read path — the former lab's own report
    by id (key and staff session), the current lab's results, order view and order list — leaves them alone."""
    from tests.results_helpers import lab_staff
    phone = "+919812306501"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    await _withdraw(client, H(w.near), order_id, rep["id"])
    await _move_to_mid(client, w, order_id, phone)
    assert await _attention(owner_conn, order_id) == "REPORT_WITHDRAWN"
    staff_a = await lab_staff(client, w.near.member_id)
    staff_b = await lab_staff(client, w.mid.member_id)
    for headers in (H(w.near), staff_a):
        assert (await client.get(f"/api/v1/lab/reports/{rep['id']}", headers=headers)).status_code == 200
        assert await _attention(owner_conn, order_id) == "REPORT_WITHDRAWN", "the former lab's read cleared the flag"
    mid = await add_report(client, H(w.mid), order_id, ["CBC"])
    await correct(client, H(w.mid), order_id, mid["id"], tests=["CBC"])
    assert await _attention(owner_conn, order_id) == "REPORT_CORRECTED"
    for headers in (H(w.near), staff_a):
        await client.get(f"/api/v1/lab/reports/{rep['id']}", headers=headers)
    for headers in (H(w.mid), staff_b):
        for path in (f"/api/v1/lab/orders/{order_id}/results", f"/api/v1/lab/orders/{order_id}", "/api/v1/lab/orders"):
            assert (await client.get(path, headers=headers)).status_code == 200, path
            assert await _attention(owner_conn, order_id) == "REPORT_CORRECTED", path


async def test_the_own_report_read_is_audited_naming_the_report(client, make_member_key, owner_conn):
    """NEW-C and the F4-own-route-audit survivor."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    assert (await client.get(f"/api/v1/lab/reports/{rep['id']}", headers=H(w.near))).status_code == 200
    rows = (await owner_conn.execute(text(
        "SELECT detail->>'report_id', detail->>'order_id', member_id::text FROM audit_events WHERE action = "
        "'report.viewed'"))).all()
    assert rows == [(rep["id"], order_id, str(w.near.member_id))], rows


async def test_the_lab_views_list_only_that_labs_critical_alerts(client, make_member_key, owner_conn):
    """NEW-B and the B1-alert-filter survivor: lab A's report is CRITICAL."""
    phone = "+919812306601"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await _withdraw(client, H(w.near), order_id, rep["id"])
    await _move_to_mid(client, w, order_id, phone)
    view = (await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(w.mid))).json()
    assert view["critical_alert"] is None, view["critical_alert"]
    results = (await client.get(f"/api/v1/lab/orders/{order_id}/results", headers=H(w.mid))).json()
    assert results["critical_alerts"] == [], results["critical_alerts"]
    clinic = (await client.get(f"/api/v1/orders/{order_id}/results", headers=key_headers(w.clinic))).json()
    assert [a["report_id"] for a in clinic["critical_alerts"]] == [rep["id"]]     # the clinic still sees the history


async def test_another_labs_link_stops_when_the_report_is_withdrawn(client, make_member_key, owner_conn):
    """The B1-issuer-others survivor: the download re-check itself refuses another lab's withdrawn report."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    await owner_conn.execute(text("UPDATE orders SET lab_member_id = :b WHERE id = :o"),
                             {"b": w.mid.member_id, "o": order_id})
    r = await client.post(f"/api/v1/lab/orders/{order_id}/results/{rep['id']}/download-link", headers=H(w.mid))
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    await owner_conn.execute(text(
        "UPDATE order_reports SET withdrawn_at = now(), withdrawal_reason = 'WRONG_PATIENT', withdrawn_by = 'test', "
        "withdrawn_by_actor_type = 'API_KEY' WHERE id = :r"), {"r": rep["id"]})
    assert (await client.get(url)).status_code == 404


async def test_a_rejected_labs_link_stops_working(client, make_member_key, owner_conn):
    """NEW-D: the re-check refuses a lab that is no longer approved, even for its own report."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    url = (await client.post(f"/api/v1/lab/reports/{rep['id']}/download-link", headers=H(w.near))).json()["url"]
    await owner_conn.execute(text("UPDATE members SET verification_status = 'REJECTED' WHERE id = :m"),
                             {"m": w.near.member_id})
    assert (await client.get(url)).status_code == 404


async def test_report_tests_are_written_only_with_their_new_report(client, make_member_key, owner_conn, db_session):
    """NEW-E: the service role cannot add a test row to a report written in an earlier transaction."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await _np(client, H(w.near), order_id, "LIPID")
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    lipid = (await owner_conn.execute(text("SELECT id FROM catalogue_tests WHERE code = 'LIPID'"))).scalar_one()
    await _as_app_refused(db_session, "INSERT INTO order_report_tests (report_id, order_id, test_id, current) VALUES "
                          "(:r, :o, :t, false)", {"r": rep["id"], "o": order_id, "t": lipid}, "same transaction")
