"""Key integrity in the database, and database-level timeout defaults.

- network_app may UPDATE only api_keys.is_active, revoked_at, last_used_at and name (column
  grants), and a trigger refuses any change to role, member_id or key_hash for every role —
  one SQL bug elsewhere must not turn a member key into an operator key.
- Database-level defaults for statement and idle-in-transaction timeouts, so a session that
  forgets to set them (a script, psql, a future engine) cannot hold locks indefinitely. The
  service sets tighter values per connection; migrations lift statement_timeout themselves.

Revision ID: 0007_key_integrity_db_timeouts
Revises: 0006_no_delete_on_keys_members
"""
from alembic import op

revision = "0007_key_integrity_db_timeouts"
down_revision = "0006_no_delete_on_keys_members"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("REVOKE UPDATE ON api_keys FROM network_app")
    op.execute("GRANT UPDATE (is_active, revoked_at, last_used_at, name) ON api_keys TO network_app")
    op.execute(
        """
        CREATE OR REPLACE FUNCTION api_keys_identity_guard()
        RETURNS TRIGGER AS $$
        BEGIN
            IF NEW.role IS DISTINCT FROM OLD.role
               OR NEW.member_id IS DISTINCT FROM OLD.member_id
               OR NEW.key_hash IS DISTINCT FROM OLD.key_hash THEN
                RAISE EXCEPTION 'api_keys identity is immutable: role, member_id and key_hash cannot change'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute("CREATE TRIGGER trg_api_keys_identity_guard BEFORE UPDATE ON api_keys "
               "FOR EACH ROW EXECUTE FUNCTION api_keys_identity_guard()")
    op.execute(
        """
        DO $$
        BEGIN
            EXECUTE format('ALTER DATABASE %I SET statement_timeout = %L', current_database(), '30s');
            EXECUTE format('ALTER DATABASE %I SET idle_in_transaction_session_timeout = %L',
                           current_database(), '60s');
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            EXECUTE format('ALTER DATABASE %I RESET statement_timeout', current_database());
            EXECUTE format('ALTER DATABASE %I RESET idle_in_transaction_session_timeout', current_database());
        END
        $$;
        """
    )
    op.execute("DROP TRIGGER IF EXISTS trg_api_keys_identity_guard ON api_keys")
    op.execute("DROP FUNCTION IF EXISTS api_keys_identity_guard()")
    op.execute("REVOKE UPDATE (is_active, revoked_at, last_used_at, name) ON api_keys FROM network_app")
    op.execute("GRANT UPDATE ON api_keys TO network_app")
