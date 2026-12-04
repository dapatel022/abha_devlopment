#!/usr/bin/env bash
# Live check of plan 07 (money) against the RUNNING API, worker and database.
#
# Through the public API and the operator's routes and command line, as the operator and members would use them:
#   - a price list v2 (STANDARD ₹999, API ₹1,999, ₹10 per completed order, the per-order fee enabled) is loaded from a
#     file (idempotent on a rerun) and read back;
#   - lab A (Karnataka, sets its GSTIN) and lab B (Tamil Nadu, no GSTIN) join through invites and are approved; a clinic
#     with a doctor and an EHR app with a webhook receiver join;
#   - the operator assigns lab A STANDARD and lab B API; orders at lab A: three from the EHR (API door), one from a
#     dashboard session; one completed, one completed with tests NOT PERFORMED (billable, D-8), one completed, LEDGERED,
#     then withdrawn and closed (reversed, E-9), one closed with nothing done (never billable);
#   - the ledger is checked row by row; the lab's own usage view agrees; refusals for staff and non-labs;
#   - statements issued from the command line: lab A a TAX_INVOICE with CGST+SGST, lab B a TAX_INVOICE with IGST, numbers
#     in one gapless series; issuing again changes nothing; a completion after issue goes to next month, marked late;
#   - the lab reads its own statement; the "statement ready" text is captured with the amount;
#   - a payment recorded once by reference, reversed (new row), a waiver as a credit note; balances and stages;
#   - suspension for non-payment refused (switched off); money never moves the list or stops a new order to an owing lab;
#     no billing field in the clinic's or patient's views or the EHR's webhooks; the DHIS report outside the scheme;
#   - a webhook refused three times → FAILED → replayed by the EHR → delivered and signed;
#   - nothing secret in logs, audit details, outbox payloads, webhook payloads or idempotency answers.
# Review round 1 (2026-11-28) added: plan assignment needs an Idempotency-Key (a replay returns the same assignment);
# each lab sees only its own statements, payments and usage (K-2); the service role cannot add a line to an issued
# statement (K-4, as network_app); a re-presented reference after a bounce is a NEW payment (K-7); the waiver keeps
# CGST = SGST (₹19.98 for ₹20.00, data M-1); the invoice carries the numeric state code and "no reverse charge"
# (spec M-4); DHIS follows Corrigendum 7 (June 2026 inside, October 2026 ended; the network's conditions listed, K-5).
# K-1 (a NON_PAYMENT suspension never moves a SENT order) needs a lab past grace — the database clock cannot be moved
# live, so it is tested in the suite only (tests/test_billing_round1.py).
# Review round 2 (2026-11-28) added: a UPI payment with a bare 12-digit reference is recorded and an ABHA-shaped one is
# refused (L-6, security M-2); waiving exactly what lab B still owes leaves ₹0 (L-3); a COMPLAINT suspension is never
# replaced by NON_PAYMENT (409 ALREADY_SUSPENDED, L-1). Suite only: NON_PAYMENT → COMPLAINT (needs past grace), the
# overdue texts across due dates (L-2; the database clock cannot move), the equal-heads round-off on an intra-state
# invoice, TDS awaited, the issue-path and counter rules as the service role (tests/test_billing_round2.py).
# Review round 3 (2026-11-28) added: a price list with prices is refused while no support contact is set (spec M-7);
# the "statement ready" text names the support contact and never an API (spec M-7); the issue run reports a lab whose
# billing starts later (security M-1); a WAIVER credit note written by SQL as the service role is refused (N-5); one
# bank transfer recorded under UPI and again as a bank transfer, typed differently, is ONE payment (N-4); a 2029 UPI
# reference starting 91 is accepted (spec M-6); a ₹9.9-crore amount shaped like a mobile number is recorded (and
# reversed) and one above ₹100 crore is 422 (security M-2); TDS awaited: an impossible year and more than owed are
# refused, a real hold is listed, shown in both summaries and the dues list, and cancelled by an audited cancel row
# (N-3); one safety reason replacing another and the lifting record the stage and the money owed (security M-5, spec
# M-4); DHIS July 2026 pays nothing while the network is not v3 compliant (spec M-3). Suite only (tests/
# test_billing_round3*.py): the ₹1 floor across invoices (N-1, the database clock cannot move), an invoice with no lines
# at commit, the TDS rules of the database, the clock-skew approval (N-6), one failing lab in the reminder pass.
#
# Needs: OPERATOR_KEY, API_LOG, WORKER_LOG; API_BASE default http://127.0.0.1:8300. Run the API with
#   BILLING_PER_ORDER_FEE_ALLOWED=true NETWORK_LEGAL_NAME="Order Network – TEST ONLY" NETWORK_GSTIN=29AAACN1234Q1Z6
#   NETWORK_STATE=KA NETWORK_ADDRESS="1 Test Road, Bengaluru 560034" NETWORK_SUPPORT_PHONE="080 4000 1234"
#   NETWORK_SUPPORT_EMAIL=billing@example.org
# and the worker with the same plus BILLING_SWEEP_SECONDS=5 (see backend/README.md). Secrets are never printed.

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BACKEND="$ROOT/backend"
API_BASE="${API_BASE:-http://127.0.0.1:8300}"
ACTOR="${ACTOR:-ops:money-check}"
: "${OPERATOR_KEY:?OPERATOR_KEY must be set}"
: "${API_LOG:?API_LOG must point at the API log file}"
: "${WORKER_LOG:?WORKER_LOG must point at the worker log file}"
# The command line reads its own settings: the same billing settings as the API.
export BILLING_PER_ORDER_FEE_ALLOWED=true NETWORK_LEGAL_NAME="Order Network – TEST ONLY" NETWORK_GSTIN=29AAACN1234Q1Z6
export NETWORK_STATE=KA NETWORK_ADDRESS="1 Test Road, Bengaluru 560034"
export NETWORK_SUPPORT_PHONE="080 4000 1234" NETWORK_SUPPORT_EMAIL=billing@example.org
from_file() { grep -E "^$1=" "$2" | head -1 | cut -d= -f2-; }
OWNER_URL="$(from_file MIGRATION_DATABASE_URL "$BACKEND/alembic/.env")"; OWNER_URL="${OWNER_URL/+asyncpg/}"
APP_URL="$(from_file DATABASE_URL "$BACKEND/.env")"; APP_URL="${APP_URL/+asyncpg/}"; APP_URL="${APP_URL%%\?*}"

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
LAB_A_PHONE=$(phone 961); LAB_B_PHONE=$(phone 962); CLINIC_PHONE=$(phone 963); APP_PHONE=$(phone 965)
STAFF_PHONE=$(phone 966); P1=$(phone 971); P2=$(phone 972); P3=$(phone 973); P4=$(phone 974); P5=$(phone 975)
P6=$(phone 976); P7=$(phone 977)
for p in "$LAB_A_PHONE" "$LAB_B_PHONE" "$CLINIC_PHONE" "$APP_PHONE" "$STAFF_PHONE" "$P1" "$P2" "$P3" "$P4" "$P5" "$P6" \
         "$P7"; do remember "${p#+91}"; done
PATIENT="Gita Moneycheck"; remember "$PATIENT"
LAB_A_GSTIN="29ABCDE1234F1ZW"; remember "$LAB_A_GSTIN"
LAB_STREET="7 Money Check Road"; remember "$LAB_STREET"
RUN_ID="$(rnd)$(rnd)"
PAY_REF="UPI-LIVE-$RUN_ID"; remember "$PAY_REF"
BILLING_KEYS='["billing_plan","billing_stage","balance_paise","usage_counts","invoice_no","credit_note_no","credit_notes","credit_note_kind","gstin","trial_until","price_list_version","taxable_paise","cgst_paise","sgst_paise","igst_paise","due_on","document_kind","payment_kind","plan_monthly_paise","order_fee_paise","next_billing_plan","next_billing_plan_from","reversal_reason","reverses_payment_id","place_of_supply_code","reverse_charge","network_conditions"]'

STEP=0
fail() { echo "FAILED at step $STEP: $*" >&2; exit 1; }
step() { STEP=$((STEP + 1)); echo; echo "== $STEP. $*"; }
mask() { sed -E 's/(onk|ons|oni|onp|onps|onf|whsec)_[A-Za-z0-9_-]+/\1_…(hidden)/g; s/\+?9?1?9[0-9]{9}/…(phone)/g; s/[A-Z][a-z]+ Moneycheck/…(patient)/g'; }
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
code() { jq -r .detail.code <<<"$BODY"; }

latest_message_text() {  # latest_message_text PHONE TEMPLATE [NOT_ID] — the newest DELIVERED one (not NOT_ID)
  local id=""
  for _ in $(seq 1 60); do
    id=$(cli messages-list --to "$1" --limit 10 | awk -F'\t' -v t="$2" -v n="${3:-}" '$3 == t && $1 != n {if ($6 == "DELIVERED") print $1; exit}')
    [[ -n "$id" ]] && break; sleep 0.5
  done
  [[ -n "$id" ]] || fail "no DELIVERED $2 message to …${1: -4} (is the worker running?)"
  cli messages-show "$id"
}
sign_in() {
  call POST /api/v1/auth/otp/request none "{\"phone\":\"$1\"}"; expect 202
  local challenge; challenge=$(field .challenge_id)
  local code; code=$(latest_message_text "$1" OTP | grep -oE '\b[0-9]{6}\b' | head -1); remember "$code"
  call POST /api/v1/auth/otp/verify none "{\"challenge_id\":\"$challenge\",\"code\":\"$code\"}"; expect 200
  SESSION=$(field .session_token); remember "$SESSION"
}
version_of() { call GET "/api/v1/admin/members/$1" op >/dev/null; jq -r .profile_version <<<"$BODY"; }
approve() {  # approve MEMBER_ID AUTH_FOR_EVIDENCE KIND
  call POST /api/v1/members/me/evidence "$2" "{\"kind\":\"$3\",\"document_name\":\"doc.pdf\",\"content_type\":\"application/pdf\",\"size_bytes\":1000}"
  expect 201; local evidence; evidence=$(field .id)
  call POST "/api/v1/admin/members/$1/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Checked\",\"evidence_ids\":[\"$evidence\"],\"profile_version\":$(version_of "$1")}"
  expect 200
}
open_order() {  # open_order PHONE TEMPLATE → PATIENT (a patient session for the order of the newest such link)
  local text link; text=$(latest_message_text "$1" "$2"); link=$(grep -oE 'onp_[A-Za-z0-9_-]+' <<<"$text" | head -1)
  [[ -n "$link" ]] || fail "no link in the $2 message"; remember "$link"
  local before=""; before=$(cli messages-list --to "$1" --limit 10 | awk -F'\t' '$3 == "OTP" {print $1; exit}')
  call POST /api/v1/patient-links/otp none "{\"token\":\"$link\"}"; expect 202; local challenge; challenge=$(field .challenge_id)
  local otp; otp=$(latest_message_text "$1" OTP "$before" | grep -oE '\b[0-9]{6}\b' | head -1); remember "$otp"
  call POST /api/v1/patient-links/verify none "{\"token\":\"$link\",\"challenge_id\":\"$challenge\",\"code\":\"$otp\"}"; expect 200
  PATIENT_TOKEN=$(field .access_token); remember "$PATIENT_TOKEN"
}
order_body() {  # order_body PHONE LAB [MODE]
  printf '{"patient":{"full_name":"%s","phone":"%s","age_years":47,"sex":"FEMALE"},"tests":["CBC","HBA1C","LIPID"],"urgency":"ROUTINE","lab_choice":{"mode":"%s","lab_id":"%s"},"clinic_id":"%s","doctor_id":"%s"}' \
    "$PATIENT" "$1" "${3:-PATIENT_CHOSE_IN_CLINIC}" "$2" "$CLINIC_ID" "$DOCTOR_ID"
}
upload() {  # upload ORDER_ID → FILE_ID (lab A's session)
  : > "$HEADERS"; printf 'Authorization: Bearer %s\nContent-Type: application/pdf\n' "$LAB_A_TOKEN" >> "$HEADERS"
  STATUS=$(curl -s -o "$BODY_FILE" -w '%{http_code}' -X POST "$API_BASE/api/v1/lab/orders/$1/report-files" -H @"$HEADERS" --data-binary @"$PDF")
  BODY=$(cat "$BODY_FILE"); echo "\$ curl -X POST /api/v1/lab/orders/$1/report-files [session, application/pdf] → $STATUS"
  expect 201; FILE_ID=$(field .file_id)
}
report() {  # report ORDER_ID TESTS_JSON VALUES_JSON → REPORT_ID
  upload "$1"
  call POST "/api/v1/lab/orders/$1/reports" "bearer:$LAB_A_TOKEN" "{\"file_id\":\"$FILE_ID\",\"tests\":$2,\"values\":$3}"
  expect 201; REPORT_ID=$(field .id)
}
ALL_VALUES='[{"test_code":"HB","value_quantity":"13.10","unit":"g/dL","flag":"NORMAL"},{"test_code":"HBA1C","value_quantity":"5.40","unit":"%","flag":"NORMAL"},{"test_code":"CHOL","value_quantity":"171","unit":"mg/dL","flag":"NORMAL"}]'
at_sample() {  # at_sample ORDER_ID — lab A accepts and collects the sample
  for s in accept sample-collected; do call POST "/api/v1/lab/orders/$1/$s" "bearer:$LAB_A_TOKEN"; expect 200; done
}
status_of() { owner_sql "SELECT status FROM orders WHERE id = '$1'" 2>/dev/null; }
ledger() {  # ledger LAB ORDER TYPE → count
  owner_sql "SELECT count(*) FROM usage_events WHERE lab_member_id = '$1' AND order_id = '$2' AND usage_type = '$3'" 2>/dev/null
}
wait_for() {  # wait_for SECONDS SQL EXPECTED — poll the owner query until it prints EXPECTED
  local value=""
  for _ in $(seq 1 "$1"); do value=$(owner_sql "$2" 2>/dev/null); [[ "$value" == "$3" ]] && return 0; sleep 1; done
  fail "waited $1 s for '$3', got '$value'"
}
lab_order() {  # lab_order → the ids of lab A and lab B in the full list near 560034 for the 3 tests (in list order)
  local all='[]' off=0 total=1
  # the list serves at most its first 200 labs (plan 04A); the dev database holds more test labs than that by now
  while (( off < total && off < 200 )); do
    call GET "/api/v1/lab-list?limit=50&tests=CBC,HBA1C,LIPID&pincode=560034&offset=$off" "bearer:$CLINIC_TOKEN" >/dev/null
    expect 200; all=$(jq -c --argjson a "$all" '$a + .items' <<<"$BODY"); total=$(field .total); off=$((off + 50))
  done
  jq -r --arg a "$LAB_A" --arg b "$LAB_B" '[.[] | select(.lab_id == $a or .lab_id == $b) | .lab_id] | join(",")' <<<"$all"
}

STARTED_LOG_API=$(wc -l < "$API_LOG"); STARTED_LOG_WORKER=$(wc -l < "$WORKER_LOG")
PDF="$WORK/report.pdf"
python3 - "$PDF" <<'PY'
import os, sys
open(sys.argv[1], "wb").write(b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\nstream\n" + os.urandom(20_000) + b"\nendstream\ntrailer\n%%EOF\n")
PY
MONTH=$(owner_sql "SELECT to_char(india_month(now()), 'YYYY-MM')" 2>/dev/null)
NEXT_MONTH=$(owner_sql "SELECT to_char(india_month(now()) + interval '1 month', 'YYYY-MM')" 2>/dev/null)

# ============================================================================================== the price list
step "health of the API and the worker; the database is at the newest migration; billing-status"
call GET /health none; expect 200
pgrep -f "app.outbox.worker" >/dev/null || fail "the worker is not running"
grep -q "outbox worker started" "$WORKER_LOG" || fail "the worker log does not show a start"
echo "→ worker process running ($(pgrep -f app.outbox.worker | head -1))"
CURRENT=$(cd "$BACKEND" && .venv/bin/alembic current 2>/dev/null | awk '{print $1}' | tail -1)
HEADS=$(cd "$BACKEND" && .venv/bin/alembic heads 2>/dev/null | awk '{print $1}' | tail -1)
echo "→ alembic current $CURRENT, heads $HEADS"; [[ -n "$CURRENT" && "$CURRENT" == "$HEADS" ]] || fail "not at head"
cli billing-status | tee "$WORK/status" | sed 's/^/→ /'
grep -qE "^price_list_in_force	[0-9]+" "$WORK/status" || fail "no price list in force"
V1=$(owner_sql "SELECT standard_monthly_paise + api_monthly_paise + order_completed_paise || '|' || per_order_fee_enabled FROM billing_price_lists WHERE version = 1")
echo "→ the seed v1: paise $V1"; [[ "$V1" == "0|false" ]] || fail "the seed v1 is not ₹0"

step "load price list v2 from a file (effective $MONTH; STANDARD ₹999, API ₹1,999, ₹10 per completed order, enabled)"
cli load-catalogue --actor "$ACTOR" >/dev/null; cli load-pincodes --actor "$ACTOR" >/dev/null
cat > "$WORK/v2.json" <<JSON
{"effective_from": "$MONTH", "standard_monthly_paise": 99900, "api_monthly_paise": 199900, "order_completed_paise": 1000,
 "abha_report_paise": 0, "api_order_paise": 0, "per_order_fee_enabled": true, "gst_rate_bp": 1800, "sac_code": "998319",
 "source_note": "money-check live run (TEST ONLY prices)"}
JSON
# review round 3 (spec M-7): no price above ₹0 while no support contact is set (a lab texted about money needs a contact)
REFUSED=$( (cd "$BACKEND" && NETWORK_SUPPORT_PHONE= NETWORK_SUPPORT_EMAIL= .venv/bin/python -m app.cli load-price-list \
  --file "$WORK/v2.json" --actor "$ACTOR") 2>&1 ); echo "→ with no support contact set: $REFUSED"
grep -q "error: SUPPORT_CONTACT_MISSING" <<<"$REFUSED" || fail "a price list with prices was loaded without a contact"
OUT=$(cli load-price-list --file "$WORK/v2.json" --actor "$ACTOR"); echo "→ $OUT"
[[ "$OUT" =~ ^version\ ([0-9]+)\ \((created|unchanged)\)$ ]] || fail "load-price-list said: $OUT"
V2="${BASH_REMATCH[1]}"
ROW=$(owner_sql "SELECT to_char(effective_from, 'YYYY-MM') || '|' || standard_monthly_paise || '|' || api_monthly_paise || '|' || order_completed_paise || '|' || per_order_fee_enabled || '|' || gst_rate_bp || '|' || sac_code FROM billing_price_lists WHERE version = $V2")
echo "→ stored v$V2: $ROW"; [[ "$ROW" == "$MONTH|99900|199900|1000|true|1800|998319" ]] || fail "stored price list"
AGAIN=$(cli load-price-list --file "$WORK/v2.json" --actor "$ACTOR"); echo "→ again: $AGAIN"
[[ "$AGAIN" == "version $V2 (unchanged)" ]] || fail "a second load changed something"

# ============================================================================================== members
HOOK_PORT=$(( 19000 + RANDOM % 1000 ))
python3 "$ROOT/scripts/verify/webhook_receiver.py" "$HOOK_PORT" "$HOOKS" & RECEIVER_PID=$!
sleep 0.5; kill -0 "$RECEIVER_PID" || fail "the receiver did not start"

join_lab() {  # join_lab NAME PHONE STATE LAT LON → LAB_ID LAB_TOKEN
  call POST /api/v1/admin/invites op "{\"kind\":\"LAB\",\"legal_name\":\"$1\",\"channel\":\"SMS\",\"destination\":\"$2\"}"
  expect 201; LAB_ID=$(field .member_id)
  local link; link=$(latest_message_text "$2" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$link"
  call POST "/api/v1/public/invites/complete" none "{\"token\":\"$link\",\"data\":{\"kind\":\"LAB\",\"legal_name\":\"$1\",
    \"address\":{\"line1\":\"$LAB_STREET\",\"city\":\"Bengaluru\",\"district\":\"Bengaluru Urban\",\"state\":\"$3\",\"pincode\":\"560034\"},
    \"ce_registration\":{\"number\":\"$3/CE/MON/$(rnd)\",\"state\":\"$3\"},\"location\":{\"latitude\":$4,\"longitude\":$5},
    \"opening_hours\":[{\"day\":\"MON\",\"opens\":\"07:00\",\"closes\":\"20:00\"}],
    \"admin\":{\"full_name\":\"Lab Admin Money Check\",\"phone\":\"$2\"}}}"
  expect 200
  sign_in "$2"; LAB_TOKEN="$SESSION"
  approve "$LAB_ID" "bearer:$LAB_TOKEN" CE_REGISTRATION
  call PUT /api/v1/members/me/accepting-orders "bearer:$LAB_TOKEN" '{"accepting":true}'; expect 200
  for t in CBC:30000 HBA1C:50000 LIPID:60000; do
    call PUT "/api/v1/members/me/tests/${t%%:*}" "bearer:$LAB_TOKEN" "{\"price_paise\":${t#*:}}" >/dev/null; expect 200
  done
}

step "lab A (Karnataka) and lab B (Tamil Nadu, no GSTIN) join by invite and are approved; a clinic, its doctor and an EHR app with a webhook receiver join"
join_lab "Money Check Lab A – TEST ONLY" "$LAB_A_PHONE" KA 12.9352 77.6245; LAB_A="$LAB_ID"; LAB_A_TOKEN="$LAB_TOKEN"
join_lab "Money Check Lab B – TEST ONLY" "$LAB_B_PHONE" TN 12.9361 77.6262; LAB_B="$LAB_ID"; LAB_B_TOKEN="$LAB_TOKEN"
call POST /api/v1/public/sign-up none "{\"kind\":\"CLINIC\",\"legal_name\":\"Money Check Clinic – TEST ONLY\",\"channel\":\"SMS\",\"destination\":\"$CLINIC_PHONE\"}"
expect 202
LINK=$(latest_message_text "$CLINIC_PHONE" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$LINK\",\"data\":{\"kind\":\"CLINIC\",\"legal_name\":\"Money Check Clinic – TEST ONLY\",\"address\":{\"line1\":\"9 Test Lane\",\"city\":\"Bengaluru\",\"state\":\"KA\",\"pincode\":\"560034\"},\"doctors\":[{\"full_name\":\"Dr. Money Check\",\"council\":\"SMC-KA\",\"registration_number\":\"KA/MON/$(rnd)\"}],\"admin\":{\"full_name\":\"Dr. Money Check\",\"phone\":\"$CLINIC_PHONE\",\"doctor_index\":0}}}"
expect 200; CLINIC_ID=$(field .member_id)
sign_in "$CLINIC_PHONE"; CLINIC_TOKEN="$SESSION"
approve "$CLINIC_ID" "bearer:$CLINIC_TOKEN" OTHER
call GET /api/v1/members/me/doctors "bearer:$CLINIC_TOKEN"; expect 200; DOCTOR_ID=$(field '.items[0].id')
call POST "/api/v1/admin/members/$CLINIC_ID/evidence" op "{\"kind\":\"HPR_LOOKUP\",\"doctor_id\":\"$DOCTOR_ID\",\"document_name\":\"council-lookup.pdf\",\"content_type\":\"application/pdf\",\"size_bytes\":100}"
expect 201; LOOKUP=$(field .id)
call POST "/api/v1/admin/members/$CLINIC_ID/doctors/$DOCTOR_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Council register checked\",\"evidence_ids\":[\"$LOOKUP\"],\"profile_version\":$(version_of "$CLINIC_ID")}"
expect 200
call POST /api/v1/admin/invites op "{\"kind\":\"APP\",\"legal_name\":\"Money Check EHR – TEST ONLY\",\"channel\":\"SMS\",\"destination\":\"$APP_PHONE\"}"
expect 201; APP_ID=$(field .member_id)
APP_LINK=$(latest_message_text "$APP_PHONE" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$APP_LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$APP_LINK\",\"data\":{\"kind\":\"APP\",\"legal_name\":\"Money Check EHR – TEST ONLY\",\"app_kind\":\"EHR\",\"webhook_url\":\"http://127.0.0.1:$HOOK_PORT/ehr\"}}"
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
call POST /api/v1/members/me/staff-invites "bearer:$LAB_A_TOKEN" "{\"role\":\"LAB_STAFF\",\"full_name\":\"Bench Money Check\",\"phone\":\"$STAFF_PHONE\"}"
expect 201
STAFF_LINK=$(latest_message_text "$STAFF_PHONE" STAFF_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$STAFF_LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$STAFF_LINK\",\"data\":{\"accept\":true}}"; expect 200
sign_in "$STAFF_PHONE"; STAFF_TOKEN="$SESSION"

# ============================================================================================== the lab's GSTIN
step "lab A's admin sets its GSTIN: a valid KA GSTIN → 200; a wrong check character → 422; a Tamil Nadu GSTIN → 422"
call PUT /api/v1/lab/billing/profile "bearer:$LAB_A_TOKEN" "{\"gstin\":\"$LAB_A_GSTIN\"}"; expect 200
[[ "$(field .place_of_supply_state)" == "KA" ]] || fail "place of supply"
call PUT /api/v1/lab/billing/profile "bearer:$LAB_A_TOKEN" '{"gstin":"29ABCDE1234F1ZX"}'; expect 422; [[ "$(code)" == "GSTIN_INVALID" ]] || fail "checksum"
call PUT /api/v1/lab/billing/profile "bearer:$LAB_A_TOKEN" '{"gstin":"33ABCDE1234F1Z7"}'; expect 422
[[ "$(code)" == "GSTIN_STATE_MISMATCH" ]] || fail "state"
[[ "$(owner_sql "SELECT gstin FROM lab_billing_accounts WHERE lab_member_id = '$LAB_A'")" == "$LAB_A_GSTIN" ]] || fail "stored GSTIN"

# ============================================================================================== plans
LIST_BEFORE=$(lab_order); echo "→ list order of lab A and lab B before any plan or invoice: $LIST_BEFORE"
[[ "$LIST_BEFORE" == *","* ]] || fail "both labs must be listed"
step "the operator assigns lab A STANDARD and lab B API from $MONTH (no trial; Idempotency-Key required, a replay is the same assignment); a member key is refused"
PLAN_A="{\"plan\":\"STANDARD\",\"effective_from\":\"$MONTH\",\"trial_until\":null,\"reason\":\"money check\"}"
call POST "/api/v1/admin/billing/labs/$LAB_A/plan" op "$PLAN_A"; expect 422
[[ "$(code)" == "IDEMPOTENCY_KEY_REQUIRED" ]] || fail "plan without a key"
call POST "/api/v1/admin/billing/labs/$LAB_A/plan" op "$PLAN_A" "Idempotency-Key: mc-plan-a-$RUN_ID"
expect 201; [[ "$(field .billing_plan)" == "STANDARD" ]] || fail "plan A"; ASSIGNMENT_A=$(field .assignment_id)
call POST "/api/v1/admin/billing/labs/$LAB_A/plan" op "$PLAN_A" "Idempotency-Key: mc-plan-a-$RUN_ID"
expect 201; [[ "$(field .assignment_id)" == "$ASSIGNMENT_A" ]] || fail "plan replay"
[[ "$(owner_sql "SELECT count(*) FROM lab_plan_assignments WHERE lab_member_id = '$LAB_A'")" == "1" ]] || fail "two plan rows"
call POST "/api/v1/admin/billing/labs/$LAB_B/plan" op "{\"plan\":\"API\",\"effective_from\":\"$MONTH\",\"trial_until\":null,\"reason\":\"money check\"}" "Idempotency-Key: mc-plan-b-$RUN_ID"
expect 201
call POST "/api/v1/admin/billing/labs/$LAB_B/plan" "key:$APP_KEY" "{\"plan\":\"FREE\",\"effective_from\":\"$MONTH\",\"reason\":\"x\"}"; expect 403

# ============================================================================================== orders
step "orders at lab A: O1, O2, O3 from the EHR (API door), O4 from the clinic's dashboard session; O1 fully reported, O2 one test reported and two NOT PERFORMED → both COMPLETED"
place() {  # place AUTH PHONE IDEMPOTENCY [LAB] → ORDER
  call POST /api/v1/orders "$1" "$(order_body "$2" "${4:-$LAB_A}")" "Idempotency-Key: mc-$RUN_ID-$3"
  expect 201; ORDER=$(field .id); [[ "$(field .status)" == "SENT" ]] || fail "not sent"
}
place "keyactor:$APP_KEY" "$P1" 1; O1="$ORDER"
place "keyactor:$APP_KEY" "$P2" 2; O2="$ORDER"
place "keyactor:$APP_KEY" "$P3" 3; O3="$ORDER"
place "bearer:$CLINIC_TOKEN" "$P4" 4; O4="$ORDER"
for o in "$O1" "$O2" "$O3" "$O4"; do at_sample "$o"; done
report "$O1" '["CBC","HBA1C","LIPID"]' "$ALL_VALUES"
[[ "$(status_of "$O1")" == "COMPLETED" ]] || fail "O1"
report "$O2" '["CBC"]' '[{"test_code":"HB","value_quantity":"12.90","unit":"g/dL","flag":"NORMAL"}]'
for t in HBA1C LIPID; do
  call POST "/api/v1/lab/orders/$O2/tests/$t/not-performed" "bearer:$LAB_A_TOKEN" '{"reason":"SAMPLE_UNSUITABLE"}'; expect 200
done
[[ "$(status_of "$O2")" == "COMPLETED" ]] || fail "O2"
echo "→ doors: $(owner_sql "SELECT string_agg(door::text, ',' ORDER BY created_at) FROM orders WHERE id IN ('$O1','$O2','$O3','$O4')")"

step "O3 fully reported → COMPLETED and LEDGERED; then its report is withdrawn and every test marked NOT PERFORMED → CLOSED_NOT_PERFORMED; O4: nothing could be done → CLOSED_NOT_PERFORMED"
report "$O3" '["CBC","HBA1C","LIPID"]' "$ALL_VALUES"; R3="$REPORT_ID"
[[ "$(status_of "$O3")" == "COMPLETED" ]] || fail "O3"
wait_for 60 "SELECT count(*) FROM usage_events WHERE order_id = '$O3' AND usage_type = 'ORDER_COMPLETED'" 1
echo "→ O3's completion is in the ledger"
call POST "/api/v1/lab/orders/$O3/reports/$R3/withdraw" "bearer:$LAB_A_TOKEN" '{"reason":"WRONG_PATIENT"}'; expect 200
for t in CBC HBA1C LIPID; do
  call POST "/api/v1/lab/orders/$O3/tests/$t/not-performed" "bearer:$LAB_A_TOKEN" '{"reason":"SAMPLE_UNSUITABLE"}'; expect 200
done
[[ "$(status_of "$O3")" == "CLOSED_NOT_PERFORMED" ]] || fail "O3 not closed"
for t in CBC HBA1C LIPID; do
  call POST "/api/v1/lab/orders/$O4/tests/$t/not-performed" "bearer:$LAB_A_TOKEN" '{"reason":"SAMPLE_UNSUITABLE"}'; expect 200
done
[[ "$(status_of "$O4")" == "CLOSED_NOT_PERFORMED" ]] || fail "O4 not closed"

step "after the next sweep the ledger holds exactly: ORDER_COMPLETED {O1,O2,O3}, REVERSED {O3}, API_ORDER_RECEIVED {O1,O2,O3}; nothing for O4 or lab B; all in $MONTH"
wait_for 60 "SELECT count(*) FROM usage_events WHERE order_id = '$O3' AND usage_type = 'ORDER_COMPLETED_REVERSED'" 1
LEDGER=$(owner_sql "SELECT string_agg(o.n || ':' || u.usage_type || ':' || to_char(u.billing_month, 'YYYY-MM') || ':' || u.late, ' ' ORDER BY o.n, u.usage_type::text) FROM usage_events u JOIN (VALUES ('$O1'::uuid, 'O1'), ('$O2'::uuid, 'O2'), ('$O3'::uuid, 'O3'), ('$O4'::uuid, 'O4')) o(id, n) ON o.id = u.order_id")
echo "→ ledger: $LEDGER"
EXPECTED="O1:API_ORDER_RECEIVED:$MONTH:false O1:ORDER_COMPLETED:$MONTH:false O2:API_ORDER_RECEIVED:$MONTH:false O2:ORDER_COMPLETED:$MONTH:false O3:API_ORDER_RECEIVED:$MONTH:false O3:ORDER_COMPLETED:$MONTH:false O3:ORDER_COMPLETED_REVERSED:$MONTH:false"
[[ "$LEDGER" == "$EXPECTED" ]] || fail "ledger"
[[ "$(owner_sql "SELECT count(*) FROM usage_events WHERE lab_member_id = '$LAB_B'")" == "0" ]] || fail "lab B has ledger rows"
[[ "$(owner_sql "SELECT count(*) FROM usage_events WHERE lab_member_id <> '$LAB_A' AND order_id IN ('$O1','$O2','$O3','$O4')")" == "0" ]] || fail "rows for another lab"

step "lab A reads its own usage for $MONTH: the counts match the ledger"
call GET "/api/v1/lab/billing/usage?month=$MONTH" "bearer:$LAB_A_TOKEN"; expect 200
COUNTS=$(field '.usage_counts | "\(.ORDER_COMPLETED)|\(.ORDER_COMPLETED_REVERSED)|\(.API_ORDER_RECEIVED)|\(.REPORT_PUBLISHED_TO_ABHA)"')
echo "→ usage_counts: $COUNTS"; [[ "$COUNTS" == "3|1|3|0" ]] || fail "usage counts"

step "refusals: lab A's LAB_STAFF session → 403; the clinic's session and the EHR's key → 403 LAB_ONLY"
call GET /api/v1/lab/billing/summary "bearer:$STAFF_TOKEN"; expect 403; [[ "$(code)" == "ROLE_NOT_ALLOWED" ]] || fail "staff"
call GET /api/v1/lab/billing/summary "bearer:$CLINIC_TOKEN"; expect 403; [[ "$(code)" == "LAB_ONLY" ]] || fail "clinic"
call GET /api/v1/lab/billing/summary "key:$APP_KEY"; expect 403; [[ "$(code)" == "LAB_ONLY" ]] || fail "EHR"

# ============================================================================================== statements
step "statements from the command line (open month allowed in local): lab A a TAX_INVOICE with CGST+SGST, lab B a TAX_INVOICE with IGST; one gapless series"
cli billing-issue-statements --through "$MONTH" --actor "$ACTOR" --lab "$LAB_A" --allow-open-month | tee "$WORK/issue-a" | sed 's/^/→ /'
cli billing-issue-statements --through "$MONTH" --actor "$ACTOR" --lab "$LAB_B" --allow-open-month | tee "$WORK/issue-b" | sed 's/^/→ /'
SA=$(awk -F'\t' -v m="$MONTH" '$2 == m && $3 == "issued" {print $4}' "$WORK/issue-a"); [[ -n "$SA" ]] || fail "lab A not issued"
SB=$(awk -F'\t' -v m="$MONTH" '$2 == m && $3 == "issued" {print $4}' "$WORK/issue-b"); [[ -n "$SB" ]] || fail "lab B not issued"
call GET "/api/v1/admin/billing/statements/$SA" op; expect 200; STATEMENT_A="$BODY"
LINES=$(field '[.lines[] | "\(.item):\(.quantity)x\(.unit_paise)"] | join(" ")')
echo "→ lab A lines: $LINES"
[[ "$LINES" == "PLAN_MONTHLY:1x99900 ORDER_COMPLETED:2x1000 ORDER_COMPLETED_NOT_BILLABLE:1x0 REPORT_PUBLISHED_TO_ABHA:0x0 API_ORDER_RECEIVED:3x0" ]] || fail "lab A lines"
TOTALS=$(field '"\(.document_kind)|\(.taxable_paise)|\(.cgst_paise)|\(.sgst_paise)|\(.igst_paise)|\(.total_paise)|\(.place_of_supply_state)"')
echo "→ lab A: $TOTALS"; [[ "$TOTALS" == "TAX_INVOICE|101900|9171|9171|0|120242|KA" ]] || fail "lab A totals"
DUE_OK=$(owner_sql "SELECT due_on = issued_on + 15 FROM statements WHERE id = '$SA'"); [[ "$DUE_OK" == "t" ]] || fail "due date"
INV_A=$(field .invoice_no)
[[ "$(field '"\(.place_of_supply_code)|\(.reverse_charge)"')" == "29|false" ]] || fail "state code / reverse charge"
call GET "/api/v1/admin/billing/statements/$SB" op; expect 200
TOTALS_B=$(field '"\(.document_kind)|\(.taxable_paise)|\(.igst_paise)|\(.cgst_paise)|\(.total_paise)|\(.place_of_supply_state)|\(.recipient.gstin)"')
echo "→ lab B: $TOTALS_B"; [[ "$TOTALS_B" == "TAX_INVOICE|199900|35982|0|235882|TN|null" ]] || fail "lab B totals"
INV_B=$(field .invoice_no); echo "→ invoice numbers: A $INV_A, B $INV_B"
[[ "$INV_A" =~ ^NW/[0-9]{4}/([0-9]{5})$ ]] || fail "invoice number shape"; NA=$((10#${BASH_REMATCH[1]}))
[[ "$INV_B" =~ ^NW/[0-9]{4}/([0-9]{5})$ ]] || fail "invoice number shape"; NB=$((10#${BASH_REMATCH[1]}))
[[ "$NB" == "$((NA + 1))" ]] || fail "B's number is not A's + 1"
[[ "$(owner_sql "SELECT count(*) FROM statement_usage WHERE statement_id = '$SA'")" == "7" ]] || fail "statement usage rows"

step "the database refuses the service role a new line on lab A's issued invoice (review round 1, K-4)"
echo "\$ psql (network_app) -c \"INSERT INTO statement_lines (...) VALUES ('<lab A invoice>', 9, 'ORDER_COMPLETED', 'x', 50, 10000, 500000)\""
ROLE_AND_ERROR=$( { pg "$APP_URL" -tA -c "SELECT current_user"; pg "$APP_URL" -tA -v ON_ERROR_STOP=1 -c "INSERT INTO statement_lines (statement_id, line_no, item, description, quantity, unit_paise, amount_paise) VALUES ('$SA', 9, 'ORDER_COMPLETED', 'x', 50, 10000, 500000)"; } 2>&1 )
echo "→ $(tr '\n' ' ' <<<"$ROLE_AND_ERROR" | cut -c1-200)"
grep -q "^network_app" <<<"$ROLE_AND_ERROR" || fail "not the service role"
grep -q "only in the transaction that issues it" <<<"$ROLE_AND_ERROR" || fail "the line was not refused"
[[ "$(owner_sql "SELECT count(*) FROM statement_lines WHERE statement_id = '$SA'")" == "5" ]] || fail "a line was added"

step "issuing again: already issued, the same ids and numbers; no new audit rows"
AUDITS=$(owner_sql "SELECT count(*) FROM audit_events WHERE action = 'billing.statement_issued'")
cli billing-issue-statements --through "$MONTH" --actor "$ACTOR" --lab "$LAB_A" --allow-open-month | tee "$WORK/again-a" | sed 's/^/→ /'
cli billing-issue-statements --through "$MONTH" --actor "$ACTOR" --lab "$LAB_B" --allow-open-month | sed 's/^/→ /'
[[ "$(awk -F'\t' '{print $3 "|" $4}' "$WORK/again-a")" == "already_issued|$SA" ]] || fail "not idempotent"
[[ "$(owner_sql "SELECT count(*) FROM audit_events WHERE action = 'billing.statement_issued'")" == "$AUDITS" ]] || fail "audit rows added"

step "O5 (EHR, lab A) completed after the statement: its ledger row goes to $NEXT_MONTH, marked late"
place "keyactor:$APP_KEY" "$P5" 5; O5="$ORDER"; at_sample "$O5"
report "$O5" '["CBC","HBA1C","LIPID"]' "$ALL_VALUES"
wait_for 60 "SELECT count(*) FROM usage_events WHERE order_id = '$O5' AND usage_type = 'ORDER_COMPLETED'" 1
LATE=$(owner_sql "SELECT to_char(billing_month, 'YYYY-MM') || '|' || late FROM usage_events WHERE order_id = '$O5' AND usage_type = 'ORDER_COMPLETED'")
echo "→ O5: $LATE"; [[ "$LATE" == "$NEXT_MONTH|true" ]] || fail "late row"

step "lab A reads its own statement: it equals the stored one; the 'statement ready' text reached lab A's phone with the amount"
call GET "/api/v1/lab/billing/statements/$SA" "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(jq -S . <<<"$BODY")" == "$(jq -S . <<<"$STATEMENT_A")" ]] || fail "the lab's statement differs from the operator's"
STORED=$(owner_sql "SELECT supplier_gstin || '|' || recipient_gstin || '|' || recipient_state || '|' || cgst_rate_bp || '|' || sgst_rate_bp || '|' || sac_code FROM statements WHERE id = '$SA'")
[[ "$STORED" == "29AAACN1234Q1Z6|$LAB_A_GSTIN|KA|900|900|998319" ]] || fail "stored snapshot"
[[ "$(field .recipient.address)" == *"$LAB_STREET"* && "$(field .supplier.name)" == "Order Network – TEST ONLY" ]] || fail "parties"
TEXT=$(latest_message_text "$LAB_A_PHONE" BILLING_STATEMENT_ISSUED); echo "→ text: $TEXT"
grep -q "₹1,202.42" <<<"$TEXT" || fail "the amount is not in the text"
# review round 3 (spec M-7): the support contact is named; never an API
grep -q "080 4000 1234 or billing@example.org" <<<"$TEXT" && ! grep -q "API" <<<"$TEXT" || fail "the text's contact"

# ============================================================================================== payments and dues
step "the operator records UPI ₹1,202.42 with a reference → 201; the same again → 200 (same id); the same reference with another amount → 409"
PAY="{\"amount_paise\":120242,\"method\":\"UPI\",\"reference\":\"$PAY_REF\",\"received_on\":\"$(owner_sql "SELECT issued_on FROM statements WHERE id = '$SA'")\"}"
call POST "/api/v1/admin/billing/labs/$LAB_A/payments" op "$PAY"; expect 201; PAYMENT=$(field .payment_id)
call POST "/api/v1/admin/billing/labs/$LAB_A/payments" op "$PAY"; expect 200; [[ "$(field .payment_id)" == "$PAYMENT" ]] || fail "replay"
call POST "/api/v1/admin/billing/labs/$LAB_A/payments" op "${PAY/120242/120241}"; expect 409
[[ "$(code)" == "PAYMENT_REFERENCE_CONFLICT" ]] || fail "conflict"
[[ "$(owner_sql "SELECT count(*) FROM payments WHERE provider_ref = '$PAY_REF'")" == "1" ]] || fail "payment rows"

step "summaries: lab A balance 0, CLEAR; lab B ₹2,358.82, DUE"
call GET /api/v1/lab/billing/summary "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(field '"\(.balance_paise)|\(.billing_stage)|\(.billing_plan)"')" == "0|CLEAR|STANDARD" ]] || fail "lab A summary"
call GET /api/v1/lab/billing/summary "bearer:$LAB_B_TOKEN"; expect 200
[[ "$(field '"\(.balance_paise)|\(.billing_stage)|\(.billing_plan)"')" == "235882|DUE|API" ]] || fail "lab B summary"

step "the payment bounced: reversed as a new row (Idempotency-Key) → lab A owes ₹1,202.42 again"
call POST "/api/v1/admin/billing/payments/$PAYMENT/reverse" op '{"reason":"BOUNCED"}' "Idempotency-Key: mc-rev-$RUN_ID"
expect 201; [[ "$(field .payment_kind)" == "REVERSAL" ]] || fail "reversal"
call GET "/api/v1/admin/billing/labs/$LAB_A/summary" op; expect 200
[[ "$(field .balance_paise)" == "120242" ]] || fail "balance after the reversal"
[[ "$(owner_sql "SELECT kind || ':' || amount_paise FROM payments WHERE id = '$PAYMENT'")" == "PAYMENT:120242" ]] || fail "the original changed"

step "the operator waives ₹20 of lab A's invoice (Idempotency-Key) → a credit note of ₹19.98 (CGST = SGST); balance ₹1,182.44; the same key again → the same note"
call POST "/api/v1/admin/billing/statements/$SA/waive" op '{"amount_paise":2000,"reason":"GOODWILL"}' "Idempotency-Key: mc-waive-$RUN_ID"
expect 201; NOTE=$(field .credit_note_no)
# review round 1 (data M-1): CGST = SGST on the same taxable value — the largest such note within ₹20.00 is ₹19.98
[[ "$NOTE" =~ ^NWC/[0-9]{4}/[0-9]{5}$ && "$(field .total_paise)" == "1998" ]] || fail "credit note"
[[ "$(field '"\(.taxable_paise)|\(.cgst_paise)|\(.sgst_paise)|\(.igst_paise)"')" == "1694|152|152|0" ]] || fail "credit note parts"
call POST "/api/v1/admin/billing/statements/$SA/waive" op '{"amount_paise":2000,"reason":"GOODWILL"}' "Idempotency-Key: mc-waive-$RUN_ID"
expect 201; [[ "$(field .credit_note_no)" == "$NOTE" ]] || fail "not the same note"
call GET /api/v1/lab/billing/summary "bearer:$LAB_A_TOKEN"; expect 200; [[ "$(field .balance_paise)" == "118244" ]] || fail "balance"
call GET "/api/v1/lab/billing/statements/$SA" "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(field '.credit_notes[0] | "\(.taxable_paise)|\(.cgst_paise)|\(.sgst_paise)"')" == "1694|152|152" ]] || fail "the lab sees the note's tax"

step "the bounced reference re-presented: a NEW payment (201), the same again → 200 (that id); lab A CLEAR (review round 1, K-7)"
REPAY="{\"amount_paise\":118244,\"method\":\"UPI\",\"reference\":\"$PAY_REF\",\"received_on\":\"$(owner_sql "SELECT issued_on FROM statements WHERE id = '$SA'")\"}"
call POST "/api/v1/admin/billing/labs/$LAB_A/payments" op "$REPAY"; expect 201; REPAID=$(field .payment_id)
[[ "$REPAID" != "$PAYMENT" ]] || fail "the reversed payment was returned"
call POST "/api/v1/admin/billing/labs/$LAB_A/payments" op "$REPAY"; expect 200; [[ "$(field .payment_id)" == "$REPAID" ]] || fail "replay"
[[ "$(owner_sql "SELECT string_agg(kind || ':' || occurrence, ',' ORDER BY recorded_at) FROM payments WHERE provider_ref = '$PAY_REF'")" == "PAYMENT:1,REVERSAL:1,PAYMENT:2" ]] || fail "payment rows"
call GET /api/v1/lab/billing/summary "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(field '"\(.balance_paise)|\(.billing_stage)"')" == "0|CLEAR" ]] || fail "lab A not clear"
call GET /api/v1/lab/billing/payments "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(field '[.items[] | select(.payment_kind == "REVERSAL") | "\(.reversal_reason)|\(.reverses_payment_id)"] | join(",")')" == "BOUNCED|$PAYMENT" ]] || fail "the lab sees the reversal's reason"

step "each lab sees only its own billing: lab B's statements, payments and usage hold nothing of lab A's; lab A's invoice → 404 for lab B (review round 1, K-2)"
call GET /api/v1/lab/billing/statements "bearer:$LAB_B_TOKEN"; expect 200
[[ "$(field '[.items[].statement_id] | join(",")')" == "$SB" ]] || fail "lab B's statements"
call GET /api/v1/lab/billing/payments "bearer:$LAB_B_TOKEN"; expect 200
[[ "$(field '.items | length')" == "0" ]] || fail "lab B sees payments"; grep -qF "$PAY_REF" <<<"$BODY" && fail "lab A's reference"
call GET "/api/v1/lab/billing/usage?month=$MONTH" "bearer:$LAB_B_TOKEN"; expect 200
for o in "$O1" "$O2" "$O3" "$O4" "$O5"; do grep -qF "$o" <<<"$BODY" && fail "lab A's order in lab B's usage"; done
call GET "/api/v1/lab/billing/statements/$SA" "bearer:$LAB_B_TOKEN"; expect 404
[[ "$(code)" == "STATEMENT_NOT_FOUND" ]] || fail "lab B read lab A's invoice"
echo "→ none of lab A's ids, references or orders"

step "suspending lab B for NON_PAYMENT is refused: switched off (P7-19)"
call POST "/api/v1/admin/members/$LAB_B/suspend" op '{"reason":"NON_PAYMENT"}'; expect 422
[[ "$(code)" == "NON_PAYMENT_SUSPENSION_OFF" ]] || fail "suspension"
[[ "$(owner_sql "SELECT suspended_at IS NULL FROM members WHERE id = '$LAB_B'")" == "t" ]] || fail "lab B was suspended"

# ============================================================================================== neutrality
step "money moves nothing: the same list order as before any plan or invoice; lab B (owing ₹2,358.82) still gets a new order; no billing field in the clinic's or patient's views or the EHR's webhooks"
LIST_AFTER=$(lab_order); echo "→ list order now: $LIST_AFTER"
[[ "$LIST_AFTER" == "$LIST_BEFORE" ]] || fail "the list order changed"
place "bearer:$CLINIC_TOKEN" "$P6" 6 "$LAB_B"; echo "→ new order to lab B: SENT"
call GET "/api/v1/orders/$O1" "bearer:$CLINIC_TOKEN"; expect 200
LEAK=$(jq --argjson k "$BILLING_KEYS" '[paths | .[-1] | select(type == "string")] | map(select(. as $x | $k | index($x))) | length' <<<"$BODY")
[[ "$LEAK" == "0" ]] || fail "billing keys in the clinic's order detail"
open_order "$P1" RESULT_READY
call GET /api/v1/patient/order/results "patient:$PATIENT_TOKEN"; expect 200
LEAK=$(jq --argjson k "$BILLING_KEYS" '[paths | .[-1] | select(type == "string")] | map(select(. as $x | $k | index($x))) | length' <<<"$BODY")
[[ "$LEAK" == "0" ]] || fail "billing keys on the patient's page"
STORED_KEYS=$(owner_sql "SELECT count(*) FROM webhook_deliveries w, jsonb_object_keys(w.payload) k WHERE w.member_id = '$APP_ID' AND k = ANY(ARRAY(SELECT jsonb_array_elements_text('$BILLING_KEYS'::jsonb)))")
echo "→ billing keys in the EHR's stored webhook payloads: $STORED_KEYS"; [[ "$STORED_KEYS" == "0" ]] || fail "webhook leak"
grep -qF "$INV_A" "$HOOKS" && fail "an invoice number reached a webhook"
echo "→ none"

# ============================================================================================== review round 2
step "lab B pays by UPI with a bare 12-digit reference as the bank shows it (Aadhaar-checksum-valid) → 201; an ABHA-shaped reference → 422 (review round 2, L-6 / security M-2)"
SB_ON=$(owner_sql "SELECT issued_on FROM statements WHERE id = '$SB'")
call POST "/api/v1/admin/billing/labs/$LAB_B/payments" op "{\"amount_paise\":215882,\"method\":\"UPI\",\"reference\":\"412345678902\",\"received_on\":\"$SB_ON\"}"
expect 201
call POST "/api/v1/admin/billing/labs/$LAB_B/payments" op "{\"amount_paise\":100,\"method\":\"UPI\",\"reference\":\"12-3456-7890-1234\",\"received_on\":\"$SB_ON\"}"
expect 422; [[ "$(code)" == "IDENTIFIER_IN_TEXT" ]] || fail "an ABHA-shaped reference was accepted"
call GET /api/v1/lab/billing/summary "bearer:$LAB_B_TOKEN"; expect 200
[[ "$(field .balance_paise)" == "20000" ]] || fail "lab B should owe ₹200.00"

step "the operator waives EXACTLY what lab B still owes (₹200.00) → a note of exactly ₹200.00; lab B owes ₹0, CLEAR (review round 2, L-3)"
call POST "/api/v1/admin/billing/statements/$SB/waive" op '{"amount_paise":20000,"reason":"GOODWILL"}' "Idempotency-Key: mc-l3-$RUN_ID"
expect 201
[[ "$(field '"\(.total_paise)|\(.taxable_paise + .cgst_paise + .sgst_paise + .igst_paise + .round_off_paise)"')" == "20000|20000" ]] || fail "the note does not close the debt"
call GET /api/v1/lab/billing/summary "bearer:$LAB_B_TOKEN"; expect 200
[[ "$(field '"\(.balance_paise)|\(.billing_stage)"')" == "0|CLEAR" ]] || fail "lab B still owes"

step "lab B suspended for COMPLAINT → 200; NON_PAYMENT afterwards → 409 ALREADY_SUSPENDED naming COMPLAINT, the reason unchanged; lifted → 200 (review round 2, L-1)"
call POST "/api/v1/admin/members/$LAB_B/suspend" op '{"reason":"COMPLAINT"}'; expect 200
call POST "/api/v1/admin/members/$LAB_B/suspend" op '{"reason":"NON_PAYMENT"}'; expect 409
[[ "$(code)" == "ALREADY_SUSPENDED" ]] || fail "not ALREADY_SUSPENDED"; grep -q "COMPLAINT" <<<"$(field .detail.message)" || fail "the reason is not named"
[[ "$(owner_sql "SELECT suspension_reason FROM members WHERE id = '$LAB_B'")" == "COMPLAINT" ]] || fail "the reason changed"
call POST "/api/v1/admin/members/$LAB_B/unsuspend" op; expect 200
echo "→ a safety suspension is never replaced by the money reason (NON_PAYMENT → COMPLAINT needs a lab past grace: suite only)"

# ============================================================================================== review round 3
step "the issue run reports a lab whose billing starts later; a WAIVER credit note written by SQL as the service role is refused (review round 3, security M-1 / N-5)"
PREV_MONTH=$(owner_sql "SELECT to_char(india_month(now()) - interval '1 month', 'YYYY-MM')")
cli billing-issue-statements --through "$PREV_MONTH" --actor "$ACTOR" --lab "$LAB_A" | tee "$WORK/skip" | sed 's/^/→ /'
grep -q "^$LAB_A	$MONTH	skipped BILLING_STARTS_LATER" "$WORK/skip" || fail "the skipped lab was not reported"
FY=$(owner_sql "SELECT financial_year FROM statements WHERE id = '$SA'")
echo "\$ psql (network_app): move the NWC counter, then INSERT a WAIVER credit note for lab A's whole invoice"
FORGED=$( { pg "$APP_URL" -tA -c "SELECT current_user"; pg "$APP_URL" -tA -v ON_ERROR_STOP=1 -c "BEGIN; INSERT INTO document_counters (series, financial_year, next_no, kind) VALUES ('NWC', '$FY', 1, 'CREDIT_NOTE') ON CONFLICT DO NOTHING; UPDATE document_counters SET next_no = next_no + 1 WHERE series = 'NWC' AND financial_year = '$FY'; INSERT INTO credit_notes (credit_note_no, financial_year, lab_member_id, kind, against_statement_id, waiver_reason, place_of_supply, taxable_paise, cgst_rate_bp, cgst_paise, sgst_rate_bp, sgst_paise, igst_rate_bp, igst_paise, total_paise, issued_on, issued_by_actor_type, issued_by) SELECT series || '/' || substr(financial_year, 3, 2) || substr(financial_year, 6, 2) || '/' || lpad((next_no - 1)::text, 5, '0'), '$FY', '$LAB_A', 'WAIVER', '$SA', 'GOODWILL', 'KA', 100, 0, 0, 0, 0, 0, 0, 100, now()::date, 'CLI', 'ops:x' FROM document_counters WHERE series = 'NWC' AND financial_year = '$FY'; ROLLBACK;"; } 2>&1 )
echo "→ $(tr '\n' ' ' <<<"$FORGED" | cut -c1-220)"
grep -q "^network_app" <<<"$FORGED" && grep -q "only by the waiver or issue path" <<<"$FORGED" || fail "the forged credit note was not refused"

step "one bank transfer is one payment: a 2029 UPI reference starting 91 → 201; the same transfer as a BANK_TRANSFER typed with dashes → 200, the same id; a mobile-shaped ₹9.9-crore amount → 201 (reversed); above ₹100 crore → 422 (review round 3, N-4 / spec M-6 / security M-2)"
RRN="916014$(rnd)$(rnd | cut -c1-2)"; remember "$RRN"
call POST "/api/v1/admin/billing/labs/$LAB_B/payments" op "{\"amount_paise\":100,\"method\":\"UPI\",\"reference\":\"$RRN\",\"received_on\":\"$SB_ON\"}"
expect 201; RRN_PAY=$(field .payment_id)
call POST "/api/v1/admin/billing/labs/$LAB_B/payments" op "{\"amount_paise\":100,\"method\":\"BANK_TRANSFER\",\"reference\":\"${RRN:0:4}-${RRN:4:4}-${RRN:8:4}\",\"received_on\":\"$SB_ON\"}"
expect 200; [[ "$(field .payment_id)" == "$RRN_PAY" ]] || fail "a second payment for one transfer"
[[ "$(owner_sql "SELECT count(*) FROM payments WHERE lab_member_id = '$LAB_B' AND ref_normalised = '$RRN'")" == "1" ]] || fail "rows"
call POST "/api/v1/admin/billing/payments/$RRN_PAY/reverse" op '{"reason":"ENTERED_IN_ERROR"}' "Idempotency-Key: mc-rrn-$RUN_ID"; expect 201
BIG_REF="NEFT-BIG-$RUN_ID"; remember "$BIG_REF"
call POST "/api/v1/admin/billing/labs/$LAB_B/payments" op "{\"amount_paise\":9876543210,\"method\":\"BANK_TRANSFER\",\"reference\":\"$BIG_REF\",\"received_on\":\"$SB_ON\"}"
expect 201; BIG=$(field .payment_id)
call POST "/api/v1/admin/billing/payments/$BIG/reverse" op '{"reason":"ENTERED_IN_ERROR"}' "Idempotency-Key: mc-big-$RUN_ID"; expect 201
call POST "/api/v1/admin/billing/labs/$LAB_B/payments" op "{\"amount_paise\":100000000001,\"method\":\"UPI\",\"reference\":\"NEFT-HUGE-$RUN_ID\",\"received_on\":\"$SB_ON\"}"
expect 422
call GET /api/v1/lab/billing/summary "bearer:$LAB_B_TOKEN"; expect 200
[[ "$(field '"\(.balance_paise)|\(.billing_stage)"')" == "0|CLEAR" ]] || fail "lab B's balance moved"

step "TDS awaited: year 2099-00 → 422; more than lab A owes → 422; a real hold → 201, listed, in both summaries and the dues list; cancelled by an audited cancel row → the hold is gone (review round 3, N-3)"
call POST "/api/v1/admin/billing/payments/$REPAID/reverse" op '{"reason":"ENTERED_IN_ERROR"}' "Idempotency-Key: mc-tds-rev-$RUN_ID"
expect 201                                                   # lab A owes ₹1,182.44 again
TODAY=$(owner_sql "SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date")
TDS_FY=$(owner_sql "SELECT CASE WHEN extract(month FROM DATE '$TODAY') >= 4 THEN extract(year FROM DATE '$TODAY')::int ELSE extract(year FROM DATE '$TODAY')::int - 1 END || '-' || lpad(((CASE WHEN extract(month FROM DATE '$TODAY') >= 4 THEN extract(year FROM DATE '$TODAY')::int ELSE extract(year FROM DATE '$TODAY')::int - 1 END + 1) % 100)::text, 2, '0')")
TDS_Q=$(owner_sql "SELECT CASE WHEN extract(month FROM DATE '$TODAY') BETWEEN 4 AND 6 THEN 1 WHEN extract(month FROM DATE '$TODAY') BETWEEN 7 AND 9 THEN 2 WHEN extract(month FROM DATE '$TODAY') BETWEEN 10 AND 12 THEN 3 ELSE 4 END")
TDS_URL="/api/v1/admin/billing/labs/$LAB_A/tds-awaited"
call POST "$TDS_URL" op '{"amount_paise":2405,"financial_year":"2099-00","quarter":4}' "Idempotency-Key: mc-tds1-$RUN_ID"
expect 422; [[ "$(code)" == "FINANCIAL_YEAR_NOT_ALLOWED" ]] || fail "2099-00"
call POST "$TDS_URL" op "{\"amount_paise\":118245,\"financial_year\":\"$TDS_FY\",\"quarter\":$TDS_Q}" "Idempotency-Key: mc-tds2-$RUN_ID"
expect 422; [[ "$(code)" == "TDS_AMOUNT_TOO_LARGE" ]] || fail "more than owed"
call POST "$TDS_URL" op "{\"amount_paise\":2405,\"financial_year\":\"$TDS_FY\",\"quarter\":$TDS_Q}" "Idempotency-Key: mc-tds3-$RUN_ID"
expect 201; HOLD=$(field .tds_awaited_id); UNTIL=$(field .held_until)
call GET "$TDS_URL" op; expect 200
[[ "$(field '.items[0] | "\(.tds_awaited_id)|\(.tds_held_paise)|\(.cancelled)"')" == "$HOLD|2405|false" ]] || fail "the list"
call GET /api/v1/lab/billing/summary "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(field '"\(.tds_held_paise)|\(.tds_held_until)"')" == "2405|$UNTIL" ]] || fail "the lab's summary"
call GET "/api/v1/admin/billing/labs/$LAB_A/summary" op; expect 200
[[ "$(field '"\(.tds_held_paise)|\(.tds_held_until)"')" == "2405|$UNTIL" ]] || fail "the operator's summary"
call GET /api/v1/admin/billing/dues op; expect 200
[[ "$(field ".items[] | select(.lab_id == \"$LAB_A\") | \"\\(.tds_held_paise)|\\(.billing_stage_note)\"")" == "2405|TDS_AWAITED" ]] || fail "the dues list"
call POST "/api/v1/admin/billing/tds-awaited/$HOLD/cancel" op "" "Idempotency-Key: mc-tds4-$RUN_ID"
expect 201; [[ "$(field .cancelled)" == "true" ]] || fail "not cancelled"
call POST "/api/v1/admin/billing/tds-awaited/$HOLD/cancel" op "" "Idempotency-Key: mc-tds5-$RUN_ID"
expect 409; [[ "$(code)" == "TDS_AWAITED_ALREADY_CANCELLED" ]] || fail "cancelled twice"
call GET /api/v1/lab/billing/summary "bearer:$LAB_A_TOKEN"; expect 200; [[ "$(field .tds_held_paise)" == "0" ]] || fail "still held"
[[ "$(owner_sql "SELECT count(*) || '|' || count(cancels_id) FROM tds_awaited WHERE lab_member_id = '$LAB_A'")" == "2|1" ]] || fail "rows"
[[ "$(owner_sql "SELECT detail ->> 'tds_awaited_id' FROM audit_events WHERE action = 'billing.tds_awaited_cancelled' AND member_id = '$LAB_A'")" == "$HOLD" ]] || fail "audit"
call POST "/api/v1/admin/billing/labs/$LAB_A/payments" op "$REPAY"; expect 201          # presented a third time: CLEAR again
call GET /api/v1/lab/billing/summary "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(field '"\(.balance_paise)|\(.billing_stage)"')" == "0|CLEAR" ]] || fail "lab A not clear"

step "one safety reason replaces another, recorded; lifting it records the stage and the money owed (review round 3, security M-5 / spec M-4)"
call POST "/api/v1/admin/members/$LAB_B/suspend" op '{"reason":"OPERATOR_REVIEW"}'; expect 200
call POST "/api/v1/admin/members/$LAB_B/suspend" op '{"reason":"COMPLAINT"}'; expect 200
[[ "$(owner_sql "SELECT suspension_reason FROM members WHERE id = '$LAB_B'")" == "COMPLAINT" ]] || fail "the reason did not change"
[[ "$(owner_sql "SELECT detail::text FROM audit_events WHERE action = 'member.suspension_reason_changed' AND member_id = '$LAB_B' ORDER BY occurred_at DESC LIMIT 1")" == '{"reason": "COMPLAINT", "from_reason": "OPERATOR_REVIEW", "billing_stage": "CLEAR"}' ]] || fail "the change audit"
call POST "/api/v1/admin/members/$LAB_B/unsuspend" op; expect 200
[[ "$(owner_sql "SELECT detail::text FROM audit_events WHERE action = 'member.unsuspended' AND member_id = '$LAB_B' ORDER BY occurred_at DESC LIMIT 1")" == '{"unpaid_paise": 0, "billing_stage": "CLEAR", "lifted_reason": "COMPLAINT"}' ]] || fail "the lifting audit"

step "the DHIS report (Corrigendum 7, review round 1 K-5): $MONTH and 2026-10 ended — counts only, amounts null; 2026-06 inside the window; the network's conditions listed"
cli dhis-report --month "$MONTH" | tee "$WORK/dhis" | sed 's/^/→ /'
grep -q "^scheme_active	false	note	SCHEME_PERIOD_ENDED" "$WORK/dhis" && grep -q "^network_amount_paise	null" "$WORK/dhis" || fail "DHIS"
grep -q "^network_conditions	WASA_SECURITY_AUDIT,ABDM_V3_COMPLIANCE" "$WORK/dhis" || fail "DHIS conditions"
cli dhis-report --month 2026-10 | grep -q "^scheme_active	false	note	SCHEME_PERIOD_ENDED" || fail "October 2026"
cli dhis-report --month 2026-06 | tee "$WORK/dhis-june" | sed 's/^/→ /'
grep -q "^scheme_active	true	note	-" "$WORK/dhis-june" && grep -q "^network_amount_paise	0" "$WORK/dhis-june" || fail "June 2026"
# review round 2 (spec M-6): April–June 2026 at the Category 2 rate (the network was not ABDM v3 compliant then); June
# 2026 is more than 3 months before this month, so past the claim window
grep -q "^rate_category	CATEGORY_2" "$WORK/dhis-june" && grep -q "^past_claim_window	true" "$WORK/dhis-june" || fail "June 2026 rate / window"
# review round 3 (spec M-3): from July 2026, while the network is not ABDM v3 compliant (no DHIS_NETWORK_V3_COMPLIANT_FROM),
# nothing is payable: ₹0 with the reason
cli dhis-report --month 2026-07 | tee "$WORK/dhis-july" | sed 's/^/→ /'
grep -q "^scheme_active	true	note	NETWORK_NOT_V3_COMPLIANT" "$WORK/dhis-july" && grep -q "^network_amount_paise	0" "$WORK/dhis-july" \
  && grep -q "^rate_category	NONE" "$WORK/dhis-july" || fail "July 2026 while not v3 compliant"

# ============================================================================================== webhook replay
step "webhook replay: the EHR's receiver refuses (400) → the delivery FAILS after 3 attempts → the EHR replays it → delivered, signed"
touch "$HOOKS.refuse"
place "keyactor:$APP_KEY" "$P7" 7; O7="$ORDER"
DELIVERY=$(owner_sql "SELECT id FROM webhook_deliveries WHERE member_id = '$APP_ID' AND order_id = '$O7'")
wait_for 240 "SELECT status || '|' || attempts || '|' || coalesce(last_status_code, 0) FROM webhook_deliveries WHERE id = '$DELIVERY'" "FAILED|3|400"
echo "→ FAILED after 3 refusals"
rm -f "$HOOKS.refuse"
call POST /api/v1/members/me/webhook-deliveries/replay-failed "key:$APP_KEY"; expect 200
[[ "$(field .replayed)" -ge 1 ]] || fail "nothing replayed"
wait_for 60 "SELECT status || '|' || replay_count FROM webhook_deliveries WHERE id = '$DELIVERY'" "DELIVERED|1"
VERIFY=$(WEBHOOK_SECRET="$APP_SECRET" python3 "$ROOT/scripts/verify/webhook_receiver.py" --verify "$HOOKS" /ehr) || fail "a webhook did not verify"
echo "→ $(head -1 <<<"$VERIFY")"
[[ "$(owner_sql "SELECT count(*) FROM audit_events WHERE action = 'webhook.delivery_replayed' AND member_id = '$APP_ID'")" == "1" ]] || fail "replay audit"

# ============================================================================================== leaks
step "no GSTIN, payment reference, lab street, patient name, phone, OTP, link or key in audit details, outbox payloads, webhook payloads or idempotency answers"
HITS=0
while IFS= read -r secret; do
  [[ -z "$secret" || ${#secret} -le 3 ]] && continue
  [[ ${#secret} -eq 6 && "$secret" =~ ^[0-9]+$ ]] && continue   # OTPs are stored nowhere (HMAC only)
  for q in "SELECT detail::text FROM audit_events" "SELECT payload::text FROM outbox_events" \
           "SELECT payload::text FROM webhook_deliveries" "SELECT coalesce(response_body::text, '') FROM idempotency_keys"; do
    n=$(printf "SELECT count(*) FROM (%s) x(v) WHERE strpos(v, '%s') > 0;" "$q" "${secret//\'/\'\'}" | pg "$OWNER_URL" -tA -v ON_ERROR_STOP=1)
    # The operator's own stored answer to its payment reversal holds the reference it typed (an idempotent replay must
    # return the same answer); that table is the operator's, never shown to a member.
    # (round 3: the reversals of lab B's RRN and ₹9.9-crore payments too)
    if [[ "$n" != "0" && ! ( ( "$secret" == "$PAY_REF" || "$secret" == "$RRN" || "$secret" == "$BIG_REF" ) \
          && "$q" == *idempotency_keys* ) ]]; then
      echo "  leak: a secret of length ${#secret} in: ${q%% FROM*} …"; HITS=$((HITS + n))
    fi
  done
  grep -qF -- "$secret" "$HOOKS" && { echo "  leak: a secret of length ${#secret} in a webhook body"; HITS=$((HITS + 1)); }
done < "$SECRETS"
[[ "$HITS" == "0" ]] || fail "$HITS leaks"
echo "→ none found"

step "the API and worker logs from this run hold no secret, GSTIN, payment reference, address or token"
RUN_LOGS="$WORK/run.log"
tail -n +"$((STARTED_LOG_API + 1))" "$API_LOG" > "$RUN_LOGS"; tail -n +"$((STARTED_LOG_WORKER + 1))" "$WORKER_LOG" >> "$RUN_LOGS"
LINES=$(wc -l < "$RUN_LOGS"); [[ "$LINES" -gt 40 ]] || fail "only $LINES log lines — are API_LOG/WORKER_LOG right?"
LEAKS=0
while IFS= read -r secret; do
  [[ -z "$secret" || ${#secret} -le 3 ]] && continue
  if grep -qF -- "$secret" "$RUN_LOGS"; then echo "  leak: a secret of length ${#secret} is in the logs"; LEAKS=$((LEAKS + 1)); fi
done < "$SECRETS"
grep -qE '(oni|ons|onk|onp|onps|onf|whsec)_[A-Za-z0-9_-]{8,}' "$RUN_LOGS" && { echo "  leak: a token-shaped string"; LEAKS=$((LEAKS + 1)); }
grep -q "app.access POST /api/v1/admin/billing/labs/{lab_id}/payments 201" "$RUN_LOGS" || fail "no route-template access line"
ERRORS=$(grep -c " ERROR " "$RUN_LOGS"); echo "→ $LINES log lines checked: $LEAKS leaks, $ERRORS ERROR lines"
[[ "$LEAKS" == "0" ]] || fail "secrets in the logs"

step "the EHR key the run created is revoked (200, then 401); sessions signed out (the operator key is revoked separately)"
call POST "/api/v1/admin/api-keys/$APP_KEY_ID/revoke" op; expect 200
call GET /api/v1/members/me "key:$APP_KEY"; expect 401
for t in "$LAB_A_TOKEN" "$LAB_B_TOKEN" "$CLINIC_TOKEN" "$STAFF_TOKEN"; do call POST /api/v1/auth/sign-out "bearer:$t" >/dev/null; done

echo
echo "MONEY CHECK PASSED"
