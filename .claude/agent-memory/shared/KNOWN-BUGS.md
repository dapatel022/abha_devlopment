# KNOWN-BUGS — open bugs in THIS project

Number entries `NB-001`, `NB-002`, … Delete an entry when it is fixed.
Design obligations for later plans are in `docs/superpowers/plans/plan-01-carry-forward.md`.

## NB-003 — Dev database leftovers (2026-11-23)
One FAILED `member.created` event from before the worker fix (`outbox-requeue --actor …` clears it) and
PENDING probe members created by reviewers ("… – TEST ONLY", "… REVIEW PROBE"); members cannot be deleted.
Harmless test data; reset the dev volume before any real data goes in.

## NB-004 — No retention jobs yet for short-lived rows (2026-11-24)
`otp_challenges` (5-minute codes), `outgoing_messages` (captured bodies, encrypted), `idempotency_keys` (stored
answers) and used/expired `member_invites` grow without bound; the service role cannot delete them (by design).
Needs an owner-run retention job (with the outbox DONE-row job, plan-01 carry-forward) before real traffic.

## NB-005 — Dev database leftovers from plan 02's live check (2026-11-24)
Each run of `members-join-check.sh` leaves one approved test lab ("Sahyadri Live Check Diagnostics – TEST ONLY"),
its users and a revoked operator key. Harmless test data; reset the dev volume before real data (as NB-003).
