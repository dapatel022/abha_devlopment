"""Sending to ABDM (P6-3, P6-7, P6-9, P6-10).

``call`` makes ONE HTTP exchange with the right headers and the session token (a 401 on a SAFE op renews the session and
re-sends ONCE; on a NO_RETRY op it goes straight back). ``send_sync`` is for sync ops called inline (M1 verification, the
bridge check, certificates): it checks the host pause, writes a ledger row in its own short transaction (NO body for a
NO_RETRY op — an OTP is never stored), sends with NO transaction open (DONT-DO #46), and records DONE / FAILED.

★ Never logs a body, a token, a URL path with values, or ABDM's message — only op names, statuses and codes.
★ Tests replace the transport (``set_transport_for_tests``) with the in-process fake gateway; nothing here ever
  contacts a real ABDM host in the suite.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field

import httpx
from sqlalchemy import func, update

from app.abdm.errors import AbdmAction, AbdmError, parse_error, timeout_error
from app.abdm.headers import build_headers
from app.abdm.operations import NO_RETRY, SPECS, Op
from app.abdm.session import SessionCache, SessionError
from app.config import get_settings

logger = logging.getLogger(__name__)

_transport: httpx.AsyncBaseTransport | None = None
_session = SessionCache()


def set_transport_for_tests(transport: httpx.AsyncBaseTransport | None) -> None:
    global _transport
    _transport = transport


def transport() -> httpx.AsyncBaseTransport | None:
    return _transport


def reset_for_tests() -> None:
    """A fresh session and certificate cache (between tests and fake-gateway restarts)."""
    global _session
    _session = SessionCache()
    import sys
    verification = sys.modules.get("app.abdm.verification")
    if verification is not None:
        verification.reset_cache()


def proxy() -> str | None:
    """Review round 1 (security minor M-6): only an EXPLICIT proxy (ABDM_HTTP_PROXY) — never HTTP(S)_PROXY from the
    environment."""
    return get_settings().ABDM_HTTP_PROXY or None


def _http() -> httpx.AsyncClient:
    extra = {"proxy": proxy()} if proxy() and _transport is None else {}
    return httpx.AsyncClient(transport=_transport, timeout=get_settings().ABDM_HTTP_TIMEOUT_SECONDS,
                             follow_redirects=False, trust_env=False, **extra)


def base_url(op: Op) -> str:
    s = get_settings()
    return s.abdm_gateway_url if SPECS[op].host == "gateway" else s.abdm_abha_url


@dataclass
class Exchange:
    status: int                 # 0 = no answer (network error / timeout)
    body: bytes | None = field(default=None, repr=False)
    error: AbdmError | None = None


async def call(op: Op, body: dict | None, *, request_id: uuid.UUID, facility_id: str | None = None,
               link_token: str | None = None, x_token: str | None = None, t_token: str | None = None) -> Exchange:
    """Task A12: ONE deadline (ABDM_HTTP_TIMEOUT_SECONDS) over the session and the request — httpx's own timeout is per
    read, so a gateway that drips bytes could otherwise hold the ABDM loop indefinitely."""
    import asyncio
    try:
        async with asyncio.timeout(float(get_settings().ABDM_HTTP_TIMEOUT_SECONDS)):
            return await _call(op, body, request_id=request_id, facility_id=facility_id, link_token=link_token,
                               x_token=x_token, t_token=t_token)
    except TimeoutError:
        logger.warning("abdm %s: no answer within the deadline", op.value)
        return Exchange(0, None, timeout_error())


async def _call(op: Op, body: dict | None, *, request_id: uuid.UUID, facility_id: str | None,
                link_token: str | None, x_token: str | None, t_token: str | None) -> Exchange:
    spec = SPECS[op]
    s = get_settings()
    url = base_url(op) + spec.path
    hip = facility_id if spec.facility_header == "hip" else None
    hiu = facility_id if spec.facility_header == "hiu" else None
    content = json.dumps(body, separators=(",", ":"), sort_keys=True).encode() if body is not None else None
    async with _http() as http:
        for attempt in (1, 2):
            try:
                token = await _session.token(http)
            except (SessionError, httpx.HTTPError, ValueError) as exc:
                logger.warning("abdm %s: no gateway session (%s)", op.value, type(exc).__name__)
                return Exchange(0, None, timeout_error())
            headers = build_headers(request_id=request_id, cm_id=s.abdm_cm_id, token=token, hip_id=hip, hiu_id=hiu,
                                    link_token=link_token, x_token=x_token)
            if content is not None:
                headers["Content-Type"] = "application/json"
            if t_token is not None:
                headers["T-token"] = f"Bearer {t_token}"   # the M1 login T-token — header name UNCONFIRMED (A7-2; B3)
            try:
                response = await http.request(spec.method, url, headers=headers, content=content)
            except httpx.HTTPError as exc:
                logger.warning("abdm %s: no answer (%s)", op.value, type(exc).__name__)
                return Exchange(0, None, timeout_error())
            if response.status_code == 401:
                # P6-9: a 401 on a SAFE op renews the session and re-sends ONCE. Review round 3 (found by the live
                # check): on a never-retried op the dead session is dropped too, so the NEXT request renews it.
                _session.invalidate()
                if attempt == 1 and op not in NO_RETRY:
                    continue
            return Exchange(response.status_code, response.content,
                            parse_error(response.status_code, response.content))
    raise AssertionError("unreachable")


@dataclass
class SyncResult:
    status: int
    json: dict | list | None = field(default=None, repr=False)
    error: AbdmError | None = None
    request_id: uuid.UUID | None = None


def paused_result() -> SyncResult:
    return SyncResult(503, None, AbdmError(code="ABDM_PAUSED", http_status=503, action=AbdmAction.BACKOFF))


async def send_sync(op: Op, body: dict | None, *, facility_id: str | None = None, x_token: str | None = None,
                    t_token: str | None = None, order_id: uuid.UUID | None = None) -> SyncResult:
    from app.abdm import backoff
    from app.abdm.ledger import body_columns
    from app.abdm.models import AbdmRequest, AbdmRequestStatus
    from app.db import SessionLocal
    spec = SPECS[op]
    if spec.mode != "sync":
        raise ValueError(f"{op.value} answers by callback: queue it")
    async with SessionLocal() as db, db.begin():
        if await backoff.paused_until(db, spec.host) is not None:
            return paused_result()
        row = AbdmRequest(op=op, facility_id=facility_id, order_id=order_id, status=AbdmRequestStatus.SENDING,
                          attempts=1, **({} if op in NO_RETRY or body is None else body_columns(body)))
        db.add(row)
        await db.flush()
        request_id = row.id
    exchange = await call(op, body, request_id=request_id, facility_id=facility_id, x_token=x_token, t_token=t_token)
    async with SessionLocal() as db, db.begin():
        ok = exchange.error is None and exchange.status // 100 == 2
        await db.execute(update(AbdmRequest).where(AbdmRequest.id == request_id).values(
            status=AbdmRequestStatus.DONE if ok else AbdmRequestStatus.FAILED, sent_at=func.now(),
            answered_at=func.now() if ok else None, http_status=exchange.status or None,
            error_code=exchange.error.code if exchange.error else None,
            error_action=exchange.error.action.value if exchange.error else None))
        # Review round 3 (data M-3): the inline calls feed the SAME host state as the dispatcher — a timeout counts
        # toward the timeout pause, a 1016 toward the CLOCK_SKEW pause, any answer as before.
        if exchange.status == 0:
            await backoff.record_timeout(db, spec.host)
        elif (exchange.error is not None and exchange.error.action == AbdmAction.NEW_REQUEST_ID
              and await backoff.record_1016(db, spec.host)):
            logger.warning("abdm host %s paused: CLOCK_SKEW (ABDM-1016 again and again)", spec.host)
        if exchange.status:
            await backoff.record_outcome(db, spec.host, exchange.error)
    parsed = None
    if exchange.body:
        try:
            parsed = json.loads(exchange.body)
        except ValueError:
            parsed = None
    return SyncResult(exchange.status if exchange.status else 503, parsed, exchange.error, request_id)
