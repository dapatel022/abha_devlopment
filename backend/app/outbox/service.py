from __future__ import annotations

import uuid

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.outbox.models import OutboxEvent
from app.payloads import validate_event_payload


async def enqueue(db: AsyncSession, *, event_type: str, payload: dict | BaseModel,
                  member_id: uuid.UUID | None = None, delay_seconds: float = 0) -> OutboxEvent:
    """Add an event to the caller's transaction. Never commits: the caller's
    transaction decides whether the change and its side effect both happen.
    ``payload`` must match the schema registered for ``event_type`` (app/payloads.py).
    Plan 06: ``delay_seconds`` makes it due later — on the DATABASE clock (DONT-DO #30)."""
    event = OutboxEvent(event_type=event_type, payload=validate_event_payload(event_type, payload),
                        member_id=member_id)
    if delay_seconds > 0:
        from sqlalchemy import func, text
        event.available_at = func.now() + text(f"make_interval(secs => {float(delay_seconds)})")
    db.add(event)
    await db.flush()
    return event


async def outbox_counts(db: AsyncSession) -> dict[str, int]:
    """Events per status — FAILED > 0 needs an operator's attention."""
    from sqlalchemy import func, select

    from app.outbox.models import OutboxStatus

    rows = (await db.execute(select(OutboxEvent.status, func.count()).group_by(OutboxEvent.status))).all()
    counts = {s.value: 0 for s in OutboxStatus}
    counts.update({status.value: n for status, n in rows})
    return counts


async def requeue_failed(db: AsyncSession, event_type: str | None = None) -> int:
    """Put FAILED events back in the queue with a fresh attempt budget. Returns how many."""
    from sqlalchemy import func, update

    from app.outbox.models import OutboxStatus

    query = (update(OutboxEvent).where(OutboxEvent.status == OutboxStatus.FAILED)
             .values(status=OutboxStatus.PENDING, attempts=0, available_at=func.now()))
    if event_type:
        query = query.where(OutboxEvent.event_type == event_type)
    return (await db.execute(query)).rowcount
