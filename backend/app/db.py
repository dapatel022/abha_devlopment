"""Database engines and the request session.

Engines are created on FIRST USE, not at import: importing the models (Alembic
does) must not require the service's settings or keys. (Round-2 review.)

Properties kept from abha-identity-service/app/db.py, each learned the hard way:
* ``hide_parameters=True`` (plus SafeErrorMiddleware, which never logs messages).
* A small pool and pool/statement/idle-in-transaction timeouts.
* A separate UNPOOLED engine for /ready.
* ``get_db`` commits on success and rolls back AND RE-RAISES on error.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool

from app.config import get_settings

#: Idle-in-transaction limit for ordinary sessions. Handler transactions in the outbox
#: worker raise it locally (see worker.HANDLER_IDLE_SECONDS).
IDLE_IN_TRANSACTION_MS = 60000


class Base(DeclarativeBase):
    pass


def _server_settings(name_suffix: str = "", statement_timeout_ms: int | None = None) -> dict:
    s = get_settings()
    return {
        "application_name": s.SERVICE_NAME + name_suffix,
        "statement_timeout": str(statement_timeout_ms or s.DB_STATEMENT_TIMEOUT_MS),
        "idle_in_transaction_session_timeout": str(IDLE_IN_TRANSACTION_MS),
    }


def _connect_args(name_suffix: str = "", statement_timeout_ms: int | None = None,
                  connect_timeout: float = 5) -> dict:
    """Client-side timeouts as well as server-side ones: a database that stops answering
    (paused, failed over, half-open TCP) must not pin pooled connections indefinitely
    (round-3 review: a 25 s stall hung every pooled request for 25 s)."""
    statement_ms = statement_timeout_ms or get_settings().DB_STATEMENT_TIMEOUT_MS
    return {"timeout": connect_timeout, "command_timeout": statement_ms / 1000 + 5,
            "server_settings": _server_settings(name_suffix, statement_ms)}


class DatabaseRoleError(RuntimeError):
    """The service is connected as a role it must never use (owner, superuser, schema writer)."""


async def verify_database_role(engine: AsyncEngine) -> None:
    """Refuse to run as anything but a plain data role. Checked at startup and by /ready.

    Round-3 review: the earlier guard looked only at variable NAMES, so a DATABASE_URL pointing
    at network_owner (the likeliest deployment mistake) started fine — with the power to disable
    the audit triggers and drop tables.
    """
    from sqlalchemy import text

    async with engine.connect() as conn:
        row = (await conn.execute(text(
            "SELECT current_user AS who, r.rolsuper AS superuser, "
            "EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = 'public' AND tableowner = current_user) AS owns, "
            "has_schema_privilege(current_user, 'public', 'CREATE') AS can_create "
            "FROM pg_roles r WHERE r.rolname = current_user"))).one()
    if row.superuser or row.owns or row.can_create:
        raise DatabaseRoleError(f"connected as {row.who}: superuser={row.superuser}, owns tables={row.owns}, "
                                f"can create in schema={row.can_create}; the service must use the app role")


@lru_cache
def get_engine() -> AsyncEngine:
    s = get_settings()
    return create_async_engine(
        s.DATABASE_URL, echo=False, hide_parameters=True, pool_pre_ping=True,
        pool_size=s.DB_POOL_SIZE, max_overflow=s.DB_MAX_OVERFLOW, pool_timeout=s.DB_POOL_TIMEOUT_SECONDS,
        pool_recycle=1800, connect_args=_connect_args(),
    )


@lru_cache
def get_readiness_engine() -> AsyncEngine:
    return create_async_engine(
        get_settings().DATABASE_URL, poolclass=NullPool, hide_parameters=True,
        connect_args=_connect_args("-readiness", 3000, connect_timeout=3),
    )


@lru_cache
def get_bookkeeping_engine() -> AsyncEngine:
    """A ONE-connection pool for best-effort bookkeeping (``api_keys.last_used_at``).

    ★ Never take a second connection from the request pool while the request holds one:
      with the pool full, every request waits for a connection that only another waiting
      request can release — a 5-second stall and 500s (round-2 review, reproduced live).
      Here the wait is ~50 ms at most, then the write is skipped.
    """
    return create_async_engine(
        get_settings().DATABASE_URL, hide_parameters=True, pool_size=1, max_overflow=0, pool_timeout=0.05,
        pool_pre_ping=True, connect_args=_connect_args("-bookkeeping", 2000, connect_timeout=2),
    )


@lru_cache
def _sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), class_=AsyncSession, expire_on_commit=False)


def SessionLocal() -> AsyncSession:
    return _sessionmaker()()


async def dispose_engines() -> None:
    for factory in (get_engine, get_readiness_engine, get_bookkeeping_engine):
        if factory.cache_info().currsize:
            await factory().dispose()


async def get_db() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


#: ★ ``scope="function"`` IS THE POINT: the commit runs BEFORE the response is sent
#:   (round-1 review). Use this alias everywhere — never ``Depends(get_db)``.
DbSession = Annotated[AsyncSession, Depends(get_db, scope="function")]
