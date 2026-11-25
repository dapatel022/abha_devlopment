"""Plan 03 task 3: one point per pincode (Department of Posts directory; see app/catalogue/geo.py).

Loaded by ``python -m app.cli load-pincodes`` (committed seed, or a full directory CSV with --csv).

Revision ID: 0024_pincode_centroids
Revises: 0023_lab_offers
"""
import sqlalchemy as sa

from alembic import op

revision = "0024_pincode_centroids"
down_revision = "0023_lab_offers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pincode_centroids",
        sa.Column("pincode", sa.String(6), primary_key=True),
        sa.Column("latitude", sa.Numeric(9, 6), nullable=False),
        sa.Column("longitude", sa.Numeric(9, 6), nullable=False),
        sa.Column("office_count", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(8), nullable=False),
        sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("pincode ~ '^[1-9][0-9]{5}$'", name="ck_pincode_centroids_pincode"),
        sa.CheckConstraint("latitude BETWEEN 6 AND 37.5 AND longitude BETWEEN 68 AND 97.5",
                           name="ck_pincode_centroids_in_india"),
        sa.CheckConstraint("office_count >= 1", name="ck_pincode_centroids_offices"),
        sa.CheckConstraint("source IN ('DOP')", name="ck_pincode_centroids_source"),
    )
    op.execute("REVOKE DELETE, TRUNCATE ON pincode_centroids FROM network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_table("pincode_centroids")
