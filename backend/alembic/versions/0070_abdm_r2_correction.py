"""Plan 06 review round 2 — the ABHA on an order can be corrected (fix list Q-5).

- ``abha_verification_attempts.abha_digest`` (Q-5): the ABHA NUMBER a patient named on their own route for an order sent
  with no ABHA (its keyed digest only); ``ck_abha_verification_attempts_named_by_patient``: only the patient's route
  names one (a sender never does — review C-7). Frozen like every other attempt column (0057's guard compares every
  column not listed as mutable). The service role reads it (column grant).
- ``trg_orders_abha_locked`` (Q-5): an order's ABHA number or address never changes once a care context of the order
  is LINKED or LINKING — a key rotation (the HMAC fingerprint moves) is the only exception. The code refuses it first
  (409 ABHA_LOCKED); this is the database's own line (DONT-DO #28).

Revision ID: 0070_abdm_r2_correction
Revises: 0069_abdm_r2_discovery
"""
import sqlalchemy as sa

from alembic import op

revision = "0070_abdm_r2_correction"
down_revision = "0069_abdm_r2_discovery"
branch_labels = None
depends_on = None

SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"
ORDERS_ABHA_LOCKED = f"""
CREATE OR REPLACE FUNCTION public.orders_abha_locked() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
BEGIN
    IF (NEW.abha_digest IS DISTINCT FROM OLD.abha_digest
            OR NEW.abha_address_digest IS DISTINCT FROM OLD.abha_address_digest)
            AND NEW.hmac_key_fp IS NOT DISTINCT FROM OLD.hmac_key_fp
            AND EXISTS (SELECT 1 FROM public.abdm_care_contexts c WHERE c.order_id = NEW.id
                        AND c.state IN ('LINKED', 'LINKING')) THEN
        RAISE EXCEPTION 'an order linked to an ABHA record keeps its ABHA (plan 06 review round 2, Q-5)'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""


def upgrade() -> None:
    op.add_column("abha_verification_attempts", sa.Column("abha_digest", sa.String(64), nullable=True))
    op.create_check_constraint("ck_abha_verification_attempts_named_by_patient", "abha_verification_attempts",
                               "abha_digest IS NULL OR initiated_by = 'PATIENT'")
    op.execute("GRANT SELECT (abha_digest) ON abha_verification_attempts TO network_app")
    op.execute(ORDERS_ABHA_LOCKED)
    op.execute("CREATE TRIGGER trg_orders_abha_locked BEFORE UPDATE ON orders FOR EACH ROW "
               "EXECUTE FUNCTION public.orders_abha_locked()")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute("DROP TRIGGER trg_orders_abha_locked ON orders")
    op.execute("DROP FUNCTION public.orders_abha_locked()")
    op.drop_constraint("ck_abha_verification_attempts_named_by_patient", "abha_verification_attempts", type_="check")
    op.drop_column("abha_verification_attempts", "abha_digest")
