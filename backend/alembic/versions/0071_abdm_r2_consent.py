"""Plan 06 review round 2 — B8 as a hard gate, and the transfer (fix list Q-13, Q-14; security minor M-10).

- ``abdm_consent_artefacts.signature_verified`` (Q-14): the artefact's signature was VERIFIED at receipt; an artefact
  that did not verify is stored, never served. Older rows: false (they were never verified — nothing is served on them
  until a new GRANTED arrives; dev data only).
- ``abdm_callback_tokens_seen`` (Q-14): the token replay store — a verified callback token's digest with its body's
  digest, kept until the token expires. The service role inserts and reads; it may delete only EXPIRED rows (the
  retention lane); nothing is ever updated.
- ``abdm_drop_reason`` + TOKEN_REPLAYED; ``abdm_hi_item_reason`` + REPORT_NOT_CURRENT (Q-13: a page whose report was
  withdrawn or corrected during the transfer is never pushed).
- ``ck_abdm_hi_transfers_artefact`` (security M-10): a transfer that is not REFUSED names its artefact.

Revision ID: 0071_abdm_r2_consent
Revises: 0070_abdm_r2_correction
"""
import sqlalchemy as sa

from alembic import op

revision = "0071_abdm_r2_consent"
down_revision = "0070_abdm_r2_correction"
branch_labels = None
depends_on = None

SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"
TOKENS_SEEN_LEGAL = f"""
CREATE OR REPLACE FUNCTION public.abdm_callback_tokens_seen_legal() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.expires_at >= pg_catalog.now() THEN
            RAISE EXCEPTION 'a seen callback token is kept until it expires' USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'a seen callback token is never changed' USING ERRCODE = 'insufficient_privilege';
END $$"""


def upgrade() -> None:
    op.execute("ALTER TYPE abdm_drop_reason ADD VALUE IF NOT EXISTS 'TOKEN_REPLAYED'")
    op.execute("ALTER TYPE abdm_hi_item_reason ADD VALUE IF NOT EXISTS 'REPORT_NOT_CURRENT'")
    op.add_column("abdm_consent_artefacts", sa.Column("signature_verified", sa.Boolean(), nullable=False,
                                                      server_default=sa.text("false")))
    op.create_table(
        "abdm_callback_tokens_seen",
        sa.Column("token_sha256", sa.String(64), primary_key=True),
        sa.Column("body_sha256", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")))
    op.create_index("ix_abdm_callback_tokens_seen_expires", "abdm_callback_tokens_seen", ["expires_at"])
    op.execute(TOKENS_SEEN_LEGAL)
    op.execute("CREATE TRIGGER trg_abdm_callback_tokens_seen_legal BEFORE UPDATE OR DELETE ON abdm_callback_tokens_seen "
               "FOR EACH ROW EXECUTE FUNCTION public.abdm_callback_tokens_seen_legal()")
    op.execute("REVOKE ALL ON abdm_callback_tokens_seen FROM network_app")
    op.execute("GRANT SELECT, INSERT, DELETE ON abdm_callback_tokens_seen TO network_app")
    op.create_check_constraint("ck_abdm_hi_transfers_artefact", "abdm_hi_transfers",
                               "status = 'REFUSED' OR consent_artefact_id IS NOT NULL")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_constraint("ck_abdm_hi_transfers_artefact", "abdm_hi_transfers", type_="check")
    op.execute("DROP TRIGGER trg_abdm_callback_tokens_seen_legal ON abdm_callback_tokens_seen")
    op.execute("DROP FUNCTION public.abdm_callback_tokens_seen_legal()")
    op.drop_table("abdm_callback_tokens_seen")
    op.drop_column("abdm_consent_artefacts", "signature_verified")
    # TOKEN_REPLAYED and REPORT_NOT_CURRENT stay (PostgreSQL cannot drop an enum value); rows using them block the
    # downgrade (migration_guard).
