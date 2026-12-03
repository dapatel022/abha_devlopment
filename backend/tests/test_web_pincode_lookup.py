"""Plan WEB task B5: ``GET /api/v1/public/pincodes/{pincode}`` — a lab's location from its pincode's centre (WD-8), the
SAME centroid the lab list uses; approximate, unknown and withdrawn pincodes refused. Each test names the mutation it
kills."""

from __future__ import annotations

from tests.test_lab_list import KORAMANGALA, TESTS, _three_labs, approved_clinic, lab_list, load_pincodes
from tests.test_plan03_round2 import _load, _office


async def lookup(client, pincode: str, expect: int = 200, headers=None):
    r = await client.get(f"/api/v1/public/pincodes/{pincode}", headers=headers or {})
    assert r.status_code == expect, r.text
    return r.json()


async def test_seed_pincode_returns_the_lab_lists_point(client, make_member_key, owner_conn):
    """The lab list from the pincode and from the looked-up point give every lab the same distance. *Kills:* a second
    centroid rule (e.g. the first office's point)."""
    from app.catalogue import geo
    from app.db import SessionLocal
    await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    point = await lookup(client, KORAMANGALA)
    async with SessionLocal() as s:
        lat, lon, approximate = await geo.pincode_location(s, KORAMANGALA)
    assert point == {"pincode": KORAMANGALA, "latitude": lat, "longitude": lon} and approximate is False
    by_pin = await lab_list(client, clinic, tests=TESTS, pincode=KORAMANGALA)
    by_point = await lab_list(client, clinic, tests=TESTS, lat=point["latitude"], lon=point["longitude"])
    assert [(i["lab_id"], i["distance_km"]) for i in by_pin["items"]] == \
        [(i["lab_id"], i["distance_km"]) for i in by_point["items"]]
    assert len(by_pin["items"]) == 3


async def test_approximate_pincode_refused_for_a_lab_location(client):
    """Three pincodes sharing one office point are only approximate. *Kills:* returning the placeholder point."""
    await _load([_office("305002", 26.4499, 74.6399), _office("305003", 26.4499, 74.6399),
                 _office("305005", 26.4499, 74.6399)])
    body = await lookup(client, "305002", 422)
    assert body["detail"]["code"] == "PINCODE_APPROXIMATE" and body["detail"]["field"] == "pincode"
    assert "latitude" not in str(body)


async def test_unknown_and_withdrawn_pincodes_422(client, owner_conn):
    from sqlalchemy import text
    await load_pincodes()
    assert (await lookup(client, KORAMANGALA))["pincode"] == KORAMANGALA
    assert (await lookup(client, "999999", 422))["detail"]["code"] == "PINCODE_UNKNOWN"
    await owner_conn.execute(text("UPDATE pincode_centroids SET withdrawn_at = now() WHERE pincode = :p"),
                             {"p": KORAMANGALA})
    assert (await lookup(client, KORAMANGALA, 422))["detail"]["code"] == "PINCODE_UNKNOWN"


async def test_bad_shape_422(client):
    for bad in ("56003", "5600341", "060034", "abcdef", "56003x"):
        r = await client.get(f"/api/v1/public/pincodes/{bad}")
        assert r.status_code == 422, (bad, r.status_code)


async def test_no_credentials_needed(client, make_member_key):
    """Public: no key and no session; a key does not change the answer."""
    await load_pincodes()
    anonymous = await lookup(client, KORAMANGALA)
    key = await make_member_key("CLINIC")
    assert anonymous["pincode"] == KORAMANGALA and await lookup(client, KORAMANGALA, headers={"X-API-Key": key.raw}) \
        == anonymous
