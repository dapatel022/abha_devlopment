"""Plan 06 task A2: migration 0057 runs down and up, and refuses to go down while ABDM rows exist (DONT-DO #72, #94 —
a module of its own, collected last, because an upgrade re-creates every database function)."""

from __future__ import annotations

from sqlalchemy import text

from tests.abdm_helpers import insert_request
from tests.test_zz_migrations_money import _alembic, _back_to_head


async def test_migration_round_trip(owner_conn):
    from app.db import dispose_engines
    await dispose_engines()
    try:
        down = _alembic("downgrade", "0056_money_round3")
        assert down.returncode == 0, down.stderr[-800:]
        assert (await owner_conn.execute(text("SELECT to_regclass('public.abdm_requests')"))).scalar_one() is None
        up = _alembic("upgrade", "head")
        assert up.returncode == 0, up.stderr[-800:]
        # With an ABDM row, the downgrade is refused BEFORE its first step, and nothing changes.
        await insert_request(owner_conn, facility=None)
        version = (await owner_conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
        refused = _alembic("downgrade", "0056_money_round3")
        assert refused.returncode != 0 and "ABDM requests" in refused.stderr, refused.stderr[-800:]
        assert (await owner_conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one() == version
        assert (await owner_conn.execute(text("SELECT count(*) FROM abdm_requests"))).scalar_one() == 1
    finally:
        await _back_to_head()
