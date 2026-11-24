"""The service never deletes API keys (they are revoked) or members (they are
suspended or rejected). Remove the DELETE privilege so a bug cannot either.

Revision ID: 0006_no_delete_on_keys_members
Revises: 0005_round1_hardening
"""
from alembic import op

revision = "0006_no_delete_on_keys_members"
down_revision = "0005_round1_hardening"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("REVOKE DELETE ON api_keys, members FROM network_app")


def downgrade() -> None:
    op.execute("GRANT DELETE ON api_keys, members TO network_app")
