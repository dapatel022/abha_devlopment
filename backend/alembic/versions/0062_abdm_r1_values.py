"""Plan 06 review round 1: the new enum values, in a migration of their own (PostgreSQL cannot use a value added by
``ALTER TYPE … ADD VALUE`` inside the same transaction; 0063 uses them).

- ``abdm_hi_item_reason``: why a care context was not delivered, named honestly (P-9, P-4, P-18, data M-8) —
  CONSENT_REVOKED, CONSENT_EXPIRED, DEADLINE_PASSED, NOT_YET_AVAILABLE (quiet period), LAB_NOT_SERVED (a confirmed
  bridge removal; never "DECLINED"), NOT_AGREED (the agreement no longer counts, but nobody said no), CONTENT_CHANGED (a
  re-push whose page count differs).
- ``abdm_drop_reason``: KIND_MISMATCH (a callback whose kind is not its request's answer kind, P-16), TOKEN_LIFETIME
  (a callback token without ``iat`` or living longer than allowed, P-13).
- ``abdm_request_status``: EXPIRED_THROTTLED (ABDM kept answering 1022 past the overall cap, P-19).
- ``abha_verification_method``: ABDM_LOGIN_DISCOVERY (P-1: ABDM's own login of the ABHA address, carried by a verified
  discovery callback, plus the strict match and the order phone's code).
- ``abha_agreement_channel``: CLINIC (P-3: a clinic or its EHR sent "agree" together with an M1 code — the SENDER's
  answer, never the ABHA holder's).

Revision ID: 0062_abdm_r1_values
Revises: 0061_abdm_link_otp_secret
"""
from alembic import op

revision = "0062_abdm_r1_values"
down_revision = "0061_abdm_link_otp_secret"
branch_labels = None
depends_on = None

VALUES = (
    ("abdm_hi_item_reason", ("CONSENT_REVOKED", "CONSENT_EXPIRED", "DEADLINE_PASSED", "NOT_YET_AVAILABLE",
                             "LAB_NOT_SERVED", "NOT_AGREED", "CONTENT_CHANGED")),
    ("abdm_drop_reason", ("KIND_MISMATCH", "TOKEN_LIFETIME")),
    ("abdm_request_status", ("EXPIRED_THROTTLED",)),
    ("abha_verification_method", ("ABDM_LOGIN_DISCOVERY",)),
    ("abha_agreement_channel", ("CLINIC",)),
)


def upgrade() -> None:
    for type_name, values in VALUES:
        for value in values:
            op.execute(f"ALTER TYPE {type_name} ADD VALUE IF NOT EXISTS '{value}'")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    # PostgreSQL cannot drop an enum value; rows that use one block the downgrade (app/migration_guard.py).
