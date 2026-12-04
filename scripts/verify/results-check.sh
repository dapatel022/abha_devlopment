#!/usr/bin/env bash
# Live check of plan 04B (results) against the RUNNING API, worker, database and MinIO.
#
# Through the public API, as members and patients would use it: lab A joins (dashboard, with an HFR id so its reports
# can go to ABHA) and lab B (to prove another lab sees nothing); an approved clinic (its admin is its doctor), a second
# doctor with a DOCTOR login (the ordering doctor), and an EHR app the clinic authorises (webhook + secret). The EHR
# orders (mode ①, with an ABHA number) at lab A; lab A accepts and collects the sample. Then:
#   - a PARTIAL report (PDF + values) → REPORT_READY; the object in MinIO is NOT the PDF (ciphertext);
#   - the patient opens the RESULT link with the OTP from the local capture, downloads the PDF (same SHA-256), answers
#     the ABHA question (the masked ABHA number shown; recorded with time and channel; the publish request is a
#     no-op while ABDM is off);
#   - the ordering doctor downloads through an authorised short-lived link; lab B and an expired link get 404;
#   - the FINAL report with a value the lab flags critical → COMPLETED; the doctor is texted at once; the EHR gets
#     order.critical_result; the lab sees "not yet acknowledged"; nobody acknowledges → after the SHORTENED window the
#     clinic's admin is texted — asserted to have WAITED ≥ 30 s (review round 1, spec M-3); the doctor acknowledges;
#     the lab sees it;
#   - lab A corrects the final report (reason) → the old one kept, superseded; the patient, the clinic and the EHR told;
#     COMPLETED counted once (a correction is not billable); the ABHA publish of the corrected report is queued;
#   - the patient opens the NEW link: only current reports, a "corrected on" line, no alert times; the superseded file
#     is refused to the patient (rulings O-2, O-6);
#   - round 2: a second order in the name of the clinic's only admin (a solo-doctor clinic): a critical partial
#     report; a test marked NOT PERFORMED; a CUMULATIVE final repeating a value identically (no second alert) →
#     COMPLETED; the final WITHDRAWN as entered in error → REPORT_READY, patient and EHR told; nobody acknowledges →
#     the doctor reminded once, the lab texted to phone the clinic, the operator's list shows it, acknowledgement clears;
#   - signed webhooks verified (incl. order.test_not_performed, order.report_withdrawn, order.critical_unreached);
#     stored rows read back; no name, phone, value, OTP or token in the logs, audit details,
#     outbox payloads, order events, webhook payloads or idempotency answers.
#
# Needs: OPERATOR_KEY, API_LOG, WORKER_LOG; API_BASE default http://127.0.0.1:8300. Run the API with
# CRITICAL_ESCALATE_AFTER_MINUTES=0.5 and the worker with TIMER_SWEEP_SECONDS=5 (see backend/README.md).
# Secrets are never printed.

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BACKEND="$ROOT/backend"
API_BASE="${API_BASE:-http://127.0.0.1:8300}"
ACTOR="${ACTOR:-ops:results-check}"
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
LAB_A_PHONE=$(phone 951); LAB_B_PHONE=$(phone 952); CLINIC_PHONE=$(phone 953); APP_PHONE=$(phone 955)
DOCTOR2_PHONE=$(phone 956); P1=$(phone 941); P2=$(phone 942); P3=$(phone 943); P4=$(phone 944)
for p in "$LAB_A_PHONE" "$LAB_B_PHONE" "$CLINIC_PHONE" "$APP_PHONE" "$DOCTOR2_PHONE" "$P1" "$P2"; do remember "${p#+91}"; done
PATIENT_NAMES=("Tara Resultcheck" "Uma Resultcheck" "Vani Resultcheck" "Wafa Resultcheck")
OTHER_PATIENT="Sunil Resultcheck"   # named in a lab note: must never reach the patient or the clinic (E-1, E-2)
remember "$OTHER_PATIENT"
for n in "${PATIENT_NAMES[@]}"; do remember "$n"; done
# Values that must never leave the result tables (logs, audit, outbox, events, webhooks). Chosen so they cannot occur
# by chance inside a timestamp ("…:28.207116" once matched a bare "20711") or a UUID:
for v in "13.5791" "1873.46" "Reactive-RC" "6.2468" "187.346" "12.3579" "176.543" "143.219"; do remember "$v"; done
ABHA_NUMBER="91-4455-6677-8812"; remember "91445566778812"
RUN_ID="$(rnd)$(rnd)"
# Plan 06 review round 1 (P-5): one approved lab per HFR id — a fresh test HFR id per run.
LAB_A_HFR="IN29$(printf '%08d' $(( (RANDOM * 32768 + RANDOM) % 100000000 )))"

STEP=0
fail() { echo "FAILED at step $STEP: $*" >&2; exit 1; }
step() { STEP=$((STEP + 1)); echo; echo "== $STEP. $*"; }
mask() { sed -E 's/(onk|ons|oni|onp|onps|onf|whsec)_[A-Za-z0-9_-]+/\1_…(hidden)/g; s/\+?9?1?9[0-9]{9}/…(phone)/g; s/[A-Z][a-z]+ Resultcheck/…(patient)/g'; }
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
    # The NEWEST text of this template (not NOT_ID) — and only once it is DELIVERED: reading "the newest delivered" while
    # a newer one is still queued returned the previous text (two live-check races, plan 05 review round 1).
    id=$(cli messages-list --to "$1" --limit 10 | awk -F'\t' -v t="$2" -v n="${3:-}" '$3 == t && $1 != n {if ($6 == "DELIVERED") print $1; exit}')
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
order_body() {  # order_body PHONE NAME LAB CLINIC DOCTOR
  printf '{"patient":{"full_name":"%s","phone":"%s","age_years":51,"sex":"FEMALE","abha_number":"%s"},"tests":["CBC","HBA1C","LIPID"],"urgency":"URGENT","lab_choice":{"mode":"PATIENT_CHOSE_IN_CLINIC","lab_id":"%s"},"clinic_id":"%s","doctor_id":"%s"}' \
    "$2" "$1" "$ABHA_NUMBER" "$3" "$4" "$5"
}
upload() {  # upload ORDER_ID AUTH FILE → FILE_ID
  : > "$HEADERS"; printf 'Authorization: Bearer %s\nContent-Type: application/pdf\n' "${2#bearer:}" >> "$HEADERS"
  STATUS=$(curl -s -o "$BODY_FILE" -w '%{http_code}' -X POST "$API_BASE/api/v1/lab/orders/$1/report-files" -H @"$HEADERS" --data-binary @"$3")
  BODY=$(cat "$BODY_FILE")
  echo "\$ curl -X POST /api/v1/lab/orders/$1/report-files [session, application/pdf, $(wc -c < "$3" | tr -d ' ') bytes]"
  echo "→ $STATUS $BODY"
  expect 201; FILE_ID=$(field .file_id)
}
download() {  # download URL OUT_FILE → STATUS (the link is the credential: no key, no session)
  STATUS=$(curl -s -o "$2" -w '%{http_code}' "$API_BASE$1")
  echo "\$ curl $(mask <<<"$1") → $STATUS ($(wc -c < "$2" | tr -d ' ') bytes)"
}
sha() { shasum -a 256 "$1" | cut -d' ' -f1; }

STARTED_LOG_API=$(wc -l < "$API_LOG"); STARTED_LOG_WORKER=$(wc -l < "$WORKER_LOG")
PDF1="$WORK/partial.pdf"; PDF2="$WORK/final.pdf"; PDF3="$WORK/corrected.pdf"
for f in "$PDF1" "$PDF2" "$PDF3"; do
  python3 - "$f" <<'PY'
import os, sys
body = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<< /Type /Catalog >>\nendobj\nstream\n" + os.urandom(150_000) + b"\x00" * 64 + b"\nendstream\ntrailer\n%%EOF\n"
open(sys.argv[1], "wb").write(body)
PY
done

# --------------------------------------------------------------------------------------------- the network
step "health; MinIO is reachable and private (restricted user; anonymous read and listing refused); catalogue, pincodes; webhook receiver"
call GET /health none; expect 200
(cd "$BACKEND" && .venv/bin/python -m app.cli storage-check) | tee "$WORK/storage" | sed 's/^/→ /'
grep -q "^anonymous_read	refused" "$WORK/storage" && grep -q "^bucket_listing	refused" "$WORK/storage" || fail "storage is not private"
cli load-catalogue --actor "$ACTOR" >/dev/null; cli load-pincodes --actor "$ACTOR" >/dev/null
HOOK_PORT=$(( 19000 + RANDOM % 1000 ))
python3 "$ROOT/scripts/verify/webhook_receiver.py" "$HOOK_PORT" "$HOOKS" & RECEIVER_PID=$!
sleep 0.5; kill -0 "$RECEIVER_PID" || fail "the receiver did not start"
echo "→ receiver on 127.0.0.1:$HOOK_PORT"


join_lab() {  # join_lab NAME PHONE LAT LON [WEBHOOK_PATH] [HFR_ID] → LAB_ID LAB_TOKEN
  call POST /api/v1/admin/invites op "{\"kind\":\"LAB\",\"legal_name\":\"$1\",\"channel\":\"SMS\",\"destination\":\"$2\"}"
  expect 201; LAB_ID=$(field .member_id)
  local link; link=$(latest_message_text "$2" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$link"
  call POST "/api/v1/public/invites/complete" none "{\"token\":\"$link\",\"data\":{\"kind\":\"LAB\",\"legal_name\":\"$1\",
    \"address\":{\"line1\":\"7 Results Check Road\",\"city\":\"Bengaluru\",\"district\":\"Bengaluru Urban\",\"state\":\"KA\",\"pincode\":\"560034\"},
    \"ce_registration\":{\"number\":\"KA/CE/RES/$(rnd)\",\"state\":\"KA\"},\"location\":{\"latitude\":$3,\"longitude\":$4},
    \"opening_hours\":[{\"day\":\"MON\",\"opens\":\"07:00\",\"closes\":\"20:00\"}],
    \"admin\":{\"full_name\":\"Lab Admin Results Check\",\"phone\":\"$2\"}}}"
  expect 200
  sign_in "$2"; LAB_TOKEN="$SESSION"
  if [[ -n "${5:-}" ]]; then  # its own software: set while PENDING, so it applies at once (plan 02 rule)
    call PATCH /api/v1/members/me "bearer:$LAB_TOKEN" "{\"webhook_url\":\"http://127.0.0.1:$HOOK_PORT$5\"}"; expect 200
  fi
  if [[ -n "${6:-}" ]]; then  # its ABDM facility id: set while PENDING, so it applies at once
    call PATCH /api/v1/members/me "bearer:$LAB_TOKEN" "{\"hfr_id\":\"$6\"}"; expect 200
  fi
  approve "$LAB_ID" "bearer:$LAB_TOKEN" CE_REGISTRATION
  call PUT /api/v1/members/me/accepting-orders "bearer:$LAB_TOKEN" '{"accepting":true}'; expect 200
}

step "lab A joins (dashboard; HFR id given while pending, so its reports can go to ABHA) and prices the tests; lab B joins"
join_lab "Results Check Lab A – TEST ONLY" "$LAB_A_PHONE" 12.9352 77.6245 "" $LAB_A_HFR
LAB_A="$LAB_ID"; LAB_A_TOKEN="$LAB_TOKEN"
for t in CBC:30000 HBA1C:50000 LIPID:60000; do
  call PUT "/api/v1/members/me/tests/${t%%:*}" "bearer:$LAB_A_TOKEN" "{\"price_paise\":${t#*:}}"; expect 200 >/dev/null
done
call GET /api/v1/members/me "bearer:$LAB_A_TOKEN"; expect 200; [[ "$(field .hfr_id)" == "$LAB_A_HFR" ]] || fail "lab A HFR id"
join_lab "Results Check Lab B – TEST ONLY" "$LAB_B_PHONE" 12.9121 77.6446
LAB_B="$LAB_ID"; LAB_B_TOKEN="$LAB_TOKEN"
for t in CBC:31000 HBA1C:51000 LIPID:61000; do   # lab B can take an order a patient moves to it (verification B-1)
  call PUT "/api/v1/members/me/tests/${t%%:*}" "bearer:$LAB_B_TOKEN" "{\"price_paise\":${t#*:}}"; expect 200 >/dev/null
done

step "an approved clinic (its admin is its doctor), a second doctor with a DOCTOR login, an EHR app it authorises"
call POST /api/v1/public/sign-up none "{\"kind\":\"CLINIC\",\"legal_name\":\"Results Check Clinic – TEST ONLY\",\"channel\":\"SMS\",\"destination\":\"$CLINIC_PHONE\"}"
expect 202
LINK=$(latest_message_text "$CLINIC_PHONE" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$LINK\",\"data\":{\"kind\":\"CLINIC\",\"legal_name\":\"Results Check Clinic – TEST ONLY\",\"address\":{\"line1\":\"9 Test Lane\",\"city\":\"Bengaluru\",\"state\":\"KA\",\"pincode\":\"560034\"},\"doctors\":[{\"full_name\":\"Dr. Results Admin\",\"council\":\"SMC-KA\",\"registration_number\":\"KA/RES/$(rnd)\"}],\"admin\":{\"full_name\":\"Dr. Results Admin\",\"phone\":\"$CLINIC_PHONE\",\"doctor_index\":0}}}"
expect 200; CLINIC_ID=$(field .member_id)
sign_in "$CLINIC_PHONE"; CLINIC_TOKEN="$SESSION"
approve "$CLINIC_ID" "bearer:$CLINIC_TOKEN" OTHER
call POST /api/v1/members/me/doctors "bearer:$CLINIC_TOKEN" "{\"full_name\":\"Dr. Second Result\",\"council\":\"SMC-KA\",\"registration_number\":\"KA/RES2/$(rnd)\"}"
expect 201; DOCTOR2_ID=$(field .id)
call POST "/api/v1/admin/members/$CLINIC_ID/evidence" op "{\"kind\":\"HPR_LOOKUP\",\"doctor_id\":\"$DOCTOR2_ID\",\"document_name\":\"council-lookup.pdf\",\"content_type\":\"application/pdf\",\"size_bytes\":100}"
expect 201; LOOKUP=$(field .id)
call POST "/api/v1/admin/members/$CLINIC_ID/doctors/$DOCTOR2_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Council register checked\",\"evidence_ids\":[\"$LOOKUP\"],\"profile_version\":$(version_of "$CLINIC_ID")}"
expect 200
call POST /api/v1/members/me/staff-invites "bearer:$CLINIC_TOKEN" "{\"role\":\"DOCTOR\",\"full_name\":\"Dr. Second Result\",\"phone\":\"$DOCTOR2_PHONE\",\"doctor_id\":\"$DOCTOR2_ID\"}"
expect 201
DOC_LINK=$(latest_message_text "$DOCTOR2_PHONE" STAFF_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$DOC_LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$DOC_LINK\",\"data\":{\"accept\":true}}"; expect 200
sign_in "$DOCTOR2_PHONE"; DOCTOR2_TOKEN="$SESSION"
call POST /api/v1/admin/invites op "{\"kind\":\"APP\",\"legal_name\":\"Results Check EHR – TEST ONLY\",\"channel\":\"SMS\",\"destination\":\"$APP_PHONE\"}"
expect 201; APP_ID=$(field .member_id)
APP_LINK=$(latest_message_text "$APP_PHONE" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$APP_LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$APP_LINK\",\"data\":{\"kind\":\"APP\",\"legal_name\":\"Results Check EHR – TEST ONLY\",\"app_kind\":\"EHR\",\"webhook_url\":\"http://127.0.0.1:$HOOK_PORT/ehr\"}}"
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

step "the EHR orders in the second doctor's name at lab A (the patient chose it; ABHA number given); lab A accepts and collects the sample"
call POST /api/v1/orders "keyactor:$APP_KEY" "$(order_body "$P1" "${PATIENT_NAMES[0]}" "$LAB_A" "$CLINIC_ID" "$DOCTOR2_ID")" "Idempotency-Key: rc-$RUN_ID-1"
expect 201; O1=$(field .id); [[ "$(field .status)" == "SENT" ]] || fail "not sent"
for s in accept:ACCEPTED sample-collected:SAMPLE_COLLECTED; do
  call POST "/api/v1/lab/orders/$O1/${s%%:*}" "bearer:$LAB_A_TOKEN"; expect 200; [[ "$(field .status)" == "${s#*:}" ]] || fail "lab step"
done

# --------------------------------------------------------------------------------------------- results
step "lab A: a PARTIAL report (PDF + structured values for CBC) → REPORT_READY; the patient is texted a RESULT link"
upload "$O1" "bearer:$LAB_A_TOKEN" "$PDF1"; F1="$FILE_ID"
call POST "/api/v1/lab/orders/$O1/reports" "bearer:$LAB_A_TOKEN" "{\"file_id\":\"$F1\",\"tests\":[\"CBC\"],\"values\":[{\"test_code\":\"HB\",\"value_quantity\":\"13.5791\",\"unit\":\"g/dL\",\"reference_low\":\"12.0\",\"reference_high\":\"15.5\",\"flag\":\"NORMAL\"},{\"test_code\":\"CBC\",\"analyte\":\"Smear comment\",\"value_text\":\"Reactive-RC\"}]}"
expect 201; R1=$(field .id)
[[ "$(field .version)|$(field .kind)|$(field .completes_order)|$(field '.values[0].loinc_code')" == "1|ORIGINAL|false|718-7" ]] || fail "partial report"
call GET "/api/v1/lab/orders/$O1" "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(field .status)|$(field '.tests_reported|join(",")')|$(field '.tests_pending|join(",")')" == "REPORT_READY|CBC|HBA1C,LIPID" ]] || fail "lab view after the partial report"
latest_message_text "$P1" RESULT_READY | grep -q "Some of your lab results from Results Check Lab A - TEST ONLY are ready" || fail "patient not told"

step "the object MinIO holds is NOT the PDF (ciphertext); it decrypts to exactly the uploaded file"
(cd "$BACKEND" && .venv/bin/python -m app.cli report-object-check "$F1") | tee "$WORK/object" | sed 's/^/→ /'
[[ "$(cut -f2 "$WORK/object" | paste -sd, -)" == "no,no,yes" ]] || fail "the stored object"
[[ "$(owner_sql "SELECT size_bytes || '|' || sha256 FROM report_files WHERE id = '$F1'")" == "$(wc -c < "$PDF1" | tr -d ' ')|$(sha "$PDF1")" ]] || fail "file row"

step "the patient opens the RESULT link (OTP from the local capture), sees the report and downloads the same PDF"
open_order "$P1" RESULT_READY
call GET /api/v1/patient/order "patient:$PATIENT"; expect 200
[[ "$(field .status)|$(field .results_available)" == "REPORT_READY|true" ]] || fail "patient view"
call GET /api/v1/patient/order/results "patient:$PATIENT"; expect 200
[[ "$(field '.reports[0].id')|$(field '.reports[0].values[0].value_quantity')" == "$R1|13.5791" ]] || fail "patient results"
call POST "/api/v1/patient/order/results/$R1/download-link" "patient:$PATIENT"; expect 200
LINK_URL=$(field .url); remember "${LINK_URL##*/}"
download "$LINK_URL" "$WORK/got1.pdf"; [[ "$STATUS" == "200" && "$(sha "$WORK/got1.pdf")" == "$(sha "$PDF1")" ]] || fail "patient download"

step "the patient answers the ABHA question: recorded with time and channel; ABDM is off, so it waits (nothing sent)"
call GET /api/v1/patient/order/abha "patient:$PATIENT"; expect 200
[[ "$(field .can_add)|$(field .question)|$(field .abha_mask)" == "true|Add the results of this order to your ABHA record?|XXXX-XXXX-XX-8812" ]] || fail "ABHA question"
call POST /api/v1/patient/order/abha "patient:$PATIENT" '{"agree":true}'; expect 200
[[ "$(field .decision)|$(field .publish_status)" == "AGREED|WAITING_FOR_ABDM" ]] || fail "ABHA answer"
grep -q "when the connection is available" <<<"$(field .message)" || fail "the patient is not told honestly"
ROW=$(owner_sql "SELECT decision || '|' || channel || '|' || (patient_link_id IS NOT NULL) || '|' || (patient_session_id IS NOT NULL) || '|' || (recorded_at IS NOT NULL) FROM abha_agreements WHERE order_id = '$O1'")
echo "→ abha_agreements: $ROW"; [[ "$ROW" == "AGREED|ORDER_PHONE_LINK|true|true|true" ]] || fail "stored agreement"   # latest answer wins; no stored publish state
for _ in $(seq 1 40); do
  [[ "$(owner_sql "SELECT count(*) FROM outbox_events WHERE event_type = 'abha.publish_requested' AND payload->>'order_id' = '$O1' AND status = 'DONE'")" == "1" ]] && break; sleep 0.5
done
[[ "$(owner_sql "SELECT count(*) FROM outbox_events WHERE event_type = 'abha.publish_requested' AND payload->>'order_id' = '$O1' AND status = 'DONE'")" == "1" ]] || fail "the publish request did not complete as a no-op"

step "the ordering doctor reads the results and downloads through an authorised short-lived link; lab B gets 404; an expired link fails"
call GET "/api/v1/orders/$O1/results" "bearer:$DOCTOR2_TOKEN"; expect 200
[[ "$(field '.tests_reported|join(",")')|$(field .complete)" == "CBC|false" ]] || fail "doctor results"
call POST "/api/v1/orders/$O1/results/$R1/download-link" "bearer:$DOCTOR2_TOKEN"; expect 200
LINK_URL=$(field .url); remember "${LINK_URL##*/}"
download "$LINK_URL" "$WORK/got2.pdf"; [[ "$STATUS" == "200" && "$(sha "$WORK/got2.pdf")" == "$(sha "$PDF1")" ]] || fail "doctor download"
call GET "/api/v1/lab/orders/$O1/results" "bearer:$LAB_B_TOKEN"; expect 404
call POST "/api/v1/lab/orders/$O1/results/$R1/download-link" "bearer:$LAB_B_TOKEN"; expect 404
owner_sql "UPDATE file_links SET expires_at = now() - interval '1 second' WHERE order_id = '$O1'" >/dev/null
download "$LINK_URL" "$WORK/expired.json"; [[ "$STATUS" == "404" ]] || fail "an expired link still works"

step "lab A: the FINAL report with a value it flags CRITICAL → COMPLETED; the doctor is texted at once; the lab sees 'not yet acknowledged'"
upload "$O1" "bearer:$LAB_A_TOKEN" "$PDF2"; F2="$FILE_ID"
call POST "/api/v1/lab/orders/$O1/reports" "bearer:$LAB_A_TOKEN" "{\"file_id\":\"$F2\",\"tests\":[\"HBA1C\",\"LIPID\"],\"values\":[{\"test_code\":\"HBA1C\",\"value_quantity\":\"6.2468\",\"unit\":\"%\",\"flag\":\"HIGH\"},{\"test_code\":\"TG\",\"value_quantity\":\"1873.46\",\"unit\":\"mg/dL\",\"flag\":\"CRITICAL_HIGH\"}]}"
expect 201; R2=$(field .id); [[ "$(field .critical)|$(field .completes_order)" == "true|true" ]] || fail "final report"
SMS=$(latest_message_text "+91${DOCTOR2_PHONE#+91}" CRITICAL_RESULT_DOCTOR); echo "→ doctor text: $(mask <<<"$SMS")"
grep -q "URGENT: Results Check Lab A - TEST ONLY reported a critical result" <<<"$SMS" && grep -q "/orders/$O1" <<<"$SMS" || fail "doctor text"
grep -qE "Resultcheck|1873|TG|6.2468" <<<"$SMS" && fail "the doctor's text carries patient data"
call GET "/api/v1/lab/orders/$O1" "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(field .status)|$(field .critical_alert.acknowledged_at)|$(field .critical_alert.escalated_at)" == "COMPLETED|null|null" ]] || fail "lab does not see 'not yet acknowledged'"
call GET "/api/v1/orders?critical=true" "bearer:$DOCTOR2_TOKEN"; expect 200
[[ "$(field '[.items[].id]|join(",")')|$(field '.items[0].critical_unacknowledged')" == "$O1|true" ]] || fail "doctor's critical list"

step "nobody acknowledges: after the SHORTENED window the clinic's admin is texted (once); the lab sees it was escalated"
for _ in $(seq 1 90); do
  [[ "$(owner_sql "SELECT count(*) FROM critical_alerts WHERE order_id = '$O1' AND escalated_at IS NOT NULL")" == "1" ]] && break; sleep 2
done
WAITED=$(owner_sql "SELECT round(extract(epoch FROM escalated_at - raised_at)) || 's|' || admins_texted || '|' || doctor_texted FROM critical_alerts WHERE order_id = '$O1'")
echo "→ escalated after|admins texted|doctor texted: $WAITED"
[[ "$WAITED" == *"|1|true" ]] || fail "escalation: $WAITED"
SECONDS_WAITED=${WAITED%%s|*}   # round 1 (spec M-3): the doctor was texted, so the escalation WAITED for the 30 s window
[[ "$SECONDS_WAITED" -ge 30 ]] || fail "escalated after only ${SECONDS_WAITED}s: the at-once path fired for a reachable doctor"
latest_message_text "$CLINIC_PHONE" CRITICAL_RESULT_ESCALATION | grep -q "has not been acknowledged by the ordering doctor" || fail "admin text"
call GET "/api/v1/lab/orders/$O1" "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(field .critical_alert.escalated_at)" != "null" && "$(field .critical_alert.acknowledged_at)" == "null" ]] || fail "lab view after escalation"

step "the ordering doctor acknowledges; the lab sees it; the critical list is empty"
call POST "/api/v1/orders/$O1/critical-alerts/acknowledge" "bearer:$DOCTOR2_TOKEN"; expect 200
[[ "$(field .acknowledged)" == "1" ]] || fail "acknowledge"
call GET "/api/v1/lab/orders/$O1" "bearer:$LAB_A_TOKEN"; expect 200; [[ "$(field .critical_alert.acknowledged_at)" != "null" ]] || fail "lab view"
call GET "/api/v1/orders?critical=true" "bearer:$DOCTOR2_TOKEN"; expect 200; [[ "$(field .total)" == "0" ]] || fail "still listed as critical"
[[ "$(owner_sql "SELECT acknowledged_role FROM critical_alerts WHERE order_id = '$O1'")" == "DOCTOR" ]] || fail "acknowledged role"

step "lab A corrects the final report (reason): the old one is kept, superseded; patient, clinic and EHR told; ABHA replacement queued"
# Ruling E-5: a correction within 10 minutes of the completion text is merged into one later text; this step tests the
# correction text itself, so the completion text is moved 11 minutes into the past (the merge is tested on order 2).
owner_sql "UPDATE orders SET result_texted_at = now() - interval '11 minutes' WHERE id = '$O1'" >/dev/null
upload "$O1" "bearer:$LAB_A_TOKEN" "$PDF3"; F3="$FILE_ID"
call POST "/api/v1/lab/orders/$O1/reports/$R2/correction" "bearer:$LAB_A_TOKEN" "{\"file_id\":\"$F3\",\"reason\":\"TRANSCRIPTION_ERROR\",\"note\":\"Triglyceride unit typed wrong\",\"values\":[{\"test_code\":\"HBA1C\",\"value_quantity\":\"6.2468\",\"unit\":\"%\",\"flag\":\"HIGH\"},{\"test_code\":\"TG\",\"value_quantity\":\"187.346\",\"unit\":\"mg/dL\",\"flag\":\"HIGH\"}]}"
expect 201; R3=$(field .id)
[[ "$(field .kind)|$(field .corrects_report_id)|$(field .correction_reason)" == "CORRECTION|$R2|TRANSCRIPTION_ERROR" ]] || fail "correction"
latest_message_text "$P1" RESULT_CORRECTED | grep -q "has issued a corrected lab report" || fail "patient not told about the correction"
call GET "/api/v1/orders/$O1" "bearer:$CLINIC_TOKEN"; expect 200; [[ "$(field .attention)|$(field .status)" == "REPORT_CORRECTED|COMPLETED" ]] || fail "clinic flag"
call GET "/api/v1/orders/$O1/results" "bearer:$CLINIC_TOKEN"; expect 200   # reading the results answers the flag (D-7)
[[ "$(field '[.reports[] | "\(.version):\(.kind):\(.status)"]|join(",")')" == "1:ORIGINAL:CURRENT,2:ORIGINAL:SUPERSEDED,3:CORRECTION:CURRENT" ]] || fail "versions"
[[ "$(field '.reports[2].correction_note')" == "Triglyceride unit typed wrong" ]] || fail "the reason is not visible"
call GET "/api/v1/orders/$O1" "bearer:$CLINIC_TOKEN"; expect 200; [[ "$(field .attention)" == "null" ]] || fail "the flag did not clear on review"
call POST "/api/v1/orders/$O1/results/$R2/download-link" "bearer:$CLINIC_TOKEN"; expect 200   # history stays downloadable
LINK_URL=$(field .url); remember "${LINK_URL##*/}"
download "$LINK_URL" "$WORK/got3.pdf"; [[ "$(sha "$WORK/got3.pdf")" == "$(sha "$PDF2")" ]] || fail "superseded download"
[[ "$(owner_sql "SELECT string_agg(payload->>'report_id', ',' ORDER BY created_at) FROM outbox_events WHERE event_type = 'abha.publish_requested' AND payload->>'order_id' = '$O1'")" == "$R1,$R2,$R3" ]] || fail "ABHA publish requests"

step "the patient opens the new link: only CURRENT reports, a 'corrected on' line, no alert times; the superseded file is not theirs"
open_order "$P1" RESULT_CORRECTED
call GET /api/v1/patient/order/results "patient:$PATIENT"; expect 200
[[ "$(field '[.reports[].id]|join(",")')|$(field '.reports[1].correction.reason')|$(field '.reports[1].correction.text')" == "$R1,$R3|TRANSCRIPTION_ERROR|A typing error was corrected." ]] || fail "patient view after the correction"
grep -q "Triglyceride unit typed wrong" <<<"$BODY" && fail "the lab's correction note reached the patient (E-1)"
[[ "$(field '.reports[1] | has("comment")')|$(field '.reports[1].correction | has("note")')" == "false|false" ]] || fail "lab free text fields in the patient view"
[[ "$(field 'has("critical_alerts")')|$(field '.reports[1].correction.corrected_on != null')" == "false|true" ]] || fail "patient view shape"
call POST "/api/v1/patient/order/results/$R2/download-link" "patient:$PATIENT"; expect 404

step "COMPLETED counted once (usage for plan 07); a correction is not billable; event sequence without gaps"
EVENTS=$(owner_sql "SELECT string_agg(seq || ':' || kind || ':' || to_status, ' ' ORDER BY seq) FROM order_events WHERE order_id = '$O1'")
echo "→ $EVENTS"
[[ "$(owner_sql "SELECT count(*) FROM order_events WHERE order_id = '$O1' AND kind = 'STATUS_CHANGED' AND to_status = 'COMPLETED'")" == "1" ]] || fail "COMPLETED not once"
[[ "$(owner_sql "SELECT count(*) || '|' || max(seq) || '|' || min(seq) FROM order_events WHERE order_id = '$O1'")" == "$(owner_sql "SELECT event_seq || '|' || event_seq || '|1' FROM orders WHERE id = '$O1'")" ]] || fail "event sequence"
for k in REPORT_ADDED REPORT_CORRECTED CRITICAL_RESULT CRITICAL_ESCALATED CRITICAL_ACKNOWLEDGED; do grep -q ":$k:" <<<"$EVENTS" || fail "missing $k"; done

# --------------------------------------------------------------------------------------------- round 2 rulings
step "a second order in the name of the clinic's ONLY admin, whose phone is also the clinic's (a solo-doctor clinic): a critical partial report"
call GET /api/v1/members/me/doctors "bearer:$CLINIC_TOKEN"; expect 200
DOCTOR1_ID=$(field '[.items[] | select(.full_name == "Dr. Results Admin")][0].id')
call POST "/api/v1/admin/members/$CLINIC_ID/evidence" op "{\"kind\":\"HPR_LOOKUP\",\"doctor_id\":\"$DOCTOR1_ID\",\"document_name\":\"council-lookup-1.pdf\",\"content_type\":\"application/pdf\",\"size_bytes\":100}"
expect 201; LOOKUP1=$(field .id)
call POST "/api/v1/admin/members/$CLINIC_ID/doctors/$DOCTOR1_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Council register checked\",\"evidence_ids\":[\"$LOOKUP1\"],\"profile_version\":$(version_of "$CLINIC_ID")}"
expect 200
call POST /api/v1/orders "keyactor:$APP_KEY" "$(order_body "$P2" "${PATIENT_NAMES[1]}" "$LAB_A" "$CLINIC_ID" "$DOCTOR1_ID")" "Idempotency-Key: rc-$RUN_ID-2"
expect 201; O2=$(field .id)
for s in accept sample-collected; do call POST "/api/v1/lab/orders/$O2/$s" "bearer:$LAB_A_TOKEN"; expect 200; done
upload "$O2" "bearer:$LAB_A_TOKEN" "$PDF1"; G1="$FILE_ID"
call POST "/api/v1/lab/orders/$O2/reports" "bearer:$LAB_A_TOKEN" "{\"file_id\":\"$G1\",\"tests\":[\"CBC\"],\"values\":[{\"test_code\":\"HB\",\"value_quantity\":\"12.3579\",\"unit\":\"g/dL\",\"flag\":\"CRITICAL_LOW\"}]}"
expect 201; S1=$(field .id); [[ "$(field .critical)" == "true" ]] || fail "critical partial report"
latest_message_text "$CLINIC_PHONE" CRITICAL_RESULT_DOCTOR >/dev/null || fail "the solo doctor was not texted"

step "lab A marks HBA1C NOT PERFORMED (doctor flagged; EHR told); a CUMULATIVE final repeats CBC identically and adds LIPID → COMPLETED"
call POST "/api/v1/lab/orders/$O2/tests/HBA1C/not-performed" "bearer:$LAB_A_TOKEN" '{"reason":"SAMPLE_UNSUITABLE","note":"Haemolysed"}'
expect 200; [[ "$(field .status)|$(field '.tests_not_performed[0].code')" == "REPORT_READY|HBA1C" ]] || fail "not performed"
upload "$O2" "bearer:$LAB_A_TOKEN" "$PDF2"; G2="$FILE_ID"
call POST "/api/v1/lab/orders/$O2/reports" "bearer:$LAB_A_TOKEN" "{\"file_id\":\"$G2\",\"tests\":[\"CBC\",\"LIPID\"],\"values\":[{\"test_code\":\"HB\",\"value_quantity\":\"12.35790\",\"unit\":\"g/dL\",\"flag\":\"CRITICAL_LOW\"},{\"test_code\":\"CHOL\",\"value_quantity\":\"176.543\",\"unit\":\"mg/dL\"},{\"test_code\":\"TG\",\"value_quantity\":\"143.219\",\"unit\":\"mg/dL\"}]}"
expect 201; S2=$(field .id)
[[ "$(field '.repeated_tests|join(",")')|$(field '.tests|join(",")')|$(field .completes_order)" == "CBC|LIPID|true" ]] || fail "cumulative final"
[[ "$(owner_sql "SELECT count(*) FROM critical_alerts WHERE order_id = '$O2'")" == "1" ]] || fail "a repeated critical value raised a second alert"
latest_message_text "$P2" RESULT_READY | grep -q "Some tests could not be done" || fail "the completion text does not say a test was not done"

step "lab A WITHDRAWS the final report as entered in error → REPORT_READY again; the patient gets its OWN 'issued in error' text at once (F-2: never merged); the EHR is told"
call POST "/api/v1/lab/orders/$O2/reports/$S2/withdraw" "bearer:$LAB_A_TOKEN" '{"reason":"WRONG_FILE","note":"Uploaded the wrong PDF"}'
expect 200; [[ "$(field .status)|$(field '.tests_pending|join(",")')" == "REPORT_READY|LIPID" ]] || fail "withdrawal"
latest_message_text "$P2" RESULT_WITHDRAWN | grep -q "issued in error" || fail "the withdrawal text was not sent at once"
[[ "$(owner_sql "SELECT result_text_due_at IS NULL FROM orders WHERE id = '$O2'")" == "t" ]] || fail "a withdrawal was queued for merging"
call GET "/api/v1/orders/$O2/results" "keyactor:$APP_KEY"; expect 200
[[ "$(field '[.reports[] | "\(.version):\(.status)"]|join(",")')" == "1:CURRENT,2:WITHDRAWN" ]] || fail "history after withdrawal"
[[ "$(owner_sql "SELECT count(*) FROM order_events WHERE order_id = '$O2' AND kind = 'STATUS_CHANGED' AND to_status = 'COMPLETED'")" == "1" ]] || fail "completed once"

step "nobody acknowledges: the solo doctor is REMINDED once, the lab is texted to phone the clinic, the operator's list shows the order"
for _ in $(seq 1 90); do
  [[ "$(owner_sql "SELECT count(*) FROM critical_alerts WHERE order_id = '$O2' AND unreached_at IS NOT NULL")" == "1" ]] && break; sleep 2
done
WAITED=$(owner_sql "SELECT round(extract(epoch FROM unreached_at - raised_at)) || 's|' || (escalated_at IS NULL) FROM critical_alerts WHERE order_id = '$O2'")
echo "→ reached nobody after|not counted as escalated: $WAITED"
[[ "${WAITED%%s|*}" -ge 30 && "$WAITED" == *"|true" ]] || fail "solo escalation: $WAITED"
latest_message_text "$CLINIC_PHONE" CRITICAL_RESULT_DOCTOR_REMINDER | grep -q "still not acknowledged" || fail "no reminder"
LAB_SMS=$(latest_message_text "$LAB_A_PHONE" CRITICAL_UNREACHED_LAB); grep -q "phone the clinic" <<<"$LAB_SMS" || fail "lab not texted"
grep -qE "Resultcheck|12.3579|HB|CBC" <<<"$LAB_SMS" && fail "the lab's text carries patient data"
[[ "$(owner_sql "SELECT c.kind || ':' || count(*) FROM critical_alert_contacts c JOIN critical_alerts a ON a.id = c.alert_id WHERE a.order_id = '$O2' GROUP BY c.kind ORDER BY c.kind" | paste -sd, -)" == "DOCTOR:1,DOCTOR_REMINDER:1,LAB:1" ]] || fail "contacts"
call GET /api/v1/admin/critical-alerts op; expect 200
[[ "$(field "[.items[] | select(.order_id == \"$O2\") | .reason][0]")" == "UNREACHED" ]] || fail "operator list"
call POST "/api/v1/orders/$O2/critical-alerts/acknowledge" "bearer:$CLINIC_TOKEN"; expect 200
call GET /api/v1/admin/critical-alerts op; expect 200
[[ "$(field "[.items[] | select(.order_id == \"$O2\")] | length")" == "0" ]] || fail "still on the operator list"

# --------------------------------------------------------------------------------------------- round 3 rulings
step "lab A withdraws order 1's CORRECTION as WRONG PATIENT: the whole chain (v2 + v3) is withdrawn; the clinic sees a MARKER only; the patient sees nothing of it (E-1, E-2, E-3)"
call POST "/api/v1/lab/orders/$O1/reports/$R3/withdraw" "bearer:$LAB_A_TOKEN" "{\"reason\":\"WRONG_PATIENT\",\"note\":\"Report belonged to $OTHER_PATIENT\"}"
expect 200; [[ "$(field .status)|$(field '.tests_pending|join(",")')" == "REPORT_READY|HBA1C,LIPID" ]] || fail "chain withdrawal"
[[ "$(owner_sql "SELECT string_agg(version || ':' || coalesce(withdrawal_reason::text, '-'), ',' ORDER BY version) FROM order_reports WHERE order_id = '$O1'")" == "1:-,2:WRONG_PATIENT,3:WRONG_PATIENT" ]] || fail "the chain was not withdrawn"
call GET "/api/v1/orders/$O1/results" "bearer:$CLINIC_TOKEN"; expect 200
[[ "$(field '[.reports[] | "\(.version):\(.status):\(.withdrawal_reason // "-")"]|join(",")')" == "1:CURRENT:-,2:WITHDRAWN:WRONG_PATIENT,3:WITHDRAWN:WRONG_PATIENT" ]] || fail "clinic history"
[[ "$(field '[.reports[] | select(.status == "WITHDRAWN") | "\(.values|length):\(.file_id):\(.withdrawal_note):\(.comment):\(.correction_note)"]|join(",")')" == "0:null:null:null:null,0:null:null:null:null" ]] || fail "the clinic sees more than a marker"
[[ "$(field '[.reports[] | select(.status == "WITHDRAWN") | .tests|join("+")]|join(",")')" == "HBA1C+LIPID,HBA1C+LIPID" ]] || fail "the marker does not name the tests"
grep -q "Sunil" <<<"$BODY" && fail "the lab's withdrawal note reached the clinic"
call POST "/api/v1/orders/$O1/results/$R3/download-link" "bearer:$CLINIC_TOKEN"; expect 404
call GET "/api/v1/orders/$O1/results" "keyactor:$APP_KEY"; expect 200
grep -q "Sunil" <<<"$BODY" && fail "the lab's withdrawal note reached the EHR"
call GET "/api/v1/lab/orders/$O1/results" "bearer:$LAB_A_TOKEN"; expect 200   # the lab keeps everything
[[ "$(field '[.reports[] | select(.version == 3) | .withdrawal_note][0]' | mask)" == "Report belonged to …(patient)" ]] || fail "the lab lost its note"
call GET /api/v1/patient/order/results "patient:$PATIENT"; expect 200
[[ "$(field '[.reports[].id]|join(",")')|$(field '.tests_pending|join(",")')" == "$R1|HBA1C,LIPID" ]] || fail "patient view after the chain withdrawal"
grep -qE "Sunil|withdrawal_note|belonged" <<<"$BODY" && fail "lab text reached the patient"
[[ "$(owner_sql "SELECT count(*) FROM order_events WHERE order_id = '$O1' AND kind = 'STATUS_CHANGED' AND to_status = 'COMPLETED'")" == "1" ]] || fail "completed once"

step "lab A cannot move a reported order back with 'in testing' (C-2): 409, status unchanged"
call POST "/api/v1/lab/orders/$O1/in-testing" "bearer:$LAB_A_TOKEN"; expect 409
call GET "/api/v1/lab/orders/$O1" "bearer:$LAB_A_TOKEN"; expect 200; [[ "$(field .status)" == "REPORT_READY" ]] || fail "status moved"

step "B-1: an order whose wrong-patient report lab A withdrew moves to lab B — lab B sees a MARKER only and cannot download it; lab A keeps its own report by id (F-4)"
call POST /api/v1/orders "keyactor:$APP_KEY" "$(order_body "$P4" "${PATIENT_NAMES[3]}" "$LAB_A" "$CLINIC_ID" "$DOCTOR2_ID")" "Idempotency-Key: rc-$RUN_ID-4"
expect 201; O4=$(field .id)
for s in accept sample-collected; do call POST "/api/v1/lab/orders/$O4/$s" "bearer:$LAB_A_TOKEN"; expect 200; done
upload "$O4" "bearer:$LAB_A_TOKEN" "$PDF1"; H1="$FILE_ID"
call POST "/api/v1/lab/orders/$O4/reports" "bearer:$LAB_A_TOKEN" "{\"file_id\":\"$H1\",\"tests\":[\"CBC\"],\"comment\":\"Tube of $OTHER_PATIENT\",\"values\":[{\"test_code\":\"HB\",\"value_quantity\":\"4.7531\",\"unit\":\"g/dL\"}]}"
expect 201; W1=$(field .id)
call POST "/api/v1/lab/orders/$O4/reports/$W1/withdraw" "bearer:$LAB_A_TOKEN" "{\"reason\":\"WRONG_PATIENT\",\"note\":\"Belonged to $OTHER_PATIENT\"}"
expect 200; [[ "$(field .status)" == "IN_TESTING" ]] || fail "withdrawal of the only report"
call POST "/api/v1/lab/orders/$O4/recollection-needed" "bearer:$LAB_A_TOKEN" '{"reason":"OTHER"}'; expect 200
call POST "/api/v1/lab/orders/$O4/release" "bearer:$LAB_A_TOKEN" '{"reason":"TEST_NOT_AVAILABLE"}'; expect 200
open_order "$P4" ORDER_CHOOSE_AGAIN
call POST /api/v1/patient/order/choose "patient:$PATIENT" "{\"lab_id\":\"$LAB_B\"}"; expect 200
for s in accept sample-collected; do call POST "/api/v1/lab/orders/$O4/$s" "bearer:$LAB_B_TOKEN"; expect 200; done
call GET "/api/v1/lab/orders/$O4/results" "bearer:$LAB_B_TOKEN"; expect 200
[[ "$(field "[.reports[] | select(.id == \"$W1\") | \"\(.status):\(.values|length):\(.file_id):\(.comment):\(.withdrawal_note)\"][0]")" == "WITHDRAWN:0:null:null:null" ]] || fail "lab B sees more than a marker"
grep -qE "Sunil|4\.7531" <<<"$BODY" && fail "lab A's withdrawn report reached lab B"
call POST "/api/v1/lab/orders/$O4/results/$W1/download-link" "bearer:$LAB_B_TOKEN"; expect 404
call GET "/api/v1/lab/reports/$W1" "bearer:$LAB_B_TOKEN"; expect 404
call GET "/api/v1/lab/orders/$O4/results" "bearer:$LAB_A_TOKEN"; expect 404
call GET "/api/v1/lab/reports/$W1" "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(field .status)|$(field '.values[0].value_quantity')|$(field .withdrawal_note | mask)" == "WITHDRAWN|4.7531|Belonged to …(patient)" ]] || fail "lab A lost its own report"
call POST "/api/v1/lab/reports/$W1/download-link" "bearer:$LAB_A_TOKEN"; expect 200
LINK_URL=$(field .url); remember "${LINK_URL##*/}"
download "$LINK_URL" "$WORK/own.pdf"; [[ "$STATUS" == "200" && "$(sha "$WORK/own.pdf")" == "$(sha "$PDF1")" ]] || fail "lab A's own download"

step "NEW-A: after the move, lab A's staff reads its own report and lab B reads the order — the clinic's REPORT_WITHDRAWN flag survives (only the clinic side clears flags, E-7)"
FLAG=$(owner_sql "SELECT attention FROM orders WHERE id = '$O4'"); echo "→ flag before: $FLAG"; [[ "$FLAG" == "REPORT_WITHDRAWN" ]] || fail "no flag to protect"
call GET "/api/v1/lab/reports/$W1" "bearer:$LAB_A_TOKEN"; expect 200
for path in "/api/v1/lab/orders/$O4/results" "/api/v1/lab/orders/$O4" "/api/v1/lab/orders"; do call GET "$path" "bearer:$LAB_B_TOKEN"; expect 200; done
FLAG=$(owner_sql "SELECT attention FROM orders WHERE id = '$O4'"); echo "→ flag after the lab reads: $FLAG"
[[ "$FLAG" == "REPORT_WITHDRAWN" ]] || fail "a lab read cleared the clinic's flag"
[[ "$(owner_sql "SELECT count(*) FROM audit_events WHERE action = 'report.viewed' AND detail->>'report_id' = '$W1'")" -ge 2 ]] || fail "the own-report reads are not audited by report"
call GET "/api/v1/orders/$O4/results" "bearer:$CLINIC_TOKEN"; expect 200       # a person on the clinic side
[[ "$(owner_sql "SELECT coalesce(attention::text, 'none') FROM orders WHERE id = '$O4'")" == "none" ]] || fail "the clinic's own read did not answer the flag"

step "a third EHR order where NO test can be done → CLOSED_NOT_PERFORMED (not a 500), the EHR's signed webhook says so, the patient is told, never billable (C-1, E-9)"
call POST /api/v1/orders "keyactor:$APP_KEY" "$(order_body "$P3" "${PATIENT_NAMES[2]}" "$LAB_A" "$CLINIC_ID" "$DOCTOR2_ID")" "Idempotency-Key: rc-$RUN_ID-3"
expect 201; O3=$(field .id)
for s in accept sample-collected; do call POST "/api/v1/lab/orders/$O3/$s" "bearer:$LAB_A_TOKEN"; expect 200; done
for t in CBC HBA1C LIPID; do
  call POST "/api/v1/lab/orders/$O3/tests/$t/not-performed" "bearer:$LAB_A_TOKEN" '{"reason":"SAMPLE_UNSUITABLE"}'; expect 200
done
[[ "$(field .status)" == "CLOSED_NOT_PERFORMED" ]] || fail "not closed"
latest_message_text "$P3" RESULT_NOT_PERFORMED | grep -q "could not perform the tests" || fail "the patient was not told"
for _ in $(seq 1 40); do
  [[ "$(owner_sql "SELECT count(*) FROM webhook_deliveries WHERE order_id = '$O3' AND payload->>'status' = 'CLOSED_NOT_PERFORMED' AND status = 'DELIVERED'")" -ge 1 ]] && break; sleep 0.5
done
[[ "$(owner_sql "SELECT count(*) FROM webhook_deliveries WHERE order_id = '$O3' AND payload->>'status' = 'CLOSED_NOT_PERFORMED' AND status = 'DELIVERED'")" -ge 1 ]] || fail "no delivered CLOSED_NOT_PERFORMED webhook"
jq -r 'select(.path == "/ehr") | .body | fromjson | select(.order_id == "'"$O3"'") | .status' "$HOOKS" | grep -qx CLOSED_NOT_PERFORMED || fail "the EHR's receiver did not get the closed status"
(cd "$BACKEND" && .venv/bin/python - "$LAB_A" "$O1" "$O3" <<'PY'
import asyncio, sys, uuid
from app.db import SessionLocal
from app.results.service import completed_orders
async def main():
    async with SessionLocal() as s:
        ids = {str(u.order_id) for u in await completed_orders(s, uuid.UUID(sys.argv[1]))}
    print(f"→ billable: order 1 {sys.argv[2] in ids}, order 3 {sys.argv[3] in ids}")
    assert sys.argv[2] in ids and sys.argv[3] not in ids
asyncio.run(main())
PY
) || fail "usage"

step "the EHR's webhooks are SIGNED and say which report, its version and flags — never a value"
for _ in $(seq 1 40); do
  [[ "$(owner_sql "SELECT count(*) FROM webhook_deliveries WHERE status = 'PENDING' AND member_id = '$APP_ID'")" == "0" ]] && break; sleep 0.5
done
EHR_EVENTS=$(cd "$ROOT/scripts/verify" && WEBHOOK_SECRET="$APP_SECRET" python3 webhook_receiver.py --verify "$HOOKS" /ehr) || fail "EHR webhooks: $EHR_EVENTS"
echo "→ EHR: $(head -1 <<<"$EHR_EVENTS")"
TYPES=$(jq -r 'select(.path == "/ehr") | .body | fromjson | .type' "$HOOKS" | sort -u | paste -sd, -)
echo "→ types: $TYPES"
for t in order.report_added order.report_corrected order.critical_result order.critical_escalated order.critical_acknowledged \
         order.test_not_performed order.report_withdrawn order.critical_unreached; do
  grep -q "$t" <<<"$TYPES" || fail "no $t webhook"
done
CRIT=$(jq -c 'select(.path == "/ehr") | .body | fromjson | select(.type == "order.critical_result") | {report_id, report_version, report_critical, report_final, tests_reported, tests_total}' "$HOOKS" | head -1)
echo "→ critical webhook: $CRIT"
[[ "$CRIT" == "{\"report_id\":\"$R2\",\"report_version\":2,\"report_critical\":true,\"report_final\":true,\"tests_reported\":3,\"tests_total\":3}" ]] || fail "critical webhook body"

step "no phone, patient name, value, OTP, link, key or secret in audit details, outbox payloads, order events, webhook payloads or idempotency answers"
HITS=0
while IFS= read -r secret; do
  [[ -z "$secret" ]] && continue
  [[ ${#secret} -le 3 ]] && continue
  [[ ${#secret} -eq 6 && "$secret" =~ ^[0-9]+$ ]] && continue  # OTPs are stored nowhere (HMAC only); six digits match timestamps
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
call POST "/api/v1/admin/api-keys/$APP_KEY_ID/revoke" op; expect 200
call GET "/api/v1/orders/$O1/results" "key:$APP_KEY"; expect 401
for t in "$LAB_A_TOKEN" "$LAB_B_TOKEN" "$CLINIC_TOKEN" "$DOCTOR2_TOKEN"; do call POST /api/v1/auth/sign-out "bearer:$t" >/dev/null; done

# --------------------------------------------------------------------------------------------- logs
step "the API and worker logs from this run contain no phone, name, value, OTP, link, key or secret"
RUN_LOGS="$WORK/run.log"
tail -n +"$((STARTED_LOG_API + 1))" "$API_LOG" > "$RUN_LOGS"; tail -n +"$((STARTED_LOG_WORKER + 1))" "$WORKER_LOG" >> "$RUN_LOGS"
LINES=$(wc -l < "$RUN_LOGS"); [[ "$LINES" -gt 40 ]] || fail "only $LINES log lines — are API_LOG/WORKER_LOG right?"
LEAKS=0
while IFS= read -r secret; do
  [[ -z "$secret" || ${#secret} -le 3 ]] && continue
  if grep -qF -- "$secret" "$RUN_LOGS"; then echo "  leak: a secret of length ${#secret} is in the logs"; LEAKS=$((LEAKS + 1)); fi
done < "$SECRETS"
grep -qE '(oni|ons|onk|onp|onps|onf|whsec)_[A-Za-z0-9_-]{8,}' "$RUN_LOGS" && { echo "  leak: a token-shaped string"; LEAKS=$((LEAKS + 1)); }
grep -q "127.0.0.1:9450" "$RUN_LOGS" && { echo "  leak: the storage endpoint is in the logs"; LEAKS=$((LEAKS + 1)); }
grep -q "report-files/" "$RUN_LOGS" && { echo "  leak: an object key is in the logs"; LEAKS=$((LEAKS + 1)); }
grep -q "app.access GET /api/v1/files/{token} 200" "$RUN_LOGS" || fail "no route-template access line for the download"
grep -q "app.access POST /api/v1/lab/orders/{order_id}/report-files 201" "$RUN_LOGS" || fail "no upload access line"
echo "→ $LINES log lines checked: $LEAKS leaks"
[[ "$LEAKS" == "0" ]] || fail "secrets in the logs"

echo
echo "RESULTS CHECK PASSED"
