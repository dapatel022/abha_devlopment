"""Plan 06 security review C-7 (revised): who asked for an ABHA code — the PATIENT (through the order's link) or a SENDER
(a clinic, an EHR, a family app) — so that budgets are kept apart: per order per initiator, per (sender, ABHA), and a
global per-ABHA backstop for SENDERS only. The patient's own route is never refused because senders used theirs.
Both columns are frozen by the attempt's guard (not in its list of mutable columns).

Revision ID: 0060_abha_attempt_initiator
Revises: 0059_abha_attempt_claim
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0060_abha_attempt_initiator"
down_revision = "0059_abha_attempt_claim"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("abha_verification_attempts", sa.Column("initiated_by", sa.String(8), nullable=False,
                                                          server_default="PATIENT"))
    op.add_column("abha_verification_attempts", sa.Column(
        "sender_member_id", UUID(as_uuid=True), sa.ForeignKey("members.id", ondelete="RESTRICT"), nullable=True))
    op.alter_column("abha_verification_attempts", "initiated_by", server_default=None)
    op.create_check_constraint("ck_abha_verification_attempts_initiator", "abha_verification_attempts",
                               "initiated_by IN ('PATIENT', 'SENDER') AND (initiated_by = 'SENDER') = "
                               "(sender_member_id IS NOT NULL)")
    op.create_index("ix_abha_verification_attempts_sender", "abha_verification_attempts",
                    ["sender_member_id", "created_at"])


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_index("ix_abha_verification_attempts_sender", "abha_verification_attempts")
    op.drop_constraint("ck_abha_verification_attempts_initiator", "abha_verification_attempts", type_="check")
    op.drop_column("abha_verification_attempts", "sender_member_id")
    op.drop_column("abha_verification_attempts", "initiated_by")
