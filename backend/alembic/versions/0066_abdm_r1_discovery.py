"""Plan 06 review round 1 — discovery and the link from the ABHA app (P-1, P-14).

- ``abdm_discovery_matches`` (P-1): what a VERIFIED discovery offered — which care context, how it matched
  (``M1_BINDING`` | ``ABDM_DEMOGRAPHICS``) and from which DISCOVER callback (whose encrypted body names the ABHA address:
  no address, digest or value is stored here, so nothing needs a key rotation — Ruling A2-1). A link init / confirm
  for an order not yet bound must name a care context discovery offered to THAT address within
  ABDM_DISCOVERY_LINK_WINDOW_MINUTES. Insert-only (plan 01's append-only guard).
- ``ck_abha_verifications_evidence`` (P-1): ABDM_LOGIN_DISCOVERY carries the LINK_CONFIRM callback only, like
  DISCOVERY_LINK (the verified callbacks are the evidence).
- Indexes for P-14 (discovery starts from indexed lookups, never a scan of the lab's orders): orders (lab, phone
  digest) and abha_verifications (address digest).

Revision ID: 0066_abdm_r1_discovery
Revises: 0065_abdm_r1_publish
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0066_abdm_r1_discovery"
down_revision = "0065_abdm_r1_publish"
branch_labels = None
depends_on = None

OLD_EVIDENCE = ("CASE method::text WHEN 'DISCOVERY_LINK' THEN callback_id IS NOT NULL AND num_nonnulls("
                "patient_session_id, member_session_id, api_key_id, declared_actor) = 0 ELSE callback_id IS NULL AND "
                "num_nonnulls(patient_session_id, member_session_id, api_key_id) = 1 END")
NEW_EVIDENCE = ("CASE WHEN method::text IN ('DISCOVERY_LINK', 'ABDM_LOGIN_DISCOVERY') THEN callback_id IS NOT NULL AND "
                "num_nonnulls(patient_session_id, member_session_id, api_key_id, declared_actor) = 0 ELSE callback_id "
                "IS NULL AND num_nonnulls(patient_session_id, member_session_id, api_key_id) = 1 END")


def upgrade() -> None:
    op.create_table(
        "abdm_discovery_matches",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("callback_id", UUID(as_uuid=True), sa.ForeignKey("abdm_callbacks.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("care_context_id", UUID(as_uuid=True), sa.ForeignKey("abdm_care_contexts.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("matched_by", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("matched_by IN ('M1_BINDING', 'ABDM_DEMOGRAPHICS')",
                           name="ck_abdm_discovery_matches_matched_by"))
    op.create_index("ix_abdm_discovery_matches_cc", "abdm_discovery_matches", ["care_context_id", "created_at"])
    op.execute("CREATE TRIGGER trg_abdm_discovery_matches_append_only BEFORE UPDATE OR DELETE ON "
               "abdm_discovery_matches FOR EACH ROW EXECUTE FUNCTION append_only_guard()")
    op.execute("REVOKE ALL ON abdm_discovery_matches FROM network_app")
    op.execute("GRANT SELECT, INSERT ON abdm_discovery_matches TO network_app")
    op.drop_constraint("ck_abha_verifications_evidence", "abha_verifications", type_="check")
    op.create_check_constraint("ck_abha_verifications_evidence", "abha_verifications", NEW_EVIDENCE)
    op.create_index("ix_orders_lab_phone", "orders", ["lab_member_id", "phone_digest"])
    op.create_index("ix_abha_verifications_address", "abha_verifications", ["abha_address_digest"])


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_index("ix_abha_verifications_address", "abha_verifications")
    op.drop_index("ix_orders_lab_phone", "orders")
    op.drop_constraint("ck_abha_verifications_evidence", "abha_verifications", type_="check")
    op.create_check_constraint("ck_abha_verifications_evidence", "abha_verifications", OLD_EVIDENCE)
    op.drop_table("abdm_discovery_matches")
