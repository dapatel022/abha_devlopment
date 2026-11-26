"""Catalogue reads and the operator's add/retire. Labs' prices and the shortlist are added by later tasks."""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import actor_handle, record_for
from app.catalogue.models import CataloguePanelItem, CatalogueSource, CatalogueTest
from app.catalogue.schemas import CatalogueTestCreate, CatalogueTestOut
from app.errors import ApiError
from app.members.service import refuse_identifier


def _not_found(field: str = "code") -> ApiError:
    return ApiError(404, "TEST_NOT_FOUND", "No catalogue test with this code", field)


async def components_by_panel(db: AsyncSession, panel_ids: list[uuid.UUID] | None = None) -> dict[uuid.UUID, list[str]]:
    query = (select(CataloguePanelItem.panel_id, CatalogueTest.code)
             .join(CatalogueTest, CatalogueTest.id == CataloguePanelItem.test_id))
    if panel_ids is not None:
        query = query.where(CataloguePanelItem.panel_id.in_(panel_ids))
    out: dict[uuid.UUID, list[str]] = defaultdict(list)
    for panel_id, code in (await db.execute(query)).all():
        out[panel_id].append(code)
    return {k: sorted(v) for k, v in out.items()}


def to_out(test: CatalogueTest, components: list[str]) -> CatalogueTestOut:
    return CatalogueTestOut(id=test.id, code=test.code, name=test.name, specimen=test.specimen,
                            loinc_code=test.loinc_code, is_panel=test.is_panel, components=components,
                            retired=test.retired_at is not None, family_rule=test.family_rule)


async def list_tests(db: AsyncSession, *, include_retired: bool) -> list[CatalogueTestOut]:
    query = select(CatalogueTest).order_by(CatalogueTest.code)
    if not include_retired:
        query = query.where(CatalogueTest.retired_at.is_(None))
    tests = list((await db.execute(query)).scalars())
    components = await components_by_panel(db)
    return [to_out(t, components.get(t.id, [])) for t in tests]


async def get_test(db: AsyncSession, code: str, *, for_update: bool = False) -> CatalogueTest:
    query = select(CatalogueTest).where(CatalogueTest.code == code)
    if for_update:
        query = query.with_for_update()
    test = (await db.execute(query)).scalar_one_or_none()
    if test is None:
        raise _not_found()
    return test


async def test_out(db: AsyncSession, test: CatalogueTest) -> CatalogueTestOut:
    return to_out(test, (await components_by_panel(db, [test.id])).get(test.id, []))


async def add_test(db: AsyncSession, caller: Any, body: CatalogueTestCreate) -> CatalogueTest:
    refuse_identifier(body.name, "name")
    if (await db.execute(select(CatalogueTest.id).where(CatalogueTest.code == body.code))).first() is not None:
        raise ApiError(409, "CODE_TAKEN", "A catalogue entry with this code exists (codes are never reused)", "code")
    components: list[CatalogueTest] = []
    for code in dict.fromkeys(body.components or []):
        component = (await db.execute(select(CatalogueTest).where(CatalogueTest.code == code))).scalar_one_or_none()
        if component is None:
            raise ApiError(422, "COMPONENT_UNKNOWN", "A component is not in the catalogue", "components")
        if component.is_panel:
            raise ApiError(422, "COMPONENT_IS_PANEL", "A panel's components are single tests, never panels",
                           "components")
        if component.retired_at is not None:
            raise ApiError(422, "COMPONENT_RETIRED", "A component has been retired", "components")
        components.append(component)
    if body.components is not None and len(components) < 2:
        raise ApiError(422, "PANEL_TOO_SMALL", "A panel has at least two different tests", "components")
    test = CatalogueTest(code=body.code, name=body.name, specimen=body.specimen, loinc_code=body.loinc_code,
                         is_panel=bool(components), source=CatalogueSource.OPERATOR, created_by=actor_handle(caller))
    try:
        async with db.begin_nested():  # a concurrent add of the same code loses on the unique index → 409 (DONT-DO #27)
            db.add(test)
            await db.flush()
    except IntegrityError:
        raise ApiError(409, "CODE_TAKEN", "A catalogue entry with this code exists (codes are never reused)",
                       "code") from None
    for component in components:
        db.add(CataloguePanelItem(panel_id=test.id, test_id=component.id))
    await db.flush()
    await record_for(db, caller, action="catalogue.test_added", subject_type="catalogue_test", subject_id=test.id,
                     detail={"test_id": test.id, "is_panel": test.is_panel})
    return test


async def retire_test(db: AsyncSession, caller: Any, code: str) -> CatalogueTest:
    """Idempotent. A retired test can no longer be priced or ordered; labs' existing prices for it stop counting.
    The row stays (history, and orders that named it)."""
    test = await get_test(db, code, for_update=True)
    if test.retired_at is None:
        test.retired_at = datetime.now(timezone.utc)
        test.retired_by = actor_handle(caller)
        await db.flush()
        await record_for(db, caller, action="catalogue.test_retired", subject_type="catalogue_test",
                         subject_id=test.id, detail={"test_id": test.id})
    return test
