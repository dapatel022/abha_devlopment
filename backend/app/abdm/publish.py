"""Publishing to ABHA (Task A9 fills this in). ``requeue_waiting`` is called by verification (A7) and readiness (A8)."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession


async def requeue_waiting(db: AsyncSession, *, lab_id: uuid.UUID | None = None,
                          order_id: uuid.UUID | None = None) -> int:
    return 0
