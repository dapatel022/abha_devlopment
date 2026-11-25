"""The download of a report PDF through a short-lived link (ruling R4B-3).

★ PUBLIC route: the link (``onf_`` + 256 bits, issued after authorisation, a few minutes long) IS the credential, like
  an invite link; it must be rate-limited at the proxy, and the proxy must not log ``/api/v1/files/*`` paths (README).
  Our logs carry the route template only.
★ Round 1 (security I-2): the requester is RE-CHECKED at download — key still active, app still authorised, membership
  not revoked, the patient's link and session still the current ones — not only when the link was issued.
★ Round 1 (data I-5, DONT-DO #46): the lookup is read-only and committed before storage is asked (no pooled connection,
  transaction or row lock held while MinIO answers); then a fresh transaction counts the use and writes the audit row,
  committed BEFORE any byte leaves. The stream itself uses NO database session — it gets plain values.
★ The bytes are decrypted segment by segment; a segment that fails its check stops the stream (no unverified byte is
  sent).
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Path
from fastapi.responses import StreamingResponse

from app.db import DbSession
from app.errors import ApiError, describe_exception
from app.results import service
from app.storage import envelope, s3

router = APIRouter(prefix="/api/v1", tags=["results"])
logger = logging.getLogger("app.results")


async def _guarded(download: service.Download):
    try:
        async for piece in envelope.open_stream(download.file_id, download.object_key, download.wrapped_key):
            yield piece
    except Exception as exc:  # ids and error classes only
        logger.error("report download of file %s stopped: %s", download.file_id, describe_exception(exc))
        raise


@router.get("/files/{token}", response_class=StreamingResponse,
            responses={200: {"content": {"application/pdf": {}}}, 404: {}})
async def download(token: Annotated[str, Path(max_length=100)], db: DbSession):
    found = await service.find_download(db, token)      # read-only; the requester is re-checked (round 1, I-2)
    await db.commit()                                    # no connection or lock held while storage answers (I-3)
    try:
        await s3.client().head(found.object_key)
    except s3.StorageError:
        logger.error("report file %s is not readable from storage", found.file_id)
        raise ApiError(503, "FILE_UNAVAILABLE", "The report cannot be downloaded right now. Try again shortly.",
                       None) from None
    await service.count_download(db, found.link_id)      # counted and audited before any byte goes out
    await db.commit()
    return StreamingResponse(_guarded(found), media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="lab-report-v{found.version}.pdf"',
        "Content-Length": str(found.size_bytes), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        # Round 1 (M-6): a browser that renders it anyway runs nothing and sends no referrer.
        "Content-Security-Policy": "sandbox; default-src 'none'", "Referrer-Policy": "no-referrer"})
