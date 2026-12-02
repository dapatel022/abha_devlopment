"""The fifth worker loop (P6-32): sends due ledger rows, processes inbox rows, advances transfers — only while
``ABDM_ENABLED``. Its faults never touch the other loops; the main outbox never calls ABDM, so an ABDM outage cannot
delay an OTP, a text or a webhook."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable

from app.abdm import consent as _consent  # noqa: F401 — registers the consent handler
from app.abdm import discovery as _discovery  # noqa: F401 — registers discovery/linking handlers and the OTP text
from app.abdm import dispatcher, inbox, transfer
from app.abdm import linking as _linking  # noqa: F401 — registers the linking handlers
from app.abdm import publish as _publish  # noqa: F401 — registers the pre-send gates
from app.config import get_settings
from app.errors import describe_exception

logger = logging.getLogger(__name__)

#: Each pass returns how much it did. Task A4 appends the inbox, Task A10 the transfers.
PASSES: list[Callable[[], Awaitable[int]]] = [dispatcher.run_once, inbox.run_once, transfer.run_once]


async def run_passes() -> int:
    handled = 0
    for p in PASSES:
        try:
            handled += await p()
        except Exception as exc:
            logger.error("abdm pass %s failed: %s", getattr(p, "__module__", "?"), describe_exception(exc))
    return handled


def lanes(stop: asyncio.Event) -> dict[str, Callable[[], Awaitable[int]]]:
    """Review round 1 (P-19, P-14): the ABDM loop runs as independent LANES, so nothing that needs no gateway call waits
    behind one that hangs, and a revocation never waits behind discoveries: OUTGOING (the dispatcher — gateway calls),
    INBOX (every callback but discovery), DISCOVERY (DISCOVER, LINK_INIT, LINK_CONFIRM: ABDM's 10-second budget),
    TRANSFERS (pushes to HIUs) and RETENTION (the periodic purge of discovery bodies and old drop counts). Review round 3
    (T-3): CLOCK compares the host and database clocks (an operator alert per episode)."""
    from app.abdm import clock, retention
    return {
        "outgoing": lambda: dispatcher.run_once(stop=stop),
        "inbox": lambda: inbox.run_once(exclude=inbox.DISCOVERY_KINDS),
        "discovery": lambda: inbox.run_once(kinds=inbox.DISCOVERY_KINDS, sweep=False),
        "transfers": transfer.run_once,
        "retention": retention.run_once,
        "clock": clock.check,
    }


async def _lane(name: str, one_pass: Callable[[], Awaitable[int]], stop: asyncio.Event) -> None:
    while not stop.is_set():
        s = get_settings()
        handled = 0
        if s.ABDM_ENABLED:
            try:
                handled = await one_pass()
            except Exception as exc:
                logger.error("abdm lane %s failed: %s", name, describe_exception(exc))
        if handled == 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=s.ABDM_POLL_SECONDS)


async def run(stop: asyncio.Event) -> None:
    await asyncio.gather(*(_lane(name, one_pass, stop) for name, one_pass in lanes(stop).items()))
