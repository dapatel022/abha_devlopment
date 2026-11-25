"""Plan 03 task 2: labs' tests and prices (integer paise), mapped to the lab's own codes.

Revision ID: 0023_lab_offers
Revises: 0022_catalogue
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0023_lab_offers"
down_revision = "0022_catalogue"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lab_test_offers",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("lab_member_id", UUID(as_uuid=True), sa.ForeignKey("members.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("test_id", UUID(as_uuid=True), sa.ForeignKey("catalogue_tests.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("price_paise", sa.Integer(), nullable=False),
        sa.Column("lab_code", sa.String(40), nullable=True),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("lab_member_id", "test_id", name="uq_lab_test_offers_lab_test"),
        sa.CheckConstraint("price_paise BETWEEN 1 AND 10000000", name="ck_lab_test_offers_price"),
        sa.CheckConstraint("lab_code IS NULL OR lab_code ~ '^[A-Za-z0-9._/-]{1,40}$'",
                           name="ck_lab_test_offers_lab_code"),
    )
    op.create_index("uq_lab_test_offers_lab_code", "lab_test_offers", ["lab_member_id", "lab_code"], unique=True,
                    postgresql_where=sa.text("lab_code IS NOT NULL AND withdrawn_at IS NULL"))
    op.create_index("ix_lab_test_offers_test_active", "lab_test_offers", ["test_id", "lab_member_id"],
                    postgresql_where=sa.text("withdrawn_at IS NULL"))
    op.execute("REVOKE DELETE, TRUNCATE ON lab_test_offers FROM network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_table("lab_test_offers")
