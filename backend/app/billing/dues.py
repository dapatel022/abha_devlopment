"""Dues, grace and reminders (plan 07, P7-17..P7-19). Task 6 fills this in; until then the reminder pass is a no-op."""

from __future__ import annotations

from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession


async def send_due_reminders(db: AsyncSession, *, today: date | None = None) -> dict[str, int]:
    return {}
