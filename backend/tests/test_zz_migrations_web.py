"""Plan WEB — migrations 0076 (self-requested links) and later: round trips and downgrade refusals. A module of its own,
collected last (every upgrade re-creates the functions — DONT-DO #94)."""

from __future__ import annotations

from sqlalchemy import text

from tests.test_web_self_link_base import choice_order, self_link
from tests.test_zz_migrations_abdm_r3 import _refused_with_version_unchanged, _version
from tests.test_zz_migrations_money import _alembic, _back_to_head


async def test_0076_round_trip_on_a_database_with_older_links(client, make_member_key, owner_conn):
    """DONT-DO #92: down to 0075 and up again with an existing (clinic) link row: the column comes back false, the CHECK
    is VALID, the trigger lists include PATIENT_NEW_LINK again."""
    from app.db import dispose_engines
    _w, order_id = await choice_order(client, make_member_key, owner_conn, "+919812369001")
    await dispose_engines()
    try:
        down = _alembic("downgrade", "0075_abdm_r3")
        assert down.returncode == 0, down.stderr[-800:]
        assert await _version(owner_conn) == "0075_abdm_r3"
        cols = (await owner_conn.execute(text("SELECT count(*) FROM information_schema.columns WHERE table_name = "
                                              "'patient_links' AND column_name = 'requested_by_patient'"))).scalar_one()
        assert cols == 0
        up = _alembic("upgrade", "head")
        assert up.returncode == 0, up.stderr[-800:]
        await dispose_engines()
        row = (await owner_conn.execute(text("SELECT requested_by_patient FROM patient_links WHERE order_id = :o"),
                                        {"o": order_id})).scalar_one()
        assert row is False
        assert (await owner_conn.execute(text("SELECT convalidated FROM pg_constraint WHERE conname = "
                                              "'ck_patient_links_one_requester'"))).scalar_one() is True
        for function in ("outgoing_messages_legal", "outgoing_messages_patient_sender"):
            body = (await owner_conn.execute(text("SELECT prosrc FROM pg_proc WHERE proname = :f"),
                                             {"f": function})).scalar_one()
            assert "'PATIENT_NEW_LINK'" in body, function
    finally:
        await _back_to_head()


async def test_downgrade_refused_while_self_links_exist(client, make_member_key, owner_conn):
    """DONT-DO #72: with a self-requested link (and its PATIENT_NEW_LINK text), undoing 0076 is refused BEFORE its first
    step — the version is unchanged."""
    _w, order_id = await choice_order(client, make_member_key, owner_conn, "+919812369011")
    assert await self_link(order_id)
    try:
        await _refused_with_version_unchanged(owner_conn, "0075_abdm_r3", "self-requested links")
    finally:
        await _back_to_head()


async def test_0077_round_trip_keeps_sessions(client, make_member_key, owner_conn):
    """0077 down and up with a live session row: the column comes back (filled with now()), the session still signs
    in. No refusal: the column is derived bookkeeping."""
    from app.db import dispose_engines
    from tests.orders_helpers import B, staff_session, world
    w = await world(client, make_member_key, owner_conn)
    token = await staff_session(client, w.clinic.member_id)
    await dispose_engines()
    try:
        down = _alembic("downgrade", "0076_patient_self_links")
        assert down.returncode == 0, down.stderr[-800:]
        up = _alembic("upgrade", "head")
        assert up.returncode == 0, up.stderr[-800:]
        await dispose_engines()
        assert (await client.get("/api/v1/auth/me", headers=B(token))).status_code == 200
        idle_ok = (await owner_conn.execute(text("SELECT bool_and(last_seen_at > now() - interval '5 minutes') FROM "
                                                 "user_sessions"))).scalar_one()
        assert idle_ok is True
    finally:
        await _back_to_head()
