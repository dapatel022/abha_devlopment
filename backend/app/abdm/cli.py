"""Operator commands for ABDM (plan 06), registered by ``app/cli.py``.

    python -m app.cli abdm-status                       switch, hosts (OK / PAUSED / BLOCKED), ledger counts
    python -m app.cli abdm-requeue-waiting --actor A    queue a publish request for every current, unpublished report
                                                        of an order whose latest answer the policy allows (P6-30;
                                                        run it after switching ABDM on); audited; idempotent

Ids, statuses and counts only.
"""

from __future__ import annotations

import asyncio
import re

from app.db import SessionLocal, dispose_engines

_ACTOR = re.compile(r"[A-Za-z0-9._:/-]{1,128}")
COMMANDS = frozenset({"abdm-status", "abdm-requeue-waiting"})


def add_parsers(sub) -> None:
    sub.add_parser("abdm-status", help="ABDM switch, host pauses, ledger counts (ids and counts only)")
    requeue = sub.add_parser("abdm-requeue-waiting", help="queue publish requests for waiting reports (audited)")
    requeue.add_argument("--actor", required=True)


async def _run(coro):
    try:
        return await coro
    finally:
        await dispose_engines()


async def _status() -> list[tuple[str, str]]:
    from sqlalchemy import func, select

    from app.abdm import backoff
    from app.abdm.models import AbdmRequest
    from app.config import get_settings
    s = get_settings()
    async with SessionLocal() as db:
        out = [("enabled", str(s.ABDM_ENABLED).lower()), ("environment", s.ABDM_ENVIRONMENT)]
        out += list((await backoff.host_status(db)).items())
        out += [(f"requests_{st.value}", str(n)) for st, n in (await db.execute(
            select(AbdmRequest.status, func.count()).group_by(AbdmRequest.status))).all()]
        return out


async def _requeue(actor: str) -> int:
    from app.abdm import publish
    from app.audit.service import Actor, record_for
    async with SessionLocal() as db, db.begin():
        n = await publish.requeue_waiting(db)
        await record_for(db, Actor("CLI", actor), action="abdm.requeued_waiting", subject_type="abdm",
                         subject_id="publish", detail={"queued": n})
        return n


def handle(args, parser) -> int:
    if args.command == "abdm-status":
        for name, value in asyncio.run(_run(_status())):
            print(f"{name}\t{value}")
        return 0
    if args.command == "abdm-requeue-waiting":
        if not _ACTOR.fullmatch(args.actor):
            parser.error("--actor must be 1-128 characters of A-Z a-z 0-9 . _ : / -")
        print(f"queued\t{asyncio.run(_run(_requeue(args.actor)))}")
        return 0
    return 1
