"""Review round 1 — what the ABDM loop forgets on purpose (security minors; data minimisation under the DPDP Act).

★ DISCOVERY BODIES (security minor M-4): a DISCOVER or LINK_INIT callback carries the name, gender, birth year, mobile
  and ABHA address of whoever searched — usually not our patient. After ABDM_DISCOVERY_RETENTION_DAYS the processed
  body is removed (``body_purged_at`` set; the row keeps its metadata). A LINK_INIT that a link confirmation still
  needs is long past its code's lifetime by then.
★ DROP COUNTS (abdm_callback_drop_counts): rows older than ABDM_DROP_COUNTS_RETENTION_DAYS are deleted.
★ SEEN TOKENS (review round 2, Q-14; round 3, T-3): replay-store rows past their keep time (greatest(exp, now) + the
  longest token lifetime + leeway + 5 minutes, database clock) are deleted.
At most once a minute per process; returns how many rows it changed (0 keeps the lane idle).
"""

from __future__ import annotations

import time

from sqlalchemy import text

from app.config import get_settings
from app.db import SessionLocal

_last = 0.0
EVERY_SECONDS = 60


def reset_for_tests() -> None:
    global _last
    _last = 0.0


async def purge() -> int:
    s = get_settings()
    async with SessionLocal() as db, db.begin():
        bodies = (await db.execute(text(
            "UPDATE abdm_callbacks SET body_encrypted = NULL, body_sha256 = NULL, body_purged_at = now() "
            "WHERE kind IN ('DISCOVER', 'LINK_INIT') AND status IN ('DONE', 'FAILED') AND body_encrypted IS NOT NULL "
            "AND received_at < now() - make_interval(days => :d)"), {"d": int(s.ABDM_DISCOVERY_RETENTION_DAYS)})
                  ).rowcount or 0
        counts = (await db.execute(text(
            "DELETE FROM abdm_callback_drop_counts WHERE minute < now() - make_interval(days => :d)"),
            {"d": int(s.ABDM_DROP_COUNTS_RETENTION_DAYS)})).rowcount or 0
        # Review round 2 (Q-14): the replay store keeps a token only while it can still be presented.
        tokens = (await db.execute(text("DELETE FROM abdm_callback_tokens_seen WHERE expires_at < now()"))
                  ).rowcount or 0
    return bodies + counts + tokens


async def run_once() -> int:
    global _last
    if time.monotonic() - _last < EVERY_SECONDS:
        return 0
    _last = time.monotonic()
    return await purge()
