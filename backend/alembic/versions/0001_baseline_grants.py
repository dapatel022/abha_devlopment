"""Baseline grants: the app role gets data access, never DDL.

Every table and sequence the owner creates from now on is readable and writable
by network_app. Tables that must be append-only revoke UPDATE/DELETE in their
own migration.

Revision ID: 0001_baseline_grants
Revises:
"""
from alembic import op

revision = "0001_baseline_grants"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("GRANT USAGE ON SCHEMA public TO network_app")
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE network_owner IN SCHEMA public "
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO network_app"
    )
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE network_owner IN SCHEMA public "
        "GRANT USAGE, SELECT ON SEQUENCES TO network_app"
    )


def downgrade() -> None:
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE network_owner IN SCHEMA public "
        "REVOKE USAGE, SELECT ON SEQUENCES FROM network_app"
    )
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE network_owner IN SCHEMA public "
        "REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM network_app"
    )
    op.execute("REVOKE USAGE ON SCHEMA public FROM network_app")
