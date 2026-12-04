#!/usr/bin/env bash
# Live check of plan 05 (family orders) against the RUNNING API, worker, database and MinIO.
#
# Through the public API only, as a family (PHR) app would use it — no private shortcut, no code naming the app:
#   - lab A joins (dashboard, HFR id, SMS contact) and lab B; both price CBC, HBA1C, LIPID, TSH, URINE_PREG, HIV_SCREEN;
#   - a PHR app ("Family Check App – TEST ONLY") joins by invite, is approved, claims its key, sets a webhook + secret;
#   - the catalogue shows family_rule; the app's lab list has no doctor marks; refusals store nothing;
#   - order 1 (adult SELF, CHOSEN_IN_APP lab A) → SENT with APP_RECORDED_PATIENT_CHOICE, no ORDER_SENT text, replay;
#   - order 2 (child of 8, ASK_PATIENT) → the link text names the app; the patient chooses lab B by link + OTP;
#   - order 3 (a parent, DECIDE_LATER) → code_sent_to, no code; lab A redeems code + OTP;
#   - keying: same (account, ref) → same record; another account → a new record; the FK refuses a cross-account order;
#   - lab B declines order 2 → family "choose another lab" text; the app re-chooses lab A (send 2);
#   - results on order 1: partial (comment) → the app's patient view has no comment, /results 403; a CRITICAL final →
#     patient (lab phone + seek care), lab ("phone the patient"), app webhook, no admin; nobody acknowledges → after
#     the shortened window (asserted ≥ 30 s) the lab is reminded ONCE and the operator lists it; the lab records
#     "patient contacted" → closed, off the list;
#   - a correction (no "doctor" in the text), a withdrawal on order 2 ("contact <lab> or a doctor");
#   - the app answers ABHA "yes" (FAMILY_APP row, key + actor), then the patient's link says "no" → latest DECLINED;
#   - the app's download of the current report (same SHA-256), the superseded one 404; billing counts order 1 once;
#   - the 5th order from the app to the shared phone in a day → 429 (ORDERS_PER_PHONE_PER_DAY=4), nothing created;
#   - review round 1 (G-1): a SECOND family app's order to that full phone → 201; a clinic's URGENT order to it → 201 and
#     the clinic's resend of its link → 202 (ceilings are per sender; a doctor's order is never refused);
#   - G-3: the app cannot move order 3 away from the lab the phone holder redeemed (409 PHONE_HOLDER_DECIDED); an app
#     lab choice on another adult relative's order texts that order's phone (ORDER_SENT with a link);
#   - G-4: URINE_PREG is SELF_ONLY (refused for a child and for a parent); G-5: the critical text names the order's
#     short reference and carries a working results link; G-6: the app's acknowledgement is "seen in the app" (the
#     alert stays open, the lab is still reminded, the operator still lists it); the OPERATOR closes it with a reason;
#   - review round 2: H-2 a patient ref keeps its first relationship (re-labelled SELF → 422 RELATIONSHIP_CHANGED) and an
#     account holds one SELF (→ 422 SELF_ALREADY_RECORDED), nothing stored; H-3 the app cannot CANCEL the order the phone
#     holder redeemed or chose (409 PHONE_HOLDER_DECIDED; the holder still can), and after the holder's lab declines
#     the block lifts (the app re-chooses, the holder is texted, the app may cancel); H-4 a family app's own actions are
#     refused at its text budget for a phone (429 TOO_MANY_TEXTS_FOR_PHONE, nothing stored); H-6 the critical text says
#     "all your results are ready", and a critical CORRECTION texts "corrected"; H-9 the operator's reason code says what
#     the operator can do, and the operator list shows the alert's kind;
#   - review round 3: J-1 at its text budget the app's CANCEL still goes through (200) without a text, recorded as
#     TEXT_SUPPRESSED, and the holder's link answers 410 ORDER_CANCELLED; security M-1 as the service role a delivered
#     non-secret text cannot be redacted and a redaction can only blank a body (never write a new one); the paused
#     notice of an adult relative's order names "the family member who ordered this for you through <app>" (J-4);
#   - the operator suspends the app → new order 403; order 3 still readable, its webhook still delivered; the patient
#     page says "contact the app you ordered through";
#   - signed webhooks (clinic_id / doctor_id null); no name, phone, value, OTP, token, account ref or consent detail in
#     the logs, audit details, outbox payloads, order events, webhook payloads or idempotency answers.
#
# Needs: OPERATOR_KEY, API_LOG, WORKER_LOG; API_BASE default http://127.0.0.1:8300. Run the API with
# CRITICAL_ESCALATE_AFTER_MINUTES=0.5, ORDERS_PER_PHONE_PER_DAY=4 and APP_TEXTS_PER_PHONE_PER_DAY=6, the worker with
# TIMER_SWEEP_SECONDS=5 and CRITICAL_ESCALATE_AFTER_MINUTES=0.5 (see backend/README.md). Secrets are never printed.

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BACKEND="$ROOT/backend"
API_BASE="${API_BASE:-http://127.0.0.1:8300}"
ACTOR="${ACTOR:-ops:family-check}"
: "${OPERATOR_KEY:?OPERATOR_KEY must be set}"
: "${API_LOG:?API_LOG must point at the API log file}"
: "${WORKER_LOG:?WORKER_LOG must point at the worker log file}"
from_file() { grep -E "^$1=" "$2" | head -1 | cut -d= -f2-; }
OWNER_URL="$(from_file MIGRATION_DATABASE_URL "$BACKEND/alembic/.env")"; OWNER_URL="${OWNER_URL/+asyncpg/}"
APP_URL="$(from_file DATABASE_URL "$BACKEND/.env")"; APP_URL="${APP_URL/+asyncpg/}"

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
LAB_A_PHONE=$(phone 961); LAB_B_PHONE=$(phone 962); APP_PHONE=$(phone 965); APP_B_PHONE=$(phone 966)
CLINIC_PHONE=$(phone 967)
SHARED=$(phone 971); OTHER=$(phone 972)          # the account holder's phone; another account's phone
RELATIVE=$(phone 973)                            # an adult relative's own phone (G-3)
RELATIVE2=$(phone 974); BUDGET=$(phone 975)      # round 2: H-3 (the block lifts), H-4 (the app's text budget)
for p in "$LAB_A_PHONE" "$LAB_B_PHONE" "$APP_PHONE" "$APP_B_PHONE" "$CLINIC_PHONE" "$SHARED" "$OTHER" "$RELATIVE" \
         "$RELATIVE2" "$BUDGET"; do
  remember "${p#+91}"; done
NAMES=("Gita Familycheck" "Hari Familycheck" "Indu Familycheck" "Jaya Familycheck" "Kiran Familycheck")
for n in "${NAMES[@]}"; do remember "$n"; done
RUN_ID="$(rnd)$(rnd)"
# Plan 06 review round 1 (P-5): one approved lab per HFR id — a fresh test HFR id per run.
LAB_A_HFR="IN29$(printf '%08d' $(( (RANDOM * 32768 + RANDOM) % 100000000 )))"
ACCOUNT="fc-acct-$RUN_ID"; OTHER_ACCOUNT="fc-other-$RUN_ID"; remember "$ACCOUNT"; remember "$OTHER_ACCOUNT"
CONSENT_VERSION="fc-consent-v1"; remember "$CONSENT_VERSION"
for v in "13.4682" "1942.37" "6.3579"; do remember "$v"; done
ABHA_NUMBER="91-3355-7799-1124"; remember "91335577991124"
APP_NAME="Family Check App – TEST ONLY"; APP_TEXT="Family Check App - TEST ONLY"

STEP=0
fail() { echo "FAILED at step $STEP: $*" >&2; exit 1; }
step() { STEP=$((STEP + 1)); echo; echo "== $STEP. $*"; }
mask() { sed -E 's/(onk|ons|oni|onp|onps|onf|whsec)_[A-Za-z0-9_-]+/\1_…(hidden)/g; s/\+?9?1?9[0-9]{9}/…(phone)/g; s/[A-Z][a-z]+ Familycheck/…(patient)/g; s/fc-(acct|other)-[0-9]+/…(account)/g'; }
# call METHOD PATH AUTH [JSON] [EXTRA_HEADER] — AUTH: op | none | bearer:<t> | key:<k> | app:<k> (key + X-Actor-Id) |
# patient:<t>
call() {
  local method="$1" path="$2" auth="$3" data="${4:-}" extra="${5:-}"
  : > "$HEADERS"
  case "$auth" in
    op) printf 'X-API-Key: %s\nX-Actor-Id: %s\n' "$OPERATOR_KEY" "$ACTOR" >> "$HEADERS" ;;
    bearer:*) printf 'Authorization: Bearer %s\n' "${auth#bearer:}" >> "$HEADERS" ;;
    key:*) printf 'X-API-Key: %s\n' "${auth#key:}" >> "$HEADERS" ;;
    app:*) printf 'X-API-Key: %s\nX-Actor-Id: fc-holder-1\n' "${auth#app:}" >> "$HEADERS" ;;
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
    id=$(cli messages-list --to "$1" --limit 20 | awk -F'\t' -v t="$2" -v n="${3:-}" '$3 == t && $1 != n {if ($6 == "DELIVERED") print $1; exit}')
    [[ -n "$id" ]] && break; sleep 0.5
  done
  [[ -n "$id" ]] || fail "no DELIVERED $2 message to …${1: -4} (is the worker running?)"
  LAST_MESSAGE_ID="$id"
  cli messages-show "$id"
}
newest_otp() {  # newest_otp PHONE — the text of the NEWEST OTP to PHONE, once it is delivered (never an older one)
  local id="" status=""
  for _ in $(seq 1 40); do
    read -r id status < <(cli messages-list --to "$1" --limit 20 | awk -F'\t' '$3 == "OTP" {print $1, $6; exit}')
    [[ "$status" == "DELIVERED" ]] && break; sleep 0.5
  done
  [[ "$status" == "DELIVERED" ]] || fail "the newest OTP to …${1: -4} was not delivered"
  cli messages-show "$id"
}
count_messages() { cli messages-list --to "$1" --limit 100 | awk -F'\t' -v t="$2" '$3 == t' | wc -l | tr -d ' '; }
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
open_order() {  # open_order PHONE TEMPLATE → PATIENT (a session for the order the newest such link belongs to)
  local text link; text=$(latest_message_text "$1" "$2"); link=$(grep -oE 'onp_[A-Za-z0-9_-]+' <<<"$text" | head -1)
  [[ -n "$link" ]] || fail "no link in the $2 message"; remember "$link"
  call POST /api/v1/patient-links/peek none "{\"token\":\"$link\"}"; expect 200
  local before; before=$(count_messages "$1" OTP)
  call POST /api/v1/patient-links/otp none "{\"token\":\"$link\"}"; expect 202; local challenge; challenge=$(field .challenge_id)
  # The worker writes the OTP text (DONT-DO #17): wait for a NEW one — a shared phone already holds older codes.
  for _ in $(seq 1 40); do [[ "$(count_messages "$1" OTP)" -gt "$before" ]] && break; sleep 0.5; done
  local code; code=$(newest_otp "$1" | grep -oE '\b[0-9]{6}\b' | head -1); remember "$code"
  call POST /api/v1/patient-links/verify none "{\"token\":\"$link\",\"challenge_id\":\"$challenge\",\"code\":\"$code\"}"; expect 200
  PATIENT=$(field .access_token); remember "$PATIENT"
}
consent_at() { python3 -c 'import datetime; print((datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)).isoformat())'; }
# family_body PHONE NAME REF ACCOUNT RELATIONSHIP BASIS AGE MODE [LAB] [TESTS] [EXTRA_PATIENT]
family_body() {
  local lab=""; [[ -n "${9:-}" ]] && lab=",\"lab_id\":\"$9\""
  printf '{"patient":{"ref":"%s","full_name":"%s","phone":"%s","age_years":%s,"sex":"FEMALE"%s},"tests":%s,"lab_choice":{"mode":"%s"%s},"family":{"account_ref":"%s","relationship":"%s","consent":{"basis":"%s","recorded_at":"%s","text_version":"%s"}}}' \
    "$3" "$2" "$1" "$7" "${11:-}" "${10:-[\"CBC\",\"HBA1C\",\"LIPID\"]}" "$8" "$lab" "$4" "$5" "$6" "$(consent_at)" "$CONSENT_VERSION"
}
upload() {  # upload ORDER_ID AUTH FILE → FILE_ID
  : > "$HEADERS"; printf 'Authorization: Bearer %s\nContent-Type: application/pdf\n' "${2#bearer:}" >> "$HEADERS"
  STATUS=$(curl -s -o "$BODY_FILE" -w '%{http_code}' -X POST "$API_BASE/api/v1/lab/orders/$1/report-files" -H @"$HEADERS" --data-binary @"$3")
  BODY=$(cat "$BODY_FILE")
  echo "\$ curl -X POST /api/v1/lab/orders/$1/report-files [session, application/pdf, $(wc -c < "$3" | tr -d ' ') bytes]"
  echo "→ $STATUS $BODY"
  expect 201; FILE_ID=$(field .file_id)
}
download() { STATUS=$(curl -s -o "$2" -w '%{http_code}' "$API_BASE$1"); echo "\$ curl $(mask <<<"$1") → $STATUS"; }
sha() { shasum -a 256 "$1" | cut -d' ' -f1; }
no_doctor_words() {  # no_doctor_words TEXT — a family text never says "your doctor", "Dr." or "your clinic"
  grep -qiE "your doctor|doctor has|Dr\.|your clinic" <<<"$1" && fail "doctor/clinic wording in a family text: $(mask <<<"$1")"
  return 0
}
counts() { owner_sql "SELECT (SELECT count(*) FROM orders) || '|' || (SELECT count(*) FROM patients) || '|' || (SELECT count(*) FROM outgoing_messages)"; }

STARTED_LOG_API=$(wc -l < "$API_LOG"); STARTED_LOG_WORKER=$(wc -l < "$WORKER_LOG")
RUN_START=$(owner_sql "SELECT now()")   # the dev database keeps earlier checks' rows: count only this run's
PDF1="$WORK/partial.pdf"; PDF2="$WORK/final.pdf"; PDF3="$WORK/corrected.pdf"; PDF4="$WORK/other.pdf"
for f in "$PDF1" "$PDF2" "$PDF3" "$PDF4"; do
  python3 - "$f" <<'PY'
import os, sys
body = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<< /Type /Catalog >>\nendobj\nstream\n" + os.urandom(60_000) + b"\x00" * 64 + b"\nendstream\ntrailer\n%%EOF\n"
open(sys.argv[1], "wb").write(body)
PY
done

# --------------------------------------------------------------------------------------------- the network
step "health; the operator key works; catalogue and pincodes loaded; a local webhook receiver"
call GET /health none; expect 200
call GET /api/v1/admin/members op; expect 200
cli load-catalogue --actor "$ACTOR" >/dev/null; cli load-pincodes --actor "$ACTOR" >/dev/null
HOOK_PORT=$(( 19000 + RANDOM % 1000 ))
python3 "$ROOT/scripts/verify/webhook_receiver.py" "$HOOK_PORT" "$HOOKS" & RECEIVER_PID=$!
sleep 0.5; kill -0 "$RECEIVER_PID" || fail "the receiver did not start"
echo "→ receiver on 127.0.0.1:$HOOK_PORT"

join_lab() {  # join_lab NAME PHONE LAT LON [HFR_ID] → LAB_ID LAB_TOKEN
  call POST /api/v1/admin/invites op "{\"kind\":\"LAB\",\"legal_name\":\"$1\",\"channel\":\"SMS\",\"destination\":\"$2\"}"
  expect 201; LAB_ID=$(field .member_id)
  local link; link=$(latest_message_text "$2" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$link"
  call POST "/api/v1/public/invites/complete" none "{\"token\":\"$link\",\"data\":{\"kind\":\"LAB\",\"legal_name\":\"$1\",
    \"address\":{\"line1\":\"5 Family Check Road\",\"city\":\"Bengaluru\",\"district\":\"Bengaluru Urban\",\"state\":\"KA\",\"pincode\":\"560034\"},
    \"ce_registration\":{\"number\":\"KA/CE/FAM/$(rnd)\",\"state\":\"KA\"},\"location\":{\"latitude\":$3,\"longitude\":$4},
    \"opening_hours\":[{\"day\":\"MON\",\"opens\":\"07:00\",\"closes\":\"20:00\"}],
    \"admin\":{\"full_name\":\"Lab Admin Family Check\",\"phone\":\"$2\"}}}"
  expect 200
  sign_in "$2"; LAB_TOKEN="$SESSION"
  if [[ -n "${5:-}" ]]; then call PATCH /api/v1/members/me "bearer:$LAB_TOKEN" "{\"hfr_id\":\"$5\"}"; expect 200; fi
  approve "$LAB_ID" "bearer:$LAB_TOKEN" CE_REGISTRATION
  call PUT /api/v1/members/me/accepting-orders "bearer:$LAB_TOKEN" '{"accepting":true}'; expect 200
  for t in CBC:30000 HBA1C:50000 LIPID:60000 TSH:40000 URINE_PREG:20000 HIV_SCREEN:45000; do
    call PUT "/api/v1/members/me/tests/${t%%:*}" "bearer:$LAB_TOKEN" "{\"price_paise\":${t#*:}}" >/dev/null; expect 200
  done
}

step "lab A (HFR id, SMS contact) and lab B join, are approved and priced"
join_lab "Family Check Lab A – TEST ONLY" "$LAB_A_PHONE" 12.9352 77.6245 $LAB_A_HFR
LAB_A="$LAB_ID"; LAB_A_TOKEN="$LAB_TOKEN"
join_lab "Family Check Lab B – TEST ONLY" "$LAB_B_PHONE" 12.9121 77.6446
LAB_B="$LAB_ID"; LAB_B_TOKEN="$LAB_TOKEN"

join_app() {  # join_app NAME PHONE HOOK_PATH → APP_ID APP_KEY APP_KEY_ID APP_SECRET
  call POST /api/v1/admin/invites op "{\"kind\":\"APP\",\"legal_name\":\"$1\",\"channel\":\"SMS\",\"destination\":\"$2\"}"
  expect 201; APP_ID=$(field .member_id)
  local link; link=$(latest_message_text "$2" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$link"
  call POST "/api/v1/public/invites/complete" none "{\"token\":\"$link\",\"data\":{\"kind\":\"APP\",\"legal_name\":\"$1\",\"app_kind\":\"PHR\",\"webhook_url\":\"http://127.0.0.1:$HOOK_PORT/$3\"}}"
  expect 200
  call POST "/api/v1/admin/members/$APP_ID/evidence" op '{"kind":"COMPANY_REGISTRATION","document_name":"mca.pdf","content_type":"application/pdf","size_bytes":100}'
  expect 201; local evidence; evidence=$(field .id)
  call POST "/api/v1/admin/members/$APP_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Checked\",\"evidence_ids\":[\"$evidence\"],\"profile_version\":$(version_of "$APP_ID")}"
  expect 200
  call POST "/api/v1/admin/members/$APP_ID/api-keys" op '{"name":"family"}'; expect 201
  local claim; claim=$(latest_message_text "$2" KEY_CLAIM | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$claim"
  call POST "/api/v1/public/api-key-claims/collect" none "{\"token\":\"$claim\",\"claim\":true}"; expect 201
  APP_KEY=$(field .key); APP_KEY_ID=$(field .id); remember "$APP_KEY"
  call POST /api/v1/members/me/webhook-secret "key:$APP_KEY"; expect 201
  APP_SECRET=$(field .secret); remember "$APP_SECRET"
  [[ "$(owner_sql "SELECT app_kind FROM members WHERE id = '$APP_ID'")" == "PHR" ]] || fail "not a PHR app"
}

step "the PHR app joins by invite, is approved, claims its key (link to its contact), sets a webhook and a secret"
join_app "$APP_NAME" "$APP_PHONE" family

step "the catalogue shows family_rule; the app's lab list for 560034 [CBC, HBA1C] is the neutral list without doctor marks"
call GET /api/v1/catalogue/tests "key:$APP_KEY"; expect 200
[[ "$(field '[.items[] | select(.code == "HIV_SCREEN" or .code == "URINE_PREG" or .code == "CBC") | .code + "=" + .family_rule] | join(",")')" == "CBC=ALLOWED,HIV_SCREEN=NOT_ALLOWED,URINE_PREG=SELF_ONLY" ]] || fail "family rules (seed v4)"
call GET "/api/v1/lab-list?tests=CBC&tests=HBA1C&pincode=560034&name=Family%20Check%20Lab" "key:$APP_KEY"; expect 200   # the dev database holds earlier checks' labs
[[ "$(field '[.items[].lab_id] | index("'"$LAB_A"'") != null')" == "true" ]] || fail "lab A not listed"
[[ "$(field '[.items[] | select(.doctor_shortlisted == true)] | length')" == "0" ]] || fail "doctor marks for an app"

step "refusals: HIV_SCREEN, URINE_PREG for a child of 8 and for a parent (SELF_ONLY), a clinic_id, no X-Actor-Id, no Idempotency-Key, URGENT — nothing stored"
BEFORE=$(counts)
call POST /api/v1/orders "app:$APP_KEY" "$(family_body "$SHARED" "${NAMES[0]}" m-self "$ACCOUNT" SELF SELF 41 ASK_PATIENT "" '["HIV_SCREEN"]')" "Idempotency-Key: fc-$RUN_ID-r1"
expect 422; [[ "$(field .detail.code)" == "TEST_NEEDS_A_DOCTOR" ]] || fail "HIV_SCREEN"
call POST /api/v1/orders "app:$APP_KEY" "$(family_body "$SHARED" "${NAMES[1]}" m-child "$ACCOUNT" CHILD PARENT_OR_GUARDIAN_OF_MINOR 8 ASK_PATIENT "" '["URINE_PREG"]')" "Idempotency-Key: fc-$RUN_ID-r2"
expect 422; [[ "$(field .detail.code)" == "TEST_ONLY_FOR_SELF" ]] || fail "URINE_PREG for a child"
call POST /api/v1/orders "app:$APP_KEY" "$(family_body "$SHARED" "${NAMES[2]}" m-parent "$ACCOUNT" PARENT ADULT_PATIENT_AGREED 70 ASK_PATIENT "" '["URINE_PREG"]')" "Idempotency-Key: fc-$RUN_ID-r6"
expect 422; [[ "$(field .detail.code)" == "TEST_ONLY_FOR_SELF" ]] || fail "URINE_PREG for a parent (G-4)"
WITH_CLINIC=$(family_body "$SHARED" "${NAMES[0]}" m-self "$ACCOUNT" SELF SELF 41 ASK_PATIENT | jq -c '. + {clinic_id: "'"$LAB_A"'"}')
call POST /api/v1/orders "app:$APP_KEY" "$WITH_CLINIC" "Idempotency-Key: fc-$RUN_ID-r3"
expect 422; [[ "$(field .detail.code)|$(field .detail.field)" == "NOT_FOR_FAMILY_ORDERS|clinic_id" ]] || fail "clinic_id"
call POST /api/v1/orders "key:$APP_KEY" "$(family_body "$SHARED" "${NAMES[0]}" m-self "$ACCOUNT" SELF SELF 41 ASK_PATIENT)" "Idempotency-Key: fc-$RUN_ID-r4"
expect 422; [[ "$(field .detail.code)" == "ACTOR_REQUIRED" ]] || fail "no actor"
call POST /api/v1/orders "app:$APP_KEY" "$(family_body "$SHARED" "${NAMES[0]}" m-self "$ACCOUNT" SELF SELF 41 ASK_PATIENT)"
expect 422; [[ "$(field .detail.code)" == "IDEMPOTENCY_KEY_REQUIRED" ]] || fail "no idempotency key"
URGENT=$(family_body "$SHARED" "${NAMES[0]}" m-self "$ACCOUNT" SELF SELF 41 ASK_PATIENT | jq -c '. + {urgency: "URGENT"}')
call POST /api/v1/orders "app:$APP_KEY" "$URGENT" "Idempotency-Key: fc-$RUN_ID-r5"
expect 422; [[ "$(field .detail.code)|$(field .detail.field)" == "NOT_FOR_FAMILY_ORDERS|urgency" ]] || fail "URGENT"
AFTER=$(counts); echo "→ orders|patients|messages before $BEFORE, after $AFTER"; [[ "$BEFORE" == "$AFTER" ]] || fail "a refusal stored something"

# --------------------------------------------------------------------------------------------- orders
step "order 1 (adult SELF, CHOSEN_IN_APP lab A) → SENT; send evidence APP_RECORDED_PATIENT_CHOICE; no ORDER_SENT text; a replay"
O1_BODY=$(family_body "$SHARED" "${NAMES[0]}" m-self "$ACCOUNT" SELF SELF 41 CHOSEN_IN_APP "$LAB_A" '["CBC","HBA1C","LIPID"]' ",\"abha_number\":\"$ABHA_NUMBER\"")
call POST /api/v1/orders "app:$APP_KEY" "$O1_BODY" "Idempotency-Key: fc-$RUN_ID-1"
expect 201; O1=$(field .id); [[ "$(field .status)|$(field .choice_mode)|$(field .chosen_by)" == "SENT|ASK_PATIENT|PATIENT" ]] || fail "order 1"
call POST /api/v1/orders "app:$APP_KEY" "$O1_BODY" "Idempotency-Key: fc-$RUN_ID-1"
expect 201; [[ "$(field .id)" == "$O1" ]] || fail "the replay made a second order"
SEND=$(owner_sql "SELECT choice_mode || '|' || chosen_by || '|' || evidence || '|' || evidence_actor FROM order_sends WHERE order_id = '$O1'")
echo "→ send: $SEND"; [[ "$SEND" == "ASK_PATIENT|PATIENT|APP_RECORDED_PATIENT_CHOICE|fc-holder-1" ]] || fail "send row"
sleep 2; [[ "$(count_messages "$SHARED" ORDER_SENT)" == "0" ]] || fail "an ORDER_SENT text went out"

step "order 2 (a child of 8, PARENT_OR_GUARDIAN_OF_MINOR, ASK_PATIENT) → the link text names the app; the patient chooses lab B"
call POST /api/v1/orders "app:$APP_KEY" "$(family_body "$SHARED" "${NAMES[1]}" m-child "$ACCOUNT" CHILD PARENT_OR_GUARDIAN_OF_MINOR 8 ASK_PATIENT)" "Idempotency-Key: fc-$RUN_ID-2"
expect 201; O2=$(field .id)
TEXT=$(latest_message_text "$SHARED" ORDER_LINK); echo "→ text: $(mask <<<"$TEXT")"
grep -q "Your lab order through $APP_TEXT is ready" <<<"$TEXT" || fail "the link text does not name the app"; no_doctor_words "$TEXT"
open_order "$SHARED" ORDER_LINK
call GET /api/v1/patient/order "patient:$PATIENT"; expect 200
[[ "$(field .ordered_through)|$(field .doctor_name)" == "$APP_TEXT|null" ]] || fail "patient page"
call POST /api/v1/patient/order/choose "patient:$PATIENT" "{\"lab_id\":\"$LAB_B\"}"; expect 200
[[ "$(field .status)" == "SENT" ]] || fail "not sent"
ROW=$(owner_sql "SELECT patient_is_minor || '|' || family_relationship || '|' || consent_basis || '|' || (consent_text_version = '$CONSENT_VERSION') FROM orders WHERE id = '$O2'")
echo "→ stored: $ROW"; [[ "$ROW" == "true|CHILD|PARENT_OR_GUARDIAN_OF_MINOR|true" ]] || fail "family facts"

step "order 3 (a parent, ADULT_PATIENT_AGREED, DECIDE_LATER) → code_sent_to, no code in the answer; lab A redeems code + OTP"
call POST /api/v1/orders "app:$APP_KEY" "$(family_body "$SHARED" "${NAMES[2]}" m-parent "$ACCOUNT" PARENT ADULT_PATIENT_AGREED 70 DECIDE_LATER)" "Idempotency-Key: fc-$RUN_ID-3"
expect 201; O3=$(field .id)
[[ "$(field .code_sent_to)|$(field .status)" == "ORDER_PHONE|AWAITING_PATIENT_CHOICE" ]] || fail "decide later answer"
ANSWER="$BODY"
CODE=$(latest_message_text "$SHARED" ORDER_CODE | grep -oE '\b[A-Z0-9]{4}-[A-Z0-9]{4}\b' | head -1); remember "$CODE"; remember "${CODE/-/}"
grep -qF -- "$CODE" <<<"$ANSWER" && fail "the code is in the answer"
grep -qF -- "${CODE/-/}" <<<"$ANSWER" && fail "the code is in the answer"
BEFORE_OTP=$(count_messages "$SHARED" OTP)
call POST /api/v1/lab/order-codes/otp "bearer:$LAB_A_TOKEN" "{\"code\":\"$CODE\"}"; expect 202; CH=$(field .challenge_id)
for _ in $(seq 1 40); do [[ "$(count_messages "$SHARED" OTP)" -gt "$BEFORE_OTP" ]] && break; sleep 0.5; done
OTP=$(newest_otp "$SHARED" | grep -oE '\b[0-9]{6}\b' | head -1); remember "$OTP"
call POST /api/v1/lab/order-codes/redeem "bearer:$LAB_A_TOKEN" "{\"code\":\"$CODE\",\"challenge_id\":\"$CH\",\"otp\":\"$OTP\"}"; expect 200
[[ "$(field .id)|$(field .status)|$(field .no_doctor)|$(field .ordered_through.name)" == "$O3|SENT|true|$APP_NAME" ]] || fail "redeem"
[[ "$(owner_sql "SELECT evidence FROM order_sends WHERE order_id = '$O3'")" == "LAB_CODE_OTP" ]] || fail "code evidence"
call POST "/api/v1/orders/$O3/lab-choice" "app:$APP_KEY" "{\"lab_id\":\"$LAB_B\"}"; expect 409
[[ "$(field .detail.code)" == "PHONE_HOLDER_DECIDED" ]] || fail "the app moved an order the phone holder redeemed (G-3)"
call POST "/api/v1/orders/$O3/cancel" "app:$APP_KEY" '{}'; expect 409
[[ "$(field .detail.code)" == "PHONE_HOLDER_DECIDED" ]] || fail "the app cancelled an order the phone holder redeemed (H-3)"
[[ "$(owner_sql "SELECT status FROM orders WHERE id = '$O3'")" == "SENT" ]] || fail "order 3 changed"

step "H-2: a patient ref keeps its first relationship (the parent re-labelled SELF for URINE_PREG → 422); a second SELF in the account → 422; nothing stored"
BEFORE=$(counts)
call POST /api/v1/orders "app:$APP_KEY" "$(family_body "$OTHER" "${NAMES[2]}" m-parent "$ACCOUNT" SELF SELF 70 CHOSEN_IN_APP "$LAB_A" '["URINE_PREG"]')" "Idempotency-Key: fc-$RUN_ID-h2a"
expect 422; [[ "$(field .detail.code)" == "RELATIONSHIP_CHANGED" ]] || fail "a patient ref was re-labelled SELF (H-2)"
call POST /api/v1/orders "app:$APP_KEY" "$(family_body "$OTHER" "${NAMES[3]}" m-self-2 "$ACCOUNT" SELF SELF 44 ASK_PATIENT '' '["TSH"]')" "Idempotency-Key: fc-$RUN_ID-h2b"
expect 422; [[ "$(field .detail.code)" == "SELF_ALREADY_RECORDED" ]] || fail "a second SELF patient in one account (H-2)"
AFTER=$(counts); [[ "$BEFORE" == "$AFTER" ]] || fail "an H-2 refusal stored something"
[[ "$(owner_sql "SELECT p.family_relationship FROM patients p JOIN orders o ON o.patient_id = p.id WHERE o.id = '$O3'")" == "PARENT" ]] || fail "the patient record does not carry its relationship"

step "keying: the same (account, ref) → the same record; the same ref under another account → a new record; a cross-account INSERT is refused"
call POST /api/v1/orders "app:$APP_KEY" "$(family_body "$SHARED" "${NAMES[0]}" m-self "$ACCOUNT" SELF SELF 41 ASK_PATIENT '' '["TSH"]')" "Idempotency-Key: fc-$RUN_ID-4"
expect 201; O4=$(field .id)
call POST /api/v1/orders "app:$APP_KEY" "$(family_body "$OTHER" "${NAMES[3]}" m-self "$OTHER_ACCOUNT" SELF SELF 33 ASK_PATIENT '' '["TSH"]')" "Idempotency-Key: fc-$RUN_ID-5"
expect 201; O5=$(field .id)
SAME=$(owner_sql "SELECT (a.patient_id = b.patient_id) || '|' || (a.patient_id = c.patient_id) FROM orders a, orders b, orders c WHERE a.id = '$O1' AND b.id = '$O4' AND c.id = '$O5'")
echo "→ same record for (account, ref) | same across accounts: $SAME"; [[ "$SAME" == "true|false" ]] || fail "keying"
OTHER_PATIENT=$(owner_sql "SELECT patient_id FROM orders WHERE id = '$O5'")
REFUSED=$(pg "$APP_URL" -tA -c "INSERT INTO orders (sender_member_id, sender_kind, patient_id, door, entered_by_actor_type, entered_by, urgency, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, enc_key_fp, status, choice_mode, patient_name, patient_sex, patient_age_years, family_account_ref, family_relationship, patient_is_minor, consent_basis, consent_recorded_at, consent_text_version) VALUES ('$APP_ID', 'APP', '$OTHER_PATIENT', 'API', 'API_KEY', 'x', 'ROUTINE', 'd', 'e', '******0000', 'kf', 'kf', 'AWAITING_PATIENT_CHOICE', 'ASK_PATIENT', 'X', 'MALE', 40, '$ACCOUNT', 'SELF', false, 'SELF', now(), 'v1')" 2>&1)
echo "→ \$ psql (network_app) INSERT a clinic-less order on another account's record → $(grep -oE 'fk_orders_patient_owner' <<<"$REFUSED" | head -1)"
grep -q "fk_orders_patient_owner" <<<"$REFUSED" || fail "the database accepted a cross-account order"

step "lab B declines order 2 → the family 'choose another lab' text; the app re-chooses lab A (send 2, app evidence)"
call POST "/api/v1/lab/orders/$O2/decline" "bearer:$LAB_B_TOKEN" '{"reason":"NO_CAPACITY"}'; expect 200
TEXT=$(latest_message_text "$SHARED" ORDER_CHOOSE_AGAIN); echo "→ text: $(mask <<<"$TEXT")"; no_doctor_words "$TEXT"
call POST "/api/v1/orders/$O2/lab-choice" "key:$APP_KEY" "{\"lab_id\":\"$LAB_A\"}"; expect 422
call POST "/api/v1/orders/$O2/lab-choice" "app:$APP_KEY" "{\"lab_id\":\"$LAB_A\"}"; expect 200
[[ "$(field .status)|$(field .lab.id)|$(field .critical_alert)|$(field .family.relationship)" == "SENT|$LAB_A|null|CHILD" ]] || fail "re-choice"
[[ "$(owner_sql "SELECT seq_no || '|' || evidence FROM order_sends WHERE order_id = '$O2' ORDER BY seq_no DESC LIMIT 1")" == "2|APP_RECORDED_PATIENT_CHOICE" ]] || fail "send 2"
call GET "/api/v1/lab/orders/$O2" "bearer:$LAB_B_TOKEN"; expect 404

# --------------------------------------------------------------------------------------------- results
step "lab A accepts order 1, collects the sample, uploads a PARTIAL report with a comment → the patient's RESULT text; the app's patient view has no comment; /results 403"
for s in accept sample-collected; do call POST "/api/v1/lab/orders/$O1/$s" "bearer:$LAB_A_TOKEN"; expect 200; done
upload "$O1" "bearer:$LAB_A_TOKEN" "$PDF1"; F1="$FILE_ID"
call POST "/api/v1/lab/orders/$O1/reports" "bearer:$LAB_A_TOKEN" "{\"file_id\":\"$F1\",\"tests\":[\"CBC\"],\"comment\":\"Checked by Ravi Familycheck\",\"values\":[{\"test_code\":\"HB\",\"value_quantity\":\"13.4682\",\"unit\":\"g/dL\",\"flag\":\"NORMAL\",\"comment\":\"Bench note Ravi Familycheck\"}]}"
expect 201; R1=$(field .id); remember "Ravi Familycheck"
TEXT=$(latest_message_text "$SHARED" RESULT_READY); grep -q "Some of your lab results from Family Check Lab A - TEST ONLY" <<<"$TEXT" || fail "patient result text"
call GET "/api/v1/orders/$O1/patient-results" "app:$APP_KEY"; expect 200
grep -q "Ravi" <<<"$BODY" && fail "a lab comment reached the app"
[[ "$(field '.reports[0].id')" == "$R1" ]] || fail "patient view"
call GET "/api/v1/orders/$O1/results" "app:$APP_KEY"; expect 403; [[ "$(field .detail.code)" == "FAMILY_APP_PATIENT_VIEW" ]] || fail "clinic view"
for _ in $(seq 1 40); do grep -q "order.report_added" "$HOOKS" && break; sleep 0.5; done
grep -q "order.report_added" "$HOOKS" || fail "no order.report_added webhook"

step "a FINAL report with a value the lab flags critical → COMPLETED; patient (lab phone + seek care), lab ('phone the patient'), app webhook; no admin; lab sees no_doctor, not acknowledged"
upload "$O1" "bearer:$LAB_A_TOKEN" "$PDF2"; F2="$FILE_ID"
call POST "/api/v1/lab/orders/$O1/reports" "bearer:$LAB_A_TOKEN" "{\"file_id\":\"$F2\",\"tests\":[\"HBA1C\",\"LIPID\"],\"values\":[{\"test_code\":\"HBA1C\",\"value_quantity\":\"6.3579\",\"unit\":\"%\",\"flag\":\"HIGH\"},{\"test_code\":\"TG\",\"value_quantity\":\"1942.37\",\"unit\":\"mg/dL\",\"flag\":\"CRITICAL_HIGH\"}]}"
expect 201; R2=$(field .id); [[ "$(field .critical)|$(field .completes_order)" == "true|true" ]] || fail "final report"
TEXT=$(latest_message_text "$SHARED" CRITICAL_RESULT_PATIENT); echo "→ patient: $(mask <<<"$TEXT")"
grep -q "Please contact a doctor today" <<<"$TEXT" && grep -q "If you feel unwell, seek care now." <<<"$TEXT" || fail "patient critical text"
grep -q "${LAB_A_PHONE#+91}" <<<"$TEXT" || fail "no lab phone in the patient's text"
call GET "/api/v1/orders/$O1" "app:$APP_KEY"; expect 200; O1_REF=$(field .short_ref)
grep -qF "lab order $O1_REF" <<<"$TEXT" || fail "the critical text does not name the order's reference $O1_REF (G-5)"
grep -q "All your lab results on this order are ready." <<<"$TEXT" || fail "the critical text does not say the report completed the order (H-6)"
CRIT_LINK=$(grep -oE 'onp_[A-Za-z0-9_-]+' <<<"$TEXT" | head -1); [[ -n "$CRIT_LINK" ]] || fail "no results link in the critical text"
remember "$CRIT_LINK"
call POST /api/v1/patient-links/peek none "{\"token\":\"$CRIT_LINK\"}"; expect 200
sed -E 's/onp_[A-Za-z0-9_-]+//g' <<<"$TEXT" | grep -qE "Familycheck|1942|6.3579|TG|Lipid" && fail "the patient's critical text carries a name, test or value"
LAB_TEXT=$(latest_message_text "$LAB_A_PHONE" CRITICAL_NO_DOCTOR_LAB); echo "→ lab: $(mask <<<"$LAB_TEXT")"
grep -q "Please phone the patient now" <<<"$LAB_TEXT" && grep -q "$APP_TEXT" <<<"$LAB_TEXT" || fail "lab text"
grep -qE "Familycheck|1942|6.3579|TG" <<<"$LAB_TEXT" && fail "the lab's text carries patient data"
[[ "$(owner_sql "SELECT count(*) FROM outgoing_messages WHERE template IN ('CRITICAL_RESULT_ESCALATION', 'CRITICAL_RESULT_DOCTOR', 'CRITICAL_RESULT_DOCTOR_REMINDER') AND created_at > '$RUN_START'")" == "0" ]] || fail "a doctor or admin was paged"
call GET "/api/v1/lab/orders/$O1" "bearer:$LAB_A_TOKEN"; expect 200
[[ "$(field .status)|$(field .no_doctor)|$(field .critical_alert.no_doctor)|$(field .critical_alert.acknowledged_at)" == "COMPLETED|true|true|null" ]] || fail "lab view"
[[ "$(owner_sql "SELECT kind || '|' || (doctor_id IS NULL) FROM critical_alerts WHERE order_id = '$O1'")" == "NO_DOCTOR|true" ]] || fail "alert row"
for _ in $(seq 1 40); do grep -q "order.critical_result" "$HOOKS" && break; sleep 0.5; done
grep -q "order.critical_result" "$HOOKS" || fail "no order.critical_result webhook"

step "the app acknowledges → 'seen in the app' (closes nothing); after the window (≥ 30 s) the lab is reminded ONCE; the operator lists it; the OPERATOR records the contact with a reason"
call POST "/api/v1/orders/$O1/critical-alerts/acknowledge" "app:$APP_KEY"; expect 200
[[ "$(field .acknowledged)|$(field .recorded_as)" == "0|SEEN_IN_APP" ]] || fail "the app's acknowledgement closed the alert (G-6)"
[[ "$(owner_sql "SELECT (acknowledged_at IS NULL) || '|' || seen_in_app_by FROM critical_alerts WHERE order_id = '$O1'")" == "true|fc-holder-1" ]] || fail "seen in the app"
for _ in $(seq 1 90); do
  [[ "$(owner_sql "SELECT count(*) FROM critical_alerts WHERE order_id = '$O1' AND unreached_at IS NOT NULL")" == "1" ]] && break; sleep 2
done
WAITED=$(owner_sql "SELECT round(extract(epoch FROM unreached_at - raised_at)) || '|' || (escalated_at IS NULL) FROM critical_alerts WHERE order_id = '$O1'")
echo "→ seconds before the reminder | never escalated: $WAITED"; [[ "${WAITED#*|}" == "true" && "${WAITED%%|*}" -ge 30 ]] || fail "reminder timing: $WAITED"
latest_message_text "$LAB_A_PHONE" CRITICAL_NO_DOCTOR_LAB_REMINDER >/dev/null
call GET /api/v1/admin/critical-alerts op; expect 200
[[ "$(field '[.items[].order_id] | index("'"$O1"'") != null')" == "true" ]] || fail "not on the operator's list"
SINCE=$(field '.items[] | select(.order_id == "'"$O1"'") | .since')
[[ "$(owner_sql "SELECT raised_at = '$SINCE'::timestamptz FROM critical_alerts WHERE order_id = '$O1'")" == "t" ]] || fail "'since' is not the raise time"
[[ "$(field '.items[] | select(.order_id == "'"$O1"'") | .kind')" == "NO_DOCTOR" ]] || fail "the operator list does not show the alert's kind (H-9)"
sleep 12; [[ "$(count_messages "$LAB_A_PHONE" CRITICAL_NO_DOCTOR_LAB_REMINDER)" == "1" ]] || fail "more than one reminder"
call POST "/api/v1/admin/critical-alerts/$O1/patient-contacted" op '{}'; expect 422
call POST "/api/v1/admin/critical-alerts/$O1/patient-contacted" op '{"reason":"OPERATOR_PHONED_PATIENT"}'; expect 422   # H-9: retired
call POST "/api/v1/admin/critical-alerts/$O1/patient-contacted" op '{"reason":"OPERATOR_CONFIRMED_LAB_REACHED_PATIENT"}'; expect 200
[[ "$(field .acknowledged)" == "1" ]] || fail "operator: patient contacted"
[[ "$(owner_sql "SELECT acknowledged_role || '|' || acknowledged_by || '|' || (escalated_at IS NULL) FROM critical_alerts WHERE order_id = '$O1'")" == "OPERATOR|$ACTOR|true" ]] || fail "closed by the operator"
[[ "$(owner_sql "SELECT detail->>'reason' FROM audit_events WHERE action = 'critical.acknowledged' AND subject_id = '$O1'")" == "OPERATOR_CONFIRMED_LAB_REACHED_PATIENT" ]] || fail "operator closure not audited"
call POST "/api/v1/lab/orders/$O1/critical-alerts/patient-contacted" "bearer:$LAB_A_TOKEN"; expect 409
[[ "$(field .detail.code)" == "ALREADY_ACKNOWLEDGED" ]] || fail "lab after the operator"
call GET /api/v1/admin/critical-alerts op; expect 200
[[ "$(field '[.items[].order_id] | index("'"$O1"'") == null')" == "true" ]] || fail "still on the operator's list"

step "lab A corrects the final report → the correction text names no doctor; the app's order.report_corrected; a partial report on order 2 withdrawn → 'contact <lab> or a doctor'"
owner_sql "UPDATE orders SET result_texted_at = now() - interval '1 hour' WHERE id = '$O1'" >/dev/null   # outside the 10-minute merge window (E-5)
upload "$O1" "bearer:$LAB_A_TOKEN" "$PDF3"; F3="$FILE_ID"
call POST "/api/v1/lab/orders/$O1/reports/$R2/correction" "bearer:$LAB_A_TOKEN" "{\"file_id\":\"$F3\",\"reason\":\"VALUE_ERROR\",\"tests\":[\"HBA1C\",\"LIPID\"],\"values\":[{\"test_code\":\"HBA1C\",\"value_quantity\":\"6.3579\",\"unit\":\"%\",\"flag\":\"HIGH\"}]}"
expect 201; R3=$(field .id)
TEXT=$(latest_message_text "$SHARED" RESULT_CORRECTED); echo "→ text: $(mask <<<"$TEXT")"; no_doctor_words "$TEXT"
for s in accept sample-collected; do call POST "/api/v1/lab/orders/$O2/$s" "bearer:$LAB_A_TOKEN"; expect 200; done
upload "$O2" "bearer:$LAB_A_TOKEN" "$PDF4"; F4="$FILE_ID"
call POST "/api/v1/lab/orders/$O2/reports" "bearer:$LAB_A_TOKEN" "{\"file_id\":\"$F4\",\"tests\":[\"CBC\"],\"values\":[]}"; expect 201; W1=$(field .id)
call POST "/api/v1/lab/orders/$O2/reports/$W1/withdraw" "bearer:$LAB_A_TOKEN" '{"reason":"WRONG_FILE"}'; expect 200
TEXT=$(latest_message_text "$SHARED" RESULT_WITHDRAWN); echo "→ text: $(mask <<<"$TEXT")"
grep -q "Please contact Family Check Lab A - TEST ONLY or a doctor" <<<"$TEXT" || fail "withdrawal text"; no_doctor_words "$TEXT"
for _ in $(seq 1 40); do grep -q "order.report_corrected" "$HOOKS" && grep -q "order.report_withdrawn" "$HOOKS" && break; sleep 0.5; done
grep -q "order.report_corrected" "$HOOKS" && grep -q "order.report_withdrawn" "$HOOKS" || fail "correction/withdrawal webhooks"

step "the app answers ABHA 'yes' for order 1 (FAMILY_APP, key + person; nothing pushed); the patient's link then says 'no' → latest DECLINED"
call GET "/api/v1/orders/$O1/abha" "app:$APP_KEY"; expect 200
[[ "$(field .can_add)|$(field .consent_basis)" == "true|SELF" ]] || fail "ABHA question"
call POST "/api/v1/orders/$O1/abha" "app:$APP_KEY" '{"agree":true}'; expect 200; [[ "$(field .decision)" == "AGREED" ]] || fail "app answer"
ROW=$(owner_sql "SELECT channel || '|' || (api_key_id = '$APP_KEY_ID') || '|' || declared_actor FROM abha_agreements WHERE order_id = '$O1' ORDER BY seq DESC LIMIT 1")
echo "→ stored: $ROW"; [[ "$ROW" == "FAMILY_APP|true|fc-holder-1" ]] || fail "stored app answer"
open_order "$SHARED" RESULT_CORRECTED
call POST /api/v1/patient/order/abha "patient:$PATIENT" '{"agree":false}'; expect 200
[[ "$(owner_sql "SELECT decision || '|' || channel FROM abha_agreements WHERE order_id = '$O1' ORDER BY seq DESC LIMIT 1")" == "DECLINED|ORDER_PHONE_LINK" ]] || fail "latest answer (recorded as the order phone's holder, G-3)"
call GET /api/v1/patient/order "patient:$PATIENT"; expect 200; no_doctor_words "$BODY"

step "the app downloads the CURRENT report (same SHA-256); the superseded one → 404; billing counts order 1 once"
call POST "/api/v1/orders/$O1/results/$R3/download-link" "app:$APP_KEY"; expect 200
LINK_URL=$(field .url); remember "${LINK_URL##*/}"
download "$LINK_URL" "$WORK/got.pdf"; [[ "$STATUS" == "200" && "$(sha "$WORK/got.pdf")" == "$(sha "$PDF3")" ]] || fail "download"
call POST "/api/v1/orders/$O1/results/$R2/download-link" "app:$APP_KEY"; expect 404
(cd "$BACKEND" && .venv/bin/python - "$LAB_A" "$O1" <<'PY'
import asyncio, sys, uuid
from app.db import SessionLocal
from app.results.service import completed_orders
async def main():
    async with SessionLocal() as s:
        ids = [str(u.order_id) for u in await completed_orders(s, uuid.UUID(sys.argv[1]))]
    print(f"→ billable for lab A: order 1 counted {ids.count(sys.argv[2])} time(s)")
    assert ids.count(sys.argv[2]) == 1
asyncio.run(main())
PY
) || fail "billing"

step "H-6: lab A corrects the current report with a value it flags critical → the critical text says the report was CORRECTED (never an identical second alarm)"
upload "$O1" "bearer:$LAB_A_TOKEN" "$PDF4"; F5="$FILE_ID"
call POST "/api/v1/lab/orders/$O1/reports/$R3/correction" "bearer:$LAB_A_TOKEN" "{\"file_id\":\"$F5\",\"reason\":\"VALUE_ERROR\",\"critical\":true,\"tests\":[\"HBA1C\",\"LIPID\"],\"values\":[{\"test_code\":\"HBA1C\",\"value_quantity\":\"6.3579\",\"unit\":\"%\",\"flag\":\"HIGH\"},{\"test_code\":\"TG\",\"value_quantity\":\"1942.37\",\"unit\":\"mg/dL\",\"flag\":\"CRITICAL_HIGH\"}]}"
expect 201; R4=$(field .id)
for _ in $(seq 1 40); do [[ "$(count_messages "$SHARED" CRITICAL_RESULT_PATIENT)" == "2" ]] && break; sleep 0.5; done
[[ "$(count_messages "$SHARED" CRITICAL_RESULT_PATIENT)" == "2" ]] || fail "no second critical text"
TEXT=$(latest_message_text "$SHARED" CRITICAL_RESULT_PATIENT); echo "→ patient: $(mask <<<"$TEXT")"
grep -q "has corrected a lab report on lab order $O1_REF" <<<"$TEXT" || fail "the critical correction does not say 'corrected' (H-6)"
grep -q "See the corrected report here" <<<"$TEXT" || fail "the critical correction's link wording (H-6)"
sed -E 's/onp_[A-Za-z0-9_-]+//g' <<<"$TEXT" | grep -qE "Familycheck|1942|6.3579|TG|Lipid" && fail "the corrected critical text carries a name, test or value"
remember "$(grep -oE 'onp_[A-Za-z0-9_-]+' <<<"$TEXT" | head -1)"
call POST "/api/v1/lab/orders/$O1/critical-alerts/patient-contacted" "bearer:$LAB_A_TOKEN" '' 'X-Actor-Id: lab:bench-1'; expect 200

step "orders per phone: the app's 5th order to the shared phone within the day → 429; nothing created"
BEFORE=$(counts)
call POST /api/v1/orders "app:$APP_KEY" "$(family_body "$SHARED" "${NAMES[0]}" m-self "$ACCOUNT" SELF SELF 41 ASK_PATIENT '' '["TSH"]')" "Idempotency-Key: fc-$RUN_ID-6"
expect 429; [[ "$(field .detail.code)" == "TOO_MANY_ORDERS_FOR_PHONE" ]] || fail "ceiling"
[[ "$(counts)" == "$BEFORE" ]] || fail "the refused order stored something"

step "G-1: a SECOND family app orders to that full phone → 201; a clinic's URGENT order to it → 201; the clinic resends its link → 202"
APP_A_ID="$APP_ID"; APP_A_KEY="$APP_KEY"; APP_A_KEY_ID="$APP_KEY_ID"; APP_A_SECRET="$APP_SECRET"
join_app "Family Check App B – TEST ONLY" "$APP_B_PHONE" family-b
APP_B_ID="$APP_ID"; APP_B_KEY="$APP_KEY"; APP_B_KEY_ID="$APP_KEY_ID"
APP_ID="$APP_A_ID"; APP_KEY="$APP_A_KEY"; APP_KEY_ID="$APP_A_KEY_ID"; APP_SECRET="$APP_A_SECRET"
call POST /api/v1/orders "app:$APP_B_KEY" "$(family_body "$SHARED" "${NAMES[4]}" b-self "fc-b-$RUN_ID" SELF SELF 39 ASK_PATIENT '' '["TSH"]')" "Idempotency-Key: fc-$RUN_ID-b1"
expect 201; OB=$(field .id)
call POST /api/v1/public/sign-up none "{\"kind\":\"CLINIC\",\"legal_name\":\"Family Check Clinic – TEST ONLY\",\"channel\":\"SMS\",\"destination\":\"$CLINIC_PHONE\"}"
expect 202
LINK=$(latest_message_text "$CLINIC_PHONE" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$LINK\",\"data\":{\"kind\":\"CLINIC\",\"legal_name\":\"Family Check Clinic – TEST ONLY\",\"address\":{\"line1\":\"9 Test Lane\",\"city\":\"Bengaluru\",\"state\":\"KA\",\"pincode\":\"560034\"},\"doctors\":[{\"full_name\":\"Dr. Family Check\",\"council\":\"SMC-KA\",\"registration_number\":\"KA/FAM/$(rnd)\"}],\"admin\":{\"full_name\":\"Dr. Family Check\",\"phone\":\"$CLINIC_PHONE\",\"doctor_index\":0}}}"
expect 200; CLINIC_ID=$(field .member_id)
sign_in "$CLINIC_PHONE"; CLINIC_TOKEN="$SESSION"
approve "$CLINIC_ID" "bearer:$CLINIC_TOKEN" OTHER
call GET /api/v1/members/me/doctors "bearer:$CLINIC_TOKEN"; expect 200; DOCTOR_ID=$(field '.items[0].id')
call POST "/api/v1/admin/members/$CLINIC_ID/evidence" op "{\"kind\":\"HPR_LOOKUP\",\"doctor_id\":\"$DOCTOR_ID\",\"document_name\":\"council-lookup.pdf\",\"content_type\":\"application/pdf\",\"size_bytes\":100}"
expect 201; LOOKUP=$(field .id)
call POST "/api/v1/admin/members/$CLINIC_ID/doctors/$DOCTOR_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Council register checked\",\"evidence_ids\":[\"$LOOKUP\"],\"profile_version\":$(version_of "$CLINIC_ID")}"
expect 200
call POST /api/v1/orders "bearer:$CLINIC_TOKEN" "{\"patient\":{\"full_name\":\"${NAMES[0]}\",\"phone\":\"$SHARED\",\"age_years\":41,\"sex\":\"FEMALE\"},\"tests\":[\"TSH\"],\"urgency\":\"URGENT\",\"lab_choice\":{\"mode\":\"ASK_PATIENT\"}}" "Idempotency-Key: fc-$RUN_ID-c1"
expect 201; OC=$(field .id)
call POST "/api/v1/orders/$OC/resend-link" "bearer:$CLINIC_TOKEN" '{}'; expect 202
[[ "$(owner_sql "SELECT count(*) FROM phone_text_holds WHERE sender_member_id IN ('$APP_B_ID', '$CLINIC_ID')")" == "0" ]] || fail "another sender's texts were held"

step "H-4: app B's own actions to one phone stop at its text budget (6 with APP_TEXTS_PER_PHONE_PER_DAY=6): the 7th → 429 TOO_MANY_TEXTS_FOR_PHONE, nothing stored"
call POST /api/v1/orders "app:$APP_B_KEY" "$(family_body "$BUDGET" "${NAMES[4]}" bb-1 "fc-bb1-$RUN_ID" SELF SELF 39 ASK_PATIENT '' '["TSH"]')" "Idempotency-Key: fc-$RUN_ID-bb1"
expect 201; OBB1=$(field .id)
for _ in 1 2; do call POST "/api/v1/orders/$OBB1/resend-link" "app:$APP_B_KEY" '{}'; expect 202; done
call POST /api/v1/orders "app:$APP_B_KEY" "$(family_body "$BUDGET" "${NAMES[4]}" bb-2 "fc-bb2-$RUN_ID" SELF SELF 39 ASK_PATIENT '' '["TSH"]')" "Idempotency-Key: fc-$RUN_ID-bb2"
expect 201; OBB2=$(field .id)
call POST "/api/v1/orders/$OBB2/resend-link" "app:$APP_B_KEY" '{}'; expect 202
call POST "/api/v1/orders/$OBB2/cancel" "app:$APP_B_KEY" '{}'; expect 200          # the 6th text: ORDER_CANCELLED
BEFORE=$(counts); LINKS_BEFORE=$(owner_sql "SELECT count(*) FROM patient_links WHERE order_id = '$OBB1'")
call POST "/api/v1/orders/$OBB1/resend-link" "app:$APP_B_KEY" '{}'; expect 429
[[ "$(field .detail.code)" == "TOO_MANY_TEXTS_FOR_PHONE" ]] || fail "the app's 7th text to one phone was not refused (H-4)"
call POST /api/v1/orders "app:$APP_B_KEY" "$(family_body "$BUDGET" "${NAMES[4]}" bb-3 "fc-bb3-$RUN_ID" SELF SELF 39 ASK_PATIENT '' '["TSH"]')" "Idempotency-Key: fc-$RUN_ID-bb3"
expect 429; [[ "$(field .detail.code)" == "TOO_MANY_TEXTS_FOR_PHONE" ]] || fail "an order over the text budget (H-4)"
[[ "$(counts)" == "$BEFORE" && "$(owner_sql "SELECT count(*) FROM patient_links WHERE order_id = '$OBB1'")" == "$LINKS_BEFORE" ]] || fail "a refused action stored something (H-4)"
sleep 2; [[ "$(cli messages-list --to "$BUDGET" --limit 100 | awk -F'\t' '$3 != "OTP"' | wc -l | tr -d ' ')" == "6" ]] || fail "not exactly 6 texts to the budget phone"

step "J-1 (round 3): at its text budget app B's CANCEL still goes through (200, CANCELLED) WITHOUT a text; the suppression is an order event; the holder's link says 'cancelled' (410)"
OBB1_LINK_ID=$(cli messages-list --to "$BUDGET" --limit 100 | awk -F'\t' '$3 == "ORDER_LINK"' | sed -n 3p | cut -f1)
OBB1_LINK=$(cli messages-show "$OBB1_LINK_ID" | grep -oE 'onp_[A-Za-z0-9_-]+' | head -1); remember "$OBB1_LINK"
call POST /api/v1/patient-links/peek none "{\"token\":\"$OBB1_LINK\"}"; expect 200        # order 1 of app B is open
call POST "/api/v1/orders/$OBB1/cancel" "app:$APP_B_KEY" '{}'; expect 200
[[ "$(field .status)" == "CANCELLED" ]] || fail "the app's cancel at its budget did not cancel (J-1)"
sleep 2; [[ "$(cli messages-list --to "$BUDGET" --limit 100 | awk -F'\t' '$3 != "OTP"' | wc -l | tr -d ' ')" == "6" ]] || fail "a text was sent above the budget (J-1)"
[[ "$(owner_sql "SELECT kind || '|' || reason FROM order_events WHERE order_id = '$OBB1' ORDER BY seq DESC LIMIT 1")" == "TEXT_SUPPRESSED|APP_TEXT_BUDGET" ]] || fail "the suppressed text was not recorded (J-1)"
call POST /api/v1/patient-links/peek none "{\"token\":\"$OBB1_LINK\"}"; expect 410
[[ "$(field .detail.code)" == "ORDER_CANCELLED" ]] || fail "the holder's link does not say the order was cancelled (J-1)"

step "security M-1 (round 3): as the SERVICE role, a delivered 'cancelled' text cannot be redacted and a delivered link text cannot get a new body — only blanked"
CANCELLED_MSG=$(owner_sql "SELECT id FROM outgoing_messages WHERE template = 'ORDER_CANCELLED' AND status = 'DELIVERED' AND created_at > '$RUN_START' LIMIT 1")
LINK_MSG=$(owner_sql "SELECT id FROM outgoing_messages WHERE template = 'ORDER_LINK' AND status = 'DELIVERED' AND redacted_at IS NULL AND created_at > '$RUN_START' LIMIT 1")
[[ -n "$CANCELLED_MSG" && -n "$LINK_MSG" ]] || fail "no delivered texts to probe"
OUT=$(pg "$APP_URL" -tA -c "UPDATE outgoing_messages SET body_encrypted = NULL, redacted_at = now() WHERE id = '$CANCELLED_MSG'" 2>&1)
grep -q "only a text that held a link, code or OTP is redacted" <<<"$OUT" || fail "a non-secret text was redacted: $OUT"
OUT=$(pg "$APP_URL" -tA -c "UPDATE outgoing_messages SET body_encrypted = 'forged', redacted_at = now() WHERE id = '$LINK_MSG'" 2>&1)
grep -q "a redaction blanks the body; it never writes a new one" <<<"$OUT" || fail "a redaction wrote a new body: $OUT"
[[ "$(owner_sql "SELECT (redacted_at IS NULL)::text || '|' || (body_encrypted IS NOT NULL)::text FROM outgoing_messages WHERE id = '$LINK_MSG'")" == "true|true" ]] || fail "the probed text changed"

step "G-3: the app chooses, then re-chooses, a lab for an adult relative's order (their own phone) → each time that phone gets ORDER_SENT with a link"
call POST /api/v1/orders "app:$APP_KEY" "$(family_body "$RELATIVE" "${NAMES[3]}" m-father "$ACCOUNT" PARENT ADULT_PATIENT_AGREED 72 DECIDE_LATER '' '["TSH"]')" "Idempotency-Key: fc-$RUN_ID-r7"
expect 201; O6=$(field .id)
call POST "/api/v1/orders/$O6/lab-choice" "app:$APP_KEY" "{\"lab_id\":\"$LAB_B\"}"; expect 200
TEXT=$(latest_message_text "$RELATIVE" ORDER_SENT); echo "→ text: $(mask <<<"$TEXT")"
grep -q "Your lab order through $APP_TEXT was sent to Family Check Lab B - TEST ONLY" <<<"$TEXT" || fail "the relative was not told of the app's choice"
grep -qE 'onp_[A-Za-z0-9_-]+' <<<"$TEXT" || fail "no link to change it"; no_doctor_words "$TEXT"
remember "$(grep -oE 'onp_[A-Za-z0-9_-]+' <<<"$TEXT" | head -1)"
call POST "/api/v1/orders/$O6/lab-choice" "app:$APP_KEY" "{\"lab_id\":\"$LAB_A\"}"; expect 200   # a re-choice: told again
[[ "$(count_messages "$RELATIVE" ORDER_SENT)" == "2" ]] || fail "the re-choice queued no second text"
TEXT=$(latest_message_text "$RELATIVE" ORDER_SENT); echo "→ text: $(mask <<<"$TEXT")"
grep -q "was sent to Family Check Lab A - TEST ONLY" <<<"$TEXT" || fail "the relative was not told of the app's re-choice"
remember "$(grep -oE 'onp_[A-Za-z0-9_-]+' <<<"$TEXT" | head -1)"

step "H-3: the holder of an adult relative's phone chooses lab B by link → the app's cancel 409; lab B declines → the block lifts: the app re-chooses lab A (the holder is texted) and may cancel"
call POST /api/v1/orders "app:$APP_KEY" "$(family_body "$RELATIVE2" "${NAMES[4]}" m-mother "$ACCOUNT" PARENT ADULT_PATIENT_AGREED 66 ASK_PATIENT '' '["TSH"]')" "Idempotency-Key: fc-$RUN_ID-h3"
expect 201; O7=$(field .id)
open_order "$RELATIVE2" ORDER_LINK
call POST /api/v1/patient/order/choose "patient:$PATIENT" "{\"lab_id\":\"$LAB_B\"}"; expect 200
call POST "/api/v1/orders/$O7/cancel" "app:$APP_KEY" '{}'; expect 409
[[ "$(field .detail.code)" == "PHONE_HOLDER_DECIDED" ]] || fail "the app cancelled the holder's choice (H-3)"
call POST "/api/v1/lab/orders/$O7/decline" "bearer:$LAB_B_TOKEN" '{"reason":"NO_CAPACITY"}'; expect 200
SENT_BEFORE=$(count_messages "$RELATIVE2" ORDER_SENT)
call POST "/api/v1/orders/$O7/lab-choice" "app:$APP_KEY" "{\"lab_id\":\"$LAB_A\"}"; expect 200
for _ in $(seq 1 40); do [[ "$(count_messages "$RELATIVE2" ORDER_SENT)" -gt "$SENT_BEFORE" ]] && break; sleep 0.5; done
TEXT=$(latest_message_text "$RELATIVE2" ORDER_SENT); echo "→ text: $(mask <<<"$TEXT")"
grep -q "was sent to Family Check Lab A - TEST ONLY" <<<"$TEXT" || fail "the holder was not told of the app's choice after the decline"
remember "$(grep -oE 'onp_[A-Za-z0-9_-]+' <<<"$TEXT" | head -1)"
call POST "/api/v1/orders/$O7/cancel" "app:$APP_KEY" '{}'; expect 200

step "the operator suspends the app → a new order 403; order 3 still readable and its webhooks still delivered; the paused notice names the app"
call GET "/api/v1/orders/$O5" "app:$APP_KEY"; expect 200
call POST "/api/v1/admin/members/$APP_ID/suspend" op '{"reason":"OPERATOR_REVIEW"}'; expect 200
call POST /api/v1/orders "app:$APP_KEY" "$(family_body "$OTHER" "${NAMES[3]}" m-two "$OTHER_ACCOUNT" SELF SELF 33 ASK_PATIENT '' '["TSH"]')" "Idempotency-Key: fc-$RUN_ID-7"
expect 403
call GET "/api/v1/orders/$O3" "app:$APP_KEY"; expect 200
call POST "/api/v1/lab/orders/$O3/accept" "bearer:$LAB_A_TOKEN"; expect 200
for _ in $(seq 1 40); do
  [[ "$(owner_sql "SELECT count(*) FROM webhook_deliveries WHERE order_id = '$O3' AND payload->>'status' = 'ACCEPTED' AND status = 'DELIVERED'")" == "1" ]] && break; sleep 0.5
done
[[ "$(owner_sql "SELECT count(*) FROM webhook_deliveries WHERE order_id = '$O3' AND payload->>'status' = 'ACCEPTED' AND status = 'DELIVERED'")" == "1" ]] || fail "suspended app's existing order webhook"
open_order "$OTHER" ORDER_LINK
call GET /api/v1/patient/order "patient:$PATIENT"; expect 200
[[ "$(field .notice)" == "This order can't be sent right now. Please contact the app you ordered through." ]] || fail "paused notice"
open_order "$RELATIVE" ORDER_SENT      # J-4 (round 3): an adult relative's order (the father's, at lab A, not accepted)
call GET /api/v1/patient/order "patient:$PATIENT"; expect 200
[[ "$(field .notice)" == "This order can't be sent right now. Please contact the family member who ordered this for you through $APP_TEXT." ]] || fail "the relative's paused notice (J-4): $(field .notice)"

step "every webhook signature verifies; clinic_id and doctor_id are null; no name, phone, value, OTP, token, account or consent in stored rows or payloads"
for _ in $(seq 1 40); do
  [[ "$(owner_sql "SELECT count(*) FROM webhook_deliveries WHERE status = 'PENDING' AND member_id = '$APP_ID'")" == "0" ]] && break; sleep 0.5
done
EVENTS=$(cd "$ROOT/scripts/verify" && WEBHOOK_SECRET="$APP_SECRET" python3 webhook_receiver.py --verify "$HOOKS" /family) || fail "webhooks: $EVENTS"
echo "→ app: $(head -1 <<<"$EVENTS")"
[[ "$(jq -r 'select(.path == "/family") | .body | fromjson | [.clinic_id, .doctor_id] | map(. == null) | all' "$HOOKS" | sort -u)" == "true" ]] || fail "clinic/doctor ids in a family webhook"
for leaked in "SELF" "CHILD" "PARENT_OR_GUARDIAN" "ADULT_PATIENT_AGREED" "relationship" "consent"; do
  jq -r 'select(.path == "/family") | .body' "$HOOKS" | grep -q "$leaked" && fail "'$leaked' in a webhook body"
done
HITS=0
while IFS= read -r secret; do
  [[ -z "$secret" || ${#secret} -le 3 ]] && continue
  [[ ${#secret} -eq 6 && "$secret" =~ ^[0-9]+$ ]] && continue
  for q in "SELECT detail::text FROM audit_events" "SELECT payload::text FROM outbox_events" \
           "SELECT row_to_json(e)::text FROM order_events e" "SELECT payload::text FROM webhook_deliveries" \
           "SELECT coalesce(response_body::text, '') FROM idempotency_keys"; do
    if [[ "$secret" =~ ^[0-9.]+$ ]]; then
      # a number (a result value): never inside a longer number — "6.3579" is in the timestamp "…:36.357914Z" (plan 07
      # review round 2: a false leak seen in the live run)
      n=$(printf "SELECT count(*) FROM (%s) x(v) WHERE v ~ '(^|[^0-9])%s([^0-9]|\$)';" "$q" "${secret//./\\.}" | pg "$OWNER_URL" -tA -v ON_ERROR_STOP=1)
    else
      n=$(printf "SELECT count(*) FROM (%s) x(v) WHERE strpos(v, '%s') > 0;" "$q" "${secret//\'/\'\'}" | pg "$OWNER_URL" -tA -v ON_ERROR_STOP=1)
    fi
    if [[ "$n" != "0" ]]; then echo "  leak: a secret of length ${#secret} in: ${q%% FROM*} …"; HITS=$((HITS + n)); fi
  done
  if [[ "$secret" =~ ^[0-9.]+$ ]]; then
    grep -qE -- "(^|[^0-9])${secret//./\\.}([^0-9]|\$)" "$HOOKS" && { echo "  leak: a number of length ${#secret} in a webhook body"; HITS=$((HITS + 1)); }
  else
    grep -qF -- "$secret" "$HOOKS" && { echo "  leak: a secret of length ${#secret} in a webhook body"; HITS=$((HITS + 1)); }
  fi
done < "$SECRETS"
[[ "$HITS" == "0" ]] || fail "$HITS leaks"
echo "→ none found"

step "the check's keys revoked (401 after), lab and clinic sessions signed out"
call POST "/api/v1/admin/api-keys/$APP_KEY_ID/revoke" op; expect 200
call GET "/api/v1/orders/$O1" "app:$APP_KEY"; expect 401
call POST "/api/v1/admin/api-keys/$APP_B_KEY_ID/revoke" op; expect 200
call GET "/api/v1/orders/$OB" "app:$APP_B_KEY"; expect 401
for t in "$LAB_A_TOKEN" "$LAB_B_TOKEN" "$CLINIC_TOKEN"; do call POST /api/v1/auth/sign-out "bearer:$t" >/dev/null; done

step "the API and worker logs from this run contain no phone, name, value, OTP, link, key, account ref or secret"
RUN_LOGS="$WORK/run.log"
tail -n +"$((STARTED_LOG_API + 1))" "$API_LOG" > "$RUN_LOGS"; tail -n +"$((STARTED_LOG_WORKER + 1))" "$WORKER_LOG" >> "$RUN_LOGS"
LINES=$(wc -l < "$RUN_LOGS"); [[ "$LINES" -gt 40 ]] || fail "only $LINES log lines — are API_LOG/WORKER_LOG right?"
LEAKS=0
while IFS= read -r secret; do
  [[ -z "$secret" || ${#secret} -le 3 ]] && continue
  if grep -qF -- "$secret" "$RUN_LOGS"; then echo "  leak: a secret of length ${#secret} is in the logs"; LEAKS=$((LEAKS + 1)); fi
done < "$SECRETS"
grep -qE '(oni|ons|onk|onp|onps|onf|whsec)_[A-Za-z0-9_-]{8,}' "$RUN_LOGS" && { echo "  leak: a token-shaped string"; LEAKS=$((LEAKS + 1)); }
echo "→ $LINES log lines checked: $LEAKS leaks"
[[ "$LEAKS" == "0" ]] || fail "secrets in the logs"

echo
echo "FAMILY CHECK PASSED"
