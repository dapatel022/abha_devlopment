"""Review round 2 (Q-5, spec I-5 / M-4): the ABHA on an order can be corrected — by its SENDER.

``PATCH /api/v1/orders/{order_id}/abha`` (``router_verify``): the sender of the order (a doctor only for orders in their
own name; a family app names the person, ``X-Actor-Id``; ``Idempotency-Key`` required) sets or corrects the order's
ABHA number and/or address. Under the order lock (DONT-DO #61) it is refused 409 ``ABHA_LOCKED`` once a care context of
the order is linked or being linked (ABDM gives us no way to un-link — the database refuses it too, migration 0070; the
text names the step that exists then: the network operator's wrong-ABHA mark). Review round 3 (S-1, replacing round 2's
R2-10 lock in this state): when a code check BOUND the order to an ABHA and nothing is linked yet, the sender may replace
it — the old binding is released (``abha_binding_releases``, audited ``abha.binding_released``) and any unlinked care
context bound to it is marked WRONG_PATIENT. Audited (``order.abha_corrected``: which identifier changed, never its
value). Works with ABDM off (the plan-04B agreement needs an ABHA on the order too). The patient confirms the corrected
ABHA with ABDM's code as usual.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ApiError
from app.security import crypto


async def correct(db: AsyncSession, caller: Any, order_id: uuid.UUID, number: str | None, address: str | None):
    from app.abdm.policy import m1_binding
    from app.audit.service import record_for
    from app.config import get_settings
    from app.orders import service as orders
    from app.results import abha as results_abha
    if not number and not address:
        raise ApiError(422, "ABHA_REQUIRED", "Send abha_number and/or abha_address", "abha_number")
    order = await orders.visible_order(db, caller, order_id, own_only=True)
    orders.require_family_actor(caller, order, "corrected the ABHA")
    protected_number = orders._protect_abha(number) if number else None
    protected_address = orders._protect_abha_address(address) if address else None
    await orders.lock_parties(db, order)
    order = await orders.lock_order(db, order.id)
    if (await db.execute(text("SELECT EXISTS (SELECT 1 FROM abdm_care_contexts WHERE order_id = :o AND state IN "
                              "('LINKED', 'LINKING'))"), {"o": order.id})).scalar_one():
        # Review round 3 (S-3): the step that exists once linked — the network operator's wrong-ABHA mark.
        from app.abdm.verification import support_contact
        raise ApiError(409, "ABHA_LOCKED", "This order's results are linked (or being linked) to an ABHA record, so its "
                       "ABHA can no longer be changed here. If that ABHA is not the patient's, contact "
                       f"{support_contact()}: the network operator can mark it as the wrong person's, after which the "
                       "right ABHA can be added", None)
    digits = crypto.decrypt(protected_number[1]) if protected_number else None
    plain_address = crypto.decrypt(protected_address[1]) if protected_address else None
    binding = await m1_binding(db, order.id)
    released = 0
    if binding is not None and (
            (plain_address is not None and binding.abha_address_digest not in crypto.lookup_digests(
                plain_address, purpose="abha_address"))
            or (digits is not None and (binding.abha_digest is None or binding.abha_digest not in crypto.lookup_digests(
                digits, purpose="abha")))):
        # Review round 3 (S-1, replaces R2-10's lock in this state): nothing is linked yet, so the sender may replace
        # the ABHA a code check bound — the old binding is released (audited) and any unlinked care context bound to it
        # is marked WRONG_PATIENT (its address is set once); the patient then confirms the corrected ABHA.
        released = await release_for_correction(db, caller, order, "SENDER_CORRECTION")
    number_changed = digits is not None and (order.abha_digest is None or order.abha_digest not in
                                             crypto.lookup_digests(digits, purpose="abha"))
    address_changed = plain_address is not None and (order.abha_address_digest is None or order.abha_address_digest
                                                     not in crypto.lookup_digests(plain_address,
                                                                                  purpose="abha_address"))
    if number_changed:
        order.abha_digest, order.abha_encrypted, order.abha_mask, order.abha_checksum_valid = protected_number
    if address_changed:
        order.abha_address_digest, order.abha_address_encrypted, order.abha_address_mask = protected_address
    if number_changed or address_changed:
        await db.flush()
        await record_for(db, caller, action="order.abha_corrected", subject_type="order", subject_id=order.id,
                         member_id=caller.member_id, detail={"order_id": order.id, "number_changed": number_changed,
                                                             "address_changed": address_changed,
                                                             **({"bindings_released": released} if released else {})})
        if get_settings().ABDM_ENABLED:
            from app.abdm.publish import requeue_waiting
            await requeue_waiting(db, order_id=order.id)
    return await results_abha.view(db, order, for_patient=False)


async def mark_wrong_patient(db: AsyncSession, order, *, only_unlinked: bool) -> list:
    """Review round 3 (S-1): every live care context of the order that carries an ABHA address (an unlinked one bound to
    the released ABHA, or — the operator's route — a linked one) becomes WRONG_PATIENT, with an event. Returns them."""
    from sqlalchemy import select

    from app.abdm.models import AbdmCareContext, AbdmCareContextEvent, CareContextEventKind, CareContextState
    q = select(AbdmCareContext).where(AbdmCareContext.order_id == order.id,
                                      AbdmCareContext.state != CareContextState.WRONG_PATIENT,
                                      AbdmCareContext.abha_address_digest.is_not(None))
    if only_unlinked:
        q = q.where(AbdmCareContext.state.not_in((CareContextState.LINKED, CareContextState.LINKING)))
    marked = list((await db.execute(q.with_for_update())).scalars())
    for cc in marked:
        cc.state = CareContextState.WRONG_PATIENT
        db.add(AbdmCareContextEvent(care_context_id=cc.id, kind=CareContextEventKind.WRONG_PATIENT))
    await db.flush()
    return marked


async def release_for_correction(db: AsyncSession, caller: Any, order, reason_code: str) -> int:
    """Review round 3 (S-1): the sender replaces a bound ABHA before anything was linked — every live binding released
    (append-only rows), the unlinked care contexts bound to it marked, one audit row (no identifier in it)."""
    from app.abdm.policy import release_bindings
    from app.audit.service import record_for
    released = await release_bindings(db, order.id, reason_code)
    marked = await mark_wrong_patient(db, order, only_unlinked=True)
    await record_for(db, caller, action="abha.binding_released", subject_type="order", subject_id=order.id,
                     member_id=caller.member_id, detail={"order_id": order.id, "reason_code": reason_code,
                                                         "bindings_released": released,
                                                         "care_contexts_marked": len(marked)})
    return released


async def mark_wrong_abha(db: AsyncSession, order_id: uuid.UUID, reason_code: str, *, audit: dict) -> dict:
    """Review round 3 (S-1): the operator's wrong-ABHA mark (``router_admin.wrong_abha``) — under the order lock: every
    care context of the order that carries an address → WRONG_PATIENT, every QUEUED or PUSHING transfer covering one
    cancelled, every live binding released, one audit row (ids and counts). 409 LINK_IN_FLIGHT while a link is in flight,
    409 NOTHING_BOUND when nothing is bound or linked."""
    from sqlalchemy import select

    from app.abdm import policy, transfer
    from app.abdm.models import AbdmCareContext, CareContextState
    from app.audit.service import AuditService
    from app.orders import service as orders
    from app.orders.models import Order
    order = await db.get(Order, order_id)
    if order is None:
        raise ApiError(404, "ORDER_NOT_FOUND", "No such order", None)
    await orders.lock_parties(db, order)
    order = await orders.lock_order(db, order_id)
    states = set((await db.execute(select(AbdmCareContext.state).where(AbdmCareContext.order_id == order_id))
                  ).scalars())
    if CareContextState.LINKING in states:
        raise ApiError(409, "LINK_IN_FLIGHT", "A link of this order is in flight; try again in a few minutes", None)
    if await policy.m1_binding(db, order_id) is None and CareContextState.LINKED not in states:
        raise ApiError(409, "NOTHING_BOUND", "This order is not bound or linked to any ABHA", None)
    marked = await mark_wrong_patient(db, order, only_unlinked=False)
    cancelled = await transfer.cancel_for_care_contexts(db, [cc.reference for cc in marked])
    released = await policy.release_bindings(db, order_id, reason_code)
    await AuditService(db).record(**audit, action="abdm.wrong_abha_marked", subject_type="order",
                                  subject_id=str(order_id), detail={
                                      "order_id": order_id, "reason_code": reason_code,
                                      "care_context_ids": [cc.id for cc in marked], "bindings_released": released,
                                      "transfers_cancelled": cancelled})
    return {"order_id": order_id, "care_contexts_marked": len(marked), "bindings_released": released,
            "transfers_cancelled": cancelled, "abdm_unlink": "NOT_SENT_PART_B"}

