"""Plan 06 review round 2 — the ledger and the callbacks (data minors M-1, M-3, M-4; security minor M-3).

- ``abdm_requests_legal`` (0064's guard, rebuilt from its own pieces): an answer may now also end a row that is
  SENDING once the sender's lease has EXPIRED (data M-4: the worker died after sending; ABDM's answer is processed,
  not retried every second) and a row that FAILED with NO_ANSWER after an attempt (data M-1: the last attempt's read
  timed out although ABDM took it). Nothing else changes.
- ``abdm_callbacks_legal`` (security M-3): the purge rule IS the purge — only a DISCOVER or LINK_INIT body (DONE or
  FAILED) older than a day may be blanked; a LINK_CONFIRM body (the evidence behind an ABHA-app link) never.
- ``abdm_host_pauses.consecutive_1016`` (data M-3): ABDM-1016 answers in a row; the third pauses the whole host
  (reason CLOCK_SKEW, the operator's alert).

Revision ID: 0072_abdm_r2_ledger
Revises: 0071_abdm_r2_consent
"""
import importlib.util
import pathlib

import sqlalchemy as sa

from alembic import op

revision = "0072_abdm_r2_ledger"
down_revision = "0071_abdm_r2_consent"
branch_labels = None
depends_on = None


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, pathlib.Path(__file__).with_name(file))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


V64 = _load("migration_0064", "0064_abdm_r1_callbacks.py")
V57 = V64.V57
NEW_MOVES = {**V64.NEW_MOVES, "SENDING": (*V64.NEW_MOVES["SENDING"], "ANSWERED"), "FAILED": ("ANSWERED",)}
_MOVE_MSG = "not an allowed ABDM request status change"
_OLD_GUARD = ("IF (OLD.status = 'QUEUED' AND NEW.status = 'ANSWERED' AND OLD.attempts = 0) "
              "OR NEW.attempts < OLD.attempts OR NEW.throttles < OLD.throttles THEN")
_NEW_GUARD = ("IF (OLD.status = 'QUEUED' AND NEW.status = 'ANSWERED' AND OLD.attempts = 0) "
              "OR (OLD.status = 'SENDING' AND NEW.status = 'ANSWERED' AND (OLD.leased_until IS NULL "
              "OR OLD.leased_until >= pg_catalog.now())) "
              "OR (OLD.status = 'FAILED' AND NEW.status = 'ANSWERED' AND (OLD.attempts = 0 "
              "OR OLD.last_error IS DISTINCT FROM 'NO_ANSWER')) "
              "OR NEW.attempts < OLD.attempts OR NEW.throttles < OLD.throttles THEN")
_OLD_MOVES = V57.transitions("status", V64.NEW_MOVES, _MOVE_MSG)
_NEW_MOVES_SQL = V57.transitions("status", NEW_MOVES, _MOVE_MSG)
for _part in (_OLD_GUARD, _OLD_MOVES):
    assert _part in V64.NEW_REQUESTS_LEGAL, _part
REQUESTS_LEGAL = V64.NEW_REQUESTS_LEGAL.replace(_OLD_GUARD, _NEW_GUARD).replace(_OLD_MOVES, _NEW_MOVES_SQL)

NEW_PURGE = (f"({V64.PURGE} AND OLD.kind::text IN ('DISCOVER', 'LINK_INIT') "
             "AND OLD.received_at < pg_catalog.now() - interval '1 day')")
assert V64.NEW_CALLBACKS_LEGAL.count(V64.PURGE) == 2
CALLBACKS_LEGAL = V64.NEW_CALLBACKS_LEGAL.replace(V64.PURGE, NEW_PURGE)


def upgrade() -> None:
    op.execute(REQUESTS_LEGAL)
    op.execute(CALLBACKS_LEGAL)
    op.add_column("abdm_host_pauses", sa.Column("consecutive_1016", sa.Integer(), nullable=False,
                                                server_default=sa.text("0")))
    op.create_check_constraint("ck_abdm_host_pauses_1016", "abdm_host_pauses", "consecutive_1016 >= 0")
    op.execute("GRANT UPDATE (consecutive_1016) ON abdm_host_pauses TO network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_constraint("ck_abdm_host_pauses_1016", "abdm_host_pauses", type_="check")
    op.drop_column("abdm_host_pauses", "consecutive_1016")
    op.execute(V64.NEW_CALLBACKS_LEGAL)
    op.execute(V64.NEW_REQUESTS_LEGAL)
