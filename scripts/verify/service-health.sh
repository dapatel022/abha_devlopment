#!/bin/bash
# ============================================================================
# SERVICE HEALTH VERIFICATION
# ============================================================================
# Usage: ./scripts/verify/service-health.sh <host-port> [container-name]
#
# Checks:
#   1. Health endpoint responds with 200
#   2. Healthcare-auth-lib is installed (if container name provided)
#   3. Required env vars are set (AUTH_SECRET_KEY, SERVICE_API_KEY, SERVICE_NAME)
#   4. AUTH_SECRET_KEY matches the canonical key
#   5. S2S URLs use internal port 8000 (not host-mapped ports)
#   6. Database connection is healthy (from health response)
#   7. RabbitMQ connection (if service uses events)
#
# Exit codes:
#   0 = all checks passed
#   1 = one or more checks failed
#
# Examples:
#   ./scripts/verify/service-health.sh 8002
#   ./scripts/verify/service-health.sh 8002 patient-profile-service
#   ./scripts/verify/service-health.sh 8008 clinical-assessment-service
# ============================================================================

set -euo pipefail

PORT="${1:-}"
CONTAINER="${2:-}"
CANONICAL_AUTH_KEY="${CANONICAL_AUTH_KEY:-set-me}"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color
BOLD='\033[1m'

PASS_COUNT=0
FAIL_COUNT=0
WARN_COUNT=0

pass() { echo -e "  ${GREEN}✓ PASS${NC}: $1"; PASS_COUNT=$((PASS_COUNT + 1)); }
fail() { echo -e "  ${RED}✗ FAIL${NC}: $1"; FAIL_COUNT=$((FAIL_COUNT + 1)); }
warn() { echo -e "  ${YELLOW}⚠ WARN${NC}: $1"; WARN_COUNT=$((WARN_COUNT + 1)); }
info() { echo -e "  ${CYAN}ℹ INFO${NC}: $1"; }

if [[ -z "$PORT" ]]; then
    echo "Usage: $0 <host-port> [container-name]"
    echo ""
    echo "Examples:"
    echo "  $0 8002                           # Health check only"
    echo "  $0 8002 patient-profile-service    # Full check with container inspection"
    echo ""
    echo "Service ports:"
    echo "  8000=Auth  8002=Patient  8003=Visit  8004=Provider  8005=Notification"
    echo "  8006=Scheduling  8007=Medication  8008=Assessment  8009=CDS  8010=MedDocs"
    echo "  8011=AI-Orch  8012=Diagnosis  8013=CarePlan  8014=TaskMgmt  8016=Audit"
    echo "  8018=IntGateway  8019=Org  8020=Search  8021=Billing  8022=Messaging  8023=Reporting"
    exit 1
fi

echo ""
echo -e "${BOLD}══════════════════════════════════════════════════${NC}"
echo -e "${BOLD}  SERVICE HEALTH CHECK — Port $PORT${NC}"
if [[ -n "$CONTAINER" ]]; then
    echo -e "${BOLD}  Container: $CONTAINER${NC}"
fi
echo -e "${BOLD}══════════════════════════════════════════════════${NC}"

# ── CHECK 1: Health endpoint ─────────────────────────────────────────────────
echo ""
echo -e "${CYAN}[1/7] Health Endpoint${NC}"

HEALTH_PATHS=("/health" "/api/v1/health")
HEALTH_OK=false
HEALTH_BODY=""

for path in "${HEALTH_PATHS[@]}"; do
    HTTP_CODE=$(curl -s -o /tmp/health_response.json -w "%{http_code}" \
        --connect-timeout 5 --max-time 10 \
        "http://localhost:${PORT}${path}" 2>/dev/null || echo "000")

    if [[ "$HTTP_CODE" == "200" ]]; then
        HEALTH_OK=true
        HEALTH_BODY=$(cat /tmp/health_response.json 2>/dev/null || echo "{}")
        pass "GET ${path} → HTTP $HTTP_CODE"

        # Parse health response for dependency status
        if echo "$HEALTH_BODY" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('status',''))" 2>/dev/null | grep -qi "healthy\|ok"; then
            pass "Service reports healthy status"
        fi
        break
    fi
done

if [[ "$HEALTH_OK" == "false" ]]; then
    fail "Health endpoint unreachable (tried ${HEALTH_PATHS[*]})"
    echo -e "  ${RED}  Service may not be running. Check: docker ps | grep <service>${NC}"
fi

# ── CHECK 2: Database connection (from health response) ─────────────────────
echo ""
echo -e "${CYAN}[2/7] Database Connection${NC}"

if [[ -n "$HEALTH_BODY" ]]; then
    DB_STATUS=$(echo "$HEALTH_BODY" | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
    # Try common health response patterns
    db = d.get('database', d.get('dependencies', {}).get('database', {}))
    if isinstance(db, dict):
        print(db.get('status', 'unknown'))
    elif isinstance(db, str):
        print(db)
    else:
        print('not_reported')
except:
    print('parse_error')
" 2>/dev/null || echo "parse_error")

    case "$DB_STATUS" in
        healthy|ok|connected|up)
            pass "Database connection: $DB_STATUS"
            ;;
        not_reported)
            info "Database status not in health response"
            ;;
        parse_error)
            info "Could not parse health response for DB status"
            ;;
        *)
            warn "Database status: $DB_STATUS"
            ;;
    esac
else
    info "No health response to check DB status"
fi

# ── CONTAINER CHECKS (only if container name provided) ───────────────────────
if [[ -z "$CONTAINER" ]]; then
    echo ""
    info "Container name not provided — skipping container-level checks"
    info "Run with container name for full check: $0 $PORT <container-name>"
else
    # Verify container is running
    if ! docker ps --format '{{.Names}}' 2>/dev/null | grep -q "^${CONTAINER}$"; then
        echo ""
        fail "Container '$CONTAINER' is not running"
        echo -e "  ${RED}  Check: docker ps -a | grep $CONTAINER${NC}"
        echo ""
        echo -e "${BOLD}RESULT: ${RED}FAIL${NC} (${PASS_COUNT} passed, ${FAIL_COUNT} failed, ${WARN_COUNT} warnings)"
        exit 1
    fi

    # ── CHECK 3: Healthcare-auth-lib installed ───────────────────────────────
    echo ""
    echo -e "${CYAN}[3/7] Healthcare Auth Library${NC}"

    AUTH_LIB=$(docker exec "$CONTAINER" pip show healthcare-auth-lib 2>/dev/null || echo "")
    if [[ -n "$AUTH_LIB" ]]; then
        AUTH_VER=$(echo "$AUTH_LIB" | grep "^Version:" | awk '{print $2}')
        pass "healthcare-auth-lib installed (v${AUTH_VER:-unknown})"
    else
        fail "healthcare-auth-lib NOT installed"
        echo -e "  ${RED}  Fix: Check Dockerfile or entrypoint installs it${NC}"
    fi

    # Check setup_healthcare_auth is called
    SETUP_CALL=$(docker exec "$CONTAINER" grep -r "setup_healthcare_auth" /app/main.py /app/app/main.py 2>/dev/null || echo "")
    if [[ -n "$SETUP_CALL" ]]; then
        pass "setup_healthcare_auth() called in main.py"
    else
        # Some services use different entry points
        SETUP_CALL2=$(docker exec "$CONTAINER" grep -r "setup_healthcare_auth" /app/ --include="*.py" -l 2>/dev/null || echo "")
        if [[ -n "$SETUP_CALL2" ]]; then
            pass "setup_healthcare_auth() found in: $(echo $SETUP_CALL2 | tr '\n' ' ')"
        else
            fail "setup_healthcare_auth() not called anywhere"
        fi
    fi

    # ── CHECK 4: Required environment variables ──────────────────────────────
    echo ""
    echo -e "${CYAN}[4/7] Environment Variables${NC}"

    REQUIRED_VARS=("AUTH_SECRET_KEY" "SERVICE_NAME" "SERVICE_API_KEY")
    for var in "${REQUIRED_VARS[@]}"; do
        VAL=$(docker exec "$CONTAINER" printenv "$var" 2>/dev/null || echo "")
        if [[ -n "$VAL" ]]; then
            # Don't print actual secret values, just confirm they're set
            if [[ "$var" == "SERVICE_NAME" ]]; then
                pass "$var = $VAL"
            else
                pass "$var is set (${#VAL} chars)"
            fi
        else
            fail "$var is NOT set"
        fi
    done

    # ── CHECK 5: AUTH_SECRET_KEY matches canonical key ───────────────────────
    echo ""
    echo -e "${CYAN}[5/7] Auth Key Consistency${NC}"

    ACTUAL_KEY=$(docker exec "$CONTAINER" printenv AUTH_SECRET_KEY 2>/dev/null || echo "")
    if [[ "$ACTUAL_KEY" == "$CANONICAL_AUTH_KEY" ]]; then
        pass "AUTH_SECRET_KEY matches canonical key"
    elif [[ -n "$ACTUAL_KEY" ]]; then
        fail "AUTH_SECRET_KEY does NOT match canonical key"
        echo -e "  ${RED}  Expected: ${CANONICAL_AUTH_KEY:0:20}...${NC}"
        echo -e "  ${RED}  Actual:   ${ACTUAL_KEY:0:20}...${NC}"
        echo -e "  ${RED}  Fix: Update .env AND docker-compose.yml, then recreate container${NC}"
    else
        fail "AUTH_SECRET_KEY is not set at all"
    fi

    # ── CHECK 6: S2S URLs use internal port 8000 ────────────────────────────
    echo ""
    echo -e "${CYAN}[6/7] S2S URL Port Check${NC}"

    # Get all env vars that look like service URLs
    S2S_URLS=$(docker exec "$CONTAINER" env 2>/dev/null | grep -E "_URL=|_SERVICE_URL=" | grep -v "DATABASE_URL\|RABBITMQ_URL\|REDIS_URL\|AUTH_SERVICE_URL\|SUPERTOKENS" || echo "")
    S2S_OK=true

    if [[ -n "$S2S_URLS" ]]; then
        while IFS= read -r line; do
            VAR_NAME=$(echo "$line" | cut -d= -f1)
            VAR_VAL=$(echo "$line" | cut -d= -f2-)

            # Check if URL contains a port that's NOT 8000
            if echo "$VAR_VAL" | grep -qE ":[0-9]{4}" && ! echo "$VAR_VAL" | grep -qE ":8000"; then
                BAD_PORT=$(echo "$VAR_VAL" | grep -oE ":[0-9]{4}" | head -1)
                fail "$VAR_NAME uses host port $BAD_PORT (should be :8000)"
                echo -e "  ${RED}  Current: $VAR_VAL${NC}"
                echo -e "  ${RED}  Fix: Change port to 8000 (internal container port)${NC}"
                S2S_OK=false
            fi
        done <<< "$S2S_URLS"

        if [[ "$S2S_OK" == "true" ]]; then
            pass "All S2S URLs use internal port 8000"
        fi
    else
        info "No S2S service URLs found in environment"
    fi

    # ── CHECK 7: RabbitMQ connection ─────────────────────────────────────────
    echo ""
    echo -e "${CYAN}[7/7] RabbitMQ Connection${NC}"

    RABBIT_URL=$(docker exec "$CONTAINER" printenv RABBITMQ_URL 2>/dev/null || echo "")
    RABBIT_HOST=$(docker exec "$CONTAINER" printenv RABBITMQ_HOST 2>/dev/null || echo "")

    if [[ -n "$RABBIT_URL" ]] || [[ -n "$RABBIT_HOST" ]]; then
        # Check if RabbitMQ password is correct (common bug: healthcare vs <wrong-password>)
        if echo "$RABBIT_URL" | grep -q "<wrong-password>"; then
            fail "RabbitMQ URL has wrong password '<wrong-password>' (should be 'healthcare')"
        elif [[ -n "$RABBIT_URL" ]]; then
            pass "RabbitMQ URL configured"
        fi

        # Check if docker-compose.yml has a DIFFERENT RabbitMQ URL than .env
        # (common bug: docker-compose overrides .env)
        info "Verify RabbitMQ URL isn't overridden in docker-compose.yml"
    else
        info "No RabbitMQ configuration (service may not use events)"
    fi
fi

# ── SUMMARY ──────────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}──────────────────────────────────────────────────${NC}"

# VACUITY-GUARD: CHECKS_RUN — success here is "FAIL_COUNT is 0", which is also
#                true when every probe was skipped. A service that answered
#                nothing at all would print RESULT: PASS (0 passed).
CHECKS_RUN=$(( PASS_COUNT + FAIL_COUNT + WARN_COUNT ))
if [[ $CHECKS_RUN -eq 0 ]]; then
    echo -e "${BOLD}RESULT: ${RED}INCONCLUSIVE${NC} — zero checks ran against this"
    echo "service. Nothing was verified; this is not a pass."
    exit 2
fi

if [[ $FAIL_COUNT -eq 0 ]]; then
    echo -e "${BOLD}RESULT: ${GREEN}PASS${NC} (${PASS_COUNT} passed, ${WARN_COUNT} warnings)"
    exit 0
else
    echo -e "${BOLD}RESULT: ${RED}FAIL${NC} (${PASS_COUNT} passed, ${FAIL_COUNT} failed, ${WARN_COUNT} warnings)"
    exit 1
fi
