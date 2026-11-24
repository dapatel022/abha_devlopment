"""App-acts-for-clinic authorisations (design §7.2). Revoked, never deleted.

Revision ID: 0015_app_authorisations
Revises: 0014_invites
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0015_app_authorisations"
down_revision = "0014_invites"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "app_authorisations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("clinic_member_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("members.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("app_member_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("members.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("granted_by_actor_type", sa.String(16), nullable=False),
        sa.Column("granted_by", sa.String(128), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by", sa.String(128), nullable=True),
        sa.CheckConstraint("clinic_member_id <> app_member_id", name="ck_app_authorisations_distinct"),
    )
    op.create_index("uq_app_authorisations_active", "app_authorisations", ["clinic_member_id", "app_member_id"],
                    unique=True, postgresql_where=sa.text("revoked_at IS NULL"))
    op.create_index("ix_app_authorisations_app", "app_authorisations", ["app_member_id"])
    op.execute("REVOKE DELETE ON app_authorisations FROM network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_table("app_authorisations")
