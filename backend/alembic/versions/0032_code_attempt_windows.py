"""Plan 04A security review (second finding): order-code attempts are limited per (lab, code), OTP messages per code and
distinct labs per code — not by one counter shared by all labs. ``otp_sent`` marks the lookups that sent an OTP.

Revision ID: 0032_code_attempt_windows
Revises: 0031_plan04a_security
"""
import sqlalchemy as sa

from alembic import op

revision = "0032_code_attempt_windows"
down_revision = "0031_plan04a_security"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("order_code_attempts", sa.Column("otp_sent", sa.Boolean(), nullable=False,
                                                   server_default=sa.text("false")))
    # The flag is set by the same request after the OTP is queued: the one UPDATE the service role needs here.
    op.execute("GRANT UPDATE (otp_sent) ON order_code_attempts TO network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute("REVOKE UPDATE (otp_sent) ON order_code_attempts FROM network_app")
    op.drop_column("order_code_attempts", "otp_sent")
