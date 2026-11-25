"""Plan 03 review round 3 (final, 2026-11-25): one regression test per finding (probes p03r3data / p03r3sec)."""

import asyncio
import json

import pytest
from sqlalchemy import text

from app.catalogue import geo
from tests.catalogue_helpers import OP, H, load_seed
from tests.test_lab_list import approved_clinic
from tests.test_plan03_round2 import SEED_ROWS, _active, _load, _office
from tests.test_shortlist import add_doctor


# =========================================================================== R3-1 lock order
async def _approved_lab(owner_conn, name="DL – TEST ONLY"):
    return (await owner_conn.execute(text(
        "INSERT INTO members (kind, legal_name, verification_status) VALUES ('LAB', :n, 'APPROVED') RETURNING id"),
        {"n": name})).scalar_one()


async def test_shortlist_add_does_not_deadlock_with_member_then_doctor_lockers(client, make_member_key, owner_conn):
    """Plan 02's doctor writes lock the clinic's member row, then the doctor. The shortlist must use the same order."""
    from app.db import SessionLocal
    clinic = await approved_clinic(make_member_key, owner_conn)
    doctor_id = await add_doctor(owner_conn, clinic.member_id)
    lab_id = await _approved_lab(owner_conn)
    async with SessionLocal() as other:
        await other.execute(text("SELECT id FROM members WHERE id = :m FOR UPDATE"), {"m": clinic.member_id})
        add = asyncio.create_task(client.post("/api/v1/lab-shortlist", json={"lab_id": str(lab_id),
                                                                             "doctor_id": str(doctor_id)},
                                              headers=H(clinic)))
        await asyncio.sleep(1.0)
        await other.execute(text("SELECT id FROM doctors WHERE id = :d FOR UPDATE"), {"d": doctor_id})  # no deadlock
        await other.commit()
    r = await add
    assert r.status_code == 201, r.text


async def test_a_deactivation_committed_while_waiting_refuses_the_add(client, make_member_key, owner_conn):
    from app.db import SessionLocal
    clinic = await approved_clinic(make_member_key, owner_conn)
    doctor_id = await add_doctor(owner_conn, clinic.member_id)
    lab_id = await _approved_lab(owner_conn)
    async with SessionLocal() as other:
        await other.execute(text("SELECT id FROM members WHERE id = :m FOR UPDATE"), {"m": clinic.member_id})
        add = asyncio.create_task(client.post("/api/v1/lab-shortlist", json={"lab_id": str(lab_id),
                                                                             "doctor_id": str(doctor_id)},
                                              headers=H(clinic)))
        await asyncio.sleep(1.0)
        await other.execute(text("UPDATE doctors SET is_active = false WHERE id = :d"), {"d": doctor_id})
        await other.commit()
    r = await add
    assert r.status_code == 404 and r.json()["detail"]["code"] == "DOCTOR_NOT_FOUND", r.text
    assert (await owner_conn.execute(text("SELECT count(*) FROM doctor_lab_shortlist"))).scalar_one() == 0


# =========================================================================== R3-2 guard on withdrawals
async def test_replace_all_guard_counts_withdrawals_not_file_size(owner_conn):
    country = SEED_ROWS + [_office(str(200000 + i), 20 + (i % 100) * 0.05, 78 + (i // 100) * 0.05)
                           for i in range(2000)]
    await _load(country, replace_all=True)
    other = SEED_ROWS + [_office(str(400000 + i), 18 + (i % 100) * 0.05, 74 + (i // 100) * 0.05)
                         for i in range(1900)]  # almost the same size, almost no overlap
    with pytest.raises(geo.PincodeLoadError):
        await _load(other, replace_all=True)
    assert await _active(owner_conn) == 2019
    small_drop = country[:-50]  # withdraws ~50 of 2,019 (< 10%): allowed without --force
    result = await _load(small_drop, replace_all=True)
    assert 0 < result["withdrawn"] <= 50


# =========================================================================== minor: seed load is create-only
async def test_the_seed_load_never_moves_or_reinstates_a_loaded_pincode(owner_conn):
    moved = [dict(r, latitude="12.95", longitude="77.60") if r["pincode"] == "560034" else r for r in SEED_ROWS]
    await _load(moved)  # e.g. a full directory load placed 560034 elsewhere
    await owner_conn.execute(text("UPDATE pincode_centroids SET withdrawn_at = now() WHERE pincode = '110001'"))
    result = await _load(SEED_ROWS, create_only=True)
    assert result["updated"] == 0 and result["reinstated"] == 0 and result["created"] == 0
    row = (await owner_conn.execute(text(
        "SELECT latitude FROM pincode_centroids WHERE pincode = '560034'"))).scalar_one()
    assert float(row) == 12.95
    assert (await owner_conn.execute(text(
        "SELECT withdrawn_at IS NOT NULL FROM pincode_centroids WHERE pincode = '110001'"))).scalar_one() is True


def test_a_csv_with_a_byte_order_mark_is_read(tmp_path):
    f = tmp_path / "bom.csv"
    f.write_bytes("\ufeffpincode,officename,district,statename,latitude,longitude\n"
                  "560034,X,BENGALURU URBAN,KARNATAKA,12.93,77.63\n".encode())
    rows = geo.read_offices_csv(f)
    assert rows[0]["pincode"] == "560034"


# =========================================================================== R3-3 panel freeze
async def test_created_at_is_stamped_by_the_database_and_frozen(owner_conn):
    from sqlalchemy.exc import DBAPIError

    from app.db import SessionLocal
    await load_seed()
    async with SessionLocal() as s:  # the service role
        with pytest.raises(DBAPIError):
            await s.execute(text("UPDATE catalogue_tests SET created_at = now() WHERE code = 'CBC'"))
    async with SessionLocal() as s:
        await s.execute(text(
            "INSERT INTO catalogue_tests (code, name, specimen, is_panel, source, created_by, created_at) "
            "VALUES ('BACKDATED', 'Backdated', 'SERUM', true, 'OPERATOR', 'x', '2020-01-01')"))
        await s.commit()
    assert (await owner_conn.execute(text(
        "SELECT created_at::date = current_date FROM catalogue_tests WHERE code = 'BACKDATED'"))).scalar_one() is True
    async with SessionLocal() as s:  # a later transaction cannot fill the panel
        with pytest.raises(DBAPIError):
            await s.execute(text(
                "INSERT INTO catalogue_panel_items (panel_id, test_id) SELECT p.id, t.id FROM catalogue_tests p, "
                "catalogue_tests t WHERE p.code = 'BACKDATED' AND t.code = 'HB'"))


# =========================================================================== R3-4 the NUL check
def _request(content_type: str, body: bytes, method: str = "POST", query: bytes = b"", path: str = "/x"):
    from starlette.requests import Request

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}
    scope = {"type": "http", "method": method, "path": path, "query_string": query, "root_path": "",
             "headers": [(b"content-type", content_type.encode())]}
    return Request(scope, receive)


async def _found(request) -> bool:
    from app.errors import note_nul_bytes
    await note_nul_bytes(request)
    return bool(getattr(request.state, "nul_found", False))


async def test_binary_bodies_are_not_inspected():
    pdf = b"%PDF-1.7\n\x00\x00\x01binary"
    multipart = (b"--b\r\nContent-Disposition: form-data; name=\"file\"; filename=\"r.pdf\"\r\n"
                 b"Content-Type: application/pdf\r\n\r\n" + pdf + b"\r\n--b--\r\n")
    assert await _found(_request("multipart/form-data; boundary=b", multipart)) is False
    assert await _found(_request("application/pdf", pdf)) is False
    assert await _found(_request("application/octet-stream", pdf)) is False


async def test_decoded_json_form_query_and_path_values_are_inspected():
    assert await _found(_request("application/json", json.dumps({"a": {"b": ["x\u0000y"]}}).encode())) is True
    assert await _found(_request("application/json", json.dumps({"k\u0000": 1}).encode())) is True
    assert await _found(_request("application/json", json.dumps({"a": "x"}).encode(), method="DELETE")) is False
    assert await _found(_request("application/json", json.dumps({"a": "x\u0000"}).encode(), method="DELETE")) is True
    assert await _found(_request("application/x-www-form-urlencoded", b"a=1&b=x%00y")) is True
    assert await _found(_request("application/json", b"{}", method="GET", query=b"q=a%00b")) is True
    assert await _found(_request("application/json", b"{}", method="GET", path="/x\x00y")) is True
    # An escaped backslash followed by "u0000" is ordinary text, not a NUL.
    assert await _found(_request("application/json", json.dumps({"path": "C:\\u0000x"}).encode())) is False


async def test_escaped_backslash_text_is_accepted_end_to_end(client, operator_key, make_member_key):
    app_member = await make_member_key("APP", "App – TEST ONLY")
    r = await client.post(f"/api/v1/admin/members/{app_member.member_id}/api-keys",
                          content=json.dumps({"name": "C:\\u0000x"}).encode(),
                          headers={**OP(operator_key), "Content-Type": "application/json"})
    assert r.status_code != 422 or r.json()["detail"]["code"] != "NUL_NOT_ALLOWED", r.text


async def test_authentication_comes_before_the_nul_check(client):
    r = await client.post("/api/v1/members/me/tests/bulk",
                          content=json.dumps({"items": [{"code": "CBC\u0000", "price_paise": 1}]}).encode(),
                          headers={"X-API-Key": "onk_not-a-real-key-at-all-xxxxxxxxxxxxxxxx",
                                   "Content-Type": "application/json"})
    assert r.status_code == 401


async def test_a_nul_the_checks_missed_is_a_422_from_the_database_error(client, make_member_key, monkeypatch):
    """Backstop: SQLSTATE 22021 (character not in repertoire) is answered 422, never 500."""
    from sqlalchemy.exc import DBAPIError

    from app.catalogue import service

    class Orig(Exception):
        sqlstate = "22021"

    async def broken(*a, **k):
        raise DBAPIError("SELECT 1", {}, Orig())
    monkeypatch.setattr(service, "list_tests", broken)
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    r = await client.get("/api/v1/catalogue/tests", headers=H(lab))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "NUL_NOT_ALLOWED"
