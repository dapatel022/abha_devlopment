"""Evidence records who supplied it (security review 2026-11-24).

A member's own document and the operator's own check (a registry lookup) must never be confused
when an approval is decided. Rows that existed before this migration are marked MEMBER: that
claims nothing about the operator having checked anything (ruling P-15).

Revision ID: 0011_evidence_source
Revises: 0010_member_profiles
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0011_evidence_source"
down_revision = "0010_member_profiles"
branch_labels = None
depends_on = None

evidence_source = postgresql.ENUM("MEMBER", "OPERATOR", name="evidence_source", create_type=False)


def upgrade() -> None:
    evidence_source.create(op.get_bind(), checkfirst=True)
    op.add_column("member_evidence", sa.Column("source", evidence_source, nullable=False, server_default="MEMBER"))
    op.alter_column("member_evidence", "source", server_default=None)


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_column("member_evidence", "source")
    evidence_source.drop(op.get_bind(), checkfirst=True)
