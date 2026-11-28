"""Versioned price lists (plan 07, P7-1, P7-2, P7-3). What a lab pays is data, loaded by the operator — never code.

★ Loading the same content as the latest version changes nothing (idempotent by content hash).
★ A version starts in the current India month or later, never in a month already on any statement.
★ The per-order fee has two locks: the deployment setting BILLING_PER_ORDER_FEE_ALLOWED (default off) and the price
  list's own ``per_order_fee_enabled`` (a database CHECK keeps the fee at 0 without it). The fee is flat: no column could
  make it depend on the doctor, the sender or the order's value (P7-2, P5-17; a test pins the columns).
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditService
from app.billing.models import PriceList, Statement
from app.billing.money import format_month, parse_month
from app.billing.plans import current_month, take_billing_lock
from app.config import get_settings
from app.errors import ApiError

_Paise = Annotated[int, Field(ge=0, le=10**10)]


class PriceListIn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    effective_from: Annotated[str, Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")]
    standard_monthly_paise: _Paise
    api_monthly_paise: _Paise
    order_completed_paise: _Paise
    abha_report_paise: _Paise
    api_order_paise: _Paise
    per_order_fee_enabled: bool
    gst_rate_bp: Annotated[int, Field(ge=0, le=2800)]
    sac_code: Annotated[str, Field(pattern=r"^[0-9]{6}$")]
    source_note: Annotated[str, Field(min_length=1, max_length=200)]

    @model_validator(mode="after")
    def _locks(self) -> PriceListIn:
        if self.abha_report_paise or self.api_order_paise:
            raise ValueError("ABHA publications and API orders are counted, never priced in release 1 (P7-3)")
        if self.order_completed_paise and not self.per_order_fee_enabled:
            raise ValueError("a per-order fee needs per_order_fee_enabled (P7-2)")
        return self


def content_sha256(data: PriceListIn) -> str:
    """The canonical hash of a price list's content (migration 0052 hashes the v1 file with the same rule)."""
    return hashlib.sha256(json.dumps(data.model_dump(mode="json"), sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def fee_not_allowed() -> ApiError:
    return ApiError(422, "PER_ORDER_FEE_NOT_ALLOWED",
                    "The per-order fee is switched off for this deployment (a lawyer must agree first)",
                    "per_order_fee_enabled")


async def load_price_list(db: AsyncSession, data: PriceListIn, *, actor_type: str, actor: str
                          ) -> tuple[PriceList, bool]:
    from app.billing.dues import support_contact
    await take_billing_lock(db)
    if data.per_order_fee_enabled and not get_settings().BILLING_PER_ORDER_FEE_ALLOWED:
        raise fee_not_allowed()
    if any((data.standard_monthly_paise, data.api_monthly_paise, data.order_completed_paise, data.abha_report_paise,
            data.api_order_paise)) and support_contact() is None:
        # Review round 3 (spec M-7): a lab texted about money must have someone to ask — never "read the API".
        raise ApiError(409, "SUPPORT_CONTACT_MISSING", "Set NETWORK_SUPPORT_PHONE or NETWORK_SUPPORT_EMAIL before "
                       "loading a price list with any price above ₹0", "standard_monthly_paise")
    sha = content_sha256(data)
    latest = (await db.execute(select(PriceList).order_by(PriceList.version.desc()).limit(1))).scalar_one_or_none()
    if latest is not None and latest.content_sha256 == sha:
        return latest, False
    effective = parse_month(data.effective_from)
    if effective < await current_month(db):
        raise ApiError(422, "MONTH_IN_THE_PAST", "A price list starts in the current India month or later",
                       "effective_from")
    if (await db.execute(select(exists().where(Statement.billing_month >= effective)))).scalar_one():
        raise ApiError(409, "MONTH_ALREADY_BILLED",
                       "A statement already exists for that month or later; start the price list after it",
                       "effective_from")
    version = (await db.execute(select(func.coalesce(func.max(PriceList.version), 0) + 1))).scalar_one()
    row = PriceList(version=version, effective_from=effective, standard_monthly_paise=data.standard_monthly_paise,
                    api_monthly_paise=data.api_monthly_paise, order_completed_paise=data.order_completed_paise,
                    abha_report_paise=data.abha_report_paise, api_order_paise=data.api_order_paise,
                    per_order_fee_enabled=data.per_order_fee_enabled, gst_rate_bp=data.gst_rate_bp,
                    sac_code=data.sac_code, source_note=data.source_note, content_sha256=sha,
                    loaded_by_actor_type=actor_type, loaded_by=actor)
    db.add(row)
    await db.flush()
    await AuditService(db).record(
        actor_key_id=None, actor_type=actor_type, actor_user_id=actor, action="billing.price_list_loaded",
        subject_type="billing_price_list", subject_id=str(row.id),
        detail={"version": version, "effective_from": format_month(effective),
                "per_order_fee_enabled": data.per_order_fee_enabled})
    return row, True


async def price_list_for(db: AsyncSession, month: date) -> PriceList | None:
    """The version in force in ``month``: the greatest ``effective_from ≤ month``, then the highest version."""
    return (await db.execute(select(PriceList).where(PriceList.effective_from <= month)
                             .order_by(PriceList.effective_from.desc(), PriceList.version.desc()).limit(1))
            ).scalar_one_or_none()


async def all_price_lists(db: AsyncSession) -> list[PriceList]:
    return list((await db.execute(select(PriceList).order_by(PriceList.version.desc()))).scalars())


async def price_list_for_billing(db: AsyncSession, month: date) -> PriceList | None:
    """The version a statement for ``month`` is priced at: the one in force, else — for a month before the earliest
    version (a lab approved before price list v1 began) — the EARLIEST version (review round 1, data M-6: billing is
    never stuck on PRICE_LIST_MISSING for good). v1 is ₹0 everywhere, so such a month costs nothing."""
    return await price_list_for(db, month) or (await db.execute(
        select(PriceList).order_by(PriceList.effective_from, PriceList.version).limit(1))).scalar_one_or_none()
