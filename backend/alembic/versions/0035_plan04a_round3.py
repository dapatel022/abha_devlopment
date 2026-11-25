"""Plan 04A review round 3 (final): repairs of old rows.

- JSON ``null`` written where SQL NULL was meant (a plain JSONB column stores Python None as JSON 'null'): the model
  now uses ``JSONB(none_as_null=True)``; old rows are converted, so "IS NULL" tests (the operator's review queue, the
  non-lab ``opening_hours IS NULL`` check) mean what they say.
- Orders poisoned before 0034 (``timer_failures`` at the limit, no ``timer_failed_at``) get a retry time, so the
  hourly retry reaches them.
- Orders cancelled before their lab accepted, from before round 2, lose that lab (as new cancels do).

Revision ID: 0035_plan04a_round3
Revises: 0034_plan04a_round2
"""
from alembic import op

revision = "0035_plan04a_round3"
down_revision = "0034_plan04a_round2"
branch_labels = None
depends_on = None

#: The default TIMER_MAX_FAILURES at the time of writing (a migration must not read runtime settings).
_MAX_FAILURES = 5

#: Run in order on one connection (the test runs them too). Idempotent.
REPAIR = (
    "UPDATE members SET pending_changes = NULL WHERE jsonb_typeof(pending_changes) = 'null'",
    "UPDATE members SET reverification_fields = NULL WHERE jsonb_typeof(reverification_fields) = 'null'",
    "UPDATE members SET opening_hours = NULL WHERE jsonb_typeof(opening_hours) = 'null'",
    "UPDATE idempotency_keys SET response_body = NULL WHERE jsonb_typeof(response_body) = 'null'",
    f"UPDATE orders SET timer_failed_at = now() WHERE timer_failures >= {_MAX_FAILURES} AND timer_failed_at IS NULL",
    # cancelled while still SENT: no ACCEPTED event for the send it was at
    "UPDATE orders o SET lab_member_id = NULL, current_send_id = NULL WHERE o.status = 'CANCELLED' "
    "AND o.lab_member_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM order_events e WHERE e.order_id = o.id "
    "AND e.to_status = 'ACCEPTED' AND e.send_id = o.current_send_id)",
)


def upgrade() -> None:
    for sql in REPAIR:
        op.execute(sql)


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
