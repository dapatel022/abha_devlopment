"""Host pauses after ABDM-1022 / ABDM-1027 (P6-8), shared by the API and the worker through ``abdm_host_pauses``.
All times on the DATABASE clock (DONT-DO #30)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm.errors import AbdmAction, AbdmError
from app.abdm.models import AbdmHostPause
from app.config import get_settings

HOSTS = ("gateway", "abha")


async def paused_until(db: AsyncSession, host: str) -> datetime | None:
    return (await db.execute(select(AbdmHostPause.paused_until).where(
        AbdmHostPause.host == host, AbdmHostPause.paused_until > func.now()))).scalar_one_or_none()


async def paused_hosts(db: AsyncSession) -> set[str]:
    return set((await db.execute(select(AbdmHostPause.host).where(AbdmHostPause.paused_until > func.now()))).scalars())


async def record_outcome(db: AsyncSession, host: str, error: AbdmError | None) -> None:
    """A success resets the pause; 1022 pauses for ABDM_BACKOFF_1022_SECONDS doubling to the max; 1027 blocks for
    ABDM_BLOCK_1027_HOURS. Anything else leaves the pause as it is."""
    s = get_settings()
    if error is None:
        await db.execute(text("UPDATE abdm_host_pauses SET paused_until = NULL, reason_code = NULL, "
                              "consecutive_1022 = 0, consecutive_timeouts = 0, consecutive_1016 = 0 WHERE host = :h AND "
                              "(paused_until IS NOT NULL OR consecutive_1022 > 0 OR consecutive_timeouts > 0 OR "
                              "consecutive_1016 > 0)"), {"h": host})
        return
    if error.http_status:                              # an answer came: the host is not hanging
        await db.execute(text("UPDATE abdm_host_pauses SET consecutive_timeouts = 0 WHERE host = :h AND "
                              "consecutive_timeouts > 0"), {"h": host})
        if error.action != AbdmAction.NEW_REQUEST_ID:
            # Review round 3 (data M-5): the 1016 streak is "in a row" — any OTHER answer from the host ends it.
            await db.execute(text("UPDATE abdm_host_pauses SET consecutive_1016 = 0 WHERE host = :h AND "
                                  "consecutive_1016 > 0"), {"h": host})
    if error.action == AbdmAction.BACKOFF:
        row = insert(AbdmHostPause).values(
            host=host, consecutive_1022=1, reason_code=error.code or "ABDM-1022",
            paused_until=func.now() + text(f"make_interval(secs => {int(s.ABDM_BACKOFF_1022_SECONDS)})"))
        await db.execute(row.on_conflict_do_update(index_elements=["host"], set_={
            "consecutive_1022": AbdmHostPause.consecutive_1022 + 1, "reason_code": row.excluded.reason_code,
            # Review round 2 (Q-7, data I-1): the exponent is capped and nothing is cast to a 32-bit integer — after
            # dozens of throttles the pause stays at its maximum for ever, never "integer out of range".
            "paused_until": func.now() + text(
                f"make_interval(secs => least({int(s.ABDM_BACKOFF_1022_SECONDS)}::double precision * power(2, "
                f"least(abdm_host_pauses.consecutive_1022, 40)), {int(s.ABDM_BACKOFF_MAX_SECONDS)}))")}))
    elif error.action == AbdmAction.BLOCKED:
        row = insert(AbdmHostPause).values(
            host=host, consecutive_1022=0, reason_code=error.code or "ABDM-1027",
            paused_until=func.now() + text(f"make_interval(hours => {int(s.ABDM_BLOCK_1027_HOURS)})"))
        await db.execute(row.on_conflict_do_update(index_elements=["host"], set_={
            "reason_code": row.excluded.reason_code, "paused_until": row.excluded.paused_until}))


async def record_timeout(db: AsyncSession, host: str) -> None:
    """Review round 1 (P-19): no answer within the deadline. After ABDM_TIMEOUT_PAUSE_AFTER in a row the host pauses
    ABDM_TIMEOUT_PAUSE_SECONDS, doubling with each further timeout up to ABDM_BACKOFF_MAX_SECONDS (reason TIMEOUT), so
    a hung gateway costs one deadline per pause, not one per due row. A 1022/1027 pause is never shortened."""
    s = get_settings()
    after, base, cap = int(s.ABDM_TIMEOUT_PAUSE_AFTER), int(s.ABDM_TIMEOUT_PAUSE_SECONDS), int(s.ABDM_BACKOFF_MAX_SECONDS)
    await db.execute(text(
        "INSERT INTO abdm_host_pauses (host, consecutive_timeouts) VALUES (:h, 1) ON CONFLICT (host) DO UPDATE SET "
        "consecutive_timeouts = abdm_host_pauses.consecutive_timeouts + 1"), {"h": host})
    # Review round 2 (Q-7): the exponent capped, no 32-bit cast — the pause stays at its maximum, never an overflow.
    pause = "least(CAST(:b AS double precision) * power(2, least(consecutive_timeouts - :a, 40)), :c)"
    await db.execute(text(
        f"UPDATE abdm_host_pauses SET reason_code = 'TIMEOUT', paused_until = now() + make_interval(secs => {pause}) "
        f"WHERE host = :h AND consecutive_timeouts >= :a AND (paused_until IS NULL OR paused_until < now() + "
        f"make_interval(secs => {pause}))"), {"h": host, "a": after, "b": base, "c": cap})


async def record_1016(db: AsyncSession, host: str) -> bool:
    """Review round 2 (data M-3, data Q-3): ABDM-1016 (our clock is off) counted per host; after
    ABDM_CLOCK_SKEW_AFTER in a row the WHOLE host pauses ABDM_CLOCK_SKEW_PAUSE_SECONDS with reason CLOCK_SKEW — the
    operator's alert (``host_status`` says CLOCK_SKEW) — instead of every row meeting it in turn. True when paused."""
    s = get_settings()
    await db.execute(text(
        "INSERT INTO abdm_host_pauses (host, consecutive_1016) VALUES (:h, 1) ON CONFLICT (host) DO UPDATE SET "
        "consecutive_1016 = abdm_host_pauses.consecutive_1016 + 1"), {"h": host})
    paused = (await db.execute(text(
        "UPDATE abdm_host_pauses SET reason_code = 'CLOCK_SKEW', paused_until = now() + make_interval(secs => :p) "
        "WHERE host = :h AND consecutive_1016 >= :a AND (paused_until IS NULL OR paused_until < now() + "
        "make_interval(secs => :p)) RETURNING host"),
        {"h": host, "a": int(s.ABDM_CLOCK_SKEW_AFTER), "p": int(s.ABDM_CLOCK_SKEW_PAUSE_SECONDS)})).first()
    return paused is not None


async def host_status(db: AsyncSession) -> dict[str, str]:
    """OK / PAUSED / BLOCKED / CLOCK_SKEW per host (the operator status)."""
    rows = {r.host: r for r in (await db.execute(select(AbdmHostPause.host, AbdmHostPause.reason_code,
                                                        (AbdmHostPause.paused_until > func.now()).label("on")))).all()}
    out = {}
    for host in HOSTS:
        r = rows.get(host)
        out[host] = "OK" if r is None or not r.on else ("BLOCKED" if r.reason_code == "ABDM-1027" else
                                                         "CLOCK_SKEW" if r.reason_code == "CLOCK_SKEW" else "PAUSED")
    return out
