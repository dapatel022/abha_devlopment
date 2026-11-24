#!/bin/bash
# ============================================================================
# ALL SERVICES HEALTH CHECK
# ============================================================================
# Usage: ./scripts/verify/all-services.sh [--containers] [--quick]
#
# Checks all 22 services + shared infrastructure:
#   - Health endpoint for each service
#   - SuperTokens, Redis, RabbitMQ availability
#   - Docker container status (with --containers flag)
#   - Database connectivity (from health response)
#
# Flags:
#   --containers   Also show docker container status for each service
#   --quick        Only check health endpoints (skip infra checks)
#   --json         Output as JSON (for programmatic use)
#
# Exit codes:
#   0 = all services healthy
#   1 = one or more services unhealthy
#
# Examples:
#   ./scripts/verify/all-services.sh
#   ./scripts/verify/all-services.sh --containers
#   ./scripts/verify/all-services.sh --quick
# ============================================================================

set -euo pipefail

SHOW_CONTAINERS=false
QUICK_MODE=false
JSON_MODE=false

for arg in "$@"; do
    case "$arg" in
        --containers) SHOW_CONTAINERS=true ;;
        --quick) QUICK_MODE=true ;;
        --json) JSON_MODE=true ;;
    esac
done

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
CYAN='\033[0;36m'
NC='\033[0m'
BOLD='\033[1m'
DIM='\033[2m'

HEALTHY=0
UNHEALTHY=0
TOTAL=0

# Service definitions: name|port|health_path|container_name|auth_mode
SERVICES=(
    "Auth|8000|/health|auth-user-service|hybrid"
    "Patient|8002|/health|patient-profile-service|hybrid"
    "Visit|8003|/health|visit-management-service|hybrid"
    "Provider|8004|/health|provider-staff-service|hybrid"
    "Notification|8005|/health|notification-service|hybrid"
    "Scheduling|8006|/health|scheduling-service|hybrid"
    "Medication|8007|/health|medication-service|jwt"
    "Assessment|8008|/health|clinical-assessment-service|headers"
    "CDS|8009|/health|cds-service|headers"
    "MedDocs|8010|/health|medical-documentation-service|jwt"
    "AI Orch|8011|/health|ai-orchestration-service|hybrid"
    "Diagnosis|8012|/health|diagnosis-service|hybrid"
    "Care Plan|8013|/health|care-plan-service|jwt"
    "Task Mgmt|8014|/health|task-management-service|headers"
    "Audit|8016|/health|audit-service|hybrid"
    "Int Gateway|8018|/health|integration-gateway|jwt"
    "Organization|8019|/health|organization-service|headers"
    "Search|8020|/health|search-service|headers"
    "Billing|8021|/health|billing-claims-service|headers"
    "Messaging|8022|/health|secure-messaging-service|headers"
    "Reporting|8023|/health|reporting-analytics-service|headers"
    # ★ These four ran for months while this sweep reported on 21 of 25 and
    #   called it "ALL SERVICES HEALTHY". Labs, Patient Chart and Clinical
    #   Workflow were missing from CLAUDE.md's service table too — Patient Chart
    #   is the projection target the AI workflows read from, so the one service
    #   whose silence would break chart catch-up was the one nothing watched.
    "Labs|8017|/health|labs-diagnostics-service|hybrid"
    # ★ Published on 127.0.0.1 ON PURPOSE (CLAUDE.md): its public /enrol rate
    #   limiter keys on the last X-Forwarded-For hop, which is unforgeable only
    #   while the service is unreachable except through Kong. Probed on
    #   localhost, which is exactly where it is meant to answer — do NOT
    #   "fix" this to 0.0.0.0 to make some other tool reach it.
    "Pharmacy Net|8024|/health|pharmacy-network-service|apikey"
    "Patient Chart|8025|/health|patient-chart-service|hybrid"
    "Clin Workflow|8026|/health|clinical-workflow-service|hybrid"
    # ★ Service 26. Added the day it was built — a health sweep that reports
    #   "ALL SERVICES HEALTHY" while silently omitting one is worse than no
    #   sweep, because it is trusted. route-reachability.py once swept 19 of
    #   20 services and reported on 20 for exactly this reason.
    "Vitals|8027|/health|vitals-service|hybrid"
)

# Infrastructure
INFRA=(
    "SuperTokens|3567|/hello|supertokens-core"
    "Redis|6379||healthcare-redis"
    "RabbitMQ|15672|/api/healthchecks/node|healthcare-rabbitmq"
    "Kong|8001|/status|kong"
    "Frontend|3000||frontend"
)

if [[ "$JSON_MODE" == "false" ]]; then
    echo ""
    echo -e "${BOLD}══════════════════════════════════════════════════════════════════${NC}"
    echo -e "${BOLD}  PLATFORM HEALTH CHECK — $(date '+%Y-%m-%d %H:%M:%S')${NC}"
    echo -e "${BOLD}══════════════════════════════════════════════════════════════════${NC}"
fi

# ── INFRASTRUCTURE ──────────────────────────────────────────────────────────
if [[ "$QUICK_MODE" == "false" ]] && [[ "$JSON_MODE" == "false" ]]; then
    echo ""
    echo -e "${CYAN}Shared Infrastructure${NC}"
    echo ""
    printf "  ${BOLD}%-15s %-6s %-10s %-25s${NC}\n" "COMPONENT" "PORT" "STATUS" "DETAILS"
    echo "  ─────────────── ────── ────────── ─────────────────────────"

    for infra_entry in "${INFRA[@]}"; do
        IFS='|' read -r name port path container <<< "$infra_entry"

        if [[ "$name" == "Redis" ]]; then
            # Redis check via docker exec
            REDIS_OK=$(docker exec "$container" redis-cli ping 2>/dev/null || echo "FAIL")
            if [[ "$REDIS_OK" == *"PONG"* ]]; then
                printf "  %-15s %-6s ${GREEN}%-10s${NC} %s\n" "$name" "$port" "OK" "PONG"
            else
                printf "  %-15s %-6s ${RED}%-10s${NC} %s\n" "$name" "$port" "DOWN" "Not responding"
            fi
        elif [[ "$name" == "RabbitMQ" ]]; then
            # RabbitMQ check with auth
            HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" -u "healthcare:healthcare" \
                --connect-timeout 3 --max-time 5 \
                "http://localhost:${port}${path}" 2>/dev/null || echo "000")
            if [[ "$HTTP_CODE" == "200" ]]; then
                printf "  %-15s %-6s ${GREEN}%-10s${NC} %s\n" "$name" "$port" "OK" "Management UI accessible"
            else
                printf "  %-15s %-6s ${RED}%-10s${NC} %s\n" "$name" "$port" "DOWN" "HTTP $HTTP_CODE"
            fi
        elif [[ "$name" == "Frontend" ]]; then
            # Frontend check — just see if port responds
            HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" \
                --connect-timeout 3 --max-time 5 \
                "http://localhost:${port}/" 2>/dev/null || echo "000")
            if [[ "$HTTP_CODE" =~ ^[23][0-9][0-9]$ ]]; then
                printf "  %-15s %-6s ${GREEN}%-10s${NC} %s\n" "$name" "$port" "OK" "HTTP $HTTP_CODE"
            else
                printf "  %-15s %-6s ${YELLOW}%-10s${NC} %s\n" "$name" "$port" "DOWN" "HTTP $HTTP_CODE (may not be running)"
            fi
        else
            HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" \
                --connect-timeout 3 --max-time 5 \
                "http://localhost:${port}${path}" 2>/dev/null || echo "000")
            if [[ "$HTTP_CODE" == "200" ]]; then
                printf "  %-15s %-6s ${GREEN}%-10s${NC} %s\n" "$name" "$port" "OK" ""
            else
                printf "  %-15s %-6s ${RED}%-10s${NC} %s\n" "$name" "$port" "DOWN" "HTTP $HTTP_CODE"
            fi
        fi
    done
fi

# ── SERVICES ────────────────────────────────────────────────────────────────
if [[ "$JSON_MODE" == "false" ]]; then
    echo ""
    echo -e "${CYAN}Microservices (22)${NC}"
    echo ""

    if [[ "$SHOW_CONTAINERS" == "true" ]]; then
        printf "  ${BOLD}%-4s %-15s %-6s %-8s %-10s %-20s %-10s${NC}\n" "#" "SERVICE" "PORT" "AUTH" "STATUS" "CONTAINER" "DB"
        echo "  ──── ─────────────── ────── ──────── ────────── ──────────────────── ──────────"
    else
        printf "  ${BOLD}%-4s %-15s %-6s %-8s %-10s %-15s${NC}\n" "#" "SERVICE" "PORT" "AUTH" "STATUS" "DETAILS"
        echo "  ──── ─────────────── ────── ──────── ────────── ───────────────"
    fi
fi

JSON_RESULTS="["

for i in "${!SERVICES[@]}"; do
    IFS='|' read -r name port path container auth_mode <<< "${SERVICES[$i]}"
    TOTAL=$((TOTAL + 1))
    NUM=$((i + 1))

    # Health check
    HTTP_CODE=$(curl -s -o /tmp/svc_health_${port}.json -w "%{http_code}" \
        --connect-timeout 3 --max-time 5 \
        "http://localhost:${port}${path}" 2>/dev/null || echo "000")

    # Parse DB status from health response
    DB_STATUS=""
    if [[ "$HTTP_CODE" == "200" ]]; then
        DB_STATUS=$(cat /tmp/svc_health_${port}.json 2>/dev/null | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
    db = d.get('database', d.get('dependencies', {}).get('database', {}))
    if isinstance(db, dict): print(db.get('status', ''))
    elif isinstance(db, str): print(db)
    else: print('')
except: print('')
" 2>/dev/null || echo "")
    fi

    # Container status
    CONTAINER_STATUS=""
    if [[ "$SHOW_CONTAINERS" == "true" ]]; then
        # Exact match first, then a substring match. Container names drift from
        # the names recorded here (documentation-service is now running as
        # medical-documentation-service, visit-service as
        # visit-management-service), and an anchored filter reports a running
        # container as "not running" — a report indistinguishable from an
        # actual outage.
        CONTAINER_STATUS=$(docker ps --filter "name=^${container}$" --format "{{.Status}}" 2>/dev/null | head -1 || true)
        if [[ -z "$CONTAINER_STATUS" ]]; then
            CONTAINER_STATUS=$(docker ps --filter "name=${container}" --format "{{.Status}}" 2>/dev/null | head -1 || true)
        fi
        if [[ -z "$CONTAINER_STATUS" ]]; then
            CONTAINER_STATUS="not running"
        else
            # Shorten "Up 2 hours" to "Up 2h"
            CONTAINER_STATUS=$(echo "$CONTAINER_STATUS" | sed 's/ hours/h/;s/ minutes/m/;s/ seconds/s/;s/ About //;s/Up /Up /')
        fi
    fi

    STATUS="DOWN"
    STATUS_COLOR="$RED"
    DETAILS=""

    if [[ "$HTTP_CODE" == "200" ]]; then
        STATUS="OK"
        STATUS_COLOR="$GREEN"
        HEALTHY=$((HEALTHY + 1))
        if [[ -n "$DB_STATUS" ]]; then
            DETAILS="db:${DB_STATUS}"
        fi
    elif [[ "$HTTP_CODE" == "000" ]]; then
        STATUS="UNREACHABLE"
        STATUS_COLOR="$RED"
        UNHEALTHY=$((UNHEALTHY + 1))
        DETAILS="connection refused"
    else
        STATUS="HTTP $HTTP_CODE"
        STATUS_COLOR="$YELLOW"
        UNHEALTHY=$((UNHEALTHY + 1))
    fi

    if [[ "$JSON_MODE" == "false" ]]; then
        if [[ "$SHOW_CONTAINERS" == "true" ]]; then
            printf "  %-4s %-15s %-6s %-8s ${STATUS_COLOR}%-10s${NC} %-20s %-10s\n" \
                "$NUM" "$name" "$port" "$auth_mode" "$STATUS" "${CONTAINER_STATUS:0:20}" "${DB_STATUS:0:10}"
        else
            printf "  %-4s %-15s %-6s %-8s ${STATUS_COLOR}%-10s${NC} %-15s\n" \
                "$NUM" "$name" "$port" "$auth_mode" "$STATUS" "${DETAILS:0:15}"
        fi
    fi

    # JSON output
    if [[ $i -gt 0 ]]; then JSON_RESULTS+=","; fi
    JSON_RESULTS+="{\"name\":\"$name\",\"port\":$port,\"auth\":\"$auth_mode\",\"status\":\"$STATUS\"}"
done

JSON_RESULTS+="]"

# ── KONG CONFIG DRIFT (KB-337) ───────────────────────────────────────────────
# Cheap (one GET /status + an md5 of kong.yml), so it runs in --quick too. The
# running Kong config silently diverged from api-gateway/kong.yml once; a
# health sweep that stays green while the gateway runs a different file is the
# trusted-but-wrong answer this script exists to prevent.
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
KONG_DRIFT="unchecked"
set +e
KONG_HASH_OUT=$(KONG_CONFIG="$REPO_ROOT/api-gateway/kong.yml" "$REPO_ROOT/scripts/verify/kong.sh" hash 2>&1)
KONG_HASH_RC=$?
set -e
case "$KONG_HASH_RC" in
    0) KONG_DRIFT="none" ;;
    1) KONG_DRIFT="DRIFT" ;;
    *) KONG_DRIFT="unknown" ;;
esac
if [[ "$JSON_MODE" == "false" ]]; then
    echo ""
    echo -e "${CYAN}Kong config (running hash vs api-gateway/kong.yml)${NC}"
    echo "$KONG_HASH_OUT" | sed 's/^/  /'
fi

# ── SUMMARY ──────────────────────────────────────────────────────────────────
if [[ "$JSON_MODE" == "true" ]]; then
    echo "{\"healthy\":$HEALTHY,\"unhealthy\":$UNHEALTHY,\"total\":$TOTAL,\"kong_config_drift\":\"$KONG_DRIFT\",\"services\":$JSON_RESULTS}"
else
    echo ""
    echo -e "${BOLD}══════════════════════════════════════════════════════════════════${NC}"
    if [[ $UNHEALTHY -eq 0 ]]; then
        echo -e "${BOLD}  RESULT: ${GREEN}ALL $TOTAL SERVICES HEALTHY${NC}"
    elif [[ $HEALTHY -eq 0 ]]; then
        echo -e "${BOLD}  RESULT: ${RED}ALL $TOTAL SERVICES DOWN${NC}"
        echo -e "  ${RED}  Are Docker containers running? Try: docker ps${NC}"
    else
        echo -e "${BOLD}  RESULT: ${YELLOW}${HEALTHY}/${TOTAL} HEALTHY, ${UNHEALTHY} DOWN${NC}"
    fi
    echo -e "${BOLD}══════════════════════════════════════════════════════════════════${NC}"
fi

# VACUITY-GUARD: TOTAL — "UNHEALTHY is 0" is equally true of a platform where
#                every service is up and of a run that probed no service at all,
#                and the second prints "ALL 0 SERVICES HEALTHY".
if [[ $TOTAL -eq 0 ]]; then
    echo -e "${BOLD}  RESULT: ${RED}INCONCLUSIVE${NC} — zero services were probed."
    echo "  Nothing was verified. Check the service list and that Docker is up."
    exit 2
fi

if [[ $UNHEALTHY -gt 0 ]]; then
    exit 1
elif [[ "$KONG_DRIFT" == "DRIFT" ]]; then
    echo -e "  ${RED}Kong is running a config that is NOT api-gateway/kong.yml (KB-337).${NC}"
    exit 1
else
    exit 0
fi
