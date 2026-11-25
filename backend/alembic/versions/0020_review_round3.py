"""Plan 02 review round 3.

- doctors.first_login_linked_at: once a login has ever been linked, a clinic admin can no longer link THEMSELVES to
  that doctor (R3-3); re-linking goes through a DOCTOR staff invite to the doctor's own phone.
  A check constraint guarantees every doctor with a login has that time.
- members.contact_changed_at: no new API key for a cooling-off period after a contact change (R3-2).
- Index on memberships.pending_doctor_id (unlink/deactivate withdraw held links).

Revision ID: 0020_review_round3
Revises: 0019_review_round2
"""
import sqlalchemy as sa

from alembic import op

revision = "0020_review_round3"
down_revision = "0019_review_round2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("doctors", sa.Column("first_login_linked_at", sa.DateTime(timezone=True), nullable=True))
    # Every doctor that has a login today has had one linked (the exact time is unknown: the migration time).
    op.execute("UPDATE doctors SET first_login_linked_at = now() WHERE user_id IS NOT NULL")
    # The rule rests on the database, not on every writer remembering the field.
    op.create_check_constraint("ck_doctors_login_has_first_link", "doctors",
                               "user_id IS NULL OR first_login_linked_at IS NOT NULL")
    op.add_column("members", sa.Column("contact_changed_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_memberships_pending_doctor", "memberships", ["pending_doctor_id"])


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_index("ix_memberships_pending_doctor", table_name="memberships")
    op.execute("ALTER TABLE doctors DROP CONSTRAINT IF EXISTS ck_doctors_login_has_first_link")
    op.drop_column("members", "contact_changed_at")
    op.drop_column("doctors", "first_login_linked_at")
