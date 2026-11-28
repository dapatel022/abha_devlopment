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
                              "consecutive_1022 = 0 WHERE host = :h AND (paused_until IS NOT NULL OR "
                              "consecutive_1022 > 0)"), {"h": host})
        return
    if error.action == AbdmAction.BACKOFF:
        row = insert(AbdmHostPause).values(
            host=host, consecutive_1022=1, reason_code=error.code or "ABDM-1022",
            paused_until=func.now() + text(f"make_interval(secs => {int(s.ABDM_BACKOFF_1022_SECONDS)})"))
        await db.execute(row.on_conflict_do_update(index_elements=["host"], set_={
            "consecutive_1022": AbdmHostPause.consecutive_1022 + 1, "reason_code": row.excluded.reason_code,
            "paused_until": func.now() + text(
                f"make_interval(secs => least({int(s.ABDM_BACKOFF_1022_SECONDS)} * power(2, "
                f"abdm_host_pauses.consecutive_1022)::int, {int(s.ABDM_BACKOFF_MAX_SECONDS)}))")}))
    elif error.action == AbdmAction.BLOCKED:
        row = insert(AbdmHostPause).values(
            host=host, consecutive_1022=0, reason_code=error.code or "ABDM-1027",
            paused_until=func.now() + text(f"make_interval(hours => {int(s.ABDM_BLOCK_1027_HOURS)})"))
        await db.execute(row.on_conflict_do_update(index_elements=["host"], set_={
            "reason_code": row.excluded.reason_code, "paused_until": row.excluded.paused_until}))


async def host_status(db: AsyncSession) -> dict[str, str]:
    """OK / PAUSED / BLOCKED per host (the operator status)."""
    rows = {r.host: r for r in (await db.execute(select(AbdmHostPause.host, AbdmHostPause.reason_code,
                                                        (AbdmHostPause.paused_until > func.now()).label("on")))).all()}
    out = {}
    for host in HOSTS:
        r = rows.get(host)
        out[host] = "OK" if r is None or not r.on else ("BLOCKED" if r.reason_code == "ABDM-1027" else "PAUSED")
    return out
