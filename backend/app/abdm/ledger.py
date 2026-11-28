"""The request ledger (P6-3): every outgoing ABDM call is a row, written in the SAME transaction as the change that
causes it — so the ledger works as ABDM's own outbox. The worker (``dispatcher``) sends it later; nothing here touches
the network.

★ The body is canonical JSON, encrypted (Fernet, with key fingerprints) and hashed; never readable in SQL.
★ A NO_RETRY op (OTP) is never queued: it is sent inline by ``client.send_sync`` and its row holds no body.
★ ``match_callback`` decides whether an incoming answer belongs to one of OUR requests (P6-5).
"""

from __future__ import annotations

import hashlib
import json
import uuid

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm.models import AbdmDropReason, AbdmRequest, AbdmRequestStatus
from app.abdm.operations import NO_RETRY, Op
from app.security import contacts, crypto


def canonical(body: dict) -> str:
    return json.dumps(body, separators=(",", ":"), sort_keys=True, ensure_ascii=False)


def body_columns(body: dict) -> dict:
    text_ = canonical(body)
    hf, ef = contacts.current_fingerprints()
    return {"body_encrypted": crypto.encrypt(text_), "body_sha256": hashlib.sha256(text_.encode()).hexdigest(),
            "hmac_key_fp": hf, "enc_key_fp": ef}


def read_body(row_body_encrypted: str | None) -> dict | None:
    return json.loads(crypto.decrypt(row_body_encrypted)) if row_body_encrypted else None


async def queue_call(db: AsyncSession, op: Op, body: dict, *, facility_id: str | None, order_id=None,
                     care_context_id=None, root_report_id=None, consent_artefact_id=None, transfer_id=None,
                     link_token_id=None, retry_of_request_id=None, delay_seconds: float = 0,
                     request_id: uuid.UUID | None = None) -> AbdmRequest:
    """Add a call to the caller's transaction (never commits). Refuses a NO_RETRY op (ledger Ruling A3-1: a SAFE sync op
    — a reply such as on-discover — may be queued; the dispatcher marks it DONE on 2xx)."""
    if op in NO_RETRY:
        raise ValueError(f"{op.value} is never queued or retried (P6-7): send it inline")
    row = AbdmRequest(id=request_id or uuid.uuid4(), op=op, facility_id=facility_id, order_id=order_id,
                      care_context_id=care_context_id, root_report_id=root_report_id,
                      consent_artefact_id=consent_artefact_id, transfer_id=transfer_id, link_token_id=link_token_id,
                      retry_of_request_id=retry_of_request_id, status=AbdmRequestStatus.QUEUED, **body_columns(body))
    if delay_seconds > 0:
        row.available_at = func.now() + text(f"make_interval(secs => {float(delay_seconds)})")
    db.add(row)
    await db.flush()
    return row


async def match_callback(db: AsyncSession, response_request_id: uuid.UUID,
                         facility_id: str | None) -> tuple[AbdmRequest | None, AbdmDropReason | None]:
    """(row, None) when the answer belongs to our request still waiting for it, else (row or None, why it is dropped).
    A row still SENDING matches too: ABDM may answer before our "accepted" bookkeeping commits (ledger Ruling A3-3)."""
    row = (await db.execute(select(AbdmRequest).where(AbdmRequest.id == response_request_id))).scalar_one_or_none()
    if row is None:
        return None, AbdmDropReason.UNKNOWN_REQUEST
    if row.status == AbdmRequestStatus.ANSWERED:
        return row, AbdmDropReason.ALREADY_ANSWERED
    if row.status not in (AbdmRequestStatus.ACCEPTED, AbdmRequestStatus.SENDING):
        return row, AbdmDropReason.UNKNOWN_REQUEST
    if row.facility_id is not None and facility_id != row.facility_id:
        return row, AbdmDropReason.FACILITY_MISMATCH
    return row, None
