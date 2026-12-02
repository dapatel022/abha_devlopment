-- Plan 06 review round 3 (spec M-4, security M-8; KNOWN-BUGS NB-032): the DEV database only, as the owner role.
-- Earlier live checks (members-join, orders, results, money, abdm, catalogue) left member API keys active — the keys
-- are stored hashed and nobody holds the raw values, but an active key is still a door. This revokes every ACTIVE
-- member key of a "– TEST ONLY" member named as the live checks name their keys ('ehr production', 'ehr', 'lis',
-- 'family'), created more than an hour ago (a check running now keeps its key), and writes the same audit row the API
-- writes (api_key.revoked: key id and prefix only; actor SYSTEM 'owner:housekeeping-NB-032'). It refuses (writes
-- nothing) if any such key belongs to a member that is not TEST ONLY. Run:
--   psql "$MIGRATION_DATABASE_URL" -v ON_ERROR_STOP=1 -f scripts/dev/revoke-stale-live-check-keys.sql
BEGIN;
CREATE TEMP TABLE stale_keys ON COMMIT DROP AS
  SELECT k.id, k.key_prefix, k.member_id, m.legal_name AS name
  FROM api_keys k JOIN members m ON m.id = k.member_id
  WHERE k.is_active AND k.revoked_at IS NULL AND k.name IN ('ehr production', 'ehr', 'lis', 'family')
    AND k.created_at < now() - interval '1 hour';
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM stale_keys WHERE name NOT LIKE '%TEST ONLY%') THEN
    RAISE EXCEPTION 'a key of a member that is not TEST ONLY would be revoked: nothing written';
  END IF;
END $$;
SELECT name AS member, count(*) AS keys FROM stale_keys GROUP BY name ORDER BY 1;
UPDATE api_keys SET is_active = false, revoked_at = now() WHERE id IN (SELECT id FROM stale_keys);
INSERT INTO audit_events (actor_key_id, actor_type, actor_user_id, action, subject_type, subject_id, member_id, detail)
  SELECT NULL, 'SYSTEM', 'owner:housekeeping-NB-032', 'api_key.revoked', 'api_key', id::text, member_id,
         jsonb_build_object('key_id', id::text, 'key_prefix', key_prefix) FROM stale_keys;
SELECT count(*) AS keys_revoked_with_an_audit_row FROM stale_keys;
COMMIT;
