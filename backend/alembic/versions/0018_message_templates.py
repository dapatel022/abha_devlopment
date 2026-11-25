"""Message templates for API-key claim links and contact-change confirmations (review round 1, V-I3/V-I4).

Revision ID: 0018_message_templates
Revises: 0017_review_round1
"""
from alembic import op

revision = "0018_message_templates"
down_revision = "0017_review_round1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TYPE message_template ADD VALUE IF NOT EXISTS 'KEY_CLAIM'")
    op.execute("ALTER TYPE message_template ADD VALUE IF NOT EXISTS 'CONTACT_CHANGE'")


def downgrade() -> None:
    # PostgreSQL cannot drop enum values; the extra values are harmless.
    pass
