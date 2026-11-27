"""Migrations run as the OWNER role, never as the app role.

★ Reads ONLY what migrations need: ``MIGRATION_DATABASE_URL`` and ``ENVIRONMENT``,
  from the environment or ``backend/alembic/.env``. It does not load the service
  settings, so the migration job never needs the PII or audit keys (round-2 review).
★ An advisory lock makes concurrent starts migrate once.
★ Downgrades are refused outside ENVIRONMENT=local/test: several migrations drop
  tables, and the audit trail must never be dropped on a real database.
"""

import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.ext.asyncio import async_engine_from_config

import app.models_registry  # noqa: F401 — registers every model on Base.metadata
from alembic import context
from app.db import Base
from app.migration_guard import migration_setting as _setting
from app.migration_guard import refuse_destructive_downgrade

config = context.config
_url = _setting("MIGRATION_DATABASE_URL")
if not _url:
    raise RuntimeError("MIGRATION_DATABASE_URL (the owner role) must be set to run migrations "
                       "(environment or backend/alembic/.env).")
config.set_main_option("sqlalchemy.url", _url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Detect a downgrade however it was started (CLI or alembic.command from Python): the command
# hands env.py its step function as context option "fn".
_DOWNGRADE = getattr(context._proxy.context_opts.get("fn"), "__name__", "") == "downgrade"
if _DOWNGRADE:
    refuse_destructive_downgrade()

target_metadata = Base.metadata
_MIGRATION_LOCK_KEY = 0x4F524E54  # "ORNT"


def do_run_migrations(connection):
    connection.exec_driver_sql("SET lock_timeout = '120s'")
    try:
        connection.exec_driver_sql(f"SELECT pg_advisory_lock({_MIGRATION_LOCK_KEY})")
    except Exception as exc:
        raise RuntimeError(
            "Timed out waiting for the migration advisory lock. Another process is migrating, or a "
            "previous migration's backend still holds it. Check: SELECT pid, query FROM pg_stat_activity "
            f"JOIN pg_locks USING (pid) WHERE objid = {_MIGRATION_LOCK_KEY};"
        ) from exc
    current = connection.exec_driver_sql("SELECT current_user").scalar()
    if current == "network_app":
        raise RuntimeError("Migrations must run as the owner role, not as network_app.")
    # Waiting for the advisory lock may take a while; waiting for a TABLE lock must not, or
    # every API insert queues behind an ALTER TABLE that is itself queued behind a worker.
    connection.exec_driver_sql("SET lock_timeout = '5s'")
    # The database's default statement_timeout (migration 0007) is for services; DDL may run longer.
    connection.exec_driver_sql("SET statement_timeout = 0")
    if _DOWNGRADE:
        # Review round 2 (data M-3) / round 3 (J-7): refuse a downgrade that would lose rows BEFORE its first step —
        # whatever the target, ``base`` (passed as None) included.
        from alembic.script import ScriptDirectory

        from app.migration_guard import refuse_downgrade_losing_data
        refuse_downgrade_losing_data(connection, ScriptDirectory.from_config(config), context.get_revision_argument())
    # ★ Commit BEFORE handing over to Alembic (see DONT-DO #1).
    connection.commit()
    # One transaction per migration: PostgreSQL refuses to use a new enum value in the
    # same transaction that added it.
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True,
                      compare_server_default=True, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations():
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}), prefix="sqlalchemy.",
        poolclass=pool.NullPool, hide_parameters=True,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    raise RuntimeError("Offline (SQL-script) migrations are not supported; run against the database.")
asyncio.run(run_async_migrations())
