"""``Cache-Control: no-store`` on every ``/api/v1`` answer (plan WEB task B8, ruling W-5).

★ Every API answer can carry patient data or a credential's effect, so no browser, proxy or shared cache may keep one —
  errors, 401s, the report downloads and the OpenAPI document included. A browser's back button and a shared family
  phone must not show an answer from the cache after a sign-out.
★ PURE ASGI: it rewrites only the response's start message (the headers). It never reads or buffers a body, so the
  streamed PDF downloads stay streamed. Any other Cache-Control a route set is replaced (one header, one value).
"""

from __future__ import annotations

PREFIX = "/api/v1"
_HEADER = b"cache-control"
_VALUE = b"no-store"


class NoStoreMiddleware:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if not (path == PREFIX or path.startswith(PREFIX + "/")):
            await self.app(scope, receive, send)
            return

        async def send_no_store(message) -> None:
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != _HEADER]
                message = {**message, "headers": [*headers, (_HEADER, _VALUE)]}
            await send(message)

        await self.app(scope, receive, send_no_store)
