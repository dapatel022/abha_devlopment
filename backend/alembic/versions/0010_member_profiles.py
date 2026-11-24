"""India member profiles (design §7.2), protected contact channel, doctors, evidence metadata.

- members: contact channel (protected: digest + ciphertext + mask + key fingerprints), address,
  HFR id; LAB: clinical-establishment registration, location, opening hours, NABL, accepting switch;
  APP: kind, webhook, ABDM client id; nominator. CHECKs keep kind-specific columns on their kind.
- doctors: per clinic; no DELETE for the service role (deactivate instead).
- member_evidence: metadata only (ruling P-03); append-only for the service role.

Revision ID: 0010_member_profiles
Revises: 0009_idempotency_keys
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0010_member_profiles"
down_revision = "0009_idempotency_keys"
branch_labels = None
depends_on = None

contact_channel = postgresql.ENUM("SMS", "WHATSAPP", "EMAIL", name="contact_channel", create_type=False)
app_kind = postgresql.ENUM("EHR", "EMR", "PHR", name="app_kind", create_type=False)
evidence_kind = postgresql.ENUM("CE_REGISTRATION", "NABL_CERTIFICATE", "MEDICAL_COUNCIL_REGISTRATION", "HFR_LOOKUP",
                                "HPR_LOOKUP", "COMPANY_REGISTRATION", "OTHER", name="evidence_kind", create_type=False)
verification_status = postgresql.ENUM(name="verification_status", create_type=False)

LAB_ONLY_CHECK = (
    "kind = 'LAB' OR (ce_registration_number IS NULL AND ce_registration_state IS NULL AND latitude IS NULL "
    "AND longitude IS NULL AND opening_hours IS NULL AND nabl_number IS NULL AND accepting_orders = false)"
)
APP_ONLY_CHECK = "kind = 'APP' OR (app_kind IS NULL AND webhook_url IS NULL AND abdm_client_id IS NULL)"
PROTECTED_FP_CHECK = (
    "(contact_phone_digest IS NULL AND contact_email_digest IS NULL) "
    "OR (hmac_key_fp IS NOT NULL AND enc_key_fp IS NOT NULL)"
)

_MEMBER_COLUMNS = [
    sa.Column("contact_channel", contact_channel, nullable=True),
    sa.Column("contact_phone_digest", sa.String(64), nullable=True),
    sa.Column("contact_phone_encrypted", sa.Text(), nullable=True),
    sa.Column("contact_phone_mask", sa.String(16), nullable=True),
    sa.Column("contact_email_digest", sa.String(64), nullable=True),
    sa.Column("contact_email_encrypted", sa.Text(), nullable=True),
    sa.Column("contact_email_mask", sa.String(260), nullable=True),
    sa.Column("hmac_key_fp", sa.String(16), nullable=True),
    sa.Column("enc_key_fp", sa.String(16), nullable=True),
    sa.Column("address_line1", sa.String(200), nullable=True),
    sa.Column("address_line2", sa.String(200), nullable=True),
    sa.Column("city", sa.String(100), nullable=True),
    sa.Column("district", sa.String(100), nullable=True),
    sa.Column("state", sa.String(2), nullable=True),
    sa.Column("pincode", sa.String(6), nullable=True),
    sa.Column("hfr_id", sa.String(12), nullable=True),
    sa.Column("ce_registration_number", sa.String(50), nullable=True),
    sa.Column("ce_registration_state", sa.String(2), nullable=True),
    sa.Column("latitude", sa.Numeric(9, 6), nullable=True),
    sa.Column("longitude", sa.Numeric(9, 6), nullable=True),
    sa.Column("opening_hours", postgresql.JSONB(), nullable=True),
    sa.Column("nabl_number", sa.String(30), nullable=True),
    sa.Column("accepting_orders", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    sa.Column("accepting_orders_changed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("app_kind", app_kind, nullable=True),
    sa.Column("webhook_url", sa.String(500), nullable=True),
    sa.Column("abdm_client_id", sa.String(100), nullable=True),
    sa.Column("nominated_by_member_id", postgresql.UUID(as_uuid=True),
              sa.ForeignKey("members.id", ondelete="RESTRICT"), nullable=True),
]


def upgrade() -> None:
    bind = op.get_bind()
    for enum in (contact_channel, app_kind, evidence_kind):
        enum.create(bind, checkfirst=True)
    for column in _MEMBER_COLUMNS:
        op.add_column("members", column)
    op.create_check_constraint("ck_members_lab_fields", "members", LAB_ONLY_CHECK)
    op.create_check_constraint("ck_members_app_fields", "members", APP_ONLY_CHECK)
    op.create_check_constraint("ck_members_hfr_not_app", "members", "hfr_id IS NULL OR kind <> 'APP'")
    op.create_check_constraint("ck_members_protected_fp", "members", PROTECTED_FP_CHECK)

    op.create_table(
        "doctors",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("member_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("members.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("full_name", sa.String(120), nullable=False),
        sa.Column("council", sa.String(6), nullable=False),
        sa.Column("registration_number", sa.String(50), nullable=False),
        sa.Column("hpr_id", sa.String(14), nullable=True),
        sa.Column("verification_status", verification_status, nullable=False, server_default="PENDING"),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_by", sa.String(128), nullable=True),
        sa.Column("verification_note", sa.String(500), nullable=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("member_id", "council", "registration_number", name="uq_doctors_registration"),
    )
    op.create_index("ix_doctors_member", "doctors", ["member_id"])

    op.create_table(
        "member_evidence",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("member_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("members.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("doctor_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("doctors.id", ondelete="RESTRICT"),
                  nullable=True),
        sa.Column("kind", evidence_kind, nullable=False),
        sa.Column("document_name", sa.String(200), nullable=False),
        sa.Column("content_type", sa.String(40), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=True),
        sa.Column("added_by_actor_type", sa.String(16), nullable=False),
        sa.Column("added_by", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_member_evidence_member", "member_evidence", ["member_id"])
    op.execute("REVOKE DELETE ON doctors FROM network_app")
    op.execute("REVOKE UPDATE, DELETE ON member_evidence FROM network_app")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_table("member_evidence")
    op.drop_table("doctors")
    for name in ("ck_members_protected_fp", "ck_members_hfr_not_app", "ck_members_app_fields",
                 "ck_members_lab_fields"):
        op.drop_constraint(name, "members", type_="check")
    for column in reversed(_MEMBER_COLUMNS):
        op.drop_column("members", column.name)
    bind = op.get_bind()
    for enum in (evidence_kind, app_kind, contact_channel):
        enum.drop(bind, checkfirst=True)
