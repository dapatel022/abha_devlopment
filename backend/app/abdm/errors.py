"""ABDM's error answers, parsed once (research §2.2; P6-3, P6-7, P6-8)."""

from __future__ import annotations

import contextlib
import enum
import json
import re
from dataclasses import dataclass, field


class AbdmAction(enum.StrEnum):
    RETRY = "RETRY"                    # the same REQUEST-ID, a fresh TIMESTAMP, later
    NEW_REQUEST_ID = "NEW_REQUEST_ID"  # a NEW ledger row (retry_of_request_id)
    FIX_REQUEST = "FIX_REQUEST"        # our request is wrong: the operator's FAILED list
    FIX_AUTH = "FIX_AUTH"              # renew the session (once), else the operator
    CANNOT_PROCEED = "CANNOT_PROCEED"
    ASK_SUPPORT = "ASK_SUPPORT"
    BACKOFF = "BACKOFF"                # ABDM-1022: pause the host
    BLOCKED = "BLOCKED"                # ABDM-1027: pause the host for 24 h


@dataclass(frozen=True)
class AbdmError:
    code: str | None
    http_status: int
    action: AbdmAction
    #: ABDM's own message: kept for the person (an inline M1 answer), NEVER logged or stored.
    message: str | None = field(default=None, repr=False)


_CODE = re.compile(r"\s*([A-Za-z]+-\d+)\s*:?\s*")


def _first(body: object) -> tuple[str | None, str | None]:
    if isinstance(body, list):
        return _first(body[0]) if body else (None, None)
    if not isinstance(body, dict):
        return None, None
    inner = body.get("error")
    if isinstance(inner, (dict, list)):
        return _first(inner)
    for code_key, message_key in (("code", "message"), ("errorCode", "errorMessage")):
        if code_key in body:
            code, message = body.get(code_key), body.get(message_key)
            return (str(code) if code is not None else None,
                    str(message) if isinstance(message, (str, int)) else None)
    return None, None


def _normalise(code: str | None) -> str | None:
    if not code:
        return None
    m = _CODE.fullmatch(code)
    return m.group(1).upper() if m else code.strip().rstrip(":").strip() or None


def _action(code: str | None, message: str | None, status: int) -> AbdmAction:
    from app.abdm.error_codes import ERROR_ACTIONS, ERROR_ACTIONS_BY_MESSAGE
    if code is not None:
        if message:
            for (c, prefix), action in ERROR_ACTIONS_BY_MESSAGE.items():
                if c == code and message.startswith(prefix):
                    return action
        if code in ERROR_ACTIONS:
            return ERROR_ACTIONS[code]
    if status >= 500 or status in (408,):
        return AbdmAction.RETRY
    if status == 429:
        return AbdmAction.BACKOFF
    if status == 401:
        return AbdmAction.FIX_AUTH
    return AbdmAction.FIX_REQUEST


def parse_error(http_status: int, body: bytes | None) -> AbdmError | None:
    """None for a 2xx. The code in the BODY is read before the status (a 404 can carry ABDM-1016)."""
    if 200 <= http_status < 300:
        return None
    code = message = None
    if body:
        with contextlib.suppress(ValueError, UnicodeDecodeError):
            code, message = _first(json.loads(body))
    code = _normalise(code)
    return AbdmError(code=code, http_status=http_status, action=_action(code, message, http_status), message=message)


def timeout_error() -> AbdmError:
    """A network error or timeout: no answer at all — retried like a 5xx (never for a NO_RETRY op)."""
    return AbdmError(code=None, http_status=0, action=AbdmAction.RETRY)
