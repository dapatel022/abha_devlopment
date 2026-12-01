-- Plan 06 review round 2 (spec M-6): the DEV database only, as the owner role, once.
-- Round 1's housekeeping (ledger Ruling R1-46) switched 344 leftover "– TEST ONLY" labs to accepting_orders = false
-- without an audit row, so each one's last member.accepting_orders_changed row still said {"accepting": true}.
-- This writes the missing row for every such lab (actor SYSTEM, 'owner:housekeeping-R1-46'), so each audit trail
-- matches the lab's state. It refuses (writes nothing) if any affected lab is not a TEST ONLY lab.
BEGIN;
CREATE TEMP TABLE r1_46 ON COMMIT DROP AS
  WITH last AS (SELECT DISTINCT ON (subject_id) subject_id, detail FROM audit_events
                WHERE action = 'member.accepting_orders_changed' AND subject_type = 'member'
                ORDER BY subject_id, occurred_at DESC)
  SELECT m.id, m.legal_name AS name FROM members m JOIN last l ON l.subject_id = m.id::text
  WHERE m.kind = 'LAB' AND NOT m.accepting_orders AND l.detail->>'accepting' = 'true';
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM r1_46 WHERE name NOT LIKE '%TEST ONLY%') THEN
    RAISE EXCEPTION 'a lab that is not TEST ONLY would be touched: nothing written';
  END IF;
END $$;
INSERT INTO audit_events (actor_key_id, actor_type, actor_user_id, action, subject_type, subject_id, member_id, detail)
  SELECT NULL, 'SYSTEM', 'owner:housekeeping-R1-46', 'member.accepting_orders_changed', 'member', id::text, id,
         '{"accepting": false}'::jsonb FROM r1_46;
SELECT count(*) AS audit_rows_written FROM r1_46;
COMMIT;
