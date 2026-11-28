"""Plan 06 security review C-1: callback-token drop reasons (the token did not verify).

Revision ID: 0058_abdm_callback_tokens
Revises: 0057_abdm
"""
from alembic import op

revision = "0058_abdm_callback_tokens"
down_revision = "0057_abdm"
branch_labels = None
depends_on = None

VALUES = ("BAD_TOKEN", "TOKEN_EXPIRED", "TOKEN_WRONG_AUDIENCE", "TOKEN_WRONG_ISSUER")


def upgrade() -> None:
    for value in VALUES:
        op.execute(f"ALTER TYPE abdm_drop_reason ADD VALUE IF NOT EXISTS '{value}'")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    # PostgreSQL cannot drop an enum value; rows that use one block the downgrade (app/migration_guard.py).
