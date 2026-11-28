"""Outbox worker.

    python -m app.outbox.worker

DELIVERY IS AT-LEAST-ONCE. Handlers that call other systems must send
``event.id`` as the idempotency key, so a repeated delivery is harmless.

How one event is handled (redesigned after the round-1 review):

1. CLAIM, in a short transaction: the oldest due PENDING event is locked with
   ``FOR UPDATE SKIP LOCKED``, its ``attempts`` is incremented and its
   ``available_at`` pushed out by ``LEASE_SECONDS`` (the lease); commit. The
   attempt is counted BEFORE the handler runs, so a worker that crashes, is
   killed, or loses its connection mid-handler still uses up an attempt, and the
   event becomes due again when the lease ends.
2. RUN the handler in its own transaction, under ``HANDLER_TIMEOUT_SECONDS``
   (shorter than the lease). If it succeeds, the same transaction marks the event
   DONE — but only if ``attempts`` still equals the value claimed (a fencing
   token). If another worker re-claimed the event after the lease ran out, this
   worker's writes are rolled back.
3. On failure, a short transaction records the class of the error (never its
   message: messages carry values) and schedules a retry with exponential backoff
   and jitter, or marks the event FAILED after ``MAX_ATTEMPTS``.

The old design ran the handler inside the claim transaction. A handler slower
than the 60-second idle-in-transaction timeout lost its connection before the
attempt was recorded, so the same event was re-sent every minute forever.

Round-2 hardening: an event whose attempts are used up (by crashes or expired
leases, which never reach the failure path) is marked FAILED with
ATTEMPTS_EXHAUSTED instead of being claimed forever; the handler transaction's
idle-in-transaction limit is raised above the handler timeout so a slow external
call is not killed by the database after it was delivered; failure bookkeeping
never touches an event another attempt already finished; and the worker checks for
SIGTERM between events.

Handlers receive a session inside a transaction managed here: they must not call
``commit()`` or ``rollback()`` themselves. Plan 04 note: a handler that calls
another system should read what it needs, make the call, then write — the
transaction stays open across the call, bounded by HANDLER_IDLE_SECONDS.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import signal
import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal
from app.errors import describe_exception
from app.outbox.models import OutboxEvent, OutboxStatus

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 15
LEASE_SECONDS = 300
HANDLER_TIMEOUT_SECONDS = 120
#: Idle-in-transaction limit for handler transactions: above the handler timeout.
HANDLER_IDLE_SECONDS = HANDLER_TIMEOUT_SECONDS + 60
BASE_BACKOFF_SECONDS = 30
MAX_BACKOFF_SECONDS = 6 * 3600

Handler = Callable[[AsyncSession, OutboxEvent], Awaitable[None]]
HANDLERS: dict[str, Handler] = {}


class LeaseLost(Exception):
    """Another worker re-claimed the event after this worker's lease ended."""


def register(event_type: str) -> Callable[[Handler], Handler]:
    def _decorate(fn: Handler) -> Handler:
        HANDLERS[event_type] = fn
        return fn
    return _decorate


def retry_delay(attempts: int, rng: Callable[[], float] = random.random) -> float:
    """Seconds until the next try after ``attempts`` failed tries: 30 s doubling to a 6-hour
    ceiling, ±20 % jitter so a recovering provider is not hit by every event at once."""
    base = min(BASE_BACKOFF_SECONDS * 2 ** (attempts - 1), MAX_BACKOFF_SECONDS)
    return min(base * (0.8 + 0.4 * rng()), MAX_BACKOFF_SECONDS) if base < MAX_BACKOFF_SECONDS else base


#: Sentinel: a due event was found but its attempts were used up; it is now FAILED.
EXHAUSTED = "EXHAUSTED"


async def _claim() -> tuple[uuid.UUID, str, int] | str | None:
    """Lease the oldest due event. Returns ``(id, event_type, attempts)``, ``EXHAUSTED``, or None."""
    async with SessionLocal() as session, session.begin():
        due = (await session.execute(
            select(OutboxEvent.id, OutboxEvent.attempts)
            # Literal 'PENDING' (not a bound parameter) so the partial index is usable by any plan.
            .where(text("status = 'PENDING'"), OutboxEvent.available_at <= func.now())
            .order_by(OutboxEvent.available_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )).first()
        if due is None:
            return None
        if due.attempts >= MAX_ATTEMPTS:
            await session.execute(update(OutboxEvent).where(OutboxEvent.id == due.id)
                                  .values(status=OutboxStatus.FAILED, last_error="ATTEMPTS_EXHAUSTED"))
            logger.error("outbox event %s FAILED: attempts exhausted (crashes or expired leases)", due.id)
            return EXHAUSTED
        row = (await session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id == due.id)
            .values(attempts=OutboxEvent.attempts + 1,
                    available_at=func.now() + text(f"interval '{int(LEASE_SECONDS)} seconds'"))
            .returning(OutboxEvent.id, OutboxEvent.event_type, OutboxEvent.attempts)
        )).one()
        return (row.id, row.event_type, row.attempts)


async def _run_handler(event_id: uuid.UUID, token: int, handler: Handler) -> None:
    async with SessionLocal() as session, session.begin():
        await session.execute(text(
            f"SET LOCAL idle_in_transaction_session_timeout = '{int(HANDLER_IDLE_SECONDS)}s'"))
        event = await session.get(OutboxEvent, event_id)
        await handler(session, event)
        done = await session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id == event_id, OutboxEvent.attempts == token,
                   OutboxEvent.status == OutboxStatus.PENDING)
            .values(status=OutboxStatus.DONE, processed_at=func.now(), last_error=None)
        )
        if done.rowcount != 1:
            raise LeaseLost()


async def _record_failure(event_id: uuid.UUID, token: int, error: str) -> None:
    async with SessionLocal() as session, session.begin():
        failed = token >= MAX_ATTEMPTS
        values: dict = {"last_error": error[:500]}
        if failed:
            values["status"] = OutboxStatus.FAILED
        else:
            values["available_at"] = func.now() + text(f"interval '{int(retry_delay(token))} seconds'")
        await session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id == event_id, OutboxEvent.attempts == token,
                   OutboxEvent.status == OutboxStatus.PENDING)
            .values(**values)
        )
    log = logger.error if failed else logger.warning
    log("outbox event %s attempt %d failed (%s)%s", event_id, token, error,
        " — giving up" if failed else "")


async def _process_one() -> bool:
    claimed = await _claim()
    if claimed is None:
        return False
    if claimed == EXHAUSTED:
        return True
    event_id, event_type, token = claimed
    handler = HANDLERS.get(event_type)
    if handler is None:
        await _record_failure(event_id, token, "NO_HANDLER")
        return True
    try:
        async with asyncio.timeout(HANDLER_TIMEOUT_SECONDS):
            await _run_handler(event_id, token, handler)
    except LeaseLost:
        logger.warning("outbox event %s: lease lost to another worker; this attempt's writes rolled back",
                       event_id)
    except Exception as exc:  # every failure is recorded and retried
        await _record_failure(event_id, token, describe_exception(exc))
    return True


async def run_once(batch_size: int = 20, stop: asyncio.Event | None = None) -> int:
    """Handle up to ``batch_size`` due events, stopping early once ``stop`` is set.
    Returns how many were attempted."""
    handled = 0
    while handled < batch_size and not (stop is not None and stop.is_set()) and await _process_one():
        handled += 1
    return handled


async def _run_forever(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            handled = await run_once(stop=stop)
        except Exception as exc:  # keep the worker alive; the event's lease will expire
            logger.error("outbox worker pass failed: %s", describe_exception(exc))
            handled = 0
        if handled == 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=1.0)


def main() -> None:
    import app.models_registry
    import app.outbox.handlers  # noqa: F401 — registers handlers
    from app.db import dispose_engines

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from app.logging_setup import quiet_libraries
    quiet_libraries()  # httpx logs every webhook URL at INFO (plan 04A live check)

    async def _main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        logger.info("outbox worker started")
        # Plan 04A: three loops in one process — the outbox (messages, OTPs, lab.unavailable), the webhook dispatcher
        # (its own per-destination claims: one slow member never blocks the outbox or another member) and the order
        # timers.
        # Plan 07 (P7-8): a fourth loop, the billing sweep and dues reminders — its faults never touch the others.
        # Plan 06 (P6-32): a fifth loop, ABDM — its own ledger and inbox; it sleeps while ABDM_ENABLED is false.
        from app.abdm import worker as abdm_worker
        from app.billing import worker as billing_worker
        from app.orders import timers
        from app.webhooks import dispatcher
        await asyncio.gather(_run_forever(stop), dispatcher.run(stop), timers.run(stop), billing_worker.run(stop),
                             abdm_worker.run(stop))
        await dispose_engines()
        logger.info("outbox worker stopped")

    asyncio.run(_main())


if __name__ == "__main__":
    # ★ Run via the IMPORTED module, never this __main__ copy. `python -m` loads this
    #   file as __main__; handlers import `app.outbox.worker` (a second copy) and
    #   register there. Calling this copy's main() would read an empty HANDLERS and
    #   fail every event with NO_HANDLER — which is exactly what happened in the
    #   first live run.
    from app.outbox.worker import main as _main

    _main()
