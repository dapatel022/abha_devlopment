"""Outbox handlers. Each later plan registers its own here (webhooks, messages, ABDM)."""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.outbox.models import OutboxEvent
from app.outbox.worker import register


@register("member.created")
async def _member_created(session: AsyncSession, event: OutboxEvent) -> None:
    # Nothing to deliver yet: member onboarding messages arrive in plan 02.
    return None


@register("message.requested")
async def _message_requested(session: AsyncSession, event: OutboxEvent) -> None:
    from app.messaging.service import deliver

    await deliver(session, uuid.UUID(event.payload["message_id"]))


@register("otp.requested")
async def _otp_requested(session: AsyncSession, event: OutboxEvent) -> None:
    from app.people.service import issue_code

    await issue_code(session, uuid.UUID(event.payload["challenge_id"]))


@register("lab.unavailable")
async def _lab_unavailable(session: AsyncSession, event: OutboxEvent) -> None:
    """Plan 04A ruling O-8: a suspended / re-verification lab's SENT orders go back to the patients' choice.

    Plan 07 review round 2 (data M-5): the billing lock (SHARED) is taken FIRST, before any member or order row — the
    order every billing writer takes. The usage sweep holds it exclusively while its inserts take key-share locks on
    orders; moving orders under it in another order could deadlock. This handler waits for a running sweep instead (a
    few seconds); the orders module itself still never imports billing (P7-8)."""
    from app.billing.plans import BILLING_LOCK
    from app.orders.lab import make_unavailable

    await session.execute(text("SELECT pg_advisory_xact_lock_shared(:k)"), {"k": BILLING_LOCK})
    await make_unavailable(session, uuid.UUID(event.payload["member_id"]))


@register("abha.publish_requested")
async def _abha_publish_requested(session: AsyncSession, event: OutboxEvent) -> None:
    """Plan 04B (R-03, ruling R4B-11): a no-op while ABDM is switched off; plan 06 publishes the waiting agreements."""
    from app.results.abha import publish_requested

    await publish_requested(session, event.payload)
