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
CLINIC_PHONE="+91993$(rnd)$(rnd | cut -c1-3)"
APP_PHONE="+91994$(rnd)$(rnd | cut -c1-3)"
APP2_PHONE="+91996$(rnd)$(rnd | cut -c1-3)"
for p in "$LAB_PHONE" "$ADMIN_PHONE" "$STAFF_PHONE" "$CLINIC_PHONE" "$APP_PHONE" "$APP2_PHONE"; do remember "${p#+91}"; done
version_of() { call GET "/api/v1/admin/members/$1" op >/dev/null; jq -r .profile_version <<<"$BODY"; }
# sign_in PHONE → sets SESSION (the session token) and SIGNED (the verify response); codes read from the inbox
sign_in() {
  call POST /api/v1/auth/otp/request none "{\"phone\":\"$1\"}"; expect 202
  local challenge; challenge=$(field .challenge_id)
  local code; code=$(latest_message_text "$1" OTP | grep -oE '\b[0-9]{6}\b' | head -1); remember "$code"
  call POST /api/v1/auth/otp/verify none "{\"challenge_id\":\"$challenge\",\"code\":\"$code\"}"; expect 200
  SESSION=$(field .session_token); remember "$SESSION"; SIGNED="$BODY"
}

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
    key:*) printf 'X-API-Key: %s\n' "${auth#key:}" >> "$HEADERS" ;;
  esac
  local args=(-s -o "$BODY_FILE" -w '%{http_code}' -X "$method" "$API_BASE$path" -H @"$HEADERS")
  [[ -n "$data" ]] && args+=(-H 'Content-Type: application/json' --data-binary @-)
  STATUS=$(printf '%s' "$data" | curl "${args[@]}")
  BODY=$(cat "$BODY_FILE")
  local who="$auth"; [[ "$auth" == bearer:* ]] && who="session"; [[ "$auth" == key:* ]] && who="member key"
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

step "opening the link twice does not use it up (token in the body; the GET-by-path route is retired, API2-12)"
grep -q "/join#oni_" <<<"$TEXT" || fail "the invite link does not carry its token in the fragment"
call POST "/api/v1/public/invites/peek" none "{\"token\":\"$INVITE_TOKEN\"}"; expect 200
call POST "/api/v1/public/invites/peek" none "{\"token\":\"$INVITE_TOKEN\"}"; expect 200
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
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$INVITE_TOKEN\",\"data\":$JOIN}"; expect 200
[[ "$(field .channel_confirmed)" == "true" ]] || fail "channel not confirmed"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$INVITE_TOKEN\",\"data\":$JOIN}"; expect 404
# Web review round 3 (API3-5, AA-9): the path form is retired — 405 ROUTE_RETIRED, the token never read.
call POST "/api/v1/public/invites/$INVITE_TOKEN" none "$JOIN"; expect 405
[[ "$(field .detail.code)" == "ROUTE_RETIRED" ]] || fail "the path-form invite route still answers"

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
# The join form named a phone the link was NOT sent to: that membership waits for this person's explicit
# acceptance (review round 1, S-C1 and its follow-up). Signing in did not accept it.
[[ "$(field '.memberships|length')|$(field '.pending_memberships[0].role')" == "0|LAB_ADMIN" ]] \
  || fail "the admin membership should be pending acceptance"
PENDING_ID=$(field '.pending_memberships[0].id')
call POST /api/v1/auth/otp/verify none "{\"challenge_id\":\"$CHALLENGE\",\"code\":\"$OTP\"}"; expect 401
call GET /api/v1/members/me "bearer:$ADMIN_TOKEN"; expect 403
call POST "/api/v1/auth/pending-memberships/$PENDING_ID/accept" "bearer:$ADMIN_TOKEN"; expect 200

step "the PENDING lab sees its own complete profile (R-02) and adds its registration evidence"
call GET /api/v1/members/me "bearer:$ADMIN_TOKEN"; expect 200
[[ "$(field .verification_status)|$(field '.missing_fields|length')" == "PENDING|0" ]] || fail "profile not complete"
call POST /api/v1/members/me/evidence "bearer:$ADMIN_TOKEN" '{"kind":"CE_REGISTRATION","document_name":"ce-certificate.pdf","content_type":"application/pdf","size_bytes":182000}'
expect 201; EVIDENCE_ID=$(field .id)
[[ "$(field .source)" == "MEMBER" ]] || fail "evidence source not recorded"

step "the operator approves with that evidence, naming the profile version it saw"
VERSION=$(version_of "$MEMBER_ID")
call POST "/api/v1/admin/members/$MEMBER_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"State clinical establishment register checked\",\"evidence_ids\":[\"$EVIDENCE_ID\"],\"profile_version\":$VERSION}"
expect 200; [[ "$(field .verification_status)" == "APPROVED" ]] || fail "not approved"

step "the admin turns 'accepting orders' on and prices a test; the lab can now receive orders (computed live)"
call GET /api/v1/members/me/eligibility "bearer:$ADMIN_TOKEN"; expect 200
[[ "$(field .reasons[0])" == "NOT_ACCEPTING_ORDERS" ]] || fail "expected NOT_ACCEPTING_ORDERS first"
call PUT /api/v1/members/me/accepting-orders "bearer:$ADMIN_TOKEN" '{"accepting":true}'; expect 200
call GET /api/v1/members/me/eligibility "bearer:$ADMIN_TOKEN"; expect 200
# Plan 03: a lab with no priced test is incomplete and cannot receive.
[[ "$(field '.reasons|join(",")')" == "NO_PRICED_TESTS" ]] || fail "expected NO_PRICED_TESTS only"
cli load-catalogue --actor "$ACTOR"
call PUT /api/v1/members/me/tests/CBC "bearer:$ADMIN_TOKEN" '{"price_paise":30000}'; expect 200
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
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$STAFF_INVITE\",\"data\":{\"accept\":true}}"; expect 200
sign_in "$STAFF_PHONE"; STAFF_TOKEN="$SESSION"
[[ "$(jq -r '.memberships[0].role' <<<"$SIGNED")" == "LAB_STAFF" ]] || fail "staff membership not active (the link proved the phone)"

step "staff can read but cannot change the lab's switch or profile"
call GET /api/v1/members/me "bearer:$STAFF_TOKEN"; expect 200
call PUT /api/v1/members/me/accepting-orders "bearer:$STAFF_TOKEN" '{"accepting":false}'; expect 403
[[ "$(field .detail.code)" == "ROLE_NOT_ALLOWED" ]] || fail "wrong refusal"
call PATCH /api/v1/members/me "bearer:$STAFF_TOKEN" '{"legal_name":"Renamed By Staff"}'; expect 403

step "a number nobody holds gets the same answer and no message"
# A fresh number each run (a fixed one hits the 10-codes-per-number-per-day limit after a few runs: plan 04A).
NOBODY="+91999$(rnd)$(rnd | cut -c1-3)"; remember "${NOBODY#+91}"
call POST /api/v1/auth/otp/request none "{\"phone\":\"$NOBODY\"}"; expect 202
[[ "$(field 'keys|join(",")')" == "challenge_id,expires_in_seconds" ]] || fail "different answer shape"

step "sign-out revokes the session on the very next request"
call POST /api/v1/auth/sign-out "bearer:$STAFF_TOKEN"; expect 200
call GET /api/v1/members/me "bearer:$STAFF_TOKEN"; expect 401
call POST /api/v1/auth/sign-out "bearer:$ADMIN_TOKEN"; expect 200

# --------------------------------------------------------------------------------------------- clinic and app
step "a clinic signs up on the public page and joins; its admin is also its doctor"
call POST /api/v1/public/sign-up none "{\"kind\":\"CLINIC\",\"legal_name\":\"Rao Live Check Clinic – TEST ONLY\",\"channel\":\"SMS\",\"destination\":\"$CLINIC_PHONE\"}"
expect 202
CLINIC_TOKEN_LINK=$(latest_message_text "$CLINIC_PHONE" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1)
remember "$CLINIC_TOKEN_LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$CLINIC_TOKEN_LINK\",\"data\":{\"kind\":\"CLINIC\",\"legal_name\":\"Rao Live Check Clinic – TEST ONLY\",\"address\":{\"line1\":\"4 Test Lane\",\"city\":\"Nashik\",\"state\":\"MH\",\"pincode\":\"422001\"},\"doctors\":[{\"full_name\":\"Dr. Live Rao\",\"council\":\"SMC-MH\",\"registration_number\":\"LIVE/2004/1\"}],\"admin\":{\"full_name\":\"Dr. Live Rao\",\"phone\":\"$CLINIC_PHONE\",\"doctor_index\":0}}}"
expect 200; CLINIC_ID=$(field .member_id)
sign_in "$CLINIC_PHONE"; CLINIC_ADMIN_TOKEN="$SESSION"
[[ "$(jq -r '.memberships[0].role' <<<"$SIGNED")" == "CLINIC_ADMIN" ]] || fail "clinic admin not active (the link proved the phone)"
call GET /api/v1/members/me/doctors "bearer:$CLINIC_ADMIN_TOKEN"; expect 200
DOCTOR_ID=$(field '.items[0].id'); [[ "$(field '.items[0].has_login')" == "true" ]] || fail "admin not linked to the doctor"
call POST /api/v1/members/me/evidence "bearer:$CLINIC_ADMIN_TOKEN" '{"kind":"OTHER","document_name":"clinic-registration.pdf","content_type":"application/pdf","size_bytes":5000}'
expect 201; CLINIC_EVIDENCE=$(field .id)

step "the operator verifies the doctor (its own registry lookup) and approves the clinic"
call POST "/api/v1/admin/members/$CLINIC_ID/evidence" op "{\"kind\":\"HPR_LOOKUP\",\"doctor_id\":\"$DOCTOR_ID\",\"document_name\":\"state-council-lookup.pdf\",\"content_type\":\"application/pdf\",\"size_bytes\":100}"
expect 201; LOOKUP=$(field .id)
call POST "/api/v1/admin/members/$CLINIC_ID/doctors/$DOCTOR_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"State council register checked\",\"evidence_ids\":[\"$LOOKUP\"],\"profile_version\":$(version_of "$CLINIC_ID")}"
expect 200
call POST "/api/v1/admin/members/$CLINIC_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Clinic registration checked\",\"evidence_ids\":[\"$CLINIC_EVIDENCE\"],\"profile_version\":$(version_of "$CLINIC_ID")}"
expect 200
call GET "/api/v1/members/me/sendability?doctor_id=$DOCTOR_ID" "bearer:$CLINIC_ADMIN_TOKEN"; expect 200
[[ "$(field .ok)" == "true" ]] || fail "the approved clinic cannot send for its approved doctor"

step "an EHR app is invited (retried with the same Idempotency-Key: one member) and joins"
IDEM="live-check-$(rnd)$(rnd)"
APP_INVITE="{\"kind\":\"APP\",\"legal_name\":\"Live Check EHR – TEST ONLY\",\"channel\":\"SMS\",\"destination\":\"$APP_PHONE\"}"
idem_call() {
  printf 'X-API-Key: %s\nX-Actor-Id: %s\nIdempotency-Key: %s\nContent-Type: application/json\n' "$OPERATOR_KEY" "$ACTOR" "$IDEM" > "$HEADERS"
  STATUS=$(printf '%s' "$APP_INVITE" | curl -s -o "$BODY_FILE" -w '%{http_code}' -X POST "$API_BASE/api/v1/admin/invites" -H @"$HEADERS" --data-binary @-)
  BODY=$(cat "$BODY_FILE"); echo "\$ curl -X POST /api/v1/admin/invites [op, Idempotency-Key] → $STATUS $(mask <<<"$BODY")"
}
idem_call; expect 201; APP_ID=$(field .member_id)
idem_call; expect 201; [[ "$(field .member_id)" == "$APP_ID" ]] || fail "the retry created a second member"
APP_LINK=$(latest_message_text "$APP_PHONE" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$APP_LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$APP_LINK\",\"data\":{\"kind\":\"APP\",\"legal_name\":\"Live Check EHR – TEST ONLY\",\"app_kind\":\"EHR\",\"webhook_url\":\"https://ehr.example/hooks\"}}"
expect 200
call POST "/api/v1/admin/members/$APP_ID/evidence" op '{"kind":"COMPANY_REGISTRATION","document_name":"mca-record.pdf","content_type":"application/pdf","size_bytes":100}'
expect 201; APP_EVIDENCE=$(field .id)
call POST "/api/v1/admin/members/$APP_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Company register checked\",\"evidence_ids\":[\"$APP_EVIDENCE\"],\"profile_version\":$(version_of "$APP_ID")}"
expect 200

step "the app collects its API key through a one-time link the operator never sees"
call POST "/api/v1/admin/members/$APP_ID/api-keys" op '{"name":"ehr production"}'; expect 201  # round 2: a claim link
grep -qE '(oni|onk)_' <<<"$BODY" && fail "the operator's response contains a token or key"
CLAIM=$(latest_message_text "$APP_PHONE" KEY_CLAIM | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$CLAIM"
call POST "/api/v1/public/api-key-claims/collect" none "{\"token\":\"$CLAIM\",\"claim\":true}"; expect 201
APP_KEY=$(field .key); APP_KEY_ID=$(field .id); remember "$APP_KEY"
call POST "/api/v1/public/api-key-claims/collect" none "{\"token\":\"$CLAIM\",\"claim\":true}"; expect 404

step "the clinic authorises the app: sendable for that clinic and doctor, not for another"
call GET "/api/v1/members/me/sendability?clinic_id=$CLINIC_ID&doctor_id=$DOCTOR_ID" "key:$APP_KEY"; expect 200
[[ "$(field '.reasons|join(",")')" == "APP_NOT_AUTHORISED" ]] || fail "app sendable before authorisation"
call POST /api/v1/members/me/app-authorisations "bearer:$CLINIC_ADMIN_TOKEN" "{\"app_member_id\":\"$APP_ID\"}"; expect 201
call GET "/api/v1/members/me/sendability?clinic_id=$CLINIC_ID&doctor_id=$DOCTOR_ID" "key:$APP_KEY"; expect 200
[[ "$(field .ok)" == "true" ]] || fail "authorised app not sendable"
call GET "/api/v1/members/me/sendability?clinic_id=$MEMBER_ID&doctor_id=$DOCTOR_ID" "key:$APP_KEY"; expect 200
[[ "$(field '.reasons|join(",")')" == "APP_NOT_AUTHORISED" ]] || fail "app sendable for a clinic that never authorised it"
call GET "/api/v1/members/me/authorised-clinics/$CLINIC_ID/doctors" "key:$APP_KEY"; expect 200
[[ "$(field '.items|map(.id)|join(",")')" == "$DOCTOR_ID" ]] || fail "the app does not see exactly the clinic's approved doctor"
grep -qE 'phone|9[0-9]{9}' <<<"$BODY" && fail "the doctor list carries a phone"
call GET "/api/v1/members/me/authorised-clinics/$MEMBER_ID/doctors" "key:$APP_KEY"; expect 404

step "a key-claim link dies when the member's channel is revoked (round 2, R2-C1)"
call POST "/api/v1/admin/members/$APP_ID/api-keys" op '{"name":"spare"}'; expect 201
for _ in $(seq 1 20); do  # the newest DELIVERED one is the old link until the worker delivers the new one
  SPARE=$(latest_message_text "$APP_PHONE" KEY_CLAIM | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1)
  [[ "$SPARE" != "$CLAIM" ]] && break; sleep 0.5
done
remember "$SPARE"; [[ "$SPARE" != "$CLAIM" ]] || fail "no new claim link was sent"
call POST "/api/v1/admin/members/$APP_ID/channel/revoke" op; expect 200
call POST "/api/v1/public/api-key-claims/collect" none "{\"token\":\"$SPARE\",\"claim\":true}"; expect 404

step "a contact change warns the old contact and holds new keys for the cooling-off (round 3, R3-2)"
call POST "/api/v1/admin/members/$APP_ID/contact-change" op "{\"channel\":\"SMS\",\"destination\":\"$APP2_PHONE\"}"; expect 201
MOVE=$(latest_message_text "$APP2_PHONE" CONTACT_CHANGE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$MOVE"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$MOVE\",\"data\":{\"confirm\":true}}"; expect 200
call POST "/api/v1/admin/members/$APP_ID/api-keys" op '{"name":"after move"}'; expect 409
[[ "$(field .detail.code)" == "CONTACT_RECENTLY_CHANGED" ]] || fail "a key was possible right after a contact change"
NOTICE=""
for _ in $(seq 1 20); do
  NOTICE=$(latest_message_text "$APP_PHONE" CONTACT_CHANGE); grep -q "was changed" <<<"$NOTICE" && break; sleep 0.5
done
grep -q "was changed" <<<"$NOTICE" || fail "the old contact was not told the change happened"
grep -qE 'oni_' <<<"$NOTICE" && fail "the old-contact notice carries a link"
echo "→ old contact notified (fixed text, no link)"
call POST /api/v1/auth/sign-out "bearer:$CLINIC_ADMIN_TOKEN"; expect 200

# --------------------------------------------------------------------------------------------- stored values
step "stored people: phone numbers protected (digest + ciphertext + mask), never plain"
USERS=$(owner_sql "SELECT phone_mask || '|' || length(phone_digest) || '|' || (phone_encrypted LIKE 'gAAAA%') FROM users WHERE id = '$ADMIN_USER'")
echo "→ admin user: $USERS"
[[ "$USERS" == "******${ADMIN_PHONE: -4}|64|true" ]] || fail "admin phone not stored protected: $USERS"
CODES=$(owner_sql "SELECT count(*) FILTER (WHERE length(code_hash) = 64) || '|' || count(*) FROM otp_challenges WHERE user_id = '$ADMIN_USER'")
echo "→ admin OTP challenges with a 64-hex code hash | total: $CODES"
[[ "$CODES" == "1|1" ]] || fail "expected exactly one issued, hashed sign-in code for the admin, got $CODES"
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
# The body route, and the retired path route logged by its TEMPLATE (never the token in the request line).
grep -q "app.access POST /api/v1/public/invites/complete 200" "$RUN_LOGS" || fail "access log lacks the body route"
grep -q "app.access POST /api/v1/public/invites/{token} 405" "$RUN_LOGS" || fail "access log does not use route templates"
echo "→ $LINES log lines checked: $LEAKS leaks; access lines use route templates"
[[ "$LEAKS" == "0" ]] || fail "secrets in the logs"

# --------------------------------------------------------------------------------------------- clean up (plan 06 r3)
step "the EHR key is revoked (200, then 401) — no live-check key is left active (DONT-DO #58, NB-032)"
call POST "/api/v1/admin/api-keys/$APP_KEY_ID/revoke" op; expect 200
call GET "/api/v1/members/me/sendability?clinic_id=$CLINIC_ID&doctor_id=$DOCTOR_ID" "key:$APP_KEY"; expect 401

echo
echo "MEMBERS JOIN CHECK PASSED"
