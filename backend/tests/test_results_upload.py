"""Plan 04B task 3: the lab uploads results — PDF (validated, encrypted, size-capped), structured values (FHIR-shaped),
partial → REPORT_READY, all tests → COMPLETED, corrections that supersede with a reason (design §4.1 step 4, §4.2b,
§4.3; rulings R4B-4..R4B-7, R4B-14)."""

from __future__ import annotations

from sqlalchemy import text

from tests.orders_helpers import approved_app, authorise, body, count, key_headers, messages_to, place, world
from tests.results_helpers import PDF, H, add_report, at_sample, correct, lab_staff, upload, values_for


async def _events(owner_conn, order_id):
    return [tuple(r) for r in (await owner_conn.execute(text(
        "SELECT seq, kind, from_status, to_status, report_id IS NOT NULL FROM order_events WHERE order_id = :o "
        "ORDER BY seq"), {"o": order_id})).all()]


async def test_upload_validates_pdf_type_and_size(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    lab = H(w.near)
    r = await client.post(f"/api/v1/lab/orders/{order_id}/report-files", content=PDF,
                          headers={**lab, "Content-Type": "application/octet-stream"})
    assert r.status_code == 415 and r.json()["detail"]["code"] == "REPORT_NOT_PDF"
    for bad in (b"", b"GIF89a....", b"%PDF-1.7 but never ends", b"  %PDF-1.4\n%%EOF"):
        r = await client.post(f"/api/v1/lab/orders/{order_id}/report-files", content=bad,
                              headers={**lab, "Content-Type": "application/pdf"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "REPORT_NOT_PDF", bad[:10]
    monkeypatch.setattr(get_settings(), "REPORT_MAX_BYTES", 4096)
    big = b"%PDF-1.7\n" + b"x" * 5000 + b"\n%%EOF\n"
    r = await client.post(f"/api/v1/lab/orders/{order_id}/report-files", content=big,
                          headers={**lab, "Content-Type": "application/pdf"})
    assert r.status_code == 413 and r.json()["detail"]["code"] == "REPORT_TOO_LARGE"
    monkeypatch.setattr(get_settings(), "REPORT_MAX_BYTES", 20 * 1024 * 1024)
    # A real PDF holds NUL and high bytes: the app-wide NUL check never inspects a binary body.
    assert b"\x00" in PDF
    stored = await upload(client, lab, order_id)
    assert set(stored) == {"file_id", "size_bytes", "sha256"} and stored["size_bytes"] == len(PDF)
    row = (await owner_conn.execute(text("SELECT order_id, lab_member_id, object_key, size_bytes, "
                                         "data_key_encrypted LIKE 'gAAAA%' AS wrapped FROM report_files"))).one()
    assert (row.order_id, row.lab_member_id, row.size_bytes, row.wrapped) == (
        __import__("uuid").UUID(order_id), w.near.member_id, len(PDF), True)
    assert row.object_key == f"report-files/{stored['file_id']}"   # no client filename anywhere
    columns = set((await owner_conn.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'report_files'"))).scalars())
    assert not {c for c in columns if "name" in c}


async def test_upload_needs_the_order_at_this_lab_with_a_sample(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await upload(client, H(w.mid), order_id, expect=404)                     # not this lab's order
    await upload(client, key_headers(w.clinic), order_id, expect=403)        # not a lab
    accepted = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                               phone="+919812300402"))
    await client.post(f"/api/v1/lab/orders/{accepted['id']}/accept", headers=H(w.near))
    r = await upload(client, H(w.near), accepted["id"], expect=409)          # no sample yet
    assert r["detail"]["code"] == "ORDER_STATE_CONFLICT"


async def test_upload_route_alone_raises_the_body_limit(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    two_mb = b"%PDF-1.7\n" + b"\x00stream data\xff" * 160_000 + b"\n%%EOF\n"
    assert len(two_mb) > 2_000_000
    assert (await upload(client, H(w.near), order_id, two_mb))["size_bytes"] == len(two_mb)
    # Everywhere else the app-wide 1 MB limit still holds.
    r = await client.post("/api/v1/orders", content=b"{" + b" " * 1_100_000 + b"}",
                          headers={**key_headers(w.clinic), "Content-Type": "application/json",
                                   "Idempotency-Key": "big-1"})
    assert r.status_code == 413
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports", content=b"{" + b" " * 1_100_000 + b"}",
                          headers={**H(w.near), "Content-Type": "application/json"})
    assert r.status_code == 413


async def test_partial_report_then_the_rest_completes_the_order(client, make_member_key, owner_conn):
    phone = "+919812300411"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone, status="IN_TESTING")
    first = await add_report(client, H(w.near), order_id, ["CBC"])
    assert (first["version"], first["kind"], first["status"], first["tests"], first["completes_order"]) == (
        1, "ORIGINAL", "CURRENT", ["CBC"], False)
    order = (await owner_conn.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": order_id})).scalar_one()
    assert order == "REPORT_READY"
    view = (await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(w.near))).json()
    assert view["tests_reported"] == ["CBC"] and view["tests_pending"] == ["HBA1C", "LIPID"]
    # The patient gets a RESULT link (a new one; no test names, no values).
    template, text_ = (await messages_to(phone))[-1]
    assert template == "RESULT_READY" and "/o#onp_" in text_ and "CBC" not in text_ and "13.5" not in text_
    second = await add_report(client, H(w.near), order_id, ["HBA1C", "LIPID"])
    assert (second["version"], second["completes_order"]) == (2, True)
    assert (await owner_conn.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": order_id})).scalar_one() \
        == "COMPLETED"
    events = await _events(owner_conn, order_id)
    assert events[-4:] == [
        (5, "STATUS_CHANGED", "IN_TESTING", "REPORT_READY", True), (6, "REPORT_ADDED", "REPORT_READY", "REPORT_READY", True),
        (7, "STATUS_CHANGED", "REPORT_READY", "COMPLETED", True), (8, "REPORT_ADDED", "COMPLETED", "COMPLETED", True)]
    stored = (await owner_conn.execute(text(
        "SELECT r.version, r.critical, r.completes_order, string_agg(t.code, ',' ORDER BY t.code) FROM order_reports r "
        "JOIN order_report_tests rt ON rt.report_id = r.id JOIN catalogue_tests t ON t.id = rt.test_id "
        "WHERE r.order_id = :o GROUP BY r.id ORDER BY r.version"), {"o": order_id})).all()
    assert [tuple(s) for s in stored] == [(1, False, False, "CBC"), (2, False, True, "HBA1C,LIPID")]
    assert len([t for t, _b in await messages_to(phone) if t == "RESULT_READY"]) == 2


async def test_one_report_covering_every_test_completes_at_once(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    out = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    assert out["completes_order"] is True
    events = await _events(owner_conn, order_id)
    assert [(e[1], e[3]) for e in events[-3:]] == [("STATUS_CHANGED", "REPORT_READY"),
                                                    ("STATUS_CHANGED", "COMPLETED"), ("REPORT_ADDED", "COMPLETED")]


async def test_a_reported_test_changes_only_by_a_correction(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    first = await add_report(client, H(w.near), order_id, ["CBC"])
    # Ruling O-3 (round 1): a repeated test is accepted only with identical values; a difference needs a correction.
    r = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C"],
                         values=values_for("CBC", "HBA1C", HB={"value_quantity": "9.9"}), expect=409)
    assert r["detail"]["code"] == "VALUE_DIFFERS"
    r = await add_report(client, H(w.near), order_id, ["CBC"], expect=409)
    assert r["detail"]["code"] == "NOTHING_NEW"
    r = await add_report(client, H(w.near), order_id, ["TSH"], values=[], expect=422)
    assert r["detail"]["code"] == "TEST_NOT_ON_ORDER"
    # A file is used once, by the lab that uploaded it, for the order it was uploaded for.
    r = await add_report(client, H(w.near), order_id, ["HBA1C"], file_id=first["file_id"], expect=409)
    assert r["detail"]["code"] == "FILE_ALREADY_USED"
    other_w, other_order = await at_sample(client, make_member_key, owner_conn, phone="+919812300421")
    foreign = await upload(client, H(other_w.near), other_order)
    r = await add_report(client, H(w.near), order_id, ["HBA1C"], file_id=foreign["file_id"], expect=404)
    assert r["detail"]["code"] == "FILE_NOT_FOUND"
    await add_report(client, H(w.near), order_id, ["HBA1C", "LIPID"])
    r = await add_report(client, H(w.near), order_id, ["CBC"], expect=409)        # COMPLETED: only a correction
    assert r["detail"]["code"] == "CORRECTION_REQUIRED"


async def test_correction_supersedes_with_reason_and_tells_everyone(client, make_member_key, owner_conn,
                                                                  monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "RESULT_TEXT_MERGE_MINUTES", 0)   # round 3: merging is tested elsewhere
    phone = "+919812300431"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    first = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{first['id']}/correction",
                          json={"file_id": (await upload(client, H(w.near), order_id))["file_id"],
                                "values": values_for("CBC", "HBA1C", "LIPID")}, headers=H(w.near))
    assert r.status_code == 422                                                       # a reason is required
    fixed = await correct(client, H(w.near), order_id, first["id"], reason="VALUE_ERROR", note="HbA1c re-run",
                          tests=["CBC", "HBA1C", "LIPID"],
                          values=values_for("CBC", "HBA1C", "LIPID", HBA1C={"value_quantity": "5.9"}))
    assert (fixed["version"], fixed["kind"], fixed["corrects_report_id"], fixed["correction_reason"],
            fixed["correction_note"], fixed["tests"]) == (2, "CORRECTION", first["id"], "VALUE_ERROR", "HbA1c re-run",
                                                          ["CBC", "HBA1C", "LIPID"])
    old = (await owner_conn.execute(text("SELECT superseded_at IS NOT NULL, superseded_by_report_id::text FROM "
                                         "order_reports WHERE id = :r"), {"r": first["id"]})).one()
    assert tuple(old) == (True, fixed["id"])
    # The status stays COMPLETED; the history says what happened; the clinic is flagged; the patient gets a new link.
    assert (await owner_conn.execute(text("SELECT status, attention FROM orders WHERE id = :o"),
                                     {"o": order_id})).one() == ("COMPLETED", "REPORT_CORRECTED")
    assert (await _events(owner_conn, order_id))[-1][1:4] == ("REPORT_CORRECTED", "COMPLETED", "COMPLETED")
    template, text_ = (await messages_to(phone))[-1]
    assert template == "RESULT_CORRECTED" and "/o#onp_" in text_
    # Only the CURRENT report can be corrected (the newer one), once.
    r = await correct(client, H(w.near), order_id, first["id"], tests=["CBC", "HBA1C", "LIPID"], expect=409)
    assert r["detail"]["code"] == "REPORT_NOT_CURRENT"
    # The correction covers the same tests as the report it replaces.
    r = await correct(client, H(w.near), order_id, fixed["id"], tests=["CBC"], expect=422)
    assert r["detail"]["code"] == "CORRECTION_MUST_COVER_SAME_TESTS"
    # A correction is not a new billable event: COMPLETED happened once.
    assert await count(owner_conn, "SELECT count(*) FROM order_events WHERE order_id = :o AND to_status = 'COMPLETED' "
                                   "AND kind = 'STATUS_CHANGED'", o=order_id) == 1


async def test_values_are_validated_and_stored_fhir_shaped(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    lab = H(w.near)
    for bad, code in (
            ([{"test_code": "TSH", "value_quantity": 2}], "VALUE_NOT_FOR_REPORTED_TEST"),
            ([{"test_code": "HB", "value_quantity": 2, "value_text": "2"}], "VALIDATION_ERROR"),
            ([{"test_code": "HB", "value_text": "low", "comparator": "<"}], "VALIDATION_ERROR"),
            ([{"test_code": "HB", "value_quantity": 2, "reference_low": 5, "reference_high": 1}], "VALIDATION_ERROR"),
            ([{"test_code": "HB", "value_quantity": 2, "comment": "call 98765 43210"}], "IDENTIFIER_IN_TEXT"),
            ([{"test_code": "HB", "value_quantity": 2}, {"test_code": "HB", "value_quantity": 3}], "DUPLICATE_VALUE")):
        r = await add_report(client, lab, order_id, ["CBC"], values=bad, expect=422)
        assert r["detail"]["code"] == code, (bad, r)
    out = await add_report(client, lab, order_id, ["CBC"], values=[
        {"test_code": "HB", "value_quantity": "13.50", "unit": "g/dL", "reference_low": "12.0",
         "reference_high": "15.5", "flag": "NORMAL", "comment": "Plt 85000 90000 on smear"},
        {"test_code": "CBC", "analyte": "Neutrophils", "loinc_code": "770-8", "value_quantity": "62", "unit": "%",
         "flag": "NORMAL"},
        {"test_code": "PLT", "comparator": "<", "value_quantity": "20000", "unit": "/uL", "flag": "CRITICAL_LOW"}])
    hb, neut, plt = out["values"]
    assert (hb["value_quantity"], hb["loinc_code"], hb["interpretation"], hb["reference_low"]) == (
        "13.50", "718-7", "N", "12.0")                    # LOINC from the catalogue; decimals kept as sent
    assert (neut["analyte"], neut["loinc_code"]) == ("Neutrophils", "770-8")
    assert (plt["comparator"], plt["interpretation"]) == ("<", "LL")
    # A value flagged critical by the lab makes the report critical (the network keeps no thresholds).
    assert out["critical"] is True and out["critical_ticked"] is False
    rows = (await owner_conn.execute(text(
        "SELECT t.code, v.value_quantity::text, v.unit, v.flag, c.code AS covered FROM result_values v "
        "JOIN catalogue_tests t ON t.id = v.test_id JOIN catalogue_tests c ON c.id = v.covered_test_id "
        "ORDER BY v.position"))).all()
    assert [tuple(r) for r in rows] == [("HB", "13.50", "g/dL", "NORMAL", "CBC"), ("CBC", "62", "%", "NORMAL", "CBC"),
                                        ("PLT", "20000", "/uL", "CRITICAL_LOW", "CBC")]


async def test_lab_software_must_send_values_the_web_page_may_not(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    r = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C"], values=[], expect=422)
    assert r["detail"]["code"] == "VALUES_EXPECTED"
    r = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C"], values=values_for("CBC"), expect=422)
    assert r["detail"]["code"] == "VALUES_EXPECTED" and r["detail"]["field"] == "values"
    staff = await lab_staff(client, w.near.member_id)
    out = await add_report(client, staff, order_id, ["CBC", "HBA1C"], values=[], critical=True,
                           comment="See PDF")
    assert (out["values"], out["critical"], out["critical_ticked"], out["comment"]) == ([], True, True, "See PDF")


async def test_a_suspended_lab_still_reports_orders_it_holds(client, make_member_key, owner_conn):
    """R-01: suspension stops NEW business only; a stranded result is a patient-safety failure."""
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'OPERATOR_REVIEW' "
                                  "WHERE id = :m"), {"m": w.near.member_id})
    out = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"], critical=True)
    assert out["critical"] is True


async def test_result_webhooks_carry_ids_only_and_never_reach_a_deauthorised_app(client, make_member_key, owner_conn):
    from tests.test_webhooks import new_secret, set_webhook
    ehr = None

    def as_ehr(w):
        return key_headers(ehr)

    w0 = await world(client, make_member_key, owner_conn)
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    await authorise(owner_conn, w0.clinic.member_id, ehr.member_id)
    await set_webhook(owner_conn, ehr.member_id, "http://127.0.0.1:9/ehr")
    await new_secret(client, ehr)
    o = await place(client, key_headers(ehr), {**body(w0.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w0.near,
                                                      phone="+919812300441"), "clinic_id": str(w0.clinic.member_id)})
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w0.near))
    rep = await add_report(client, H(w0.near), o["id"], ["CBC"], values=values_for("CBC", HB={"flag": "CRITICAL_LOW"}))
    rows = (await owner_conn.execute(text("SELECT event_type, payload FROM webhook_deliveries WHERE member_id = :m "
                                          "ORDER BY seq"), {"m": ehr.member_id})).all()
    types = [r.event_type for r in rows]
    assert types[-3:] == ["order.status_changed", "order.report_added", "order.critical_result"], types
    added = rows[-2].payload
    assert (added["report_id"], added["report_version"], added["report_final"], added["report_critical"],
            added["tests_reported"], added["tests_total"]) == (rep["id"], 1, False, True, 1, 3)
    # Plan 06 review round 1 (data M-12): values only — never inside a timestamp, an id or a longer number.
    from tests.leak_scan import leaked
    for secret in ("13.5", "g/dL", "Meena", "9812300441", "CBC", "HB", "CRITICAL_LOW", "NORMAL"):
        assert not leaked([r.payload for r in rows], secret), secret
    # The clinic revokes the app: the next result is not queued to it at all.
    await owner_conn.execute(text("UPDATE app_authorisations SET revoked_at = now() WHERE app_member_id = :a"),
                             {"a": ehr.member_id})
    before = await count(owner_conn, "SELECT count(*) FROM webhook_deliveries WHERE member_id = :m", m=ehr.member_id)
    await add_report(client, H(w0.near), o["id"], ["HBA1C", "LIPID"])
    assert await count(owner_conn, "SELECT count(*) FROM webhook_deliveries WHERE member_id = :m",
                       m=ehr.member_id) == before


async def test_recollection_after_a_partial_report_keeps_the_results(client, make_member_key, owner_conn,
                                                                     monkeypatch):
    from app.config import get_settings
    phone = "+919812300451"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    await add_report(client, H(w.near), order_id, ["CBC"])
    r = await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed",
                          json={"reason": "SAMPLE_INSUFFICIENT", "note": "Not enough for HbA1c"}, headers=H(w.near))
    assert r.status_code == 200 and r.json()["status"] == "REPORT_READY", r.text
    assert r.json()["tests_reported"] == ["CBC"] and r.json()["recollections"] == 1
    assert (await _events(owner_conn, order_id))[-1][1:4] == ("RECOLLECTION_REQUESTED", "REPORT_READY", "REPORT_READY")
    assert (await owner_conn.execute(text("SELECT attention FROM orders WHERE id = :o"),
                                     {"o": order_id})).scalar_one() == "RECOLLECTION_NEEDED"
    assert (await messages_to(phone))[-1][0] == "ORDER_RECOLLECTION"
    # The same per-send limit as before the report.
    monkeypatch.setattr(get_settings(), "ORDER_MAX_RECOLLECTIONS", 1)
    r = await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                          headers=H(w.near))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "RECOLLECTION_LIMIT_REACHED"
    monkeypatch.setattr(get_settings(), "ORDER_MAX_RECOLLECTIONS", 3)
    await add_report(client, H(w.near), order_id, ["HBA1C", "LIPID"])
    r = await client.post(f"/api/v1/lab/orders/{order_id}/recollection-needed", json={"reason": "OTHER"},
                          headers=H(w.near))
    assert r.status_code == 409                                                     # nothing pending once COMPLETED


async def test_rotation_rewraps_report_keys_and_files_still_open(client, make_member_key, owner_conn):
    from tests.test_rotation import _cli, _new_keys, _register
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    keys = _register(_new_keys())        # plan 05 review round 2 (security M-1): the owner registers the new keys
    result = _cli("rotate-pii-keys", **keys)
    assert result.returncode == 0, result.stderr
    assert "report_files" in result.stdout
    fp = (await owner_conn.execute(text("SELECT enc_key_fp FROM report_files WHERE id = :f"),
                                   {"f": rep["file_id"]})).scalar_one()
    from app.security.crypto import key_fingerprint
    assert fp == key_fingerprint(keys["PII_ENCRYPTION_KEY"])
    # With ONLY the new key, the object still opens (the object itself was never rewritten).
    probe = ("import asyncio,uuid,sys\nfrom app.storage import envelope\nfrom app.db import SessionLocal\n"
             "from sqlalchemy import text\n"
             "async def m():\n"
             "    async with SessionLocal() as s:\n"
             f"        k, w = (await s.execute(text(\"SELECT object_key, data_key_encrypted FROM report_files WHERE id = '{rep['file_id']}'\"))).one()\n"
             f"    data = b''.join([c async for c in envelope.open_stream(uuid.UUID('{rep['file_id']}'), k, w)])\n"
             "    sys.stdout.write(str(data.startswith(b'%PDF-')))\n"
             "asyncio.run(m())\n")
    import os
    import subprocess
    import sys
    env = {**os.environ, "PII_HMAC_KEY": keys["PII_HMAC_KEY"], "PII_ENCRYPTION_KEY": keys["PII_ENCRYPTION_KEY"]}
    env.pop("PII_HMAC_KEY_PREVIOUS", None)
    env.pop("PII_ENCRYPTION_KEY_PREVIOUS", None)
    out = subprocess.run([sys.executable, "-c", probe], cwd=str(__import__("pathlib").Path(__file__).parents[1]),
                         env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout == "True", out.stderr[-500:]


async def test_upload_holds_no_database_connection_while_the_file_travels(client, make_member_key, owner_conn,
                                                                        monkeypatch):
    """A 20 MB body from a slow connection (and the PUT to storage) must not sit inside an open transaction: the
    idle-in-transaction limit (60 s) would kill it, and a held connection starves the pool."""
    from app.db import get_engine
    from app.storage import envelope
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    seen: list[int] = []
    real = envelope.store

    async def watched(file_id, body):
        seen.append(get_engine().pool.checkedout())
        return await real(file_id, body)

    monkeypatch.setattr(envelope, "store", watched)
    await upload(client, H(w.near), order_id)
    assert seen == [0]
