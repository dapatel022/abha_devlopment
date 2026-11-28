"""ABDM error codes → what we do about them (P6-3, P6-7, P6-8).

SOURCE: the research note docs/research/06-abdm-hiecm-v3.md §2.2 and §2.4–2.5, which read ABDM's error reference
(https://docs.abdm.gov.in/docs/hiecm/v3/reference/error-codes, read 2026-11-28 by the research) and the M1/M2 error
pages. This table was NOT re-read from those pages (no network access to abdm.gov.in in Part A — ledger Ruling G0-1);
it holds only the codes the research names. Part B (B1, B7) adds the full action column from the page.

★ A code may arrive as ``ABDM-1016`` or ``ABDM-1016: `` (``errors.parse_error`` strips the colon).
★ Some codes are reused with different messages (research §2.2: 1061/1062/1063). A ``(code, message-prefix)`` entry in
  ``ERROR_ACTIONS_BY_MESSAGE`` wins over the plain code. The research names no reused code whose messages need
  DIFFERENT actions, so that table starts empty (ledger Ruling A1-2).
"""

from __future__ import annotations

from app.abdm.errors import AbdmAction

ERROR_ACTIONS: dict[str, AbdmAction] = {
    # Research §2.2: "a 404 can carry ABDM-1016 invalid timestamp" — the same REQUEST-ID will not be accepted again.
    "ABDM-1016": AbdmAction.NEW_REQUEST_ID,
    # Research §2.2: rate limits (thresholds not published).
    "ABDM-1022": AbdmAction.BACKOFF,      # "Too many requests"
    "ABDM-1027": AbdmAction.BLOCKED,      # "You are blocked. Please try again after 24 hours."
    # Research §2.4–2.5: consent errors — nothing a retry can fix.
    "ABDM-1061": AbdmAction.CANNOT_PROCEED,   # consent artefact expired
    "ABDM-1062": AbdmAction.CANNOT_PROCEED,   # consent not granted
    "ABDM-1063": AbdmAction.CANNOT_PROCEED,   # requested date range wider than the artefact's
    "ABDM-1112": AbdmAction.CANNOT_PROCEED,   # invalid or expired consent artefact
}

ERROR_ACTIONS_BY_MESSAGE: dict[tuple[str, str], AbdmAction] = {}
