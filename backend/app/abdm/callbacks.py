"""The callback receiver (P6-4, P6-5): ABDM posts to fixed paths under OUR base URL (``ABDM_CALLBACK_MOUNT`` + the
paths in ``operations.CALLBACK_PATHS``) — outside ``/api/v1`` and out of the public API schema.

★ FAIL CLOSED. A callback is DROPPED (metadata only, no body, never answered, never acted on) when: its bearer token
  is missing or does not VERIFY (review C-1: ``tokens.verifier`` — RS256 issuer/audience/expiry/signature; presence-only
  is allowed in local/test alone, the settings refuse it elsewhere); its body is over 256 KB or not a JSON object; its X-HIP-ID / X-HIU-ID is not the
  approved HFR id of an approved lab; or it answers a request (``response.requestId``) we never sent, already had
  answered, or sent for another facility. The verifier's keys and claims are OURS to configure until NHA publishes
  ABDM's (P6-6, ticket Q3) — Part B task B8 binds them; until then no real report may be served.
★ EVERY answer is 202 with an empty body — drops and repeats included — so a probe learns nothing.
★ DEDUPLICATION on the callback's own REQUEST-ID among callbacks NOT dropped (a partial unique index, ON CONFLICT DO
  NOTHING): a repeat writes nothing; a DROPPED one never uses up its id (review round 1, P-12) — ABDM's genuine delivery
  or retry with that id is processed.
★ DROPS ARE BOUNDED (review round 1, security minors / data M-10): every drop is counted per (minute, kind, reason) in
  ``abdm_callback_drop_counts``; only the first ABDM_DROPPED_ROWS_PER_MINUTE of a (minute, reason) keep a metadata row;
  a source address with more than ABDM_CALLBACK_FAILED_PER_IP_PER_MINUTE failed posts a minute is dropped RATE_LIMITED
  without its token being checked (``request.client`` — never a forwarded header; the proxy limit stays the first line).
★ The body is stored ENCRYPTED; the ABDM loop processes it later (``inbox``).
★ Public endpoints: the proxy must rate-limit ``/abdm/*`` per address and cap bodies at 256 KB (backend/README.md).
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid

from fastapi import APIRouter, Request, Response
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from app.abdm.models import AbdmCallback, AbdmCallbackStatus, AbdmDropReason
from app.abdm.operations import CALLBACK_PATHS, RESPONSE_KINDS, CallbackKind
from app.auth.deps import open_to_every_role
from app.config import get_settings
from app.errors import ApiError

logger = logging.getLogger(__name__)

MAX_CALLBACK_BYTES = 256 * 1024
#: Failed posts per source address in the current minute (this process): {address: (minute, count)}.
_failed_by_address: dict[str, tuple[int, int]] = {}
#: Reasons that mean "the caller did not authenticate" (they count toward the per-address limit).
UNAUTHENTICATED = frozenset({AbdmDropReason.NO_BEARER, AbdmDropReason.BAD_TOKEN, AbdmDropReason.TOKEN_EXPIRED,
                             AbdmDropReason.TOKEN_WRONG_AUDIENCE, AbdmDropReason.TOKEN_WRONG_ISSUER,
                             AbdmDropReason.TOKEN_LIFETIME})


def _minute() -> int:
    import time
    return int(time.time() // 60)


def _over_limit(address: str) -> bool:
    minute, count = _failed_by_address.get(address, (0, 0))
    return minute == _minute() and count >= get_settings().ABDM_CALLBACK_FAILED_PER_IP_PER_MINUTE


def _note_failure(address: str) -> None:
    minute, count = _failed_by_address.get(address, (0, 0))
    now = _minute()
    if len(_failed_by_address) > 10_000:                 # bounded memory: forget other minutes
        for key in [k for k, (m, _c) in _failed_by_address.items() if m != now]:
            _failed_by_address.pop(key, None)
    _failed_by_address[address] = (now, count + 1 if minute == now else 1)


def reset_limits_for_tests() -> None:
    _failed_by_address.clear()


def _response_request_id(body: object) -> uuid.UUID | None:
    if not isinstance(body, dict) or not isinstance(body.get("response"), dict):
        return None
    try:
        return uuid.UUID(str(body["response"].get("requestId")))
    except (ValueError, TypeError):
        return None


async def _read_capped(request: Request) -> bytes | None:
    """The body in chunks, stopping as soon as it passes MAX_CALLBACK_BYTES (None = too large; review C-2)."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_CALLBACK_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


async def receive(kind: CallbackKind, request: Request) -> Response:
    """Security review C-1/C-2: the CHEAP checks first — the bearer token (verified, ``tokens.verifier``), the request
    id and the facility header — with nothing read; then the declared length; then the body in chunks, capped."""
    from app.abdm.ledger import match_callback
    from app.abdm.readiness import served_facility
    from app.abdm.tokens import verifier
    from app.db import SessionLocal
    from app.security import contacts, crypto
    if not get_settings().ABDM_ENABLED:
        raise ApiError(404, "ABDM_OFF", "ABDM is switched off", None)
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
    header_id = (request.headers.get("request-id") or "").strip()[:64]
    facility = (request.headers.get("x-hip-id") or request.headers.get("x-hiu-id") or "").strip()[:64] or None
    address = request.client.host if request.client else "unknown"
    reason: AbdmDropReason | None
    if _over_limit(address):
        reason = AbdmDropReason.RATE_LIMITED               # not even the token is checked
    else:
        reason = AbdmDropReason.NO_BEARER if not token else await verifier().verify(token)
        if reason in UNAUTHENTICATED:
            _note_failure(address)
    if reason is None and not header_id:
        reason = AbdmDropReason.BAD_BODY
    if reason is None:
        async with SessionLocal() as db, db.begin():   # short: closed before the body is read (DONT-DO #46)
            if await served_facility(db, facility) is None:
                reason = AbdmDropReason.FOREIGN_FACILITY
    raw = b""
    declared = request.headers.get("content-length", "")
    if reason is None and declared.isdigit() and int(declared) > MAX_CALLBACK_BYTES:
        reason = AbdmDropReason.TOO_LARGE
    body: object = None
    if reason is None:
        read = await _read_capped(request)
        if read is None:
            reason = AbdmDropReason.TOO_LARGE
        else:
            raw = read
            try:
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                body = None
            if not isinstance(body, dict):
                reason = AbdmDropReason.BAD_BODY
    response_id = _response_request_id(body)
    async with SessionLocal() as db, db.begin():
        if header_id and (await db.execute(select(AbdmCallback.id).where(
                AbdmCallback.request_id == header_id, AbdmCallback.status != AbdmCallbackStatus.DROPPED).limit(1))
                ).first() is not None:
            return Response(status_code=202)               # a repeat of an accepted callback writes nothing (P6-4)
        if reason is None and kind in RESPONSE_KINDS:
            if response_id is None:
                reason = AbdmDropReason.UNKNOWN_REQUEST
            else:
                _row, reason = await match_callback(db, kind, response_id, facility)
        values = {"request_id": header_id or f"missing:{uuid.uuid4()}", "response_request_id": response_id,
                  "kind": kind, "facility_header": facility, "bearer_present": bool(token)}
        if reason is None:
            hf, ef = contacts.current_fingerprints()
            values.update(status=AbdmCallbackStatus.PENDING, body_encrypted=crypto.encrypt(raw.decode("utf-8")),
                          body_sha256=hashlib.sha256(raw).hexdigest(), hmac_key_fp=hf, enc_key_fp=ef)
            await db.execute(insert(AbdmCallback).values(**values).on_conflict_do_nothing(
                index_elements=["request_id"], index_where=text("status <> 'DROPPED'")))
        else:
            counted = await count_drop(db, kind, reason.value)
            if counted <= get_settings().ABDM_DROPPED_ROWS_PER_MINUTE:
                values.update(status=AbdmCallbackStatus.DROPPED, drop_reason=reason)
                await db.execute(insert(AbdmCallback).values(**values))
    if reason is not None:
        logger.info("abdm callback %s dropped: %s", kind.value, reason.value)
    return Response(status_code=202)


async def count_drop(db, kind: CallbackKind, reason: str) -> int:
    """Count one drop in this minute (the database's clock); returns the minute's count for that kind and reason."""
    from app.abdm.models import AbdmCallbackDropCount
    stmt = insert(AbdmCallbackDropCount).values(minute=func.date_trunc("minute", func.now()), kind=kind,
                                                reason=reason[:32], count=1)
    stmt = stmt.on_conflict_do_update(index_elements=["minute", "kind", "reason"],
                                      set_={"count": AbdmCallbackDropCount.count + 1})
    return (await db.execute(stmt.returning(AbdmCallbackDropCount.count))).scalar_one()


def _route(kind: CallbackKind):
    @open_to_every_role
    async def endpoint(request: Request) -> Response:
        return await receive(kind, request)
    endpoint.__raw_body__ = True      # review C-2: no app-wide dependency reads this body first
    endpoint.__name__ = f"abdm_callback_{kind.value.lower()}"
    return endpoint


def make_router() -> APIRouter:
    router = APIRouter(prefix=get_settings().ABDM_CALLBACK_MOUNT, include_in_schema=False, tags=["abdm"])
    for kind, path in CALLBACK_PATHS.items():
        router.add_api_route(path, _route(kind), methods=["POST"], status_code=202)
    return router
