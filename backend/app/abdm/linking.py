"""Inbox handlers for HIP-initiated linking (P6-12, P6-17; Task A9): the link token, the link's confirmation, the
notify's confirmation, the SMS link's answer — and the two "stop serving" notes (OD6-4, OD6-7).

★ "PUBLISHED" means ABDM CONFIRMED: ``on_carecontext`` success covers every chain current when the link was requested
  (its LINK_REQUESTED events); ``on-notify`` success covers one chain. The transaction locks the order row FIRST, then
  calls ``results.abha.record_publication`` with ``published_at = now()`` (the database clock) — no billing import, no
  billing lock (K-6, K-9). The database refuses a publication unless the latest answer is AGREED (plan 07); under
  ``AUTO_UNLESS_DECLINED`` with no answer the link happens but no publication is counted (ledger Ruling A9-3).
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm.inbox import register_callback
from app.abdm.models import (
    AbdmCallback,
    AbdmCareContext,
    AbdmCareContextEvent,
    AbdmLinkToken,
    AbdmRequest,
    CareContextEventKind,
    CareContextState,
)
from app.abdm.operations import CallbackKind
from app.config import get_settings
from app.security import contacts, crypto

#: Error codes that mean "the link token is no longer good" — NONE are documented (research §4.15); Part B fills this.
TOKEN_ERROR_CODES: frozenset[str] = frozenset()


def _error(body: dict) -> str | None:
    error = body.get("error")
    if isinstance(error, dict) and error.get("code"):
        return str(error["code"])
    status = body.get("status") or (body.get("acknowledgement") or {}).get("status")
    if isinstance(status, str) and status.upper() not in ("SUCCESS", "OK"):
        return status[:32]
    return None


async def _request(db: AsyncSession, row: AbdmCallback) -> AbdmRequest | None:
    return await db.get(AbdmRequest, row.response_request_id) if row.response_request_id else None


async def _lock_order_of(db: AsyncSession, order_id: uuid.UUID):
    from app.abdm.publish import _locked
    return await _locked(db, order_id)


async def publish_chain(db: AsyncSession, order, lab_id: uuid.UUID, root_id: uuid.UUID) -> bool:
    """Record the chain's publication when the database's own rule (latest answer AGREED, a released report) holds."""
    from app.results.abha import publishable, record_publication
    if not await publishable(db, order.id):
        return False
    released = (await db.execute(text(
        "SELECT NOT EXISTS (SELECT 1 FROM order_reports WHERE id = :r AND withdrawn_at IS NOT NULL) AND EXISTS "
        "(SELECT 1 FROM order_reports WHERE order_id = :o AND superseded_at IS NULL AND withdrawn_at IS NULL)"),
        {"r": root_id, "o": order.id})).scalar_one()
    if not released:
        return False
    return await record_publication(db, lab_id=lab_id, order_id=order.id, root_report_id=root_id,
                                    published_at=func.now())


@register_callback(CallbackKind.ON_GENERATE_TOKEN)
async def on_generate_token(db: AsyncSession, row: AbdmCallback, body: dict) -> None:
    from app.abdm.publish import requeue_waiting
    req = await _request(db, row)
    if req is None or req.care_context_id is None:
        return
    cc = await db.get(AbdmCareContext, req.care_context_id)
    if cc.state == CareContextState.WRONG_PATIENT:
        return                                   # round 3 (S-1): a care context marked wrong-patient never moves again
    token = body.get("linkToken")
    if _error(body) is not None or not isinstance(token, str) or not token:
        await _lock_order_of(db, cc.order_id)
        if cc.state not in (CareContextState.LINKED, CareContextState.LINK_FAILED):
            cc.state = CareContextState.LINK_FAILED
        db.add(AbdmCareContextEvent(care_context_id=cc.id, kind=CareContextEventKind.LINK_FAILED, request_id=req.id,
                                    callback_id=row.id))
        return
    # Review round 2 (data M-2, NB-031 g): the token belongs to the ABHA address it was ASKED for (the request's body) —
    # an order re-verified to another address after its care context was linked asks for that address's token, and the
    # next publish must find it there (else every publish asked again).
    from app.abdm.ledger import read_body
    asked = (read_body(req.body_encrypted) or {}).get("abhaAddress")
    address = asked if isinstance(asked, str) and asked else crypto.decrypt(cc.abha_address_encrypted)
    hf, ef = contacts.current_fingerprints()
    db.add(AbdmLinkToken(lab_member_id=cc.lab_member_id,
                         abha_address_digest=crypto.lookup_digest(address, purpose="abha_address"),
                         abha_address_encrypted=crypto.encrypt(address), token_encrypted=crypto.encrypt(token),
                         hmac_key_fp=hf, enc_key_fp=ef, request_id=req.id,
                         expires_at=func.now() + text(f"make_interval(days => {int(get_settings().ABDM_LINK_TOKEN_TTL_DAYS)})")))
    await db.flush()
    # Every care context of (lab, address) waiting for a token: its order is re-queued (the gate decides).
    digests = crypto.lookup_digests(address, purpose="abha_address")
    for order_id in (await db.execute(select(AbdmCareContext.order_id).where(
            AbdmCareContext.lab_member_id == cc.lab_member_id, AbdmCareContext.abha_address_digest.in_(digests),
            AbdmCareContext.state != CareContextState.LINKED))).scalars():
        await requeue_waiting(db, order_id=order_id)


@register_callback(CallbackKind.ON_CARECONTEXT)
async def on_carecontext(db: AsyncSession, row: AbdmCallback, body: dict) -> None:
    from app.abdm.dispatcher import retry_as_new_row
    from app.abdm.error_codes import ERROR_ACTIONS
    from app.abdm.errors import AbdmAction
    from app.abdm.publish import requeue_waiting
    req = await _request(db, row)
    if req is None or req.care_context_id is None:
        return
    cc = await db.get(AbdmCareContext, req.care_context_id)
    order = await _lock_order_of(db, cc.order_id)          # the order row FIRST (K-9)
    await db.refresh(cc)
    if cc.state == CareContextState.WRONG_PATIENT:
        return                                   # round 3 (S-1): never linked, never published
    error = _error(body)
    if error is not None:
        if cc.state != CareContextState.LINKED:
            cc.state = CareContextState.LINK_FAILED
        db.add(AbdmCareContextEvent(care_context_id=cc.id, kind=CareContextEventKind.LINK_FAILED, request_id=req.id,
                                    callback_id=row.id))
        if ERROR_ACTIONS.get(error) == AbdmAction.NEW_REQUEST_ID:
            from app.abdm.dispatcher import _may_replace
            if await _may_replace(db, req.id):                # P-19: one replacement per original, never a storm
                await retry_as_new_row(db, req.id, delay_seconds=get_settings().ABDM_1016_RETRY_DELAY_SECONDS)
        elif error in TOKEN_ERROR_CODES:
            await requeue_waiting(db, order_id=order.id)     # a new token is requested once (the old one expired)
        return                                               # otherwise: the operator's list (answer_status)
    if cc.state != CareContextState.LINKED:
        cc.state = CareContextState.LINKED
        cc.linked_at = func.now()
    db.add(AbdmCareContextEvent(care_context_id=cc.id, kind=CareContextEventKind.LINKED, request_id=req.id,
                                callback_id=row.id))
    await db.flush()
    for root_id in (await db.execute(select(AbdmCareContextEvent.root_report_id).where(
            AbdmCareContextEvent.request_id == req.id,
            AbdmCareContextEvent.kind == CareContextEventKind.LINK_REQUESTED))).scalars():
        if root_id is not None:
            await publish_chain(db, order, cc.lab_member_id, root_id)
    await requeue_waiting(db, order_id=order.id)             # chains that arrived while the link was in flight


@register_callback(CallbackKind.CONTEXT_ON_NOTIFY)
async def context_on_notify(db: AsyncSession, row: AbdmCallback, body: dict) -> None:
    req = await _request(db, row)
    if req is None or req.care_context_id is None or _error(body) is not None:
        return
    cc = await db.get(AbdmCareContext, req.care_context_id)
    order = await _lock_order_of(db, cc.order_id)
    await db.refresh(cc)
    if cc.state == CareContextState.WRONG_PATIENT:
        return                                   # round 3 (S-1): a late notify answer publishes nothing
    db.add(AbdmCareContextEvent(care_context_id=cc.id, kind=CareContextEventKind.NOTIFIED,
                                root_report_id=req.root_report_id, request_id=req.id, callback_id=row.id))
    if req.root_report_id is not None:
        await publish_chain(db, order, cc.lab_member_id, req.root_report_id)


@register_callback(CallbackKind.SMS_ON_NOTIFY)
async def sms_on_notify(db: AsyncSession, row: AbdmCallback, body: dict) -> None:
    """SUCCESS / ERRORED is recorded on the ledger row by the inbox (``answer_status``); nothing else to do."""
    return None


# ------------------------------------------------------------------------------------ stopping (OD6-4, OD6-7)
async def note_declined(db: AsyncSession, order) -> None:
    """A "no" after linking: serving and notifying stop at once (they re-check the latest answer); the operator's list
    ``declined-after-link`` gets an event."""
    for cc_id in (await db.execute(select(AbdmCareContext.id).where(
            AbdmCareContext.order_id == order.id, AbdmCareContext.state == CareContextState.LINKED))).scalars():
        db.add(AbdmCareContextEvent(care_context_id=cc_id, kind=CareContextEventKind.SERVING_STOPPED_DECLINED))
    await db.flush()


async def note_withdrawn(db: AsyncSession, order, report) -> None:
    """A withdrawn report of a LINKED care context is never served again; listed for the operator (WRONG_PATIENT
    first: its display stays in the wrong person's ABHA app)."""
    from app.abdm.publish import root_of
    cc = (await db.execute(select(AbdmCareContext).where(
        AbdmCareContext.order_id == order.id, AbdmCareContext.lab_member_id == report.lab_member_id,
        AbdmCareContext.state == CareContextState.LINKED))).scalar_one_or_none()
    if cc is None:
        return
    db.add(AbdmCareContextEvent(care_context_id=cc.id, kind=CareContextEventKind.SERVING_STOPPED_WITHDRAWN,
                                root_report_id=await root_of(db, report.id)))
    await db.flush()
