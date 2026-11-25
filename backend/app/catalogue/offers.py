"""Labs' tests and prices (design §6): which catalogue tests a lab offers, at what price, under which of its own
codes. Every change is scoped to the caller's own member (from the key or the session), never a request field.

★ One lock order: the lab's MEMBER row first, then its offers (same order as every other member write).
★ Offers are withdrawn, never deleted; a withdrawn offer is reinstated by pricing the test again.
★ A lab code is unique among a lab's ACTIVE offers. The final mapping is checked before anything is written, and
  changed codes are cleared first so that a swap inside one request never trips the unique index; a concurrent
  request that wins the index anyway gets 409 (savepoint), never a 500.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import record_for
from app.catalogue.models import CatalogueTest, LabTestOffer
from app.catalogue.schemas import LabTestOut, rupees
from app.errors import ApiError
from app.members.models import MemberKind
from app.members.service import get_member


def require_lab(caller: Any) -> None:
    if caller.member_kind != MemberKind.LAB:
        raise ApiError(403, "LAB_ONLY", "Only a lab offers tests and prices", None)


def _lab_code_taken() -> ApiError:
    return ApiError(409, "LAB_CODE_TAKEN", "This lab code is already used for another of your tests", "lab_code")


def offer_out(offer: LabTestOffer, test: CatalogueTest) -> LabTestOut:
    return LabTestOut(code=test.code, name=test.name, is_panel=test.is_panel, specimen=test.specimen,
                      price_paise=offer.price_paise, price_rupees=rupees(offer.price_paise), lab_code=offer.lab_code,
                      active=offer.withdrawn_at is None, test_retired=test.retired_at is not None,
                      updated_at=offer.updated_at)


async def list_offers(db: AsyncSession, member_id, lab_code: str | None = None) -> list[LabTestOut]:
    query = (select(LabTestOffer, CatalogueTest).join(CatalogueTest, CatalogueTest.id == LabTestOffer.test_id)
             .where(LabTestOffer.lab_member_id == member_id).order_by(CatalogueTest.code))
    if lab_code is not None:
        # A lab code is unique among ACTIVE offers only; a withdrawn offer may still carry an old code (round 1).
        query = query.where(LabTestOffer.lab_code == lab_code, LabTestOffer.withdrawn_at.is_(None))
    return [offer_out(o, t) for o, t in (await db.execute(query)).all()]


@dataclass
class Change:
    test: CatalogueTest
    price_paise: int
    lab_code: str | None


@dataclass
class Outcome:
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    withdrawn: int = 0
    reinstated: int = 0
    items: list[LabTestOut] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.created or self.updated or self.withdrawn or self.reinstated)


async def resolve_tests(db: AsyncSession, codes: list[str], *, unknown_status: int) -> dict[str, CatalogueTest]:
    rows = {t.code: t for t in (await db.execute(select(CatalogueTest).where(CatalogueTest.code.in_(codes)))).scalars()}
    for code in codes:
        test = rows.get(code)
        if test is None:
            if unknown_status == 404:
                raise ApiError(404, "TEST_NOT_FOUND", "No catalogue test with this code", "code")
            raise ApiError(422, "TEST_UNKNOWN", "A code is not in the network catalogue", "items")
        if test.retired_at is not None:
            raise ApiError(422, "TEST_RETIRED", "This test has been retired from the catalogue", "code")
    return rows


async def apply(db: AsyncSession, caller: Any, changes: list[Change], *, withdraw_missing: bool = False,
                withdraw: list[CatalogueTest] = ()) -> Outcome:
    member = await get_member(db, caller.member_id, for_update=True)  # lock order: member first
    existing = {o.test_id: o for o in (await db.execute(
        select(LabTestOffer).where(LabTestOffer.lab_member_id == member.id).with_for_update())).scalars()}
    targets = {c.test.id for c in changes}
    to_withdraw = {t.id for t in withdraw}
    if withdraw_missing:
        to_withdraw |= {tid for tid, o in existing.items() if o.withdrawn_at is None and tid not in targets}
    # The final lab-code mapping of ACTIVE offers, checked before anything is written.
    final: dict[str, object] = {}
    for tid, offer in existing.items():
        if offer.withdrawn_at is None and tid not in targets and tid not in to_withdraw and offer.lab_code:
            final[offer.lab_code] = tid
    for change in changes:
        if change.lab_code:
            if change.lab_code in final:
                raise _lab_code_taken()
            final[change.lab_code] = change.test.id
    out = Outcome()
    now = datetime.now(timezone.utc)
    try:
        async with db.begin_nested():
            original_codes = {tid: o.lab_code for tid, o in existing.items()}
            # Clear codes that move, so a swap never collides mid-flush.
            for change in changes:
                offer = existing.get(change.test.id)
                if offer is not None and offer.lab_code and offer.lab_code != change.lab_code:
                    offer.lab_code = None
            await db.flush()
            for tid in to_withdraw:
                offer = existing.get(tid)
                if offer is not None and offer.withdrawn_at is None:
                    offer.withdrawn_at = now
                    out.withdrawn += 1
            for change in changes:
                offer = existing.get(change.test.id)
                if offer is None:
                    offer = LabTestOffer(lab_member_id=member.id, test_id=change.test.id,
                                         price_paise=change.price_paise, lab_code=change.lab_code)
                    db.add(offer)
                    existing[change.test.id] = offer
                    out.created += 1
                elif offer.withdrawn_at is not None:
                    offer.withdrawn_at, offer.price_paise, offer.lab_code = None, change.price_paise, change.lab_code
                    out.reinstated += 1
                elif (offer.price_paise != change.price_paise
                      or original_codes.get(change.test.id) != change.lab_code):
                    offer.price_paise, offer.lab_code = change.price_paise, change.lab_code
                    out.updated += 1
                else:
                    out.unchanged += 1
            await db.flush()
    except IntegrityError:
        raise _lab_code_taken() from None
    if out.changed:
        await record_for(db, caller, action="lab_tests.updated", subject_type="member", subject_id=member.id,
                         member_id=member.id, detail={"created": out.created, "updated": out.updated,
                                                      "withdrawn": out.withdrawn, "reinstated": out.reinstated})
    if changes:
        fresh = {o.test_id: o for o in (await db.execute(
            select(LabTestOffer).where(LabTestOffer.lab_member_id == member.id,
                                       LabTestOffer.test_id.in_([c.test.id for c in changes]))
            .execution_options(populate_existing=True))).scalars()}
        out.items = [offer_out(fresh[c.test.id], c.test) for c in changes]
    return out
