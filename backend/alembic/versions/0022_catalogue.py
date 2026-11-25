"""Plan 03 task 1: the network test catalogue.

Entries are retired, never deleted (no DELETE for the service role). The seed is loaded by
``python -m app.cli load-catalogue`` (idempotent), not here: the data file is versioned with the code.

Revision ID: 0022_catalogue
Revises: 0021_doctor_relink
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ENUM, UUID

from alembic import op

revision = "0022_catalogue"
down_revision = "0021_doctor_relink"
branch_labels = None
depends_on = None

SPECIMEN = ("WHOLE_BLOOD", "SERUM", "PLASMA_FLUORIDE", "PLASMA_CITRATE", "URINE", "STOOL", "OTHER")


def upgrade() -> None:
    specimen = ENUM(*SPECIMEN, name="specimen", create_type=False)
    source = ENUM("SEED", "OPERATOR", name="catalogue_source", create_type=False)
    specimen.create(op.get_bind(), checkfirst=True)
    source.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "catalogue_tests",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("code", sa.String(20), nullable=False, unique=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("specimen", specimen, nullable=False),
        sa.Column("loinc_code", sa.String(10), nullable=True),
        sa.Column("is_panel", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("source", source, nullable=False),
        sa.Column("seed_version", sa.Integer(), nullable=True),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retired_by", sa.String(128), nullable=True),
        sa.Column("created_by", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("code ~ '^[A-Z][A-Z0-9_]{0,19}$'", name="ck_catalogue_tests_code"),
        sa.CheckConstraint("loinc_code IS NULL OR loinc_code ~ '^[0-9]{1,7}-[0-9]$'", name="ck_catalogue_tests_loinc"),
        sa.CheckConstraint("(retired_at IS NULL) = (retired_by IS NULL)", name="ck_catalogue_tests_retired_by"),
        sa.CheckConstraint("(source = 'SEED') = (seed_version IS NOT NULL)", name="ck_catalogue_tests_seed_version"),
    )
    op.create_table(
        "catalogue_panel_items",
        sa.Column("panel_id", UUID(as_uuid=True), sa.ForeignKey("catalogue_tests.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("test_id", UUID(as_uuid=True), sa.ForeignKey("catalogue_tests.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.PrimaryKeyConstraint("panel_id", "test_id", name="pk_catalogue_panel_items"),
        sa.CheckConstraint("panel_id <> test_id", name="ck_catalogue_panel_items_distinct"),
    )
    op.create_index("ix_catalogue_panel_items_test", "catalogue_panel_items", ["test_id"])
    # Least privilege: entries are retired, never deleted. Panel items are only ever added: the loader refuses a seed
    # that would remove a component (changing what a panel means needs a new code, decided by the owner).
    op.execute("REVOKE DELETE, TRUNCATE ON catalogue_tests, catalogue_panel_items FROM network_app")
    op.execute("REVOKE UPDATE ON catalogue_panel_items FROM network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_table("catalogue_panel_items")
    op.drop_table("catalogue_tests")
    op.execute("DROP TYPE IF EXISTS catalogue_source")
    op.execute("DROP TYPE IF EXISTS specimen")
