"""Gateway headers (research §2.2; P6-3, P6-10).

★ TIMESTAMP comes from the HOST clock (NTP-synced), never the database clock: on the dev machine the Docker VM can lag
  by 15 minutes (NB-020), which ABDM answers with ABDM-1016. The value is SENT, never compared with now() (DONT-DO #30
  is about comparisons). Ledger/plan ruling P6-10.
★ REQUEST-ID is the ledger row's id: ABDM's idempotency key. A retry keeps it with a fresh TIMESTAMP.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone


def format_timestamp(moment: datetime) -> str:
    """``YYYY-MM-DDTHH:MM:SS.mmmZ`` in UTC, always three digits of milliseconds."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("TIMESTAMP needs an aware datetime")
    utc = moment.astimezone(timezone.utc)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def build_headers(*, request_id: uuid.UUID, cm_id: str, token: str | None, hip_id: str | None = None,
                  hiu_id: str | None = None, link_token: str | None = None, x_token: str | None = None,
                  now: datetime | None = None) -> dict[str, str]:
    headers = {"REQUEST-ID": str(request_id), "TIMESTAMP": format_timestamp(now or datetime.now(timezone.utc)),
               "X-CM-ID": cm_id}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if hip_id is not None:
        headers["X-HIP-ID"] = hip_id
    if hiu_id is not None:
        headers["X-HIU-ID"] = hiu_id
    if link_token is not None:
        headers["X-LINK-TOKEN"] = link_token
    if x_token is not None:
        # The ABHA user token (research §2.3 "X-token"). The "Bearer " prefix is UNCONFIRMED (ledger Ruling A1-3; B3).
        headers["X-token"] = f"Bearer {x_token}"
    return headers
