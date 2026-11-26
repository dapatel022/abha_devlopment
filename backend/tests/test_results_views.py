"""Plan 04B task 4: reading results and downloading the PDF through a short-lived link issued after authorisation
(design §10, ruling R4B-3); visibility follows plan 04A; every read is audited."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import text

from tests.orders_helpers import B, approved_app, authorise, body, key_headers, place, staff_session, world
from tests.results_helpers import PDF, H, add_report, at_sample, correct, lab_staff
from tests.test_shortlist import doctor_session


async def _link(client, path, headers, expect=200):
    r = await client.post(path, headers=headers)
    assert r.status_code == expect, r.text
    return r.json()


async def test_sender_reads_every_version_with_values_and_superseded_reasons(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    first = await add_report(client, H(w.near), order_id, ["CBC"])
    fixed = await correct(client, H(w.near), order_id, first["id"], reason="TRANSCRIPTION_ERROR",
                          note="Wrong unit typed", tests=["CBC"])
    r = await client.get(f"/api/v1/orders/{order_id}/results", headers=H(w.clinic))
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["order_id"], out["status"], out["tests_reported"], out["tests_pending"], out["complete"]) == (
        order_id, "REPORT_READY", ["CBC"], ["HBA1C", "LIPID"], False)
    v1, v2 = out["reports"]
    assert (v1["version"], v1["status"], v1["superseded_by_report_id"]) == (1, "SUPERSEDED", fixed["id"])
    assert (v2["version"], v2["status"], v2["corrects_report_id"], v2["correction_reason"], v2["correction_note"]) == (
        2, "CURRENT", first["id"], "TRANSCRIPTION_ERROR", "Wrong unit typed")
    assert v2["values"][0]["test_code"] == "HB" and v2["lab"]["id"] == str(w.near.member_id)
    # The order itself says where the results stand.
    order = (await client.get(f"/api/v1/orders/{order_id}", headers=H(w.clinic))).json()
    assert order["results"] == {"tests_reported": ["CBC"], "tests_pending": ["HBA1C", "LIPID"], "report_count": 2,
                                "current_report_ids": [fixed["id"]]}
    # Every read of results is audited, ids only.
    detail = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'order.results_viewed' ORDER BY occurred_at DESC LIMIT 1"
    ))).scalar_one()
    assert detail == {"order_id": order_id, "access": "READ"}


async def test_who_sees_results(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    own_doctor, own_session = await doctor_session(client, owner_conn, w.clinic.member_id, "9000082001", "KA/RES/1")
    _other, other_session = await doctor_session(client, owner_conn, w.clinic.member_id, "9000082002", "KA/RES/2")
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    await authorise(owner_conn, w.clinic.member_id, ehr.member_id)
    o = await place(client, key_headers(ehr), {**body(own_doctor, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                      phone="+919812300501"), "clinic_id": str(w.clinic.member_id)})
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
    rep = await add_report(client, H(w.near), o["id"], ["CBC", "HBA1C", "LIPID"])
    path = f"/api/v1/orders/{o['id']}/results"
    link = f"{path}/{rep['id']}/download-link"
    staff = await staff_session(client, w.clinic.member_id)
    for headers in (B(own_session), B(staff), H(w.clinic), key_headers(ehr)):
        assert (await client.get(path, headers=headers)).status_code == 200
        assert (await client.post(link, headers=headers)).status_code == 200
    # Another doctor of the clinic: not by default; yes when the clinic lets doctors see all its orders.
    assert (await client.get(path, headers=B(other_session))).status_code == 404
    assert (await client.post(link, headers=B(other_session))).status_code == 404
    await owner_conn.execute(text("UPDATE members SET doctors_see_all_clinic_orders = true WHERE id = :c"),
                             {"c": w.clinic.member_id})
    assert (await client.get(path, headers=B(other_session))).status_code == 200
    # Another clinic, another lab, the operator: never. The lab that holds it: under /lab.
    stranger = await make_member_key("CLINIC", "Stranger Clinic – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED' WHERE id = :m"),
                             {"m": stranger.member_id})
    assert (await client.get(path, headers=H(stranger))).status_code == 404
    assert (await client.post(link, headers=H(stranger))).status_code == 404
    assert (await client.get(f"/api/v1/lab/orders/{o['id']}/results", headers=H(w.mid))).status_code == 404
    lab_view = await client.get(f"/api/v1/lab/orders/{o['id']}/results", headers=H(w.near))
    assert lab_view.status_code == 200 and lab_view.json()["reports"][0]["id"] == rep["id"]
    assert (await client.post(f"/api/v1/lab/orders/{o['id']}/results/{rep['id']}/download-link",
                              headers=await lab_staff(client, w.near.member_id))).status_code == 200
    from tests.conftest import _issue
    operator = await _issue("OPERATOR")
    assert (await client.get(path, headers={"X-API-Key": operator.raw, "X-Actor-Id": "ops:t"})).status_code == 403
    # The clinic revokes the EHR: its access to the results ends at once.
    await owner_conn.execute(text("UPDATE app_authorisations SET revoked_at = now() WHERE app_member_id = :a"),
                             {"a": ehr.member_id})
    assert (await client.get(path, headers=key_headers(ehr))).status_code == 404
    assert (await client.post(link, headers=key_headers(ehr))).status_code == 404


async def test_download_link_streams_the_pdf_and_expires(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    out = await _link(client, f"/api/v1/orders/{order_id}/results/{rep['id']}/download-link", H(w.clinic))
    assert out["url"].startswith("/api/v1/files/onf_") and set(out) == {"url", "expires_at"}, out
    expires = datetime.fromisoformat(out["expires_at"])
    # The expiry is stamped by the DATABASE clock: compare it with that clock, never the host's (NB-009 class).
    db_now = (await owner_conn.execute(text("SELECT now()"))).scalar_one()
    left = (expires - db_now).total_seconds()
    assert 200 < left <= 300, f"link lifetime {left:.1f}s against the database clock"
    r = await client.get(out["url"])                       # the link IS the credential: no key, no session
    assert r.status_code == 200, f"download answered {r.status_code}: {r.text[:200]}"
    assert r.content == PDF, "the downloaded bytes differ from the uploaded PDF"
    assert r.headers["content-type"] == "application/pdf", r.headers
    assert r.headers["cache-control"] == "no-store", r.headers
    assert r.headers["x-content-type-options"] == "nosniff", r.headers
    assert r.headers["content-disposition"] == 'attachment; filename="lab-report-v1.pdf"', r.headers
    # Stored: only the token's hash, bound to the file and to who asked.
    row = (await owner_conn.execute(text("SELECT token_hash, issued_to_actor_type, issued_member_id, uses FROM "
                                         "file_links"))).one()
    assert len(row.token_hash) == 64 and out["url"].split("/")[-1] not in row.token_hash, "the raw token is stored"
    assert (row.issued_to_actor_type, row.issued_member_id, row.uses) == ("API_KEY", w.clinic.member_id, 1), row
    # Expired, unknown or malformed: the same 404.
    await owner_conn.execute(text("UPDATE file_links SET expires_at = now() - interval '1 second'"))
    for url in (out["url"], "/api/v1/files/onf_" + "A" * 43, "/api/v1/files/nonsense"):
        r = await client.get(url)
        assert r.status_code == 404 and r.json()["detail"]["code"] == "LINK_NOT_FOUND", url
    # Audit: who asked for which report, and each download — ids only.
    rows = (await owner_conn.execute(text("SELECT action, detail FROM audit_events WHERE action LIKE 'report.%' "
                                          "ORDER BY occurred_at"))).all()
    assert [r.action for r in rows] == ["report.added", "report.download_link_issued", "report.downloaded"], rows
    assert set(rows[2].detail) == {"order_id", "report_id", "link_id", "access"}


async def test_a_superseded_report_stays_downloadable_for_the_doctor(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    first = await add_report(client, H(w.near), order_id, ["CBC"])
    await correct(client, H(w.near), order_id, first["id"], tests=["CBC"])
    out = await _link(client, f"/api/v1/orders/{order_id}/results/{first['id']}/download-link", H(w.clinic))
    assert (await client.get(out["url"])).content == PDF


async def test_the_stream_holds_no_request_session(client, make_member_key, owner_conn, monkeypatch):
    """Carry-forward: a streaming response runs after the request's session closed — it must not use it (nor any
    pooled connection) while the bytes flow."""
    from app.db import get_engine
    from app.storage import envelope
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    out = await _link(client, f"/api/v1/orders/{order_id}/results/{rep['id']}/download-link", H(w.clinic))
    seen: list[int] = []
    real = envelope.open_stream

    async def watched(*args):
        async for piece in real(*args):
            seen.append(get_engine().pool.checkedout())
            yield piece

    monkeypatch.setattr(envelope, "open_stream", watched)
    r = await client.get(out["url"])
    assert r.status_code == 200 and r.content == PDF
    assert seen and set(seen) == {0}, seen


async def test_a_storage_failure_is_a_clean_error(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    out = await _link(client, f"/api/v1/orders/{order_id}/results/{rep['id']}/download-link", H(w.clinic))
    await owner_conn.execute(text("UPDATE report_files SET object_key = 'report-files/missing'"))
    r = await client.get(out["url"])
    assert r.status_code == 503 and r.json()["detail"]["code"] == "FILE_UNAVAILABLE"
