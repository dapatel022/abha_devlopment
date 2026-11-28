"""Billing request and response models (plan 07).

★ Billing fields have DISTINCTIVE names (``BILLING_KEYS``, P7-21): ``billing_plan`` never ``plan``, ``document_kind``
  never ``kind``. A test walks the OpenAPI schema: none of these names appears in any schema outside
  ``/api/v1/lab/billing`` and ``/api/v1/admin/billing`` — so no money field can leak into an order, a result, a webhook
  or a patient page through a shared schema.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.billing.models import LabPlan

Month = Annotated[str, Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$", examples=["2026-11"])]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanAssignIn(_In):
    plan: LabPlan
    effective_from: Month
    trial_until: Month | None = None
    reason: Annotated[str, Field(min_length=1, max_length=200)]


class PlanAssignmentOut(BaseModel):
    assignment_id: uuid.UUID
    lab_id: uuid.UUID
    billing_plan: LabPlan
    effective_from: Month
    trial_until: Month | None
    assigned_at: datetime


class PriceListOut(BaseModel):
    price_list_version: int
    effective_from: Month
    standard_monthly_paise: int
    api_monthly_paise: int
    order_completed_paise: int
    abha_report_paise: int
    api_order_paise: int
    per_order_fee_enabled: bool
    gst_rate_bp: int
    sac_code: str
    loaded_at: datetime


class PriceListsOut(BaseModel):
    items: list[PriceListOut]


def month_text(month: date | None) -> str | None:
    return None if month is None else f"{month.year:04d}-{month.month:02d}"
