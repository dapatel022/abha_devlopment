"""Plan 06 review round 2 — the automated security review of the round-2 commits (coordinator rulings Q-16, Q-18).

- Q-16: ``abdm_callback_tokens_seen.body_sha256`` becomes ``binding_sha256`` — the digest of WHAT the token was used
  for (callback kind, facility headers, REQUEST-ID, body), not of the body alone. Rows kept as they are: an old row
  holds a body digest, which no new binding equals, so a token seen before this step and reused after it is refused —
  the safe side, and only until the token expires (minutes).
- Q-18: ``abdm_consent_artefacts.signed_detail_sha256`` — the digest of the canonical SIGNED consent detail — and a
  unique index over it among VERIFIED artefacts: one signed detail is one verified consent. Older rows: NULL.

Revision ID: 0073_abdm_r2_security
Revises: 0072_abdm_r2_ledger
"""
import sqlalchemy as sa

from alembic import op

revision = "0073_abdm_r2_security"
down_revision = "0072_abdm_r2_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("abdm_callback_tokens_seen", "body_sha256", new_column_name="binding_sha256")
    op.add_column("abdm_consent_artefacts", sa.Column("signed_detail_sha256", sa.String(64), nullable=True))
    op.create_index("uq_abdm_consent_artefacts_signed_detail", "abdm_consent_artefacts", ["signed_detail_sha256"],
                    unique=True, postgresql_where=sa.text("signature_verified"))


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_index("uq_abdm_consent_artefacts_signed_detail", table_name="abdm_consent_artefacts")
    op.drop_column("abdm_consent_artefacts", "signed_detail_sha256")
    op.alter_column("abdm_callback_tokens_seen", "binding_sha256", new_column_name="body_sha256")
