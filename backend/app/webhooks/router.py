"""A member's webhook secret and delivery log (``/members/me/*``: admin sessions or the member's key — the app-wide
write guard). The URL itself is part of the profile (``PATCH /members/me``), held for the operator's approval."""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.auth.deps import AdminRole, MemberCaller
from app.db import DbSession
from app.webhooks import service
from app.webhooks.models import DeliveryStatus, WebhookDelivery

router = APIRouter(prefix="/api/v1/members/me", tags=["webhooks"])


class SecretOut(BaseModel):
    secret: str
    created_at: datetime
    signature_header: str = service.SIGNATURE_HEADER
    scheme: str = ("t=<unix seconds>,v1=<hex HMAC-SHA256(secret, '<t>.' + raw body)>; compare the signature in "
                   "constant time (hmac.compare_digest or equivalent); reject t older than 300 s; de-duplicate on "
                   "X-Network-Event-Id; events may arrive out of order — apply one only when its seq is higher than "
                   "the last seq you applied for that order")


class DeliveryOut(BaseModel):
    id: uuid.UUID
    event_id: uuid.UUID
    event_type: str
    order_id: uuid.UUID
    seq: int
    status: DeliveryStatus
    attempts: int
    last_status_code: int | None
    last_error: str | None
    created_at: datetime
    last_attempt_at: datetime | None
    delivered_at: datetime | None


class DeliveryPage(BaseModel):
    items: list[DeliveryOut]


@router.post("/webhook-secret", status_code=201, response_model=SecretOut)
async def create_secret(caller: MemberCaller, db: DbSession):
    """A new signing secret, shown ONCE; the previous one stops signing at once (rotate = call again)."""
    row, raw = await service.new_secret(db, caller)
    return SecretOut(secret=raw, created_at=row.created_at)


@router.get("/webhook-deliveries", response_model=DeliveryPage)
async def deliveries(caller: MemberCaller, _: AdminRole, db: DbSession, status: DeliveryStatus | None = None,
                     limit: int = Query(default=50, ge=1, le=200)):
    """The delivery log: status codes and error classes; never bodies. Admins (or the member's key) only (round 1)."""
    query = select(WebhookDelivery).where(WebhookDelivery.member_id == caller.member_id)
    if status is not None:
        query = query.where(WebhookDelivery.status == status)
    rows = (await db.execute(query.order_by(WebhookDelivery.created_at.desc()).limit(limit))).scalars()
    return DeliveryPage(items=[DeliveryOut.model_validate(r, from_attributes=True) for r in rows])
