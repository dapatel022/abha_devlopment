"""Plan 06 review round 1 — the transfer path.

- ``lab_abdm_profiles.bridge_missing_since`` (P-18): the first bridge check that did not list the lab, cleared when it is
  listed again. Serving a linked record stops only after ABDM_BRIDGE_REMOVAL_GRACE_HOURS of confirmed absence; one
  missed check never does. Not backfilled: an unknown start means "not known missing" (the next check sets it).
- ``abdm_hi_transfers`` INSERT rule (security minor M-3): a transfer names a LAB, and when it names an artefact, that
  artefact's lab and consent id — so a transfer can never serve one lab's artefact under another lab.

Revision ID: 0063_abdm_r1_transfer
Revises: 0062_abdm_r1_values
"""
import sqlalchemy as sa

from alembic import op

revision = "0063_abdm_r1_transfer"
down_revision = "0062_abdm_r1_values"
branch_labels = None
depends_on = None

SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"

TRANSFERS_INSERT = f"""
    CREATE OR REPLACE FUNCTION public.abdm_hi_transfers_insert() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM public.members m WHERE m.id = NEW.lab_member_id AND m.kind = 'LAB') THEN
            RAISE EXCEPTION 'a transfer belongs to a LAB member' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.consent_artefact_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM public.abdm_consent_artefacts a WHERE a.id = NEW.consent_artefact_id
                AND a.lab_member_id = NEW.lab_member_id AND a.consent_id = NEW.consent_id) THEN
            RAISE EXCEPTION 'a transfer serves its artefact''s lab and consent only' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""


def upgrade() -> None:
    op.add_column("lab_abdm_profiles", sa.Column("bridge_missing_since", sa.DateTime(timezone=True), nullable=True))
    op.execute("GRANT UPDATE (bridge_missing_since) ON lab_abdm_profiles TO network_app")
    op.execute(TRANSFERS_INSERT)
    op.execute("CREATE TRIGGER trg_abdm_hi_transfers_insert BEFORE INSERT ON abdm_hi_transfers FOR EACH ROW "
               "EXECUTE FUNCTION public.abdm_hi_transfers_insert()")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.execute("DROP TRIGGER IF EXISTS trg_abdm_hi_transfers_insert ON abdm_hi_transfers")
    op.execute("DROP FUNCTION IF EXISTS public.abdm_hi_transfers_insert()")
    op.drop_column("lab_abdm_profiles", "bridge_missing_since")
