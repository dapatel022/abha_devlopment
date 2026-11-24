# KNOWN-BUGS — open bugs in THIS project

Number entries `NB-001`, `NB-002`, … Delete an entry when it is fixed.
Design obligations for later plans are in `docs/superpowers/plans/plan-01-carry-forward.md`.

## NB-001 — Identifier guard refuses some ordinary field names and values (2026-11-23)
`abha_linked`, `phone_verified`, `otp_expires_at`, `emailed_at`, `doctor_name`, 14-digit HL7 timestamps and
10-digit sample barcodes starting 6–9 are refused in audit/outbox payloads (raised from server code → 500).
Fix: typed per-event payload schemas in plan 02 (see carry-forward). Until then, do not put these in payloads.

## NB-002 — Identifier guard misses names and free-form addresses by value (2026-11-23)
Names and addresses are only caught by key name. A person's name under an innocent key is accepted.
Fix: same as NB-001 (allow-lists instead of deny-lists).

## NB-003 — Dev database leftovers (2026-11-23)
One FAILED `member.created` event from before the worker fix (`outbox-requeue --actor …` clears it) and
PENDING probe members created by reviewers ("… – TEST ONLY", "… REVIEW PROBE"); members cannot be deleted.
Harmless test data; reset the dev volume before any real data goes in.
