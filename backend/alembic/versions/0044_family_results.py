"""Plan 05 task 5: the family app answers the ABHA question for its user (ruling P5-16).

``abha_agreements.api_key_id`` and ``declared_actor``, and ``ck_abha_agreements_evidence``: a PATIENT_LINK answer carries
the link and the session, a FAMILY_APP answer carries the app's key and the declared person — each only its own.
Every row written before this migration is a PATIENT_LINK answer (checked here). The append-only trigger is unchanged.

Revision ID: 0044_family_results
Revises: 0043_family_orders
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0044_family_results"
down_revision = "0043_family_orders"
branch_labels = None
depends_on = None

EVIDENCE = ("(channel = 'PATIENT_LINK') = (patient_link_id IS NOT NULL AND patient_session_id IS NOT NULL) "
            "AND (channel = 'FAMILY_APP') = (api_key_id IS NOT NULL AND declared_actor IS NOT NULL)")


def upgrade() -> None:
    other = op.get_bind().execute(sa.text(
        "SELECT count(*) FROM abha_agreements WHERE channel <> 'PATIENT_LINK' OR patient_link_id IS NULL "
        "OR patient_session_id IS NULL")).scalar_one()
    if other:
        raise RuntimeError(f"{other} ABHA answers are not complete PATIENT_LINK rows; reset the dev volume")
    op.add_column("abha_agreements", sa.Column("api_key_id", postgresql.UUID(as_uuid=True),
                                               sa.ForeignKey("api_keys.id", ondelete="RESTRICT"), nullable=True))
    op.add_column("abha_agreements", sa.Column("declared_actor", sa.String(128), nullable=True))
    op.create_check_constraint("ck_abha_agreements_evidence", "abha_agreements", EVIDENCE)


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_constraint("ck_abha_agreements_evidence", "abha_agreements", type_="check")
    op.drop_column("abha_agreements", "declared_actor")
    op.drop_column("abha_agreements", "api_key_id")
