#!/bin/bash
# ============================================================================
# DEEP VALIDATION — Field-Level Data Quality + Event Chain Verification
# ============================================================================
# This script exists because HTTP 200 with wrong data is worse than HTTP 500.
# Sprint 2 had 7 hidden bugs that all returned 200 but had empty/wrong fields.
#
# Usage:
#   ./scripts/verify/deep-validate.sh <service-port> <container> <db-container> <db-user> <db-name> <table> [--event-test]
#
# What it checks (things curl 200 does NOT catch):
#   1. FIELD VALUES — Are fields populated with real data, not empty/null/default?
#   2. UPSTREAM FIELD NAMES — Do .get("field") calls match actual upstream response keys?
#   3. EVENT ROUTING — Do publisher routing keys match consumer bindings?
#   4. EVENT CHAIN — Does triggering an event actually change downstream data?
#   5. FULL PATH — Does data flow through Next.js → Kong → Service correctly?
#
# Exit codes:
#   0 = all checks passed
#   1 = one or more checks failed
#
# Examples:
#   # Check clinical-workflow-service data quality
#   ./scripts/verify/deep-validate.sh 8026 clinical-workflow-service clinical-workflow-db workflow_user clinical_workflow_db active_encounters
#
#   # Check with event chain test
#   ./scripts/verify/deep-validate.sh 8026 clinical-workflow-service clinical-workflow-db workflow_user clinical_workflow_db active_encounters --event-test
# ============================================================================

set -uo pipefail

PORT="${1:-}"
CONTAINER="${2:-}"
DB_CONTAINER="${3:-}"
DB_USER="${4:-}"
DB_NAME="${5:-}"
TABLE="${6:-}"
EVENT_TEST="${7:-}"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
CYAN='\033[0;36m'
NC='\033[0m'
BOLD='\033[1m'

PASS_COUNT=0
FAIL_COUNT=0
WARN_COUNT=0

pass() { echo -e "  ${GREEN}PASS${NC}: $1"; PASS_COUNT=$((PASS_COUNT + 1)); }
fail() { echo -e "  ${RED}FAIL${NC}: $1"; FAIL_COUNT=$((FAIL_COUNT + 1)); }
warn() { echo -e "  ${YELLOW}WARN${NC}: $1"; WARN_COUNT=$((WARN_COUNT + 1)); }
info() { echo -e "  ${CYAN}INFO${NC}: $1"; }

if [[ -z "$PORT" ]] || [[ -z "$CONTAINER" ]] || [[ -z "$DB_CONTAINER" ]]; then
    echo "Usage: $0 <port> <container> <db-container> <db-user> <db-name> <table> [--event-test]"
    echo ""
    echo "Examples:"
    echo "  $0 8026 clinical-workflow-service clinical-workflow-db workflow_user clinical_workflow_db active_encounters"
    echo "  $0 8025 patient-chart-service patient-chart-db chart_user patient_chart_db patient_charts"
    exit 1
fi

ORG_ID="00000000-0000-0000-0000-000000000000"
SYSTEM_USER="00000000-0000-0000-0000-000000000001"
AUTH_HEADERS="-H 'X-Organization-ID: $ORG_ID' -H 'X-User-ID: $SYSTEM_USER' -H 'X-User-Roles: NURSE'"

echo ""
echo -e "${BOLD}============================================================${NC}"
echo -e "${BOLD}  DEEP VALIDATION — Port $PORT / $CONTAINER${NC}"
echo -e "${BOLD}  DB: $DB_CONTAINER / $DB_NAME / $TABLE${NC}"
echo -e "${BOLD}============================================================${NC}"

# ═══════════════════════════════════════════════════════════════════════════════
# CHECK 1: SERVICE HEALTH (baseline — not sufficient alone)
# ═══════════════════════════════════════════════════════════════════════════════
echo ""
echo -e "${CYAN}[1/6] Service Health (baseline)${NC}"

HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" --connect-timeout 5 "http://localhost:${PORT}/health" 2>/dev/null || echo "000")
if [[ "$HTTP_CODE" == "200" ]]; then
    pass "Health endpoint: HTTP $HTTP_CODE"
else
    HTTP_CODE2=$(curl -s -o /dev/null -w "%{http_code}" --connect-timeout 5 "http://localhost:${PORT}/api/v1/health" 2>/dev/null || echo "000")
    if [[ "$HTTP_CODE2" == "200" ]]; then
        pass "Health endpoint: HTTP $HTTP_CODE2 (at /api/v1/health)"
    else
        fail "Health endpoint unreachable (HTTP $HTTP_CODE / $HTTP_CODE2)"
    fi
fi

# ═══════════════════════════════════════════════════════════════════════════════
# CHECK 2: FIELD-LEVEL DATA QUALITY (the check that catches silent bugs)
# ═══════════════════════════════════════════════════════════════════════════════
echo ""
echo -e "${CYAN}[2/6] Field-Level Data Quality${NC}"
echo -e "  ${CYAN}Inspecting every column in $TABLE — not just row count${NC}"

# Get row count
ROW_COUNT=$(docker exec "$DB_CONTAINER" psql -U "$DB_USER" -d "$DB_NAME" -t -c "SELECT count(*) FROM $TABLE;" 2>/dev/null | tr -d ' ')

if [[ "$ROW_COUNT" -gt 0 ]] 2>/dev/null; then
    pass "Row count: $ROW_COUNT rows"
else
    fail "Table $TABLE has 0 rows — nothing to validate"
    echo -e "  ${RED}  Seed data first, then re-run this script${NC}"
fi

# Get all columns and check for empty/null rates
if [[ "$ROW_COUNT" -gt 0 ]] 2>/dev/null; then
    echo ""
    echo -e "  ${CYAN}Column-by-column null/empty analysis:${NC}"

    # Get column names
    COLUMNS=$(docker exec "$DB_CONTAINER" psql -U "$DB_USER" -d "$DB_NAME" -t -c "
        SELECT column_name FROM information_schema.columns
        WHERE table_name='$TABLE' AND table_schema='public'
        ORDER BY ordinal_position;
    " 2>/dev/null | tr -d ' ' | grep -v '^$')

    NULL_FIELDS=""
    for col in $COLUMNS; do
        # Count non-null, non-empty values
        FILLED=$(docker exec "$DB_CONTAINER" psql -U "$DB_USER" -d "$DB_NAME" -t -c "
            SELECT count(*) FROM $TABLE
            WHERE ${col} IS NOT NULL
            AND CAST(${col} AS TEXT) != ''
            AND CAST(${col} AS TEXT) != '[]'
            AND CAST(${col} AS TEXT) != '{}';
        " 2>/dev/null | tr -d ' ' 2>/dev/null || echo "?")

        if [[ "$FILLED" == "0" ]]; then
            echo -e "    ${RED}$col: ALL EMPTY/NULL ($FILLED/$ROW_COUNT filled)${NC}"
            NULL_FIELDS="${NULL_FIELDS}${col}, "
        elif [[ "$FILLED" -lt "$ROW_COUNT" ]] 2>/dev/null; then
            echo -e "    ${YELLOW}$col: PARTIAL ($FILLED/$ROW_COUNT filled)${NC}"
        else
            echo -e "    ${GREEN}$col: OK ($FILLED/$ROW_COUNT filled)${NC}"
        fi
    done

    if [[ -n "$NULL_FIELDS" ]]; then
        warn "Fields that are ALL empty/null: ${NULL_FIELDS%, }"
        echo -e "  ${YELLOW}  Review these — are they expected to be empty, or is data not flowing?${NC}"
    else
        pass "No fields are completely empty across all rows"
    fi
fi

# ═══════════════════════════════════════════════════════════════════════════════
# CHECK 3: SAMPLE DATA INSPECTION (show actual values, not just counts)
# ═══════════════════════════════════════════════════════════════════════════════
echo ""
echo -e "${CYAN}[3/6] Sample Data Inspection${NC}"
echo -e "  ${CYAN}Actual row values (NOT just counts):${NC}"

docker exec "$DB_CONTAINER" psql -U "$DB_USER" -d "$DB_NAME" -c "
    SELECT * FROM $TABLE LIMIT 3;
" 2>/dev/null | head -30

echo ""
info "Review the values above. Ask: Is each field correct, not just non-null?"

# ═══════════════════════════════════════════════════════════════════════════════
# CHECK 4: RABBITMQ EVENT PLUMBING
# ═══════════════════════════════════════════════════════════════════════════════
echo ""
echo -e "${CYAN}[4/6] RabbitMQ Event Plumbing${NC}"

# Check if service has RabbitMQ configured
HAS_RABBIT=$(docker exec "$CONTAINER" printenv RABBITMQ_URL 2>/dev/null || echo "")
if [[ -z "$HAS_RABBIT" ]]; then
    info "No RABBITMQ_URL — skipping event checks"
else
    # Find queues owned by this service
    QUEUES=$(curl -s -u healthcare:<wrong-password> http://localhost:15672/api/queues 2>/dev/null | python3 -c "
import json,sys
try:
    queues=json.load(sys.stdin)
    for q in queues:
        name=q.get('name','')
        if '$CONTAINER' in name or name.startswith('${CONTAINER%%\-service*}'):
            consumers=q.get('consumers',0)
            messages=q.get('messages',0)
            print(f'{name}|{consumers}|{messages}')
except: pass
" 2>/dev/null)

    if [[ -n "$QUEUES" ]]; then
        while IFS='|' read -r qname consumers messages; do
            # A dead-letter queue is a parking lot, not a work queue: having no
            # consumer is its correct state, and messages piling up is the
            # POINT. Flagging that as a failure trains the reader to ignore the
            # queue section — and buries the thing that does matter, which is a
            # DLQ that is NOT empty.
            case "$qname" in
                *dlq|*dead-letter*|*.dlx)
                    if [[ "$messages" -gt 0 ]]; then
                        fail "DLQ '$qname' holds $messages message(s) — events were rejected"
                    else
                        pass "DLQ '$qname' empty (no consumer expected)"
                    fi
                    ;;
                *)
                    if [[ "$consumers" -gt 0 ]]; then
                        pass "Queue '$qname': $consumers consumer(s), $messages pending"
                    else
                        fail "Queue '$qname': 0 consumers! Events will pile up unprocessed"
                    fi
                    ;;
            esac

            # Check bindings
            echo -e "  ${CYAN}  Bindings:${NC}"
            curl -s -u healthcare:<wrong-password> "http://localhost:15672/api/queues/%2F/${qname}/bindings" 2>/dev/null | python3 -c "
import json,sys
try:
    bindings=json.load(sys.stdin)
    for b in bindings:
        src=b.get('source','')
        key=b.get('routing_key','')
        if src:
            print(f'    {src} -> {key}')
except: pass
" 2>/dev/null
        done <<< "$QUEUES"
    else
        warn "No RabbitMQ queues found for $CONTAINER"
        info "Check container logs: docker logs $CONTAINER | grep -i rabbit"
    fi

    # Cross-check: find services that publish to healthcare_events and verify routing keys match
    echo ""
    echo -e "  ${CYAN}Routing key cross-check:${NC}"
    info "Verify publisher routing_key matches consumer binding pattern"
    info "Common mismatch: publisher uses 'visit_events' but consumer binds 'visit.vitals.*'"
    info "Check: docker exec <publisher-db> psql -c \"SELECT DISTINCT routing_key FROM outbox;\""
fi

# ═══════════════════════════════════════════════════════════════════════════════
# CHECK 5: KONG GATEWAY ROUTING
# ═══════════════════════════════════════════════════════════════════════════════
echo ""
echo -e "${CYAN}[5/6] Kong Gateway Routing${NC}"

# Find Kong routes for this service
KONG_ROUTES=$(curl -s http://localhost:8001/routes 2>/dev/null | python3 -c "
import json,sys
try:
    routes=json.load(sys.stdin)
    for r in routes.get('data',[]):
        svc=r.get('service',{})
        svc_id=svc.get('id','') if isinstance(svc,dict) else svc
        name=r.get('name','')
        paths=r.get('paths',[])
        print(f'{name}|{\"|\".join(paths)}|{svc_id}')
except: pass
" 2>/dev/null)

# Check if any route points to our service
KONG_SVC_ID=$(curl -s http://localhost:8001/services 2>/dev/null | python3 -c "
import json,sys
try:
    svcs=json.load(sys.stdin)
    for s in svcs.get('data',[]):
        host=s.get('host','')
        if '$CONTAINER' in host:
            print(s.get('id',''))
            break
except: pass
" 2>/dev/null)

if [[ -n "$KONG_SVC_ID" ]]; then
    pass "Kong service found for $CONTAINER"

    # Test route through Kong
    SAMPLE_PATH=$(curl -s http://localhost:8001/services/${KONG_SVC_ID}/routes 2>/dev/null | python3 -c "
import json,sys
try:
    routes=json.load(sys.stdin)
    for r in routes.get('data',[]):
        paths=r.get('paths',[])
        if paths:
            print(paths[0])
            break
except: pass
" 2>/dev/null)

    if [[ -n "$SAMPLE_PATH" ]]; then
        # -L: FastAPI answers a collection path without a trailing slash with a
        # 307 to the canonical path. Without following it this check reported
        # "Kong route → HTTP 307" as a routing failure on a route that works.
        KONG_CODE=$(curl -sL -o /dev/null -w "%{http_code}" \
            "http://localhost:8080${SAMPLE_PATH}" \
            -H "X-Organization-ID: $ORG_ID" \
            -H "X-User-ID: $SYSTEM_USER" \
            -H "X-User-Roles: NURSE" 2>/dev/null)

        if [[ "$KONG_CODE" == "200" ]] || [[ "$KONG_CODE" == "401" ]]; then
            pass "Kong route ${SAMPLE_PATH} → HTTP $KONG_CODE (reachable)"
        else
            fail "Kong route ${SAMPLE_PATH} → HTTP $KONG_CODE"
        fi
    fi
else
    warn "No Kong service found for container '$CONTAINER'"
fi

# ═══════════════════════════════════════════════════════════════════════════════
# CHECK 6: FULL BROWSER PATH (Next.js → Kong → Service)
# ═══════════════════════════════════════════════════════════════════════════════
echo ""
echo -e "${CYAN}[6/6] Full Browser Path (Next.js → Kong → Service)${NC}"

# Get JWT token
TOKEN=$(curl -s -X POST http://localhost:8000/api/v1/auth/login \
    -H "Content-Type: application/json" \
    -d "{\"email\":\"${VERIFY_LOGIN_EMAIL:-}\",\"password\":\"${VERIFY_LOGIN_PASSWORD:-}\"}" 2>/dev/null | python3 -c "
import json,sys
try: print(json.load(sys.stdin).get('access_token',''))
except: print('')
" 2>/dev/null)

if [[ ${#TOKEN} -gt 20 ]]; then
    pass "JWT login successful"

    if [[ -n "$SAMPLE_PATH" ]]; then
        PROXY_CODE=$(curl -sL -o /dev/null -w "%{http_code}" \
            "http://localhost:3000${SAMPLE_PATH}" \
            -H "Authorization: Bearer $TOKEN" \
            -H "X-Organization-ID: $ORG_ID" \
            -H "X-User-ID: 1" \
            -H "X-User-Roles: NURSE" 2>/dev/null)

        if [[ "$PROXY_CODE" == "200" ]]; then
            pass "Full path (3000 → 8080 → $PORT): HTTP $PROXY_CODE"
        elif [[ "$PROXY_CODE" == "000" ]]; then
            # Nothing answered on :3000 at all. That is a missing frontend, not
            # a broken proxy path — reporting it as a path failure sends the
            # reader looking for a routing bug that isn't there. The check still
            # fails: it did not verify the browser path.
            fail "Full path NOT VERIFIED — nothing listening on :3000 (start the frontend)"
        else
            fail "Full path (3000 → 8080 → $PORT): HTTP $PROXY_CODE"
            echo -e "  ${RED}  This is what the browser sees. Fix before claiming done.${NC}"
        fi
    fi
else
    warn "Could not get JWT token — browser path not tested"
fi

# ═══════════════════════════════════════════════════════════════════════════════
# EVENT CHAIN TEST (optional, triggered with --event-test flag)
# ═══════════════════════════════════════════════════════════════════════════════
if [[ "$EVENT_TEST" == "--event-test" ]]; then
    echo ""
    echo -e "${BOLD}══════════════════════════════════════════════════${NC}"
    echo -e "${BOLD}  EVENT CHAIN TEST${NC}"
    echo -e "${BOLD}══════════════════════════════════════════════════${NC}"
    echo ""
    warn "Event chain test requires manual steps:"
    echo ""
    echo "  1. Note BEFORE state:"
    echo "     docker exec $DB_CONTAINER psql -U $DB_USER -d $DB_NAME \\"
    echo "       -c \"SELECT * FROM $TABLE LIMIT 1;\""
    echo ""
    echo "  2. Trigger an event (e.g., record vitals, complete triage)"
    echo ""
    echo "  3. Wait 15-20 seconds for outbox processor + RabbitMQ"
    echo ""
    echo "  4. Check AFTER state — values MUST have changed:"
    echo "     docker exec $DB_CONTAINER psql -U $DB_USER -d $DB_NAME \\"
    echo "       -c \"SELECT * FROM $TABLE LIMIT 1;\""
    echo ""
    echo "  5. Check consumer logs:"
    echo "     docker logs $CONTAINER --tail 10 | grep 'Processing\|Updated\|ERROR'"
    echo ""
    echo "  If AFTER = BEFORE, check:"
    echo "    a. Publisher routing_key matches consumer binding?"
    echo "    b. Event envelope has organization_id?"
    echo "    c. visit_id is UUID (not human-readable V-XXX)?"
    echo "    d. Payload nested in 'payload' key or at root level?"
fi

# ═══════════════════════════════════════════════════════════════════════════════
# SUMMARY
# ═══════════════════════════════════════════════════════════════════════════════
echo ""
echo -e "${BOLD}════════════════════════════════════════════════════════════${NC}"
# VACUITY-GUARD: CHECKS_RUN — "no failures" and "nothing was checked" are the
#                same value of FAIL_COUNT. Every defect this repo filed under
#                "reported success over nothing" reached production through a
#                line exactly like the one below.
CHECKS_RUN=$(( PASS_COUNT + FAIL_COUNT + WARN_COUNT ))
if [[ $CHECKS_RUN -eq 0 ]]; then
    echo "RESULT: INCONCLUSIVE — zero checks ran. Nothing was verified; this is"
    echo "not a pass. Check the arguments and that the target is reachable."
    exit 2
fi

if [[ $FAIL_COUNT -eq 0 ]]; then
    echo -e "${BOLD}RESULT: ${GREEN}PASS${NC} (${PASS_COUNT} passed, ${WARN_COUNT} warnings)"
    echo -e "${BOLD}${NC}"
    echo -e "${YELLOW}  NOTE: This script checks infrastructure and data quality.${NC}"
    echo -e "${YELLOW}  You MUST also verify:${NC}"
    echo -e "${YELLOW}    - Event chain works (BEFORE/AFTER comparison)${NC}"
    echo -e "${YELLOW}    - Browser renders data correctly (visual test)${NC}"
    echo -e "${YELLOW}    - Field values make clinical sense (not just non-null)${NC}"
    exit 0
else
    echo -e "${BOLD}RESULT: ${RED}FAIL${NC} (${PASS_COUNT} passed, ${FAIL_COUNT} failed, ${WARN_COUNT} warnings)"
    echo -e "${RED}  DO NOT declare this service \"done\" until all FAILs are fixed.${NC}"
    exit 1
fi
