"""Public catalogue routes (/api/v1/catalogue/*). Later tasks add labs' prices, the lab list and the shortlist.
Literal routes are declared before parameterised ones."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from app.auth.deps import Caller, MemberOnboardingCaller, require_caller, write_roles
from app.catalogue import lab_list as ll
from app.catalogue import offers, service
from app.catalogue.schemas import (
    CataloguePage,
    CatalogueTestOut,
    LabCode,
    LabListOut,
    LabTestBulk,
    LabTestBulkResult,
    LabTestOut,
    LabTestPage,
    LabTestSet,
    ShortlistAdd,
    ShortlistEntryOut,
    ShortlistItem,
    ShortlistPage,
    ShortlistRemoved,
)
from app.db import DbSession
from app.idempotency import IdempotencyDep
from app.india import LATITUDE_RANGE, LONGITUDE_RANGE

router = APIRouter(prefix="/api/v1", tags=["catalogue"])

#: Any authenticated caller that is not REJECTED: members (PENDING too — a lab completing its profile picks its
#: tests from here, R-02) and the operator. The catalogue holds no member or patient data.
AnyCaller = Annotated[Caller, Depends(require_caller)]


@router.get("/catalogue/tests", response_model=CataloguePage)
async def list_catalogue(_: AnyCaller, db: DbSession, include_retired: bool = False):
    items = await service.list_tests(db, include_retired=include_retired)
    return CataloguePage(items=items, total=len(items))


@router.get("/catalogue/tests/{code}", response_model=CatalogueTestOut)
async def get_catalogue_test(code: str, _: AnyCaller, db: DbSession):
    return await service.test_out(db, await service.get_test(db, code))


# ---------------------------------------------------------------- the lab's own tests and prices (task 2)
# MemberOnboardingCaller: a PENDING lab picks its tests while completing its profile (R-02); a SUSPENDED lab still
# reads and maintains its own list (R-01). Writes are admin-only for sessions (app-wide guard: LAB_ADMIN or the
# lab's key; LAB_STAFF read only). Literal routes before /{code}.


@router.get("/members/me/tests", response_model=LabTestPage)
async def my_tests(caller: MemberOnboardingCaller, db: DbSession, lab_code: LabCode | None = Query(default=None)):
    offers.require_lab(caller)
    items = await offers.list_offers(db, caller.member_id, lab_code)
    return LabTestPage(items=items, total=len(items))


@router.post("/members/me/tests/bulk", response_model=LabTestBulkResult)
async def bulk_set_my_tests(body: LabTestBulk, caller: MemberOnboardingCaller, db: DbSession, idem: IdempotencyDep):
    """For labs with their own software: the whole (or part of the) price list in one call, all or nothing."""
    offers.require_lab(caller)
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    codes = [item.code for item in body.items]
    if len(codes) != len(set(codes)):
        from app.errors import ApiError
        raise ApiError(422, "DUPLICATE_CODE", "Each test may appear once", "items")
    tests = await offers.resolve_tests(db, codes, unknown_status=422)
    outcome = await offers.apply(db, caller, [offers.Change(tests[i.code], i.price_paise, i.lab_code)
                                              for i in body.items], withdraw_missing=body.withdraw_missing)
    result = LabTestBulkResult(created=outcome.created, updated=outcome.updated, unchanged=outcome.unchanged,
                               withdrawn=outcome.withdrawn, reinstated=outcome.reinstated, items=outcome.items)
    return await idem.finish(200, result)


@router.put("/members/me/tests/{code}", response_model=LabTestOut)
async def set_my_test(code: str, body: LabTestSet, caller: MemberOnboardingCaller, db: DbSession):
    """Offer a test at this price (or change it, or offer it again after withdrawing). PUT: idempotent."""
    offers.require_lab(caller)
    test = (await offers.resolve_tests(db, [code], unknown_status=404))[code]
    outcome = await offers.apply(db, caller, [offers.Change(test, body.price_paise, body.lab_code)])
    return outcome.items[0]


@router.post("/members/me/tests/{code}/withdraw", response_model=LabTestOut)
async def withdraw_my_test(code: str, caller: MemberOnboardingCaller, db: DbSession):
    offers.require_lab(caller)
    from app.catalogue.models import LabTestOffer
    from app.errors import ApiError
    test = await service.get_test(db, code)
    await offers.apply(db, caller, [], withdraw=[test])
    offer = (await db.execute(select(LabTestOffer).where(LabTestOffer.lab_member_id == caller.member_id,
                                                         LabTestOffer.test_id == test.id))).scalar_one_or_none()
    if offer is None:
        raise ApiError(404, "NOT_OFFERED", "You do not offer this test", "code")
    return offers.offer_out(offer, test)


# ---------------------------------------------------------------- the lab list (task 4)


@router.get("/lab-list", response_model=LabListOut)
async def lab_list(caller: AnyCaller, db: DbSession,
                   tests: str = Query(max_length=500, description="Comma-separated catalogue codes; ALL required"),
                   pincode: str | None = Query(default=None, pattern=r"^[1-9][0-9]{5}$"),
                   lat: float | None = Query(default=None, ge=LATITUDE_RANGE[0], le=LATITUDE_RANGE[1]),
                   lon: float | None = Query(default=None, ge=LONGITUDE_RANGE[0], le=LONGITUDE_RANGE[1]),
                   sort: Literal["distance", "price"] = "distance",
                   radius_km: float = Query(default=ll.DEFAULT_RADIUS_KM, gt=0, le=ll.MAX_RADIUS_KM),
                   limit: int = Query(default=20, ge=1, le=ll.MAX_LIMIT),
                   offset: int = Query(default=0, ge=0),
                   clinic_id: uuid.UUID | None = None, doctor_id: uuid.UUID | None = None):
    """Labs that can receive an order RIGHT NOW and offer EVERY requested test, near the patient. Ordered by distance
    (default) or total price — nothing else moves a lab (design §5)."""
    from app.catalogue.access import list_context
    from app.catalogue.geo import pincode_point
    from app.errors import ApiError
    context = await list_context(db, caller, clinic_id)
    codes = ll.parse_codes(tests)
    ll.check_page(limit, offset)
    if pincode is not None and (lat is not None or lon is not None):
        raise ApiError(422, "ONE_LOCATION_ONLY", "Send a pincode or coordinates, not both", "pincode")
    if pincode is not None:
        point = await pincode_point(db, pincode)
        if point is None:
            raise ApiError(422, "PINCODE_UNKNOWN", "This pincode has no location yet; share a location instead",
                           "pincode")
    elif lat is not None and lon is not None:
        point = (lat, lon)
    else:
        raise ApiError(422, "LOCATION_REQUIRED", "Send the patient's pincode, or lat and lon", "pincode")
    resolved = await ll.resolve_codes(db, codes)
    query = ll.ListQuery(test_ids=tuple(t.id for t in resolved), codes=tuple(codes), latitude=point[0],
                         longitude=point[1], sort=sort, radius_km=radius_km, limit=limit, offset=offset)
    shortlisted = await shortlist_marks(db, caller, context, doctor_id)
    items, total = await ll.run(db, query, shortlisted=shortlisted)
    return LabListOut(items=items, total=total, limit=limit, offset=offset, sort=sort, radius_km=radius_km,
                      tests=codes)


async def shortlist_marks(db, caller, context, doctor_id: uuid.UUID | None) -> set[uuid.UUID] | None:
    """The lab ids on the asking doctor's shortlist, or None when no doctor is involved. Applied AFTER ordering: a mark
    never moves an entry.

    ★ ONE GATE (automated commit review, 2026-11-25): naming a doctor goes through ``shortlist.resolve_doctor`` —
      the same rule as reading the shortlist itself. A linked doctor naming anyone but themselves → 403
      NOT_YOUR_DOCTOR_RECORD; staff, admins and the clinic's key only within their own clinic; an EHR/EMR app only
      for a clinic that authorised it; a family app and the operator never. Without ``doctor_id``, a signed-in
      doctor sees their own marks; everyone else sees none."""
    from app.catalogue import shortlist
    from app.members.models import MemberKind
    from app.members.service import doctor_for_caller
    if doctor_id is None:
        if caller.user_id is None or caller.member_kind != MemberKind.CLINIC:
            return None
        own = await doctor_for_caller(db, caller)
        if own is None:
            return None
        ref = shortlist.DoctorRef(caller.member_id, own.id)
    else:
        ref = await shortlist.resolve_doctor(db, caller, doctor_id=doctor_id, clinic_id=context.clinic_id,
                                             for_write=False)
    return {e.lab_member_id for e in await shortlist.active_entries(db, ref)}


# ---------------------------------------------------------------- the doctor's shortlist (task 5)
# Writes are the doctor's: DOCTOR sessions are opened explicitly; a CLINIC_ADMIN passes the app-wide guard but must be
# a self-linked doctor (shortlist.resolve_doctor); CLINIC_STAFF is refused by the guard.


@router.get("/lab-shortlist", response_model=ShortlistPage)
async def my_shortlist(caller: AnyCaller, db: DbSession, doctor_id: uuid.UUID | None = None,
                       clinic_id: uuid.UUID | None = None):
    from app.catalogue import shortlist
    from app.members.eligibility import lab_can_receive, priced_test_count
    from app.members.models import Member
    ref = await shortlist.resolve_doctor(db, caller, doctor_id=doctor_id, clinic_id=clinic_id, for_write=False)
    items = []
    for entry in await shortlist.active_entries(db, ref):
        lab = await db.get(Member, entry.lab_member_id)
        ok = lab_can_receive(lab, priced_tests=await priced_test_count(db, lab.id)).ok
        items.append(ShortlistItem(id=entry.id, lab_id=lab.id, doctor_id=entry.doctor_id,
                                   clinic_id=entry.clinic_member_id, added_at=entry.added_at, name=lab.legal_name,
                                   can_receive_orders=ok))
    return ShortlistPage(items=items)


@router.post("/lab-shortlist", status_code=201, response_model=ShortlistEntryOut)
@write_roles("DOCTOR")
async def add_to_shortlist(body: ShortlistAdd, caller: AnyCaller, db: DbSession, idem: IdempotencyDep):
    from app.catalogue import shortlist
    ref = await shortlist.resolve_doctor(db, caller, doctor_id=body.doctor_id, clinic_id=body.clinic_id,
                                         for_write=True)
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    entry = await shortlist.add(db, caller, ref, body.lab_id)
    return await idem.finish(201, ShortlistEntryOut(id=entry.id, lab_id=entry.lab_member_id, doctor_id=entry.doctor_id,
                                                    clinic_id=entry.clinic_member_id, added_at=entry.added_at))


@router.post("/lab-shortlist/{lab_id}/remove", response_model=ShortlistRemoved)
@write_roles("DOCTOR")
async def remove_from_shortlist(lab_id: uuid.UUID, caller: AnyCaller, db: DbSession,
                                doctor_id: uuid.UUID | None = None, clinic_id: uuid.UUID | None = None):
    from app.catalogue import shortlist
    ref = await shortlist.resolve_doctor(db, caller, doctor_id=doctor_id, clinic_id=clinic_id, for_write=True)
    return ShortlistRemoved(lab_id=lab_id, removed=await shortlist.remove(db, caller, ref, lab_id))
