#!/usr/bin/env bash
# Live check of plan 02 (members join) against the RUNNING API, worker and database.
#
# The full join journey through the public API, exactly as a member would use it:
#   operator invites a lab → the worker delivers the (locally captured) message → the link is opened
#   twice (not used up) → submitted (channel confirmed) → the lab's admin signs in by phone OTP →
#   adds evidence → the operator approves → the admin turns "accepting orders" on → can receive = true
#   → suspended → false (but can still read its profile, R-01) → unsuspended → true → staff invite →
#   staff signs in → staff cannot toggle → sign-out → then the stored values and the logs are read
#   back to prove phone numbers are protected and no OTP, token or phone number leaked.
#
# Needs, in the environment:
#   OPERATOR_KEY   an operator API key (python -m app.cli create-operator-key --name … --actor …)
#   API_LOG        the API process's log file      WORKER_LOG   the worker process's log file
#   API_BASE       default http://127.0.0.1:8300
# Reads the database URLs from backend/.env (app role) and backend/alembic/.env (owner role).
# Secrets (keys, tokens, OTPs) never appear in this script's output: they live in private files and
# every printed body is masked.
set -euo pipefail
umask 077

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BACKEND="$ROOT/backend"
API_BASE="${API_BASE:-http://127.0.0.1:8300}"
ACTOR="${ACTOR:-ops:members-join-check}"
: "${OPERATOR_KEY:?OPERATOR_KEY must be set}"
: "${API_LOG:?API_LOG must point at the API log file}"
: "${WORKER_LOG:?WORKER_LOG must point at the worker log file}"
from_file() { grep -E "^$1=" "$2" | head -1 | cut -d= -f2-; }
OWNER_URL="$(from_file MIGRATION_DATABASE_URL "$BACKEND/alembic/.env")"; OWNER_URL="${OWNER_URL/+asyncpg/}"

pg() {  # pg URL psql-args… — credentials via PG* variables of psql's own process, never argv
  local url="${1#postgresql://}"; shift
  local creds="${url%%@*}" rest="${url#*@}"; local hostport="${rest%%/*}"
  PGUSER="${creds%%:*}" PGPASSWORD="${creds#*:}" PGHOST="${hostport%%:*}" PGPORT="${hostport##*:}" \
    PGDATABASE="${rest#*/}" psql "$@"
}
owner_sql() { echo "\$ psql (network_owner) -c \"$1\"" >&2; pg "$OWNER_URL" -tA -v ON_ERROR_STOP=1 -c "$1"; }
cli() { (cd "$BACKEND" && .venv/bin/python -m app.cli "$@"); }

WORK="$(mktemp -d)"; BODY_FILE="$WORK/body"; HEADERS="$WORK/headers"; SECRETS="$WORK/secrets"
touch "$SECRETS"
trap 'rm -rf "$WORK"' EXIT
remember() { printf '%s\n' "$1" >> "$SECRETS"; }   # every secret seen, for the leak checks at the end

# Fictional test numbers, new each run (OTP limits are per number).
rnd() { printf '%04d' $(( (RANDOM * 32768 + RANDOM) % 10000 )); }
LAB_PHONE="+91990$(rnd)$(rnd | cut -c1-3)"
ADMIN_PHONE="+91991$(rnd)$(rnd | cut -c1-3)"
STAFF_PHONE="+91992$(rnd)$(rnd | cut -c1-3)"
for p in "$LAB_PHONE" "$ADMIN_PHONE" "$STAFF_PHONE"; do remember "${p#+91}"; done

STEP=0
fail() { echo "FAILED at step $STEP: $*" >&2; exit 1; }
step() { STEP=$((STEP + 1)); echo; echo "== $STEP. $*"; }
mask() { sed -E 's/(onk|ons|oni)_[A-Za-z0-9_-]+/\1_…(hidden)/g; s/\+?9?1?9[0-9]{9}/…(phone)/g'; }

# call METHOD PATH AUTH [JSON] — AUTH is "op", "none", "bearer:<token>"; sets STATUS and BODY.
call() {
  local method="$1" path="$2" auth="$3" data="${4:-}"
  : > "$HEADERS"
  case "$auth" in
    op) printf 'X-API-Key: %s\nX-Actor-Id: %s\n' "$OPERATOR_KEY" "$ACTOR" >> "$HEADERS" ;;
    bearer:*) printf 'Authorization: Bearer %s\n' "${auth#bearer:}" >> "$HEADERS" ;;
  esac
  local args=(-s -o "$BODY_FILE" -w '%{http_code}' -X "$method" "$API_BASE$path" -H @"$HEADERS")
  [[ -n "$data" ]] && args+=(-H 'Content-Type: application/json' --data-binary @-)
  STATUS=$(printf '%s' "$data" | curl "${args[@]}")
  BODY=$(cat "$BODY_FILE")
  local who="$auth"; [[ "$auth" == bearer:* ]] && who="session"
  echo "\$ curl -X $method $(mask <<<"$path") [$who]${data:+ -d '$(mask <<<"$data")'}"
  echo "→ $STATUS $(mask <<<"$BODY")"
}
expect() { [[ "$STATUS" == "$1" ]] || fail "expected HTTP $1, got $STATUS"; }
field() { jq -r "$1" <<<"$BODY"; }

# The worker delivers captured messages; wait for the newest one to a number, then read its text.
latest_message_text() {  # latest_message_text PHONE TEMPLATE
  local id=""
  for _ in $(seq 1 20); do
    id=$(cli messages-list --to "$1" --limit 5 | awk -F'\t' -v t="$2" '$3 == t && $6 == "DELIVERED" {print $1; exit}')
    [[ -n "$id" ]] && break; sleep 0.5
  done
  [[ -n "$id" ]] || fail "no DELIVERED $2 message to …${1: -4} (is the worker running?)"
  cli messages-show "$id"
}

STARTED_LOG_API=$(wc -l < "$API_LOG"); STARTED_LOG_WORKER=$(wc -l < "$WORKER_LOG")

# --------------------------------------------------------------------------------------------- journey
step "health and readiness"
call GET /health none; expect 200
call GET /ready none; expect 200

step "operator invites a lab by SMS (the response never carries the link)"
call POST /api/v1/admin/invites op "{\"kind\":\"LAB\",\"legal_name\":\"Sahyadri Live Check Diagnostics – TEST ONLY\",\"channel\":\"SMS\",\"destination\":\"$LAB_PHONE\"}"
expect 201
MEMBER_ID=$(field .member_id)
grep -q "oni_" <<<"$BODY" && fail "the invite response contains the link token"

step "the worker delivers the captured message; the link is read from the local capture inbox"
TEXT=$(latest_message_text "$LAB_PHONE" MEMBER_INVITE)
INVITE_TOKEN=$(grep -oE 'oni_[A-Za-z0-9_-]+' <<<"$TEXT" | head -1); remember "$INVITE_TOKEN"
[[ -n "$INVITE_TOKEN" ]] || fail "no link in the message"
grep -q "Sahyadri" <<<"$TEXT" && fail "an unverified member's name was put in a message (ruling P-21)"
echo "→ message delivered by local-capture; link found (hidden); no member name in it"

step "opening the link twice does not use it up"
call GET "/api/v1/public/invites/$INVITE_TOKEN" none; expect 200
call GET "/api/v1/public/invites/$INVITE_TOKEN" none; expect 200
[[ "$(field .purpose)" == "MEMBER_JOIN" && "$(field .member_kind)" == "LAB" ]] || fail "wrong invite details"

step "the lab submits its profile and first admin through the link"
JOIN=$(cat <<JSON
{"kind":"LAB","legal_name":"Sahyadri Live Check Diagnostics – TEST ONLY",
 "address":{"line1":"12 Karve Road","city":"Pune","district":"Pune","state":"MH","pincode":"411004"},
 "ce_registration":{"number":"MH/CE/2024/LIVE1","state":"MH"},
 "location":{"latitude":18.5074,"longitude":73.8077},
 "opening_hours":[{"day":"MON","opens":"07:00","closes":"20:00"}],
 "admin":{"full_name":"Asha Live Check","phone":"$ADMIN_PHONE"}}
JSON
)
call POST "/api/v1/public/invites/$INVITE_TOKEN" none "$JOIN"; expect 200
[[ "$(field .channel_confirmed)" == "true" ]] || fail "channel not confirmed"
call POST "/api/v1/public/invites/$INVITE_TOKEN" none "$JOIN"; expect 404

step "stored member row: channel confirmed by the link, contact protected, profile exact"
ROW=$(owner_sql "SELECT verification_status || '|' || (channel_confirmed_at IS NOT NULL) || '|' || contact_channel || '|' || contact_phone_mask || '|' || length(contact_phone_digest) || '|' || address_line1 || '|' || ce_registration_number FROM members WHERE id = '$MEMBER_ID'")
echo "→ $ROW"
[[ "$ROW" == "PENDING|true|SMS|******${LAB_PHONE: -4}|64|12 Karve Road|MH/CE/2024/LIVE1" ]] || fail "stored row is '$ROW'"

step "the lab admin signs in by phone OTP (the code is read from the capture inbox)"
call POST /api/v1/auth/otp/request none "{\"phone\":\"$ADMIN_PHONE\"}"; expect 202
CHALLENGE=$(field .challenge_id)
OTP=$(latest_message_text "$ADMIN_PHONE" OTP | grep -oE '\b[0-9]{6}\b' | head -1); remember "$OTP"
call POST /api/v1/auth/otp/verify none "{\"challenge_id\":\"$CHALLENGE\",\"code\":\"$OTP\"}"; expect 200
ADMIN_TOKEN=$(field .session_token); remember "$ADMIN_TOKEN"; ADMIN_USER=$(field .user.id)
[[ "$(field '.memberships[0].role')" == "LAB_ADMIN" ]] || fail "admin membership missing"
call POST /api/v1/auth/otp/verify none "{\"challenge_id\":\"$CHALLENGE\",\"code\":\"$OTP\"}"; expect 401

step "the PENDING lab sees its own complete profile (R-02) and adds its registration evidence"
call GET /api/v1/members/me "bearer:$ADMIN_TOKEN"; expect 200
[[ "$(field .verification_status)|$(field '.missing_fields|length')" == "PENDING|0" ]] || fail "profile not complete"
call POST /api/v1/members/me/evidence "bearer:$ADMIN_TOKEN" '{"kind":"CE_REGISTRATION","document_name":"ce-certificate.pdf","content_type":"application/pdf","size_bytes":182000}'
expect 201; EVIDENCE_ID=$(field .id)
[[ "$(field .source)" == "MEMBER" ]] || fail "evidence source not recorded"

step "the operator approves with that evidence"
call POST "/api/v1/admin/members/$MEMBER_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"State clinical establishment register checked\",\"evidence_ids\":[\"$EVIDENCE_ID\"]}"
expect 200; [[ "$(field .verification_status)" == "APPROVED" ]] || fail "not approved"

step "the admin turns 'accepting orders' on; the lab can now receive orders (computed live)"
call GET /api/v1/members/me/eligibility "bearer:$ADMIN_TOKEN"; expect 200
[[ "$(field .reasons[0])" == "NOT_ACCEPTING_ORDERS" ]] || fail "expected NOT_ACCEPTING_ORDERS first"
call PUT /api/v1/members/me/accepting-orders "bearer:$ADMIN_TOKEN" '{"accepting":true}'; expect 200
call GET /api/v1/members/me/eligibility "bearer:$ADMIN_TOKEN"; expect 200
[[ "$(field .can_receive_orders)" == "true" ]] || fail "lab cannot receive"

step "suspension stops receiving but not reading (R-01); un-suspending restores it"
call POST "/api/v1/admin/members/$MEMBER_ID/suspend" op '{"reason":"OPERATOR_REVIEW"}'; expect 200
call GET /api/v1/members/me/eligibility "bearer:$ADMIN_TOKEN"; expect 200
[[ "$(field .can_receive_orders)|$(field .reasons[0])" == "false|SUSPENDED" ]] || fail "suspension did not stop receiving"
call GET /api/v1/members/me "bearer:$ADMIN_TOKEN"; expect 200
call POST "/api/v1/admin/members/$MEMBER_ID/unsuspend" op; expect 200
[[ "$(field .verification_status)" == "APPROVED" ]] || fail "approval lost on un-suspend"
call GET /api/v1/members/me/eligibility "bearer:$ADMIN_TOKEN"; expect 200
[[ "$(field .can_receive_orders)" == "true" ]] || fail "not receivable after un-suspend"

step "the admin invites a staff member; staff accepts the link and signs in by OTP"
call POST /api/v1/members/me/staff-invites "bearer:$ADMIN_TOKEN" "{\"role\":\"LAB_STAFF\",\"full_name\":\"Sam Live Check\",\"phone\":\"$STAFF_PHONE\"}"
expect 201
STAFF_TEXT=$(latest_message_text "$STAFF_PHONE" STAFF_INVITE)
STAFF_INVITE=$(grep -oE 'oni_[A-Za-z0-9_-]+' <<<"$STAFF_TEXT" | head -1); remember "$STAFF_INVITE"
grep -q "Sam Live Check" <<<"$STAFF_TEXT" && fail "the invitee name typed by the admin was put in the message"
call POST "/api/v1/public/invites/$STAFF_INVITE" none '{"accept":true}'; expect 200
call POST /api/v1/auth/otp/request none "{\"phone\":\"$STAFF_PHONE\"}"; expect 202
STAFF_CHALLENGE=$(field .challenge_id)
STAFF_OTP=$(latest_message_text "$STAFF_PHONE" OTP | grep -oE '\b[0-9]{6}\b' | head -1); remember "$STAFF_OTP"
call POST /api/v1/auth/otp/verify none "{\"challenge_id\":\"$STAFF_CHALLENGE\",\"code\":\"$STAFF_OTP\"}"; expect 200
STAFF_TOKEN=$(field .session_token); remember "$STAFF_TOKEN"

step "staff can read but cannot change the lab's switch or profile"
call GET /api/v1/members/me "bearer:$STAFF_TOKEN"; expect 200
call PUT /api/v1/members/me/accepting-orders "bearer:$STAFF_TOKEN" '{"accepting":false}'; expect 403
[[ "$(field .detail.code)" == "ROLE_NOT_ALLOWED" ]] || fail "wrong refusal"
call PATCH /api/v1/members/me "bearer:$STAFF_TOKEN" '{"legal_name":"Renamed By Staff"}'; expect 403

step "a number nobody holds gets the same answer and no message"
call POST /api/v1/auth/otp/request none '{"phone":"+919999999999"}'; expect 202
[[ "$(field 'keys|join(",")')" == "challenge_id,expires_in_seconds" ]] || fail "different answer shape"

step "sign-out revokes the session on the very next request"
call POST /api/v1/auth/sign-out "bearer:$STAFF_TOKEN"; expect 200
call GET /api/v1/members/me "bearer:$STAFF_TOKEN"; expect 401
call POST /api/v1/auth/sign-out "bearer:$ADMIN_TOKEN"; expect 200

# --------------------------------------------------------------------------------------------- stored values
step "stored people: phone numbers protected (digest + ciphertext + mask), never plain"
USERS=$(owner_sql "SELECT phone_mask || '|' || length(phone_digest) || '|' || (phone_encrypted LIKE 'gAAAA%') FROM users WHERE id = '$ADMIN_USER'")
echo "→ admin user: $USERS"
[[ "$USERS" == "******${ADMIN_PHONE: -4}|64|true" ]] || fail "admin phone not stored protected: $USERS"
CODES=$(owner_sql "SELECT count(*) FILTER (WHERE length(code_hash) = 64) || '|' || count(*) FROM otp_challenges WHERE user_id = '$ADMIN_USER'")
echo "→ admin OTP challenges with a 64-hex code hash | total: $CODES"
SESS=$(owner_sql "SELECT count(*) FILTER (WHERE revoked_at IS NOT NULL AND length(token_hash) = 64) FROM user_sessions WHERE user_id = '$ADMIN_USER'")
[[ "$SESS" -ge 1 ]] || fail "admin session not stored as a revoked hash"

step "no phone number, link token, session token or OTP appears in ANY table"
TABLES=$(owner_sql "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1")
HITS=0
while IFS= read -r secret; do
  [[ -z "$secret" ]] && continue
  for t in $TABLES; do
    [[ ${#secret} -le 6 && "$t" != "otp_challenges" && "$t" != "user_sessions" ]] && continue  # OTPs: where codes live
    n=$(printf "SELECT count(*) FROM \"%s\" x WHERE strpos(row_to_json(x)::text, '%s') > 0;" "$t" "$secret" \
        | pg "$OWNER_URL" -tA -v ON_ERROR_STOP=1)
    if [[ "$n" != "0" ]]; then echo "  leak: a secret of length ${#secret} found in $t"; HITS=$((HITS + n)); fi
  done
done < "$SECRETS"
echo "→ checked $(grep -c . "$SECRETS") secrets against $(wc -w <<<"$TABLES") tables: $HITS hits"
[[ "$HITS" == "0" ]] || fail "plaintext secrets stored"

step "audit trail: the link holder and the signed-in user are recorded by door, with typed details"
AUDIT=$(owner_sql "SELECT string_agg(action || ':' || actor_type, ',' ORDER BY occurred_at) FROM audit_events WHERE member_id = '$MEMBER_ID' AND action IN ('member.joined','evidence.added','member.verification_decided','member.accepting_orders_changed','member.suspended','member.unsuspended')")
echo "→ $AUDIT"
[[ "$AUDIT" == "member.joined:LINK,evidence.added:DASHBOARD_USER,member.verification_decided:API_KEY,member.accepting_orders_changed:DASHBOARD_USER,member.suspended:API_KEY,member.unsuspended:API_KEY" ]] \
  || fail "audit rows are '$AUDIT'"
WHO=$(owner_sql "SELECT actor_user_id FROM audit_events WHERE member_id = '$MEMBER_ID' AND action = 'evidence.added'")
[[ "$WHO" == "$ADMIN_USER" ]] || fail "evidence audit row does not name the signed-in user"
NOTE=$(owner_sql "SELECT count(*) FROM audit_events a WHERE strpos(row_to_json(a)::text, 'register checked') > 0")
[[ "$NOTE" == "0" ]] || fail "the operator's free-text note reached the audit trail"

# --------------------------------------------------------------------------------------------- logs
step "the API and worker logs from this run contain no phone number, OTP or token"
RUN_LOGS="$WORK/run.log"
tail -n +"$((STARTED_LOG_API + 1))" "$API_LOG" > "$RUN_LOGS"; tail -n +"$((STARTED_LOG_WORKER + 1))" "$WORKER_LOG" >> "$RUN_LOGS"
LINES=$(wc -l < "$RUN_LOGS")
[[ "$LINES" -gt 20 ]] || fail "only $LINES log lines captured — are API_LOG/WORKER_LOG the live processes' logs?"
LEAKS=0
while IFS= read -r secret; do
  [[ -z "$secret" ]] && continue
  if grep -qF -- "$secret" "$RUN_LOGS"; then echo "  leak: a secret of length ${#secret} is in the logs"; LEAKS=$((LEAKS + 1)); fi
done < "$SECRETS"
grep -qE '(oni|ons|onk)_[A-Za-z0-9_-]{8,}' "$RUN_LOGS" && { echo "  leak: a token-shaped string is in the logs"; LEAKS=$((LEAKS + 1)); }
grep -q "app.access GET /api/v1/public/invites/{token} 200" "$RUN_LOGS" || fail "access log does not use route templates"
echo "→ $LINES log lines checked: $LEAKS leaks; access lines use route templates"
[[ "$LEAKS" == "0" ]] || fail "secrets in the logs"

echo
echo "MEMBERS JOIN CHECK PASSED"
