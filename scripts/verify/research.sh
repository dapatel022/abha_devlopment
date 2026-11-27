#!/bin/bash
# ============================================================================
# FEATURE RESEARCH — Inventory What Exists Before Building
# ============================================================================
# Usage: ./scripts/verify/research.sh <feature-area> [service-port]
#
# This is the RESEARCH step of the workflow:
#   RESEARCH → PLAN → IMPLEMENT → VALIDATE → FIX → DOCUMENT
#
# For a given feature area, it discovers:
#   1. Backend: endpoints, models, schemas that exist
#   2. Frontend: pages, components, hooks, API functions that exist
#   3. Tests: existing test coverage
#   4. Kong: routes configured for this area
#   5. Foundation: Phase 0/1 services healthy (the base layer)
#   6. Events: published/consumed events related to this area
#
# Produces a GAP REPORT:
#   EXISTS + WORKS  — verified working (health check + curl OK)
#   EXISTS + UNTESTED — code exists but not verified running
#   MISSING — needs to be built
#
# Feature areas (keywords matched against file/module names):
#   nurse, doctor, patient, scheduling, visit, assessment, triage,
#   medication, lab, diagnosis, care-plan, billing, admin, messaging
#
# Examples:
#   ./scripts/verify/research.sh nurse
#   ./scripts/verify/research.sh medication 8007
#   ./scripts/verify/research.sh triage 8008
#   ./scripts/verify/research.sh care-plan
# ============================================================================

set -euo pipefail

FEATURE="${1:-}"
SERVICE_PORT="${2:-}"
PROJECT_ROOT="${EHR_ROOT:-$HOME/Documents/APP/online-clinic}"
FRONTEND_DIR="$PROJECT_ROOT/frontend"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
CYAN='\033[0;36m'
MAGENTA='\033[0;35m'
NC='\033[0m'
BOLD='\033[1m'

if [[ -z "$FEATURE" ]]; then
    echo "Usage: $0 <feature-area> [service-port]"
    echo ""
    echo "Feature areas:"
    echo "  nurse        — Nurse dashboard, vitals, triage queue"
    echo "  doctor       — Doctor dashboard, consultation, SOAP notes"
    echo "  patient      — Patient profile, registration, portal"
    echo "  scheduling   — Appointments, calendar, slots"
    echo "  visit        — Visit lifecycle, check-in, status"
    echo "  assessment   — Clinical assessment, triage, vitals"
    echo "  triage       — Triage specifically (subset of assessment)"
    echo "  medication   — Prescriptions, drug interactions, eRx"
    echo "  lab          — Lab orders, results, critical values"
    echo "  diagnosis    — Diagnosis, ICD-10, problem list"
    echo "  care-plan    — Care plans, goals, interventions"
    echo "  billing      — Claims, billing codes, insurance"
    echo "  admin        — Admin dashboard, user management"
    echo "  messaging    — Secure messaging, notifications"
    echo ""
    echo "Examples:"
    echo "  $0 nurse              # Research nurse dashboard feature area"
    echo "  $0 medication 8007    # Research medication + check service health"
    exit 1
fi

echo ""
echo -e "${BOLD}══════════════════════════════════════════════════════════════════${NC}"
echo -e "${BOLD}  FEATURE RESEARCH: ${MAGENTA}${FEATURE}${NC}"
echo -e "${BOLD}══════════════════════════════════════════════════════════════════${NC}"

# Map feature to search patterns
case "$FEATURE" in
    nurse)
        FE_PATTERNS=("nurse" "vitals" "triage" "nursing")
        FE_MODULES=("clinical-assessment" "visits")
        FE_PAGES=("nurse")
        BE_SERVICES=("clinical-assessment-service:8008" "visit-service:8003")
        ;;
    doctor)
        FE_PATTERNS=("doctor" "consultation" "soap" "differential" "cds")
        FE_MODULES=("clinical-decision-support" "documentation" "visits" "diagnosis")
        FE_PAGES=("doctor")
        BE_SERVICES=("cds-service:8009" "documentation-service:8010" "visit-service:8003")
        ;;
    patient)
        FE_PATTERNS=("patient" "registration" "demographics")
        FE_MODULES=("patients" "patient-intake" "patient-portal")
        FE_PAGES=("patients" "patient")
        BE_SERVICES=("patient-profile-service:8002")
        ;;
    assessment|triage)
        FE_PATTERNS=("triage" "vitals" "assessment" "nursing")
        FE_MODULES=("clinical-assessment")
        FE_PAGES=("nurse")
        BE_SERVICES=("clinical-assessment-service:8008" "ai-orchestration-service:8011")
        ;;
    medication)
        FE_PATTERNS=("medication" "prescription" "drug" "pharmacy")
        FE_MODULES=("medications")
        FE_PAGES=("medications")
        BE_SERVICES=("medication-service:8007")
        ;;
    lab)
        FE_PATTERNS=("lab" "diagnostic" "result" "specimen")
        FE_MODULES=("labs")
        FE_PAGES=("labs" "lab-tech")
        BE_SERVICES=("labs-diagnostics-service:8012")
        ;;
    diagnosis)
        FE_PATTERNS=("diagnosis" "icd" "problem-list" "differential")
        FE_MODULES=("diagnosis")
        FE_PAGES=("diagnoses")
        BE_SERVICES=("diagnosis-service:8012")
        ;;
    care-plan)
        FE_PATTERNS=("care-plan" "careplan" "goal" "intervention" "education")
        FE_MODULES=("care-plans" "ai-orchestration")
        FE_PAGES=("care-plans")
        BE_SERVICES=("care-plan-service:8013")
        ;;
    scheduling)
        FE_PATTERNS=("scheduling" "appointment" "calendar" "slot")
        FE_MODULES=("scheduling")
        FE_PAGES=("scheduling")
        BE_SERVICES=("scheduling-service:8006")
        ;;
    visit)
        FE_PATTERNS=("visit" "check-in" "checkin")
        FE_MODULES=("visits")
        FE_PAGES=("visits")
        BE_SERVICES=("visit-service:8003")
        ;;
    billing)
        FE_PATTERNS=("billing" "claim" "insurance" "invoice")
        FE_MODULES=("billing")
        FE_PAGES=("billing")
        BE_SERVICES=("billing-claims-service:8021")
        ;;
    admin)
        FE_PATTERNS=("admin" "user-management" "organization" "audit")
        FE_MODULES=("admin" "organizations")
        FE_PAGES=("admin")
        BE_SERVICES=("auth-user-service:8000" "organization-service:8019" "audit-service:8016")
        ;;
    messaging)
        FE_PATTERNS=("message" "messaging" "notification" "chat")
        FE_MODULES=("messaging" "notifications")
        FE_PAGES=("messaging")
        BE_SERVICES=("secure-messaging-service:8022" "notification-service:8005")
        ;;
    *)
        FE_PATTERNS=("$FEATURE")
        FE_MODULES=("$FEATURE")
        FE_PAGES=("$FEATURE")
        BE_SERVICES=()
        ;;
esac

# ── SECTION 1: Foundation Health Check ──────────────────────────────────────
echo ""
echo -e "${CYAN}[1] Foundation Services (Phase 0/1 Base Layer)${NC}"
echo ""

FOUNDATION_SERVICES=("Auth:8000" "Patient:8002" "Visit:8003" "Provider:8004" "Notification:8005" "Scheduling:8006")
FOUNDATION_OK=0
FOUNDATION_TOTAL=${#FOUNDATION_SERVICES[@]}

for svc_entry in "${FOUNDATION_SERVICES[@]}"; do
    IFS=':' read -r svc_name svc_port <<< "$svc_entry"
    HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" --connect-timeout 3 --max-time 5 \
        "http://localhost:${svc_port}/health" 2>/dev/null || echo "000")
    if [[ "$HTTP_CODE" == "200" ]]; then
        printf "  ${GREEN}✓${NC} %-15s (port %s)\n" "$svc_name" "$svc_port"
        FOUNDATION_OK=$((FOUNDATION_OK + 1))
    else
        printf "  ${RED}✗${NC} %-15s (port %s) — HTTP %s\n" "$svc_name" "$svc_port" "$HTTP_CODE"
    fi
done

echo ""
if [[ $FOUNDATION_OK -eq $FOUNDATION_TOTAL ]]; then
    echo -e "  ${GREEN}Foundation: ${FOUNDATION_OK}/${FOUNDATION_TOTAL} healthy — safe to build on${NC}"
else
    echo -e "  ${RED}Foundation: ${FOUNDATION_OK}/${FOUNDATION_TOTAL} healthy — FIX THESE BEFORE BUILDING${NC}"
fi

# ── SECTION 2: Feature Service Health ───────────────────────────────────────
echo ""
echo -e "${CYAN}[2] Feature Services${NC}"
echo ""

for svc_entry in "${BE_SERVICES[@]}"; do
    IFS=':' read -r svc_name svc_port <<< "$svc_entry"
    HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" --connect-timeout 3 --max-time 5 \
        "http://localhost:${svc_port}/health" 2>/dev/null || echo "000")
    if [[ "$HTTP_CODE" == "200" ]]; then
        printf "  ${GREEN}✓ RUNNING${NC}  %-35s (port %s)\n" "$svc_name" "$svc_port"
    else
        printf "  ${RED}✗ DOWN${NC}    %-35s (port %s) — HTTP %s\n" "$svc_name" "$svc_port" "$HTTP_CODE"
    fi
done

# ── SECTION 3: Frontend Inventory ───────────────────────────────────────────
echo ""
echo -e "${CYAN}[3] Frontend Inventory${NC}"

# Pages
echo ""
echo -e "  ${BOLD}Pages:${NC}"
for page_name in "${FE_PAGES[@]}"; do
    PAGE_FILES=$(find "$FRONTEND_DIR/src/app" -path "*${page_name}*" -name "page.tsx" 2>/dev/null || echo "")
    if [[ -n "$PAGE_FILES" ]]; then
        echo "$PAGE_FILES" | while read -r pf; do
            LINES=$(wc -l < "$pf" | tr -d ' ')
            REL_PATH=${pf#$FRONTEND_DIR/}
            if [[ $LINES -gt 50 ]]; then
                printf "    ${GREEN}EXISTS${NC}  %-60s (%s lines)\n" "$REL_PATH" "$LINES"
            elif [[ $LINES -gt 10 ]]; then
                printf "    ${YELLOW}STUB?${NC}   %-60s (%s lines)\n" "$REL_PATH" "$LINES"
            else
                printf "    ${RED}MINIMAL${NC} %-60s (%s lines)\n" "$REL_PATH" "$LINES"
            fi
        done
    else
        printf "    ${RED}MISSING${NC} No page found matching '%s'\n" "$page_name"
    fi
done

# Modules
echo ""
echo -e "  ${BOLD}Modules:${NC}"
for mod_name in "${FE_MODULES[@]}"; do
    MOD_DIR="$FRONTEND_DIR/src/modules/$mod_name"
    if [[ -d "$MOD_DIR" ]]; then
        COMP_COUNT=$(find "$MOD_DIR" -name "*.tsx" -not -name "*.test.*" -not -path "*__tests__*" 2>/dev/null | wc -l | tr -d ' ')
        HOOK_COUNT=$(find "$MOD_DIR" -name "use-*.ts" -o -name "use-*.tsx" 2>/dev/null | wc -l | tr -d ' ')
        API_COUNT=$(find "$MOD_DIR/api" -name "*.ts" 2>/dev/null | wc -l | tr -d ' ' || echo "0")
        TEST_COUNT=$(find "$MOD_DIR" -name "*.test.*" 2>/dev/null | wc -l | tr -d ' ')

        printf "    ${GREEN}EXISTS${NC}  %-25s components=%s hooks=%s api=%s tests=%s\n" \
            "$mod_name" "$COMP_COUNT" "$HOOK_COUNT" "$API_COUNT" "$TEST_COUNT"

        # List key components
        find "$MOD_DIR/components" -maxdepth 1 -name "*.tsx" -not -name "index.*" 2>/dev/null | while read -r comp; do
            COMP_NAME=$(basename "$comp" .tsx)
            COMP_LINES=$(wc -l < "$comp" | tr -d ' ')
            printf "            ├── %-35s (%s lines)\n" "$COMP_NAME" "$COMP_LINES"
        done
    else
        printf "    ${RED}MISSING${NC} Module '%s' not found\n" "$mod_name"
    fi
done

# ── SECTION 4: Kong Routes ─────────────────────────────────────────────────
echo ""
echo -e "${CYAN}[4] Kong Routes${NC}"
echo ""

KONG_FILE="$PROJECT_ROOT/api-gateway/kong.yml"
if [[ -f "$KONG_FILE" ]]; then
    for pattern in "${FE_PATTERNS[@]}"; do
        ROUTES=$(grep -A 5 -i "$pattern" "$KONG_FILE" | grep "paths\|name:" || echo "")
        if [[ -n "$ROUTES" ]]; then
            echo "$ROUTES" | while read -r line; do
                printf "    ${GREEN}CONFIGURED${NC}  %s\n" "$(echo $line | xargs)"
            done
        fi
    done

    # If nothing matched
    TOTAL_MATCHES=$(for p in "${FE_PATTERNS[@]}"; do grep -ci "$p" "$KONG_FILE" 2>/dev/null || true; done | paste -sd+ - | bc)
    if [[ "$TOTAL_MATCHES" == "0" ]]; then
        printf "    ${RED}MISSING${NC}    No Kong routes found matching: ${FE_PATTERNS[*]}\n"
    fi
else
    printf "    ${YELLOW}WARN${NC}       kong.yml not found\n"
fi

# ── SECTION 5: Test Coverage ───────────────────────────────────────────────
echo ""
echo -e "${CYAN}[5] Test Coverage${NC}"
echo ""

# Frontend tests
echo -e "  ${BOLD}Frontend Tests:${NC}"
for mod_name in "${FE_MODULES[@]}"; do
    TEST_DIR="$FRONTEND_DIR/src/modules/$mod_name"
    TESTS=$(find "$TEST_DIR" -name "*.test.*" 2>/dev/null || echo "")
    if [[ -n "$TESTS" ]]; then
        TEST_COUNT=$(echo "$TESTS" | wc -l | tr -d ' ')
        printf "    ${GREEN}EXISTS${NC}  %-25s (%s test files)\n" "$mod_name" "$TEST_COUNT"
    else
        printf "    ${YELLOW}NONE${NC}    %-25s\n" "$mod_name"
    fi
done

# Backend tests (integration/e2e)
echo ""
echo -e "  ${BOLD}Backend Tests:${NC}"
for pattern in "${FE_PATTERNS[@]}"; do
    BE_TESTS=$(find "$PROJECT_ROOT/tests" -name "*${pattern}*" -name "*.py" 2>/dev/null || echo "")
    if [[ -n "$BE_TESTS" ]]; then
        echo "$BE_TESTS" | while read -r tf; do
            REL_PATH=${tf#$PROJECT_ROOT/}
            printf "    ${GREEN}EXISTS${NC}  %s\n" "$REL_PATH"
        done
    fi
done

# ── GAP REPORT ─────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}══════════════════════════════════════════════════════════════════${NC}"
echo -e "${BOLD}  GAP REPORT: ${MAGENTA}${FEATURE}${NC}"
echo -e "${BOLD}══════════════════════════════════════════════════════════════════${NC}"
echo ""
echo -e "  Use this report to create the implementation CONTRACT."
echo -e "  Only build what's ${RED}MISSING${NC}. Validate what ${YELLOW}EXISTS+UNTESTED${NC}."
echo -e "  Don't rebuild what's ${GREEN}EXISTS+WORKS${NC}."
echo ""
echo -e "${BOLD}──────────────────────────────────────────────────────────────────${NC}"
