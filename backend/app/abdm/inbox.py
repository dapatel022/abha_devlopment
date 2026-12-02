"""Processing the inbox (P6-4, P6-21): the ABDM loop claims PENDING callbacks in receipt order (DISCOVER first: ABDM
allows 10 s), decrypts the body and runs the kind's handler in ONE transaction; a response-kind row marks its ledger row
ANSWERED in the same transaction. A handler may ask to be retried later (``retry_later``, the reorder wait) or drop the
row (``drop``, e.g. a discovery answered too late). Failures are retried with back-off, then FAILED. Each pass also
moves ACCEPTED ledger rows older than ABDM_CALLBACK_WAIT_MINUTES to NO_ANSWER (the operator's list).

Review round 1: the inbox runs in LANES (``kinds``): discovery (DISCOVER, LINK_INIT, LINK_CONFIRM) apart from everything
else, so a revocation is never queued behind discoveries (P-14) and neither waits behind an outgoing call (P-19). An
answer whose ledger row waits to RETRY is processed and cancels the retry (P-16); a kind that is not its request's
answer kind is dropped KIND_MISMATCH; the final fenced update must match, else NOTHING the handler did is committed
(security minor M-7)."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import case, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm.models import AbdmCallback, AbdmCallbackStatus, AbdmDropReason, AbdmRequest, AbdmRequestStatus
from app.abdm.operations import RESPONSE_KINDS, CallbackKind
from app.config import get_settings
from app.db import SessionLocal
from app.security import crypto

logger = logging.getLogger(__name__)

Handler = Callable[[AsyncSession, AbdmCallback, dict], Awaitable[None]]
HANDLERS: dict[CallbackKind, Handler] = {}
LEASE_SECONDS = 60


class RetryLater(Exception):
    def __init__(self, seconds: float) -> None:
        super().__init__(seconds)
        self.seconds = seconds


class FenceLost(Exception):
    """The callback row was re-claimed by another worker while its handler ran: the whole transaction is rolled back."""


#: Review round 1 (P-14): the discovery lane's kinds (ABDM's 10-second budget; the rest never waits behind them).
DISCOVERY_KINDS = frozenset({CallbackKind.DISCOVER, CallbackKind.LINK_INIT, CallbackKind.LINK_CONFIRM})


class Drop(Exception):
    def __init__(self, reason: AbdmDropReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


def register_callback(kind: CallbackKind) -> Callable[[Handler], Handler]:
    def _decorate(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn
    return _decorate


def retry_later(row: AbdmCallback, seconds: float) -> None:
    """Called by a handler: process this row again in ``seconds`` (its transaction is rolled back)."""
    raise RetryLater(seconds)


def drop(row: AbdmCallback, reason: AbdmDropReason) -> None:
    raise Drop(reason)


def answer_status(body: dict) -> str:
    error = body.get("error")
    if isinstance(error, dict) and error.get("code"):
        return str(error["code"])[:32]
    ack = body.get("acknowledgement")
    if isinstance(ack, dict) and ack.get("status"):
        return str(ack["status"])[:32]
    return str(body.get("status") or "SUCCESS")[:32]


async def sweep_no_answer() -> int:
    minutes = int(get_settings().ABDM_CALLBACK_WAIT_MINUTES)
    async with SessionLocal() as db, db.begin():
        result = await db.execute(update(AbdmRequest).where(
            AbdmRequest.status == AbdmRequestStatus.ACCEPTED,
            AbdmRequest.sent_at < func.now() - text(f"make_interval(mins => {minutes})"))
            .values(status=AbdmRequestStatus.NO_ANSWER))
        return result.rowcount or 0


@dataclass
class _Claimed:
    id: uuid.UUID
    attempts: int


async def _claim(kinds: frozenset | None = None, exclude: frozenset | None = None) -> _Claimed | None:
    async with SessionLocal() as db, db.begin():
        q = select(AbdmCallback.id, AbdmCallback.attempts).where(
            AbdmCallback.status == AbdmCallbackStatus.PENDING, AbdmCallback.available_at <= func.now(),
            or_(AbdmCallback.leased_until.is_(None), AbdmCallback.leased_until < func.now()))
        if kinds is not None:
            q = q.where(AbdmCallback.kind.in_(tuple(kinds)))
        if exclude is not None:
            q = q.where(AbdmCallback.kind.not_in(tuple(exclude)))
        row = (await db.execute(
            q.order_by(case((AbdmCallback.kind == CallbackKind.DISCOVER, 0), else_=1), AbdmCallback.received_at,
                       AbdmCallback.id)
            .limit(1).with_for_update(skip_locked=True))).first()
        if row is None:
            return None
        attempts = row.attempts + 1
        await db.execute(update(AbdmCallback).where(AbdmCallback.id == row.id).values(
            attempts=attempts, leased_until=func.now() + text(f"make_interval(secs => {LEASE_SECONDS})")))
        return _Claimed(row.id, attempts)


def _fenced(c: _Claimed):
    return update(AbdmCallback).where(AbdmCallback.id == c.id, AbdmCallback.attempts == c.attempts,
                                      AbdmCallback.status == AbdmCallbackStatus.PENDING)


async def _process(c: _Claimed) -> None:
    async with SessionLocal() as db, db.begin():
        row = await db.get(AbdmCallback, c.id)
        if row is None or row.attempts != c.attempts or row.status != AbdmCallbackStatus.PENDING:
            return
        body = json.loads(crypto.decrypt(row.body_encrypted))
        ledger_row = None
        if row.kind in RESPONSE_KINDS and row.response_request_id is not None:
            from app.abdm.ledger import answerable
            from app.abdm.operations import SPECS
            ledger_row = (await db.execute(select(AbdmRequest).where(AbdmRequest.id == row.response_request_id)
                                           .with_for_update())).scalar_one_or_none()
            if ledger_row is not None and SPECS[ledger_row.op].answer_kind != row.kind:
                raise Drop(AbdmDropReason.KIND_MISMATCH)      # P-16: an answer of another kind changes nothing
            if ledger_row is not None and ledger_row.status == AbdmRequestStatus.SENDING and not (
                    await db.execute(select(AbdmRequest.leased_until < func.now()).where(
                        AbdmRequest.id == ledger_row.id))).scalar_one():
                # Our "accepted" bookkeeping has not committed yet (Ruling A3-3). Review round 2 (data M-4): once the
                # sender's lease has EXPIRED (its worker died after sending), the answer is processed — never retried
                # every second while the host is paused.
                raise RetryLater(1)
            if ledger_row is None or not answerable(ledger_row):
                raise Drop(AbdmDropReason.ALREADY_ANSWERED if ledger_row is not None
                           and ledger_row.status == AbdmRequestStatus.ANSWERED else AbdmDropReason.UNKNOWN_REQUEST)
        handler = HANDLERS.get(row.kind)
        if handler is not None:
            await handler(db, row, body)
        elif row.kind not in RESPONSE_KINDS:
            raise LookupError("NO_HANDLER")
        if ledger_row is not None:
            # An answer during the RETRY WAIT (QUEUED) also ends the row: the retry is cancelled (P-16).
            await db.execute(update(AbdmRequest).where(AbdmRequest.id == ledger_row.id).values(
                status=AbdmRequestStatus.ANSWERED, answered_at=func.now(), answered_by_callback_id=row.id,
                answer_status=answer_status(body), leased_until=None))
        done = await db.execute(_fenced(c).values(status=AbdmCallbackStatus.DONE, processed_at=func.now(),
                                                  leased_until=None, last_error=None))
        if done.rowcount != 1:
            raise FenceLost(str(c.id))           # rolls back EVERYTHING the handler did (security minor M-7)


async def _after(c: _Claimed, values: dict) -> None:
    async with SessionLocal() as db, db.begin():
        await db.execute(_fenced(c).values(**values))


def load_handlers() -> None:
    """Register every callback handler (they register on import). Found by the coordinator's full run, 2026-12-02: a
    process that ran the inbox without having imported ``app.abdm.linking`` marked an ON_GENERATE_TOKEN answer DONE and
    dropped its link token silently — only the worker module imported the handlers. Idempotent (modules import once)."""
    from app.abdm import worker as _worker  # noqa: F401 — imports consent, discovery, linking and publish


async def run_once(limit: int = 20, *, kinds: frozenset | None = None, exclude: frozenset | None = None,
                   sweep: bool = True) -> int:
    """One pass; ``kinds`` / ``exclude`` choose the lane (None: every kind — the tests' drain)."""
    from app.errors import describe_exception
    load_handlers()
    handled = await sweep_no_answer() if sweep else 0
    for _ in range(limit):
        c = await _claim(kinds, exclude)
        if c is None:
            break
        handled += 1
        try:
            await _process(c)
        except FenceLost:
            logger.warning("abdm callback %s was taken over while processing; nothing committed", c.id)
        except RetryLater as later:
            await _after(c, {"available_at": func.now() + text(f"make_interval(secs => {float(later.seconds)})"),
                             "leased_until": None})
        except Drop as dropped:
            await _after(c, {"status": AbdmCallbackStatus.DROPPED, "drop_reason": dropped.reason,
                             "body_encrypted": None, "body_sha256": None, "leased_until": None,
                             "processed_at": func.now()})
            logger.info("abdm callback %s dropped while processing: %s", c.id, dropped.reason.value)
        except Exception as exc:
            failed = c.attempts >= get_settings().ABDM_MAX_ATTEMPTS
            delay = min(5 * 2 ** (c.attempts - 1), 300)
            values: dict = {"last_error": type(exc).__name__[:200] if not isinstance(exc, LookupError)
                            else str(exc)[:200], "leased_until": None}
            if failed:
                values.update(status=AbdmCallbackStatus.FAILED, processed_at=func.now())
            else:
                values["available_at"] = func.now() + text(f"make_interval(secs => {delay})")
            await _after(c, values)
            (logger.error if failed else logger.warning)("abdm callback %s attempt %d failed: %s", c.id, c.attempts,
                                                         describe_exception(exc))
    return handled
