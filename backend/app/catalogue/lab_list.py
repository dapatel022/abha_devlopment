"""THE lab list (design §5) — the one place where labs are put in order.

★ NEUTRALITY IN CODE. A lab's position depends on exactly three things the design allows:
    where it is (distance from the patient), what it charges (total of its own prices for the requested tests),
    and which tests it offers (it must offer every one, or it is not in the list at all).
  ORDER BY is built ONLY from: the rounded distance, the total price, and a neutral tie-break
  ``md5(lab id || ':' || query fingerprint)`` — deterministic for the same query (stable pages), different between
  queries, and nothing a lab can set, buy or earn. Not plan, not volume, not who nominated it, not who owns a clinic,
  not when it joined, not its name. ``tests/test_neutrality.py`` proves it over generated labs and fails when a new
  member attribute appears without a neutrality decision.
★ PRESENCE is decided by ``members.eligibility.lab_can_receive_clause()`` (computed now, never a stored flag: approved,
  contact confirmed, accepting orders, not suspended, no re-verification pending, at least one priced test) plus
  "offers every requested test" plus "within the radius".
★ A doctor's shortlist only MARKS entries (``doctor_shortlisted``); it is applied after ordering and can never move one.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Numeric, String, cast, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalogue.geo import haversine_sql
from app.catalogue.models import CODE_PATTERN, CatalogueTest, LabTestOffer
from app.catalogue.schemas import rupees
from app.errors import ApiError
from app.members.eligibility import lab_can_receive_clause
from app.members.models import Member

MAX_TESTS = 20
MAX_RESULTS = 200       # offset + limit never goes deeper than this
MAX_LIMIT = 50
DEFAULT_RADIUS_KM = 25.0
MAX_RADIUS_KM = 100.0

Sort = Literal["distance", "price"]


@dataclass(frozen=True)
class ListQuery:
    test_ids: tuple[uuid.UUID, ...]
    codes: tuple[str, ...]
    latitude: float
    longitude: float
    sort: Sort
    radius_km: float
    limit: int
    offset: int
    #: Finding the lab the patient named (mode ①): a case-insensitive substring of the name. It only FILTERS; it is
    #: deliberately NOT part of the fingerprint, so filtering can never reorder labs that tie (review round 1, I-2).
    name: str | None = None
    #: The pincode's point is approximate (a placeholder shared by several pincodes). Not part of the fingerprint.
    location_approximate: bool = False

    @property
    def fingerprint(self) -> str:
        """Same query → same tie-break; a different query → a different one (no lab holds a fixed rank)."""
        raw = json.dumps({"tests": sorted(self.codes), "lat": round(self.latitude, 6),
                          "lon": round(self.longitude, 6)}, sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()[:32]


def parse_codes(raw: str) -> list[str]:
    import re
    codes = list(dict.fromkeys(c.strip() for c in raw.split(",") if c.strip()))
    if not codes:
        raise ApiError(422, "TESTS_REQUIRED", "Name at least one catalogue test code", "tests")
    if len(codes) > MAX_TESTS:
        raise ApiError(422, "TOO_MANY_TESTS", f"At most {MAX_TESTS} tests per list", "tests")
    if any(not re.fullmatch(CODE_PATTERN, c) for c in codes):
        raise ApiError(422, "TEST_UNKNOWN", "A code is not in the network catalogue", "tests")
    return codes


async def resolve_codes(db: AsyncSession, codes: list[str]) -> list[CatalogueTest]:
    from app.catalogue.service import components_by_panel
    rows = {t.code: t for t in (await db.execute(select(CatalogueTest).where(CatalogueTest.code.in_(codes)))).scalars()}
    for code in codes:
        if code not in rows:
            raise ApiError(422, "TEST_UNKNOWN", "A code is not in the network catalogue", "tests")
        if rows[code].retired_at is not None:
            raise ApiError(422, "TEST_RETIRED", "A test has been retired from the catalogue", "tests")
    panels = [t.id for t in rows.values() if t.is_panel]
    if panels:
        contents = await components_by_panel(db, panels)
        inside = {c for components in contents.values() for c in components}
        if inside & set(codes):
            # e.g. CBC + HB: the panel already contains it; the total would count it twice (review round 1).
            raise ApiError(422, "COMPONENT_IN_PANEL", "A requested test is already part of a requested panel",
                           "tests")
        seen: set[str] = set()
        for components in contents.values():
            if seen & set(components):
                # e.g. KFT + ELECTROLYTES both contain NA, K, CL: the patient would pay twice (review round 2).
                raise ApiError(422, "PANELS_OVERLAP", "Two requested panels contain the same test; ask for one",
                               "tests")
            seen |= set(components)
    return [rows[c] for c in codes]


NAME_MIN, NAME_MAX = 2, 100
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


async def build_query(db: AsyncSession, *, tests: str, pincode: str | None, lat: float | None, lon: float | None,
                      sort: Sort, radius_km: float, limit: int, offset: int, name: str | None = None) -> ListQuery:
    """THE one place the list's inputs are checked (codes, page depth, location, name) — the API route and plan 04's
    patient link page both build their query here (review round 1, I-2)."""
    from app.catalogue.geo import pincode_location
    codes = parse_codes(tests)
    check_page(limit, offset)
    if name is not None:
        if _CONTROL.search(name):
            # NUL reaches PostgreSQL as a 500; other control characters have no place in a name (review round 2).
            raise ApiError(422, "CONTROL_CHARACTERS", "The name may not contain control characters", "name")
        name = name.strip()
        if not NAME_MIN <= len(name) <= NAME_MAX:
            raise ApiError(422, "NAME_TOO_SHORT", f"Search by at least {NAME_MIN} characters of the lab's name", "name")
    if pincode is not None and (lat is not None or lon is not None):
        raise ApiError(422, "ONE_LOCATION_ONLY", "Send a pincode or coordinates, not both", "pincode")
    approximate = False
    if pincode is not None:
        located = await pincode_location(db, pincode)
        point = located[:2] if located else None
        approximate = bool(located and located[2])
        if point is None:
            raise ApiError(422, "PINCODE_UNKNOWN", "This pincode has no location yet; share a location instead",
                           "pincode")
    elif lat is not None and lon is not None:
        point = (lat, lon)
    else:
        raise ApiError(422, "LOCATION_REQUIRED", "Send the patient's pincode, or lat and lon", "pincode")
    resolved = await resolve_codes(db, codes)
    return ListQuery(test_ids=tuple(t.id for t in resolved), codes=tuple(codes), latitude=point[0],
                     longitude=point[1], sort=sort, radius_km=radius_km, limit=limit, offset=offset, name=name,
                     location_approximate=approximate)


def _like_literal(value: str) -> str:
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def check_page(limit: int, offset: int) -> None:
    if offset + limit > MAX_RESULTS:
        raise ApiError(422, "PAGE_TOO_DEEP", f"The list shows at most the first {MAX_RESULTS} labs", "offset")


def _statement(q: ListQuery):
    """Returns ``(base, distance, total, tiebreak)``; ``base`` selects the present labs (no order)."""
    wanted = len(q.test_ids)
    offers = (select(LabTestOffer.lab_member_id.label("lab_id"),
                     func.sum(LabTestOffer.price_paise).label("total_paise"))
              .where(LabTestOffer.test_id.in_(q.test_ids), LabTestOffer.withdrawn_at.is_(None))
              .group_by(LabTestOffer.lab_member_id)
              .having(func.count(func.distinct(LabTestOffer.test_id)) == wanted)
              .subquery("offers"))
    distance = haversine_sql(Member.latitude, Member.longitude, q.latitude, q.longitude)
    tiebreak = func.md5(cast(Member.id, String) + literal(":" + q.fingerprint, String))
    #: Shown AND compared as the same SQL value (review round 1: the shown value was rounded again in Python).
    shown = func.round(cast(distance, Numeric), 1)
    base = (select(Member.id, Member.legal_name, Member.address_line1, Member.address_line2, Member.city,
                   Member.pincode, Member.opening_hours, Member.nabl_verified_at,
                   offers.c.total_paise, shown.label("distance_km"))
            .join(offers, offers.c.lab_id == Member.id)
            .where(lab_can_receive_clause(), Member.latitude.is_not(None), Member.longitude.is_not(None),
                   distance <= q.radius_km))
    if q.name:
        base = base.where(Member.legal_name.ilike(_like_literal(q.name), escape="\\"))
    return base, shown, offers.c.total_paise, tiebreak


def order_by(q: ListQuery, shown_distance, total, tiebreak) -> list:
    """★ THE ONLY ORDER. Distance is compared as shown (0.1 km); then price; then the neutral tie-break."""
    if q.sort == "price":
        return [total.asc(), shown_distance.asc(), tiebreak.asc()]
    return [shown_distance.asc(), total.asc(), tiebreak.asc()]


def ordered_statement(q: ListQuery):
    base, distance, total, tiebreak = _statement(q)
    return base.order_by(*order_by(q, distance, total, tiebreak)).limit(q.limit).offset(q.offset)


async def run(db: AsyncSession, q: ListQuery, *, shortlisted: set[uuid.UUID] | None = None) -> tuple[list[dict], int]:
    base, *_ = _statement(q)
    total = (await db.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
    rows = (await db.execute(ordered_statement(q))).all()
    lab_ids = [r.id for r in rows]
    prices: dict[uuid.UUID, list[dict]] = {lab_id: [] for lab_id in lab_ids}
    if lab_ids:
        for lab_id, code, paise in (await db.execute(
                select(LabTestOffer.lab_member_id, CatalogueTest.code, LabTestOffer.price_paise)
                .join(CatalogueTest, CatalogueTest.id == LabTestOffer.test_id)
                .where(LabTestOffer.lab_member_id.in_(lab_ids), LabTestOffer.test_id.in_(q.test_ids),
                       LabTestOffer.withdrawn_at.is_(None))
                .order_by(CatalogueTest.code))).all():
            prices[lab_id].append({"code": code, "price_paise": paise, "price_rupees": rupees(paise)})
    items = []
    for r in rows:
        items.append({
            "lab_id": r.id, "name": r.legal_name,
            "address": {"line1": r.address_line1, "line2": r.address_line2, "city": r.city, "pincode": r.pincode},
            "distance_km": float(r.distance_km), "total_price_paise": int(r.total_paise),
            "total_price_rupees": rupees(int(r.total_paise)), "prices": prices[r.id],
            # "Accredited" only from the operator's check, never from the number the lab typed (carry-forward).
            "accredited": r.nabl_verified_at is not None,
            "opening_hours": r.opening_hours or [],
            "doctor_shortlisted": (r.id in shortlisted) if shortlisted is not None else None,
        })
    return items, total
