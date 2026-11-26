"""Plan 05 task 7: per-phone ceilings (rulings P5-18, P5-19; KNOWN-BUGS NB-017; owner decision OD-4).

``phone_text_holds``: routine patient texts held for one phone on one India date, and when its morning summary went out.
Least privilege: no DELETE/TRUNCATE; UPDATE only of the count, the summary stamp and the columns key rotation rewrites.
Message template PHONE_DAILY_SUMMARY.

Revision ID: 0046_phone_ceilings
Revises: 0045_family_critical
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0046_phone_ceilings"
down_revision = "0045_family_critical"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TYPE message_template ADD VALUE IF NOT EXISTS 'PHONE_DAILY_SUMMARY'")
    op.create_table(
        "phone_text_holds",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("phone_digest", sa.String(64), nullable=False),
        sa.Column("phone_encrypted", sa.Text(), nullable=False),
        sa.Column("phone_mask", sa.String(16), nullable=False),
        sa.Column("hmac_key_fp", sa.String(16), nullable=False),
        sa.Column("enc_key_fp", sa.String(16), nullable=False),
        sa.Column("held_on", sa.Date(), nullable=False),
        sa.Column("held_count", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("summary_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("phone_digest", "held_on", name="uq_phone_text_holds_phone_day"),
        sa.CheckConstraint("held_count >= 1", name="ck_phone_text_holds_count"),
    )
    op.create_index("ix_phone_text_holds_pending", "phone_text_holds", ["held_on"],
                    postgresql_where=sa.text("summary_sent_at IS NULL"))
    op.execute("REVOKE DELETE, TRUNCATE, UPDATE ON phone_text_holds FROM network_app")
    op.execute("GRANT UPDATE (held_count, summary_sent_at, phone_digest, phone_encrypted, hmac_key_fp, enc_key_fp) "
               "ON phone_text_holds TO network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_table("phone_text_holds")
    # The enum value PHONE_DAILY_SUMMARY stays (PostgreSQL cannot drop one).
