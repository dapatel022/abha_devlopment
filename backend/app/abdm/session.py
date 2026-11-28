"""The gateway session token (P6-9): kept in memory per process, renewed ``ABDM_TOKEN_REFRESH_MARGIN_SECONDS`` before
``expiresIn`` runs out (never on a fixed timer), one renewal at a time. Never stored, never logged.

SESSION calls are NOT written to the request ledger: their body is the client secret (ledger Ruling A3-2)."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable

import httpx

from app.config import get_settings


class SessionError(RuntimeError):
    """The gateway refused or failed the session call (the class only; never the body)."""


class SessionCache:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._token: str | None = None
        self._renew_at = 0.0
        self._lock = asyncio.Lock()

    def invalidate(self) -> None:
        self._token = None
        self._renew_at = 0.0

    async def token(self, http: httpx.AsyncClient) -> str:
        if self._token is not None and self._clock() < self._renew_at:
            return self._token
        async with self._lock:
            if self._token is not None and self._clock() < self._renew_at:
                return self._token
            from app.abdm.headers import build_headers
            from app.abdm.operations import SPECS, Op
            s = get_settings()
            spec = SPECS[Op.SESSION]
            secret = s.ABDM_CLIENT_SECRET.get_secret_value() if s.ABDM_CLIENT_SECRET else ""
            response = await http.request(
                spec.method, s.abdm_gateway_url + spec.path,
                headers=build_headers(request_id=uuid.uuid4(), cm_id=s.abdm_cm_id, token=None),
                json={"clientId": s.ABDM_CLIENT_ID, "clientSecret": secret, "grantType": "client_credentials"})
            if response.status_code // 100 != 2:
                raise SessionError(f"session refused (HTTP {response.status_code})")
            data = response.json()
            token, expires = data.get("accessToken"), data.get("expiresIn")
            if not isinstance(token, str) or not token or not isinstance(expires, (int, float)):
                raise SessionError("session answer without accessToken / expiresIn")
            self._token = token
            self._renew_at = self._clock() + max(float(expires) - s.ABDM_TOKEN_REFRESH_MARGIN_SECONDS, 0.0)
            return token
