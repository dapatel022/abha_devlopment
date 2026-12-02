"""Plan 06 review round 3 (fix list S-1): the new enum values, in a migration of their own (PostgreSQL cannot use a value
added by ``ALTER TYPE … ADD VALUE`` inside the same transaction; 0075 uses them).

- ``abdm_care_context_state``: WRONG_PATIENT — the care context is bound to an ABHA that is not the order's patient's
  (the operator's audited route, or the sender's correction before anything was linked). Terminal: never served,
  notified or linked again (0075's guard).
- ``abdm_care_context_event_kind``: WRONG_PATIENT — the event recording that mark.

Revision ID: 0074_abdm_r3_values
Revises: 0073_abdm_r2_security
"""
from alembic import op

revision = "0074_abdm_r3_values"
down_revision = "0073_abdm_r2_security"
branch_labels = None
depends_on = None

VALUES = (
    ("abdm_care_context_state", ("WRONG_PATIENT",)),
    ("abdm_care_context_event_kind", ("WRONG_PATIENT",)),
)


def upgrade() -> None:
    for type_name, values in VALUES:
        for value in values:
            op.execute(f"ALTER TYPE {type_name} ADD VALUE IF NOT EXISTS '{value}'")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    # PostgreSQL cannot drop an enum value; rows that use one block the downgrade (app/migration_guard.py).
