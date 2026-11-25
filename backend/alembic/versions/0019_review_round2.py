"""Plan 02 review round 2.

- memberships.pending_doctor_id: a join form's "I am this doctor" waits until the person ACCEPTS (R2-I3).
- One person is at most one doctor per clinic: partial unique index on doctors (member_id, user_id).
- Index on member_invites.nominated_by_member_id (daily cap and nominator lookups).

Revision ID: 0019_review_round2
Revises: 0018_message_templates
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0019_review_round2"
down_revision = "0018_message_templates"
branch_labels = None
depends_on = None


def duplicate_doctor_links(bind, table: str = "doctors") -> int:
    """How many (clinic, person) pairs hold more than one doctor record (the new unique index would fail)."""
    return bind.execute(sa.text(
        f"SELECT count(*) FROM (SELECT 1 FROM {table} WHERE user_id IS NOT NULL "
        "GROUP BY member_id, user_id HAVING count(*) > 1) d")).scalar_one()


def refuse_duplicate_doctor_links(bind, table: str = "doctors") -> None:
    """Review round 3: fail with the fix named, instead of a bare unique-violation, if data already breaks the rule."""
    found = duplicate_doctor_links(bind, table)
    if found:
        raise RuntimeError(
            f"{found} person(s) are linked to more than one doctor in the same clinic. Before this migration, "
            "unlink the extra records (UPDATE doctors SET user_id = NULL WHERE id = <the wrong record>) so each "
            "person keeps one doctor per clinic, then run the migration again.")


def upgrade() -> None:
    refuse_duplicate_doctor_links(op.get_bind())
    op.add_column("memberships", sa.Column("pending_doctor_id", postgresql.UUID(as_uuid=True),
                                           sa.ForeignKey("doctors.id", ondelete="RESTRICT"), nullable=True))
    op.create_index("uq_doctors_member_user", "doctors", ["member_id", "user_id"], unique=True,
                    postgresql_where=sa.text("user_id IS NOT NULL"))
    op.create_index("ix_member_invites_nominated_by", "member_invites", ["nominated_by_member_id"])


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_index("ix_member_invites_nominated_by", table_name="member_invites")
    op.drop_index("uq_doctors_member_user", table_name="doctors")
    op.drop_column("memberships", "pending_doctor_id")
