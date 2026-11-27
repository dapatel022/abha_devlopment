"""Shared guard for migrations. Imports nothing from the service (no settings, no keys).

``migration_environment()`` reads ENVIRONMENT exactly as alembic/env.py does — the process
environment first, then ``backend/alembic/.env`` — so every migration sees the same answer.
(Round-3 review: env.py read the file while migration 0002 read only the environment, and a
local ``downgrade base`` committed four steps before stopping half-way with a false message.)
"""

from __future__ import annotations

import os
from pathlib import Path

_ENV_FILE = Path(__file__).resolve().parents[1] / "alembic" / ".env"


def migration_setting(name: str) -> str | None:
    if os.environ.get(name):
        return os.environ[name]
    if os.environ.get("ORDER_NETWORK_NO_ENV_FILE") or not _ENV_FILE.exists():
        return None
    for line in _ENV_FILE.read_text().splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key.strip() == name:
            return value.strip() or None
    return None


def migration_environment() -> str | None:
    return migration_setting("ENVIRONMENT")


def refuse_destructive_downgrade() -> None:
    """Call first in every downgrade() that drops a table or column."""
    if migration_environment() not in ("local", "test"):
        raise RuntimeError("Refusing to downgrade outside ENVIRONMENT=local/test: downgrades drop tables, "
                           "including the append-only audit trail.")


#: Review round 2 (data M-3): the first migration whose downgrade cannot keep family rows (plan 05).
FAMILY_REVISION = "0043_family_orders"
FAMILY_ROWS_SQL = ("SELECT (SELECT count(*) FROM orders WHERE clinic_member_id IS NULL) + (SELECT count(*) FROM "
                   "order_sends WHERE evidence = 'APP_RECORDED_PATIENT_CHOICE') + (SELECT count(*) FROM patients WHERE "
                   "clinic_member_id IS NULL)")
FAMILY_REFUSAL = ("{n} family orders, family patients or sends chosen in a family app exist; the schema below 0043 "
                  "cannot hold them. Reset the dev volume to go below 0043.")


def downgrade_path(script, current: str | None, destination: str | None) -> list[str]:
    """The revisions a downgrade from ``current`` to ``destination`` would undo, newest first. ``destination`` as the
    command line takes it: a revision (or a unique prefix), ``base``, or ``-N``."""
    if current is None or destination is None:
        return []
    steps = None
    if destination == "base":
        target = None
    elif destination.startswith("-") and destination[1:].isdigit():
        target, steps = None, int(destination[1:])
    else:
        target = script.get_revision(destination).revision
    path: list[str] = []
    rev = current
    while rev is not None and rev != target and (steps is None or len(path) < steps):
        path.append(rev)
        down = script.get_revision(rev).down_revision
        rev = down if not isinstance(down, tuple) else down[0]
    return path


def refuse_downgrade_losing_family_rows(connection, script, destination: str | None) -> None:
    """Review round 2 (data M-3): a downgrade that would go below 0043 while family rows exist is refused BEFORE its
    first step — with ``transaction_per_migration`` the 0043 step itself refused only after 0049..0044 had been undone
    (the senders of patient texts and other later columns lost)."""
    current = connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
    if FAMILY_REVISION not in downgrade_path(script, current, destination):
        return
    n = connection.exec_driver_sql(FAMILY_ROWS_SQL).scalar()
    if n:
        raise RuntimeError(FAMILY_REFUSAL.format(n=n) + " Nothing was downgraded.")
