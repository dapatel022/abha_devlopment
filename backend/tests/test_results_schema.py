"""Plan 04B task 2: the result tables — what the DATABASE itself guarantees (DONT-DO #28: invariants in the database)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from tests.test_order_states import _bare_order


async def _lab(owner_conn):
    return (await owner_conn.execute(text(
        "INSERT INTO members (kind, legal_name, verification_status) VALUES ('LAB', 'Lab – TEST ONLY', 'APPROVED') "
        "RETURNING id"))).scalar_one()


async def _order_at_lab(owner_conn, tests=("CBC", "HBA1C")):
    """An order with tests and one send at a lab, written directly (the API is tested elsewhere)."""
    from tests.catalogue_helpers import load_seed
    await load_seed()
    order, _clinic, _doctor = await _bare_order(owner_conn)
    lab = await _lab(owner_conn)
    ids = []
    for position, code in enumerate(tests):
        test_id = (await owner_conn.execute(text("SELECT id FROM catalogue_tests WHERE code = :c"), {"c": code})).scalar_one()
        await owner_conn.execute(text("INSERT INTO order_items (order_id, test_id, position) VALUES (:o, :t, :p)"),
                                 {"o": order, "t": test_id, "p": position})
        ids.append(test_id)
    send = (await owner_conn.execute(text(
        "INSERT INTO order_sends (order_id, seq_no, lab_member_id, choice_mode, chosen_by, evidence, "
        "evidence_actor_type, evidence_actor, total_price_paise) VALUES (:o, 1, :l, 'PATIENT_CHOSE_IN_CLINIC', "
        "'PATIENT', 'CLINIC_RECORDED_PATIENT_CHOICE', 'API_KEY', 'x', 100) RETURNING id"),
        {"o": order, "l": lab})).scalar_one()
    return order, lab, send, ids


async def _file(owner_conn, order, lab):
    return (await owner_conn.execute(text(
        "INSERT INTO report_files (order_id, lab_member_id, object_key, size_bytes, sha256, data_key_encrypted, "
        "hmac_key_fp, enc_key_fp, uploaded_by_actor_type, uploaded_by) VALUES (:o, :l, :k, 10, :h, 'gAAAA-x', "
        "'kf_a', 'kf_b', 'API_KEY', 'x') RETURNING id"),
        {"o": order, "l": lab, "k": f"report-files/{uuid.uuid4()}", "h": "0" * 64})).scalar_one()


async def _report(owner_conn, order, lab, send, version=1, **extra):
    file_id = await _file(owner_conn, order, lab)
    columns = {"order_id": order, "send_id": send, "lab_member_id": lab, "version": version, "file_id": file_id,
               "kind": "ORIGINAL", "created_by_actor_type": "API_KEY", "created_by": "x", "door": "API", **extra}
    names = ", ".join(columns)
    values = ", ".join(f":{k}" for k in columns)
    return (await owner_conn.execute(text(f"INSERT INTO order_reports ({names}) VALUES ({values}) RETURNING id"),
                                     columns)).scalar_one()


async def test_one_current_report_per_test_and_only_the_orders_tests(owner_conn):
    order, lab, send, (cbc, _hba1c) = await _order_at_lab(owner_conn)
    first = await _report(owner_conn, order, lab, send)
    await owner_conn.execute(text("INSERT INTO order_report_tests (report_id, order_id, test_id) VALUES (:r, :o, :t)"),
                             {"r": first, "o": order, "t": cbc})
    second = await _report(owner_conn, order, lab, send, version=2)
    # A test already reported by a CURRENT report cannot be reported again (only corrected).
    with pytest.raises(Exception, match="uq_order_report_tests_current"):
        await owner_conn.execute(text("INSERT INTO order_report_tests (report_id, order_id, test_id) "
                                      "VALUES (:r, :o, :t)"), {"r": second, "o": order, "t": cbc})
    # A test that is not on the order cannot be reported at all.
    tsh = (await owner_conn.execute(text("SELECT id FROM catalogue_tests WHERE code = 'TSH'"))).scalar_one()
    with pytest.raises(Exception, match="fk_order_report_tests_item"):
        await owner_conn.execute(text("INSERT INTO order_report_tests (report_id, order_id, test_id) "
                                      "VALUES (:r, :o, :t)"), {"r": second, "o": order, "t": tsh})
    # A test stops being current only when its report is superseded by its own correction or withdrawn (round 2).
    with pytest.raises(Exception, match="superseded or withdrawn"):
        await owner_conn.execute(text("UPDATE order_report_tests SET current = false WHERE report_id = :r"),
                                 {"r": first})
    await owner_conn.execute(text("UPDATE order_reports SET withdrawn_at = now(), withdrawal_reason = 'DUPLICATE', "
                                  "withdrawn_by = 'x', withdrawn_by_actor_type = 'API_KEY' WHERE id = :r"),
                             {"r": first})
    await owner_conn.execute(text("UPDATE order_report_tests SET current = false WHERE report_id = :r"), {"r": first})
    await owner_conn.execute(text("INSERT INTO order_report_tests (report_id, order_id, test_id) VALUES (:r, :o, :t)"),
                             {"r": second, "o": order, "t": cbc})
    # Versions are unique per order; a file belongs to one report.
    with pytest.raises(Exception, match="uq_order_reports_version"):
        await _report(owner_conn, order, lab, send, version=2)


async def test_a_correction_names_what_it_corrects_and_why(owner_conn):
    order, lab, send, _ids = await _order_at_lab(owner_conn)
    first = await _report(owner_conn, order, lab, send)
    with pytest.raises(Exception, match="ck_order_reports_correction"):
        await _report(owner_conn, order, lab, send, version=2, kind="CORRECTION", corrects_report_id=first)
    with pytest.raises(Exception, match="ck_order_reports_correction"):
        await _report(owner_conn, order, lab, send, version=2, corrects_report_id=first,
                      correction_reason="VALUE_ERROR")
    await _report(owner_conn, order, lab, send, version=2, kind="CORRECTION", corrects_report_id=first,
                  correction_reason="VALUE_ERROR")
    # A report is corrected at most once (a correction of a correction names the newer one).
    with pytest.raises(Exception, match="uq_order_reports_corrects"):
        await _report(owner_conn, order, lab, send, version=3, kind="CORRECTION", corrects_report_id=first,
                      correction_reason="OTHER")
    with pytest.raises(Exception, match="ck_order_reports_superseded"):
        await owner_conn.execute(text("UPDATE order_reports SET superseded_at = now() WHERE id = :r"), {"r": first})


async def test_result_values_hold_one_value_and_are_never_rewritten(owner_conn):
    order, lab, send, (cbc, _h) = await _order_at_lab(owner_conn)
    report = await _report(owner_conn, order, lab, send)
    await owner_conn.execute(text("INSERT INTO order_report_tests (report_id, order_id, test_id) VALUES (:r, :o, :t)"),
                             {"r": report, "o": order, "t": cbc})
    insert = ("INSERT INTO result_values (report_id, covered_test_id, test_id, position, value_quantity, value_text, "
              "unit, flag) VALUES (:r, :c, :c, :p, :q, :x, 'g/dL', 'NORMAL') RETURNING id")
    with pytest.raises(Exception, match="ck_result_values_one_value"):
        await owner_conn.execute(text(insert), {"r": report, "c": cbc, "p": 0, "q": 13.5, "x": "13.5"})
    with pytest.raises(Exception, match="ck_result_values_one_value"):
        await owner_conn.execute(text(insert), {"r": report, "c": cbc, "p": 0, "q": None, "x": None})
    value = (await owner_conn.execute(text(insert), {"r": report, "c": cbc, "p": 0, "q": "13.50", "x": None})).scalar_one()
    # NUMERIC keeps what the lab sent (FHIR valueQuantity.value is a decimal): "13.50" stays 13.50.
    assert str((await owner_conn.execute(text("SELECT value_quantity FROM result_values WHERE id = :v"),
                                         {"v": value})).scalar_one()) == "13.50"


async def test_abha_agreements_are_append_only(owner_conn):
    order, _clinic, _doctor = await _bare_order(owner_conn, status="AWAITING_PATIENT_CHOICE")
    # Plan 05: every row carries its channel's evidence (ck_abha_agreements_evidence) — an app's key + person here.
    from app.auth.models import generate_api_key
    _raw, prefix, digest = generate_api_key()
    key = (await owner_conn.execute(text("INSERT INTO api_keys (role, name, key_prefix, key_hash) VALUES "
                                         "('OPERATOR', 'k', :p, :h) RETURNING id"), {"p": prefix, "h": digest})
           ).scalar_one()
    row = (await owner_conn.execute(text(
        "INSERT INTO abha_agreements (order_id, decision, channel, api_key_id, declared_actor, question_version) "
        "VALUES (:o, 'AGREED', 'FAMILY_APP', :k, 'x', 'FAMILY_APP_UNSPECIFIED') RETURNING id, recorded_at"), {"o": order, "k": key})).one()
    assert row.recorded_at is not None
    for statement in ("UPDATE abha_agreements SET decision = 'DECLINED' WHERE id = :a",
                      "DELETE FROM abha_agreements WHERE id = :a"):
        with pytest.raises(Exception, match="append-only"):
            await owner_conn.execute(text(statement), {"a": row.id})


async def test_service_role_deletes_nothing_on_result_tables(owner_conn):
    # Round 1 (security M-4): UPDATE only on named columns (role_column_grants), never on a whole result table.
    expected = {"report_files": "INSERT,SELECT", "order_reports": "INSERT,SELECT",
                "order_report_tests": "INSERT,SELECT", "result_values": "INSERT,SELECT",
                "critical_alerts": "INSERT,SELECT", "abha_agreements": "INSERT,SELECT",
                "file_links": "INSERT,SELECT", "order_tests_not_performed": "INSERT,SELECT",
                "order_report_repeats": "INSERT,SELECT", "critical_alert_contacts": "INSERT,SELECT"}
    for table, privileges in expected.items():
        got = (await owner_conn.execute(text(
            "SELECT string_agg(privilege_type, ',' ORDER BY privilege_type) FROM information_schema.role_table_grants "
            "WHERE grantee = 'network_app' AND table_name = :t AND privilege_type IN "
            "('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE')"), {"t": table})).scalar_one()
        assert got == privileges, table


async def test_link_purpose_and_event_report_columns_exist(owner_conn):
    purpose = (await owner_conn.execute(text(
        "SELECT column_default FROM information_schema.columns WHERE table_name = 'patient_links' "
        "AND column_name = 'purpose'"))).scalar_one()
    assert "CHOICE" in purpose
    values = set((await owner_conn.execute(text(
        "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid WHERE t.typname = 'order_event_kind'"
    ))).scalars())
    assert {"REPORT_ADDED", "REPORT_CORRECTED", "CRITICAL_RESULT", "CRITICAL_ACKNOWLEDGED", "CRITICAL_ESCALATED",
            "RECOLLECTION_REQUESTED"} <= values


async def test_service_role_updates_only_the_columns_that_change(owner_conn):
    """Round 1 (security M-4 / data I-4): the exact UPDATE columns per result table — file ids, criticality, values and
    object keys are not among them."""
    rows = (await owner_conn.execute(text(
        "SELECT table_name, column_name FROM information_schema.column_privileges WHERE grantee = 'network_app' "
        "AND privilege_type = 'UPDATE' AND table_name IN ('report_files', 'order_reports', 'order_report_tests', "
        "'result_values', 'critical_alerts', 'abha_agreements', 'file_links', 'order_tests_not_performed', "
        "'order_report_repeats', 'critical_alert_contacts')"))).all()
    got: dict[str, set[str]] = {}
    for table, column in rows:
        got.setdefault(table, set()).add(column)
    assert got == {
        "order_reports": {"superseded_at", "superseded_by_report_id", "withdrawn_at", "withdrawal_reason",
                          "withdrawal_note", "withdrawn_by_actor_type", "withdrawn_by"},
        "order_tests_not_performed": {"cleared_at", "cleared_by_report_id"},
        "order_report_tests": {"current"},
        "report_files": {"data_key_encrypted", "hmac_key_fp", "enc_key_fp"},
        "critical_alerts": {"escalated_at", "admins_texted", "clinic_contact_texted", "escalated_to", "unreached_at",
                            "escalation_failures", "escalation_failed_at", "acknowledged_at",
                            "acknowledged_by_actor_type", "acknowledged_by", "acknowledged_role",
                            "seen_in_app_at", "seen_in_app_by"},     # plan 05 review round 1 (G-6), set-once trigger
        "file_links": {"uses", "last_used_at"},
    }
