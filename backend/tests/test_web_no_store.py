"""Plan WEB task B8 (W-5): ``Cache-Control: no-store`` on every ``/api/v1`` answer — every route, every method, errors and
401s included, the streamed PDF download still streamed; outside ``/api/v1`` nothing changes. Each test names the
mutation it kills."""

from __future__ import annotations

import re

from tests.abdm_helpers import all_routes
from tests.results_helpers import PDF, H, add_report, at_sample
from tests.test_patient_links import open_order

DUMMY = {"token": "onf_" + "x" * 43, "code": "CBC", "pincode": "560034"}


def _filled(path: str) -> str:
    return re.sub(r"\{([^}:]+)(?::[^}]*)?\}",
                  lambda m: DUMMY.get(m.group(1), "00000000-0000-0000-0000-000000000000"), path)


async def test_every_api_route_answers_no_store(client):
    """Each route under /api/v1 called with no credentials (GET as is, writes with an empty JSON body) answers with
    ``Cache-Control: no-store`` — whatever its status. *Kills:* a per-router decorator that misses routes."""
    from app.main import create_app
    seen = 0
    missing = []
    for route in all_routes(create_app()):
        path = getattr(route, "path", "")
        if not path.startswith("/api/v1"):
            continue
        for method in sorted(getattr(route, "methods", ()) or ()):
            if method == "HEAD":
                continue
            r = await client.request(method, _filled(path), json=None if method == "GET" else {})
            seen += 1
            if r.headers.get("cache-control") != "no-store":
                missing.append((method, path, r.status_code, r.headers.get("cache-control")))
    assert seen > 150, seen
    assert missing == []
    for extra in ("/api/v1/openapi.json", "/api/v1/no-such-route"):
        r = await client.get(extra)
        assert r.headers.get("cache-control") == "no-store", (extra, r.status_code)


async def test_file_download_still_streams_with_no_store(client, make_member_key, owner_conn):
    """A real report download: the whole PDF, its own Content-Length kept, ONE Cache-Control: no-store."""
    phone = "+919812367001"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    patient = await open_order(client, phone)
    link = (await client.post(f"/api/v1/patient/order/results/{rep['id']}/download-link", headers=patient)).json()
    r = await client.get(link["url"])
    assert r.status_code == 200 and r.content == PDF
    assert r.headers.get_list("cache-control") == ["no-store"]
    assert r.headers["content-length"] == str(len(PDF)) and r.headers["content-type"] == "application/pdf"


async def test_the_middleware_never_buffers_a_body():
    """Pure ASGI: every body message passes through as it came (three chunks stay three, ``more_body`` kept) and only
    the start message's headers change. *Kills:* a middleware that collects the body (BaseHTTPMiddleware-style)."""
    from app.no_store import NoStoreMiddleware

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/pdf"), (b"Cache-Control", b"max-age=60")]})
        for i in range(3):
            await send({"type": "http.response.body", "body": b"chunk%d" % i, "more_body": i < 2})

    sent = []

    async def send(message):
        sent.append(message)

    await NoStoreMiddleware(app)({"type": "http", "path": "/api/v1/files/onf_x"}, None, send)
    assert [m["type"] for m in sent] == ["http.response.start"] + ["http.response.body"] * 3
    assert [m.get("more_body") for m in sent[1:]] == [True, True, False]
    assert sent[0]["headers"] == [(b"content-type", b"application/pdf"), (b"cache-control", b"no-store")]


async def test_health_unaffected(client):
    for path in ("/health", "/ready"):
        r = await client.get(path)
        assert "cache-control" not in r.headers, (path, r.headers)
