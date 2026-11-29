"""Test fixtures.

Tests run against REAL PostgreSQL built from the migrations — never SQLite and
never ``metadata.create_all()``. A migration that cannot build the schema must
fail here, before anything else runs.

Needs two URLs (from the environment, or from backend/tests/.env):
    TEST_DATABASE_URL            the restricted app role (network_app)
    TEST_MIGRATION_DATABASE_URL  the owner role (network_owner), for migrations and cleanup

If either is missing the run STOPS with an error. It does not skip: a green run
that tested nothing is worse than a red one.
"""

from __future__ import annotations

import faulthandler
import os
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _read_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values


BACKEND_ROOT = Path(__file__).resolve().parents[1]
_test_env = _read_dotenv(BACKEND_ROOT / "tests" / ".env")
_migration_env = _read_dotenv(BACKEND_ROOT / "alembic" / ".env")
for _name in ("TEST_DATABASE_URL", "TEST_MIGRATION_DATABASE_URL"):
    if not os.environ.get(_name) and _test_env.get(_name):
        os.environ[_name] = _test_env[_name]

def _db_name(url: str | None) -> str | None:
    return url.rsplit("/", 1)[-1].split("?", 1)[0] if url else None


def is_safe_test_database(test_url: str | None, real_url: str | None) -> bool:
    """The suite DROPS the public schema. Only ever on a database named *_test that is
    not the database the real service uses."""
    test_db, real_db = _db_name(test_url), _db_name(real_url)
    return bool(test_db and real_db and test_db.endswith("_test") and test_db != real_db)


_REAL_MIGRATION_URL = os.environ.get("MIGRATION_DATABASE_URL") or _migration_env.get("MIGRATION_DATABASE_URL")
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
TEST_MIGRATION_DATABASE_URL = os.environ.get("TEST_MIGRATION_DATABASE_URL")
if not TEST_DATABASE_URL or not TEST_MIGRATION_DATABASE_URL:
    pytest.exit(
        "TEST_DATABASE_URL and TEST_MIGRATION_DATABASE_URL must be set; this suite never falls back",
        returncode=2,
    )

if not is_safe_test_database(TEST_MIGRATION_DATABASE_URL, _REAL_MIGRATION_URL) or not is_safe_test_database(
        TEST_DATABASE_URL, _REAL_MIGRATION_URL):
    pytest.exit("Refusing to run: the test database must be named *_test and differ from the real "
                "MIGRATION_DATABASE_URL database. This suite drops the schema it is pointed at.", returncode=2)

# Point the application at the TEST database before anything imports app.*
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["MIGRATION_DATABASE_URL"] = TEST_MIGRATION_DATABASE_URL
os.environ["ENVIRONMENT"] = "test"
# Plan 04B: report files go to a REAL MinIO — the test bucket, with its own restricted user (never mocks, never the
# service's bucket). Missing → stop, like the database.
for _name in ("ENDPOINT_URL", "BUCKET", "ACCESS_KEY", "SECRET_KEY"):
    _value = os.environ.get(f"TEST_STORAGE_{_name}") or _test_env.get(f"TEST_STORAGE_{_name}")
    if not _value:
        pytest.exit(f"TEST_STORAGE_{_name} must be set (backend/tests/.env); the suite needs the local MinIO",
                    returncode=2)
    os.environ[f"STORAGE_{_name}"] = _value
if not os.environ["STORAGE_BUCKET"].endswith("-test"):
    pytest.exit("Refusing to run: the test storage bucket must be named *-test", returncode=2)
os.environ.pop("PII_HMAC_KEY_PREVIOUS", None)
os.environ.pop("PII_ENCRYPTION_KEY_PREVIOUS", None)
os.environ.pop("AUDIT_REF_KEYS_RETIRED", None)

import httpx  # noqa: E402
import pytest_asyncio  # noqa: E402


@pytest_asyncio.fixture
async def client():
    from app.main import create_app

    app = create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


# --------------------------------------------------------------------------- database


def _owner_engine():
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    return create_async_engine(TEST_MIGRATION_DATABASE_URL, poolclass=NullPool, hide_parameters=True)


TEST_SESSION_LOCK = 0x4F4E5453  # "ONTS"


@pytest_asyncio.fixture(scope="session", autouse=True)
async def _migrated_database():
    """Drop everything and rebuild the test database from `alembic upgrade head`."""
    import subprocess
    import sys

    from sqlalchemy import text

    # ★ One test session at a time (review round 1): two overlapping sessions truncate each other's rows
    #   and produced 12 unexplained failures. A session-long advisory lock on a dedicated connection.
    guard_engine = _owner_engine()
    guard = await (await guard_engine.connect()).execution_options(isolation_level="AUTOCOMMIT")
    if not (await guard.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": TEST_SESSION_LOCK})).scalar_one():
        await guard.close()
        await guard_engine.dispose()
        pytest.exit("another test session is using the test database right now; wait for it to finish",
                    returncode=4)

    engine = _owner_engine()
    async with engine.connect() as conn:
        conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
        await conn.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
    await engine.dispose()

    env = {**os.environ, "MIGRATION_DATABASE_URL": TEST_MIGRATION_DATABASE_URL}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(Path(__file__).resolve().parents[1]), env=env, capture_output=True, text=True,
    )
    if result.returncode != 0:
        pytest.exit(f"alembic upgrade head failed:\n{result.stdout}\n{result.stderr}", returncode=3)
    yield
    from app.db import dispose_engines

    await dispose_engines()
    await guard.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": TEST_SESSION_LOCK})
    await guard.close()
    await guard_engine.dispose()


@pytest_asyncio.fixture
async def owner_conn():
    """Owner-role connection (autocommit) for setup, inspection and cleanup only."""
    engine = _owner_engine()
    async with engine.connect() as conn:
        conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        yield conn
    await engine.dispose()


@pytest_asyncio.fixture
async def db_session():
    """A session as the restricted app role — the role the service runs as."""
    from app.db import SessionLocal

    async with SessionLocal() as session:
        yield session
        await session.rollback()


@pytest_asyncio.fixture(autouse=True)
async def _clean_tables():
    yield
    from sqlalchemy import text

    engine = _owner_engine()
    async with engine.connect() as conn:
        conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        tables = (await conn.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
        ))).scalars().all()
        if tables:
            # Test-only: the owner lifts the TRUNCATE guard on the audit table for cleanup.
            # The running service cannot do this (it is not the owner and never holds owner credentials).
            await conn.execute(text("ALTER TABLE audit_events DISABLE TRIGGER trg_audit_events_no_truncate"))
            try:
                await conn.execute(text("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " CASCADE"))
            finally:
                await conn.execute(text("ALTER TABLE audit_events ENABLE TRIGGER trg_audit_events_no_truncate"))
    await engine.dispose()


# --------------------------------------------------------------------------- keys


class IssuedKey:
    def __init__(self, raw: str, id, member_id):
        self.raw, self.id, self.member_id = raw, id, member_id


async def _issue(role_name: str, member_kind: str | None = None, name: str = "Test Member – TEST ONLY"):
    from app.auth.models import ApiKey, KeyRole, generate_api_key
    from app.db import SessionLocal
    from app.members.models import Member, MemberKind

    async with SessionLocal() as session:
        member_id = None
        if member_kind:
            member = Member(kind=MemberKind(member_kind), legal_name=name)
            session.add(member)
            await session.flush()
            member_id = member.id
        raw, prefix, digest = generate_api_key()
        key = ApiKey(role=KeyRole(role_name), member_id=member_id, name="fixture",
                     key_prefix=prefix, key_hash=digest)
        session.add(key)
        await session.commit()
        return IssuedKey(raw, key.id, member_id)


@pytest_asyncio.fixture
async def operator_key():
    return await _issue("OPERATOR")


@pytest_asyncio.fixture
async def member_key():
    return await _issue("MEMBER", "LAB", "Fixture Lab – TEST ONLY")


@pytest_asyncio.fixture
async def make_member_key():
    async def _make(kind: str = "CLINIC", name: str = "Fixture Clinic – TEST ONLY"):
        return await _issue("MEMBER", kind, name)
    return _make


# --------------------------------------------------------------------------- test-only payload schemas
# Production schemas are all in app/payloads.py. Older tests write probe actions and event types;
# they get an OPEN schema whose fields go through the full deny-list guard (so the guard tests
# still exercise it).
def _register_test_payloads() -> None:
    from app.payloads import OpenTestPayload, register_audit, register_event

    for action in ("x.y", "probe.row", "probe.backdate", "member.viewed"):
        register_audit(action, OpenTestPayload)
    for event_type in ("test.event", "nobody.listens"):
        register_event(event_type, OpenTestPayload)


_register_test_payloads()


#: Final check (NEW-F, NB-020): no test may hang the suite. Each test gets a hard limit (no new package: the standard
#: library's faulthandler prints every thread's stack and ENDS the run when the limit passes — a failure, not a stall).
TEST_HANG_SECONDS = float(os.environ.get("TEST_HANG_SECONDS", "300"))


@pytest.fixture(autouse=True)
def _reset_abdm_process_state():
    """Plan 06 review round 1: the receiver's per-address failure counts and the retention timer live in the process;
    each test starts from zero (only when the modules were loaded)."""
    import sys
    for name, fn in (("app.abdm.callbacks", "reset_limits_for_tests"), ("app.abdm.retention", "reset_for_tests"),
                     ("app.abdm.discovery", "reset_limits_for_tests")):
        module = sys.modules.get(name)
        if module is not None:
            getattr(module, fn)()
    yield


@pytest.fixture(autouse=True)
def _hang_guard():
    faulthandler.dump_traceback_later(TEST_HANG_SECONDS, exit=True)
    yield
    faulthandler.cancel_dump_traceback_later()


# Plan 06: the fake ABDM gateway fixture (tests/abdm_helpers.py), available to every test module.
from tests.abdm_helpers import fake_gateway, no_publish_gates  # noqa: E402,F401
