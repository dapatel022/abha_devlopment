import logging

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, ProgrammingError


async def test_app_connects_as_a_non_superuser(db_session):
    row = (await db_session.execute(text(
        "SELECT current_user AS who, rolsuper FROM pg_roles WHERE rolname = current_user"))).one()
    assert row.who == "network_app"
    assert row.rolsuper is False


async def test_migrations_ran_as_owner(owner_conn):
    owner = (await owner_conn.execute(text(
        "SELECT tableowner FROM pg_tables WHERE tablename = 'alembic_version'"))).scalar_one()
    assert owner == "network_owner"


async def test_app_role_cannot_create_tables(db_session):
    with pytest.raises(ProgrammingError):
        await db_session.execute(text("CREATE TABLE public.should_fail (id int)"))


async def test_ready_reports_database(client):
    r = await client.get("/ready")
    assert r.status_code == 200
    assert r.json() == {"status": "ready"}


async def test_db_error_does_not_log_bind_values(db_session, caplog):
    secret = "UNIQUE-SENTINEL-7781"
    caplog.set_level(logging.DEBUG)
    await db_session.execute(text("CREATE TEMP TABLE sentinel_check (v text UNIQUE)"))
    await db_session.execute(text("INSERT INTO sentinel_check (v) VALUES (:v)"), {"v": secret})
    with pytest.raises(IntegrityError) as exc_info:
        await db_session.execute(text("INSERT INTO sentinel_check (v) VALUES (:v)"), {"v": secret})
    assert secret not in str(exc_info.value)
    assert secret not in caplog.text


def test_migrations_refuse_to_run_as_the_app_role():
    import os
    import subprocess
    import sys
    from pathlib import Path

    env = {**os.environ, "MIGRATION_DATABASE_URL": os.environ["TEST_DATABASE_URL"]}
    result = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"],
                            cwd=str(Path(__file__).resolve().parents[1]), env=env,
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "owner role" in result.stderr
