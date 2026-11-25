"""Plan 03 task 4: the lab list (design §5). Distance order by default, price order on request; nothing else moves a
lab. Presence: receivable right now AND offers every requested test."""

from sqlalchemy import text

from tests.catalogue_helpers import OP, H, load_seed, price, receivable_lab
from tests.test_people import B, make_user, sign_in

KORAMANGALA = "560034"  # seed centroid 12.927111, 77.626605 (Department of Posts rows)
TESTS = "CBC,HBA1C,LIPID"


async def load_pincodes():
    from app.audit.service import Actor
    from app.catalogue import geo
    from app.db import SessionLocal
    async with SessionLocal() as s:
        await geo.load_pincodes(s, Actor("CLI", "ops:test"), geo.read_offices_csv(geo.SEED_OFFICES_CSV), source="DOP")
        await s.commit()


async def lab_with(client, make_member_key, owner_conn, name, lat, lon, prices, **kw):
    lab = await receivable_lab(make_member_key, owner_conn, name=f"{name} – TEST ONLY", lat=lat, lon=lon, **kw)
    for code, paise in prices.items():
        await price(client, lab, code, paise)
    return lab


async def approved_clinic(make_member_key, owner_conn, name="Clinic – TEST ONLY"):
    clinic = await make_member_key("CLINIC", name)
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED', channel_confirmed_at = now() "
                                  "WHERE id = :i"), {"i": clinic.member_id})
    return clinic


async def approved_app(make_member_key, owner_conn, app_kind, name="App – TEST ONLY"):
    app = await make_member_key("APP", name)
    await owner_conn.execute(text("UPDATE members SET verification_status = 'APPROVED', channel_confirmed_at = now(), "
                                  "app_kind = :k, webhook_url = 'https://example.org/hook' WHERE id = :i"),
                             {"i": app.member_id, "k": app_kind})
    return app


async def authorise(owner_conn, clinic_id, app_id):
    await owner_conn.execute(text(
        "INSERT INTO app_authorisations (clinic_member_id, app_member_id, granted_by_actor_type, granted_by) "
        "VALUES (:c, :a, 'CLI', 'ops:test')"), {"c": clinic_id, "a": app_id})


async def lab_list(client, key_or_headers, expect=200, **params):
    headers = key_or_headers if isinstance(key_or_headers, dict) else H(key_or_headers)
    r = await client.get("/api/v1/lab-list", params=params, headers=headers)
    assert r.status_code == expect, r.text
    return r.json()


async def _three_labs(client, make_member_key, owner_conn):
    await load_seed()
    await load_pincodes()
    near = await lab_with(client, make_member_key, owner_conn, "Near", 12.9352, 77.6245,
                          {"CBC": 30_000, "HBA1C": 50_000, "LIPID": 60_000})           # ~0.9 km, ₹1,400
    mid = await lab_with(client, make_member_key, owner_conn, "Mid", 12.9121, 77.6446,
                         {"CBC": 40_000, "HBA1C": 60_000, "LIPID": 70_000})            # ~2.6 km, ₹1,700
    far = await lab_with(client, make_member_key, owner_conn, "Far", 12.9698, 77.7500,
                         {"CBC": 20_000, "HBA1C": 30_000, "LIPID": 50_000})            # ~14 km, ₹1,000
    return near, mid, far


async def test_list_orders_by_distance_then_by_price(client, make_member_key, owner_conn):
    near, mid, far = await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    body = await lab_list(client, clinic, tests=TESTS, pincode=KORAMANGALA)
    assert [i["lab_id"] for i in body["items"]] == [str(near.member_id), str(mid.member_id), str(far.member_id)]
    assert body["total"] == 3 and body["sort"] == "distance"
    first = body["items"][0]
    assert first["name"] == "Near – TEST ONLY" and first["total_price_paise"] == 140_000
    assert first["total_price_rupees"] == "1400.00" and 0.5 <= first["distance_km"] <= 1.5
    assert first["prices"] == [{"code": "CBC", "price_paise": 30_000, "price_rupees": "300.00"},
                               {"code": "HBA1C", "price_paise": 50_000, "price_rupees": "500.00"},
                               {"code": "LIPID", "price_paise": 60_000, "price_rupees": "600.00"}]
    assert first["accredited"] is False and first["opening_hours"][0] == {"day": "MON", "opens": "08:00",
                                                                           "closes": "20:00"}
    assert first["address"] == {"line1": "1 Test Road", "line2": None, "city": "Bengaluru", "pincode": "560034"}
    assert set(first) == {"lab_id", "name", "address", "distance_km", "total_price_paise", "total_price_rupees",
                          "prices", "accredited", "opening_hours", "doctor_shortlisted"}
    by_price = await lab_list(client, clinic, tests=TESTS, pincode=KORAMANGALA, sort="price")
    assert [i["lab_id"] for i in by_price["items"]] == [str(far.member_id), str(near.member_id), str(mid.member_id)]


async def test_coordinates_work_like_a_pincode(client, make_member_key, owner_conn):
    near, mid, far = await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    body = await lab_list(client, clinic, tests=TESTS, lat=12.9698, lon=77.7500)  # standing at "Far"
    assert [i["lab_id"] for i in body["items"]] == [str(far.member_id), str(mid.member_id), str(near.member_id)]
    assert body["items"][0]["distance_km"] == 0.0


async def test_lab_missing_one_test_is_absent(client, make_member_key, owner_conn):
    near, mid, far = await _three_labs(client, make_member_key, owner_conn)
    await client.post("/api/v1/members/me/tests/LIPID/withdraw", headers=H(mid))
    partial = await lab_with(client, make_member_key, owner_conn, "Partial", 12.9300, 77.6260,
                             {"CBC": 1, "HBA1C": 1})
    clinic = await approved_clinic(make_member_key, owner_conn)
    ids = [i["lab_id"] for i in (await lab_list(client, clinic, tests=TESTS, pincode=KORAMANGALA))["items"]]
    assert ids == [str(near.member_id), str(far.member_id)]
    assert str(partial.member_id) in [i["lab_id"] for i in (await lab_list(
        client, clinic, tests="CBC,HBA1C", pincode=KORAMANGALA))["items"]]


async def test_accepting_orders_off_removes_a_lab(client, make_member_key, owner_conn):
    near, mid, far = await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    await client.put("/api/v1/members/me/accepting-orders", json={"accepting": False}, headers=H(near))
    ids = [i["lab_id"] for i in (await lab_list(client, clinic, tests=TESTS, pincode=KORAMANGALA))["items"]]
    assert ids == [str(mid.member_id), str(far.member_id)]


async def test_totals_are_exact(client, make_member_key, owner_conn):
    await load_seed()
    await load_pincodes()
    lab = await lab_with(client, make_member_key, owner_conn, "Exact", 12.93, 77.63, {"CBC": 33_333, "TSH": 1})
    clinic = await approved_clinic(make_member_key, owner_conn)
    item = (await lab_list(client, clinic, tests="CBC,TSH", pincode=KORAMANGALA))["items"][0]
    assert item["lab_id"] == str(lab.member_id)
    assert (item["total_price_paise"], item["total_price_rupees"]) == (33_334, "333.34")


async def test_accredited_only_from_nabl_verified_at(client, make_member_key, owner_conn):
    await load_seed()
    await load_pincodes()
    claimed = await lab_with(client, make_member_key, owner_conn, "Claims NABL", 12.93, 77.63, {"CBC": 100})
    await owner_conn.execute(text("UPDATE members SET nabl_number = 'MC-9999' WHERE id = :i"),
                             {"i": claimed.member_id})
    verified = await lab_with(client, make_member_key, owner_conn, "Verified", 12.94, 77.63, {"CBC": 100},
                              nabl_verified=True)
    clinic = await approved_clinic(make_member_key, owner_conn)
    items = {i["lab_id"]: i["accredited"] for i in (await lab_list(
        client, clinic, tests="CBC", pincode=KORAMANGALA))["items"]}
    assert items == {str(claimed.member_id): False, str(verified.member_id): True}


async def test_radius_and_pagination_caps(client, make_member_key, owner_conn):
    await load_seed()
    await load_pincodes()
    labs = [await lab_with(client, make_member_key, owner_conn, f"L{i}", 12.927 + i * 0.01, 77.6266, {"CBC": 100})
            for i in range(5)]
    await lab_with(client, make_member_key, owner_conn, "Mumbai", 18.94, 72.84, {"CBC": 1})
    clinic = await approved_clinic(make_member_key, owner_conn)
    full = await lab_list(client, clinic, tests="CBC", pincode=KORAMANGALA)
    assert [i["lab_id"] for i in full["items"]] == [str(lab.member_id) for lab in labs]  # Mumbai: outside 25 km
    pages = []
    for offset in (0, 2, 4):
        page = await lab_list(client, clinic, tests="CBC", pincode=KORAMANGALA, limit=2, offset=offset)
        assert page["total"] == 5 and page["limit"] == 2 and page["offset"] == offset
        pages += [i["lab_id"] for i in page["items"]]
    assert pages == [i["lab_id"] for i in full["items"]]
    small = await lab_list(client, clinic, tests="CBC", pincode=KORAMANGALA, radius_km=2)
    assert [i["lab_id"] for i in small["items"]] == [str(labs[0].member_id), str(labs[1].member_id)]
    for bad in ({"limit": 51}, {"limit": 0}, {"radius_km": 101}, {"radius_km": 0}, {"offset": -1},
                {"offset": 190, "limit": 20}):
        r = await client.get("/api/v1/lab-list", params={"tests": "CBC", "pincode": KORAMANGALA, **bad},
                             headers=H(clinic))
        assert r.status_code == 422, bad
    deep = await client.get("/api/v1/lab-list", params={"tests": "CBC", "pincode": KORAMANGALA, "offset": 190,
                                                         "limit": 20}, headers=H(clinic))
    assert deep.json()["detail"]["code"] == "PAGE_TOO_DEEP"


async def test_test_codes_are_checked(client, make_member_key, owner_conn, operator_key):
    await load_seed()
    await load_pincodes()
    clinic = await approved_clinic(make_member_key, owner_conn)
    cases = {"NOPE": "TEST_UNKNOWN", "": "TESTS_REQUIRED", "cbc": "TEST_UNKNOWN",
             ",".join(["CBC"] * 1 + [f"X{i}" for i in range(20)]): "TOO_MANY_TESTS"}
    for tests, code in cases.items():
        r = await client.get("/api/v1/lab-list", params={"tests": tests, "pincode": KORAMANGALA}, headers=H(clinic))
        assert r.status_code == 422 and r.json()["detail"]["code"] == code, (tests, r.text)
    await client.post("/api/v1/admin/catalogue/tests/ESR/retire", headers=OP(operator_key))
    r = await client.get("/api/v1/lab-list", params={"tests": "ESR", "pincode": KORAMANGALA}, headers=H(clinic))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "TEST_RETIRED"
    same = await lab_list(client, clinic, tests="CBC,CBC", pincode=KORAMANGALA)  # repeated code counts once
    assert same["tests"] == ["CBC"]


async def test_location_rules(client, make_member_key, owner_conn):
    await load_seed()
    await load_pincodes()
    clinic = await approved_clinic(make_member_key, owner_conn)
    for params, code in (({}, "LOCATION_REQUIRED"), ({"pincode": KORAMANGALA, "lat": 12.9, "lon": 77.6},
                                                        "ONE_LOCATION_ONLY"),
                         ({"lat": 12.9}, "LOCATION_REQUIRED"), ({"pincode": "999999"}, "PINCODE_UNKNOWN"),
                         ({"pincode": "12345"}, None), ({"lat": 51.5, "lon": -0.1}, None)):
        r = await client.get("/api/v1/lab-list", params={"tests": "CBC", **params}, headers=H(clinic))
        assert r.status_code == 422, params
        if code:
            assert r.json()["detail"]["code"] == code, (params, r.text)


async def test_ties_are_deterministic(client, make_member_key, owner_conn):
    await load_seed()
    await load_pincodes()
    twins = [await lab_with(client, make_member_key, owner_conn, f"Twin {i}", 12.9300, 77.6300, {"CBC": 100})
             for i in range(6)]
    clinic = await approved_clinic(make_member_key, owner_conn)
    orders = [[i["lab_id"] for i in (await lab_list(client, clinic, tests="CBC", pincode=KORAMANGALA))["items"]]
              for _ in range(3)]
    assert orders[0] == orders[1] == orders[2] and set(orders[0]) == {str(t.member_id) for t in twins}


async def test_who_may_query_the_list(client, make_member_key, owner_conn, operator_key):
    near, _mid, _far = await _three_labs(client, make_member_key, owner_conn)
    params = {"tests": TESTS, "pincode": KORAMANGALA}
    clinic = await approved_clinic(make_member_key, owner_conn)
    await lab_list(client, clinic, **params)
    for role, phone in (("DOCTOR", "9000050201"), ("CLINIC_STAFF", "9000050202"), ("CLINIC_ADMIN", "9000050203")):
        await make_user(clinic.member_id, role=role, phone="+91" + phone, full_name=f"{role.title()} Test")
        session = (await sign_in(client, phone, "+91" + phone))["session_token"]
        await lab_list(client, B(session), **params)
    # A lab cannot query the list (ruling: the list is for those who order; labs see their own prices only).
    r = await lab_list(client, near, expect=403, **params)
    assert r["detail"]["code"] == "KIND_NOT_ALLOWED"
    pending = await make_member_key("CLINIC", "Pending Clinic – TEST ONLY")
    await lab_list(client, pending, expect=403, **params)
    phr = await approved_app(make_member_key, owner_conn, "PHR", "Family App – TEST ONLY")
    await lab_list(client, phr, **params)
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR App – TEST ONLY")
    assert (await lab_list(client, ehr, expect=403, **params))["detail"]["code"] == "CLINIC_REQUIRED"
    assert (await lab_list(client, ehr, expect=403, clinic_id=str(clinic.member_id), **params))["detail"][
        "code"] == "APP_NOT_AUTHORISED"
    await authorise(owner_conn, clinic.member_id, ehr.member_id)
    await lab_list(client, ehr, clinic_id=str(clinic.member_id), **params)
    other_clinic = await approved_clinic(make_member_key, owner_conn, "Other Clinic – TEST ONLY")
    assert (await lab_list(client, clinic, expect=403, clinic_id=str(other_clinic.member_id), **params))["detail"][
        "code"] == "NOT_YOUR_CLINIC"
    await lab_list(client, OP(operator_key), **params)
    assert (await client.get("/api/v1/lab-list", params=params)).status_code == 401
