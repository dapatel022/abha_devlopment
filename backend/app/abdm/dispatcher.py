"""The ABDM dispatcher (P6-3, P6-8, P6-13, P6-32): claim → pre-send gate → send → record.

1. CLAIM in a short transaction: the next due row (ON_DISCOVER replies first — ABDM allows 10 s), never one for a paused
   host; ``attempts`` + 1 and a lease (the fencing token is the new ``attempts``). Plain values are copied out (#36).
2. GATE in a short transaction (``PRE_SEND_GATES``, filled by the publish path): with the order locked, re-check that
   sending is still allowed; if not, the row is DROPPED_BY_GATE and never sent.
3. SEND with NO transaction open (DONT-DO #46): same REQUEST-ID on every retry, a fresh TIMESTAMP.
4. RECORD in a new transaction, fenced on ``attempts``: 2xx → ACCEPTED (callback ops) / DONE (sync ops); 5xx or no answer
   → QUEUED again later (FAILED after ABDM_MAX_ATTEMPTS); ABDM-1016 → FAILED + a NEW row; 1022/1027 → the host pauses and
   the row waits; any other error → FAILED (the operator's list).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from sqlalchemy import case, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm import backoff
from app.abdm.client import Exchange, call
from app.abdm.errors import AbdmAction
from app.abdm.ledger import read_body
from app.abdm.models import AbdmLinkToken, AbdmRequest, AbdmRequestStatus
from app.abdm.operations import NO_RETRY, SPECS, Op
from app.config import get_settings
from app.db import SessionLocal
from app.errors import describe_exception
from app.security import crypto

logger = logging.getLogger(__name__)

LEASE_SECONDS = 120
#: Filled by the publish path (Task A9): op → async gate(db, row) → True to send, False to drop.
PRE_SEND_GATES: dict[Op, Callable[[AsyncSession, AbdmRequest], Awaitable[bool]]] = {}
#: Called in the RECORD transaction after a successful send: op → async hook(db, row).
ON_SENT: dict[Op, Callable[[AsyncSession, AbdmRequest], Awaitable[None]]] = {}


def retry_delay(attempts: int) -> int:
    """Seconds before a retry after a 5xx / no answer: 5 s doubling to 5 minutes."""
    return min(5 * 2 ** max(attempts - 1, 0), 300)


@dataclass
class Claimed:
    id: uuid.UUID
    op: Op
    attempts: int
    facility_id: str | None
    body: dict | None = field(repr=False)
    link_token: str | None = field(default=None, repr=False)


async def claim() -> Claimed | None:
    async with SessionLocal() as db, db.begin():
        paused = await backoff.paused_hosts(db)
        ops = [op for op, spec in SPECS.items() if spec.host not in paused and op not in NO_RETRY]
        if not ops:
            return None
        row = (await db.execute(
            select(AbdmRequest).where(
                AbdmRequest.op.in_(ops),
                or_((AbdmRequest.status == AbdmRequestStatus.QUEUED) & (AbdmRequest.available_at <= func.now()),
                    (AbdmRequest.status == AbdmRequestStatus.SENDING) & (AbdmRequest.leased_until < func.now())))
            .order_by(case((AbdmRequest.op == Op.ON_DISCOVER, 0), else_=1), AbdmRequest.available_at, AbdmRequest.seq)
            .limit(1).with_for_update(skip_locked=True))).scalar_one_or_none()
        if row is None:
            return None
        token = None
        if row.link_token_id is not None:
            enc = (await db.execute(select(AbdmLinkToken.token_encrypted).where(
                AbdmLinkToken.id == row.link_token_id))).scalar_one()
            token = crypto.decrypt(enc)
        attempts = row.attempts + 1
        await db.execute(update(AbdmRequest).where(AbdmRequest.id == row.id).values(
            status=AbdmRequestStatus.SENDING, attempts=attempts,
            leased_until=func.now() + text(f"make_interval(secs => {LEASE_SECONDS})")))
        return Claimed(row.id, row.op, attempts, row.facility_id, read_body(row.body_encrypted), token)


def _fenced(c: Claimed):
    return update(AbdmRequest).where(AbdmRequest.id == c.id, AbdmRequest.attempts == c.attempts,
                                     AbdmRequest.status == AbdmRequestStatus.SENDING)


async def gate(c: Claimed) -> bool:
    check = PRE_SEND_GATES.get(c.op)
    if check is None:
        return True
    async with SessionLocal() as db, db.begin():
        row = await db.get(AbdmRequest, c.id)
        if row is None or row.attempts != c.attempts or row.status != AbdmRequestStatus.SENDING:
            return False
        if await check(db, row):
            return True
        await db.execute(_fenced(c).values(status=AbdmRequestStatus.DROPPED_BY_GATE, leased_until=None))
        return False


async def send(c: Claimed) -> Exchange:
    return await call(c.op, c.body, request_id=c.id, facility_id=c.facility_id, link_token=c.link_token)


async def record(c: Claimed, ex: Exchange) -> bool:
    """False when another dispatcher took the row after this one's lease ran out (its writes are discarded)."""
    s = get_settings()
    spec = SPECS[c.op]
    async with SessionLocal() as db, db.begin():
        base = {"http_status": ex.status or None, "leased_until": None,
                "error_code": ex.error.code if ex.error else None,
                "error_action": ex.error.action.value if ex.error else None}
        if ex.error is None and ex.status // 100 == 2:
            done = spec.mode == "sync"
            result = await db.execute(_fenced(c).values(
                **base, status=AbdmRequestStatus.DONE if done else AbdmRequestStatus.ACCEPTED, sent_at=func.now(),
                answered_at=func.now() if done else None))
            if result.rowcount != 1:
                return False
            await backoff.record_outcome(db, spec.host, None)
            hook = ON_SENT.get(c.op)
            if hook is not None:
                await hook(db, await db.get(AbdmRequest, c.id))
            return True
        action = ex.error.action if ex.error else AbdmAction.RETRY
        if action in (AbdmAction.BACKOFF, AbdmAction.BLOCKED):
            await backoff.record_outcome(db, spec.host, ex.error)
            until = await backoff.paused_until(db, spec.host)
            values = {**base, "status": AbdmRequestStatus.QUEUED}
            if until is not None:
                values["available_at"] = until
            result = await db.execute(_fenced(c).values(**values))
            return result.rowcount == 1
        if action in (AbdmAction.RETRY, AbdmAction.FIX_AUTH) and c.attempts < s.ABDM_MAX_ATTEMPTS:
            result = await db.execute(_fenced(c).values(**base, status=AbdmRequestStatus.QUEUED, available_at=(
                func.now() + text(f"make_interval(secs => {retry_delay(c.attempts)})"))))
            return result.rowcount == 1
        result = await db.execute(_fenced(c).values(**base, status=AbdmRequestStatus.FAILED,
                                                    last_error=None if ex.error else "NO_ANSWER"))
        if result.rowcount != 1:
            return False
        if action == AbdmAction.NEW_REQUEST_ID:
            await retry_as_new_row(db, c.id)
        if ex.status:
            await backoff.record_outcome(db, spec.host, ex.error)
        logger.warning("abdm request %s (%s) FAILED: %s %s", c.id, c.op.value, ex.status, base["error_code"])
        return True


async def retry_as_new_row(db: AsyncSession, request_id: uuid.UUID) -> AbdmRequest:
    """A NEW ledger row with the same operation, links and body (``retry_of_request_id``): a new REQUEST-ID."""
    from app.abdm.ledger import queue_call
    old = await db.get(AbdmRequest, request_id)
    return await queue_call(db, old.op, read_body(old.body_encrypted) or {}, facility_id=old.facility_id,
                            order_id=old.order_id, care_context_id=old.care_context_id,
                            root_report_id=old.root_report_id, consent_artefact_id=old.consent_artefact_id,
                            transfer_id=old.transfer_id, link_token_id=old.link_token_id,
                            retry_of_request_id=old.id)


async def run_once(limit: int = 20) -> int:
    handled = 0
    while handled < limit:
        c = await claim()
        if c is None:
            break
        handled += 1
        try:
            if c.attempts > get_settings().ABDM_MAX_ATTEMPTS:
                async with SessionLocal() as db, db.begin():
                    await db.execute(_fenced(c).values(status=AbdmRequestStatus.FAILED, leased_until=None,
                                                       last_error="ATTEMPTS_EXHAUSTED"))
                continue
            if not await gate(c):
                continue
            await record(c, await send(c))
        except Exception as exc:  # the lease expires and the row is claimed again (counted)
            logger.error("abdm request %s (%s): %s", c.id, c.op.value, describe_exception(exc))
    return handled
