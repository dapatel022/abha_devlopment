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

## NB-005 — Dev database leftovers from plan 02's live check (2026-11-24, updated 2026-11-25)
Each run of `members-join-check.sh` leaves an approved test lab, a test clinic with one doctor, a test EHR app with
its claimed key and authorisation, their users, and a revoked operator key (all "… – TEST ONLY"). Four runs so far.
Since 2026-11-25 `foundation-check.sh` also leaves an approved test app ("Foundation Check EHR – TEST ONLY") with a
revoked key, and the live check revokes its app's contact channel (step 21).
Harmless test data; reset the dev volume before real data (as NB-003).

## NB-006 — Shared host overload stalls the database (2026-11-24)
With other projects' containers running, host load reached 336–500 and even `SELECT 1` hung for over 30 minutes.
Not a code fault, but suite and live-check timings from this machine are not performance evidence.
