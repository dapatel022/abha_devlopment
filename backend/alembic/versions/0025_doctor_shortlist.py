"""Plan 03 task 5: a doctor's personal shortlist of trusted labs (design §5). Marks, never orders.

Revision ID: 0025_doctor_shortlist
Revises: 0024_pincode_centroids
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0025_doctor_shortlist"
down_revision = "0024_pincode_centroids"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "doctor_lab_shortlist",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("clinic_member_id", UUID(as_uuid=True), sa.ForeignKey("members.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("doctor_id", UUID(as_uuid=True), sa.ForeignKey("doctors.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("lab_member_id", UUID(as_uuid=True), sa.ForeignKey("members.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("added_by_actor_type", sa.String(16), nullable=False),
        sa.Column("added_by", sa.String(128), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removed_by", sa.String(128), nullable=True),
        sa.CheckConstraint("clinic_member_id <> lab_member_id", name="ck_doctor_lab_shortlist_distinct"),
        sa.CheckConstraint("(removed_at IS NULL) = (removed_by IS NULL)", name="ck_doctor_lab_shortlist_removed_by"),
    )
    op.create_index("uq_doctor_lab_shortlist_active", "doctor_lab_shortlist", ["doctor_id", "lab_member_id"],
                    unique=True, postgresql_where=sa.text("removed_at IS NULL"))
    op.create_index("ix_doctor_lab_shortlist_clinic", "doctor_lab_shortlist", ["clinic_member_id"])
    op.execute("REVOKE DELETE, TRUNCATE ON doctor_lab_shortlist FROM network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_table("doctor_lab_shortlist")
