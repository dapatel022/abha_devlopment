"""Plan 04A security review: every "decide later" code attempt is counted — lookups AND redemptions — per lab and per
code (its SHA-256, the same digest orders store; never the code itself).

Revision ID: 0031_plan04a_security
Revises: 0030_webhooks
"""
import sqlalchemy as sa

from alembic import op

revision = "0031_plan04a_security"
down_revision = "0030_webhooks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("order_code_attempts", sa.Column("kind", sa.String(8), nullable=False, server_default="LOOKUP"))
    op.add_column("order_code_attempts", sa.Column("code_digest", sa.String(64), nullable=True))
    op.alter_column("order_code_attempts", "found", nullable=True)
    op.create_check_constraint("ck_order_code_attempts_kind", "order_code_attempts", "kind IN ('LOOKUP', 'REDEEM')")
    op.create_index("ix_order_code_attempts_code", "order_code_attempts", ["code_digest", "created_at"])


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_index("ix_order_code_attempts_code", "order_code_attempts")
    op.drop_constraint("ck_order_code_attempts_kind", "order_code_attempts")
    op.drop_column("order_code_attempts", "code_digest")
    op.drop_column("order_code_attempts", "kind")
