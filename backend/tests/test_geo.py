"""Plan 03 task 3: pincode centroids (India Post directory) and great-circle distance."""

import csv
from pathlib import Path

import pytest
from sqlalchemy import select, text

from app.catalogue import geo

SEED_CSV = Path(__file__).resolve().parents[1] / "app" / "catalogue" / "data" / "pincode_offices_seed.csv"


@pytest.mark.parametrize("a, b, radius, expected_km, tolerance", [
    # Rosetta Code "Haversine formula" reference (Nashville BNA → Los Angeles LAX, R = 6372.8 km).
    ((36.12, -86.67), (33.94, -118.40), 6372.8, 2887.2599506, 1e-6),
    # Great-circle distances between city centres as commonly published (≈ 1,148 km, 290 km, 1,304 km).
    ((28.6139, 77.2090), (19.0760, 72.8777), geo.EARTH_RADIUS_KM, 1148.0, 0.005),
    ((12.9716, 77.5946), (13.0827, 80.2707), geo.EARTH_RADIUS_KM, 290.0, 0.005),
    ((22.5726, 88.3639), (28.6139, 77.2090), geo.EARTH_RADIUS_KM, 1304.0, 0.005),
])
def test_haversine_known_pairs(a, b, radius, expected_km, tolerance):
    got = geo.haversine_km(a[0], a[1], b[0], b[1], radius=radius)
    if tolerance < 1e-3:
        assert got == pytest.approx(expected_km, abs=tolerance)
    else:
        assert got == pytest.approx(expected_km, rel=tolerance)


def test_haversine_edges():
    assert geo.haversine_km(12.9, 77.6, 12.9, 77.6) == 0.0
    assert geo.haversine_km(0, 0, 0, 180) == pytest.approx(geo.EARTH_RADIUS_KM * 3.141592653589793, rel=1e-9)


async def test_sql_and_python_agree(db_session):
    pairs = [((28.6139, 77.2090), (19.0760, 72.8777)), ((12.9716, 77.5946), (13.0827, 80.2707)),
             ((12.927111, 77.626605), (12.927111, 77.626605)), ((12.927111, 77.626605), (12.84007, 77.663545))]
    for (lat1, lon1), (lat2, lon2) in pairs:
        sql = (await db_session.execute(select(geo.haversine_sql(lat1, lon1, lat2, lon2)))).scalar_one()
        assert sql == pytest.approx(geo.haversine_km(lat1, lon1, lat2, lon2), abs=1e-6)


def test_outlier_offices_are_discarded():
    rows = [
        {"pincode": "560008", "district": "BENGALURU URBAN", "statename": "KARNATAKA", "latitude": "12.9685",
         "longitude": "77.6426"},
        # ~100 km away: a typing mistake in the directory (seen in the real data).
        {"pincode": "560008", "district": "BENGALURU URBAN", "statename": "KARNATAKA", "latitude": "12.1656",
         "longitude": "77.1068"},
        {"pincode": "560034", "district": "BENGALURU URBAN", "statename": "KARNATAKA", "latitude": "12.9271",
         "longitude": "77.6266"},
        {"pincode": "560066", "district": "BENGALURU URBAN", "statename": "KARNATAKA", "latitude": "12.9775",
         "longitude": "77.7408"},
        {"pincode": "560099", "district": "BENGALURU URBAN", "statename": "KARNATAKA", "latitude": "NA",
         "longitude": "NA"},
        {"pincode": "560098", "district": "BENGALURU URBAN", "statename": "KARNATAKA", "latitude": "51.5",
         "longitude": "-0.12"},  # outside India
    ]
    centroids = geo.centroids_from_offices(rows)
    assert set(centroids) == {"560008", "560034", "560066"}
    c = centroids["560008"]
    assert (round(c.latitude, 4), round(c.longitude, 4), c.offices) == (12.9685, 77.6426, 1)


def test_seed_centroids_come_from_the_committed_rows():
    with SEED_CSV.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) >= 80 and {"pincode", "officename", "district", "statename", "latitude", "longitude"} <= set(
        rows[0])
    centroids = geo.centroids_from_offices(rows)
    # Real Department of Posts rows: Koramangala, Whitefield, Delhi GPO area, Mumbai GPO area, Chennai GPO area.
    expected = {"560034": (12.93, 77.63), "560066": (12.98, 77.74), "110001": (28.62, 77.21),
                "400001": (18.94, 72.84), "600001": (13.09, 80.28)}
    for pin, (lat, lon) in expected.items():
        got = centroids[pin]
        assert (round(got[0], 2), round(got[1], 2)) == (lat, lon), pin


async def test_loader_is_idempotent(owner_conn):
    from app.audit.service import Actor
    from app.db import SessionLocal
    async with SessionLocal() as s:
        first = await geo.load_pincodes(s, Actor("CLI", "ops:test"), geo.read_offices_csv(SEED_CSV), source="DOP")
        await s.commit()
    async with SessionLocal() as s:
        second = await geo.load_pincodes(s, Actor("CLI", "ops:test"), geo.read_offices_csv(SEED_CSV), source="DOP")
        await s.commit()
    assert first["created"] == second["unchanged"] > 15 and second["created"] == second["updated"] == 0
    row = (await owner_conn.execute(text(
        "SELECT latitude, longitude, office_count, source FROM pincode_centroids WHERE pincode = '560034'"))).one()
    assert (round(float(row.latitude), 2), round(float(row.longitude), 2), row.source) == (12.93, 77.63, "DOP")
    assert (await owner_conn.execute(text(
        "SELECT has_table_privilege('network_app', 'pincode_centroids', 'DELETE')"))).scalar_one() is False
    audit = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'pincodes.loaded' ORDER BY occurred_at"))).scalars().all()
    assert [a["created"] for a in audit] == [first["created"], 0]


async def test_cli_loads_the_seed_pincodes(owner_conn):
    import os
    import subprocess
    import sys
    backend = Path(__file__).resolve().parents[1]
    r = subprocess.run([sys.executable, "-m", "app.cli", "load-pincodes", "--actor", "ops:test"], cwd=str(backend),
                       capture_output=True, text=True, env={**os.environ})
    assert r.returncode == 0, r.stderr
    assert (await owner_conn.execute(text("SELECT count(*) FROM pincode_centroids"))).scalar_one() > 15
