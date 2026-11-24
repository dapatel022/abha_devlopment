# Handoff File Template

Generators write this file at `tmp/handoff-<task-name>.md` after implementation.
Reviewers read ONLY this file + the contract — not the generator's reasoning.

---

## Format

```markdown
# HANDOFF: <task-name>
Generator: <backend|frontend|devops>
Date: <timestamp>
Sprint: <N of M>

## Changes Made
| File | Change Type | Description |
|------|-------------|-------------|
| path/to/file.py | MODIFIED | Added allergy check endpoint |
| path/to/file.tsx | CREATED | New DrugAllergyAlert component |

## Endpoints Affected
| Method | Path | Change |
|--------|------|--------|
| POST | /api/v1/medications/allergy-check | NEW — checks allergies against prescription |
| GET | /api/v1/triage/queue | MODIFIED — added patient_name resolution |

## How to Test Each Change
1. [Specific curl command or action for change 1]
2. [Specific curl command or action for change 2]

## Environment Changes
- New env var: ALLERGY_SERVICE_URL=http://...
- Kong route added: /api/v1/medications/allergy-check

## Dependencies
- Requires patient-profile-service running (port 8002)
- Requires medication-service restarted after change

## Known Limitations
- [What ISN'T covered by this implementation]

## Pre-Handoff Smoke Test Results
- Health check: [PASS/FAIL]
- Quick curl: [status code + truncated response]
- TypeScript compile: [0 errors / N errors]
```

---

## Rules
1. Generator writes this file BEFORE saying "implementation complete"
2. Reviewer reads ONLY this file + the contract — no other context about what was done
3. File is deleted after review cycle completes
4. One handoff file per sprint (not per conversation)
