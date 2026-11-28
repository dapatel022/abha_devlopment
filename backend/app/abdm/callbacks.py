"""The callback receiver (P6-4, P6-5): ABDM posts to fixed paths under OUR base URL (``ABDM_CALLBACK_MOUNT`` + the
paths in ``operations.CALLBACK_PATHS``) — outside ``/api/v1`` and out of the public API schema.

★ FAIL CLOSED. A callback is DROPPED (metadata only, no body, never answered, never acted on) when: it has no
  ``Authorization: Bearer <non-empty>``; its body is over 256 KB or not a JSON object; its X-HIP-ID / X-HIU-ID is not the
  approved HFR id of an approved lab; or it answers a request (``response.requestId``) we never sent, already had
  answered, or sent for another facility. The token's SIGNATURE is not checked yet (P6-6: NHA publishes no key — Part B,
  B8); until then no real report may be served.
★ EVERY answer is 202 with an empty body — drops and repeats included — so a probe learns nothing.
★ DEDUPLICATION on the callback's own REQUEST-ID (unique index, ON CONFLICT DO NOTHING): a repeat writes nothing.
★ The body is stored ENCRYPTED; the ABDM loop processes it later (``inbox``).
★ Public endpoints: the proxy must rate-limit ``/abdm/*`` per address and cap bodies at 256 KB (backend/README.md).
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid

from fastapi import APIRouter, Request, Response
from sqlalchemy.dialects.postgresql import insert

from app.abdm.models import AbdmCallback, AbdmCallbackStatus, AbdmDropReason
from app.abdm.operations import CALLBACK_PATHS, RESPONSE_KINDS, CallbackKind
from app.auth.deps import open_to_every_role
from app.config import get_settings
from app.errors import ApiError

logger = logging.getLogger(__name__)

MAX_CALLBACK_BYTES = 256 * 1024


def _response_request_id(body: object) -> uuid.UUID | None:
    if not isinstance(body, dict) or not isinstance(body.get("response"), dict):
        return None
    try:
        return uuid.UUID(str(body["response"].get("requestId")))
    except (ValueError, TypeError):
        return None


async def receive(kind: CallbackKind, request: Request) -> Response:
    from app.abdm.ledger import match_callback
    from app.abdm.readiness import served_facility
    from app.db import SessionLocal
    from app.security import contacts, crypto
    if not get_settings().ABDM_ENABLED:
        raise ApiError(404, "ABDM_OFF", "ABDM is switched off", None)
    auth = request.headers.get("authorization", "")
    bearer = auth[:7].lower() == "bearer " and bool(auth[7:].strip())
    header_id = (request.headers.get("request-id") or "").strip()[:64]
    facility = (request.headers.get("x-hip-id") or request.headers.get("x-hiu-id") or "").strip()[:64] or None
    raw = await request.body()
    reason: AbdmDropReason | None = None
    body: object = None
    if not bearer:
        reason = AbdmDropReason.NO_BEARER
    elif len(raw) > MAX_CALLBACK_BYTES:
        reason = AbdmDropReason.TOO_LARGE
    elif not header_id:
        reason = AbdmDropReason.BAD_BODY
    else:
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            body = None
        if not isinstance(body, dict):
            reason = AbdmDropReason.BAD_BODY
    response_id = _response_request_id(body)
    async with SessionLocal() as db, db.begin():
        if reason is None and await served_facility(db, facility) is None:
            reason = AbdmDropReason.FOREIGN_FACILITY
        if reason is None and kind in RESPONSE_KINDS:
            if response_id is None:
                reason = AbdmDropReason.UNKNOWN_REQUEST
            else:
                _row, reason = await match_callback(db, response_id, facility)
        values = {"request_id": header_id or f"missing:{uuid.uuid4()}", "response_request_id": response_id,
                  "kind": kind, "facility_header": facility, "bearer_present": bearer}
        if reason is None:
            text_ = raw.decode("utf-8")
            hf, ef = contacts.current_fingerprints()
            values.update(status=AbdmCallbackStatus.PENDING, body_encrypted=crypto.encrypt(text_),
                          body_sha256=hashlib.sha256(raw).hexdigest(), hmac_key_fp=hf, enc_key_fp=ef)
        else:
            values.update(status=AbdmCallbackStatus.DROPPED, drop_reason=reason)
        await db.execute(insert(AbdmCallback).values(**values).on_conflict_do_nothing(index_elements=["request_id"]))
    if reason is not None:
        logger.info("abdm callback %s dropped: %s", kind.value, reason.value)
    return Response(status_code=202)


def _route(kind: CallbackKind):
    @open_to_every_role
    async def endpoint(request: Request) -> Response:
        return await receive(kind, request)
    endpoint.__name__ = f"abdm_callback_{kind.value.lower()}"
    return endpoint


def make_router() -> APIRouter:
    router = APIRouter(prefix=get_settings().ABDM_CALLBACK_MOUNT, include_in_schema=False, tags=["abdm"])
    for kind, path in CALLBACK_PATHS.items():
        router.add_api_route(path, _route(kind), methods=["POST"], status_code=202)
    return router
