"""Outbox handlers. Each later plan registers its own here (webhooks, messages, ABDM)."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.outbox.models import OutboxEvent
from app.outbox.worker import register


@register("member.created")
async def _member_created(session: AsyncSession, event: OutboxEvent) -> None:
    # Nothing to deliver yet: member onboarding messages arrive in plan 02.
    return None
