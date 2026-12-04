#!/usr/bin/env bash
# Live check of plan 03 (catalogue and lab list; 16 steps since review round 1) against the RUNNING API, worker and database.
#
# Through the public API, as members would use it: the catalogue is loaded (CLI) and readable; two labs join by
# link, are approved with evidence and switch on; lab A prices its tests in its dashboard session, lab B collects an
# API key through a one-time link and bulk-uploads its price list with its own codes; an approved clinic (whose admin
# is its doctor) asks for the labs that can do a 3-test order near pincode 560034: distance order, then price order;
# lab A switches "accepting orders" off → gone; lab B withdraws one test → gone for that order, present for a
# smaller one; the doctor shortlists a lab → marked, order unchanged; a lab cannot query the list; the stored prices
# are read back from the database; the run's logs hold no phone number, token or key. Lab B's key is revoked at the end.
#
# Needs: OPERATOR_KEY, API_LOG, WORKER_LOG (as members-join-check.sh); API_BASE default http://127.0.0.1:8300.
# Secrets (keys, tokens, OTPs) never appear in the output: they live in private files and every printed body is masked.
set -euo pipefail
umask 077

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BACKEND="$ROOT/backend"
API_BASE="${API_BASE:-http://127.0.0.1:8300}"
ACTOR="${ACTOR:-ops:catalogue-check}"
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
LAB_A_PHONE="+91981$(rnd)$(rnd | cut -c1-3)"
LAB_B_PHONE="+91982$(rnd)$(rnd | cut -c1-3)"
CLINIC_PHONE="+91983$(rnd)$(rnd | cut -c1-3)"
for p in "$LAB_A_PHONE" "$LAB_B_PHONE" "$CLINIC_PHONE"; do remember "${p#+91}"; done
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
PIN=560034           # Koramangala, Bengaluru: a real Department of Posts centroid in the committed seed
TESTS="CBC,HBA1C,LIPID"

# join_lab NAME PHONE LAT LON → sets LAB_ID and LAB_TOKEN (its admin's session; the admin is the link's phone)
join_lab() {
  call POST /api/v1/admin/invites op "{\"kind\":\"LAB\",\"legal_name\":\"$1\",\"channel\":\"SMS\",\"destination\":\"$2\"}"
  expect 201; LAB_ID=$(field .member_id)
  local link; link=$(latest_message_text "$2" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$link"
  call POST "/api/v1/public/invites/complete" none "{\"token\":\"$link\",\"data\":{\"kind\":\"LAB\",\"legal_name\":\"$1\",
    \"address\":{\"line1\":\"5 Live Check Road\",\"city\":\"Bengaluru\",\"district\":\"Bengaluru Urban\",\"state\":\"KA\",\"pincode\":\"560034\"},
    \"ce_registration\":{\"number\":\"KA/CE/LIVE/$(rnd)\",\"state\":\"KA\"},\"location\":{\"latitude\":$3,\"longitude\":$4},
    \"opening_hours\":[{\"day\":\"MON\",\"opens\":\"07:00\",\"closes\":\"20:00\"}],
    \"admin\":{\"full_name\":\"Lab Admin Live Check\",\"phone\":\"$2\"}}}"
  expect 200
  sign_in "$2"; LAB_TOKEN="$SESSION"
  call POST /api/v1/members/me/evidence "bearer:$LAB_TOKEN" '{"kind":"CE_REGISTRATION","document_name":"ce.pdf","content_type":"application/pdf","size_bytes":1000}'
  expect 201; local evidence; evidence=$(field .id)
  call POST "/api/v1/admin/members/$LAB_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Register checked\",\"evidence_ids\":[\"$evidence\"],\"profile_version\":$(version_of "$LAB_ID")}"
  expect 200
  call PUT /api/v1/members/me/accepting-orders "bearer:$LAB_TOKEN" '{"accepting":true}'; expect 200
}
# This run's labs in the order the list gave them (earlier runs leave approved test labs nearby: NB-005).
# Earlier runs leave their test labs at the same pincode: ask for the largest page so this run's labs are on it.
LIST_LIMIT=50   # the list's maximum (MAX_LIMIT)
ids() { jq -r --arg a "${LAB_A:-}" --arg b "${LAB_B:-}" '[.items[].lab_id | select(. == $a or . == $b)]|join(",")' <<<"$BODY"; }
mine() { jq -c --arg a "${LAB_A:-}" --arg b "${LAB_B:-}" '[.items[] | select(.lab_id == $a or .lab_id == $b)]' <<<"$BODY"; }
# Every page of the list (offset), merged into one BODY: earlier runs leave many test labs near the seed pincode
# (NB-014), and this run's labs may sit beyond the first 50 (plan 04B round 2 found 50+ in the dev database).
lab_list() {
  local url=$1 auth=$2 all='[]' off=0 total=1
  # the list shows at most its first 200 labs (PAGE_TOO_DEEP beyond, by design); by plan 07 review round 2 the dev
  # database held more than 200 test labs near the seed pincode, so the paging stops there
  while (( off < total && off < 200 )); do
    call GET "$url&offset=$off" "$auth"; expect 200
    all=$(jq -c --argjson a "$all" '$a + .items' <<<"$BODY"); total=$(field .total); off=$((off + LIST_LIMIT))
  done
  BODY=$(jq -c --argjson a "$all" '.items = $a' <<<"$BODY")
}

# --------------------------------------------------------------------------------------------- journey
step "health; the catalogue and the pincode centroids are loaded (idempotent CLI)"
call GET /health none; expect 200
cli load-catalogue --actor "$ACTOR"
cli load-pincodes --actor "$ACTOR"
call GET /api/v1/catalogue/tests op; expect 200 >/dev/null
[[ "$(field .total)" -ge 66 ]] || fail "catalogue not loaded"
call GET /api/v1/catalogue/tests/LIPID op; expect 200
[[ "$(field .loinc_code)|$(field '.components|join(",")')" == "24331-1|CHOL,HDL,LDL_CALC,TG" ]] || fail "LIPID entry wrong"

step "lab A joins by link, is approved with evidence and switches on; with no priced test it cannot receive"
join_lab "Koramangala Live Check Lab – TEST ONLY" "$LAB_A_PHONE" 12.9352 77.6245
LAB_A="$LAB_ID"; LAB_A_TOKEN="$LAB_TOKEN"
call GET /api/v1/members/me/eligibility "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(field .can_receive_orders)|$(field '.reasons|join(",")')" == "false|NO_PRICED_TESTS" ]] || fail "a lab with no prices was receivable"

step "lab A's admin prices three tests in the dashboard session (integer paise)"
call PUT /api/v1/members/me/tests/CBC "bearer:$LAB_A_TOKEN" '{"price_paise":30000}'; expect 200
call PUT /api/v1/members/me/tests/HBA1C "bearer:$LAB_A_TOKEN" '{"price_paise":50000}'; expect 200
call PUT /api/v1/members/me/tests/LIPID "bearer:$LAB_A_TOKEN" '{"price_paise":60000}'; expect 200
call PUT /api/v1/members/me/tests/TSH "bearer:$LAB_A_TOKEN" '{"price_paise":250.5}'; expect 422
call GET /api/v1/members/me/eligibility "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(field .can_receive_orders)" == "true" ]] || fail "priced lab A cannot receive"

step "lab B joins the same way and collects an API key through a one-time link"
join_lab "HSR Live Check Diagnostics – TEST ONLY" "$LAB_B_PHONE" 12.9121 77.6446
LAB_B="$LAB_ID"; LAB_B_TOKEN="$LAB_TOKEN"
call POST "/api/v1/admin/members/$LAB_B/api-keys" op '{"name":"lis"}'; expect 201
CLAIM=$(latest_message_text "$LAB_B_PHONE" KEY_CLAIM | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$CLAIM"
call POST "/api/v1/public/api-key-claims/collect" none "{\"token\":\"$CLAIM\",\"claim\":true}"; expect 201
LAB_B_KEY=$(field .key); LAB_B_KEY_ID=$(field .id); remember "$LAB_B_KEY"

step "lab B's software uploads its price list in one call with its own codes (retried: same answer)"
BULK='{"items":[{"code":"CBC","price_paise":25000,"lab_code":"HSR-001"},{"code":"HBA1C","price_paise":40000,"lab_code":"HSR-014"},{"code":"LIPID","price_paise":55000,"lab_code":"HSR-020"}]}'
bulk() {
  printf 'X-API-Key: %s\nIdempotency-Key: catalogue-check-%s\nContent-Type: application/json\n' "$LAB_B_KEY" "$RUN_ID" > "$HEADERS"
  STATUS=$(printf '%s' "$BULK" | curl -s -o "$BODY_FILE" -w '%{http_code}' -X POST "$API_BASE/api/v1/members/me/tests/bulk" -H @"$HEADERS" --data-binary @-)
  BODY=$(cat "$BODY_FILE"); echo "\$ curl -X POST /api/v1/members/me/tests/bulk [member key, Idempotency-Key] -d '$BULK'"; echo "→ $STATUS $(mask <<<"$BODY")"
}
RUN_ID="$(rnd)$(rnd)"
bulk; expect 200; FIRST="$BODY"
[[ "$(field .created)|$(field .updated)" == "3|0" ]] || fail "bulk did not create three offers"
bulk; expect 200; [[ "$(jq -S . <<<"$BODY")" == "$(jq -S . <<<"$FIRST")" ]] || fail "the retry gave a different answer"
call GET "/api/v1/members/me/tests?lab_code=HSR-014" "key:$LAB_B_KEY"; expect 200
[[ "$(field '.items[0].code')" == "HBA1C" ]] || fail "lab code does not map to the network code"

step "an approved clinic joins (its admin is its doctor)"
call POST /api/v1/public/sign-up none "{\"kind\":\"CLINIC\",\"legal_name\":\"Catalogue Check Clinic – TEST ONLY\",\"channel\":\"SMS\",\"destination\":\"$CLINIC_PHONE\"}"
expect 202
LINK=$(latest_message_text "$CLINIC_PHONE" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$LINK\",\"data\":{\"kind\":\"CLINIC\",\"legal_name\":\"Catalogue Check Clinic – TEST ONLY\",\"address\":{\"line1\":\"9 Test Lane\",\"city\":\"Bengaluru\",\"state\":\"KA\",\"pincode\":\"560034\"},\"doctors\":[{\"full_name\":\"Dr. Catalogue Check\",\"council\":\"SMC-KA\",\"registration_number\":\"KA/LIVE/$(rnd)\"}],\"admin\":{\"full_name\":\"Dr. Catalogue Check\",\"phone\":\"$CLINIC_PHONE\",\"doctor_index\":0}}}"
expect 200; CLINIC_ID=$(field .member_id)
sign_in "$CLINIC_PHONE"; CLINIC_TOKEN="$SESSION"
call POST /api/v1/members/me/evidence "bearer:$CLINIC_TOKEN" '{"kind":"OTHER","document_name":"clinic.pdf","content_type":"application/pdf","size_bytes":1000}'
expect 201; EVIDENCE=$(field .id)
call POST "/api/v1/admin/members/$CLINIC_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Clinic checked\",\"evidence_ids\":[\"$EVIDENCE\"],\"profile_version\":$(version_of "$CLINIC_ID")}"
expect 200

step "the clinic asks which labs can do CBC + HbA1c + lipid profile near $PIN: nearest first"
lab_list "/api/v1/lab-list?limit=$LIST_LIMIT&tests=$TESTS&pincode=$PIN" "bearer:$CLINIC_TOKEN"
[[ "$(ids)" == "$LAB_A,$LAB_B" ]] || fail "distance order is $(ids)"
[[ "$(jq -r 'map(.total_price_paise)|join(",")' <<<"$(mine)")" == "140000,120000" ]] || fail "totals wrong"
echo "→ this run's labs: distances (km) $(jq -r 'map(.distance_km)|join(", ")' <<<"$(mine)"); totals (₹) $(jq -r 'map(.total_price_rupees)|join(", ")' <<<"$(mine)"); $(field .total) labs listed in all"

step "the same list by price: cheapest first"
lab_list "/api/v1/lab-list?limit=$LIST_LIMIT&tests=$TESTS&pincode=$PIN&sort=price" "bearer:$CLINIC_TOKEN"
[[ "$(ids)" == "$LAB_B,$LAB_A" ]] || fail "price order is $(ids)"

step "staff find the lab the patient named, by part of its name (filters only)"
lab_list "/api/v1/lab-list?limit=$LIST_LIMIT&tests=$TESTS&pincode=$PIN&name=koramangala%20live" "bearer:$CLINIC_TOKEN"
[[ "$(ids)" == "$LAB_A" ]] || fail "name search returned $(ids)"

step "the doctor shortlists lab A (the dearer one): marked, order unchanged"
call POST /api/v1/lab-shortlist "bearer:$CLINIC_TOKEN" "{\"lab_id\":\"$LAB_A\"}"; expect 201
lab_list "/api/v1/lab-list?limit=$LIST_LIMIT&tests=$TESTS&pincode=$PIN&sort=price" "bearer:$CLINIC_TOKEN"
[[ "$(ids)|$(jq -r 'map(.doctor_shortlisted)|join(",")' <<<"$(mine)")" == "$LAB_B,$LAB_A|false,true" ]] || fail "the shortlist moved a lab"

step "lab A switches 'accepting orders' off: it leaves the list at once; back on: it returns"
call PUT /api/v1/members/me/accepting-orders "bearer:$LAB_A_TOKEN" '{"accepting":false}'; expect 200
lab_list "/api/v1/lab-list?limit=$LIST_LIMIT&tests=$TESTS&pincode=$PIN" "bearer:$CLINIC_TOKEN"
[[ "$(ids)" == "$LAB_B" ]] || fail "a lab not accepting orders is listed"
call PUT /api/v1/members/me/accepting-orders "bearer:$LAB_A_TOKEN" '{"accepting":true}'; expect 200

step "lab B withdraws the lipid profile: absent for the 3-test order, present for CBC + HbA1c"
call POST /api/v1/members/me/tests/LIPID/withdraw "key:$LAB_B_KEY"; expect 200
lab_list "/api/v1/lab-list?limit=$LIST_LIMIT&tests=$TESTS&pincode=$PIN" "bearer:$CLINIC_TOKEN"
[[ "$(ids)" == "$LAB_A" ]] || fail "a lab missing one test is listed"
lab_list "/api/v1/lab-list?limit=$LIST_LIMIT&tests=CBC,HBA1C&pincode=$PIN" "bearer:$CLINIC_TOKEN"
[[ "$(ids)" == "$LAB_A,$LAB_B" ]] || fail "smaller order: $(ids)"

step "a lab cannot query the list"
call GET "/api/v1/lab-list?limit=$LIST_LIMIT&tests=$TESTS&pincode=$PIN" "key:$LAB_B_KEY"; expect 403
[[ "$(field .detail.code)" == "KIND_NOT_ALLOWED" ]] || fail "wrong refusal"

# --------------------------------------------------------------------------------------------- stored values
step "stored prices read back from the database (integer paise, lab codes, withdrawal)"
PRICES=$(owner_sql "SELECT string_agg((m.legal_name LIKE 'Koramangala%')::text || ':' || t.code || '=' || o.price_paise || ':' || coalesce(o.lab_code, '-') || ':' || (o.withdrawn_at IS NULL), ',' ORDER BY m.legal_name, t.code) FROM lab_test_offers o JOIN catalogue_tests t ON t.id = o.test_id JOIN members m ON m.id = o.lab_member_id WHERE o.lab_member_id IN ('$LAB_A', '$LAB_B')")
echo "→ $PRICES"
[[ "$PRICES" == "false:CBC=25000:HSR-001:true,false:HBA1C=40000:HSR-014:true,false:LIPID=55000:HSR-020:false,true:CBC=30000:-:true,true:HBA1C=50000:-:true,true:LIPID=60000:-:true" ]] || fail "stored prices are '$PRICES'"
AUDIT=$(owner_sql "SELECT count(*) FROM audit_events WHERE action = 'lab_tests.updated' AND member_id IN ('$LAB_A', '$LAB_B')")
[[ "$AUDIT" == "5" ]] || fail "expected 5 price audit rows (3 single + 1 bulk + 1 withdraw), got $AUDIT"

step "lab B's key is revoked; it is refused on the next request"
call POST "/api/v1/admin/api-keys/$LAB_B_KEY_ID/revoke" op; expect 200
call GET /api/v1/members/me/tests "key:$LAB_B_KEY"; expect 401
for t in "$LAB_A_TOKEN" "$LAB_B_TOKEN" "$CLINIC_TOKEN"; do call POST /api/v1/auth/sign-out "bearer:$t" >/dev/null; done

# --------------------------------------------------------------------------------------------- logs
step "the API and worker logs from this run contain no phone number, OTP, token or key"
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
grep -q "app.access GET /api/v1/lab-list 200" "$RUN_LOGS" || fail "no lab-list access line"
grep -q "app.access PUT /api/v1/members/me/tests/{code} 200" "$RUN_LOGS" || fail "access log does not use route templates"
echo "→ $LINES log lines checked: $LEAKS leaks; access lines use route templates"
[[ "$LEAKS" == "0" ]] || fail "secrets in the logs"

echo
echo "CATALOGUE CHECK PASSED"
