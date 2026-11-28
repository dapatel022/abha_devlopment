"""Plan 06 review round 1 — the receiver, the ledger and the ABDM loop.

- ``abdm_callbacks``: deduplication on the callback's REQUEST-ID only among callbacks that were NOT dropped (a partial
  unique index replaces ``uq_abdm_callbacks_request_id``, P-12): a callback dropped for any reason (no token, a foreign
  facility, too large, …) never uses up its id, so ABDM's genuine delivery or retry with that id is processed.
- ``abdm_callback_drop_counts`` (security minor / data M-10): every drop counted per (minute, kind, reason); only the
  first ABDM_DROPPED_ROWS_PER_MINUTE drops of a (minute, reason) keep a metadata row. Counts only grow; rows older than a
  day may be deleted (the retention sweep).
- ``abdm_drop_reason`` gains RATE_LIMITED (a source address over its failed-post limit; ADD VALUE, unused here).
- ``abdm_requests`` (P-16, P-19, data M-6, P-17): ``throttles`` (1022/1027 answers, which never use up attempts) and
  ``throttled_since`` (the overall cap → EXPIRED_THROTTLED); ``answers_callback_id`` (an ON_DISCOVER reply names the
  DISCOVER it answers; its budget counts from that callback's receipt — frozen); an answer may arrive while a row waits
  to retry (QUEUED → ANSWERED); SENDING → EXPIRED_THROTTLED; at most ONE replacement per row (a partial unique index on
  ``retry_of_request_id``: the 1016 storm and the operator's double retry).
- ``abdm_host_pauses.consecutive_timeouts`` (P-19): a host that times out repeatedly is paused with back-off.
- ``abdm_callbacks.body_purged_at`` (security minor M-4): a processed DISCOVER / LINK_INIT body (the name, gender, birth
  year, mobile and ABHA address of whoever searched) is removed after ABDM_DISCOVERY_RETENTION_DAYS; the guard and the
  "dropped ⇔ no body" CHECK allow that purge and nothing else.

The request guard is 0057's function, rebuilt from 0057's own pieces with the longer lists (nothing else differs).

Revision ID: 0064_abdm_r1_callbacks
Revises: 0063_abdm_r1_transfer
"""
import importlib.util
import pathlib

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0064_abdm_r1_callbacks"
down_revision = "0063_abdm_r1_transfer"
branch_labels = None
depends_on = None


def _v57():
    spec = importlib.util.spec_from_file_location("migration_0057",
                                                  pathlib.Path(__file__).with_name("0057_abdm.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


V57 = _v57()
NEW_MUTABLE = (*V57.REQUEST_MUTABLE, "throttles", "throttled_since")
NEW_MOVES = {"QUEUED": ("SENDING", "ANSWERED"),
             "SENDING": ("QUEUED", "ACCEPTED", "DONE", "FAILED", "DROPPED_BY_GATE", "EXPIRED_THROTTLED"),
             "ACCEPTED": ("ANSWERED", "NO_ANSWER", "FAILED")}
_FROZEN_MSG = "an ABDM request keeps its operation, facility, links and body"
_MOVE_MSG = "not an allowed ABDM request status change"
OLD_PARTS = (V57.frozen_except(V57.REQUEST_MUTABLE, _FROZEN_MSG), V57.transitions("status", V57.REQUEST_MOVES, _MOVE_MSG),
             "IF NEW.attempts < OLD.attempts THEN")
NEW_PARTS = (V57.frozen_except(NEW_MUTABLE, _FROZEN_MSG), V57.transitions("status", NEW_MOVES, _MOVE_MSG),
             "IF (OLD.status = 'QUEUED' AND NEW.status = 'ANSWERED' AND OLD.attempts = 0) "
             "OR NEW.attempts < OLD.attempts OR NEW.throttles < OLD.throttles THEN")
for _part in OLD_PARTS:
    assert _part in V57.REQUESTS_LEGAL, _part
NEW_REQUESTS_LEGAL = V57.REQUESTS_LEGAL
for _old, _new in zip(OLD_PARTS, NEW_PARTS, strict=True):
    NEW_REQUESTS_LEGAL = NEW_REQUESTS_LEGAL.replace(_old, _new)

# ---- security minor M-4: a processed DISCOVER / LINK_INIT body is purged after ABDM_DISCOVERY_RETENTION_DAYS
PURGE = ("(OLD.status IN ('DONE', 'FAILED') AND NEW.status = OLD.status AND OLD.body_purged_at IS NULL "
         "AND NEW.body_purged_at IS NOT NULL)")
_SHA_OLD = "AND NOT (NEW.body_sha256 IS NULL AND NEW.status = 'DROPPED' AND OLD.status = 'PENDING') THEN"
_SHA_NEW = (f"AND NOT ((NEW.body_sha256 IS NULL AND NEW.status = 'DROPPED' AND OLD.status = 'PENDING') "
            f"OR (NEW.body_sha256 IS NULL AND {PURGE})) THEN")
_BODY_OLD = "AND NOT (NEW.body_encrypted IS NULL AND NEW.status = 'DROPPED' AND OLD.status = 'PENDING') THEN"
_BODY_NEW = (f"AND NOT ((NEW.body_encrypted IS NULL AND NEW.status = 'DROPPED' AND OLD.status = 'PENDING') "
             f"OR (NEW.body_encrypted IS NULL AND {PURGE})) THEN")
_CB_FROZEN_MSG = "an ABDM callback keeps its request id, kind, headers and time"
_CB_FROZEN_OLD = V57.frozen_except(V57.CALLBACK_MUTABLE, _CB_FROZEN_MSG)
_CB_FROZEN_NEW = V57.frozen_except((*V57.CALLBACK_MUTABLE, "body_purged_at"), _CB_FROZEN_MSG) + """
        IF OLD.body_purged_at IS NOT NULL AND NEW.body_purged_at IS DISTINCT FROM OLD.body_purged_at THEN
            RAISE EXCEPTION 'a callback body is purged once' USING ERRCODE = 'check_violation';
        END IF;"""
NEW_CALLBACKS_LEGAL = V57.CALLBACKS_LEGAL
for _old, _new in ((_SHA_OLD, _SHA_NEW), (_BODY_OLD, _BODY_NEW), (_CB_FROZEN_OLD, _CB_FROZEN_NEW)):
    assert _old in NEW_CALLBACKS_LEGAL, _old
    NEW_CALLBACKS_LEGAL = NEW_CALLBACKS_LEGAL.replace(_old, _new)
OLD_DROPPED_CHECK = ("(status = 'DROPPED') = (drop_reason IS NOT NULL) AND (status = 'DROPPED') = "
                     "(body_encrypted IS NULL)")
NEW_DROPPED_CHECK = ("(status = 'DROPPED') = (drop_reason IS NOT NULL) AND (status = 'DROPPED' OR body_purged_at IS "
                     "NOT NULL) = (body_encrypted IS NULL) AND (body_purged_at IS NULL OR status IN ('DONE', 'FAILED'))")

SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"
DROP_COUNTS_LEGAL = f"""
    CREATE OR REPLACE FUNCTION public.abdm_callback_drop_counts_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
    AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            IF OLD.minute >= pg_catalog.now() - interval '1 day' THEN
                RAISE EXCEPTION 'a drop count is kept at least a day' USING ERRCODE = 'insufficient_privilege';
            END IF;
            RETURN OLD;
        END IF;
        IF NEW.minute IS DISTINCT FROM OLD.minute OR NEW.kind IS DISTINCT FROM OLD.kind
                OR NEW.reason IS DISTINCT FROM OLD.reason OR NEW.count < OLD.count THEN
            RAISE EXCEPTION 'a drop count keeps its minute, kind and reason and only grows'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""

RETRY_DUPLICATES_SQL = ("SELECT retry_of_request_id FROM abdm_requests WHERE retry_of_request_id IS NOT NULL "
                        "GROUP BY retry_of_request_id HAVING count(*) > 1")


def upgrade() -> None:
    op.execute("ALTER TYPE abdm_drop_reason ADD VALUE IF NOT EXISTS 'RATE_LIMITED'")
    # ---- P-12: dedupe only callbacks that were not dropped
    op.drop_constraint("uq_abdm_callbacks_request_id", "abdm_callbacks", type_="unique")
    op.create_index("uq_abdm_callbacks_request_id_live", "abdm_callbacks", ["request_id"], unique=True,
                    postgresql_where=sa.text("status <> 'DROPPED'"))
    op.create_index("ix_abdm_callbacks_request_id", "abdm_callbacks", ["request_id"])
    op.add_column("abdm_callbacks", sa.Column("body_purged_at", sa.DateTime(timezone=True), nullable=True))
    op.drop_constraint("ck_abdm_callbacks_dropped", "abdm_callbacks", type_="check")
    op.create_check_constraint("ck_abdm_callbacks_dropped", "abdm_callbacks", NEW_DROPPED_CHECK)
    op.execute(NEW_CALLBACKS_LEGAL)
    op.execute("GRANT UPDATE (body_purged_at) ON abdm_callbacks TO network_app")
    op.create_table(
        "abdm_callback_drop_counts",
        sa.Column("minute", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", postgresql.ENUM(name="abdm_callback_kind", create_type=False), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.PrimaryKeyConstraint("minute", "kind", "reason", name="pk_abdm_callback_drop_counts"),
        sa.CheckConstraint("count >= 1", name="ck_abdm_callback_drop_counts_count"))
    op.execute(DROP_COUNTS_LEGAL)
    op.execute("CREATE TRIGGER trg_abdm_callback_drop_counts_legal BEFORE UPDATE OR DELETE ON "
               "abdm_callback_drop_counts FOR EACH ROW EXECUTE FUNCTION public.abdm_callback_drop_counts_legal()")
    op.execute("REVOKE ALL ON abdm_callback_drop_counts FROM network_app")
    op.execute("GRANT SELECT, INSERT, DELETE ON abdm_callback_drop_counts TO network_app")
    op.execute("GRANT UPDATE (count) ON abdm_callback_drop_counts TO network_app")
    # ---- P-16 / P-19 / P-17 / M-6: the ledger
    op.add_column("abdm_requests", sa.Column("throttles", sa.Integer(), nullable=False, server_default=sa.text("0")))
    op.add_column("abdm_requests", sa.Column("throttled_since", sa.DateTime(timezone=True), nullable=True))
    op.add_column("abdm_requests", sa.Column("answers_callback_id", UUID(as_uuid=True),
                                             sa.ForeignKey("abdm_callbacks.id", ondelete="RESTRICT"), nullable=True))
    op.create_check_constraint("ck_abdm_requests_throttles", "abdm_requests", "throttles >= 0 AND throttles <= attempts")
    duplicates = op.get_bind().exec_driver_sql(RETRY_DUPLICATES_SQL).scalars().all()
    if duplicates:
        listed = ", ".join(str(d) for d in duplicates[:10])
        raise RuntimeError(f"{len(duplicates)} ABDM requests were retried more than once ({listed}); keep one "
                           "replacement each before upgrading")
    op.create_index("uq_abdm_requests_retry_of", "abdm_requests", ["retry_of_request_id"], unique=True,
                    postgresql_where=sa.text("retry_of_request_id IS NOT NULL"))
    op.execute(NEW_REQUESTS_LEGAL)
    op.execute("GRANT UPDATE (throttles, throttled_since) ON abdm_requests TO network_app")
    # ---- P-19: timeouts pause a host
    op.add_column("abdm_host_pauses", sa.Column("consecutive_timeouts", sa.Integer(), nullable=False,
                                                server_default=sa.text("0")))
    op.create_check_constraint("ck_abdm_host_pauses_timeouts", "abdm_host_pauses", "consecutive_timeouts >= 0")
    op.execute("GRANT UPDATE (consecutive_timeouts) ON abdm_host_pauses TO network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_constraint("ck_abdm_host_pauses_timeouts", "abdm_host_pauses", type_="check")
    op.drop_column("abdm_host_pauses", "consecutive_timeouts")
    op.execute(V57.REQUESTS_LEGAL)
    op.drop_index("uq_abdm_requests_retry_of", "abdm_requests")
    op.drop_constraint("ck_abdm_requests_throttles", "abdm_requests", type_="check")
    for column in ("answers_callback_id", "throttled_since", "throttles"):
        op.drop_column("abdm_requests", column)
    op.execute("DROP TRIGGER IF EXISTS trg_abdm_callback_drop_counts_legal ON abdm_callback_drop_counts")
    op.execute("DROP FUNCTION IF EXISTS public.abdm_callback_drop_counts_legal()")
    op.drop_table("abdm_callback_drop_counts")
    op.execute(V57.CALLBACKS_LEGAL)
    op.drop_constraint("ck_abdm_callbacks_dropped", "abdm_callbacks", type_="check")
    op.create_check_constraint("ck_abdm_callbacks_dropped", "abdm_callbacks", OLD_DROPPED_CHECK)
    op.drop_column("abdm_callbacks", "body_purged_at")
    op.drop_index("ix_abdm_callbacks_request_id", "abdm_callbacks")
    op.drop_index("uq_abdm_callbacks_request_id_live", "abdm_callbacks")
    op.create_unique_constraint("uq_abdm_callbacks_request_id", "abdm_callbacks", ["request_id"])
    # RATE_LIMITED stays (PostgreSQL cannot drop an enum value); rows using it block the downgrade (migration_guard).
