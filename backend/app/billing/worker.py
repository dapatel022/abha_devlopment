"""The billing loop (plan 07, P7-8, P7-17): one task in the existing worker process.

Every BILLING_SWEEP_SECONDS: the usage sweep in batches (each batch its own transaction) until nothing new is written,
then the dues reminders. Each part has its own try/except, logs only ``describe_exception`` and counts, and never stops
the loop — nor any other loop of the worker (the outbox, webhooks and order timers run beside it).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from app.config import get_settings
from app.db import SessionLocal
from app.errors import describe_exception

logger = logging.getLogger(__name__)
#: A sweep writes at most this many batches per pass (then waits for the next pass).
MAX_BATCHES_PER_PASS = 100


async def sweep_once() -> int:
    """Run the usage sweep until a batch writes nothing. Returns the rows written."""
    from app.billing import usage
    total = 0
    for _ in range(MAX_BATCHES_PER_PASS):
        async with SessionLocal() as session, session.begin():
            counts = await usage.sweep_usage(session)
        written = usage.inserted(counts)
        total += written
        if written == 0:
            break
    return total


async def reminders_once() -> dict[str, int]:
    """Review round 2 (data M-3): one transaction per lab (each holds only that lab's billing lock)."""
    from app.billing import dues
    async with SessionLocal() as session:
        sent = await dues.send_due_reminders(session, commit_each_lab=True)
        await session.commit()
        return sent


async def run(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            written = await sweep_once()
            if written:
                logger.info("billing usage sweep: %d ledger row(s) written", written)
        except Exception as exc:  # never stops the loop (P7-8)
            logger.error("billing usage sweep failed: %s", describe_exception(exc))
        try:
            sent = await reminders_once()
            if any(sent.values()):
                logger.info("billing reminders: %s", ", ".join(f"{k} {v}" for k, v in sorted(sent.items())))
        except Exception as exc:
            logger.error("billing reminders failed: %s", describe_exception(exc))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=get_settings().BILLING_SWEEP_SECONDS)
