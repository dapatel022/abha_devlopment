"""The ABDM dispatcher (P6-3, P6-8, P6-13, P6-32): claim → pre-send gate → send → record.

1. CLAIM in a short transaction: the next due row (ON_DISCOVER replies first — ABDM allows 10 s), never one for a paused
   host; ``attempts`` + 1 and a lease (the fencing token is the new ``attempts``). Plain values are copied out (#36).
2. GATE in a short transaction (``PRE_SEND_GATES``, filled by the publish path): with the order locked, re-check that
   sending is still allowed; if not, the row is DROPPED_BY_GATE and never sent.
3. SEND with NO transaction open (DONT-DO #46): same REQUEST-ID on every retry, a fresh TIMESTAMP.
4. RECORD in a new transaction, fenced on ``attempts``: 2xx → ACCEPTED (callback ops) / DONE (sync ops); 5xx or no answer
   → QUEUED again later (FAILED after ABDM_MAX_ATTEMPTS); ABDM-1016 → FAILED + a NEW row; 1022/1027 → the host pauses and
   the row waits; any other error → FAILED (the operator's list).

Review round 1 (P-19): a throttled claim (1022/1027) never uses up an attempt (``throttles``), but a row throttled for
longer than ABDM_THROTTLE_CAP_MINUTES ends EXPIRED_THROTTLED (the operator's list); a 1016 gets at most ONE replacement
row, ABDM_1016_RETRY_DELAY_SECONDS later — a replacement that meets 1016 again is FAILED ``CLOCK_SKEW`` for the operator
(never a storm); a host that times out ABDM_TIMEOUT_PAUSE_AFTER times in a row pauses with back-off; one pass sends at
most ABDM_DISPATCH_ROWS_PER_PASS rows and stops at once when asked to.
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
    throttles: int = 0
    throttle_expired: bool = False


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
        expired = (await db.execute(text(
            "SELECT CAST(:t AS timestamptz) IS NOT NULL AND CAST(:t AS timestamptz) < now() - make_interval(mins => :m)"),
            {"t": row.throttled_since, "m": int(get_settings().ABDM_THROTTLE_CAP_MINUTES)})).scalar_one()
        await db.execute(update(AbdmRequest).where(AbdmRequest.id == row.id).values(
            status=AbdmRequestStatus.SENDING, attempts=attempts,
            leased_until=func.now() + text(f"make_interval(secs => {LEASE_SECONDS})")))
        return Claimed(row.id, row.op, attempts, row.facility_id, read_body(row.body_encrypted), token,
                       throttles=row.throttles, throttle_expired=bool(expired))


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
            # P-19: throttling never uses up an attempt (``throttles``); the overall cap ends the row instead.
            await backoff.record_outcome(db, spec.host, ex.error)
            until = await backoff.paused_until(db, spec.host)
            values = {**base, "status": AbdmRequestStatus.QUEUED, "throttles": AbdmRequest.throttles + 1,
                      "throttled_since": func.coalesce(AbdmRequest.throttled_since, func.now())}
            if until is not None:
                values["available_at"] = until
            result = await db.execute(_fenced(c).values(**values))
            return result.rowcount == 1
        if ex.status == 0:
            await backoff.record_timeout(db, spec.host)        # P-19: a host that keeps hanging is paused
        if action in (AbdmAction.RETRY, AbdmAction.FIX_AUTH) and c.attempts - c.throttles < s.ABDM_MAX_ATTEMPTS:
            result = await db.execute(_fenced(c).values(**base, status=AbdmRequestStatus.QUEUED, available_at=(
                func.now() + text(f"make_interval(secs => {retry_delay(c.attempts)})"))))
            return result.rowcount == 1
        replaced = action == AbdmAction.NEW_REQUEST_ID and await _may_replace(db, c.id)
        result = await db.execute(_fenced(c).values(**base, status=AbdmRequestStatus.FAILED,
                                                    last_error=final_error(ex, action, replaced)))
        if result.rowcount != 1:
            return False
        # Review round 2 (data M-3): a persistent 1016 pauses the whole host (CLOCK_SKEW) after a few in a row. Review
        # round 3 (data M-5): counted only once the fenced write took — a worker that lost its row counts nothing.
        if action == AbdmAction.NEW_REQUEST_ID and await backoff.record_1016(db, spec.host):
            logger.warning("abdm host %s paused: CLOCK_SKEW (ABDM-1016 again and again)", spec.host)
        if replaced:
            await retry_as_new_row(db, c.id, delay_seconds=s.ABDM_1016_RETRY_DELAY_SECONDS)
        if ex.status:
            await backoff.record_outcome(db, spec.host, ex.error)
        logger.warning("abdm request %s (%s) FAILED: %s %s", c.id, c.op.value, ex.status, base["error_code"])
        return True


def no_answer(ex: Exchange, action: AbdmAction) -> bool:
    """Review round 3 (D-1, data I-1): the attempt got NO answer from ABDM itself — a timeout or a connection reset
    after sending (status 0), a 408, or a 5xx (a front proxy's 502/503/504, or a server error) — so ABDM may well have
    taken it and its answer may still arrive."""
    return action == AbdmAction.RETRY and (ex.status in (0, 408) or ex.status >= 500)


def final_error(ex: Exchange, action: AbdmAction, replaced: bool) -> str | None:
    """The ``last_error`` of a row that ends FAILED: CLOCK_SKEW for a 1016 with no replacement; NO_ANSWER when its last
    attempt got no answer (``ledger.answerable`` then still accepts ABDM's late answer); None when ABDM answered."""
    if action == AbdmAction.NEW_REQUEST_ID and not replaced:
        return "CLOCK_SKEW"
    return "NO_ANSWER" if no_answer(ex, action) else None


async def _may_replace(db: AsyncSession, request_id: uuid.UUID) -> bool:
    """P-19 (1016): only an ORIGINAL row gets an automatic replacement, and only one (the partial unique index on
    ``retry_of_request_id`` holds it); a replacement meeting 1016 again is CLOCK_SKEW for the operator."""
    old = await db.get(AbdmRequest, request_id)
    if old is None or old.retry_of_request_id is not None:
        return False
    if old.op == Op.ON_DISCOVER:
        # Review round 2 (Q-10, data I-4): a discovery reply is never replaced once its DISCOVER's budget is spent.
        from app.abdm.discovery import gate_on_discover
        if not await gate_on_discover(db, old):
            return False
    return (await db.execute(select(AbdmRequest.id).where(AbdmRequest.retry_of_request_id == request_id)
                             .limit(1))).first() is None


async def retry_as_new_row(db: AsyncSession, request_id: uuid.UUID, *, delay_seconds: float = 0) -> AbdmRequest:
    """A NEW ledger row with the same operation, links and body (``retry_of_request_id``): a new REQUEST-ID. At most one
    per row (database). Data M-6: a LINK_CARE_CONTEXT replacement carries the original's LINK_REQUESTED chains, so its
    success records the publications by itself."""
    from app.abdm.ledger import queue_call
    from app.abdm.models import AbdmCareContextEvent, CareContextEventKind
    old = await db.get(AbdmRequest, request_id)
    # Review round 2 (Q-10, data I-4): a replaced ON_DISCOVER still names the DISCOVER it answers, so its send gate
    # measures the budget from that DISCOVER's receipt — never from the replacement's own creation.
    new = await queue_call(db, old.op, read_body(old.body_encrypted) or {}, facility_id=old.facility_id,
                           order_id=old.order_id, care_context_id=old.care_context_id,
                           root_report_id=old.root_report_id, consent_artefact_id=old.consent_artefact_id,
                           transfer_id=old.transfer_id, link_token_id=old.link_token_id,
                           retry_of_request_id=old.id, delay_seconds=delay_seconds,
                           answers_callback_id=old.answers_callback_id)
    if old.op == Op.LINK_CARE_CONTEXT and old.care_context_id is not None:
        for root in (await db.execute(select(AbdmCareContextEvent.root_report_id).where(
                AbdmCareContextEvent.request_id == old.id,
                AbdmCareContextEvent.kind == CareContextEventKind.LINK_REQUESTED))).scalars():
            db.add(AbdmCareContextEvent(care_context_id=old.care_context_id, kind=CareContextEventKind.LINK_REQUESTED,
                                        root_report_id=root, request_id=new.id))
        await db.flush()
    return new


async def run_once(limit: int | None = None, *, stop=None) -> int:
    """One pass: at most ``limit`` (ABDM_DISPATCH_ROWS_PER_PASS) rows; returns early when ``stop`` is set."""
    handled = 0
    limit = limit if limit is not None else get_settings().ABDM_DISPATCH_ROWS_PER_PASS
    while handled < limit and not (stop is not None and stop.is_set()):
        c = await claim()
        if c is None:
            break
        handled += 1
        try:
            if c.throttle_expired:
                async with SessionLocal() as db, db.begin():
                    await db.execute(_fenced(c).values(status=AbdmRequestStatus.EXPIRED_THROTTLED, leased_until=None,
                                                       last_error="THROTTLED_TOO_LONG"))
                logger.warning("abdm request %s (%s) EXPIRED_THROTTLED", c.id, c.op.value)
                continue
            if c.attempts - c.throttles > get_settings().ABDM_MAX_ATTEMPTS:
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
