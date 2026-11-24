"""OTP challenges carry their protected destination; the WORKER issues the code
(security review finding 4, 2026-11-24).

The request path now does identical work for every number (one challenge row, one outbox event)
and the worker decides whether a code is generated and sent — so neither timing nor database side
effects of the request reveal whether a number has an account.

Challenges are 5-minute records: any that exist are removed here (they predate the change and
cannot be issued by the worker). Runs as the owner; the service role still cannot delete them.

Revision ID: 0013_otp_issued_by_worker
Revises: 0012_messages_people_sessions
"""
import sqlalchemy as sa

from alembic import op

revision = "0013_otp_issued_by_worker"
down_revision = "0012_messages_people_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM otp_challenges")
    op.add_column("otp_challenges", sa.Column("destination_encrypted", sa.Text(), nullable=False))
    op.add_column("otp_challenges", sa.Column("enc_key_fp", sa.String(16), nullable=False))


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_column("otp_challenges", "enc_key_fp")
    op.drop_column("otp_challenges", "destination_encrypted")
