"""Plan 03 review round 2 (2026-11-25): one regression test per finding (probes p03r2a / p03r2sec)."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from app.catalogue import geo
from tests.catalogue_helpers import OP, H, load_seed
from tests.test_lab_list import KORAMANGALA, TESTS, _three_labs, approved_clinic, lab_list
from tests.test_shortlist import add_doctor

BACKEND = Path(__file__).resolve().parents[1]

def _actor():
    from app.audit.service import Actor
    return Actor("CLI", "ops:test")


def _office(pin, lat, lon, district="D", state="S"):
    return {"pincode": pin, "district": district, "statename": state, "latitude": str(lat), "longitude": str(lon)}


async def _load(rows, **kw):
    from app.db import SessionLocal
    async with SessionLocal() as s:
        result = await geo.load_pincodes(s, _actor(), rows, source="DOP", **kw)
        await s.commit()
        return result


async def _active(owner_conn):
    return (await owner_conn.execute(text(
        "SELECT count(*) FROM pincode_centroids WHERE withdrawn_at IS NULL"))).scalar_one()


SEED_ROWS = geo.read_offices_csv(geo.SEED_OFFICES_CSV)


# =========================================================================== R2-1 no silent withdrawal
async def test_p1a_a_default_load_never_withdraws(owner_conn):
    await _load(SEED_ROWS)
    delhi = [r for r in SEED_ROWS if r["pincode"].startswith("11")]
    result = await _load(delhi)
    assert result["withdrawn"] == 0 and await _active(owner_conn) == 19


async def test_p1a_replace_all_refuses_a_much_smaller_file_unless_forced(owner_conn):
    await _load(SEED_ROWS)
    delhi = [r for r in SEED_ROWS if r["pincode"].startswith("11")]
    with pytest.raises(geo.PincodeLoadError):
        await _load(delhi, replace_all=True)
    assert await _active(owner_conn) == 19
    result = await _load(delhi, replace_all=True, force=True)
    assert result["withdrawn"] == 17 and await _active(owner_conn) == 2


async def test_p1b_full_set_then_the_seed_withdraws_nothing(owner_conn):
    country = SEED_ROWS + [_office(str(200000 + i), 20 + (i % 100) * 0.05, 78 + (i // 100) * 0.05)
                           for i in range(2000)]
    await _load(country, replace_all=True)
    before = await _active(owner_conn)
    result = await _load(SEED_ROWS)
    assert result["withdrawn"] == 0 and await _active(owner_conn) == before == 2019


def test_p1c_a_file_without_the_required_columns_is_refused(tmp_path):
    bad = tmp_path / "renamed.csv"
    bad.write_text("pin,office,lat,long\n560034,X,12.9,77.6\n", encoding="utf-8")
    with pytest.raises(geo.PincodeFileError) as e:
        geo.read_offices_csv(bad)
    assert "pincode" in str(e.value) and "latitude" in str(e.value)


async def test_p1c_replace_all_never_runs_on_an_empty_result(owner_conn):
    await _load(SEED_ROWS)
    with pytest.raises(geo.PincodeLoadError):
        await _load([_office("560034", "NA", "NA")], replace_all=True, force=True)
    assert await _active(owner_conn) == 19


async def test_p1d_mostly_missing_coordinates_are_refused_under_replace_all(owner_conn):
    await _load(SEED_ROWS)
    mostly_na = [dict(r, latitude="NA", longitude="NA") if not r["pincode"].startswith("56") else r for r in SEED_ROWS]
    with pytest.raises(geo.PincodeLoadError):
        await _load(mostly_na, replace_all=True)
    assert await _active(owner_conn) == 19


async def test_dry_run_changes_nothing(owner_conn):
    await _load(SEED_ROWS)
    delhi = [r for r in SEED_ROWS if r["pincode"].startswith("11")]
    result = await _load(delhi, replace_all=True, force=True, dry_run=True)
    assert result["withdrawn"] == 17 and result["dry_run"] is True and await _active(owner_conn) == 19


def _cli(*args):
    return subprocess.run([sys.executable, "-m", "app.cli", "load-pincodes", "--actor", "ops:test", *args],
                          cwd=str(BACKEND), capture_output=True, text=True, env={**os.environ})


async def test_cli_never_replaces_from_the_seed_and_reports_bad_files(tmp_path, owner_conn):
    r = _cli("--replace-all")
    assert r.returncode != 0 and "--csv" in r.stderr
    bad = tmp_path / "renamed.csv"
    bad.write_text("pin,lat\n560034,12.9\n", encoding="utf-8")
    r = _cli("--csv", str(bad))
    assert r.returncode == 1 and "missing columns" in r.stderr
    r = _cli()
    assert r.returncode == 0 and "withdrawn 0" in r.stdout


# =========================================================================== placeholders and ties
def test_a_pincode_known_only_by_a_shared_point_keeps_an_approximate_centroid():
    rows = [_office(str(305001 + i), 26.4499, 74.6399, "AJMER", "RAJASTHAN") for i in range(3)]
    rows += [_office("305001", 26.47, 74.62, "AJMER", "RAJASTHAN"), _office("305004", 26.45, 74.60, "AJMER", "RAJASTHAN")]
    c = geo.centroids_from_offices(rows)
    assert c["305001"].approximate is False and c["305001"].offices == 1  # its real office wins over the shared point
    assert c["305002"].approximate is True and (c["305002"].latitude, c["305002"].longitude) == (26.4499, 74.6399)
    assert c["305004"].approximate is False


def test_a_two_office_tie_does_not_depend_on_row_order():
    rows = [_office("515001", 14.20, 77.10, "ANANTAPUR", "AP"), _office("515001", 14.68, 77.60, "ANANTAPUR", "AP")]
    assert geo.centroids_from_offices(rows)["515001"] == geo.centroids_from_offices(list(reversed(rows)))["515001"]


async def test_an_approximate_centroid_is_stored_and_shown(client, make_member_key, owner_conn):
    await load_seed()
    await _load([_office("305002", 26.4499, 74.6399), _office("305003", 26.4499, 74.6399),
                 _office("305005", 26.4499, 74.6399)])
    assert (await owner_conn.execute(text(
        "SELECT approximate FROM pincode_centroids WHERE pincode = '305002'"))).scalar_one() is True
    clinic = await approved_clinic(make_member_key, owner_conn)
    body = await lab_list(client, clinic, tests="CBC", pincode="305002")
    assert body["location_approximate"] is True


# =========================================================================== R2-2 control characters
async def test_control_characters_in_the_name_search_are_refused(client, make_member_key, owner_conn):
    await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    for name in ("ab\x00cd", "ab\x1fcd", "ab\x7fcd", "\x00\x00"):
        r = await client.get("/api/v1/lab-list", params={"tests": TESTS, "pincode": KORAMANGALA, "name": name},
                             headers=H(clinic))
        assert r.status_code == 422, (repr(name), r.status_code, r.text[:120])


async def test_a_nul_byte_anywhere_is_refused_before_the_database(client, operator_key, make_member_key, owner_conn):
    """App-wide: PostgreSQL cannot store NUL in text; it must be a 422, never a 500 (DONT-DO #33, widened)."""
    app_member = await make_member_key("APP", "App – TEST ONLY")
    r = await client.post(f"/api/v1/admin/members/{app_member.member_id}/api-keys", json={"name": "a\x00b"},
                          headers=OP(operator_key))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "NUL_NOT_ALLOWED"
    r = await client.get("/api/v1/admin/members", params={"after": "\x00"}, headers=OP(operator_key))
    assert r.status_code == 422


async def test_the_route_fails_when_build_query_fails(client, make_member_key, owner_conn, monkeypatch):
    from app.catalogue import lab_list as ll
    from app.errors import ApiError
    await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)

    async def refuse(*a, **k):
        raise ApiError(418, "BUILD_QUERY_USED", "patched", None)
    monkeypatch.setattr(ll, "build_query", refuse)
    r = await client.get("/api/v1/lab-list", params={"tests": TESTS, "pincode": KORAMANGALA}, headers=H(clinic))
    assert r.status_code == 418 and r.json()["detail"]["code"] == "BUILD_QUERY_USED"


async def test_name_filter_pages_keep_the_full_order(client, make_member_key, owner_conn):
    from tests.test_lab_list import lab_with, load_pincodes
    await load_seed()
    await load_pincodes()
    for i in range(6):
        await lab_with(client, make_member_key, owner_conn, f"Apollo Branch {i}", 12.927 + i * 0.004, 77.6266,
                       {"CBC": 100 + (i % 2)})
    await lab_with(client, make_member_key, owner_conn, "Other", 12.93, 77.62, {"CBC": 100})
    clinic = await approved_clinic(make_member_key, owner_conn)
    for sort in ("distance", "price"):
        full = [i["lab_id"] for i in (await lab_list(client, clinic, tests="CBC", pincode=KORAMANGALA, sort=sort))[
            "items"]]
        named = [i["lab_id"] for i in (await lab_list(client, clinic, tests="CBC", pincode=KORAMANGALA, sort=sort,
                                                      name="apollo"))["items"]]
        pages = []
        for offset in range(6):
            page = await lab_list(client, clinic, tests="CBC", pincode=KORAMANGALA, sort=sort, name="apollo", limit=1,
                                  offset=offset)
            pages += [i["lab_id"] for i in page["items"]]
        assert pages == named == [x for x in full if x in set(named)] and len(named) == 6


# =========================================================================== R2-3 shortlist cap under concurrency
async def test_the_shortlist_cap_holds_under_concurrency(client, make_member_key, owner_conn):
    from app.catalogue.shortlist import MAX_ACTIVE_ENTRIES
    clinic = await approved_clinic(make_member_key, owner_conn)
    doctor_id = await add_doctor(owner_conn, clinic.member_id)
    labs = [(await owner_conn.execute(text(
        "INSERT INTO members (kind, legal_name, verification_status) VALUES ('LAB', :n, 'APPROVED') RETURNING id"),
        {"n": f"Cap {i} – TEST ONLY"})).scalar_one() for i in range(MAX_ACTIVE_ENTRIES + 10)]
    for lab_id in labs[:MAX_ACTIVE_ENTRIES - 2]:
        await owner_conn.execute(text(
            "INSERT INTO doctor_lab_shortlist (clinic_member_id, doctor_id, lab_member_id, added_by_actor_type, "
            "added_by) VALUES (:c, :d, :l, 'API_KEY', 'x')"), {"c": clinic.member_id, "d": doctor_id, "l": lab_id})
    rs = await asyncio.gather(*[client.post("/api/v1/lab-shortlist", json={"lab_id": str(lab_id),
                                                                           "doctor_id": str(doctor_id)},
                                            headers=H(clinic)) for lab_id in labs[MAX_ACTIVE_ENTRIES - 2:]])
    assert sorted(r.status_code for r in rs) == [201, 201] + [409] * 10, [r.status_code for r in rs]
    assert (await owner_conn.execute(text(
        "SELECT count(*) FROM doctor_lab_shortlist WHERE removed_at IS NULL"))).scalar_one() == MAX_ACTIVE_ENTRIES


# =========================================================================== R2-4 overlapping panels
async def test_two_panels_that_share_a_test_cannot_be_asked_together(client, make_member_key, owner_conn):
    await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    r = await client.get("/api/v1/lab-list", params={"tests": "KFT,ELECTROLYTES", "pincode": KORAMANGALA},
                         headers=H(clinic))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "PANELS_OVERLAP"


# =========================================================================== minor: catalogue triggers
async def test_panel_contents_are_frozen_after_creation(owner_conn, client, operator_key):
    from sqlalchemy.exc import DBAPIError

    from app.db import SessionLocal
    await load_seed()
    for sql in ("INSERT INTO catalogue_panel_items (panel_id, test_id) SELECT p.id, t.id FROM catalogue_tests p, "
                "catalogue_tests t WHERE p.code = 'CBC' AND t.code = 'HBA1C'",          # grow an existing panel
                "INSERT INTO catalogue_panel_items (panel_id, test_id) SELECT p.id, t.id FROM catalogue_tests p, "
                "catalogue_tests t WHERE p.code = 'HB' AND t.code = 'HBA1C'"):          # items under a non-panel
        async with SessionLocal() as s:
            with pytest.raises(DBAPIError):
                await s.execute(text(sql))
    # Creating a new panel (its items in the same transaction) still works.
    r = await client.post("/api/v1/admin/catalogue/tests", json={"code": "NEWPANEL", "name": "New Panel",
                                                                 "specimen": "SERUM", "components": ["UREA", "CREAT"]},
                          headers=OP(operator_key))
    assert r.status_code == 201 and r.json()["components"] == ["CREAT", "UREA"]


async def test_retirement_details_are_frozen(owner_conn):
    from sqlalchemy.exc import DBAPIError

    from app.db import SessionLocal
    await load_seed()
    async with SessionLocal() as s:
        await s.execute(text("UPDATE catalogue_tests SET retired_at = now(), retired_by = 'a' WHERE code = 'ESR'"))
        await s.commit()
    async with SessionLocal() as s:
        with pytest.raises(DBAPIError):
            await s.execute(text("UPDATE catalogue_tests SET retired_at = retired_at + interval '1 year', "
                                 "retired_by = 'b' WHERE code = 'ESR'"))
