"""Plan WEB task B4 (ruling W-4): a dashboard session ends after ``SESSION_IDLE_MINUTES`` (30) without activity, on the
server — ``user_sessions.last_seen_at``, written with the DATABASE clock (DONT-DO #30) at sign-in (its default) and by a
request that passed the session check (at most once a minute; background count routes never touch it).

No grant line: the service role already has table UPDATE on ``user_sessions`` (0001's baseline grants).

Downgrade: loses nothing that matters — the column is derived bookkeeping (no ``DOWNGRADE_REFUSALS`` entry); below 0077
sessions simply live to their 12-hour expiry again.

Revision ID: 0077_session_idle
Revises: 0076_patient_self_links
"""
import sqlalchemy as sa

from alembic import op

revision = "0077_session_idle"
down_revision = "0076_patient_self_links"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user_sessions", sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False,
                                             server_default=sa.text("now()")))


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_column("user_sessions", "last_seen_at")
