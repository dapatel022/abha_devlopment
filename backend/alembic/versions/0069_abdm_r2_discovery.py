"""Plan 06 review round 2 — discovery binds only on ABDM's verified number (fix list Q-15, security minor M-2).

- ``trg_abha_verifications_discovery_login`` (Q-15 + security M-2): an ``ABDM_LOGIN_DISCOVERY`` verification (a
  BINDING method since round 1's P-1) needs (a) the ABHA number ABDM verified (``abha_digest``) — demographics and the
  order phone's code never bind without it; (b) a DISCOVER that offered a care context of THIS order on the
  demographic path within the last day, received at the same facility as the LINK_CONFIRM that carried the code. The
  service role can no longer bind any order to any address by citing some LINK_CONFIRM. Insert only: older rows (none
  outside dev) are not re-judged (DONT-DO #65).
- ``trg_abdm_discovery_matches_insert`` (security M-2): a match cites a DISCOVER callback (not dropped) received at
  the care context's lab's facility, and its time is never in the future (a future time would keep a match inside the
  30-minute link window for ever).

Revision ID: 0069_abdm_r2_discovery
Revises: 0068_abdm_r2_agreements
"""
from alembic import op

revision = "0069_abdm_r2_discovery"
down_revision = "0068_abdm_r2_agreements"
branch_labels = None
depends_on = None

SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"


def _raise(message: str) -> str:
    return f"RAISE EXCEPTION '{message.replace(chr(39), chr(39) * 2)}' USING ERRCODE = 'check_violation';"


DISCOVERY_LOGIN = f"""
CREATE OR REPLACE FUNCTION public.abha_verifications_discovery_login() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
AS $$
BEGIN
    IF NEW.method::text = 'ABDM_LOGIN_DISCOVERY' THEN
        IF NEW.abha_digest IS NULL THEN
            {_raise("a binding through discovery records the ABHA number ABDM verified (review round 2, Q-15)")}
        END IF;
        IF NOT EXISTS (SELECT 1 FROM public.abdm_discovery_matches m
                JOIN public.abdm_care_contexts cc ON cc.id = m.care_context_id
                JOIN public.abdm_callbacks d ON d.id = m.callback_id
                JOIN public.abdm_callbacks lc ON lc.id = NEW.callback_id
                WHERE cc.order_id = NEW.order_id AND m.matched_by = 'ABDM_DEMOGRAPHICS' AND d.kind = 'DISCOVER'
                  AND d.status <> 'DROPPED' AND lc.kind = 'LINK_CONFIRM'
                  AND d.facility_header IS NOT DISTINCT FROM lc.facility_header
                  AND m.created_at > pg_catalog.now() - interval '1 day') THEN
            {_raise("a binding through discovery needs a DISCOVER that offered this order at the same facility")}
        END IF;
    END IF;
    RETURN NEW;
END $$"""

MATCHES_INSERT = f"""
CREATE OR REPLACE FUNCTION public.abdm_discovery_matches_insert() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH} AS $$
BEGIN
    IF NEW.created_at > pg_catalog.now() THEN
        {_raise("a discovery match is never dated in the future")}
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.abdm_callbacks d
            JOIN public.abdm_care_contexts cc ON cc.id = NEW.care_context_id
            JOIN public.members m ON m.id = cc.lab_member_id
            WHERE d.id = NEW.callback_id AND d.kind = 'DISCOVER' AND d.status <> 'DROPPED'
              AND d.facility_header IS NOT DISTINCT FROM m.hfr_id) THEN
        {_raise("a discovery match cites the DISCOVER, at the care context's lab, that offered it")}
    END IF;
    RETURN NEW;
END $$"""


def upgrade() -> None:
    op.execute(DISCOVERY_LOGIN)
    op.execute("CREATE TRIGGER trg_abha_verifications_discovery_login BEFORE INSERT ON abha_verifications FOR EACH ROW "
               "EXECUTE FUNCTION abha_verifications_discovery_login()")
    op.execute(MATCHES_INSERT)
    op.execute("CREATE TRIGGER trg_abdm_discovery_matches_insert BEFORE INSERT ON abdm_discovery_matches FOR EACH ROW "
               "EXECUTE FUNCTION abdm_discovery_matches_insert()")


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_abdm_discovery_matches_insert ON abdm_discovery_matches")
    op.execute("DROP FUNCTION public.abdm_discovery_matches_insert()")
    op.execute("DROP TRIGGER trg_abha_verifications_discovery_login ON abha_verifications")
    op.execute("DROP FUNCTION public.abha_verifications_discovery_login()")
