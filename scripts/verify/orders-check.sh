#!/usr/bin/env bash
# Live check of plan 04A (orders and lab choice) against the RUNNING API, worker and database.
#
# Through the public API, as members and patients would use it: two labs join (lab B with its own software: an API key,
# a webhook and a signing secret), an approved clinic (its admin is its doctor) and its staff member, an EHR app that
# the clinic authorises (webhook + secret). Then every lab-choice mode end to end:
#   ①  staff record the lab the patient named → SENT at once (patient told where);
#   ②a staff tick "patient agreed" to the doctor's suggestion → SENT, the staff user recorded as evidence;
#   ②b the patient gets "Dr X suggests <lab>" by link → OTP read from the local capture → confirms → SENT;
#   ③  the EHR app orders (Idempotency-Key, replayed: one order) → the patient picks from the list (no doctor marks);
#   ③  "decide later" → a code → lab A types it → OTP to the patient → redeemed → SENT (PATIENT_CODE_AT_LAB).
# Lab A accepts, collects the sample, starts testing; lab B declines one (back to the patient, told to choose again);
# the EHR cancels its order before collection; a local receiver gets signed webhooks and this script verifies the HMAC;
# stored rows are read back (choice, evidence, price snapshot, event sequence, deliveries); no phone, name, OTP or
# token appears in the logs, audit details, outbox payloads, order events or webhook payloads. Keys revoked at the end.
#
# Needs: OPERATOR_KEY, API_LOG, WORKER_LOG; API_BASE default http://127.0.0.1:8300. Secrets never printed.
set -euo pipefail
umask 077

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BACKEND="$ROOT/backend"
API_BASE="${API_BASE:-http://127.0.0.1:8300}"
ACTOR="${ACTOR:-ops:orders-check}"
: "${OPERATOR_KEY:?OPERATOR_KEY must be set}"
: "${API_LOG:?API_LOG must point at the API log file}"
: "${WORKER_LOG:?WORKER_LOG must point at the worker log file}"
from_file() { grep -E "^$1=" "$2" | head -1 | cut -d= -f2-; }
OWNER_URL="$(from_file MIGRATION_DATABASE_URL "$BACKEND/alembic/.env")"; OWNER_URL="${OWNER_URL/+asyncpg/}"

pg() {  # credentials via PG* variables of psql's own process, never argv
  local url="${1#postgresql://}"; shift
  local creds="${url%%@*}" rest="${url#*@}"; local hostport="${rest%%/*}"
  PGUSER="${creds%%:*}" PGPASSWORD="${creds#*:}" PGHOST="${hostport%%:*}" PGPORT="${hostport##*:}" \
    PGDATABASE="${rest#*/}" psql "$@"
}
owner_sql() { echo "\$ psql (network_owner) -c \"$1\"" >&2; pg "$OWNER_URL" -tA -v ON_ERROR_STOP=1 -c "$1"; }
cli() { (cd "$BACKEND" && .venv/bin/python -m app.cli "$@"); }

WORK="$(mktemp -d)"; BODY_FILE="$WORK/body"; HEADERS="$WORK/headers"; SECRETS="$WORK/secrets"; HOOKS="$WORK/hooks.jsonl"
touch "$SECRETS" "$HOOKS"
RECEIVER_PID=""
cleanup() { [[ -n "$RECEIVER_PID" ]] && kill "$RECEIVER_PID" 2>/dev/null; rm -rf "$WORK"; }
trap cleanup EXIT
remember() { printf '%s\n' "$1" >> "$SECRETS"; }

rnd() { printf '%04d' $(( (RANDOM * 32768 + RANDOM) % 10000 )); }
phone() { printf '+91%s%s%s' "$1" "$(rnd)" "$(rnd | cut -c1-3)"; }
LAB_A_PHONE=$(phone 971); LAB_B_PHONE=$(phone 972); CLINIC_PHONE=$(phone 973); STAFF_PHONE=$(phone 974)
APP_PHONE=$(phone 975); DOCTOR2_PHONE=$(phone 976)
P1=$(phone 961); P2=$(phone 962); P3=$(phone 963); P4=$(phone 964); P5=$(phone 965)
for p in "$LAB_A_PHONE" "$LAB_B_PHONE" "$CLINIC_PHONE" "$STAFF_PHONE" "$APP_PHONE" "$DOCTOR2_PHONE" "$P1" "$P2" "$P3" "$P4" "$P5"; do
  remember "${p#+91}"
done
PATIENT_NAMES=("Kavya Livecheck" "Arjun Livecheck" "Meera Livecheck" "Rohan Livecheck" "Isha Livecheck")
for n in "${PATIENT_NAMES[@]}"; do remember "$n"; done
RUN_ID="$(rnd)$(rnd)"

STEP=0
fail() { echo "FAILED at step $STEP: $*" >&2; exit 1; }
step() { STEP=$((STEP + 1)); echo; echo "== $STEP. $*"; }
mask() { sed -E 's/(onk|ons|oni|onp|onps|whsec)_[A-Za-z0-9_-]+/\1_…(hidden)/g; s/\+?9?1?9[0-9]{9}/…(phone)/g; s/[A-Z][a-z]+ Livecheck/…(patient)/g'; }

# call METHOD PATH AUTH [JSON] [EXTRA_HEADER] — AUTH: op | none | bearer:<t> | key:<k> | keyactor:<k> | patient:<t>
call() {
  local method="$1" path="$2" auth="$3" data="${4:-}" extra="${5:-}"
  : > "$HEADERS"
  case "$auth" in
    op) printf 'X-API-Key: %s\nX-Actor-Id: %s\n' "$OPERATOR_KEY" "$ACTOR" >> "$HEADERS" ;;
    bearer:*) printf 'Authorization: Bearer %s\n' "${auth#bearer:}" >> "$HEADERS" ;;
    key:*) printf 'X-API-Key: %s\n' "${auth#key:}" >> "$HEADERS" ;;
    keyactor:*) printf 'X-API-Key: %s\nX-Actor-Id: ehr:desk-7\n' "${auth#keyactor:}" >> "$HEADERS" ;;
    patient:*) printf 'X-Patient-Token: %s\n' "${auth#patient:}" >> "$HEADERS" ;;
  esac
  [[ -n "$extra" ]] && printf '%s\n' "$extra" >> "$HEADERS"
  local args=(-s -o "$BODY_FILE" -w '%{http_code}' -X "$method" "$API_BASE$path" -H @"$HEADERS")
  [[ -n "$data" ]] && args+=(-H 'Content-Type: application/json' --data-binary @-)
  STATUS=$(printf '%s' "$data" | curl "${args[@]}")
  BODY=$(cat "$BODY_FILE")
  local who="${auth%%:*}"; [[ "$who" == "bearer" ]] && who="session"
  echo "\$ curl -X $method $(mask <<<"$path") [$who${extra:+, $(cut -d: -f1 <<<"$extra")}]${data:+ -d '$(mask <<<"$data")'}"
  echo "→ $STATUS $(mask <<<"$BODY" | cut -c1-600)"
}
expect() { [[ "$STATUS" == "$1" ]] || fail "expected HTTP $1, got $STATUS"; }
field() { jq -r "$1" <<<"$BODY"; }

latest_message_text() {  # latest_message_text PHONE TEMPLATE [NOT_ID] — the newest DELIVERED one (not NOT_ID)
  local id=""
  for _ in $(seq 1 40); do
    id=$(cli messages-list --to "$1" --limit 10 | awk -F'\t' -v t="$2" -v n="${3:-}" '$3 == t && $6 == "DELIVERED" && $1 != n {print $1; exit}')
    [[ -n "$id" ]] && break; sleep 0.5
  done
  [[ -n "$id" ]] || fail "no DELIVERED $2 message to …${1: -4} (is the worker running?)"
  LAST_MESSAGE_ID="$id"
  cli messages-show "$id"
}
sign_in() {
  call POST /api/v1/auth/otp/request none "{\"phone\":\"$1\"}"; expect 202
  local challenge; challenge=$(field .challenge_id)
  local code; code=$(latest_message_text "$1" OTP | grep -oE '\b[0-9]{6}\b' | head -1); remember "$code"
  call POST /api/v1/auth/otp/verify none "{\"challenge_id\":\"$challenge\",\"code\":\"$code\"}"; expect 200
  SESSION=$(field .session_token); remember "$SESSION"; SIGNED="$BODY"
}
version_of() { call GET "/api/v1/admin/members/$1" op >/dev/null; jq -r .profile_version <<<"$BODY"; }
approve() {  # approve MEMBER_ID AUTH_FOR_EVIDENCE KIND
  call POST /api/v1/members/me/evidence "$2" "{\"kind\":\"$3\",\"document_name\":\"doc.pdf\",\"content_type\":\"application/pdf\",\"size_bytes\":1000}"
  expect 201; local evidence; evidence=$(field .id)
  call POST "/api/v1/admin/members/$1/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Checked\",\"evidence_ids\":[\"$evidence\"],\"profile_version\":$(version_of "$1")}"
  expect 200
}
# open_order PHONE → PATIENT (a patient session token for the order the newest link to PHONE belongs to)
open_order() {
  local text link; text=$(latest_message_text "$1" "$2"); link=$(grep -oE 'onp_[A-Za-z0-9_-]+' <<<"$text" | head -1)
  [[ -n "$link" ]] || fail "no link in the $2 message"; remember "$link"
  grep -qE "/o#$link" <<<"$text" || fail "the link token is not in the URL fragment"
  call POST /api/v1/patient-links/peek none "{\"token\":\"$link\"}"; expect 200
  local before=""; before=$(cli messages-list --to "$1" --limit 10 | awk -F'\t' '$3 == "OTP" {print $1; exit}')
  call POST /api/v1/patient-links/otp none "{\"token\":\"$link\"}"; expect 202; local challenge; challenge=$(field .challenge_id)
  local code; code=$(latest_message_text "$1" OTP "$before" | grep -oE '\b[0-9]{6}\b' | head -1); remember "$code"
  call POST /api/v1/patient-links/verify none "{\"token\":\"$link\",\"challenge_id\":\"$challenge\",\"code\":\"$code\"}"; expect 200
  PATIENT=$(field .access_token); remember "$PATIENT"
}
order_body() {  # order_body PHONE NAME MODE [LAB] [AGREED] [EXTRA_JSON_FIELDS]
  local choice="{\"mode\":\"$3\"${4:+,\"lab_id\":\"$4\"}${5:+,\"patient_agreed\":$5}}"
  printf '{"patient":{"full_name":"%s","phone":"%s","age_years":38,"sex":"FEMALE"},"tests":["CBC","HBA1C","LIPID"],"urgency":"ROUTINE","lab_choice":%s%s}' \
    "$2" "$1" "$choice" "${6:+,$6}"
}

STARTED_LOG_API=$(wc -l < "$API_LOG"); STARTED_LOG_WORKER=$(wc -l < "$WORKER_LOG")
PIN=560034

# --------------------------------------------------------------------------------------------- the network
step "health; the catalogue and pincodes are loaded; a local webhook receiver starts on 127.0.0.1"
call GET /health none; expect 200
cli load-catalogue --actor "$ACTOR" >/dev/null; cli load-pincodes --actor "$ACTOR" >/dev/null
HOOK_PORT=$(( 18000 + RANDOM % 1000 ))
python3 "$ROOT/scripts/verify/webhook_receiver.py" "$HOOK_PORT" "$HOOKS" & RECEIVER_PID=$!
sleep 0.5; kill -0 "$RECEIVER_PID" || fail "the receiver did not start"
echo "→ receiver on 127.0.0.1:$HOOK_PORT"

join_lab() {  # join_lab NAME PHONE LAT LON [WEBHOOK_PATH] → LAB_ID LAB_TOKEN
  call POST /api/v1/admin/invites op "{\"kind\":\"LAB\",\"legal_name\":\"$1\",\"channel\":\"SMS\",\"destination\":\"$2\"}"
  expect 201; LAB_ID=$(field .member_id)
  local link; link=$(latest_message_text "$2" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$link"
  call POST "/api/v1/public/invites/complete" none "{\"token\":\"$link\",\"data\":{\"kind\":\"LAB\",\"legal_name\":\"$1\",
    \"address\":{\"line1\":\"7 Orders Check Road\",\"city\":\"Bengaluru\",\"district\":\"Bengaluru Urban\",\"state\":\"KA\",\"pincode\":\"560034\"},
    \"ce_registration\":{\"number\":\"KA/CE/ORD/$(rnd)\",\"state\":\"KA\"},\"location\":{\"latitude\":$3,\"longitude\":$4},
    \"opening_hours\":[{\"day\":\"MON\",\"opens\":\"07:00\",\"closes\":\"20:00\"}],
    \"admin\":{\"full_name\":\"Lab Admin Orders Check\",\"phone\":\"$2\"}}}"
  expect 200
  sign_in "$2"; LAB_TOKEN="$SESSION"
  if [[ -n "${5:-}" ]]; then  # its own software: set while PENDING, so it applies at once (plan 02 rule)
    call PATCH /api/v1/members/me "bearer:$LAB_TOKEN" "{\"webhook_url\":\"http://127.0.0.1:$HOOK_PORT$5\"}"; expect 200
  fi
  approve "$LAB_ID" "bearer:$LAB_TOKEN" CE_REGISTRATION
  call PUT /api/v1/members/me/accepting-orders "bearer:$LAB_TOKEN" '{"accepting":true}'; expect 200
}

step "lab A (dashboard) and lab B (own software: webhook) join, are approved and price the three tests"
join_lab "Orders Check Lab A – TEST ONLY" "$LAB_A_PHONE" 12.9352 77.6245
LAB_A="$LAB_ID"; LAB_A_TOKEN="$LAB_TOKEN"
for t in CBC:30000 HBA1C:50000 LIPID:60000; do
  call PUT "/api/v1/members/me/tests/${t%%:*}" "bearer:$LAB_A_TOKEN" "{\"price_paise\":${t#*:}}"; expect 200 >/dev/null
done
join_lab "Orders Check Lab B – TEST ONLY" "$LAB_B_PHONE" 12.9121 77.6446 /lab-b
LAB_B="$LAB_ID"; LAB_B_TOKEN="$LAB_TOKEN"
for t in CBC:25000 HBA1C:40000 LIPID:55000; do
  call PUT "/api/v1/members/me/tests/${t%%:*}" "bearer:$LAB_B_TOKEN" "{\"price_paise\":${t#*:}}"; expect 200 >/dev/null
done

step "lab B collects an API key (one-time link) and creates its webhook signing secret (shown once)"
call POST "/api/v1/admin/members/$LAB_B/api-keys" op '{"name":"lis"}'; expect 201
CLAIM=$(latest_message_text "$LAB_B_PHONE" KEY_CLAIM | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$CLAIM"
call POST "/api/v1/public/api-key-claims/collect" none "{\"token\":\"$CLAIM\",\"claim\":true}"; expect 201
LAB_B_KEY=$(field .key); LAB_B_KEY_ID=$(field .id); remember "$LAB_B_KEY"
call POST /api/v1/members/me/webhook-secret "key:$LAB_B_KEY"; expect 201
LAB_B_SECRET=$(field .secret); remember "$LAB_B_SECRET"

step "an approved clinic joins (its admin is its doctor) and invites a staff member"
call POST /api/v1/public/sign-up none "{\"kind\":\"CLINIC\",\"legal_name\":\"Orders Check Clinic – TEST ONLY\",\"channel\":\"SMS\",\"destination\":\"$CLINIC_PHONE\"}"
expect 202
LINK=$(latest_message_text "$CLINIC_PHONE" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$LINK\",\"data\":{\"kind\":\"CLINIC\",\"legal_name\":\"Orders Check Clinic – TEST ONLY\",\"address\":{\"line1\":\"9 Test Lane\",\"city\":\"Bengaluru\",\"state\":\"KA\",\"pincode\":\"560034\"},\"doctors\":[{\"full_name\":\"Dr. Orders Check\",\"council\":\"SMC-KA\",\"registration_number\":\"KA/ORD/$(rnd)\"}],\"admin\":{\"full_name\":\"Dr. Orders Check\",\"phone\":\"$CLINIC_PHONE\",\"doctor_index\":0}}}"
expect 200; CLINIC_ID=$(field .member_id)
sign_in "$CLINIC_PHONE"; CLINIC_TOKEN="$SESSION"
approve "$CLINIC_ID" "bearer:$CLINIC_TOKEN" OTHER
call GET /api/v1/members/me/doctors "bearer:$CLINIC_TOKEN"; expect 200; DOCTOR_ID=$(field '.items[0].id')
call POST "/api/v1/admin/members/$CLINIC_ID/evidence" op "{\"kind\":\"HPR_LOOKUP\",\"doctor_id\":\"$DOCTOR_ID\",\"document_name\":\"council-lookup.pdf\",\"content_type\":\"application/pdf\",\"size_bytes\":100}"
expect 201; LOOKUP=$(field .id)
call POST "/api/v1/admin/members/$CLINIC_ID/doctors/$DOCTOR_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Council register checked\",\"evidence_ids\":[\"$LOOKUP\"],\"profile_version\":$(version_of "$CLINIC_ID")}"
expect 200
call POST /api/v1/members/me/staff-invites "bearer:$CLINIC_TOKEN" "{\"role\":\"CLINIC_STAFF\",\"full_name\":\"Desk Orders Check\",\"phone\":\"$STAFF_PHONE\"}"
expect 201
STAFF_LINK=$(latest_message_text "$STAFF_PHONE" STAFF_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$STAFF_LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$STAFF_LINK\",\"data\":{\"accept\":true}}"; expect 200
sign_in "$STAFF_PHONE"; STAFF_TOKEN="$SESSION"; STAFF_USER=$(jq -r .user.id <<<"$SIGNED")

step "a second doctor of the clinic is verified by the operator and gets a DOCTOR login (orders in their name)"
call POST /api/v1/members/me/doctors "bearer:$CLINIC_TOKEN" "{\"full_name\":\"Dr. Second Check\",\"council\":\"SMC-KA\",\"registration_number\":\"KA/ORD2/$(rnd)\"}"
expect 201; DOCTOR2_ID=$(field .id)
call POST "/api/v1/admin/members/$CLINIC_ID/evidence" op "{\"kind\":\"HPR_LOOKUP\",\"doctor_id\":\"$DOCTOR2_ID\",\"document_name\":\"council-lookup-2.pdf\",\"content_type\":\"application/pdf\",\"size_bytes\":100}"
expect 201; LOOKUP2=$(field .id)
call POST "/api/v1/admin/members/$CLINIC_ID/doctors/$DOCTOR2_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Council register checked\",\"evidence_ids\":[\"$LOOKUP2\"],\"profile_version\":$(version_of "$CLINIC_ID")}"
expect 200
call POST /api/v1/members/me/staff-invites "bearer:$CLINIC_TOKEN" "{\"role\":\"DOCTOR\",\"full_name\":\"Dr. Second Check\",\"phone\":\"$DOCTOR2_PHONE\",\"doctor_id\":\"$DOCTOR2_ID\"}"
expect 201
DOC_LINK=$(latest_message_text "$DOCTOR2_PHONE" STAFF_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$DOC_LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$DOC_LINK\",\"data\":{\"accept\":true}}"; expect 200
sign_in "$DOCTOR2_PHONE"; DOCTOR2_TOKEN="$SESSION"
[[ "$(jq -r '.memberships[0].role' <<<"$SIGNED")" == "DOCTOR" ]] || fail "not a DOCTOR session"

step "an EHR app joins with a webhook to the receiver, collects its key and secret; the clinic authorises it"
call POST /api/v1/admin/invites op "{\"kind\":\"APP\",\"legal_name\":\"Orders Check EHR – TEST ONLY\",\"channel\":\"SMS\",\"destination\":\"$APP_PHONE\"}"
expect 201; APP_ID=$(field .member_id)
APP_LINK=$(latest_message_text "$APP_PHONE" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$APP_LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$APP_LINK\",\"data\":{\"kind\":\"APP\",\"legal_name\":\"Orders Check EHR – TEST ONLY\",\"app_kind\":\"EHR\",\"webhook_url\":\"http://127.0.0.1:$HOOK_PORT/ehr\"}}"
expect 200
call POST "/api/v1/admin/members/$APP_ID/evidence" op '{"kind":"COMPANY_REGISTRATION","document_name":"mca.pdf","content_type":"application/pdf","size_bytes":100}'
expect 201; APP_EVIDENCE=$(field .id)
call POST "/api/v1/admin/members/$APP_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Checked\",\"evidence_ids\":[\"$APP_EVIDENCE\"],\"profile_version\":$(version_of "$APP_ID")}"
expect 200
call POST "/api/v1/admin/members/$APP_ID/api-keys" op '{"name":"ehr"}'; expect 201
CLAIM=$(latest_message_text "$APP_PHONE" KEY_CLAIM | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$CLAIM"
call POST "/api/v1/public/api-key-claims/collect" none "{\"token\":\"$CLAIM\",\"claim\":true}"; expect 201
APP_KEY=$(field .key); APP_KEY_ID=$(field .id); remember "$APP_KEY"
call POST /api/v1/members/me/webhook-secret "key:$APP_KEY"; expect 201
APP_SECRET=$(field .secret); remember "$APP_SECRET"
call POST /api/v1/members/me/app-authorisations "bearer:$CLINIC_TOKEN" "{\"app_member_id\":\"$APP_ID\"}"; expect 201

# --------------------------------------------------------------------------------------------- the three modes
step "① the doctor (clinic admin) records the lab the patient named: SENT at once; the patient is told where"
call POST /api/v1/orders "bearer:$CLINIC_TOKEN" "$(order_body "$P1" "${PATIENT_NAMES[0]}" PATIENT_CHOSE_IN_CLINIC "$LAB_A")" "Idempotency-Key: oc-$RUN_ID-1"
expect 201; O1=$(field .id)
[[ "$(field .status)|$(field .chosen_by)|$(field .lab_id)" == "SENT|PATIENT|$LAB_A" ]] || fail "mode ① not sent to lab A"
latest_message_text "$P1" ORDER_SENT | grep -q "were sent to Orders Check Lab A - TEST ONLY" || fail "patient not told where"

step "②a staff tick 'patient agreed' to the doctor's suggestion (lab B): SENT, staff user recorded"
call POST /api/v1/orders "bearer:$STAFF_TOKEN" "$(order_body "$P2" "${PATIENT_NAMES[1]}" DOCTOR_PRESELECTED "$LAB_B" true "\"doctor_id\":\"$DOCTOR2_ID\"")" "Idempotency-Key: oc-$RUN_ID-2"
expect 201; O2=$(field .id)
[[ "$(field .status)|$(field .chosen_by)" == "SENT|DOCTOR_WITH_PATIENT_AGREEMENT" ]] || fail "mode ②a"

step "②b the suggestion without a tick waits for the patient; the link says 'Dr X suggests <lab>'; OTP; confirm"
call POST /api/v1/orders "bearer:$STAFF_TOKEN" "$(order_body "$P3" "${PATIENT_NAMES[2]}" DOCTOR_PRESELECTED "$LAB_A" "" "\"doctor_id\":\"$DOCTOR2_ID\"")" "Idempotency-Key: oc-$RUN_ID-3"
expect 201; O3=$(field .id); [[ "$(field .status)" == "AWAITING_PATIENT_CONFIRMATION" ]] || fail "②b sent without the patient"
latest_message_text "$P3" ORDER_LINK | grep -q "Dr. Second Check suggests Orders Check Lab A - TEST ONLY" || fail "suggestion not said plainly"
open_order "$P3" ORDER_LINK
call GET /api/v1/patient/order "patient:$PATIENT"; expect 200
[[ "$(field .id)|$(field .suggestion.text)" == "$O3|Dr. Second Check suggests Orders Check Lab A - TEST ONLY" ]] || fail "patient view"
call POST /api/v1/patient/order/confirm "patient:$PATIENT"; expect 200
[[ "$(field .status)|$(field .chosen_by)|$(field .lab.id)" == "SENT|DOCTOR_WITH_PATIENT_AGREEMENT|$LAB_A" ]] || fail "②b confirm"

step "③ the EHR app orders for its clinic (Idempotency-Key retried: ONE order); the patient picks from the list"
EHR_BODY=$(order_body "$P4" "${PATIENT_NAMES[3]}" ASK_PATIENT "" "" "\"clinic_id\":\"$CLINIC_ID\",\"doctor_id\":\"$DOCTOR_ID\"")
call POST /api/v1/orders "key:$APP_KEY" "$EHR_BODY" "Idempotency-Key: ehr-$RUN_ID-4"; expect 201; O4=$(field .id); FIRST="$BODY"
call POST /api/v1/orders "key:$APP_KEY" "$EHR_BODY" "Idempotency-Key: ehr-$RUN_ID-4"; expect 201
[[ "$(jq -S . <<<"$BODY")" == "$(jq -S . <<<"$FIRST")" ]] || fail "the replay gave a different answer"
[[ "$(owner_sql "SELECT count(*) FROM orders WHERE sender_member_id = '$APP_ID'")" == "1" ]] || fail "the retry made a second order"
call POST /api/v1/orders "key:$APP_KEY" "$EHR_BODY"; expect 422
[[ "$(field .detail.code)" == "IDEMPOTENCY_KEY_REQUIRED" ]] || fail "an order without Idempotency-Key"
open_order "$P4" ORDER_LINK
# Leftover test labs share the pincode (NB-011/012/014): more than one page by now — read every page the list
# serves (plan 04A: at most the first 200 labs; since plan 06 the dev database holds more than 200 test labs there).
ALL='[]'; OFF=0; TOTAL=1
while (( OFF < TOTAL && OFF < 200 )); do
  call GET "/api/v1/patient/order/labs?pincode=$PIN&limit=50&offset=$OFF" "patient:$PATIENT"; expect 200
  ALL=$(jq -c --argjson a "$ALL" '$a + .items' <<<"$BODY"); TOTAL=$(field .total); OFF=$((OFF + 50))
done
BODY=$(jq -c --argjson a "$ALL" '.items = $a' <<<"$BODY")
jq -e '[.items[] | has("doctor_shortlisted")] | any | not' <<<"$BODY" >/dev/null || fail "the patient's list carries doctor marks"
jq -e --arg b "$LAB_B" '[.items[].lab_id] | index($b) != null' <<<"$BODY" >/dev/null || fail "lab B not listed"
call POST /api/v1/patient/order/choose "patient:$PATIENT" "{\"lab_id\":\"$LAB_B\"}"; expect 200
[[ "$(field .status)|$(field .chosen_by)|$(field .total_price_rupees)" == "SENT|PATIENT|1200.00" ]] || fail "③ choose"

step "③ decide later: the patient gets a code; lab A types it; the patient's OTP (naming lab A) confirms it"
call POST /api/v1/orders "bearer:$CLINIC_TOKEN" "$(order_body "$P5" "${PATIENT_NAMES[4]}" ASK_PATIENT)" "Idempotency-Key: oc-$RUN_ID-5"
expect 201; O5=$(field .id)
open_order "$P5" ORDER_LINK
call POST /api/v1/patient/order/decide-later "patient:$PATIENT"; expect 200
CODE=$(field .order_code); remember "$CODE"; remember "${CODE/-/}"
latest_message_text "$P5" ORDER_CODE | grep -qF "$CODE" || fail "the code message"
BEFORE=$(cli messages-list --to "$P5" --limit 10 | awk -F'\t' '$3 == "OTP" {print $1; exit}')
call POST /api/v1/lab/order-codes/otp "bearer:$LAB_A_TOKEN" "{\"code\":\"$CODE\"}"; expect 202
CHALLENGE=$(field .challenge_id)
OTP_TEXT=$(latest_message_text "$P5" OTP "$BEFORE"); grep -q "Orders Check Lab A - TEST ONLY is asking" <<<"$OTP_TEXT" || fail "the OTP does not name the lab"
OTP=$(grep -oE '\b[0-9]{6}\b' <<<"$OTP_TEXT" | head -1); remember "$OTP"
call POST /api/v1/lab/order-codes/redeem "bearer:$LAB_A_TOKEN" "{\"code\":\"$CODE\",\"challenge_id\":\"$CHALLENGE\",\"otp\":\"$OTP\"}"
expect 200; [[ "$(field .status)|$(field .choice_mode)|$(field .chosen_by)" == "SENT|PATIENT_CODE_AT_LAB|PATIENT_AT_LAB_WITH_CODE" ]] || fail "code redemption"

# --------------------------------------------------------------------------------------------- lab work, cancel
step "lab A (staff session) accepts order ①, collects the sample, starts testing"
call GET "/api/v1/lab/orders/$O1" "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(field .patient.phone)" == "null" && "$(field .order_kind)" == "LAB" ]] || fail "the lab saw the full phone before accepting"
for s in accept:ACCEPTED sample-collected:SAMPLE_COLLECTED in-testing:IN_TESTING; do
  call POST "/api/v1/lab/orders/$O1/${s%%:*}" "bearer:$LAB_A_TOKEN"; expect 200
  [[ "$(field .status)" == "${s#*:}" ]] || fail "lab step ${s%%:*}"
  [[ "$(field .patient.phone)" == "$P1" ]] || fail "the lab does not see the phone after accepting"
done
call POST "/api/v1/orders/$O1/cancel" "bearer:$STAFF_TOKEN" '{}'; expect 409

step "lab A: the sample must be taken again (reason + note) → ACCEPTED; patient and clinic told; sample and testing again"
call POST "/api/v1/lab/orders/$O1/recollection-needed" "bearer:$LAB_A_TOKEN" '{"reason":"SAMPLE_HAEMOLYSED","note":"Haemolysed in transit"}'
expect 200
[[ "$(field .status)|$(field .recollection_reason)|$(field .recollections)" == "ACCEPTED|SAMPLE_HAEMOLYSED|1" ]] || fail "recollection"
latest_message_text "$P1" ORDER_RECOLLECTION | grep -q "needs to take your sample again" || fail "patient not told about the new sample"
call GET "/api/v1/orders/$O1" "bearer:$CLINIC_TOKEN"; expect 200
[[ "$(field .attention)|$(field '[.events[] | select(.reason == "RECOLLECTION_NEEDED")][0].recollection_reason')" == "RECOLLECTION_NEEDED|SAMPLE_HAEMOLYSED" ]] || fail "the clinic does not see the recollection"
for s in sample-collected in-testing; do call POST "/api/v1/lab/orders/$O1/$s" "bearer:$LAB_A_TOKEN"; expect 200; done

step "lab A accepts order ⑤ (the redeemed code), then releases it before the sample (reason): back to the patient"
call POST "/api/v1/lab/orders/$O5/accept" "bearer:$LAB_A_TOKEN"; expect 200
call POST "/api/v1/lab/orders/$O5/release" "bearer:$LAB_A_TOKEN" '{"reason":"NO_CAPACITY","note":"Analyser down this week"}'
expect 200; [[ "$(field .status)|$(field .patient.phone)" == "AWAITING_PATIENT_CHOICE|null" ]] || fail "release"
latest_message_text "$P5" ORDER_CHOOSE_AGAIN | grep -q "can no longer do your tests" || fail "patient not told about the release"
call GET "/api/v1/orders/$O5" "bearer:$CLINIC_TOKEN"; expect 200
[[ "$(field .attention)|$(field '.sends[0].release_reason')|$(field '.sends[0].release_note')" == "LAB_RELEASED|NO_CAPACITY|Analyser down this week" ]] || fail "the clinic does not see why"
call GET "/api/v1/lab/orders/$O5" "bearer:$LAB_A_TOKEN"; expect 404

step "lab B's software declines order ②a: back to the patient, who is told to choose another lab"
call POST "/api/v1/lab/orders/$O2/decline" "key:$LAB_B_KEY" '{"reason":"NO_CAPACITY","note":"Analyser down"}'; expect 200
[[ "$(field .status)" == "AWAITING_PATIENT_CHOICE" ]] || fail "decline did not return the order to the patient"
latest_message_text "$P2" ORDER_CHOOSE_AGAIN | grep -q "cannot take your lab order" || fail "patient not told to choose again"
call GET "/api/v1/orders/$O2" "bearer:$STAFF_TOKEN"; expect 200
[[ "$(field .attention)|$(field '.sends[0].decline_reason')" == "LAB_DECLINED|NO_CAPACITY" ]] || fail "clinic does not see why"
call GET "/api/v1/lab/orders/$O2" "key:$LAB_B_KEY"; expect 404

step "the EHR cancels its order (at lab B, not collected) — lab B and the EHR are told by webhook"
call POST "/api/v1/orders/$O4/cancel" "keyactor:$APP_KEY" '{"reason":"ORDERED_IN_ERROR"}'; expect 200
[[ "$(field .status)" == "CANCELLED" ]] || fail "cancel"
call GET "/api/v1/lab/orders/$O4" "key:$LAB_B_KEY"; expect 404   # never accepted: lab B no longer sees it (round 2)

step "who sees what: a DOCTOR sees only orders in their name; the clinic admin all; the EHR its own; lab A its own"
call GET /api/v1/orders "bearer:$DOCTOR2_TOKEN"; expect 200
[[ "$(field '[.items[].id]|sort|join(",")')" == "$(printf '%s\n' "$O2" "$O3" | sort | paste -sd, -)" ]] || fail "the DOCTOR sees other doctors' orders"
call GET /api/v1/orders "bearer:$CLINIC_TOKEN"; expect 200
[[ "$(field .total)" == "5" ]] || fail "the admin sees $(field .total) orders"
call GET /api/v1/orders "key:$APP_KEY"; expect 200
[[ "$(field '[.items[].id]|join(",")')" == "$O4" ]] || fail "the EHR sees other orders"
call GET /api/v1/lab/orders "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(field '[.items[].id]|sort|join(",")')" == "$(printf '%s\n' "$O1" "$O3" | sort | paste -sd, -)" ]] || fail "lab A's list"

step "the clinic resends ②a's link (the old one stops working); 'doctors see all' lets the DOCTOR see — not act on — colleagues' orders; a held NABL change sits in the operator's review queue until withdrawn"
OLD_LINK=$(latest_message_text "$P2" ORDER_CHOOSE_AGAIN | grep -oE 'onp_[A-Za-z0-9_-]{43}' | head -1); remember "$OLD_LINK"
call POST "/api/v1/orders/$O2/resend-link" "bearer:$STAFF_TOKEN"; expect 202
NEW_LINK=$(latest_message_text "$P2" ORDER_LINK | grep -oE 'onp_[A-Za-z0-9_-]{43}' | head -1); remember "$NEW_LINK"
[[ -n "$NEW_LINK" && "$NEW_LINK" != "$OLD_LINK" ]] || fail "no new link"
call POST /api/v1/patient-links/peek none "{\"token\":\"$OLD_LINK\"}"; expect 404
call POST /api/v1/patient-links/peek none "{\"token\":\"$NEW_LINK\"}"; expect 200
call PUT /api/v1/members/me/order-visibility "bearer:$DOCTOR2_TOKEN" '{"doctors_see_all_clinic_orders":true}'; expect 403
call PUT /api/v1/members/me/order-visibility "bearer:$CLINIC_TOKEN" '{"doctors_see_all_clinic_orders":true}'; expect 200
call GET /api/v1/orders "bearer:$DOCTOR2_TOKEN"; expect 200
[[ "$(field .total)" == "5" ]] || fail "with the setting on the DOCTOR sees $(field .total) orders"
call POST "/api/v1/orders/$O1/cancel" "bearer:$DOCTOR2_TOKEN" '{}'; expect 404   # seeing is not acting
call PUT /api/v1/members/me/order-visibility "bearer:$CLINIC_TOKEN" '{"doctors_see_all_clinic_orders":false}'; expect 200
call GET /api/v1/orders "bearer:$DOCTOR2_TOKEN"; expect 200
[[ "$(field .total)" == "2" ]] || fail "with the setting off the DOCTOR sees $(field .total) orders"
call GET /api/v1/members/me "bearer:$LAB_A_TOKEN"; expect 200; NABL_BEFORE=$(jq -c .nabl_number <<<"$BODY")
call PATCH /api/v1/members/me "bearer:$LAB_A_TOKEN" '{"nabl_number":"MC-77001"}'; expect 200
call GET "/api/v1/admin/members?needs_review=true&kind=LAB" op; expect 200
jq -e --arg id "$LAB_A" '[.items[].id] | index($id)' <<<"$BODY" >/dev/null || fail "the held change is not in the review queue"
call PATCH /api/v1/members/me "bearer:$LAB_A_TOKEN" "{\"nabl_number\":$NABL_BEFORE}"; expect 200
call GET "/api/v1/admin/members?needs_review=true&kind=LAB" op; expect 200
jq -e --arg id "$LAB_A" '[.items[].id] | index($id) | not' <<<"$BODY" >/dev/null || fail "a withdrawn change stays in the review queue"

# --------------------------------------------------------------------------------------------- webhooks
step "the receiver got SIGNED webhooks: the HMAC verifies for the EHR and for lab B; event ids are ids only"
for _ in $(seq 1 40); do
  [[ "$(owner_sql "SELECT count(*) FROM webhook_deliveries WHERE status = 'PENDING' AND member_id IN ('$APP_ID', '$LAB_B')")" == "0" ]] && break; sleep 0.5
done
EHR_EVENTS=$(cd "$ROOT/scripts/verify" && WEBHOOK_SECRET="$APP_SECRET" python3 webhook_receiver.py --verify "$HOOKS" /ehr) || fail "EHR webhooks: $EHR_EVENTS"
echo "→ EHR: $(head -1 <<<"$EHR_EVENTS")"; tail -n +2 <<<"$EHR_EVENTS" | sed 's/^/   /'
[[ "$(tail -n +2 <<<"$EHR_EVENTS" | awk '{print $2 ":" $3}' | paste -sd, -)" == "1:AWAITING_PATIENT_CHOICE,2:SENT,3:CANCELLED" ]] || fail "EHR event sequence"
LAB_EVENTS=$(cd "$ROOT/scripts/verify" && WEBHOOK_SECRET="$LAB_B_SECRET" python3 webhook_receiver.py --verify "$HOOKS" /lab-b) || fail "lab B webhooks: $LAB_EVENTS"
echo "→ lab B: $(head -1 <<<"$LAB_EVENTS")"; tail -n +2 <<<"$LAB_EVENTS" | sed 's/^/   /'
grep -q "^$O2 1 SENT" <<<"$LAB_EVENTS" && grep -q "^$O2 2 DECLINED" <<<"$LAB_EVENTS" && grep -q "^$O2 3 AWAITING_PATIENT_CHOICE" <<<"$LAB_EVENTS" \
  && grep -q "^$O4 3 CANCELLED" <<<"$LAB_EVENTS" || fail "lab B did not get its events"
if WEBHOOK_SECRET="$LAB_B_SECRET" python3 "$ROOT/scripts/verify/webhook_receiver.py" --verify "$HOOKS" /ehr >/dev/null; then fail "a wrong secret verified"; fi
echo "→ a wrong secret does not verify"

# --------------------------------------------------------------------------------------------- stored values
step "stored choices and evidence (design §4.4)"
CHOICES=$(owner_sql "SELECT string_agg(CASE o.id WHEN '$O1' THEN '1' WHEN '$O2' THEN '2' WHEN '$O3' THEN '3' WHEN '$O4' THEN '4' ELSE '5' END || ':' || s.choice_mode || '/' || s.chosen_by || '/' || s.evidence || '/' || s.evidence_actor_type, ' ' ORDER BY 1) FROM order_sends s JOIN orders o ON o.id = s.order_id WHERE o.id IN ('$O1','$O2','$O3','$O4','$O5')")
echo "→ $CHOICES"
for want in "1:PATIENT_CHOSE_IN_CLINIC/PATIENT/CLINIC_RECORDED_PATIENT_CHOICE/DASHBOARD_USER" \
            "2:DOCTOR_PRESELECTED/DOCTOR_WITH_PATIENT_AGREEMENT/CLINIC_RECORDED_PATIENT_AGREEMENT/DASHBOARD_USER" \
            "3:DOCTOR_PRESELECTED/DOCTOR_WITH_PATIENT_AGREEMENT/PATIENT_LINK_OTP/PATIENT_LINK" \
            "4:ASK_PATIENT/PATIENT/PATIENT_LINK_OTP/PATIENT_LINK" \
            "5:PATIENT_CODE_AT_LAB/PATIENT_AT_LAB_WITH_CODE/LAB_CODE_OTP/DASHBOARD_USER"; do
  grep -qF "$want" <<<"$CHOICES" || fail "missing choice record $want"
done
[[ "$(owner_sql "SELECT evidence_actor FROM order_sends WHERE order_id = '$O2'")" == "$STAFF_USER" ]] || fail "②a evidence is not the staff user"

step "price snapshot at SENT (each lab's own price) and per-order event sequences 1..n without gaps"
SNAP=$(owner_sql "SELECT string_agg(t.code || '=' || p.price_paise, ',' ORDER BY t.code) || '|' || max(s.total_price_paise) FROM order_send_prices p JOIN order_sends s ON s.id = p.send_id JOIN catalogue_tests t ON t.id = p.test_id WHERE s.order_id = '$O4'")
echo "→ order ③ at lab B: $SNAP"
[[ "$SNAP" == "CBC=25000,HBA1C=40000,LIPID=55000|120000" ]] || fail "price snapshot $SNAP"
GAPS=$(owner_sql "SELECT count(*) FROM (SELECT o.id FROM orders o JOIN order_events e ON e.order_id = o.id WHERE o.id IN ('$O1','$O2','$O3','$O4','$O5') GROUP BY o.id, o.event_seq HAVING max(e.seq) <> o.event_seq OR count(*) <> o.event_seq OR min(e.seq) <> 1) x")
[[ "$GAPS" == "0" ]] || fail "$GAPS orders with a broken event sequence"
SEQS=$(owner_sql "SELECT string_agg(event_seq::text, ',' ORDER BY created_at) FROM orders WHERE id IN ('$O1','$O2','$O3','$O4','$O5')")
echo "→ last sequence numbers (orders 1–5): $SEQS"
DOORS=$(owner_sql "SELECT string_agg(DISTINCT door::text, ',' ORDER BY door::text) FROM order_events WHERE order_id IN ('$O1','$O2','$O3','$O4','$O5')")
[[ "$DOORS" == "API,DASHBOARD,PATIENT_LINK" ]] || fail "doors recorded: $DOORS"
DELIVERED=$(owner_sql "SELECT count(*) FILTER (WHERE status = 'DELIVERED') || '/' || count(*) FROM webhook_deliveries WHERE member_id IN ('$APP_ID', '$LAB_B')")
echo "→ webhook deliveries delivered/total: $DELIVERED"

step "patient data is protected at rest: phones and the code only as digests/ciphertexts"
PH=$(owner_sql "SELECT phone_mask || '|' || length(phone_digest) || '|' || (phone_encrypted LIKE 'gAAAA%') || '|' || coalesce(length(code_digest)::text, '-') FROM orders WHERE id = '$O5'")
echo "→ order 5: $PH"
[[ "$PH" == "******${P5: -4}|64|true|-" ]] || fail "order phone not protected: $PH"

step "no phone, patient name, OTP, link, code, key or secret in audit details, outbox payloads, order events, webhook payloads or idempotency answers"
HITS=0
while IFS= read -r secret; do
  [[ -z "$secret" ]] && continue
  [[ ${#secret} -le 6 ]] && continue  # OTPs are stored nowhere (HMAC only); six digits match timestamps by chance
  for q in "SELECT detail::text FROM audit_events" "SELECT payload::text FROM outbox_events" \
           "SELECT row_to_json(e)::text FROM order_events e" "SELECT payload::text FROM webhook_deliveries" \
           "SELECT coalesce(response_body::text, '') FROM idempotency_keys"; do
    n=$(printf "SELECT count(*) FROM (%s) x(v) WHERE strpos(v, '%s') > 0;" "$q" "${secret//\'/\'\'}" | pg "$OWNER_URL" -tA -v ON_ERROR_STOP=1)
    if [[ "$n" != "0" ]]; then echo "  leak: a secret of length ${#secret} in: ${q%% FROM*} …"; HITS=$((HITS + n)); fi
  done
  grep -qF -- "$secret" "$HOOKS" && { echo "  leak: a secret of length ${#secret} in a webhook body"; HITS=$((HITS + 1)); }
done < "$SECRETS"
[[ "$HITS" == "0" ]] || fail "$HITS leaks"
echo "→ none found"

step "check keys revoked; sessions signed out"
call POST "/api/v1/admin/api-keys/$LAB_B_KEY_ID/revoke" op; expect 200
call POST "/api/v1/admin/api-keys/$APP_KEY_ID/revoke" op; expect 200
call GET /api/v1/orders "key:$APP_KEY"; expect 401
for t in "$LAB_A_TOKEN" "$LAB_B_TOKEN" "$CLINIC_TOKEN" "$STAFF_TOKEN" "$DOCTOR2_TOKEN"; do call POST /api/v1/auth/sign-out "bearer:$t" >/dev/null; done

# --------------------------------------------------------------------------------------------- logs
step "the API and worker logs from this run contain no phone, name, OTP, link, code, key or secret"
RUN_LOGS="$WORK/run.log"
tail -n +"$((STARTED_LOG_API + 1))" "$API_LOG" > "$RUN_LOGS"; tail -n +"$((STARTED_LOG_WORKER + 1))" "$WORKER_LOG" >> "$RUN_LOGS"
LINES=$(wc -l < "$RUN_LOGS"); [[ "$LINES" -gt 40 ]] || fail "only $LINES log lines — are API_LOG/WORKER_LOG right?"
LEAKS=0
while IFS= read -r secret; do
  [[ -z "$secret" ]] && continue
  if grep -qF -- "$secret" "$RUN_LOGS"; then echo "  leak: a secret of length ${#secret} is in the logs"; LEAKS=$((LEAKS + 1)); fi
done < "$SECRETS"
grep -qE '(oni|ons|onk|onp|onps|whsec)_[A-Za-z0-9_-]{8,}' "$RUN_LOGS" && { echo "  leak: a token-shaped string"; LEAKS=$((LEAKS + 1)); }
grep -q "127.0.0.1:$HOOK_PORT" "$RUN_LOGS" && { echo "  leak: a webhook URL is in the logs"; LEAKS=$((LEAKS + 1)); }
grep -q "app.access POST /api/v1/patient-links/verify 200" "$RUN_LOGS" || fail "no patient-link verify access line"
grep -q "app.access GET /api/v1/lab/orders/{order_id} 200" "$RUN_LOGS" || fail "access log does not use route templates"
grep -q "webhook delivery" "$RUN_LOGS" || fail "no webhook delivery log line"
echo "→ $LINES log lines checked: $LEAKS leaks"
[[ "$LEAKS" == "0" ]] || fail "secrets in the logs"

echo
echo "ORDERS CHECK PASSED"
