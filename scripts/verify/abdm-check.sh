#!/usr/bin/env bash
# Live check of plan 06 Part A (the ABDM connector) against a RUNNING API, worker, database and MinIO — and the FAKE
# ABDM gateway (tests/fake_abdm, 127.0.0.1 only). NO call goes to any abdm.gov.in host: every ABDM URL points at the fake.
#
# The script STARTS what it needs and stops what it started (DONT-DO #16): the fake gateway on FAKE_PORT (8350), the
# API on API_PORT (8300, must be free) and one worker — both with ABDM switched on against the fake, callback tokens
# verified as RS256 JWTs with the fake's TEST key (fetched from the fake, no secret), a random fake client secret
# (never printed), a quiet period of 0 and a 5-second 1022 back-off. Through the public API, as members, patients
# and the operator would use it:
#   1. health of the API and the fake; the worker is alive; alembic current = heads; the operator's ABDM status;
#   2. lab A (with an HFR id) and lab B join and are approved; a clinic with a doctor and an EHR app join;
#   3. lab A's readiness: NO_HIP_NAME, BRIDGE_NOT_LINKED, NO_DPA → hip name + DPA (audited), the fake's bridge lists
#      lab A as HIP, the bridge check → ready;
#   4. the EHR orders HbA1c at lab A with an ABHA number AND address (digests and masks read back);
#   5. lab A reports with an interpreter, a conclusion and LOINC values; the patient opens the RESULT link and answers
#      AGREED → WAITING_FOR_ABHA_CHECK;
#   6. the fake received ONE SMS_NOTIFY naming the order's phone (compared, never printed);
#   7. the patient verifies the ABHA through M1 (the fake decrypts the RSA-OAEP-SHA1 number) → abha_verified;
#   8. within 10 s: token → link ANSWERED, care context LINKED, one publication row (the root report), status ADDED;
#   9. a correction → CONTEXT_NOTIFY ANSWERED, still one publication;
#  10. consent granted at the fake → the artefact row, event GRANTED, the acknowledgement DONE;
#  11. a record request inside the range → TRANSFERRED; the fake HIU decrypted version 2 only, a structured
#      DiagnosticReport, checksums OK; HI_NOTIFY DONE;
#  12. a request one day wider than the consent → REFUSED (ABDM-1063), nothing pushed;
#  13. revoke → a new request is refused CONSENT_REVOKED;
#  14. chaos: one callback delivered 3× → one inbox row; a foreign X-HIP-ID → DROPPED without a body; no bearer →
#      DROPPED; REVOKE delivered before GRANT on a second consent → REVOKED; the operator's dropped list = metadata only;
#  15. discovery (STRICT_UNLESS_DECLINED): a second order (same phone, another person, M1-verified to her own ABHA,
#      never asked) — the account holder's ABHA → no match; hers (review C-11: an M1-verified address) → a match →
#      link init → the code texted to the ORDER's phone → confirm → LINKED, DISCOVERY_LINK, an ABDM_PHR_LINK answer;
#  16. the second order's report withdrawn WRONG_PATIENT → the operator's linked-then-withdrawn list; a request for it
#      → ERRORED NO_CURRENT_REPORT;
#  17. the first patient says "no" after linking → STOPPED_AFTER_ADDING with the exact text; a request → ERRORED
#      DECLINED;
#  18. (review round 3, spec M-7) Q-15: an order sent with an ABHA number and never checked by code — discovery with
#      ABDM's VERIFIED number binds it (ABDM_LOGIN_DISCOVERY, the number recorded) and links it;
#  19. S-1: an order carrying the SON's ABHA number — the patient's code check is refused ABHA_PERSON_MISMATCH (nothing
#      bound); the EHR corrects the number with PATCH /orders/{id}/abha; the patient's own ABHA binds and links;
#  20. S-2: the EHR sends "agree" with its code check → 422 ABHA_DECISION_PATIENT_ONLY (nothing recorded, the code not
#      used); its GET /orders/{id}/abha shows patient_answered and LINKED, never the answer;
#  21. T-1: an order sent with NO ABHA — a home-made ABHA address (no KYC) named on the results page → 409
#      ABHA_SELF_LINK_NEEDS_KYC; the patient's own ABHA number → bound and linked;
#  22. S-1: the operator marks that order's linked ABHA as the wrong person's (a reason code) → WRONG_PATIENT; a record
#      request for it serves nothing; the EHR may correct the order's ABHA again;
#  23. ABDM-1022 at the fake → the gateway host PAUSED in the status; after the back-off the row is sent;
#  24. the fake stopped → a new order, report and ABHA answer each answer 2xx within 2 s; ledger rows wait; the fake
#      restarted → they are sent;
#  25. the API restarted with ABDM_ENABLED=false → a callback answers 404 ABDM_OFF, verify/start 409; the core works;
#  26. no name, phone, ABHA number or address, OTP, token, dataPushUrl path or secret in the logs (API, worker, fake),
#      audit details, outbox payloads, webhook payloads or the operator's ABDM lists; ERROR lines counted;
#  27. the EHR key revoked (200, then 401); sessions signed out; the fake, API and worker stopped.
# Suite-only (no live step): the sender's PATCH replacing a bound-but-unlinked ABHA (the binding released), the race of a
# PATCH during a code check (ABHA_CHANGED), the age-only ±1-year rule, the replay store on a skewed clock and the clock
# alarm, the inline host pause, a late answer to a last attempt (D-1), the family app's question version.
#
# Needs: OPERATOR_KEY (not revoked here: revoke it yourself last, DONT-DO #58), a migrated database (alembic upgrade
# head), MinIO running, ports API_PORT and FAKE_PORT free. LOG_DIR (default: the temp dir, deleted at exit) keeps api.log, worker.log and
# fake.log. Secrets are never printed.

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BACKEND="$ROOT/backend"
API_PORT="${API_PORT:-8300}"; FAKE_PORT="${FAKE_PORT:-8350}"
API_BASE="http://127.0.0.1:$API_PORT"; FAKE="http://127.0.0.1:$FAKE_PORT"
ACTOR="${ACTOR:-ops:abdm-check}"
: "${OPERATOR_KEY:?OPERATOR_KEY must be set}"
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

umask 077    # review round 1 (P-8): every temp file is the user's alone
WORK="$(mktemp -d)"; BODY_FILE="$WORK/body"; SECRETS="$WORK/secrets"; HOOKS="$WORK/hooks.jsonl"
LOG_DIR="${LOG_DIR:-$WORK}"; mkdir -p "$LOG_DIR"
API_LOG="$LOG_DIR/api.log"; WORKER_LOG="$LOG_DIR/worker.log"; FAKE_LOG="$LOG_DIR/fake.log"
: > "$API_LOG"; : > "$WORKER_LOG"; : > "$FAKE_LOG"; touch "$SECRETS" "$HOOKS"
RECEIVER_PID=""; FAKE_PID=""; API_PID=""; WORKER_PID=""
stop_pid() { [[ -n "$1" ]] && kill -TERM "$1" 2>/dev/null && wait "$1" 2>/dev/null; return 0; }
cleanup() {
  stop_pid "$API_PID"; stop_pid "$WORKER_PID"; stop_pid "$FAKE_PID"; stop_pid "$RECEIVER_PID"
  rm -rf "$WORK"      # review round 1 (P-8): the temp folder always goes (logs stay only in an explicit LOG_DIR)
}
trap cleanup EXIT
remember() { printf '%s\n' "$1" >> "$SECRETS"; }
rnd() { printf '%04d' $(( (RANDOM * 32768 + RANDOM) % 10000 )); }
phone() { printf '+91%s%s%s' "$1" "$(rnd)" "$(rnd | cut -c1-3)"; }
LAB_A_PHONE=$(phone 961); LAB_B_PHONE=$(phone 962); CLINIC_PHONE=$(phone 963); APP_PHONE=$(phone 965)
P1=$(phone 971); P3=$(phone 973); P5=$(phone 975); P6=$(phone 976); P7=$(phone 977)
for p in "$LAB_A_PHONE" "$LAB_B_PHONE" "$CLINIC_PHONE" "$APP_PHONE" "$P1" "$P3" "$P5" "$P6" "$P7"; do remember "${p#+91}"; done
NAME1="Meena Abdmcheck"; NAME2="Bina Abdmcheck"; NAME3="Chitra Abdmcheck"; HOLDER="Ravi Abdmholder"
NAME5="Leela Abdmcheck"; NAME6="Nita Abdmcheck"; NAME7="Asha Abdmcheck"
for n in "$NAME1" "$NAME2" "$NAME3" "$HOLDER" "$NAME5" "$NAME6" "$NAME7" "Abdmcheck"; do remember "$n"; done
# Review round 1 (P-8): a FRESH test ABHA per run (Luhn-valid 14 digits, random addresses), so the script can be run
# again on the same database; the fake's profile is set to it every time the fake starts (start_fake).
abha_number() { python3 -c 'import secrets
d = "91" + "".join(secrets.choice("0123456789") for _ in range(11))
t = sum((lambda x: x - 9 if x > 9 else x)(int(c) * 2) if i % 2 == 0 else int(c) for i, c in enumerate(reversed(d)))
d += str((10 - t % 10) % 10)
print(f"{d[:2]}-{d[2:6]}-{d[6:10]}-{d[10:]}")'; }
ABHA_NUMBER=$(abha_number); ABHA2_NUMBER=$(abha_number)
ABHA3_NUMBER=$(abha_number); ABHA4_NUMBER=$(abha_number); ABHA5_NUMBER=$(abha_number); ABHA6_NUMBER=$(abha_number)
ABHA_SUFFIX="${ABHA_NUMBER: -4}"; ABHA2_SUFFIX="${ABHA2_NUMBER: -4}"
TAG=$(python3 -c 'import secrets, string; print("".join(secrets.choice(string.ascii_lowercase) for _ in range(8)))')
ABHA_ADDRESS="meena.$TAG@sbx"; PHR2_ADDRESS="bina.$TAG@sbx"; HOLDER_ADDRESS="ravi.$TAG@sbx"
LEELA_ADDRESS="leela.$TAG@sbx"; NITA_ADDRESS="nita.$TAG@sbx"; ASHA_ADDRESS="asha.$TAG@sbx"; ASHA_MADE="asha.home.$TAG@sbx"
for v in "$ABHA3_NUMBER" "$ABHA4_NUMBER" "$ABHA5_NUMBER" "$ABHA6_NUMBER"; do remember "${v//-/}"; remember "${v#91-}"; done
for v in "$LEELA_ADDRESS" "$NITA_ADDRESS" "$ASHA_ADDRESS" "$ASHA_MADE"; do remember "$v"; done
for v in "${ABHA_NUMBER//-/}" "${ABHA_NUMBER#91-}" "$ABHA_ADDRESS" "${ABHA2_NUMBER//-/}" "${ABHA2_NUMBER#91-}" \
         "$PHR2_ADDRESS" "$HOLDER_ADDRESS" "$TAG" \
         "6.4271" "fake-link-token-" "fake-token-" "_hiu/push" "x-token-" "t-token-"; do remember "$v"; done
RUN_ID="$(rnd)$(rnd)"
python3 -c 'import secrets; print(secrets.token_urlsafe(24))' > "$WORK/fake-secret"; chmod 600 "$WORK/fake-secret"
remember "$(cat "$WORK/fake-secret")"

STEP=0
fail() { echo "FAILED at step $STEP: $*" >&2; exit 1; }
step() { STEP=$((STEP + 1)); echo; echo "== $STEP. $*"; }
mask() { sed -E 's/(onk|ons|oni|onp|onps|onf|whsec)_[A-Za-z0-9_-]+/\1_…(hidden)/g; s/\+?9?1?9[0-9]{9}/…(phone)/g; s/[A-Z][a-z]+ Abdm(check|holder)/…(patient)/g; s/[a-z.]+@sbx/…@sbx/g; s/91-[0-9]{4}-[0-9]{4}-[0-9]{4}/…(abha)/g'; }
# call METHOD PATH AUTH [JSON] [EXTRA_HEADER] — AUTH: op | none | bearer:<t> | key:<k> | keyactor:<k> | patient:<t>
call() {
  local method="$1" path="$2" auth="$3" data="${4:-}" extra="${5:-}"
  # Review round 1 (P-8): the headers (keys, session tokens) go to curl through a pipe, never a file on disk.
  local hdrs=""
  case "$auth" in
    op) hdrs=$(printf 'X-API-Key: %s\nX-Actor-Id: %s' "$OPERATOR_KEY" "$ACTOR") ;;
    bearer:*) hdrs="Authorization: Bearer ${auth#bearer:}" ;;
    key:*) hdrs="X-API-Key: ${auth#key:}" ;;
    keyactor:*) hdrs=$(printf 'X-API-Key: %s\nX-Actor-Id: ehr:desk-7' "${auth#keyactor:}") ;;
    patient:*) hdrs="X-Patient-Token: ${auth#patient:}" ;;
  esac
  [[ -n "$extra" ]] && hdrs="$hdrs"$'\n'"$extra"
  local args=(-s -o "$BODY_FILE" -w '%{http_code} %{time_total}' -X "$method" "$API_BASE$path")
  [[ -n "$data" ]] && args+=(-H 'Content-Type: application/json' --data-binary @-)
  # the process substitution sits on curl's OWN command line (an fd made in an assignment is closed before curl runs)
  local out; out=$(printf '%s' "$data" | curl "${args[@]}" -H @<(printf '%s\n' "${hdrs:-X-Check: abdm}"))
  STATUS="${out%% *}"; ELAPSED="${out##* }"
  BODY=$(cat "$BODY_FILE")
  local who="${auth%%:*}"; [[ "$who" == "bearer" ]] && who="session"
  echo "\$ curl -X $method $(mask <<<"$path") [$who${extra:+, $(cut -d: -f1 <<<"$extra")}]${data:+ -d '$(mask <<<"$data" | cut -c1-300)'}"
  echo "→ $STATUS (${ELAPSED}s) $(mask <<<"$BODY" | cut -c1-500)"
}
expect() { [[ "$STATUS" == "$1" ]] || fail "expected HTTP $1, got $STATUS"; }
field() { jq -r "$1" <<<"$BODY"; }
fake() {  # fake CONTROL JSON — a control call on the fake gateway (test data only; the answer is not printed)
  echo "\$ curl -X POST <fake>/_control/$1 -d '$(mask <<<"$2" | cut -c1-200)'"
  FAKE_BODY=$(curl -s -X POST "$FAKE/_control/$1" -H 'Content-Type: application/json' --data-binary "$2")
  echo "→ $(jq -c '{status, transaction_id, released, statuses} | with_entries(select(.value != null))' <<<"$FAKE_BODY" 2>/dev/null)"
}
fake_state() { curl -s "$FAKE/_control/state"; }
fake_count() { fake_state | jq "[.requests[] | select(.op == \"$1\")] | length"; }
fake_last_body() { fake_state | jq -c "[.requests[] | select(.op == \"$1\")] | last | .body"; }
wait_until() {  # wait_until SECONDS DESCRIPTION -- COMMAND… (true when COMMAND prints "yes")
  local seconds="$1" what="$2"; shift 3
  local t=0
  while (( t < seconds * 4 )); do [[ "$("$@" 2>/dev/null)" == "yes" ]] && return 0; sleep 0.25; t=$((t + 1)); done
  fail "timed out after ${seconds}s: $what"
}
sql_is() { [[ "$(pg "$OWNER_URL" -tA -c "$1" 2>/dev/null)" == "$2" ]] && echo yes; }
ledger() { owner_sql "SELECT op || ':' || status FROM abdm_requests WHERE $1 ORDER BY seq" | paste -sd, -; }

latest_message_text() {  # latest_message_text PHONE TEMPLATE [NOT_ID] — the newest DELIVERED one (not NOT_ID)
  local id=""
  for _ in $(seq 1 40); do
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
  call POST /api/v1/patient-links/peek none "{\"token\":\"$link\"}"; expect 200
  local before=""; before=$(cli messages-list --to "$1" --limit 10 | awk -F'\t' '$3 == "OTP" {print $1; exit}')
  call POST /api/v1/patient-links/otp none "{\"token\":\"$link\"}"; expect 202; local challenge; challenge=$(field .challenge_id)
  local code; code=$(latest_message_text "$1" OTP "$before" | grep -oE '\b[0-9]{6}\b' | head -1); remember "$code"
  call POST /api/v1/patient-links/verify none "{\"token\":\"$link\",\"challenge_id\":\"$challenge\",\"code\":\"$code\"}"; expect 200
  PATIENT=$(field .access_token); remember "$PATIENT"
}
upload() {  # upload ORDER_ID AUTH FILE → FILE_ID
  STATUS=$(curl -s -o "$BODY_FILE" -w '%{http_code}' -X POST "$API_BASE/api/v1/lab/orders/$1/report-files" \
    -H @<(printf 'Authorization: Bearer %s\nContent-Type: application/pdf\n' "${2#bearer:}") --data-binary @"$3")
  BODY=$(cat "$BODY_FILE"); echo "\$ curl -X POST /api/v1/lab/orders/$1/report-files [session, application/pdf] → $STATUS"
  expect 201; FILE_ID=$(field .file_id)
}
order() {  # order PHONE NAME BIRTH_DATE ABHA_NUMBER|"" ABHA_ADDRESS|"" KEY_SUFFIX → ORDER
  local address="" number=""; [[ -n "$5" ]] && address=",\"abha_address\":\"$5\""
  [[ -n "$4" ]] && number=",\"abha_number\":\"$4\""
  call POST /api/v1/orders "keyactor:$APP_KEY" "{\"patient\":{\"full_name\":\"$2\",\"phone\":\"$1\",\"birth_date\":\"$3\",\"sex\":\"FEMALE\"$number$address},\"tests\":[\"HBA1C\"],\"urgency\":\"ROUTINE\",\"lab_choice\":{\"mode\":\"PATIENT_CHOSE_IN_CLINIC\",\"lab_id\":\"$LAB_A\"},\"clinic_id\":\"$CLINIC_ID\",\"doctor_id\":\"$DOCTOR_ID\"}" "Idempotency-Key: abdm-$RUN_ID-$6"
  expect 201; ORDER=$(field .id)
  for s in accept sample-collected; do call POST "/api/v1/lab/orders/$ORDER/$s" "bearer:$LAB_A_TOKEN"; expect 200; done
}
report() {  # report ORDER VALUE → REPORT (HbA1c with LOINC, an interpreter and a conclusion)
  upload "$1" "bearer:$LAB_A_TOKEN" "$PDF"
  call POST "/api/v1/lab/orders/$1/reports" "bearer:$LAB_A_TOKEN" "{\"file_id\":\"$FILE_ID\",\"tests\":[\"HBA1C\"],\"values\":[{\"test_code\":\"HBA1C\",\"value_quantity\":\"$2\",\"unit\":\"%\",\"reference_high\":\"5.7\",\"flag\":\"HIGH\"}],\"interpreter\":{\"name\":\"Dr. Path Abdmcheck\",\"registration_number\":\"KA/PATH/77\"},\"conclusion\":\"Raised HbA1c; repeat in three months.\"}"
  expect 201; REPORT=$(field .id)
}
profile() {  # profile NUMBER ADDRESS FIRST_NAME YEAR [GENDER] [KYC] — the TEST ABHA the fake's next M1 login verifies
  fake profile "{\"ABHANumber\":\"$1\",\"preferredAbhaAddress\":\"$2\",\"firstName\":\"$3\",\"middleName\":\"\",\"lastName\":\"${7:-Abdmcheck}\",\"gender\":\"${5:-F}\",\"yearOfBirth\":\"$4\",\"kycVerified\":${6:-true}}"
}
start_fake() {
  (cd "$BACKEND" && exec .venv/bin/python -m tests.fake_abdm.server --port "$FAKE_PORT" \
     --our-base-url "http://127.0.0.1:$API_PORT/abdm" --key-file "$WORK/fake-key.pem") >> "$FAKE_LOG" 2>&1 &
  FAKE_PID=$!
  wait_until 15 "the fake gateway starts" -- bash -c "curl -s -o /dev/null -w '%{http_code}' $FAKE/health | grep -q 200 && echo yes"
  echo "→ fake gateway on 127.0.0.1:$FAKE_PORT (pid $FAKE_PID)"
  profile "$ABHA_NUMBER" "$ABHA_ADDRESS" Meena 1984   # this run's ABHA (P-8), with its holder's details (S-1)
}
abdm_env() {  # the ABDM settings for the API and the worker (the secret from a 0600 file, never printed)
  local key; key=$(curl -s "$FAKE/_test/callback-key")
  ABDM_ENV=(ABDM_ENABLED="${1:-true}" ABDM_ENVIRONMENT=sandbox ABDM_GATEWAY_BASE_URL="$FAKE" ABDM_ABHA_BASE_URL="$FAKE"
            ABDM_CLIENT_ID=fake ABDM_CLIENT_SECRET="$(cat "$WORK/fake-secret")"
            ABDM_CALLBACK_PUBLIC_BASE_URL="http://127.0.0.1:$API_PORT/abdm" ABDM_LINK_QUIET_MINUTES=0
            ABDM_CALLBACK_TOKEN_VERIFY=JWT ABDM_CALLBACK_TOKEN_ISSUER="$(jq -r .issuer <<<"$key")"
            ABDM_CALLBACK_TOKEN_AUDIENCE="$(jq -r .audience <<<"$key")"
            ABDM_CALLBACK_TOKEN_PUBLIC_KEYS="$(jq -r .public_key <<<"$key")" ABDM_BACKOFF_1022_SECONDS=5
            ABDM_CONSENT_SIGNATURE_VERIFY=RS256 ABDM_TOKEN_REPLAY_STORE=DATABASE
            ABDM_CONSENT_SIGNATURE_PUBLIC_KEYS="$(jq -r .consent_public_key <<<"$key")"
            ABDM_DISCOVERY_POLICY=STRICT_UNLESS_DECLINED)
}
start_api() {  # start_api [true|false]
  abdm_env "${1:-true}"
  (cd "$BACKEND" && exec env "${ABDM_ENV[@]}" .venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 \
     --port "$API_PORT" --no-access-log) >> "$API_LOG" 2>&1 &
  API_PID=$!
  wait_until 30 "the API starts" -- bash -c "curl -s -o /dev/null -w '%{http_code}' $API_BASE/health | grep -q 200 && echo yes"
  echo "→ API on 127.0.0.1:$API_PORT (pid $API_PID, ABDM_ENABLED=${1:-true})"
}
start_worker() {
  abdm_env true
  (cd "$BACKEND" && exec env "${ABDM_ENV[@]}" .venv/bin/python -m app.outbox.worker) >> "$WORKER_LOG" 2>&1 &
  WORKER_PID=$!
  sleep 2; kill -0 "$WORKER_PID" 2>/dev/null || fail "the worker did not start"
  echo "→ worker (pid $WORKER_PID)"
}

PDF="$WORK/report.pdf"
python3 - "$PDF" <<'PY'
import os, sys
open(sys.argv[1], "wb").write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<< /Type /Catalog >>\nendobj\nstream\n"
                              + os.urandom(40_000) + b"\nendstream\ntrailer\n%%EOF\n")
PY

# ================================================================================================ 1. start
step "start the fake gateway, the API and the worker (ABDM on, against the fake); health; migrations at head; ABDM status"
for port in "$API_PORT" "$FAKE_PORT"; do
  lsof -ti "tcp:$port" -sTCP:LISTEN >/dev/null 2>&1 && fail "port $port is in use: stop that process first"
done
start_fake; start_api true; start_worker
call GET /health none; expect 200
CURRENT=$(cd "$BACKEND" && .venv/bin/alembic current 2>/dev/null | awk '{print $1}' | tail -1)
HEADS=$(cd "$BACKEND" && .venv/bin/alembic heads 2>/dev/null | awk '{print $1}' | tail -1)
echo "→ alembic current $CURRENT, heads $HEADS"; [[ -n "$CURRENT" && "$CURRENT" == "$HEADS" ]] || fail "migrations not at head"
call GET /api/v1/admin/abdm/status op; expect 200
[[ "$(field .enabled)|$(field .environment)|$(field .hosts.gateway)|$(field .hosts.abha)|$(field .callback_token_verify)" == "true|sandbox|OK|OK|JWT" ]] || fail "status"
cli load-catalogue --actor "$ACTOR" >/dev/null; cli load-pincodes --actor "$ACTOR" >/dev/null
HOOK_PORT=$(( 19000 + RANDOM % 1000 ))
python3 "$ROOT/scripts/verify/webhook_receiver.py" "$HOOK_PORT" "$HOOKS" & RECEIVER_PID=$!
sleep 0.5; kill -0 "$RECEIVER_PID" || fail "the receiver did not start"

# ================================================================================================ 2. members
join_lab() {  # join_lab NAME PHONE LAT LON [HFR_ID] → LAB_ID LAB_TOKEN
  call POST /api/v1/admin/invites op "{\"kind\":\"LAB\",\"legal_name\":\"$1\",\"channel\":\"SMS\",\"destination\":\"$2\"}"
  expect 201; LAB_ID=$(field .member_id)
  local link; link=$(latest_message_text "$2" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$link"
  call POST "/api/v1/public/invites/complete" none "{\"token\":\"$link\",\"data\":{\"kind\":\"LAB\",\"legal_name\":\"$1\",
    \"address\":{\"line1\":\"7 Abdm Check Road\",\"city\":\"Bengaluru\",\"district\":\"Bengaluru Urban\",\"state\":\"KA\",\"pincode\":\"560034\"},
    \"ce_registration\":{\"number\":\"KA/CE/ABDM/$(rnd)\",\"state\":\"KA\"},\"location\":{\"latitude\":$3,\"longitude\":$4},
    \"opening_hours\":[{\"day\":\"MON\",\"opens\":\"07:00\",\"closes\":\"20:00\"}],
    \"admin\":{\"full_name\":\"Lab Admin Abdm Check\",\"phone\":\"$2\"}}}"
  expect 200
  sign_in "$2"; LAB_TOKEN="$SESSION"
  if [[ -n "${5:-}" ]]; then call PATCH /api/v1/members/me "bearer:$LAB_TOKEN" "{\"hfr_id\":\"$5\"}"; expect 200; fi
  approve "$LAB_ID" "bearer:$LAB_TOKEN" CE_REGISTRATION
  call PUT /api/v1/members/me/accepting-orders "bearer:$LAB_TOKEN" '{"accepting":true}'; expect 200
  call PUT /api/v1/members/me/tests/HBA1C "bearer:$LAB_TOKEN" '{"price_paise":50000}'; expect 200
}
step "lab A (HFR id given while pending) and lab B join and are approved; a clinic with a doctor and an EHR app join"
HFR_A="IN29$(rnd)$(rnd)"                       # IN + 10 digits (a fresh one per run: earlier runs keep theirs)
join_lab "Abdm Check Lab A – TEST ONLY" "$LAB_A_PHONE" 12.9352 77.6245 "$HFR_A"; LAB_A="$LAB_ID"; LAB_A_TOKEN="$LAB_TOKEN"
join_lab "Abdm Check Lab B – TEST ONLY" "$LAB_B_PHONE" 12.9121 77.6446; LAB_B="$LAB_ID"; LAB_B_TOKEN="$LAB_TOKEN"
call POST /api/v1/public/sign-up none "{\"kind\":\"CLINIC\",\"legal_name\":\"Abdm Check Clinic – TEST ONLY\",\"channel\":\"SMS\",\"destination\":\"$CLINIC_PHONE\"}"
expect 202
LINK=$(latest_message_text "$CLINIC_PHONE" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$LINK\",\"data\":{\"kind\":\"CLINIC\",\"legal_name\":\"Abdm Check Clinic – TEST ONLY\",\"address\":{\"line1\":\"9 Test Lane\",\"city\":\"Bengaluru\",\"state\":\"KA\",\"pincode\":\"560034\"},\"doctors\":[{\"full_name\":\"Dr. Abdm Admin\",\"council\":\"SMC-KA\",\"registration_number\":\"KA/ABDM/$(rnd)\"}],\"admin\":{\"full_name\":\"Dr. Abdm Admin\",\"phone\":\"$CLINIC_PHONE\",\"doctor_index\":0}}}"
expect 200; CLINIC_ID=$(field .member_id)
sign_in "$CLINIC_PHONE"; CLINIC_TOKEN="$SESSION"
approve "$CLINIC_ID" "bearer:$CLINIC_TOKEN" OTHER
call GET /api/v1/members/me/doctors "bearer:$CLINIC_TOKEN"; expect 200; DOCTOR_ID=$(field '.items[0].id')
call POST "/api/v1/admin/members/$CLINIC_ID/evidence" op "{\"kind\":\"HPR_LOOKUP\",\"doctor_id\":\"$DOCTOR_ID\",\"document_name\":\"council-lookup.pdf\",\"content_type\":\"application/pdf\",\"size_bytes\":100}"
expect 201; LOOKUP=$(field .id)
call POST "/api/v1/admin/members/$CLINIC_ID/doctors/$DOCTOR_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Council register checked\",\"evidence_ids\":[\"$LOOKUP\"],\"profile_version\":$(version_of "$CLINIC_ID")}"
expect 200
call POST /api/v1/admin/invites op "{\"kind\":\"APP\",\"legal_name\":\"Abdm Check EHR – TEST ONLY\",\"channel\":\"SMS\",\"destination\":\"$APP_PHONE\"}"
expect 201; APP_ID=$(field .member_id)
APP_LINK=$(latest_message_text "$APP_PHONE" MEMBER_INVITE | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$APP_LINK"
call POST "/api/v1/public/invites/complete" none "{\"token\":\"$APP_LINK\",\"data\":{\"kind\":\"APP\",\"legal_name\":\"Abdm Check EHR – TEST ONLY\",\"app_kind\":\"EHR\",\"webhook_url\":\"http://127.0.0.1:$HOOK_PORT/ehr\"}}"
expect 200
call POST "/api/v1/admin/members/$APP_ID/evidence" op '{"kind":"COMPANY_REGISTRATION","document_name":"mca.pdf","content_type":"application/pdf","size_bytes":100}'
expect 201; APP_EVIDENCE=$(field .id)
call POST "/api/v1/admin/members/$APP_ID/verification" op "{\"decision\":\"APPROVE\",\"note\":\"Checked\",\"evidence_ids\":[\"$APP_EVIDENCE\"],\"profile_version\":$(version_of "$APP_ID")}"
expect 200
call POST "/api/v1/admin/members/$APP_ID/api-keys" op '{"name":"ehr"}'; expect 201
CLAIM=$(latest_message_text "$APP_PHONE" KEY_CLAIM | grep -oE 'oni_[A-Za-z0-9_-]+' | head -1); remember "$CLAIM"
call POST "/api/v1/public/api-key-claims/collect" none "{\"token\":\"$CLAIM\",\"claim\":true}"; expect 201
APP_KEY=$(field .key); APP_KEY_ID=$(field .id); remember "$APP_KEY"
call POST /api/v1/members/me/webhook-secret "key:$APP_KEY"; expect 201; remember "$(field .secret)"
call POST /api/v1/members/me/app-authorisations "bearer:$CLINIC_TOKEN" "{\"app_member_id\":\"$APP_ID\"}"; expect 201

# ================================================================================================ 3. readiness
step "lab A's readiness: three reasons missing → hip name + DPA (audited), the bridge lists lab A as HIP → ready"
call GET /api/v1/admin/abdm/labs op; expect 200
[[ "$(jq -r --arg l "$LAB_A" '.items[] | select(.member_id == $l) | .missing | join(",")' <<<"$BODY")" == "NO_HIP_NAME,BRIDGE_NOT_LINKED,NO_DPA" ]] || fail "readiness before"
call PUT "/api/v1/admin/abdm/labs/$LAB_A" op "{\"hip_name\":\"LabA NET $(rnd | cut -c1-3)\",\"dpa_signed_on\":\"2026-11-20\",\"dpa_reference\":\"DPA-ABDM-$RUN_ID\"}"
expect 200; [[ "$(field '.missing|join(",")')" == "BRIDGE_NOT_LINKED" ]] || fail "after the profile"
HIP_NAME=$(owner_sql "SELECT hip_name FROM lab_abdm_profiles WHERE lab_member_id = '$LAB_A'")
[[ "$(owner_sql "SELECT detail::text FROM audit_events WHERE action = 'abdm.lab_profile_updated' AND subject_id = '$LAB_A'")" == *'"fields": ["hip_name", "dpa_signed_on", "dpa_reference"]'* ]] || fail "audit"
fake bridge-services "{\"services\":[{\"id\":\"$HFR_A\",\"name\":\"Lab A\",\"isHip\":true,\"isHiu\":false,\"active\":true}]}"
call POST /api/v1/admin/abdm/bridge/check op; expect 200; [[ "$(field .labs_as_hip)" -ge 1 ]] || fail "bridge check"
call GET /api/v1/admin/abdm/labs op; expect 200
[[ "$(jq -r --arg l "$LAB_A" '.items[] | select(.member_id == $l) | .ready' <<<"$BODY")" == "true" ]] || fail "lab A not ready"

# ================================================================================================ 4-8. publish
step "the EHR orders HbA1c at lab A with an ABHA number AND address; digests and masks read back"
order "$P1" "$NAME1" "1984-05-01" "$ABHA_NUMBER" "$ABHA_ADDRESS" 1; O1="$ORDER"
ROW=$(owner_sql "SELECT (abha_digest IS NOT NULL) || '|' || abha_mask || '|' || (abha_address_digest IS NOT NULL) || '|' || abha_address_mask FROM orders WHERE id = '$O1'")
echo "→ $ROW"; [[ "$ROW" == "true|XXXX-XXXX-XX-$ABHA_SUFFIX|true|"* && "$ROW" != *"$TAG"* ]] || fail "stored ABHA"

step "lab A reports (interpreter, conclusion, LOINC values); the patient opens the RESULT link and answers AGREED → WAITING_FOR_ABHA_CHECK"
report "$O1" "6.4271"; R1="$REPORT"
[[ "$(field .interpreter.name)" == "Dr. Path Abdmcheck" ]] || fail "interpreter"
open_order "$P1" RESULT_READY; PATIENT1="$PATIENT"
call POST /api/v1/patient/order/abha "patient:$PATIENT1" '{"agree":true}'; expect 200
[[ "$(field .publish_status)" == "WAITING_FOR_ABHA_CHECK" ]] || fail "publish status"
[[ "$(field .message)" == "Thank you. Before the results of this order are added, please confirm your ABHA: ABDM will send a code to the mobile number registered with your ABHA." ]] || fail "message"

step "the fake received ONE SMS_NOTIFY for the order's phone (compared, not printed) naming lab A's HIP"
# Review round 3: counted for THIS order's phone (rows an earlier, interrupted run left queued may reach this run's fake).
wait_until 15 "SMS_NOTIFY reaches the fake" -- bash -c "[[ \$(curl -s $FAKE/_control/state | jq '[.requests[]|select(.op==\"SMS_NOTIFY\" and .body.notification.phoneNo==\"${P1: -10}\")]|length') == 1 ]] && echo yes"
SMS=$(fake_state | jq -c "[.requests[] | select(.op == \"SMS_NOTIFY\" and .body.notification.phoneNo == \"${P1: -10}\")] | last | .body")
[[ "$(jq -r .notification.phoneNo <<<"$SMS")" == "${P1: -10}" && "$(jq -r .notification.hip.id <<<"$SMS")" == "$HFR_A" ]] || fail "SMS_NOTIFY body"
echo "→ phoneNo = the order's phone (…${P1: -2}); hip = lab A ($HFR_A, $(jq -r .notification.hip.name <<<"$SMS"))"

step "the patient verifies the ABHA through M1: start (the fake decrypts the dashed number), confirm with the fake's code"
call POST /api/v1/patient/order/abha/verify/start "patient:$PATIENT1" '{"method":"ABHA_NUMBER"}'; expect 200
ATTEMPT=$(field .attempt_id)
[[ "$(fake_state | jq -r '[.requests[]|select(.op=="ABHA_LOGIN_OTP")]|last|.decrypted.loginId')" == "$ABHA_NUMBER" ]] || fail "the fake could not decrypt the number"
echo "→ the fake decrypted the RSA-OAEP-SHA1 loginId to the dashed ABHA number (not printed)"
call POST /api/v1/patient/order/abha/verify/confirm "patient:$PATIENT1" "{\"attempt_id\":\"$ATTEMPT\",\"otp\":\"123456\"}"; expect 200
[[ "$(field .verified)|$(field .kyc_verified)|$(field .abha.abha_verified)" == "true|true|true" ]] || fail "verify"
ROW=$(owner_sql "SELECT method || '|' || kyc_verified || '|' || abha_mask || '|' || abha_address_mask FROM abha_verifications WHERE order_id = '$O1'")
echo "→ $ROW"; [[ "$ROW" == "M1_ABHA_NUMBER_OTP|true|XXXX-XXXX-XX-$ABHA_SUFFIX|"* ]] || fail "verification row"

step "within 10 s: token → link ANSWERED; the care context LINKED; ONE publication (the root report); the patient sees ADDED"
wait_until 10 "the care context is LINKED" -- sql_is "SELECT state FROM abdm_care_contexts WHERE order_id = '$O1'" LINKED
L=$(ledger "order_id = '$O1' AND op IN ('GENERATE_LINK_TOKEN', 'LINK_CARE_CONTEXT')"); echo "→ $L"
[[ "$L" == "GENERATE_LINK_TOKEN:ANSWERED,LINK_CARE_CONTEXT:ANSWERED" ]] || fail "ledger"
[[ "$(owner_sql "SELECT count(*) || '|' || min(root_report_id::text) FROM abha_publications WHERE order_id = '$O1'")" == "1|$R1" ]] || fail "publication"
call GET /api/v1/patient/order/abha "patient:$PATIENT1"; expect 200; [[ "$(field .publish_status)" == "ADDED" ]] || fail "ADDED"
CC1=$(owner_sql "SELECT c.reference || ' ' || p.reference FROM abdm_care_contexts c JOIN abdm_patient_refs p ON p.id = c.patient_ref_id WHERE c.order_id = '$O1'")
CC1_REF="${CC1%% *}"; CC1_PATIENT="${CC1##* }"
DISPLAY=$(owner_sql "SELECT display FROM abdm_care_contexts WHERE order_id = '$O1'"); echo "→ display: $DISPLAY"
[[ "$DISPLAY" == "Lab report, $HIP_NAME, "* && "$DISPLAY" != *HbA1c* ]] || fail "display"

step "lab A corrects the report → CONTEXT_NOTIFY ANSWERED; still ONE publication"
upload "$O1" "bearer:$LAB_A_TOKEN" "$PDF"
call POST "/api/v1/lab/orders/$O1/reports/$R1/correction" "bearer:$LAB_A_TOKEN" "{\"file_id\":\"$FILE_ID\",\"reason\":\"VALUE_ERROR\",\"tests\":[\"HBA1C\"],\"values\":[{\"test_code\":\"HBA1C\",\"value_quantity\":\"6.4271\",\"unit\":\"%\",\"reference_high\":\"5.7\",\"flag\":\"HIGH\"}],\"interpreter\":{\"name\":\"Dr. Path Abdmcheck\",\"registration_number\":\"KA/PATH/77\"},\"conclusion\":\"Raised HbA1c; repeat in three months.\"}"
expect 201; R1B=$(field .id)
wait_until 10 "CONTEXT_NOTIFY answered" -- sql_is "SELECT status FROM abdm_requests WHERE order_id = '$O1' AND op = 'CONTEXT_NOTIFY'" ANSWERED
[[ "$(owner_sql "SELECT count(*) FROM abha_publications WHERE order_id = '$O1'")" == "1" ]] || fail "counted twice"

# ================================================================================================ 10-13. consent + transfer
now_ts() { python3 -c "from datetime import datetime, timedelta, timezone as z; print((datetime.now(z.utc)+timedelta(days=$1)).strftime('%Y-%m-%dT%H:%M:%S.000Z'))"; }
grant() {  # grant CONSENT_ID CC_REF PATIENT_REF [ABHA_ADDRESS]
  fake consent/grant "{\"consent_id\":\"$1\",\"hip_id\":\"$HFR_A\",\"patient\":\"${4:-$ABHA_ADDRESS}\",\"care_contexts\":[{\"reference\":\"$2\",\"patient_reference\":\"$3\"}],\"date_from\":\"$(now_ts -30)\",\"date_to\":\"$(now_ts 2)\"}"
  wait_until 10 "artefact $1 stored" -- sql_is "SELECT count(*) FROM abdm_consent_artefacts WHERE consent_id = '$1'" 1
}
hi() {  # hi CONSENT_ID FROM_DAYS TO_DAYS → TXN
  fake hi-request "{\"consent_id\":\"$1\",\"hip_id\":\"$HFR_A\",\"date_from\":\"$(now_ts "$2")\",\"date_to\":\"$(now_ts "$3")\"}"
  TXN=$(jq -r .transaction_id <<<"$FAKE_BODY")
  for _ in $(seq 1 60); do
    T=$(pg "$OWNER_URL" -tA -c "SELECT status FROM abdm_hi_transfers WHERE transaction_id = '$TXN'" 2>/dev/null)
    [[ "$T" == "REFUSED" || "$T" == "TRANSFERRED" || "$T" == "FAILED" ]] && break; sleep 0.25
  done
  echo "→ transfer status: $T"
}
step "consent granted at the fake → the artefact row (purpose, HI types, range), event GRANTED, the acknowledgement DONE"
GRANT_SEQ=$(owner_sql "SELECT coalesce(max(seq), 0) FROM abdm_requests")   # P-8: only THIS run's rows (back-to-back runs)
grant "consent-$RUN_ID-1" "$CC1_REF" "$CC1_PATIENT"
ROW=$(owner_sql "SELECT purpose_code || '|' || array_to_string(hi_types, ',') || '|' || (date_from < now()) || '|' || (date_to > now()) || '|' || (data_erase_at > now()) FROM abdm_consent_artefacts WHERE consent_id = 'consent-$RUN_ID-1'")
echo "→ $ROW"; [[ "$ROW" == "CAREMGT|DiagnosticReport|true|true|true" ]] || fail "artefact"
[[ "$(owner_sql "SELECT string_agg(status::text, ',') FROM abdm_consent_events WHERE consent_id = 'consent-$RUN_ID-1'")" == "GRANTED" ]] || fail "event"
wait_until 10 "the acknowledgement" -- sql_is "SELECT string_agg(status::text, ',') FROM abdm_requests WHERE op = 'CONSENT_ON_NOTIFY' AND seq > $GRANT_SEQ" DONE

step "a record request inside the range → TRANSFERRED; the fake HIU decrypted version 2 only (structured), checksums OK; HI_NOTIFY DONE"
hi "consent-$RUN_ID-1" -7 0.04; [[ "$T" == "TRANSFERRED" ]] || fail "transfer"
SUMMARY=$(fake_state | jq -c --arg t "$TXN" '.hiu | {entries: .entries[$t], bundles: .bundles[$t], checksum_failures}')
echo "→ $SUMMARY"
[[ "$(jq -r '.entries' <<<"$SUMMARY")|$(jq -r '.bundles[0].version' <<<"$SUMMARY")|$(jq -r '.checksum_failures' <<<"$SUMMARY")" == "1|2|0" ]] || fail "HIU"
jq -e '.bundles[0].types | index("DiagnosticReport") and index("Observation") and index("DocumentReference")' <<<"$SUMMARY" >/dev/null || fail "not structured"
[[ "$(owner_sql "SELECT hi_status || '|' || array_to_string(root_report_ids, ',') FROM abdm_hi_transfer_items i JOIN abdm_hi_transfers t ON t.id = i.transfer_id WHERE t.transaction_id = '$TXN'")" == "DELIVERED|$R1" ]] || fail "item"
wait_until 10 "HI_NOTIFY" -- sql_is "SELECT r.status FROM abdm_requests r JOIN abdm_hi_transfers t ON t.notify_request_id = r.id WHERE t.transaction_id = '$TXN'" DONE
[[ "$(owner_sql "SELECT push_host FROM abdm_hi_transfers WHERE transaction_id = '$TXN'")" == "127.0.0.1" ]] || fail "push host"

step "a request one day wider than the consent → REFUSED (ABDM-1063); nothing pushed"
BEFORE=$(fake_state | jq '.hiu.transactions')
hi "consent-$RUN_ID-1" -31 0.04; [[ "$T" == "REFUSED" ]] || fail "not refused"
[[ "$(owner_sql "SELECT refuse_code FROM abdm_hi_transfers WHERE transaction_id = '$TXN'")" == "ABDM-1063" ]] || fail "code"
[[ "$(fake_state | jq --arg t "$TXN" '.hiu.entries[$t] // 0')" == "0" ]] || fail "something was pushed"
# the reply leaves through the dispatcher: wait for THIS transaction's answer (a race seen in round 1's live runs)
wait_until 10 "the on-request answer" -- bash -c "curl -s $FAKE/_control/state | jq -e --arg t '$TXN' '[.requests[] | select(.op == \"HI_ON_REQUEST\" and .body.hiRequest.transactionId == \$t)] | length > 0' >/dev/null && echo yes"
[[ "$(fake_state | jq -r --arg t "$TXN" '[.requests[] | select(.op == "HI_ON_REQUEST" and .body.hiRequest.transactionId == $t)] | last | .body | .hiRequest.sessionStatus + "|" + .error.code')" == "ERRORED|ABDM-1063" ]] || fail "on-request"

step "the fake revokes the consent → a new request is refused CONSENT_REVOKED"
fake consent/revoke "{\"consent_id\":\"consent-$RUN_ID-1\",\"hip_id\":\"$HFR_A\"}"
wait_until 10 "REVOKED stored" -- sql_is "SELECT count(*) FROM abdm_consent_events WHERE consent_id = 'consent-$RUN_ID-1' AND status = 'REVOKED'" 1
hi "consent-$RUN_ID-1" -7 0.04; [[ "$T|$(owner_sql "SELECT refuse_code FROM abdm_hi_transfers WHERE transaction_id = '$TXN'")" == "REFUSED|CONSENT_REVOKED" ]] || fail "after revoke"

# ================================================================================================ 14. chaos
step "chaos: a callback 3× → one row; a foreign X-HIP-ID → DROPPED, no body; no bearer → DROPPED; REVOKE before GRANT → REVOKED"
fake chaos '{"duplicate":2}'
DUP_ID=$(uuidgen | tr A-Z a-z)
fake consent/revoke "{\"consent_id\":\"consent-$RUN_ID-dup\",\"hip_id\":\"$HFR_A\",\"request_id\":\"$DUP_ID\"}"
fake chaos '{"duplicate":0}'
wait_until 10 "the repeated notice processed once" -- sql_is "SELECT count(*) FROM abdm_consent_events WHERE consent_id = 'consent-$RUN_ID-dup'" 1
[[ "$(owner_sql "SELECT count(*) FROM abdm_callbacks WHERE request_id = '$DUP_ID'")" == "1" ]] || fail "repeats stored"
[[ "$(fake_state | jq --arg r "$DUP_ID" '[.callbacks[] | select(.status == 202)] | length')" -ge 3 ]] || fail "the fake did not repeat"
fake chaos '{"foreign_hip":"IN9999999999"}'
fake consent/revoke "{\"consent_id\":\"consent-$RUN_ID-foreign\",\"hip_id\":\"$HFR_A\"}"
fake chaos '{"foreign_hip":null,"drop_bearer":true}'
fake consent/revoke "{\"consent_id\":\"consent-$RUN_ID-nobearer\",\"hip_id\":\"$HFR_A\"}"
fake chaos '{"drop_bearer":false,"hold":true}'
fake consent/grant "{\"consent_id\":\"consent-$RUN_ID-2\",\"hip_id\":\"$HFR_A\",\"patient\":\"$ABHA_ADDRESS\",\"care_contexts\":[{\"reference\":\"$CC1_REF\",\"patient_reference\":\"$CC1_PATIENT\"}]}"
fake consent/revoke "{\"consent_id\":\"consent-$RUN_ID-2\",\"hip_id\":\"$HFR_A\"}"
fake release '{"reverse":true}'
wait_until 10 "both notices processed" -- sql_is "SELECT count(*) FROM abdm_consent_events WHERE consent_id = 'consent-$RUN_ID-2'" 2
(cd "$BACKEND" && .venv/bin/python - "consent-$RUN_ID-2" <<'PY'
import asyncio, sys
from app.abdm.consent import artefact_state
from app.db import SessionLocal, dispose_engines
async def main():
    async with SessionLocal() as s:
        st = await artefact_state(s, sys.argv[1])
    await dispose_engines()
    print(f"{st.status}|{st.usable}")
print("→ state of the reordered consent:", end=" "); asyncio.run(main())
PY
) | tee "$WORK/state"; grep -q "REVOKED|False" "$WORK/state" || fail "a late GRANT revived the consent"
call GET "/api/v1/admin/abdm/callbacks?status=DROPPED" op; expect 200
REASONS=$(jq -r '[.items[].drop_reason] | unique | join(",")' <<<"$BODY"); echo "→ drop reasons: $REASONS"
[[ "$REASONS" == *FOREIGN_FACILITY* && "$REASONS" == *NO_BEARER* ]] || fail "dropped list"
[[ "$(owner_sql "SELECT count(*) FROM abdm_callbacks WHERE status = 'DROPPED' AND body_encrypted IS NOT NULL")" == "0" ]] || fail "a dropped body was kept"
[[ "$(jq -r '[.items[0] | keys[]] | join(",")' <<<"$BODY")" == "attempts,callback_id,drop_reason,facility_header,id,kind,last_error,received_at,request_id,response_request_id,status" || "$(jq -r '[.items[0] | keys[]] | join(",")' <<<"$BODY")" == "attempts,drop_reason,facility_header,id,kind,last_error,received_at,request_id,response_request_id,status" ]] || fail "list fields"

# ================================================================================================ 15. discovery
step "discovery: a second order (same phone, another person, M1-verified, never asked); the holder's ABHA → no match; hers → link"
order "$P1" "$NAME2" "1990-02-03" "$ABHA2_NUMBER" "" 2; O2="$ORDER"
report "$O2" "5.1913"; R2="$REPORT"
open_order "$P1" RESULT_READY; PATIENT2="$PATIENT"
profile "$ABHA2_NUMBER" "$PHR2_ADDRESS" Bina 1990
call POST /api/v1/patient/order/abha/verify/start "patient:$PATIENT2" '{"method":"ABHA_NUMBER"}'; expect 200; ATTEMPT=$(field .attempt_id)
call POST /api/v1/patient/order/abha/verify/confirm "patient:$PATIENT2" "{\"attempt_id\":\"$ATTEMPT\",\"otp\":\"123456\"}"; expect 200
profile "$ABHA_NUMBER" "$ABHA_ADDRESS" Meena 1984
[[ "$(owner_sql "SELECT count(*) FROM abdm_care_contexts WHERE order_id = '$O2'")" == "0" ]] || fail "linked before the patient answered"
fake discover "{\"hip_id\":\"$HFR_A\",\"abha_address\":\"$HOLDER_ADDRESS\",\"name\":\"$HOLDER\",\"gender\":\"M\",\"year_of_birth\":1960,\"mobile\":\"${P1: -10}\"}"
wait_until 10 "on-discover" -- bash -c "[[ \$(curl -s $FAKE/_control/state | jq '[.requests[]|select(.op==\"ON_DISCOVER\")]|length') -ge 1 ]] && echo yes"
[[ "$(fake_last_body ON_DISCOVER | jq -r '.error.code // "none"')" == "ABDM-1010" ]] || fail "the holder's profile matched"
fake discover "{\"hip_id\":\"$HFR_A\",\"abha_address\":\"$PHR2_ADDRESS\",\"name\":\"$NAME2\",\"gender\":\"F\",\"year_of_birth\":1990,\"mobile\":\"${P1: -10}\"}"
wait_until 10 "the second on-discover" -- bash -c "[[ \$(curl -s $FAKE/_control/state | jq '[.requests[]|select(.op==\"ON_DISCOVER\")]|length') -ge 2 ]] && echo yes"
FOUND=$(fake_last_body ON_DISCOVER)
[[ "$(jq -r '.patient[0].careContexts | length' <<<"$FOUND")" == "1" ]] || fail "no match for the right profile"
CC2_REF=$(jq -r '.patient[0].careContexts[0].referenceNumber' <<<"$FOUND"); CC2_PATIENT=$(jq -r '.patient[0].referenceNumber' <<<"$FOUND")
[[ "$CC2_REF" == "$(owner_sql "SELECT reference FROM abdm_care_contexts WHERE order_id = '$O2'")" ]] || fail "matched the wrong order"
fake link-init "{\"hip_id\":\"$HFR_A\",\"transaction_id\":\"txn-$RUN_ID\",\"abha_address\":\"$PHR2_ADDRESS\",\"patient_reference\":\"$CC2_PATIENT\",\"care_contexts\":[\"$CC2_REF\"]}"
wait_until 10 "on-init" -- bash -c "[[ \$(curl -s $FAKE/_control/state | jq '[.requests[]|select(.op==\"ON_LINK_INIT\")]|length') -ge 1 ]] && echo yes"
LINK_REF=$(fake_last_body ON_LINK_INIT | jq -r .link.referenceNumber)
TEXT=$(latest_message_text "$P1" ABDM_LINK_OTP); CODE=$(grep -oE '^[0-9]{6}' <<<"$TEXT"); remember "$CODE"
[[ "$TEXT" == "$CODE is your code to add a lab report from $HIP_NAME to your ABHA app. It expires in 5 minutes. Do not share it." ]] || fail "the link text"
echo "→ the ABDM_LINK_OTP text to the ORDER's phone has the exact wording (code hidden)"
fake link-confirm "{\"hip_id\":\"$HFR_A\",\"link_ref\":\"$LINK_REF\",\"otp\":\"$CODE\"}"
wait_until 10 "LINKED by discovery" -- sql_is "SELECT state FROM abdm_care_contexts WHERE order_id = '$O2'" LINKED
[[ "$(owner_sql "SELECT string_agg(method::text, ',' ORDER BY seq) FROM abha_verifications WHERE order_id = '$O2'")" == "M1_ABHA_NUMBER_OTP,DISCOVERY_LINK" ]] || fail "verification"
[[ "$(owner_sql "SELECT channel FROM abha_agreements WHERE order_id = '$O2' ORDER BY seq DESC LIMIT 1")" == "ABDM_PHR_LINK" ]] || fail "the PHR link's answer"
wait_until 10 "on-confirm" -- bash -c "[[ \$(curl -s $FAKE/_control/state | jq '[.requests[]|select(.op==\"ON_LINK_CONFIRM\")]|length') -ge 1 ]] && echo yes"
[[ "$(fake_last_body ON_LINK_CONFIRM | jq -r '.patient[0].careContexts[0].referenceNumber')" == "$CC2_REF" ]] || fail "on-confirm"

# ================================================================================================ 16-17. stopping
step "lab A withdraws the second order's report (WRONG_PATIENT) → listed for the operator; a request → ERRORED NO_CURRENT_REPORT"
call POST "/api/v1/lab/orders/$O2/reports/$R2/withdraw" "bearer:$LAB_A_TOKEN" '{"reason":"WRONG_PATIENT"}'; expect 200
call GET /api/v1/admin/abdm/linked-then-withdrawn op; expect 200
[[ "$(jq -r --arg o "$O2" '.items[] | select(.order_id == $o) | .withdrawal_reason' <<<"$BODY")" == "WRONG_PATIENT" ]] || fail "operator list"
grant "consent-$RUN_ID-3" "$CC2_REF" "$CC2_PATIENT" "$PHR2_ADDRESS"
hi "consent-$RUN_ID-3" -7 0.04
[[ "$(owner_sql "SELECT hi_status || '|' || reason FROM abdm_hi_transfer_items i JOIN abdm_hi_transfers t ON t.id = i.transfer_id WHERE t.transaction_id = '$TXN'")" == "ERRORED|NO_CURRENT_REPORT" ]] || fail "withdrawn served"

step "the first patient says no after linking → STOPPED_AFTER_ADDING with the exact text; a request → ERRORED DECLINED"
# The first patient's session can be replaced meanwhile (a later result text to the same phone carries a new link —
# seen once in round 1's live runs): if so, open order 1's newest RESULT link again and check it IS order 1.
call GET /api/v1/patient/order "patient:$PATIENT1"
if [[ "$STATUS" != "200" ]]; then
  open_order "$P1" RESULT_READY; PATIENT1="$PATIENT"
  call GET /api/v1/patient/order "patient:$PATIENT1"; expect 200
fi
[[ "$(field .id)" == "$O1" ]] || fail "the first patient's session is not for order 1"
call POST /api/v1/patient/order/abha "patient:$PATIENT1" '{"agree":false}'; expect 200
[[ "$(field .publish_status)" == "STOPPED_AFTER_ADDING" ]] || fail "status"
# review round 1 (spec M-2): a later yes resumes, and the ABHA app may keep listing it
[[ "$(field .message)" == "We will not send the results of this order to anyone through ABHA unless you answer yes again. Results already added stay in any ABHA app that has already fetched them, and your ABHA app may keep listing them: ABDM gives us no way to remove them." ]] || fail "text"
call GET /api/v1/admin/abdm/declined-after-link op; expect 200
[[ "$(jq -r --arg o "$O1" '[.items[] | select(.order_id == $o)] | length' <<<"$BODY")" -ge 1 ]] || fail "declined list"
grant "consent-$RUN_ID-4" "$CC1_REF" "$CC1_PATIENT"
hi "consent-$RUN_ID-4" -7 0.04
[[ "$(owner_sql "SELECT hi_status || '|' || reason FROM abdm_hi_transfer_items i JOIN abdm_hi_transfers t ON t.id = i.transfer_id WHERE t.transaction_id = '$TXN'")" == "ERRORED|DECLINED" ]] || fail "declined served"

# ================================================================================================ 18-22. review round 3 (before the fake is stopped and restarted)
discover_count() { fake_count ON_DISCOVER; }
step "Q-15: an order sent with an ABHA number, never checked by code — discovery with ABDM's VERIFIED number binds it and links it"
order "$P5" "$NAME5" "1988-03-04" "$ABHA3_NUMBER" "" 5; O5="$ORDER"
report "$O5" "5.5121"
open_order "$P5" RESULT_READY; PATIENT5="$PATIENT"
call POST /api/v1/patient/order/abha "patient:$PATIENT5" '{"agree":true}'; expect 200
N=$(discover_count)
fake discover "{\"hip_id\":\"$HFR_A\",\"abha_address\":\"$LEELA_ADDRESS\",\"name\":\"$NAME5\",\"gender\":\"F\",\"year_of_birth\":1988,\"mobile\":\"${P5: -10}\",\"abha_number\":\"$ABHA3_NUMBER\"}"
wait_until 10 "on-discover" -- bash -c "[[ \$(curl -s $FAKE/_control/state | jq '[.requests[]|select(.op==\"ON_DISCOVER\")]|length') -gt $N ]] && echo yes"
FOUND=$(fake_last_body ON_DISCOVER)
CC5_REF=$(jq -r '.patient[0].careContexts[0].referenceNumber' <<<"$FOUND"); CC5_PATIENT=$(jq -r '.patient[0].referenceNumber' <<<"$FOUND")
[[ "$CC5_REF" == "$(owner_sql "SELECT reference FROM abdm_care_contexts WHERE order_id = '$O5'")" ]] || fail "discovery did not offer order 5"
N_INIT=$(fake_count ON_LINK_INIT)
fake link-init "{\"hip_id\":\"$HFR_A\",\"transaction_id\":\"txn5-$RUN_ID\",\"abha_address\":\"$LEELA_ADDRESS\",\"patient_reference\":\"$CC5_PATIENT\",\"care_contexts\":[\"$CC5_REF\"]}"
wait_until 10 "on-init" -- bash -c "[[ \$(curl -s $FAKE/_control/state | jq '[.requests[]|select(.op==\"ON_LINK_INIT\")]|length') -gt $N_INIT ]] && echo yes"
LINK_REF=$(fake_last_body ON_LINK_INIT | jq -r .link.referenceNumber)
TEXT=$(latest_message_text "$P5" ABDM_LINK_OTP); CODE=$(grep -oE '^[0-9]{6}' <<<"$TEXT"); remember "$CODE"
fake link-confirm "{\"hip_id\":\"$HFR_A\",\"link_ref\":\"$LINK_REF\",\"otp\":\"$CODE\"}"
wait_until 10 "order 5 LINKED by discovery" -- sql_is "SELECT state FROM abdm_care_contexts WHERE order_id = '$O5'" LINKED
ROW=$(owner_sql "SELECT string_agg(method::text || ':' || coalesce(abha_mask, '-'), ',' ORDER BY seq) FROM abha_verifications WHERE order_id = '$O5'")
echo "→ $(mask <<<"$ROW")"; [[ "$ROW" == "ABDM_LOGIN_DISCOVERY:XXXX-XXXX-XX-${ABHA3_NUMBER: -4}" ]] || fail "the discovery binding does not record ABDM's verified number"

step "S-1: an order carrying the SON's ABHA number — the patient's code check is refused ABHA_PERSON_MISMATCH; the EHR corrects it (PATCH); her own ABHA binds and links"
order "$P6" "$NAME6" "1992-06-07" "$ABHA4_NUMBER" "" 6; O6="$ORDER"
report "$O6" "5.6131"
open_order "$P6" RESULT_READY; PATIENT6="$PATIENT"
call POST /api/v1/patient/order/abha "patient:$PATIENT6" '{"agree":true}'; expect 200
profile "$ABHA4_NUMBER" "$HOLDER_ADDRESS" Ravi 1960 M true Abdmholder
call POST /api/v1/patient/order/abha/verify/start "patient:$PATIENT6" '{"method":"ABHA_NUMBER"}'; expect 200; ATTEMPT=$(field .attempt_id)
call POST /api/v1/patient/order/abha/verify/confirm "patient:$PATIENT6" "{\"attempt_id\":\"$ATTEMPT\",\"otp\":\"123456\"}"; expect 409
[[ "$(field .detail.code)" == "ABHA_PERSON_MISMATCH" ]] || fail "the son's ABHA was not refused"
[[ "$(owner_sql "SELECT count(*) FROM abha_verifications WHERE order_id = '$O6'")" == "0" ]] || fail "something was bound"
call PATCH "/api/v1/orders/$O6/abha" "keyactor:$APP_KEY" "{\"abha_number\":\"$ABHA5_NUMBER\"}" "Idempotency-Key: abdm-$RUN_ID-patch6"; expect 200
[[ "$(field .abha_mask)" == "XXXX-XXXX-XX-${ABHA5_NUMBER: -4}" && "$(field .decision)" == "null" ]] || fail "PATCH answer"
profile "$ABHA5_NUMBER" "$NITA_ADDRESS" Nita 1992
call POST /api/v1/patient/order/abha/verify/start "patient:$PATIENT6" '{"method":"ABHA_NUMBER"}'; expect 200; ATTEMPT=$(field .attempt_id)
call POST /api/v1/patient/order/abha/verify/confirm "patient:$PATIENT6" "{\"attempt_id\":\"$ATTEMPT\",\"otp\":\"123456\"}"; expect 200
wait_until 10 "order 6 LINKED" -- sql_is "SELECT state FROM abdm_care_contexts WHERE order_id = '$O6'" LINKED

step "S-2: the EHR sends agree with its code check → 422 ABHA_DECISION_PATIENT_ONLY; its GET /orders/{id}/abha shows patient_answered, never the answer"
call POST "/api/v1/orders/$O6/abha/verify/start" "keyactor:$APP_KEY" '{"method":"ABHA_NUMBER"}'; expect 200; ATTEMPT=$(field .attempt_id)
BEFORE=$(owner_sql "SELECT count(*) FROM abha_agreements WHERE order_id = '$O6'")
call POST "/api/v1/orders/$O6/abha/verify/confirm" "keyactor:$APP_KEY" "{\"attempt_id\":\"$ATTEMPT\",\"otp\":\"123456\",\"agree\":true}"; expect 422
[[ "$(field .detail.code)" == "ABHA_DECISION_PATIENT_ONLY" ]] || fail "the EHR's agree was not refused"
[[ "$(owner_sql "SELECT count(*) FROM abha_agreements WHERE order_id = '$O6'")" == "$BEFORE" ]] || fail "an answer was recorded"
call GET "/api/v1/orders/$O6/abha" "keyactor:$APP_KEY"; expect 200
[[ "$(field .decision)|$(field .patient_answered)|$(field .abha_binding)" == "null|true|LINKED" ]] || fail "the EHR's ABHA status view"

step "T-1: an order sent with NO ABHA — a home-made ABHA address (no KYC) → 409 ABHA_SELF_LINK_NEEDS_KYC; her own ABHA number → bound and linked"
order "$P7" "$NAME7" "1975-01-02" "" "" 7; O7="$ORDER"
report "$O7" "5.7141"
open_order "$P7" RESULT_READY; PATIENT7="$PATIENT"
profile "" "$ASHA_MADE" Asha 1975 F false
call POST /api/v1/patient/order/abha/verify/start "patient:$PATIENT7" "{\"method\":\"ABHA_ADDRESS\",\"abha_address\":\"$ASHA_MADE\"}"; expect 200; ATTEMPT=$(field .attempt_id)
call POST /api/v1/patient/order/abha/verify/confirm "patient:$PATIENT7" "{\"attempt_id\":\"$ATTEMPT\",\"otp\":\"123456\",\"agree\":true}"; expect 409
[[ "$(field .detail.code)" == "ABHA_SELF_LINK_NEEDS_KYC" ]] || fail "a home-made address was not refused"
profile "$ABHA6_NUMBER" "$ASHA_ADDRESS" Asha 1975
call POST /api/v1/patient/order/abha/verify/start "patient:$PATIENT7" "{\"method\":\"ABHA_NUMBER\",\"abha_number\":\"$ABHA6_NUMBER\"}"; expect 200; ATTEMPT=$(field .attempt_id)
call POST /api/v1/patient/order/abha/verify/confirm "patient:$PATIENT7" "{\"attempt_id\":\"$ATTEMPT\",\"otp\":\"123456\",\"agree\":true}"; expect 200
wait_until 10 "order 7 LINKED" -- sql_is "SELECT state FROM abdm_care_contexts WHERE order_id = '$O7'" LINKED
CC7=$(owner_sql "SELECT c.reference || ' ' || p.reference FROM abdm_care_contexts c JOIN abdm_patient_refs p ON p.id = c.patient_ref_id WHERE c.order_id = '$O7'")

step "S-1: the operator marks order 7's ABHA as the wrong person's → WRONG_PATIENT; a record request serves nothing; the EHR may correct the ABHA again"
call POST "/api/v1/admin/abdm/orders/$O7/wrong-abha" op '{"reason_code":"PATIENT_REPORTED"}'; expect 200
[[ "$(field .care_contexts_marked)|$(field .abdm_unlink)" == "1|NOT_SENT_PART_B" ]] || fail "the wrong-ABHA mark"
[[ "$(owner_sql "SELECT state FROM abdm_care_contexts WHERE order_id = '$O7'")" == "WRONG_PATIENT" ]] || fail "state"
grant "consent-$RUN_ID-7" "${CC7%% *}" "${CC7##* }" "$ASHA_ADDRESS"
hi "consent-$RUN_ID-7" -7 0.04
[[ "$(owner_sql "SELECT hi_status || '|' || reason FROM abdm_hi_transfer_items i JOIN abdm_hi_transfers t ON t.id = i.transfer_id WHERE t.transaction_id = '$TXN'")" == "ERRORED|NOT_OURS" ]] || fail "a wrong-patient record was served"
call PATCH "/api/v1/orders/$O7/abha" "keyactor:$APP_KEY" "{\"abha_number\":\"$ABHA3_NUMBER\"}" "Idempotency-Key: abdm-$RUN_ID-patch7"; expect 200
[[ "$(field .abha_binding)" == "NOT_CONFIRMED" ]] || fail "the order's ABHA is not free again"

# ================================================================================================ 23. throttling
step "ABDM-1022 at the fake → the gateway host PAUSED; after the 5-second back-off the row is sent"
fake error-next '{"op":"BRIDGE_URL","http_status":429,"code":"ABDM-1022"}'
call POST /api/v1/admin/abdm/bridge/url op; expect 201; BR="$(field .request_id)"
wait_until 10 "the host paused" -- bash -c "curl -s -H 'X-API-Key: $OPERATOR_KEY' -H 'X-Actor-Id: $ACTOR' $API_BASE/api/v1/admin/abdm/status | jq -r .hosts.gateway | grep -q PAUSED && echo yes"
echo "→ status: gateway PAUSED"
wait_until 30 "the row sent after the pause" -- sql_is "SELECT status FROM abdm_requests WHERE id = '$BR'" DONE
call GET /api/v1/admin/abdm/status op; expect 200; [[ "$(field .hosts.gateway)" == "OK" ]] || fail "still paused"

# ================================================================================================ 24. ABDM down
step "the fake stopped → a new order, its report and the ABHA answer each answer 2xx within 2 s; ledger rows wait; restarted → sent"
stop_pid "$FAKE_PID"; FAKE_PID=""; echo "→ fake gateway stopped"
order "$P3" "$NAME3" "1979-07-09" "$ABHA_NUMBER" "$ABHA_ADDRESS" 3; O3="$ORDER"; awk -v e="$ELAPSED" 'BEGIN{exit !(e < 2)}' || fail "slow"
report "$O3" "5.8317"; awk -v e="$ELAPSED" 'BEGIN{exit !(e < 2)}' || fail "report slow (${ELAPSED}s)"
open_order "$P3" RESULT_READY; PATIENT3="$PATIENT"
call POST /api/v1/patient/order/abha "patient:$PATIENT3" '{"agree":true}'; expect 200
awk -v e="$ELAPSED" 'BEGIN{exit !(e < 2)}' || fail "answer slow (${ELAPSED}s)"
wait_until 15 "the SMS link waits (tried, not sent)" -- sql_is "SELECT (status = 'QUEUED' AND attempts >= 1)::text FROM abdm_requests WHERE order_id = '$O3' AND op = 'SMS_NOTIFY'" true
echo "→ $(ledger "order_id = '$O3'")"
start_fake
wait_until 60 "sent after the restart" -- sql_is "SELECT status FROM abdm_requests WHERE order_id = '$O3' AND op = 'SMS_NOTIFY'" ANSWERED
echo "→ $(ledger "order_id = '$O3'")"

# ================================================================================================ 25. switched off
step "the API restarted with ABDM_ENABLED=false → a callback 404 ABDM_OFF; verify/start 409 ABDM_OFF; the core works"
stop_pid "$API_PID"; API_PID=""; start_api false
STATUS=$(curl -s -o "$BODY_FILE" -w '%{http_code}' -X POST "$API_BASE/abdm/api/v3/hip/patient/care-context/discover" -H 'Content-Type: application/json' -H "REQUEST-ID: $(uuidgen | tr A-Z a-z)" -d '{}')
BODY=$(cat "$BODY_FILE"); echo "\$ curl -X POST /abdm/api/v3/hip/patient/care-context/discover → $STATUS $BODY"
[[ "$STATUS|$(field .detail.code)" == "404|ABDM_OFF" ]] || fail "callback while off"
call POST /api/v1/patient/order/abha/verify/start "patient:$PATIENT3" '{"method":"ABHA_NUMBER"}'
[[ "$STATUS|$(field .detail.code)" == "409|ABDM_OFF" ]] || fail "verify while off"
order "$P3" "$NAME3" "1979-07-09" "$ABHA_NUMBER" "" 4; O4="$ORDER"
call GET /api/v1/admin/abdm/status op; expect 200; [[ "$(field .enabled)" == "false" ]] || fail "status while off"

# ================================================================================================ 26. leaks
step "no name, phone, ABHA value, OTP, token, push path or secret in logs, audit, outbox, webhooks or the operator's lists"
HITS=0
for path in status labs "callbacks?status=DROPPED" "callbacks?status=FAILED" "requests?status=FAILED" \
            "requests?status=NO_ANSWER" "requests?status=DROPPED_BY_GATE" linked-then-withdrawn declined-after-link; do
  curl -s -H "X-API-Key: $OPERATOR_KEY" -H "X-Actor-Id: $ACTOR" "$API_BASE/api/v1/admin/abdm/$path" >> "$WORK/lists"
done
while IFS= read -r secret; do
  [[ -z "$secret" || ${#secret} -le 3 ]] && continue
  [[ ${#secret} -eq 6 && "$secret" =~ ^[0-9]+$ ]] && continue  # OTPs are stored nowhere (HMAC only); six digits match timestamps
  for q in "SELECT detail::text FROM audit_events" "SELECT payload::text FROM outbox_events" \
           "SELECT payload::text FROM webhook_deliveries" "SELECT coalesce(response_body::text, '') FROM idempotency_keys" \
           "SELECT coalesce(last_error, '') || coalesce(error_code, '') FROM abdm_requests" \
           "SELECT coalesce(last_error, '') || coalesce(request_id, '') FROM abdm_callbacks"; do
    n=$(printf "SELECT count(*) FROM (%s) x(v) WHERE strpos(v, '%s') > 0;" "$q" "${secret//\'/\'\'}" | pg "$OWNER_URL" -tA -v ON_ERROR_STOP=1)
    if [[ "$n" != "0" ]]; then echo "  leak: a secret of length ${#secret} in: ${q%% FROM*} …"; HITS=$((HITS + n)); fi
  done
  for f in "$HOOKS" "$WORK/lists" "$API_LOG" "$WORKER_LOG" "$FAKE_LOG"; do
    grep -qF -- "$secret" "$f" && { echo "  leak: a secret of length ${#secret} in $(basename "$f")"; HITS=$((HITS + 1)); }
  done
done < "$SECRETS"
grep -qE '(oni|ons|onk|onp|onps|onf|whsec)_[A-Za-z0-9_-]{8,}' "$API_LOG" "$WORKER_LOG" && { echo "  leak: a token-shaped string in a log"; HITS=$((HITS + 1)); }
LINES=$(cat "$API_LOG" "$WORKER_LOG" | wc -l | tr -d ' ')
ERRORS=$(cat "$API_LOG" "$WORKER_LOG" "$FAKE_LOG" | grep -c ' ERROR ' || true)
echo "→ $LINES log lines checked, $HITS leaks; ERROR lines: $ERRORS"
[[ "$HITS" == "0" ]] || fail "$HITS leaks"
[[ "$LINES" -gt 40 ]] || fail "only $LINES log lines"

# ================================================================================================ 27. clean up
step "the EHR key revoked (200, then 401); sessions signed out; the fake, the API and the worker stopped"
call POST "/api/v1/admin/api-keys/$APP_KEY_ID/revoke" op; expect 200
call GET "/api/v1/orders/$O1" "key:$APP_KEY"; expect 401
for t in "$LAB_A_TOKEN" "$LAB_B_TOKEN" "$CLINIC_TOKEN"; do call POST /api/v1/auth/sign-out "bearer:$t" >/dev/null; done
stop_pid "$API_PID"; API_PID=""; stop_pid "$WORKER_PID"; WORKER_PID=""; stop_pid "$FAKE_PID"; FAKE_PID=""
echo "→ stopped; logs in $LOG_DIR (api.log, worker.log, fake.log)"
echo "→ ERROR lines in this run's logs: $ERRORS"

echo
echo "ABDM CHECK PASSED (fake gateway only — no call reached ABDM)"
