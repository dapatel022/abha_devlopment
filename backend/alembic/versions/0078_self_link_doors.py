"""Web review round 3 (ruling AA-8; SEC3-3, SEC3-4, API3-7): which door a patient's own link request came through.

- ``patient_links.self_via`` — RENEW (the holder of an earlier link of the order) or FIND (a phone and the order's
  reference, which every party to the order holds); only on a self-requested link (CHECK). RENEW never draws on the
  per-(sender, clinic, phone) India-day bucket (``app.orders.self_link``); FIND keeps every limit.
- ``patient_links.self_lab_member_id`` — the order's lab when the patient asked (ids only); the operator's text-status
  page counts FIND per sender, clinic AND lab, so a sweep driven by one lab across many clinics shows up.
- A partial index on ``created_at`` of self-requested links (the operator's 7-day counts read only those rows).

Existing rows keep NULL in both columns (counted as FIND: never fewer limits). Both CHECKs are created VALID — every
existing row passes (DONT-DO #65). No grant line: the service role already writes ``patient_links``.

Downgrade: loses nothing that matters (no ``DOWNGRADE_REFUSALS`` entry) — below 0078 a renewed link counts in the
sender's day bucket again (stricter, never looser) and the operator's per-door counts are gone.

Revision ID: 0078_self_link_doors
Revises: 0077_session_idle
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0078_self_link_doors"
down_revision = "0077_session_idle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("patient_links", sa.Column("self_via", sa.String(8), nullable=True))
    op.add_column("patient_links", sa.Column("self_lab_member_id", UUID(as_uuid=True),
                                             sa.ForeignKey("members.id", ondelete="RESTRICT"), nullable=True))
    op.create_check_constraint("ck_patient_links_self_via", "patient_links",
                               "self_via IS NULL OR (requested_by_patient AND self_via IN ('RENEW', 'FIND'))")
    op.create_check_constraint("ck_patient_links_self_lab", "patient_links",
                               "self_lab_member_id IS NULL OR requested_by_patient")
    op.create_index("ix_patient_links_self_created", "patient_links", ["created_at"],
                    postgresql_where=sa.text("requested_by_patient"))


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_index("ix_patient_links_self_created", table_name="patient_links")
    op.drop_constraint("ck_patient_links_self_lab", "patient_links", type_="check")
    op.drop_constraint("ck_patient_links_self_via", "patient_links", type_="check")
    op.drop_column("patient_links", "self_lab_member_id")
    op.drop_column("patient_links", "self_via")
