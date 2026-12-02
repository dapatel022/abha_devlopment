"""Review round 3 (T-3, security I-4 — DONT-DO #30 repeated): the host and database clocks, compared by the ABDM worker.

Callback tokens are checked on the host clock and remembered on the database clock (``callbacks._replayed`` also checks
a token's expiry on the database clock). A gap beyond ``ABDM_CALLBACK_TOKEN_LEEWAY_SECONDS`` is an OPERATOR ALERT: one
audit row ``abdm.clock_skew_detected`` when an episode starts (never one per pass), ``abdm.clock_skew_cleared`` when it
ends, a WARNING log line each time, and ``clock_skew`` on the operator's status. Checked at most every
``EVERY_SECONDS`` per process; the audit rows are the episode's state, so several workers agree (an advisory lock)."""

from __future__ import annotations

import logging
import time

from sqlalchemy import text

from app.config import get_settings
from app.db import SessionLocal

logger = logging.getLogger(__name__)

EVERY_SECONDS = 10
_last = 0.0
DETECTED, CLEARED = "abdm.clock_skew_detected", "abdm.clock_skew_cleared"
_SYSTEM = {"actor_key_id": None, "actor_type": "SYSTEM", "actor_user_id": "abdm:clock", "member_id": None}


def host_time() -> float:
    return time.time()


async def in_episode(db) -> bool:
    last = (await db.execute(text(
        "SELECT action FROM audit_events WHERE subject_type = 'abdm' AND subject_id = 'clock' "
        "ORDER BY occurred_at DESC LIMIT 1"))).scalar_one_or_none()
    return last == DETECTED


async def check(*, force: bool = False) -> int:
    """One comparison; returns 1 when it recorded the start or the end of an episode (0 keeps the lane idle)."""
    global _last
    if not force and time.monotonic() - _last < EVERY_SECONDS:
        return 0
    _last = time.monotonic()
    from app.audit.service import AuditService
    async with SessionLocal() as db, db.begin():
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtext('abdm-clock-watch'))"))
        db_now = float((await db.execute(text("SELECT extract(epoch FROM clock_timestamp())"))).scalar_one())
        gap = host_time() - db_now
        skewed = abs(gap) > get_settings().ABDM_CALLBACK_TOKEN_LEEWAY_SECONDS
        if skewed == await in_episode(db):
            return 0
        action = DETECTED if skewed else CLEARED
        await AuditService(db).record(**_SYSTEM, action=action, subject_type="abdm", subject_id="clock",
                                      detail={"gap_seconds": round(gap, 1)})
    logger.warning("abdm clock check: %s (host − database = %.1f s)", "SKEW" if skewed else "back in step", gap)
    return 1


def reset_for_tests() -> None:
    global _last
    _last = 0.0
