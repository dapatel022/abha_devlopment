"""Plan 04B review round 3 (final): regression tests for the 2 Critical and the Important findings, owner rulings
E-1..E-9, the minors and the 7 fresh mutation survivors (F1, F4, F12, F15, F17, F20, F22) — written BEFORE the fixes.
Rulings: docs/superpowers/specs/2026-11-26-amendments-results.md."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from tests.orders_helpers import B, body, count, key_headers, messages_to, place, staff_session
from tests.results_helpers import H, add_report, at_sample, correct, move_alert_clock, upload, values_for
from tests.test_critical_alerts import _backdate_alert, _critical_order, _sweep
from tests.test_patient_links import open_order
from tests.test_people import make_user
from tests.test_plan04b_round2 import _hooked, _np, _q, _set_contact_phone, _withdraw
from tests.test_shortlist import doctor_session


async def _attention(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT attention FROM orders WHERE id = :o"), {"o": order_id})).scalar_one()


async def _status(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": order_id})).scalar_one()


async def _templates(phone):
    return [t for t, _b in await messages_to(phone) if t != "OTP"]


async def _review(client, w, order_id):
    """A PERSON on the clinic's dashboard opens the results (ruling E-7: only that, or mark-reviewed, clears flags)."""
    staff = await staff_session(client, w.clinic.member_id)
    r = await client.get(f"/api/v1/orders/{order_id}/results", headers=B(staff))
    assert r.status_code == 200, r.text
    return r.json()


# =========================================================================== C-1 every allow-listed enum value


def test_every_enum_value_in_the_payload_allow_lists_is_accepted():
    """A new state, reason or event kind must never again break webhooks or audit rows silently (data C-1)."""
    from app.orders.states import EventKind, EventReason, OrderStatus
    from app.payloads import validate_audit_detail, validate_event_payload
    from app.results.models import AbhaDecision, NotPerformedReason, ReportKind, WithdrawalReason
    from app.webhooks.service import EVENT_TYPES
    base = {"id": uuid.uuid4(), "type": "order.status_changed", "order_kind": "LAB", "order_id": uuid.uuid4(),
            "seq": 1, "status": "SENT", "clinical_details_present": False, "occurred_at": "2026-11-26T00:00:00Z"}
    for status in OrderStatus:
        validate_event_payload("webhook.order", {**base, "status": status.value, "previous_status": status.value})
    for reason in EventReason:
        validate_event_payload("webhook.order", {**base, "reason": reason.value})
    assert set(EVENT_TYPES) == set(EventKind), set(EventKind) - set(EVENT_TYPES)
    for kind in EventKind:
        validate_event_payload("webhook.order", {**base, "type": EVENT_TYPES[kind]})
    o, t, r = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    for reason in NotPerformedReason:
        validate_audit_detail("test.not_performed", {"order_id": o, "test_id": t, "reason": reason.value})
    for reason in WithdrawalReason:
        validate_audit_detail("report.withdrawn", {"order_id": o, "report_id": r, "reason": reason.value})
    for kind in ReportKind:
        validate_audit_detail("report.added", {"order_id": o, "report_id": r, "version": 1, "kind": kind.value,
                                               "critical": False, "completes_order": False, "test_count": 1,
                                               "value_count": 0})
    for decision in AbhaDecision:
        validate_audit_detail("abha.agreement_recorded", {"order_id": o, "decision": decision.value})


async def test_closing_an_order_with_webhooks_on_queues_the_closed_status(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await _hooked(client, owner_conn, w)
    for code in ("CBC", "HBA1C"):
        assert (await _np(client, H(w.near), order_id, code)).status_code == 200
    r = await _np(client, H(w.near), order_id, "LIPID")
    assert r.status_code == 200 and r.json()["status"] == "CLOSED_NOT_PERFORMED", r.text
    statuses = (await owner_conn.execute(text(
        "SELECT payload->>'status' FROM webhook_deliveries WHERE order_id = :o AND event_type = "
        "'order.status_changed'"), {"o": order_id})).scalars().all()
    assert "CLOSED_NOT_PERFORMED" in statuses


# =========================================================================== C-2 transitions keyed by action


async def test_in_testing_never_moves_a_reported_order_back(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"])
    r = await client.post(f"/api/v1/lab/orders/{order_id}/in-testing", headers=H(w.near))
    assert r.status_code == 409 and await _status(owner_conn, order_id) == "REPORT_READY"
    assert "'in-testing' is not possible" in r.json()["detail"]["message"]    # the action's own check answers
    await add_report(client, H(w.near), order_id, ["HBA1C", "LIPID"])
    r = await client.post(f"/api/v1/lab/orders/{order_id}/in-testing", headers=H(w.near))
    assert r.status_code == 409 and await _status(owner_conn, order_id) == "COMPLETED"
    # The database refuses the backward move too, unless it comes through a withdrawal.
    with pytest.raises(Exception, match="current report"):     # 0040: the database checks the data
        await owner_conn.execute(text("UPDATE orders SET status = 'IN_TESTING' WHERE id = :o"), {"o": order_id})


#: (action, from-state) → the state it leads to. Everything else must be refused and change nothing.
ALLOWED = {
    ("accept", "SENT"): "ACCEPTED",
    ("decline", "SENT"): "AWAITING_PATIENT_CHOICE",
    ("release", "ACCEPTED"): "AWAITING_PATIENT_CHOICE",
    ("sample-collected", "ACCEPTED"): "SAMPLE_COLLECTED",
    ("in-testing", "SAMPLE_COLLECTED"): "IN_TESTING",
    ("recollection-needed", "SAMPLE_COLLECTED"): "ACCEPTED",
    ("recollection-needed", "IN_TESTING"): "ACCEPTED",
    ("recollection-needed", "REPORT_READY"): "REPORT_READY",
    ("not-performed", "SAMPLE_COLLECTED"): "SAMPLE_COLLECTED",
    ("not-performed", "IN_TESTING"): "IN_TESTING",
    ("not-performed", "REPORT_READY"): "REPORT_READY",
    ("cancel", "AWAITING_PATIENT_CHOICE"): "CANCELLED",
    ("cancel", "AWAITING_PATIENT_CONFIRMATION"): "CANCELLED",
    ("cancel", "SENT"): "CANCELLED",
    ("cancel", "ACCEPTED"): "CANCELLED",
}
ACTIONS = {
    "accept": ("lab", "accept", None),
    "decline": ("lab", "decline", {"reason": "NO_CAPACITY"}),
    "release": ("lab", "release", {"reason": "TEST_NOT_AVAILABLE"}),
    "sample-collected": ("lab", "sample-collected", None),
    "in-testing": ("lab", "in-testing", None),
    "recollection-needed": ("lab", "recollection-needed", {"reason": "OTHER"}),
    "not-performed": ("lab", "tests/CBC/not-performed", {"reason": "OTHER"}),
    "cancel": ("clinic", "cancel", {"reason": "OTHER"}),
}


async def test_every_action_moves_only_from_its_own_states(client, make_member_key, owner_conn):
    """Property test (data C-2): every lab and clinic action × every order state — only the listed moves succeed;
    everything else is refused (4xx, never 5xx) and leaves the status unchanged."""
    from app.orders.states import OrderStatus
    from tests.orders_helpers import world
    w = await world(client, make_member_key, owner_conn)
    phones = iter(range(9812304000, 9812309999))
    for state in OrderStatus:
        for action, (who, path, payload) in ACTIONS.items():
            o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                                phone=f"+91{next(phones)}"))
            await owner_conn.execute(text("ALTER TABLE orders DISABLE TRIGGER trg_orders_status_guard"))
            try:
                await owner_conn.execute(text("UPDATE orders SET status = :s WHERE id = :o"),
                                         {"s": state.value, "o": o["id"]})
            finally:
                await owner_conn.execute(text("ALTER TABLE orders ENABLE TRIGGER trg_orders_status_guard"))
            if who == "lab":
                r = await client.post(f"/api/v1/lab/orders/{o['id']}/{path}", headers=H(w.near),
                                      **({"json": payload} if payload else {}))
            else:
                r = await client.post(f"/api/v1/orders/{o['id']}/{path}", headers=key_headers(w.clinic), json=payload)
            expected = ALLOWED.get((action, state.value))
            now = await _status(owner_conn, o["id"])
            if expected is None:
                assert 400 <= r.status_code < 500 and now == state.value, (action, state, r.status_code, r.text)
            else:
                assert r.status_code == 200 and now == expected, (action, state, r.status_code, r.text)


# =========================================================================== E-1 / E-2 free text and withdrawn reports


async def test_the_patient_never_sees_lab_free_text(client, make_member_key, owner_conn):
    phone = "+919812304101"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    first = await add_report(client, H(w.near), order_id, ["CBC"], comment="Sample label read Sunita Devi",
                             values=values_for("CBC", HB={"comment": "Ramesh Kumar's value"}))
    await correct(client, H(w.near), order_id, first["id"], tests=["CBC"], reason="VALUE_ERROR",
                  note="Wrong patient - this report was Ramesh Kumar's",
                  values=values_for("CBC", HB={"comment": "Seen by Ramesh Kumar"}))   # the CURRENT report's comment
    patient = await open_order(client, phone)
    out = (await client.get("/api/v1/patient/order/results", headers=patient)).json()
    assert "Ramesh" not in str(out) and "Sunita" not in str(out)
    report = out["reports"][0]
    assert report["correction"]["text"] == "A value was corrected." and "note" not in report["correction"]
    assert report.get("comment") is None
    # The clinic and the lab keep the lab's words.
    clinic = (await client.get(f"/api/v1/orders/{order_id}/results", headers=key_headers(w.clinic))).json()
    assert clinic["reports"][1]["correction_note"].startswith("Wrong patient")
    assert "Seen by Ramesh Kumar" in str(clinic["reports"][1]["values"])


async def test_a_withdrawn_report_is_a_marker_for_the_clinic_and_whole_for_the_lab(client, make_member_key,
                                                                                    owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    keep = await add_report(client, H(w.near), order_id, ["HBA1C"])
    wrong = await add_report(client, H(w.near), order_id, ["CBC"], comment="Belonged to someone")
    clinic_link = (await client.post(f"/api/v1/orders/{order_id}/results/{wrong['id']}/download-link",
                                     headers=key_headers(w.clinic))).json()["url"]
    assert (await _withdraw(client, H(w.near), order_id, wrong["id"], note="Report belonged to Ramesh Kumar")
            ).status_code == 200
    clinic = (await client.get(f"/api/v1/orders/{order_id}/results", headers=key_headers(w.clinic))).json()
    marker = next(r for r in clinic["reports"] if r["id"] == wrong["id"])
    assert (marker["status"], marker["tests"], marker["withdrawal_reason"], marker["version"]) == (
        "WITHDRAWN", ["CBC"], "WRONG_PATIENT", 2)
    assert marker["values"] == [] and marker["withdrawal_note"] is None and marker["comment"] is None
    assert marker["file_id"] is None and marker["withdrawn_at"]
    assert "Ramesh" not in str(clinic)
    r = await client.post(f"/api/v1/orders/{order_id}/results/{wrong['id']}/download-link",
                          headers=key_headers(w.clinic))
    assert r.status_code == 404
    assert (await client.get(clinic_link)).status_code == 404               # a link issued before stops too
    lab = (await client.get(f"/api/v1/lab/orders/{order_id}/results", headers=H(w.near))).json()
    full = next(r for r in lab["reports"] if r["id"] == wrong["id"])
    assert full["withdrawal_note"] == "Report belonged to Ramesh Kumar" and full["values"]
    r = await client.post(f"/api/v1/lab/orders/{order_id}/results/{wrong['id']}/download-link", headers=H(w.near))
    assert r.status_code == 200 and (await client.get(r.json()["url"])).status_code == 200
    assert next(r for r in clinic["reports"] if r["id"] == keep["id"])["values"]


# =========================================================================== E-3 the correction chain


async def test_withdrawing_a_correction_as_wrong_patient_withdraws_the_chain_and_its_alerts(client, make_member_key,
                                                                                           owner_conn):
    phone = "+919812304201"
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn, phone=phone)
    await add_report(client, H(w.near), order_id, ["HBA1C"])
    v2 = await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    v3 = await correct(client, H(w.near), order_id, v2["id"], tests=["CBC"])
    assert (await _withdraw(client, H(w.near), order_id, v3["id"], reason="WRONG_PATIENT")).status_code == 200
    statuses = dict((await owner_conn.execute(text(
        "SELECT id::text, CASE WHEN withdrawn_at IS NOT NULL THEN 'W' ELSE 'C' END FROM order_reports "
        "WHERE order_id = :o"), {"o": order_id})).all())
    assert statuses[v2["id"]] == "W" and statuses[v3["id"]] == "W"
    assert await _attention(owner_conn, order_id) != "CRITICAL_RESULT"
    await _backdate_alert(owner_conn, order_id)
    assert (await _sweep())["escalated"] == 0
    assert await count(owner_conn, "SELECT count(*) FROM critical_alert_contacts c JOIN critical_alerts a ON "
                                   "a.id = c.alert_id WHERE a.order_id = :o AND c.kind <> 'DOCTOR'", o=order_id) == 0
    patient = await open_order(client, phone)
    assert (await client.get("/api/v1/patient/order/results", headers=patient)).json()["critical_notice"] is None


async def test_withdrawing_a_correction_as_wrong_file_makes_the_previous_version_current(client, make_member_key,
                                                                                        owner_conn):
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn)
    v1 = await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    v2 = await correct(client, H(w.near), order_id, v1["id"], tests=["CBC"])
    r = await _withdraw(client, H(w.near), order_id, v2["id"], reason="WRONG_FILE")
    assert r.status_code == 200 and r.json()["tests_reported"] == ["CBC"], r.text
    lab = (await client.get(f"/api/v1/lab/orders/{order_id}/results", headers=H(w.near))).json()
    assert {x["id"]: x["status"] for x in lab["reports"]} == {v1["id"]: "CURRENT", v2["id"]: "WITHDRAWN"}
    assert await _attention(owner_conn, order_id) == "CRITICAL_RESULT"      # the original alert stays to acknowledge


# =========================================================================== E-4 repeats and the read-time mark


async def test_a_withdrawal_is_refused_while_a_cumulative_report_repeats_the_test(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    v1 = await add_report(client, H(w.near), order_id, ["CBC"])
    v2 = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C"])
    r = await _withdraw(client, H(w.near), order_id, v1["id"], reason="WRONG_PATIENT")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "REPEATED_BY_CURRENT_REPORT"
    assert "v2" in r.json()["detail"]["message"]
    assert (await _withdraw(client, H(w.near), order_id, v2["id"], reason="WRONG_FILE")).status_code == 200
    assert (await _withdraw(client, H(w.near), order_id, v1["id"], reason="WRONG_PATIENT")).status_code == 200


async def test_the_mark_follows_the_current_holder_of_a_repeated_test(client, make_member_key, owner_conn):
    """Data I-3 X6 and survivor F12 (both directions): a correction marks the cumulative report; withdrawing that
    correction as WRONG_FILE restores the original — whose value the cumulative report printed — so the mark goes."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    v1 = await add_report(client, H(w.near), order_id, ["CBC"])
    v2 = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C"])
    v3 = await correct(client, H(w.near), order_id, v1["id"], tests=["CBC"],
                       values=values_for("CBC", HB={"value_quantity": "7.0"}))

    async def marks():
        rows = (await client.get(f"/api/v1/lab/orders/{order_id}/results", headers=H(w.near))).json()["reports"]
        return next(r for r in rows if r["id"] == v2["id"])["corrected_later"]
    assert [m["test"] for m in await marks()] == ["CBC"]
    assert (await _withdraw(client, H(w.near), order_id, v3["id"], reason="WRONG_FILE")).status_code == 200
    assert await marks() == []


async def test_a_correction_of_a_cumulative_report_carries_its_repeats(client, make_member_key, owner_conn):
    """Data I-3 X12 and spec m-N7."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    v1 = await add_report(client, H(w.near), order_id, ["CBC"])
    v2 = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{v2['id']}/correction", headers=H(w.near),
                          json={"file_id": (await upload(client, H(w.near), order_id))["file_id"], "reason": "OTHER",
                                "tests": ["CBC", "HBA1C", "LIPID"],
                                "values": values_for("CBC", "HBA1C", "LIPID", HB={"value_quantity": "9.9"})})
    assert r.status_code == 409 and "v1" in r.json()["detail"]["message"]          # a repeat must match v1
    v3 = await correct(client, H(w.near), order_id, v2["id"], tests=["CBC", "HBA1C", "LIPID"])
    assert v3["repeated_tests"] == ["CBC"] and v3["tests"] == ["HBA1C", "LIPID"]
    await correct(client, H(w.near), order_id, v1["id"], tests=["CBC"],
                  values=values_for("CBC", HB={"value_quantity": "7.0"}))
    rows = (await client.get(f"/api/v1/lab/orders/{order_id}/results", headers=H(w.near))).json()["reports"]
    assert [m["test"] for m in next(x for x in rows if x["id"] == v3["id"])["corrected_later"]] == ["CBC"]
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{v3['id']}/correction", headers=H(w.near),
                          json={"file_id": (await upload(client, H(w.near), order_id))["file_id"], "reason": "OTHER",
                                "tests": ["HBA1C"], "values": values_for("HBA1C")})
    assert r.status_code == 422 and "LIPID" in r.json()["detail"]["message"]


# =========================================================================== E-5 caps and merged texts


async def test_a_sixth_correction_or_withdrawal_in_a_day_is_refused(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    for _ in range(5):
        rep = await correct(client, H(w.near), order_id, rep["id"], tests=["CBC"])
    r = await correct(client, H(w.near), order_id, rep["id"], tests=["CBC"], expect=429)
    assert r["detail"]["code"] == "TOO_MANY_CHANGES"
    assert (await _withdraw(client, H(w.near), order_id, rep["id"], reason="DUPLICATE")).status_code == 429
    # Ruling F-1 (verification): a wrong-patient withdrawal is never refused by the cap.


async def test_completion_correction_and_withdrawal_texts_within_ten_minutes_are_merged(client, make_member_key,
                                                                                       owner_conn):
    phone = "+919812304301"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])      # completion: texted
    await correct(client, H(w.near), order_id, rep["id"], tests=["CBC", "HBA1C", "LIPID"])   # merged
    rep2 = (await client.get(f"/api/v1/lab/orders/{order_id}/results", headers=H(w.near))).json()["reports"][-1]
    await correct(client, H(w.near), order_id, rep2["id"], tests=["CBC", "HBA1C", "LIPID"])  # merged
    assert [t for t in await _templates(phone) if t.startswith("RESULT")] == ["RESULT_READY"]
    links = await count(owner_conn, "SELECT count(*) FROM patient_links WHERE order_id = :o AND revoked_at IS NULL",
                        o=order_id)
    assert links == 1                                                     # the current link is kept
    await owner_conn.execute(text("UPDATE orders SET result_text_due_at = now() - interval '1 second' "
                                  "WHERE id = :o"), {"o": order_id})
    assert (await _sweep())["result_texts"] == 1
    template, sms = (await messages_to(phone))[-1]
    assert template == "RESULT_UPDATED" and "earlier message" in sms and "onp_" not in sms
    assert (await _sweep())["result_texts"] == 0


# =========================================================================== E-6 / E-7 flags


async def test_a_late_result_in_a_completed_order_is_flagged_until_a_person_reads_it(client, make_member_key,
                                                                                     owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC", "HBA1C"])
    await _np(client, H(w.near), order_id, "LIPID")
    await _review(client, w, order_id)
    await add_report(client, H(w.near), order_id, ["LIPID"])
    assert await _attention(owner_conn, order_id) == "LATE_RESULT"
    await _review(client, w, order_id)
    assert await _attention(owner_conn, order_id) is None


async def test_only_a_person_or_an_explicit_call_clears_flags(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    await correct(client, H(w.near), order_id, rep["id"], tests=["CBC"])
    await client.get(f"/api/v1/orders/{order_id}/results", headers=key_headers(w.clinic))   # an automatic fetch
    assert await _attention(owner_conn, order_id) == "REPORT_CORRECTED"
    r = await client.post(f"/api/v1/orders/{order_id}/results/mark-reviewed", headers=key_headers(w.clinic, actor=None))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ACTOR_REQUIRED"
    r = await client.post(f"/api/v1/orders/{order_id}/results/mark-reviewed",
                          headers=key_headers(w.clinic, actor="ehr:dr-mehta"))
    assert r.status_code == 200, r.text
    assert await _attention(owner_conn, order_id) is None
    await correct(client, H(w.near), order_id, (await client.get(f"/api/v1/lab/orders/{order_id}/results",
                                                                 headers=H(w.near))).json()["reports"][-1]["id"],
                  tests=["CBC"])
    await _review(client, w, order_id)                                      # a person on the dashboard
    assert await _attention(owner_conn, order_id) is None


async def test_recollection_flag_clears_on_completion(client, make_member_key, owner_conn):
    """Data I-4."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"])
    await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                      headers=H(w.near))
    await add_report(client, H(w.near), order_id, ["HBA1C", "LIPID"])
    assert await _status(owner_conn, order_id) == "COMPLETED"
    assert await _attention(owner_conn, order_id) is None


# =========================================================================== E-8 marks belong to the lab


async def test_not_performed_marks_and_flags_stay_with_the_lab_that_made_them(client, make_member_key, owner_conn):
    phone = "+919812304401"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    assert (await _np(client, H(w.near), order_id, "HBA1C")).status_code == 200
    assert (await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                              headers=H(w.near))).status_code == 200
    assert (await client.post(f"/api/v1/lab/orders/{order_id}/release", json={"reason": "TEST_NOT_AVAILABLE"},
                              headers=H(w.near))).status_code == 200
    assert await _attention(owner_conn, order_id) == "LAB_RELEASED"
    await _review(client, w, order_id)
    assert await _attention(owner_conn, order_id) == "LAB_RELEASED"         # data m-4
    patient = await open_order(client, phone)
    assert (await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.mid.member_id)},
                              headers=patient)).status_code == 200
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{order_id}/{step}", headers=H(w.mid))).status_code == 200
    view = (await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(w.mid))).json()
    assert view["tests_pending"] == ["CBC", "HBA1C", "LIPID"] and view["tests_not_performed"] == []
    await add_report(client, H(w.mid), order_id, ["CBC", "HBA1C", "LIPID"])
    assert await _status(owner_conn, order_id) == "COMPLETED"


# =========================================================================== E-9 what is billable


async def test_usage_bills_once_and_never_a_closed_order(client, make_member_key, owner_conn):
    from app.db import SessionLocal
    from app.results.service import completed_orders
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    for code in ("HBA1C", "LIPID"):
        await _np(client, H(w.near), order_id, code)
    assert await _status(owner_conn, order_id) == "COMPLETED"
    await _withdraw(client, H(w.near), order_id, rep["id"])
    assert (await _np(client, H(w.near), order_id, "CBC")).json()["status"] == "CLOSED_NOT_PERFORMED"
    async with SessionLocal() as s:
        assert await completed_orders(s, w.near.member_id) == []


async def test_usage_never_bills_the_second_lab_after_a_withdrawn_completion(client, make_member_key, owner_conn):
    from app.db import SessionLocal
    from app.results.service import completed_orders
    phone = "+919812304501"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    await _withdraw(client, H(w.near), order_id, rep["id"])
    await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                      headers=H(w.near))
    await client.post(f"/api/v1/lab/orders/{order_id}/release", json={"reason": "TEST_NOT_AVAILABLE"},
                      headers=H(w.near))
    patient = await open_order(client, phone)
    await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.mid.member_id)}, headers=patient)
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{order_id}/{step}", headers=H(w.mid))
    await add_report(client, H(w.mid), order_id, ["CBC", "HBA1C", "LIPID"])
    async with SessionLocal() as s:
        assert [str(u.order_id) for u in await completed_orders(s, w.near.member_id)] == [order_id]
        assert await completed_orders(s, w.mid.member_id) == []


# =========================================================================== minors


async def test_agreeing_to_abha_never_queues_a_withdrawn_report(client, make_member_key, owner_conn):
    """Security M-1."""
    from tests.test_patient_results import _abha_order
    phone = "+919812304601"
    w, order_id = await _abha_order(client, make_member_key, owner_conn, phone)
    await add_report(client, H(w.near), order_id, ["HBA1C"])
    wrong = await add_report(client, H(w.near), order_id, ["CBC"])
    await _withdraw(client, H(w.near), order_id, wrong["id"])
    patient = await open_order(client, phone)
    await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=patient)
    queued = (await owner_conn.execute(text("SELECT payload->>'report_id' FROM outbox_events WHERE event_type = "
                                            "'abha.publish_requested' AND payload->>'order_id' = :o"),
                                       {"o": order_id})).scalars().all()
    assert wrong["id"] not in queued and queued


async def test_the_database_refuses_the_remaining_rewrites(client, make_member_key, owner_conn, db_session):
    """Security M-2, as the service role."""
    from tests.test_plan04b_round2 import _as_app_refused
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn, doctor_login=False)
    rep = await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await _sweep()                                                          # unreached at once (no channel)
    a = {"o": order_id}
    await _as_app_refused(db_session, "UPDATE critical_alerts SET unreached_at = NULL WHERE order_id = :o", a,
                          "unreached")
    await owner_conn.execute(text("UPDATE critical_alerts SET escalation_failures = 2 WHERE order_id = :o"), a)
    await _as_app_refused(db_session, "UPDATE critical_alerts SET escalation_failures = 0, escalation_failed_at = NULL"
                          " WHERE order_id = :o", a, "failure")
    r = {"r": rep["id"]}
    await _as_app_refused(db_session, "UPDATE order_reports SET withdrawal_note = 'x' WHERE id = :r", r, "withdrawal")
    await _as_app_refused(db_session, "UPDATE order_reports SET withdrawn_at = now(), withdrawal_reason = 'OTHER', "
                          "withdrawn_by = 'x' WHERE id = :r", r, "ck_order_reports_withdrawal|withdrawal")
    w2, other = await at_sample(client, make_member_key, owner_conn, phone="+919812304602")
    other_rep = await add_report(client, H(w2.near), other, ["CBC"])
    await _np(client, H(w.near), order_id, "HBA1C")
    await _as_app_refused(db_session, "UPDATE order_tests_not_performed SET cleared_at = now(), cleared_by_report_id ="
                          " :x WHERE order_id = :o", {"x": other_rep["id"], "o": order_id}, "same order")


async def test_an_abha_answer_cannot_pin_itself_as_latest(client, make_member_key, owner_conn, db_session):
    """Security M-3: OVERRIDING SYSTEM VALUE is ignored; the patient's later answer still wins."""
    from app.db import SessionLocal
    from app.results import abha
    from tests.test_patient_results import _abha_order
    phone = "+919812304701"
    w, order_id = await _abha_order(client, make_member_key, owner_conn, phone)
    await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    # Plan 05: every row carries its channel's evidence (ck_abha_agreements_evidence) — a FAMILY_APP-shaped row here.
    await db_session.execute(text(
        "INSERT INTO abha_agreements (order_id, decision, channel, api_key_id, declared_actor, question_version, seq) "
        "OVERRIDING SYSTEM VALUE VALUES (:o, 'AGREED', 'FAMILY_APP', :k, 'x', 'FAMILY_APP_UNSPECIFIED', "
        "9000000000000000000)"),
        {"o": order_id, "k": w.near.id})
    await db_session.commit()
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)
    assert r.json()["decision"] == "DECLINED"
    async with SessionLocal() as s:
        assert await abha.publishable(s, uuid.UUID(order_id)) is False


async def test_a_second_alert_in_the_same_sweep_gets_its_own_reminder(client, make_member_key, owner_conn):
    """Data m-1: the bound is per alert."""
    from tests.test_plan04b_round2 import _solo_clinic_order
    w, order_id, _doctor, _s = await _solo_clinic_order(client, make_member_key, owner_conn, phone="+919812304801")
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await _backdate_alert(owner_conn, order_id)
    await _sweep()
    await move_alert_clock(owner_conn, "UPDATE critical_alerts SET unreached_at = now() - interval '61 minutes' "
                                  "WHERE order_id = :o", {"o": order_id})
    await add_report(client, H(w.near), order_id, ["HBA1C"], critical=True)
    await _backdate_alert(owner_conn, order_id)
    await _sweep()
    per_alert = (await owner_conn.execute(text(
        "SELECT a.report_id::text, string_agg(c.kind::text, ',' ORDER BY c.kind) FROM critical_alerts a "
        "JOIN critical_alert_contacts c ON c.alert_id = a.id WHERE a.order_id = :o GROUP BY a.report_id"),
        {"o": order_id})).all()
    assert all("DOCTOR_REMINDER" in kinds and "LAB" in kinds for _r, kinds in per_alert), per_alert
    assert len(per_alert) == 2


async def test_a_withdrawn_reports_alert_is_closed_and_never_escalates(client, make_member_key, owner_conn):
    """Data m-2, spec m-N3, survivor F4."""
    w, order_id, _doctor, session = await _critical_order(client, make_member_key, owner_conn)
    await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+919000087001", full_name="Clinic Admin Test")
    keep = await add_report(client, H(w.near), order_id, ["HBA1C"])
    wrong = await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await _withdraw(client, H(w.near), order_id, wrong["id"])
    lab = (await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(w.near))).json()
    assert lab["critical_alert"]["closed_reason"] == "WITHDRAWN"
    await _backdate_alert(owner_conn, order_id)
    assert (await _sweep())["escalated"] == 0
    assert "+919000087001" not in str(await messages_to("+919000087001"))
    r = await client.post(f"/api/v1/orders/{order_id}/critical-alerts/acknowledge", headers=B(session))
    assert r.json()["acknowledged"] == 0
    assert keep


async def test_closed_orders_keep_their_lab(owner_conn, client, make_member_key):
    """Data m-5."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    for code in ("CBC", "HBA1C", "LIPID"):
        await _np(client, H(w.near), order_id, code)
    with pytest.raises(Exception, match="ck_orders_sent_has_lab"):
        await owner_conn.execute(text("UPDATE orders SET lab_member_id = NULL WHERE id = :o"), {"o": order_id})


async def test_after_the_only_report_is_withdrawn_the_clinic_can_resend_the_link(client, make_member_key, owner_conn):
    """Spec m-N5."""
    phone = "+919812304901"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    await _withdraw(client, H(w.near), order_id, rep["id"])
    r = await client.post(f"/api/v1/orders/{order_id}/resend-link", headers=key_headers(w.clinic))
    assert r.status_code == 202, r.text
    patient = await open_order(client, phone)
    out = (await client.get("/api/v1/patient/order/results", headers=patient)).json()
    assert out["reports"] == [] and out["tests_pending"] == ["CBC", "HBA1C", "LIPID"]


async def test_the_recollection_limit_points_to_not_performed(client, make_member_key, owner_conn):
    """Spec m-N6."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    for _ in range(3):
        await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                          headers=H(w.near))
        await client.post(f"/api/v1/lab/orders/{order_id}/sample-collected", headers=H(w.near))
    r = await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                          headers=H(w.near))
    assert r.status_code == 409 and "not performed" in r.json()["detail"]["message"]


async def test_texts_for_orders_without_a_doctor_never_say_your_doctor(client, make_member_key, owner_conn,
                                                                      monkeypatch):
    """Spec m-N8 (R4B-15 wording): the withdrawal and not-performed texts choose their words by the order's doctor."""
    from app.db import SessionLocal
    from app.members.models import Member
    from app.messaging.models import MessageTemplate
    from app.orders import service as orders
    from app.orders.models import Order
    sent: list[str] = []

    async def capture(_db, **kw):
        sent.append(kw["body"])
    monkeypatch.setattr(orders, "queue_message", capture)
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "RESULT_TEXT_MERGE_MINUTES", 0)       # every text goes out (no merge)
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone="+919812305001")
    sent.clear()                                    # only the texts below
    async with SessionLocal() as s:
        order = await s.get(Order, uuid.UUID(order_id))
        lab = await s.get(Member, w.near.member_id)
        for template in (MessageTemplate.RESULT_WITHDRAWN, MessageTemplate.RESULT_NOT_PERFORMED):
            await orders.message_patient(s, order, template, lab=lab)
        assert len(sent) == 2 and all("Your doctor has been told" in b for b in sent), sent
        sent.clear()
        s.expunge(order)                                # never written: a clinic order must have a doctor
        order.doctor_id = None                          # a family order (plan 05): never "your doctor"
        for template in (MessageTemplate.RESULT_WITHDRAWN, MessageTemplate.RESULT_NOT_PERFORMED):
            await orders.message_patient(s, order, template, lab=lab)
        await s.rollback()
    assert len(sent) == 2 and not any("doctor has been told" in b.lower() or "your doctor" in b.lower() for b in sent)


async def test_the_abha_question_covers_the_orders_reports(client, make_member_key, owner_conn):
    """Spec m-N11."""
    from app.results import abha
    assert abha.QUESTION == "Add the results of this order to your ABHA record?"


async def test_escalation_failures_are_counted_only_on_due_alerts(client, make_member_key, owner_conn, monkeypatch):
    """Data N-12, survivor F17."""
    from app.results import critical
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn)
    await make_user(w.clinic.member_id, role="CLINIC_ADMIN", phone="+919000087101", full_name="Clinic Admin Test")
    first = await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    await add_report(client, H(w.near), order_id, ["HBA1C"], critical=True)
    await owner_conn.execute(text("UPDATE critical_alerts SET escalate_due_at = now() - interval '31 minutes' "
                                  "WHERE report_id = :r"), {"r": first["id"]})

    async def broken(*_a, **_k):
        raise RuntimeError("boom")
    monkeypatch.setattr(critical, "escalate", broken)
    await _sweep()
    rows = dict((await owner_conn.execute(text("SELECT report_id::text, escalation_failures FROM critical_alerts "
                                               "WHERE order_id = :o"), {"o": order_id})).all())
    assert rows[first["id"]] == 1 and sorted(rows.values()) == [0, 1]


async def test_sample_collected_after_a_recollection_is_recorded_once(client, make_member_key, owner_conn):
    """Survivor F1, and F15: the new sample restarts the stall wait."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"])
    await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                      headers=H(w.near))
    await owner_conn.execute(text("UPDATE orders SET result_progress_at = now() - interval '200 hours', "
                                  "status_changed_at = now() - interval '200 hours' WHERE id = :o"), {"o": order_id})
    assert (await client.post(f"/api/v1/lab/orders/{order_id}/sample-collected", headers=H(w.near))).status_code == 200
    assert (await _sweep())["report_overdue"] == 0                           # F15: the wait restarted
    assert (await client.post(f"/api/v1/lab/orders/{order_id}/sample-collected", headers=H(w.near))).status_code == 409


async def test_the_notice_counts_the_clinics_software_as_a_doctor_channel(client, make_member_key, owner_conn):
    """Survivor F20: an EHR-only clinic (no doctor login) was told by webhook — 'alerted' is true."""
    phone = "+919812305101"
    w, order_id, _doctor, _s = await _critical_order(client, make_member_key, owner_conn, doctor_login=False,
                                                     phone=phone)
    await _hooked(client, owner_conn, w)
    await add_report(client, H(w.near), order_id, ["CBC"], critical=True)
    patient = await open_order(client, phone)
    notice = (await client.get("/api/v1/patient/order/results", headers=patient)).json()["critical_notice"]
    assert notice.startswith("Your doctor has been alerted")


async def test_an_in_place_withdrawal_restarts_the_stall_clock(client, make_member_key, owner_conn):
    """Survivor F22."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await add_report(client, H(w.near), order_id, ["CBC"])
    wrong = await add_report(client, H(w.near), order_id, ["HBA1C"])
    await owner_conn.execute(text("UPDATE orders SET status_changed_at = now() - interval '169 hours', "
                                  "result_progress_at = now() - interval '169 hours' WHERE id = :o"), {"o": order_id})
    assert (await _sweep())["report_overdue"] == 1
    assert (await _withdraw(client, H(w.near), order_id, wrong["id"], reason="DUPLICATE")).json()["status"] == \
        "REPORT_READY"
    assert (await _q(owner_conn, "SELECT stall_alerted_at IS NULL AS fresh FROM orders WHERE id = :o",
                     o=order_id)).fresh is True


async def test_a_doctor_session_opening_the_results_clears_but_a_lab_session_never(client, make_member_key,
                                                                                   owner_conn):
    """E-7 with a real doctor session (the dashboard)."""
    w, order_id, _doctor, session = await _critical_order(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    await correct(client, H(w.near), order_id, rep["id"], tests=["CBC"])
    await client.get(f"/api/v1/lab/orders/{order_id}/results", headers=H(w.near))
    assert await _attention(owner_conn, order_id) == "REPORT_CORRECTED"
    await client.get(f"/api/v1/orders/{order_id}/results", headers=B(session))
    assert await _attention(owner_conn, order_id) is None
    assert doctor_session and _set_contact_phone


async def test_the_mark_appears_when_a_restored_version_replaces_what_the_cumulative_report_printed(
        client, make_member_key, owner_conn):
    """F12, the other side: the cumulative report printed the CORRECTION's value (v2); withdrawing v2 as the wrong file
    restores v1 — a LOWER version than the cumulative report — and the cumulative report must now be marked."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    v1 = await add_report(client, H(w.near), order_id, ["CBC"])
    v2 = await correct(client, H(w.near), order_id, v1["id"], tests=["CBC"],
                       values=values_for("CBC", HB={"value_quantity": "7.0"}))
    v3 = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C"],
                          values=values_for("CBC", "HBA1C", HB={"value_quantity": "7.0"}))
    assert v3["repeated_tests"] == ["CBC"]

    async def marks():
        rows = (await client.get(f"/api/v1/lab/orders/{order_id}/results", headers=H(w.near))).json()["reports"]
        return next(r for r in rows if r["id"] == v3["id"])["corrected_later"]
    assert await marks() == []
    assert (await _withdraw(client, H(w.near), order_id, v2["id"], reason="WRONG_FILE")).status_code == 200
    assert [(m["test"], m["correction_report_id"]) for m in await marks()] == [("CBC", v1["id"])]


def test_a_backward_move_needs_the_withdrawal_path():
    """C-2 in the application: the table alone allows REPORT_READY → IN_TESTING; only ``via=WITHDRAWAL`` may use it."""
    from app.errors import ApiError
    from app.orders.states import WITHDRAWAL, OrderStatus, check_transition
    S = OrderStatus
    for current, target in ((S.REPORT_READY, S.IN_TESTING), (S.COMPLETED, S.IN_TESTING), (S.COMPLETED, S.REPORT_READY)):
        with pytest.raises(ApiError):
            check_transition(current, target)
        with pytest.raises(ApiError):
            check_transition(current, target, via="OTHER")
        check_transition(current, target, via=WITHDRAWAL)
    check_transition(S.SAMPLE_COLLECTED, S.IN_TESTING)                     # forward moves need nothing


async def test_an_unreviewed_withdrawal_by_the_first_lab_stays_flagged_at_the_next_lab(client, make_member_key,
                                                                                     owner_conn):
    """E-8 resets the LAB's facts (marks, new samples) — never the clinic's unreviewed "report withdrawn"."""
    phone = "+919812305201"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    await _withdraw(client, H(w.near), order_id, rep["id"])
    await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                      headers=H(w.near))
    await client.post(f"/api/v1/lab/orders/{order_id}/release", json={"reason": "TEST_NOT_AVAILABLE"},
                      headers=H(w.near))
    patient = await open_order(client, phone)
    await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.mid.member_id)}, headers=patient)
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{order_id}/{step}", headers=H(w.mid))).status_code == 200
    assert await _attention(owner_conn, order_id) == "REPORT_WITHDRAWN"
    await _review(client, w, order_id)
    assert await _attention(owner_conn, order_id) is None
