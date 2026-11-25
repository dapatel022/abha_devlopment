"""Operator routes for the catalogue (not in the public API schema). Literal routes before /{code} routes."""

from __future__ import annotations

from fastapi import APIRouter

from app.auth.deps import OperatorCaller
from app.catalogue import service
from app.catalogue.schemas import CatalogueTestCreate, CatalogueTestOut, PathCode
from app.db import DbSession
from app.idempotency import IdempotencyDep

router = APIRouter(prefix="/api/v1/admin/catalogue", include_in_schema=False)


@router.post("/tests", status_code=201, response_model=CatalogueTestOut)
async def add_test(body: CatalogueTestCreate, caller: OperatorCaller, db: DbSession, idem: IdempotencyDep):
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    test = await service.add_test(db, caller, body)
    return await idem.finish(201, await service.test_out(db, test))


@router.post("/tests/{code}/retire", response_model=CatalogueTestOut)
async def retire_test(code: PathCode, caller: OperatorCaller, db: DbSession):
    return await service.test_out(db, await service.retire_test(db, caller, code))
