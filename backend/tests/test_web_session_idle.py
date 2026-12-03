"""Plan WEB task B4 (W-4): a dashboard session ends after 30 idle minutes on the server. ONE rule
(``people.service.session_live_clause``) for every session check and the download re-check; the touch happens once,
after the check passed, at most once a minute by the database clock, in its own short transaction; background routes
(decided by the ROUTE) never keep a session alive. Each test names the mutation it kills. Time is moved by setting
``last_seen_at`` back as the owner — never by waiting."""

from __future__ import annotations

from sqlalchemy import text

from tests.orders_helpers import B, key_headers, place, staff_session, world
from tests.results_helpers import H, add_report, at_sample


async def idle(owner_conn, token_session_id, minutes: float) -> None:
    await owner_conn.execute(text("UPDATE user_sessions SET last_seen_at = last_seen_at - make_interval(secs => :s) "
                                  "WHERE id = :i"), {"s": minutes * 60, "i": token_session_id})


async def session_of(owner_conn, token: str):
    from app.people.service import hash_session_token
    return (await owner_conn.execute(text("SELECT id FROM user_sessions WHERE token_hash = :h"),
                                     {"h": hash_session_token(token)})).scalar_one()


async def last_seen(owner_conn, session_id):
    return (await owner_conn.execute(text("SELECT last_seen_at FROM user_sessions WHERE id = :i"),
                                     {"i": session_id})).scalar_one()


async def staff(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    token = await staff_session(client, w.clinic.member_id)
    return w, token, await session_of(owner_conn, token)


async def me(client, token) -> int:
    return (await client.get("/api/v1/auth/me", headers=B(token))).status_code


async def test_auth_me_refused_after_31_idle_minutes(client, make_member_key, owner_conn):
    """*Kills:* the idle clause missing from ``find_session``."""
    _w, token, sid = await staff(client, make_member_key, owner_conn)
    assert await me(client, token) == 200
    await idle(owner_conn, sid, 29)
    assert await me(client, token) == 200
    await idle(owner_conn, sid, 31)
    r = await client.get("/api/v1/auth/me", headers=B(token))
    assert r.status_code == 401 and r.json()["detail"]["code"] == "INVALID_SESSION"


async def test_download_link_refused_after_31_idle_minutes(client, make_member_key, owner_conn):
    """A 5-minute report link issued to a session is re-checked at download: the session went idle → refused.
    *Kills:* ``_member_caller_now`` keeping its own (expiry-only) clause."""
    phone = "+919812369101"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC"])
    token = await staff_session(client, w.clinic.member_id)
    sid = await session_of(owner_conn, token)
    r = await client.post(f"/api/v1/orders/{order_id}/results/{rep['id']}/download-link", headers=B(token))
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    await idle(owner_conn, sid, 31)
    assert (await client.get(url)).status_code != 200
    r2 = await client.post(f"/api/v1/orders/{order_id}/results/{rep['id']}/download-link", headers=B(token))
    assert r2.status_code == 401


async def test_second_request_after_idle_refusal_still_401(client, make_member_key, owner_conn):
    """*Kills:* touching the session BEFORE the check (the refused request would revive it)."""
    _w, token, sid = await staff(client, make_member_key, owner_conn)
    await idle(owner_conn, sid, 31)
    assert await me(client, token) == 401
    assert await me(client, token) == 401
    assert (await client.get("/api/v1/orders", headers=B(token))).status_code == 401


async def test_activity_keeps_the_session(client, make_member_key, owner_conn):
    """A request every 10 minutes for 40 minutes keeps it live. *Kills:* no touch at all."""
    _w, token, sid = await staff(client, make_member_key, owner_conn)
    for _ in range(4):
        await idle(owner_conn, sid, 10)
        assert (await client.get("/api/v1/orders", headers=B(token))).status_code == 200
    assert await me(client, token) == 200


async def test_count_and_seq_routes_do_not_keep_it_alive(client, make_member_key, owner_conn):
    """Only background routes (alert counts, the order's seq) for 31 minutes → the session is dead. *Kills:* touching on
    every route."""
    w, token, sid = await staff(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body_for(w))
    for _ in range(2):
        await idle(owner_conn, sid, 10)
        assert (await client.get("/api/v1/orders/alert-counts", headers=B(token))).status_code == 200
        assert (await client.get(f"/api/v1/orders/{o['id']}/seq", headers=B(token))).status_code == 200
    await idle(owner_conn, sid, 11)                 # 31 minutes since the last NON-background request
    assert await me(client, token) == 401


def body_for(w):
    from tests.orders_helpers import body
    return body(w.doctor_id, phone="+919812369111")


async def test_lab_background_routes_do_not_touch(client, make_member_key, owner_conn):
    from tests.results_helpers import lab_staff
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body_for(w) | {"lab_choice": {"mode": "PATIENT_CHOSE_IN_CLINIC",
                                                                                "lab_id": str(w.near.member_id)}})
    headers = await lab_staff(client, w.near.member_id)
    sid = await session_of(owner_conn, headers["Authorization"].split()[1])
    await idle(owner_conn, sid, 5)
    before = await last_seen(owner_conn, sid)
    assert (await client.get("/api/v1/lab/orders/alert-counts", headers=headers)).status_code == 200
    assert (await client.get(f"/api/v1/lab/orders/{o['id']}/seq", headers=headers)).status_code == 200
    assert await last_seen(owner_conn, sid) == before
    assert (await client.get(f"/api/v1/lab/orders/{o['id']}", headers=headers)).status_code == 200
    assert await last_seen(owner_conn, sid) > before


async def test_a_header_cannot_make_a_request_background(client, make_member_key, owner_conn):
    """*Kills:* trusting a client header (``X-Background-Poll``) to skip the touch — any request may claim it."""
    _w, token, sid = await staff(client, make_member_key, owner_conn)
    for header in ("X-Background-Poll", "X-Background", "X-Requested-By"):
        await idle(owner_conn, sid, 10)
        before = await last_seen(owner_conn, sid)
        r = await client.get("/api/v1/orders", headers={**B(token), header: "1"})
        assert r.status_code == 200
        assert await last_seen(owner_conn, sid) > before, header


async def test_touch_at_most_once_a_minute_by_the_database_clock(client, make_member_key, owner_conn):
    """Two requests within a minute write once; after 61 s by the DATABASE clock, again. *Kills:* touching on every
    request, or comparing the host clock with the row."""
    _w, token, sid = await staff(client, make_member_key, owner_conn)
    await idle(owner_conn, sid, 2)
    assert await me(client, token) == 200
    first = await last_seen(owner_conn, sid)
    assert await me(client, token) == 200
    assert await last_seen(owner_conn, sid) == first
    await idle(owner_conn, sid, 59 / 60)
    almost = await last_seen(owner_conn, sid)
    assert await me(client, token) == 200
    assert await last_seen(owner_conn, sid) == almost            # 59 s: not yet
    await idle(owner_conn, sid, 2 / 60)
    assert await me(client, token) == 200
    db_now = (await owner_conn.execute(text("SELECT now()"))).scalar_one()
    assert abs((await last_seen(owner_conn, sid) - db_now).total_seconds()) < 5


async def test_touch_survives_a_409_rollback(client, make_member_key, owner_conn):
    """A request that ends in 409 (its transaction rolled back) still counts as activity. *Kills:* the touch written in
    the request's own transaction."""
    w, token, sid = await staff(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body_for(w))
    assert (await client.post(f"/api/v1/orders/{o['id']}/cancel", json={"reason": "ORDERED_IN_ERROR"},
                              headers=B(token))).status_code == 200
    await idle(owner_conn, sid, 10)
    before = await last_seen(owner_conn, sid)
    r = await client.post(f"/api/v1/orders/{o['id']}/cancel", json={"reason": "ORDERED_IN_ERROR"}, headers=B(token))
    assert r.status_code == 409, r.text
    assert await last_seen(owner_conn, sid) > before


async def test_touch_failure_never_fails_the_request(client, make_member_key, owner_conn, monkeypatch):
    import app.auth.deps as deps

    def broken():
        raise RuntimeError("bookkeeping down")

    _w, token, sid = await staff(client, make_member_key, owner_conn)
    await idle(owner_conn, sid, 10)
    monkeypatch.setattr(deps, "get_bookkeeping_engine", broken)
    assert await me(client, token) == 200
    assert (await client.get("/api/v1/orders", headers=B(token))).status_code == 200


async def test_sign_out_still_works(client, make_member_key, owner_conn):
    _w, token, sid = await staff(client, make_member_key, owner_conn)
    await idle(owner_conn, sid, 10)
    assert (await client.post("/api/v1/auth/sign-out", headers=B(token))).status_code in (200, 204)
    assert await me(client, token) == 401


async def test_an_api_key_is_never_idle_limited(client, make_member_key, owner_conn):
    """Keys are not sessions: no idle limit (they are revoked, not timed out)."""
    w = await world(client, make_member_key, owner_conn)
    assert (await client.get("/api/v1/orders", headers=key_headers(w.clinic))).status_code == 200
