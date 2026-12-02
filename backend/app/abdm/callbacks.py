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
  ``abdm_callback_drop_counts``; only the first ABDM_DROPPED_ROWS_PER_MINUTE of a (minute, reason) keep a metadata row.
★ NEVER LIMITED BEFORE AUTHENTICATION (coordinator ruling C-12): the token is ALWAYS verified, and a post whose token is
  valid always proceeds — genuine ABDM traffic (a revocation included) shares its source with attackers behind a proxy
  or ABDM's few gateway addresses. The per-source limit only cuts what a FAILED post costs us: past
  ABDM_CALLBACK_FAILED_PER_IP_PER_MINUTE failed posts a minute from one source, a further failed post writes no
  metadata row and no log line (it is counted as RATE_LIMITED). The source is ``request.client`` unless that hop is a
  configured ABDM_TRUSTED_PROXIES address, then the nearest untrusted X-Forwarded-For hop; unknown, or the proxy's own
  address → no limiting (fail open). The proxy's own rate limit stays the first line.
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


def source_address(request: Request) -> str | None:
    """C-12: the caller's address for the failure limit — ``request.client`` unless that hop is a TRUSTED proxy
    (ABDM_TRUSTED_PROXIES), then the nearest X-Forwarded-For hop that is not a trusted proxy. None (no limiting) when
    it cannot be known or is a proxy's own address."""
    import ipaddress
    trusted = set(get_settings().ABDM_TRUSTED_PROXIES)
    peer = request.client.host if request.client else None
    if not peer:
        return None
    if peer not in trusted:
        return peer
    hops = [h.strip() for h in (request.headers.get("x-forwarded-for") or "").split(",") if h.strip()]
    for hop in reversed(hops):
        if hop in trusted:
            continue
        try:
            return str(ipaddress.ip_address(hop))
        except ValueError:
            return None                                    # unreadable: fail open
    return None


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
    source = source_address(request)
    reason: AbdmDropReason | None = AbdmDropReason.NO_BEARER if not token else await verifier().verify(token)
    quiet = False                     # C-12: a failed post from a source over its limit costs no row and no log line
    if reason in UNAUTHENTICATED and source is not None:
        quiet = _over_limit(source)
        _note_failure(source)
    if reason is None and not header_id:
        reason = AbdmDropReason.BAD_BODY
    if reason is None:
        async with SessionLocal() as db, db.begin():   # short: closed before the body is read (DONT-DO #46)
            if await served_facility(db, facility) is None and not (
                    kind == CallbackKind.CONSENT_HIP_NOTIFY and await _holds_artefacts_of(db, facility)):
                # Review round 2 (security M-1): a consent notice for a facility whose artefacts we hold is received
                # even while its lab's HFR id is not in force — a revocation is always recorded (consent.py).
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
    if reason is None and get_settings().ABDM_CALLBACK_TOKEN_VERIFY == "JWT" and \
            get_settings().ABDM_TOKEN_REPLAY_STORE == "DATABASE":
        reason = await _replayed(token, _binding(kind, request, header_id, body))
    response_id = _response_request_id(body)
    async with SessionLocal() as db, db.begin():
        # Q-16: a replayed token is recorded as a drop even when it reuses an accepted callback's request id.
        if reason is not AbdmDropReason.TOKEN_REPLAYED and header_id and (await db.execute(select(AbdmCallback.id).where(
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
        elif quiet:
            await count_drop(db, kind, AbdmDropReason.RATE_LIMITED.value)
        else:
            counted = await count_drop(db, kind, reason.value)
            if counted <= get_settings().ABDM_DROPPED_ROWS_PER_MINUTE:
                values.update(status=AbdmCallbackStatus.DROPPED, drop_reason=reason)
                await db.execute(insert(AbdmCallback).values(**values))
    if reason is not None and not quiet:
        logger.info("abdm callback %s dropped: %s", kind.value, reason.value)
    return Response(status_code=202)


async def _holds_artefacts_of(db, facility: str | None) -> bool:
    from app.abdm.models import AbdmConsentArtefact
    if not facility:
        return False
    return (await db.execute(select(AbdmConsentArtefact.id).where(AbdmConsentArtefact.facility_id == facility)
                             .limit(1))).first() is not None


def _binding(kind: CallbackKind, request: Request, header_id: str, body: dict) -> str:
    """Review round 2 (Q-16): WHAT a token was used for — the callback kind (its path), the facility headers
    (X-HIP-ID, X-HIU-ID, X-CM-ID, each as sent), the REQUEST-ID and the digest of the body's CANONICAL JSON (a
    re-delivery re-serialised with other spacing or key order is the same callback) — as one digest."""
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    parts = [kind.value, *((request.headers.get(h) or "").strip() for h in ("x-hip-id", "x-hiu-id", "x-cm-id")),
             header_id, hashlib.sha256(canonical).hexdigest()]
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


async def _replayed(token: str, binding: str) -> AbdmDropReason | None:
    """Review round 2 (Q-14 — B8's replay defence; Q-16): a VERIFIED token is remembered with the digest of what it was
    used for (``_binding``: kind, facility headers, request id, body) until it expires; the same token used for
    ANYTHING else is a replay (TOKEN_REPLAYED). The very same callback again is ABDM's re-delivery (the request-id
    dedupe answers it). UNCONFIRMED: whether ABDM issues one token per callback — if a real token covers several
    callbacks, Part B (B8) must key this store differently."""
    from app.abdm.models import AbdmCallbackTokenSeen
    from app.abdm.tokens import expiry_of
    from app.db import SessionLocal
    s = get_settings()
    token_sha = hashlib.sha256(token.encode()).hexdigest()
    exp = expiry_of(token)
    async with SessionLocal() as db, db.begin():
        # Review round 3 (T-3, security I-4; DONT-DO #30): the token's expiry is checked on the DATABASE clock too, read
        # once in THIS transaction — a host clock running behind can never accept a token the store would already have
        # forgotten.
        db_now = float((await db.execute(text("SELECT extract(epoch FROM now())"))).scalar_one())
        if db_now > exp + s.ABDM_CALLBACK_TOKEN_LEEWAY_SECONDS:
            return AbdmDropReason.TOKEN_EXPIRED
        # Kept until greatest(exp, now) + the longest lifetime + leeway + 5 minutes (database clock): never forgotten
        # while the API could still accept it, whichever clock is ahead.
        keep = int(s.ABDM_CALLBACK_TOKEN_MAX_LIFETIME_SECONDS) + int(s.ABDM_CALLBACK_TOKEN_LEEWAY_SECONDS) + 300
        stored = (await db.execute(insert(AbdmCallbackTokenSeen).values(
            token_sha256=token_sha, binding_sha256=binding,
            expires_at=func.greatest(func.to_timestamp(exp), func.now()) + text(f"make_interval(secs => {keep})"))
            .on_conflict_do_nothing(index_elements=["token_sha256"]).returning(AbdmCallbackTokenSeen.token_sha256))
        ).scalar_one_or_none()
        if stored is not None:
            return None
        seen = (await db.execute(select(AbdmCallbackTokenSeen.binding_sha256).where(
            AbdmCallbackTokenSeen.token_sha256 == token_sha))).scalar_one()
    return None if seen == binding else AbdmDropReason.TOKEN_REPLAYED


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
