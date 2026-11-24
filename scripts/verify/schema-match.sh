#!/bin/bash
# ============================================================================
# SCHEMA MATCH VERIFICATION
# ============================================================================
# Usage: ./scripts/verify/schema-match.sh <db-container> <db-name> <table-name> [service-container]
#
# Shows:
#   1. Actual database columns (from PostgreSQL)
#   2. SQLAlchemy model columns (from service code, if container provided)
#   3. Enum types and their values in the database
#   4. Foreign key relationships
#   5. Indexes
#
# This is a DISPLAY tool — it shows you what exists so you can compare.
# It flags obvious mismatches (e.g., model references column that doesn't exist in DB).
#
# Exit codes:
#   0 = display complete (no auto-detected mismatches)
#   1 = obvious mismatches detected
#
# Examples:
#   ./scripts/verify/schema-match.sh patient-profile-db patient_profile_db patients
#   ./scripts/verify/schema-match.sh clinical-assessment-postgres clinical_assessment_db triage_assessments clinical-assessment-service
#   ./scripts/verify/schema-match.sh visit-management-db visit_management_db visits visit-service
# ============================================================================

set -euo pipefail

DB_CONTAINER="${1:-}"
DB_NAME="${2:-}"
TABLE_NAME="${3:-}"
SERVICE_CONTAINER="${4:-}"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
CYAN='\033[0;36m'
NC='\033[0m'
BOLD='\033[1m'

MISMATCH_COUNT=0

fail() { echo -e "  ${RED}✗ MISMATCH${NC}: $1"; MISMATCH_COUNT=$((MISMATCH_COUNT + 1)); }
pass() { echo -e "  ${GREEN}✓${NC}: $1"; }
info() { echo -e "  ${CYAN}ℹ${NC}: $1"; }

if [[ -z "$DB_CONTAINER" ]] || [[ -z "$DB_NAME" ]] || [[ -z "$TABLE_NAME" ]]; then
    echo "Usage: $0 <db-container> <db-name> <table-name> [service-container]"
    echo ""
    echo "Examples:"
    echo "  $0 patient-profile-db patient_profile_db patients"
    echo "  $0 clinical-assessment-postgres clinical_assessment_db triage_assessments clinical-assessment-service"
    echo ""
    echo "Common DB containers:"
    echo "  patient-profile-db, visit-management-db, clinical-assessment-postgres"
    echo "  scheduling-db, provider-staff-db, medication-db, care-plan-db"
    echo "  labs-diagnostics-db, diagnosis-db, notification-db, audit-db"
    echo "  task-management-db, organization-db, billing-db"
    exit 1
fi

echo ""
echo -e "${BOLD}══════════════════════════════════════════════════${NC}"
echo -e "${BOLD}  SCHEMA MATCH — $TABLE_NAME${NC}"
echo -e "${BOLD}  DB: $DB_NAME @ $DB_CONTAINER${NC}"
echo -e "${BOLD}══════════════════════════════════════════════════${NC}"

# Detect postgres user
PG_USER=$(docker exec "$DB_CONTAINER" printenv POSTGRES_USER 2>/dev/null || echo "postgres")

# Helper to run psql
run_sql() {
    docker exec "$DB_CONTAINER" psql -U "$PG_USER" -d "$DB_NAME" -t -A -c "$1" 2>/dev/null
}

# ── CHECK 1: Table exists ───────────────────────────────────────────────────
echo ""
echo -e "${CYAN}[1] Table Existence${NC}"

TABLE_EXISTS=$(run_sql "SELECT EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name = '$TABLE_NAME');" || echo "f")

if [[ "$TABLE_EXISTS" == *"t"* ]]; then
    pass "Table '$TABLE_NAME' exists"
else
    fail "Table '$TABLE_NAME' does NOT exist in $DB_NAME"
    echo ""
    echo -e "${CYAN}Available tables:${NC}"
    run_sql "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename;" | while read -r t; do
        echo "  - $t"
    done
    exit 1
fi

# ── CHECK 2: Column listing ────────────────────────────────────────────────
echo ""
echo -e "${CYAN}[2] Database Columns${NC}"
echo ""
printf "  ${BOLD}%-30s %-25s %-8s %-10s${NC}\n" "COLUMN" "TYPE" "NULL?" "DEFAULT"
echo "  ────────────────────────────── ───────────────────────── ──────── ──────────"

DB_COLUMNS=""
run_sql "
SELECT column_name, data_type, is_nullable,
       COALESCE(column_default, '') as col_default
FROM information_schema.columns
WHERE table_name = '$TABLE_NAME'
ORDER BY ordinal_position;
" | while IFS='|' read -r col_name data_type nullable default_val; do
    NULL_MARK=""
    if [[ "$nullable" == "YES" ]]; then
        NULL_MARK="yes"
    else
        NULL_MARK="no"
    fi
    # Truncate default for display
    default_short="${default_val:0:10}"
    printf "  %-30s %-25s %-8s %-10s\n" "$col_name" "$data_type" "$NULL_MARK" "$default_short"
done

# Store column names for comparison
DB_COL_LIST=$(run_sql "SELECT column_name FROM information_schema.columns WHERE table_name = '$TABLE_NAME' ORDER BY column_name;" || echo "")

echo ""
COL_COUNT=$(echo "$DB_COL_LIST" | grep -c "." || true); COL_COUNT=${COL_COUNT:-0}
info "Total: $COL_COUNT columns"

# ── CHECK 3: Enum types used ───────────────────────────────────────────────
echo ""
echo -e "${CYAN}[3] Enum Types${NC}"

ENUM_COLS=$(run_sql "
SELECT c.column_name, t.typname
FROM information_schema.columns c
JOIN pg_type t ON c.udt_name = t.typname
WHERE c.table_name = '$TABLE_NAME'
  AND t.typtype = 'e'
ORDER BY c.column_name;
" || echo "")

if [[ -n "$ENUM_COLS" ]]; then
    echo "$ENUM_COLS" | while IFS='|' read -r col_name enum_type; do
        echo ""
        info "Column '$col_name' uses enum '$enum_type'"
        ENUM_VALUES=$(run_sql "SELECT unnest(enum_range(NULL::$enum_type));" || echo "could not read")
        echo "  Values:"
        echo "$ENUM_VALUES" | while read -r val; do
            echo "    - $val"
        done
    done
else
    info "No enum columns in this table"
fi

# ── CHECK 4: Foreign keys ──────────────────────────────────────────────────
echo ""
echo -e "${CYAN}[4] Foreign Keys${NC}"

FK_INFO=$(run_sql "
SELECT
    kcu.column_name,
    ccu.table_name AS references_table,
    ccu.column_name AS references_column
FROM information_schema.table_constraints tc
JOIN information_schema.key_column_usage kcu
    ON tc.constraint_name = kcu.constraint_name
JOIN information_schema.constraint_column_usage ccu
    ON tc.constraint_name = ccu.constraint_name
WHERE tc.table_name = '$TABLE_NAME'
  AND tc.constraint_type = 'FOREIGN KEY';
" || echo "")

if [[ -n "$FK_INFO" ]]; then
    echo "$FK_INFO" | while IFS='|' read -r col ref_table ref_col; do
        info "$col → $ref_table.$ref_col"
    done
else
    info "No foreign keys"
fi

# ── CHECK 5: Indexes ───────────────────────────────────────────────────────
echo ""
echo -e "${CYAN}[5] Indexes${NC}"

INDEX_INFO=$(run_sql "
SELECT indexname, indexdef
FROM pg_indexes
WHERE tablename = '$TABLE_NAME'
ORDER BY indexname;
" || echo "")

if [[ -n "$INDEX_INFO" ]]; then
    echo "$INDEX_INFO" | while IFS='|' read -r idx_name idx_def; do
        # Extract just the column part
        COLS=$(echo "$idx_def" | grep -oP '\(.*?\)' | tail -1 || echo "")
        info "$idx_name $COLS"
    done
else
    info "No indexes (unusual — check if migrations ran)"
fi

# Check for organization_id index (multi-tenancy performance)
if echo "$DB_COL_LIST" | grep -q "organization_id"; then
    ORG_INDEX=$(run_sql "SELECT indexname FROM pg_indexes WHERE tablename = '$TABLE_NAME' AND indexdef LIKE '%organization_id%';" || echo "")
    if [[ -n "$ORG_INDEX" ]]; then
        pass "organization_id is indexed (multi-tenancy queries will be fast)"
    else
        echo -e "  ${YELLOW}⚠ WARN${NC}: organization_id column exists but has no index"
        echo -e "  ${YELLOW}  This will cause slow queries at scale${NC}"
    fi
fi

# ── CHECK 6: SQLAlchemy model comparison (if service container provided) ───
if [[ -n "$SERVICE_CONTAINER" ]]; then
    echo ""
    echo -e "${CYAN}[6] SQLAlchemy Model Comparison${NC}"

    # Try to find the model file
    MODEL_COLS=$(docker exec "$SERVICE_CONTAINER" python3 -c "
import importlib, sys, os
sys.path.insert(0, '/app')

# Try common model locations
model_locations = [
    'app.models',
    'app.models.${TABLE_NAME%s}',  # singular form
    'app.models.base',
]

found = False
for mod_path in model_locations:
    try:
        mod = importlib.import_module(mod_path)
        for name in dir(mod):
            obj = getattr(mod, name)
            if hasattr(obj, '__tablename__') and obj.__tablename__ == '$TABLE_NAME':
                cols = []
                for col in obj.__table__.columns:
                    cols.append(f'{col.name}|{col.type}|{col.nullable}')
                for c in sorted(cols):
                    print(c)
                found = True
                break
        if found:
            break
    except:
        continue

if not found:
    print('MODEL_NOT_FOUND')
" 2>/dev/null || echo "EXEC_FAILED")

    if [[ "$MODEL_COLS" == "MODEL_NOT_FOUND" ]]; then
        info "Could not find SQLAlchemy model for table '$TABLE_NAME'"
    elif [[ "$MODEL_COLS" == "EXEC_FAILED" ]]; then
        info "Could not execute model inspection in container"
    else
        # Compare model columns with DB columns
        MODEL_COL_NAMES=$(echo "$MODEL_COLS" | cut -d'|' -f1 | sort)
        DB_COL_SORTED=$(echo "$DB_COL_LIST" | sort)

        # Find columns in model but not in DB
        IN_MODEL_NOT_DB=$(comm -23 <(echo "$MODEL_COL_NAMES") <(echo "$DB_COL_SORTED") 2>/dev/null || echo "")
        if [[ -n "$IN_MODEL_NOT_DB" ]]; then
            echo "$IN_MODEL_NOT_DB" | while read -r col; do
                fail "Column '$col' in SQLAlchemy model but NOT in database"
                echo -e "  ${RED}  This WILL cause 500 errors when queried${NC}"
            done
        fi

        # Find columns in DB but not in model
        IN_DB_NOT_MODEL=$(comm -13 <(echo "$MODEL_COL_NAMES") <(echo "$DB_COL_SORTED") 2>/dev/null || echo "")
        if [[ -n "$IN_DB_NOT_MODEL" ]]; then
            echo "$IN_DB_NOT_MODEL" | while read -r col; do
                info "Column '$col' in database but not mapped in model (may be intentional)"
            done
        fi

        if [[ -z "$IN_MODEL_NOT_DB" ]] && [[ -z "$IN_DB_NOT_MODEL" ]]; then
            pass "Model columns match database columns exactly"
        fi
    fi
fi

# ── CHECK 7: organization_id presence ───────────────────────────────────────
echo ""
echo -e "${CYAN}[7] Multi-Tenancy${NC}"

if echo "$DB_COL_LIST" | grep -q "organization_id"; then
    pass "organization_id column present (multi-tenancy supported)"
else
    echo -e "  ${YELLOW}⚠ WARN${NC}: No organization_id column — verify this is intentional"
    echo -e "  ${YELLOW}  Most tables need org_id for HIPAA-compliant data isolation${NC}"
fi

# ── SUMMARY ──────────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}──────────────────────────────────────────────────${NC}"
# VACUITY-GUARD: COL_COUNT — a table that could not be read yields an empty
#                column list, zero comparisons and therefore zero mismatches,
#                which prints NO MISMATCHES DETECTED for a schema nobody looked
#                at. Typos in the db/table arguments land exactly here.
if [[ ${COL_COUNT:-0} -eq 0 ]]; then
    echo -e "${BOLD}RESULT: ${RED}INCONCLUSIVE${NC} — zero columns were compared."
    echo "The table was empty or unreadable. This did NOT verify the schema."
    exit 2
fi

if [[ $MISMATCH_COUNT -eq 0 ]]; then
    echo -e "${BOLD}RESULT: ${GREEN}NO MISMATCHES DETECTED${NC}"
    exit 0
else
    echo -e "${BOLD}RESULT: ${RED}$MISMATCH_COUNT MISMATCH(ES) FOUND${NC}"
    exit 1
fi
