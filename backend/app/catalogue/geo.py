"""Where a patient is, and how far a lab is (design §5, §13: "how distance is computed" is the builder's call).

★ RULING (plan 03): straight-line great-circle distance (haversine, mean Earth radius 6371.0088 km), computed IN SQL
  so the database sorts and pages the list. Road distance would need a routing service (and a map provider's data
  and terms); the straight line is neutral, reproducible and the same for every lab.
★ A patient gives either coordinates (shared location) or a pincode. A pincode becomes a point through
  ``pincode_centroids``, built from the Department of Posts' "All India Pincode Directory" (data.gov.in, Government
  Open Data Licence – India): per pincode, the MEDIAN latitude and longitude of its post offices, after discarding
  offices more than 25 km from the median of their district (the directory has typing mistakes — offices placed
  ~100 km away, or at round numbers like 22.0, 77.0). A pincode with no usable office has no centroid: the patient
  shares a location instead. Nothing here is invented: the committed seed is real directory rows.
★ ROUND 1 (review I-1): offices are judged against their OWN pincode, never their district (an average district is
  ~37 km across and Kutch ~300 km: a district filter dropped real pincodes):
    1. a row outside India's bounding box, or a point shared by offices of 3+ different pincodes (a placeholder), is
       not a location;
    2. a pincode with 3+ located offices drops those more than 15 km from its own median;
    3. a pincode with exactly 2 offices more than 15 km apart keeps the one nearer its district's median (one bad
       row never removes a pincode);
    4. the centroid is the median of what remains.
★ ROUND 2: a point shared by offices of 3+ pincodes is a placeholder: those ROWS are ignored, but a pincode known ONLY
  by such rows keeps that point as an APPROXIMATE centroid (flagged; the list says so) rather than vanishing.
  Known limit (NB-010): a pincode with 1 good and 2 bad offices that agree with each other keeps the bad pair.
★ LOADING NEVER LOSES DATA SILENTLY (coordinator ruling R2-1, supersedes plan-03 round-1 ruling "a file is the whole
  set"): a normal load only adds, updates and reinstates. Withdrawing pincodes missing from a file needs an explicit
  ``replace_all`` — never from the built-in seed — and is refused when the file yields no centroid, or when it would
  withdraw more than 10% of the currently active pincodes, unless ``force``. ``dry_run`` counts and changes nothing. A CSV without the
  required columns is an error, never an empty file.
★ ROUND 3: the guard counts WITHDRAWALS (more than 10% of the active pincodes → refused unless ``force``), not the file's
  size — a same-sized file for another region withdrew 2,000 of 2,019. The built-in seed loads CREATE-ONLY: it never
  moves, updates or reinstates a pincode a fuller load already placed.
"""

from __future__ import annotations

import csv
import math
import statistics
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple

from sqlalchemy import Float, cast, func, literal, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditService
from app.india import LATITUDE_RANGE, LONGITUDE_RANGE

EARTH_RADIUS_KM = 6371.0088  # IUGG mean radius
PINCODE_OUTLIER_KM = 15.0
REPLACE_MAX_WITHDRAW_SHARE = 0.1  # replace_all refuses to withdraw more than this share of the active pincodes
REQUIRED_COLUMNS = ("pincode", "statename", "latitude", "longitude")  # plus district or districtname


class PincodeFileError(ValueError):
    """The file is not the India Post directory format (its message names columns only, never values)."""


class PincodeLoadError(Exception):
    """A load that would lose data without an explicit decision."""


class Centroid(NamedTuple):
    latitude: float
    longitude: float
    offices: int
    #: Known only by a placeholder point shared with other pincodes: coarse (district-level) at best.
    approximate: bool = False
PLACEHOLDER_PINCODES = 3  # one exact point used by offices of this many pincodes is a placeholder
SEED_OFFICES_CSV = Path(__file__).resolve().parent / "data" / "pincode_offices_seed.csv"


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float, *, radius: float = EARTH_RADIUS_KM) -> float:
    p1, l1, p2, l2 = map(math.radians, (lat1, lon1, lat2, lon2))
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin((l2 - l1) / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(h)))


def _f(value: Any):
    """A column (cast to double precision) or a Python number (bound as a float literal)."""
    if isinstance(value, (int, float, Decimal)):
        return literal(float(value), Float)
    return cast(value, Float)


def haversine_sql(lat1: Any, lon1: Any, lat2: Any, lon2: Any):
    """The same formula as ``haversine_km``, as a SQL expression (double precision, km)."""
    p1, p2 = func.radians(_f(lat1)), func.radians(_f(lat2))
    dp, dl = func.radians(_f(lat2) - _f(lat1)), func.radians(_f(lon2) - _f(lon1))
    h = func.power(func.sin(dp / 2), 2) + func.cos(p1) * func.cos(p2) * func.power(func.sin(dl / 2), 2)
    return 2 * EARTH_RADIUS_KM * func.asin(func.least(literal(1.0, Float), func.sqrt(h)))


def _point(row: dict) -> tuple[float, float] | None:
    try:
        lat, lon = float(row.get("latitude", "")), float(row.get("longitude", ""))
    except (TypeError, ValueError):
        return None
    if not (LATITUDE_RANGE[0] <= lat <= LATITUDE_RANGE[1] and LONGITUDE_RANGE[0] <= lon <= LONGITUDE_RANGE[1]):
        return None
    return lat, lon


def centroids_from_offices(rows: list[dict]) -> dict[str, Centroid]:
    """``rows``: post office rows with pincode, district, statename, latitude, longitude (rules in the module
    docstring). Deterministic: the result never depends on row order."""
    valid = []
    for row in rows:
        pincode = str(row.get("pincode", "")).strip().split(".")[0]
        point = _point(row)
        if point is None or len(pincode) != 6 or not pincode.isdigit() or pincode[0] == "0":
            continue
        district = (str(row.get("statename", "")).strip().upper(), str(row.get("district", "")).strip().upper())
        valid.append((pincode, district, point))
    pins_at: dict[tuple[float, float], set[str]] = defaultdict(set)
    for pincode, _district, point in valid:
        pins_at[(round(point[0], 4), round(point[1], 4))].add(pincode)
    placeholders = {p for p, pins in pins_at.items() if len(pins) >= PLACEHOLDER_PINCODES}
    by_district: dict[tuple, list[tuple[float, float]]] = defaultdict(list)
    real: dict[str, list[tuple[tuple, tuple[float, float]]]] = defaultdict(list)
    shared: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for pincode, district, point in valid:
        if (round(point[0], 4), round(point[1], 4)) in placeholders:
            shared[pincode].append(point)
        else:
            by_district[district].append(point)
            real[pincode].append((district, point))
    out: dict[str, Centroid] = {}
    for pincode, offices in real.items():
        points = sorted(p for _d, p in offices)
        if len(points) >= 3:
            median = (statistics.median(p[0] for p in points), statistics.median(p[1] for p in points))
            points = [p for p in points if haversine_km(*p, *median) <= PINCODE_OUTLIER_KM] or points
        elif len(points) == 2 and haversine_km(*points[0], *points[1]) > PINCODE_OUTLIER_KM:
            district_points = by_district[offices[0][0]]
            centre = (statistics.median(p[0] for p in district_points),
                      statistics.median(p[1] for p in district_points))
            # Nearest to the district centre; an exact tie is broken by the point itself (never by row order).
            points = [min(points, key=lambda p: (round(haversine_km(*p, *centre), 6), p))]
        out[pincode] = Centroid(statistics.median(p[0] for p in points), statistics.median(p[1] for p in points),
                                len(points))
    for pincode, points in shared.items():
        if pincode not in out:  # known only by a placeholder point: keep it, flagged (round 2)
            point = sorted(points)[0]
            out[pincode] = Centroid(point[0], point[1], len(points), approximate=True)
    return out


def read_offices_csv(path: Path) -> list[dict]:
    """Reads the data.gov.in directory CSV (either published column naming) into normalised dicts. A file without the
    required columns raises ``PincodeFileError`` — it is never read as "no pincodes" (review round 2)."""
    with Path(path).open(newline="", encoding="utf-8-sig", errors="replace") as f:  # a BOM is tolerated (round 3)
        reader = csv.DictReader(f)
        header = {(h or "").strip().lower() for h in (reader.fieldnames or [])}
        missing = [c for c in REQUIRED_COLUMNS if c not in header]
        if not ({"district", "districtname"} & header):
            missing.append("district")
        if missing:
            raise PincodeFileError(f"not an India Post directory file: missing columns {', '.join(missing)}")
        out = []
        for raw in reader:
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items() if k}
            out.append({"pincode": row.get("pincode", ""), "district": row.get("district") or row.get("districtname", ""),
                        "statename": row.get("statename", ""), "latitude": row.get("latitude", ""),
                        "longitude": row.get("longitude", "")})
        return out


def _q(value: float) -> Decimal:
    return Decimal(str(round(value, 6))).quantize(Decimal("0.000001"))


async def load_pincodes(db: AsyncSession, actor: Any, rows: list[dict], *, source: str, replace_all: bool = False,
                        force: bool = False, dry_run: bool = False, create_only: bool = False) -> dict:
    """Add, update and reinstate pincodes from ``rows``. Only with ``replace_all`` are pincodes missing from the file
    withdrawn (never deleted) — refused for an empty result, or when it would withdraw more than 10% of the active pincodes unless ``force``.
    ``dry_run``: count and change nothing."""
    from app.catalogue.models import PincodeCentroid
    centroids = centroids_from_offices(rows)
    existing = {p.pincode: p for p in (await db.execute(select(PincodeCentroid))).scalars()}
    active = sum(1 for row in existing.values() if row.withdrawn_at is None)
    stale = sorted(p for p, row in existing.items() if p not in centroids and row.withdrawn_at is None) \
        if replace_all else []
    if replace_all:
        if not centroids:
            raise PincodeLoadError("the file gives no pincode location at all; nothing was changed")
        if len(stale) > REPLACE_MAX_WITHDRAW_SHARE * active and not force:
            raise PincodeLoadError(f"this would withdraw {len(stale)} of {active} active pincodes (more than "
                                   f"{int(REPLACE_MAX_WITHDRAW_SHARE * 100)}%). Check the file, or repeat with --force")
    if create_only and replace_all:
        raise PincodeLoadError("create-only and replace-all cannot be combined")
    writes = []
    created = updated = unchanged = reinstated = 0
    for pincode, c in sorted(centroids.items()):
        values = {"latitude": _q(c.latitude), "longitude": _q(c.longitude), "office_count": c.offices,
                  "source": source, "approximate": c.approximate}
        row = existing.get(pincode)
        if row is None:
            created += 1
        elif create_only:  # the seed never touches a pincode that is already known (round 3)
            unchanged += 1
            continue
        elif row.withdrawn_at is not None:
            reinstated += 1
        elif (row.latitude, row.longitude, row.office_count, row.source, row.approximate) == tuple(values.values()):
            unchanged += 1
            continue
        else:
            updated += 1
        writes.append((pincode, values))
    result = {"created": created, "updated": updated, "unchanged": unchanged, "reinstated": reinstated,
              "withdrawn": len(stale)}
    if dry_run:
        return {**result, "dry_run": True}
    for pincode, values in writes:
        await db.execute(insert(PincodeCentroid).values(pincode=pincode, **values).on_conflict_do_update(
            index_elements=[PincodeCentroid.pincode], set_={**values, "loaded_at": func.now(), "withdrawn_at": None}))
    if stale:
        await db.execute(update(PincodeCentroid).where(PincodeCentroid.pincode.in_(stale))
                         .values(withdrawn_at=func.now()))
    await AuditService(db).record(
        actor_key_id=getattr(actor, "key_id", None), actor_type=actor.actor_type,
        actor_user_id=getattr(actor, "actor_user_id", None), action="pincodes.loaded",
        subject_type="pincode_centroids", subject_id=source, detail=result)
    return {**result, "dry_run": False}


async def pincode_point(db: AsyncSession, pincode: str) -> tuple[float, float] | None:
    located = await pincode_location(db, pincode)
    return (located[0], located[1]) if located else None


async def pincode_location(db: AsyncSession, pincode: str) -> tuple[float, float, bool] | None:
    """``(lat, lon, approximate)`` of an active pincode, or None."""
    from app.catalogue.models import PincodeCentroid
    row = (await db.execute(select(PincodeCentroid.latitude, PincodeCentroid.longitude, PincodeCentroid.approximate)
                            .where(PincodeCentroid.pincode == pincode, PincodeCentroid.withdrawn_at.is_(None)))).first()
    return (float(row.latitude), float(row.longitude), bool(row.approximate)) if row else None
