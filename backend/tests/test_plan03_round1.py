"""Plan 03 review round 1 (2026-11-25): one regression test per finding."""

import asyncio

import pytest
from sqlalchemy import text

from app.catalogue import geo
from tests.catalogue_helpers import OP, H, load_seed, price, receivable_lab
from tests.test_lab_list import (
    KORAMANGALA,
    TESTS,
    _three_labs,
    approved_clinic,
    lab_list,
    lab_with,
    load_pincodes,
)
from tests.test_people import B
from tests.test_shortlist import add_doctor, doctor_session


def _office(pin, lat, lon, district="KUTCH", state="GUJARAT"):
    return {"pincode": pin, "district": district, "statename": state, "latitude": str(lat), "longitude": str(lon)}


# =========================================================================== I-1 pincode centroids
def test_a_large_rural_district_keeps_every_pincode():
    """Kutch is ~45,000 km²: offices 100+ km from the district median are real. Each pincode is judged by its own
    offices, never by its district."""
    rows = []
    for i in range(40):  # pincodes spread over ~300 km east-west, ~150 km north-south
        lat, lon = 22.8 + (i % 8) * 0.18, 68.6 + (i // 8) * 0.55
        rows += [_office(str(370001 + i), lat, lon), _office(str(370001 + i), lat + 0.01, lon + 0.01)]
    centroids = geo.centroids_from_offices(rows)
    assert len(centroids) == 40


def test_a_two_office_pincode_with_one_bad_row_keeps_the_good_office():
    rows = [_office("560008", 12.9685, 77.6426, "BENGALURU URBAN", "KARNATAKA"),
            _office("560008", 12.1656, 77.1068, "BENGALURU URBAN", "KARNATAKA"),  # ~100 km off (real directory row)
            _office("560034", 12.9271, 77.6266, "BENGALURU URBAN", "KARNATAKA"),
            _office("560066", 12.9775, 77.7408, "BENGALURU URBAN", "KARNATAKA"),
            # One row at (0, 0) is outside India and removed by the in-India check; the pincode keeps its other office.
            _office("999001", 0, 0, "TINY", "X"), _office("999001", 15.5, 74.0, "TINY", "X")]
    centroids = geo.centroids_from_offices(rows)
    assert (round(centroids["560008"][0], 4), round(centroids["560008"][1], 4)) == (12.9685, 77.6426)
    assert (centroids["999001"][0], centroids["999001"][1]) == (15.5, 74.0)


def test_an_office_far_from_its_own_pincode_is_dropped_when_the_pincode_has_three_or_more():
    rows = [_office("400001", 18.936, 72.835, "MUMBAI", "MH"), _office("400001", 18.938, 72.833, "MUMBAI", "MH"),
            _office("400001", 18.934, 72.837, "MUMBAI", "MH"), _office("400001", 19.9, 73.8, "MUMBAI", "MH")]
    c = geo.centroids_from_offices(rows)["400001"]
    assert c.offices == 3 and abs(c.latitude - 18.936) < 0.01


def test_placeholder_coordinates_shared_by_many_pincodes_are_ignored():
    rows = []
    for i in range(5):  # one sentinel point repeated across five pincodes (the directory has such rows)
        rows.append(_office(str(110010 + i), 22.0, 77.0, "CENTRAL", "DELHI"))
    rows += [_office("110010", 28.60, 77.20, "CENTRAL", "DELHI"), _office("110010", 28.61, 77.21, "CENTRAL", "DELHI")]
    centroids = geo.centroids_from_offices(rows)
    assert abs(centroids["110010"][0] - 28.605) < 0.001 and centroids["110010"][2] == 2
    # Round 2: known only by the shared point → kept, flagged approximate (not dropped).
    assert centroids["110011"].approximate is True and centroids["110010"].approximate is False


async def test_reloading_withdraws_pincodes_missing_from_the_new_file(owner_conn):
    from app.audit.service import Actor
    from app.db import SessionLocal
    rows = geo.read_offices_csv(geo.SEED_OFFICES_CSV)
    async with SessionLocal() as s:
        await geo.load_pincodes(s, Actor("CLI", "ops:test"), rows, source="DOP")
        await s.commit()
    smaller = [r for r in rows if r["pincode"] != "560034"]
    async with SessionLocal() as s:  # round 2: withdrawal only with an explicit replace_all
        result = await geo.load_pincodes(s, Actor("CLI", "ops:test"), smaller, source="DOP", replace_all=True)
        await s.commit()
        assert result["withdrawn"] == 1
        assert await geo.pincode_point(s, "560034") is None
    async with SessionLocal() as s:
        result = await geo.load_pincodes(s, Actor("CLI", "ops:test"), rows, source="DOP")
        await s.commit()
        assert result["reinstated"] == 1 and await geo.pincode_point(s, "560034") is not None


# =========================================================================== I-2 find a lab by name
async def test_name_filter_only_filters(client, make_member_key, owner_conn):
    near, mid, far = await _three_labs(client, make_member_key, owner_conn)  # Near / Mid / Far – TEST ONLY
    clinic = await approved_clinic(make_member_key, owner_conn)
    full = await lab_list(client, clinic, tests=TESTS, pincode=KORAMANGALA)
    order = [i["lab_id"] for i in full["items"]]
    filtered = await lab_list(client, clinic, tests=TESTS, pincode=KORAMANGALA, name="r – test")  # Near, Far
    ids = [i["lab_id"] for i in filtered["items"]]
    assert ids == [x for x in order if x in {str(near.member_id), str(far.member_id)}] and filtered["total"] == 2
    upper = await lab_list(client, clinic, tests=TESTS, pincode=KORAMANGALA, name="MID")
    assert [i["lab_id"] for i in upper["items"]] == [str(mid.member_id)]
    for literal in ("%%", "__", "_%"):  # LIKE metacharacters are matched literally
        assert (await lab_list(client, clinic, tests=TESTS, pincode=KORAMANGALA, name=literal))["items"] == []
    r = await client.get("/api/v1/lab-list", params={"tests": TESTS, "pincode": KORAMANGALA, "name": "N"},
                         headers=H(clinic))
    assert r.status_code == 422


# (test_one_query_builder_for_every_caller moved to test_plan03_round2.test_the_route_fails_when_build_query_fails)


# =========================================================================== minor: path params, NaN
async def test_codes_in_paths_are_validated_before_the_database(client, make_member_key, owner_conn, operator_key):
    await load_seed()
    lab = await receivable_lab(make_member_key, owner_conn)
    for method, path, body in (("GET", "/api/v1/catalogue/tests/%00", None),
                               ("PUT", "/api/v1/members/me/tests/%00", {"price_paise": 100}),
                               ("POST", "/api/v1/members/me/tests/%00/withdraw", None),
                               ("GET", "/api/v1/catalogue/tests/" + "A" * 5000, None)):
        r = await client.request(method, path, json=body, headers=H(lab))
        assert r.status_code == 422, (path[:40], r.status_code, r.text[:200])
    r = await client.post("/api/v1/admin/catalogue/tests/%00/retire", headers=OP(operator_key))
    assert r.status_code == 422
    # Tokens are hashed before any lookup: a NUL token is simply unknown. (Web review round 3, API3-5: the path form is
    # retired — the token goes in the body; a NUL in the retired path is answered 405 without reading it.)
    for path, payload in (("/api/v1/public/invites/complete", {"token": "\x00", "data": {"accept": True}}),
                          ("/api/v1/public/api-key-claims/collect", {"token": "\x00", "claim": True})):
        assert (await client.post(path, json=payload)).status_code in (404, 422), path
    assert (await client.post("/api/v1/public/invites/%00", json={"accept": True})).status_code == 405


async def test_nan_and_infinite_numbers_are_refused(client, make_member_key, owner_conn):
    await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    for params in ({"lat": "nan", "lon": "77.6"}, {"lat": "12.9", "lon": "inf"},
                   {"pincode": KORAMANGALA, "radius_km": "nan"}, {"pincode": KORAMANGALA, "radius_km": "inf"}):
        r = await client.get("/api/v1/lab-list", params={"tests": TESTS, **params}, headers=H(clinic))
        assert r.status_code == 422, params


# =========================================================================== minor: catalogue integrity
async def test_concurrent_adds_of_one_code_are_one_201_and_409s(client, operator_key):
    await load_seed()
    body = {"code": "RACE", "name": "Race Test", "specimen": "SERUM"}
    rs = await asyncio.gather(*[client.post("/api/v1/admin/catalogue/tests", json=body, headers=OP(operator_key))
                                for _ in range(4)])
    assert sorted(r.status_code for r in rs) == [201, 409, 409, 409], [r.text for r in rs]


async def test_an_older_seed_is_refused(owner_conn):
    from app.audit.service import Actor
    from app.catalogue.seed import SEED_DIR, SeedError, load_catalogue
    from app.db import SessionLocal
    await load_seed()  # current version
    async with SessionLocal() as s:
        with pytest.raises(SeedError):
            await load_catalogue(s, Actor("CLI", "ops:test"), SEED_DIR / "catalogue_v1.json")


async def test_codes_never_change_and_retired_entries_stay_retired(owner_conn):
    from sqlalchemy.exc import DBAPIError

    from app.db import SessionLocal
    await load_seed()
    async with SessionLocal() as s:
        with pytest.raises(DBAPIError):
            await s.execute(text("UPDATE catalogue_tests SET code = 'HBX' WHERE code = 'HB'"))
    async with SessionLocal() as s:
        await s.execute(text("UPDATE catalogue_tests SET retired_at = now(), retired_by = 'x' WHERE code = 'ESR'"))
        await s.commit()
    async with SessionLocal() as s:
        with pytest.raises(DBAPIError):
            await s.execute(text("UPDATE catalogue_tests SET retired_at = NULL, retired_by = NULL WHERE code = 'ESR'"))


async def test_seed_v2_adds_common_indian_tests_with_verified_codes(client, make_member_key):
    await load_seed()
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    body = (await client.get("/api/v1/catalogue/tests", headers=H(lab))).json()
    by_code = {t["code"]: t for t in body["items"]}
    assert {c: by_code[c]["loinc_code"] for c in ("AMYLASE", "LIPASE", "DENGUE_IGM", "WIDAL", "STOOL_RE",
                                                  "PERIPHERAL_SMEAR")} == {
        "AMYLASE": "1798-8", "LIPASE": "3040-3", "DENGUE_IGM": "25338-5", "WIDAL": None, "STOOL_RE": None,
        "PERIPHERAL_SMEAR": None}
    assert by_code["CBC"]["name"] == "Complete blood count (CBC)"


# =========================================================================== minor: offers and list
async def test_lab_code_lookup_returns_active_offers_only(client, make_member_key, owner_conn):
    await load_seed()
    lab = await receivable_lab(make_member_key, owner_conn)
    await price(client, lab, "CBC", 100, lab_code="C1")
    await client.post("/api/v1/members/me/tests/CBC/withdraw", headers=H(lab))
    await price(client, lab, "TSH", 100, lab_code="C1")  # the code now belongs to TSH
    found = (await client.get("/api/v1/members/me/tests", params={"lab_code": "C1"}, headers=H(lab))).json()
    assert [i["code"] for i in found["items"]] == ["TSH"]


async def test_shown_distance_is_the_sorted_distance(client, make_member_key, owner_conn):
    await load_seed()
    await load_pincodes()
    for i in range(12):
        await lab_with(client, make_member_key, owner_conn, f"D{i}", 12.927111 + i * 0.00045, 77.626605, {"CBC": 100})
    clinic = await approved_clinic(make_member_key, owner_conn)
    items = (await lab_list(client, clinic, tests="CBC", pincode=KORAMANGALA))["items"]
    shown = [i["distance_km"] for i in items]
    assert shown == sorted(shown) and all(d == round(d, 1) for d in shown)


async def test_a_panel_and_its_own_component_cannot_be_asked_together(client, make_member_key, owner_conn):
    await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    r = await client.get("/api/v1/lab-list", params={"tests": "CBC,HB", "pincode": KORAMANGALA}, headers=H(clinic))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "COMPONENT_IN_PANEL"


# =========================================================================== minor: shortlist
async def test_a_doctor_session_is_limited_to_its_own_active_record(client, make_member_key, owner_conn):
    """Probe B: a DOCTOR whose own record was deactivated fell through to the staff rule and read a colleague's."""
    _n, _m, far = await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    doc_a_id, doc_a = await doctor_session(client, owner_conn, clinic.member_id, "9000050401", "KA/A")
    doc_b_id, doc_b = await doctor_session(client, owner_conn, clinic.member_id, "9000050402", "KA/B")
    await client.post("/api/v1/lab-shortlist", json={"lab_id": str(far.member_id)}, headers=B(doc_a))
    await owner_conn.execute(text("UPDATE doctors SET is_active = false WHERE id = :d"), {"d": doc_b_id})
    r = await client.get("/api/v1/lab-shortlist", params={"doctor_id": str(doc_a_id)}, headers=B(doc_b))
    assert r.status_code == 403
    r = await client.get("/api/v1/lab-list", params={"tests": TESTS, "pincode": KORAMANGALA,
                                                     "doctor_id": str(doc_a_id)}, headers=B(doc_b))
    assert r.status_code == 403


async def test_shortlisting_a_pending_lab_looks_like_a_non_lab(client, make_member_key, owner_conn):
    clinic = await approved_clinic(make_member_key, owner_conn)
    _d, session = await doctor_session(client, owner_conn, clinic.member_id, "9000050411")
    pending = await make_member_key("LAB", "Pending – TEST ONLY")
    codes = set()
    for lab_id in (pending.member_id, clinic.member_id):
        r = await client.post("/api/v1/lab-shortlist", json={"lab_id": str(lab_id)}, headers=B(session))
        codes.add((r.status_code, r.json()["detail"]["code"]))
    assert codes == {(422, "LAB_NOT_AVAILABLE")}


async def test_shortlist_is_capped_and_read_in_one_query(client, make_member_key, owner_conn):
    from app.catalogue.shortlist import MAX_ACTIVE_ENTRIES
    await load_seed()
    clinic = await approved_clinic(make_member_key, owner_conn)
    doctor_id = await add_doctor(owner_conn, clinic.member_id)
    labs = []
    for i in range(MAX_ACTIVE_ENTRIES + 1):
        labs.append((await owner_conn.execute(text(
            "INSERT INTO members (kind, legal_name, verification_status) VALUES ('LAB', :n, 'APPROVED') RETURNING id"),
            {"n": f"Cap {i} – TEST ONLY"})).scalar_one())
    for lab_id in labs[:MAX_ACTIVE_ENTRIES]:
        await owner_conn.execute(text(
            "INSERT INTO doctor_lab_shortlist (clinic_member_id, doctor_id, lab_member_id, added_by_actor_type, "
            "added_by) VALUES (:c, :d, :l, 'API_KEY', 'x')"), {"c": clinic.member_id, "d": doctor_id, "l": lab_id})
    r = await client.post("/api/v1/lab-shortlist", json={"lab_id": str(labs[-1]), "doctor_id": str(doctor_id)},
                          headers=H(clinic))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "SHORTLIST_FULL"
    statements = []
    from sqlalchemy import event

    from app.db import get_engine
    def _count(*_a, **_k):
        statements.append(1)
    event.listen(get_engine().sync_engine, "before_cursor_execute", _count)
    try:
        listed = await client.get("/api/v1/lab-shortlist", params={"doctor_id": str(doctor_id)}, headers=H(clinic))
    finally:
        event.remove(get_engine().sync_engine, "before_cursor_execute", _count)
    assert listed.status_code == 200 and len(listed.json()["items"]) == MAX_ACTIVE_ENTRIES
    assert len(statements) < 15, len(statements)  # not one query per entry

