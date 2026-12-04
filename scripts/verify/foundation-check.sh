#!/usr/bin/env bash
# Live check of plan 01 (foundation) against the RUNNING API, worker and database.
#
# Reads the database URLs from backend/.env (app role) and backend/alembic/.env (owner role)
# unless DATABASE_URL / MIGRATION_DATABASE_URL are set. Needs, in the environment:
#   OPERATOR_KEY   an operator API key (python -m app.cli create-operator-key --name … --actor …)
#   API_BASE       default http://127.0.0.1:8300
#   API_LOG        optional: the API process's log file, to check its access lines
# Needs the outbox worker running (the member's key arrives through a captured message, plan 02 round 2).
# Prints every request, its status code and body (keys masked); stops at the first failure.
set -euo pipefail
umask 077

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
API_BASE="${API_BASE:-http://127.0.0.1:8300}"
ACTOR="${ACTOR:-ops:foundation-check}"
: "${OPERATOR_KEY:?OPERATOR_KEY must be set}"
from_file() { grep -E "^$1=" "$2" | head -1 | cut -d= -f2-; }
DATABASE_URL="${DATABASE_URL:-$(from_file DATABASE_URL "$ROOT/backend/.env")}"
MIGRATION_DATABASE_URL="${MIGRATION_DATABASE_URL:-$(from_file MIGRATION_DATABASE_URL "$ROOT/backend/alembic/.env")}"
OWNER_URL="${MIGRATION_DATABASE_URL/+asyncpg/}"
APP_URL="${DATABASE_URL/+asyncpg/}"

# psql gets its connection (incl. password) through PG* environment variables of its own
# process, never through a command line that `ps` shows to every user.
pg() {  # pg URL psql-args…
  local url="${1#postgresql://}"; shift
  local creds="${url%%@*}" rest="${url#*@}"; local hostport="${rest%%/*}"
  PGUSER="${creds%%:*}" PGPASSWORD="${creds#*:}" PGHOST="${hostport%%:*}" PGPORT="${hostport##*:}" \
    PGDATABASE="${rest#*/}" psql "$@"
}

WORK="$(mktemp -d)"
BODY_FILE="$WORK/body"; HEADERS="$WORK/headers"
MEMBER_KEY=""; KEY_ID=""; KEY_REVOKED=""
STARTED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

# Keys travel in a private header file (curl -H @file), never on a command line visible in `ps`.
headers_for() { printf 'X-Actor-Id: %s\n' "$ACTOR" > "$HEADERS"; [[ -n "$1" ]] && printf 'X-API-Key: %s\n' "$1" >> "$HEADERS"; return 0; }

cleanup() {
  if [[ -n "$KEY_ID" && -z "$KEY_REVOKED" ]]; then   # never leave a test key active
    headers_for "$OPERATOR_KEY"
    curl -s -o /dev/null -X POST -H @"$HEADERS" "$API_BASE/api/v1/admin/api-keys/$KEY_ID/revoke" \
      && echo "(cleanup: revoked test key $KEY_ID)"
  fi
  rm -rf "$WORK"
}
trap cleanup EXIT

STEP=0
fail() { echo "FAILED at step $STEP: $*" >&2; exit 1; }
step() { STEP=$((STEP + 1)); echo; echo "== $STEP. $*"; }

call() {  # call METHOD PATH KEY [JSON] → STATUS, BODY
  local method="$1" path="$2" key="$3" data="${4:-}"
  headers_for "$key"
  local args=(-s -o "$BODY_FILE" -w '%{http_code}' -X "$method" "$API_BASE$path" -H @"$HEADERS")
  [[ -n "$data" ]] && args+=(-H 'Content-Type: application/json' -d "$data")
  STATUS=$(curl "${args[@]}")
  BODY=$(cat "$BODY_FILE")
  echo "\$ curl -X $method $path ${key:+-H 'X-API-Key: ${key:0:12}…'} ${data:+-d '$data'}"
  echo "→ $STATUS $(sed -E 's/"key":"onk_[^"]*"/"key":"onk_…(hidden)"/g' <<<"$BODY")"
}
expect_status() { [[ "$STATUS" == "$1" ]] || fail "expected HTTP $1, got $STATUS"; }
cli() { (cd "$ROOT/backend" && .venv/bin/python -m app.cli "$@"); }
latest_message_text() {  # latest_message_text PHONE TEMPLATE — the newest DELIVERED captured message
  local id=""
  for _ in $(seq 1 20); do
    id=$(cli messages-list --to "$1" --limit 5 | awk -F'\t' -v t="$2" '$3 == t && $6 == "DELIVERED" {print $1; exit}')
    [[ -n "$id" ]] && break; sleep 0.5
  done
  [[ -n "$id" ]] || fail "no DELIVERED $2 message (is the worker running?)"
  cli messages-show "$id"
}
owner_sql() { echo "\$ psql (network_owner) -c \"$1\"" >&2; pg "$OWNER_URL" -tA -v ON_ERROR_STOP=1 -c "$1"; }
# must_refuse ROLE_URL LABEL SQL PATTERN: runs SQL in a rolled-back transaction; it must fail with PATTERN.
must_refuse() {
  local out
  out=$(printf 'BEGIN;\n%s;\nROLLBACK;\n' "$3" | pg "$1" -tA -v ON_ERROR_STOP=1 2>&1) && fail "$2 was NOT refused"
  grep -qiE "$4" <<<"$out" || fail "$2 failed for the wrong reason: $out"
  echo "\$ psql ($2) → refused: $(grep -oiE "$4" <<<"$out" | head -1)"
}

step "health and readiness"
call GET /health ""; expect_status 200
call GET /ready ""; expect_status 200

# Plan 02 review round 2 (R2-I1): the operator never receives a member's key. A member key is collected the way
# a real member collects it: an app is invited, joins, is approved, and opens the one-time claim link sent to it.
APP_PHONE="+91995$(printf '%04d' $(( RANDOM % 10000 )))$(printf '%03d' $(( RANDOM % 1000 )))"
APP_NAME="Foundation Check EHR – TEST ONLY"
step "operator invites an app member"
call POST /api/v1/admin/invites "$OPERATOR_KEY" "{\"kind\":\"APP\",\"legal_name\":\"$APP_NAME\",\"channel\":\"SMS\",\"destination\":\"$APP_PHONE\"}"
expect_status 201
MEMBER_ID=$(jq -r .member_id <<<"$BODY")

step "stored member row has the exact values"
ROW=$(owner_sql "SELECT kind || '|' || legal_name || '|' || verification_status FROM members WHERE id = '$MEMBER_ID'")
echo "→ $ROW"
[[ "$ROW" == "APP|$APP_NAME|PENDING" ]] || fail "stored row is '$ROW'"

step "a pending member gets no key: the operator route refuses"
call POST "/api/v1/admin/members/$MEMBER_ID/api-keys" "$OPERATOR_KEY" '{"name":"too early"}'
expect_status 409; [[ "$(jq -r .detail.code <<<"$BODY")" == "CLAIM_NOT_POSSIBLE" ]] || fail "wrong refusal"

step "the app joins through its link and is approved"
LINK=$(latest_message_text "$APP_PHONE" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1)
call POST "/api/v1/public/invites/complete" "" "{\"token\":\"$LINK\",\"data\":{\"kind\":\"APP\",\"legal_name\":\"$APP_NAME\",\"app_kind\":\"EHR\",\"webhook_url\":\"https://ehr.example/hooks\"}}"
expect_status 200
call POST "/api/v1/admin/members/$MEMBER_ID/evidence" "$OPERATOR_KEY" '{"kind":"COMPANY_REGISTRATION","document_name":"mca.pdf","content_type":"application/pdf","size_bytes":100}'
expect_status 201; EVIDENCE=$(jq -r .id <<<"$BODY")
call GET "/api/v1/admin/members/$MEMBER_ID" "$OPERATOR_KEY"; expect_status 200; VERSION=$(jq -r .profile_version <<<"$BODY")
call POST "/api/v1/admin/members/$MEMBER_ID/verification" "$OPERATOR_KEY" "{\"decision\":\"APPROVE\",\"note\":\"Company register checked\",\"evidence_ids\":[\"$EVIDENCE\"],\"profile_version\":$VERSION}"
expect_status 200

step "operator authorises a key: the response carries a claim id, never a key or link"
call POST "/api/v1/admin/members/$MEMBER_ID/api-keys" "$OPERATOR_KEY" '{"name":"ehr system"}'
expect_status 201
grep -qE '(onk|oni)_' <<<"$BODY" && fail "the operator's response contains a key or link token"
CLAIM=$(latest_message_text "$APP_PHONE" KEY_CLAIM | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1)
call POST "/api/v1/public/api-key-claims/collect" "" "{\"token\":\"$CLAIM\",\"claim\":true}"; expect_status 201
MEMBER_KEY=$(jq -r .key <<<"$BODY"); KEY_ID=$(jq -r .id <<<"$BODY")

step "the new key sees its own member"
call GET /api/v1/members/me "$MEMBER_KEY"; expect_status 200
[[ "$(jq -r .id <<<"$BODY")" == "$MEMBER_ID" ]] || fail "members/me returned a different member"

step "the member key is refused on operator routes"
call GET /api/v1/admin/members "$MEMBER_KEY"; expect_status 403

step "stored values: no raw key, audit rows, outbox event delivered"
LEAK=$(printf "SELECT count(*) FROM api_keys k WHERE strpos(row_to_json(k)::text, '%s') > 0;" "$MEMBER_KEY" \
       | pg "$OWNER_URL" -tA -v ON_ERROR_STOP=1)
echo "→ rows containing the raw key: $LEAK"; [[ "$LEAK" == "0" ]] || fail "raw key found in api_keys"
AUDIT=$(owner_sql "SELECT string_agg(action || ':' || actor_type || ':' || coalesce(actor_user_id,''), ',' ORDER BY occurred_at) FROM audit_events WHERE member_id = '$MEMBER_ID' AND action IN ('member.invited', 'api_key_claim.issued', 'api_key.created')")
echo "→ audit for member (in time order): $AUDIT"
[[ "$AUDIT" == "member.invited:API_KEY:$ACTOR,api_key_claim.issued:API_KEY:$ACTOR,api_key.created:LINK:" ]] || fail "audit rows are '$AUDIT'"
for _ in $(seq 1 10); do
  OUTBOX=$(owner_sql "SELECT status FROM outbox_events WHERE member_id = '$MEMBER_ID' AND event_type = 'member.created'" 2>/dev/null)
  [[ "$OUTBOX" == "DONE" ]] && break; sleep 1
done
echo "→ outbox member.created status: $OUTBOX"; [[ "$OUTBOX" == "DONE" ]] || fail "outbox event not DONE (is the worker running?)"

step "revoke the key; it is refused on the very next request"
call POST "/api/v1/admin/api-keys/$KEY_ID/revoke" "$OPERATOR_KEY"; expect_status 200; KEY_REVOKED=1
call GET /api/v1/members/me "$MEMBER_KEY"; expect_status 401

step "database roles and the append-only audit trail"
ROLE=$(pg "$APP_URL" -tA -c "SELECT current_user || '|' || r.rolsuper || '|' || EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = 'public' AND tableowner = current_user) || '|' || has_schema_privilege(current_user, 'public', 'CREATE') FROM pg_roles r WHERE r.rolname = current_user")
echo "\$ psql (service URL) current_user|superuser|owns tables|can create → $ROLE"
[[ "$ROLE" == "network_app|false|false|false" ]] || fail "the service URL is not the restricted app role: $ROLE"
must_refuse "$APP_URL" "network_app UPDATE audit_events" "UPDATE audit_events SET action = action" "permission denied|append-only"
must_refuse "$APP_URL" "network_app DELETE api_keys" "DELETE FROM api_keys" "permission denied"
must_refuse "$OWNER_URL" "network_owner DELETE audit_events" "DELETE FROM audit_events" "append-only"
must_refuse "$OWNER_URL" "network_owner TRUNCATE audit_events" "TRUNCATE audit_events" "append-only"
must_refuse "$APP_URL" "network_app UPDATE api_keys.role" "UPDATE api_keys SET role = 'OPERATOR'" "permission denied"
must_refuse "$OWNER_URL" "network_owner UPDATE api_keys.role" "UPDATE api_keys SET role = role WHERE false; UPDATE api_keys SET member_id = NULL" "immutable|check constraint"

step "the database server log records no values"
SENTINEL="SENTINEL-$RANDOM$RANDOM"
PROVOKED=$(printf "BEGIN; INSERT INTO members (kind, legal_name) VALUES ('%s', 'x'); ROLLBACK;" "$SENTINEL" \
  | pg "$APP_URL" -tA 2>&1 || true)
grep -q "invalid input value" <<<"$PROVOKED" || fail "the probe error was not raised by the server: $PROVOKED"
sleep 1
LOGS=$(docker compose -f "$ROOT/docker-compose.yml" logs --since 24h postgres)
[[ -n "$LOGS" ]] || fail "could not read the postgres log (docker compose logs returned nothing)"
HITS=$(grep -c "$SENTINEL" <<<"$LOGS" || true)
echo "→ provoked a server error carrying $SENTINEL; log readable ($(wc -l <<<"$LOGS") lines); occurrences: $HITS"
[[ "$HITS" == "0" ]] || fail "the postgres log recorded a submitted value"

step "the running API and worker hold no owner or superuser credentials"
for PROC in 'uvicorn app.main:create_app' 'app.outbox.worker'; do
  PID=$(pgrep -f "$PROC" | head -1 || true)
  [[ -n "$PID" ]] || fail "no running process matching '$PROC'"
  ENV_DUMP=$(ps eww -o command= -p "$PID")
  grep -q "DATABASE_URL=\|uvicorn\|outbox" <<<"$ENV_DUMP" || fail "could not read process $PID"
  for NAME in MIGRATION_DATABASE_URL NETWORK_OWNER_PASSWORD POSTGRES_PASSWORD; do
    if grep -q "$NAME=" <<<"$ENV_DUMP"; then fail "process $PID ($PROC) has $NAME in its environment"; fi
  done
  echo "→ $PROC (pid $PID): no owner or superuser variables"
done
for NAME in MIGRATION_DATABASE_URL NETWORK_OWNER_PASSWORD POSTGRES_PASSWORD; do
  if grep -q "^$NAME=" "$ROOT/backend/.env"; then fail "backend/.env (read by the API and worker) contains $NAME"; fi
done
echo "→ backend/.env (the only file they read) has none of them; the service also refuses to start with them"

if [[ -n "${API_LOG:-}" ]]; then
  step "the API access log: timestamped, route templates, no keys"
  grep -qE "^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:,]+ INFO app.access GET /api/v1/members/me 401" "$API_LOG" \
    || fail "no timestamped access line for the 401 above"
  grep -qE "app.access POST /api/v1/admin/members/\{member_id\}/api-keys 201" "$API_LOG" || fail "access line does not use the route template"
  grep -q "$MEMBER_ID" "$API_LOG" && fail "a member id from a path appears in the access log"
  grep -q "onk_" "$API_LOG" && fail "an API key appears in the API log"
  echo "→ $(grep -c 'app.access' "$API_LOG") access lines; templates only; no ids or keys"
fi

echo
echo "FOUNDATION CHECK PASSED"
