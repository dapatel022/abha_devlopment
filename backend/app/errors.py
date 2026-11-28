"""Errors and request logging.

One error shape everywhere: {"detail": {"code", "message", "field"}}.

★ NOTHING A CALLER SENT, AND NOTHING STORED, REACHES A LOG LINE OR AN ERROR BODY.
  - Validation errors never echo values, and never echo an unknown key NAME
    either (a caller can send {"9876543210": ...}).
  - Unexpected exceptions are logged as class name + SQLSTATE + the code location,
    WITHOUT the message or traceback text. ``hide_parameters`` only hides the
    parameter list: asyncpg puts up to 40 characters of a value it cannot encode
    into its own message, PostgreSQL puts values into DETAIL ("Key (x)=(...)",
    "Failing row contains (...)"), and ``logger.exception`` prints the whole
    chain. (Round-1 review, test_db_error_through_the_api_logs_no_values.)
  - The catch-all is an ASGI middleware, not ``exception_handler(Exception)``:
    Starlette's ServerErrorMiddleware RE-RAISES after calling that handler, so
    uvicorn logged every 500 a second time with the full traceback.
  - Access lines and error lines carry the ROUTE TEMPLATE (``/api/v1/members/{member_id}``),
    never the raw path or query string: paths are typed by callers and will carry bearer
    tokens (invite and result links) and identifiers. Run uvicorn with ``--no-access-log``.
"""

from __future__ import annotations

import logging
import time
import traceback
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("app.errors")
access_logger = logging.getLogger("app.access")

_APP_ROOT = Path(__file__).resolve().parent


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.field = field


def _body(code: str, message: str, field: str | None) -> dict:
    return {"detail": {"code": code, "message": message, "field": field}}


def describe_exception(exc: BaseException) -> str:
    """A log-safe description: class names, SQLSTATE and the innermost app frame.

    Never the message text — that is where values hide.
    """
    parts = [type(exc).__name__]
    orig = getattr(exc, "orig", None)
    if orig is not None:
        parts.append(type(orig).__name__)
        cause = getattr(orig, "__cause__", None)
        if cause is not None:
            parts.append(type(cause).__name__)
        sqlstate = getattr(orig, "sqlstate", None) or getattr(cause, "sqlstate", None)
        if sqlstate:
            parts.append(f"sqlstate={sqlstate}")
    frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename.startswith(str(_APP_ROOT))]
    if frames:
        f = frames[-1]
        parts.append(f"at {Path(f.filename).relative_to(_APP_ROOT.parent)}:{f.lineno} in {f.name}")
    return " ".join(parts)


def _route_template(scope: Scope) -> str:
    """The matched route's template, or "-" for unmatched paths. Never the raw path."""
    return getattr(scope.get("route"), "path", None) or "-"


class SafeErrorMiddleware:
    """Outermost app middleware: access line per request; unexpected exceptions
    become a generic 500 and a log-safe line, and are NOT re-raised."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status = {"code": 500, "sent": False}

        async def _send(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                status["sent"] = True
            await send(message)

        try:
            await self.app(scope, receive, _send)
        except Exception as exc:  # every unexpected error ends here, safely
            logger.error("unhandled error on %s %s: %s", scope["method"], _route_template(scope),
                         describe_exception(exc))
            if not status["sent"]:
                response = JSONResponse(status_code=500, content=_body("INTERNAL_ERROR", "Internal error", None))
                await response(scope, receive, _send)
        finally:
            # The ROUTE TEMPLATE, never the raw path: paths are typed by callers and could
            # carry an identifier. Unmatched paths are logged as "-".
            access_logger.info("%s %s %s %.1fms", scope["method"], _route_template(scope), status["code"],
                               (time.perf_counter() - started) * 1000)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=_body(exc.code, exc.message, exc.field))

    # NOTE: an AuditPolicyError that reaches this layer was raised by SERVER code (an audit
    # or outbox payload the service itself built), so it is a bug, not the caller's fault:
    # it falls through to SafeErrorMiddleware → logged with its class and location → 500.
    # Caller-supplied values are checked at the edge and answered with 400 there.

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()
        field = None
        # No field for unknown keys (the key name is caller text) or broken JSON (a character offset).
        if errors and errors[0].get("type") not in ("extra_forbidden", "json_invalid"):
            loc = [str(p) for p in errors[0].get("loc", ()) if p not in ("body", "query", "path", "header")]
            field = ".".join(loc) or None
        return JSONResponse(status_code=422, content=_body("VALIDATION_ERROR", "Request is not valid", field))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
        return JSONResponse(status_code=exc.status_code, content=_body(code, str(exc.detail), None))

    from sqlalchemy.exc import DBAPIError

    @app.exception_handler(DBAPIError)
    async def _database_error(request: Request, exc: DBAPIError) -> JSONResponse:
        # Backstop for NUL that no check caught (SQLSTATE 22021): a 422, never a 500. Anything else stays a 500
        # (SafeErrorMiddleware logs it safely).
        if is_nul_database_error(exc):
            return JSONResponse(status_code=422, content=_body("NUL_NOT_ALLOWED",
                                                              "The request contains a NUL character", None))
        raise exc

    app.add_middleware(SafeErrorMiddleware)


# ---------------------------------------------------------------- NUL characters (DONT-DO #33)
# PostgreSQL cannot store NUL (U+0000) in text. What is checked, exactly (plan 03 review round 3):
#   - the decoded PATH and QUERY values;
#   - JSON bodies (decoded: every key and string value, recursively) and URL-encoded FORM bodies (decoded), for any
#     method that carries one (DELETE too);
#   - NOT binary or multipart bodies (a PDF contains NUL bytes legitimately; upload routes validate their own content,
#     plan 04), and NOT the raw bytes (an escaped backslash followed by "u0000" is ordinary text).
# The check only NOTES a NUL; authentication runs first and raises it (``raise_if_nul`` in ``require_caller`` /
# ``require_session``), so an unauthenticated caller still gets 401. Anything that slips through (public routes, headers)
# reaches PostgreSQL as SQLSTATE 22021, which the handler below answers 422 — never 500. Control characters other than
# NUL are refused only where the text is a search term (``lab_list.build_query``: ``name``); headers have their own
# validators.

_JSON = ("application/json",)
_FORM = ("application/x-www-form-urlencoded",)


def _has_nul(value) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_has_nul(k) or _has_nul(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_has_nul(v) for v in value)
    return False


#: The app-wide body limit (``main.py``). A route that raises it takes FILES only (plan 04B round 1, C-1).
NORMAL_BODY_LIMIT = 1_048_576


def binary_upload(content_type: str, code: str):
    """Decorator (under the route decorator) for a route that raises the body limit: only ``content_type`` is accepted,
    and anything else is refused BEFORE the body is read — before sign-in, because the app-wide NUL check below would
    otherwise read and parse a JSON or form body of up to the raised limit for an unauthenticated caller (review
    round 1, C-1: one 24 MiB JSON body grew the process by 615 MB)."""
    def _mark(endpoint):
        endpoint.__binary_upload__ = (content_type, code)
        return endpoint
    return _mark


async def note_nul_bytes(request: Request) -> None:
    """App-wide dependency: records ``request.state.nul_found``; it never answers by itself (auth comes first) —
    except to refuse, unread, a body of the wrong type on a route that raised the body limit (C-1)."""
    import json
    from urllib.parse import parse_qsl

    from starlette.middleware.body_limit import MAX_BODY_SIZE_SCOPE_KEY

    found = "\x00" in request.scope.get("path", "") or any(
        "\x00" in key or "\x00" in value for key, value in request.query_params.multi_items())
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if getattr(request.scope.get("endpoint"), "__raw_body__", False):
        # Plan 06 security review C-2: the ABDM callback routes read their own body, in chunks, AFTER their header checks
        # (and store it encrypted, never into SQL text); nothing reads it before them.
        request.state.nul_found = found
        return
    upload = getattr(request.scope.get("endpoint"), "__binary_upload__", None)
    if upload is not None and content_type != upload[0]:
        raise ApiError(415, upload[1], f"Send the file as Content-Type: {upload[0]}", None)
    limit = request.scope.get(MAX_BODY_SIZE_SCOPE_KEY)   # set app-wide (1 MiB) and raised per route
    declared = request.headers.get("content-length", "")
    too_big = limit > NORMAL_BODY_LIMIT if limit is not None else (declared.isdigit()
                                                                   and int(declared) > NORMAL_BODY_LIMIT)
    if content_type in _JSON + _FORM and too_big:
        # Never parse a JSON or form body larger than the normal limit, anywhere (C-1).
        raise ApiError(415, "BODY_TYPE_NOT_ACCEPTED", "This route does not take a JSON or form body", None)
    if not found and content_type in _JSON + _FORM:
        body = await request.body()
        if body:
            text = body.decode("utf-8", errors="replace")
            if content_type in _JSON:
                try:
                    found = _has_nul(json.loads(text))
                except ValueError:
                    found = False  # not JSON: the route's own validation answers
            else:
                found = any("\x00" in k or "\x00" in v for k, v in parse_qsl(text, keep_blank_values=True))
    request.state.nul_found = found


def raise_if_nul(request: Request) -> None:
    if getattr(request.state, "nul_found", False):
        raise ApiError(422, "NUL_NOT_ALLOWED", "The request contains a NUL character", None)


def is_nul_database_error(exc: BaseException) -> bool:
    orig = getattr(exc, "orig", None)
    cause = getattr(orig, "__cause__", None)
    return (getattr(orig, "sqlstate", None) or getattr(cause, "sqlstate", None)) == "22021"
