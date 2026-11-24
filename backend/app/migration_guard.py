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
