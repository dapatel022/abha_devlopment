"""Review round 2 (Q-5, spec I-5 / M-4): the ABHA on an order can be corrected — by its SENDER.

``PATCH /api/v1/orders/{order_id}/abha`` (``router_verify``): the sender of the order (a doctor only for orders in their
own name; a family app names the person, ``X-Actor-Id``; ``Idempotency-Key`` required) sets or corrects the order's
ABHA number and/or address. Under the order lock (DONT-DO #61) it is refused 409 ``ABHA_LOCKED`` once a care context of
the order is linked or being linked (ABDM gives us no way to un-link — the database refuses it too, migration 0070), or
once a verification has BOUND the order to an ABHA the new values are not (C-10: a binding is never overwritten by a
different identity). Audited (``order.abha_corrected``: which identifier changed, never its value). Works with ABDM off
(the plan-04B agreement needs an ABHA on the order too). The patient still confirms the corrected ABHA with ABDM's code.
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
        raise ApiError(409, "ABHA_LOCKED", "This order's results are linked (or being linked) to an ABHA record; its "
                       "ABHA can no longer be changed", None)
    digits = crypto.decrypt(protected_number[1]) if protected_number else None
    plain_address = crypto.decrypt(protected_address[1]) if protected_address else None
    binding = await m1_binding(db, order.id)
    if binding is not None and (
            (plain_address is not None and binding.abha_address_digest not in crypto.lookup_digests(
                plain_address, purpose="abha_address"))
            or (digits is not None and (binding.abha_digest is None or binding.abha_digest not in crypto.lookup_digests(
                digits, purpose="abha")))):
        raise ApiError(409, "ABHA_LOCKED", "The ABHA on this order was confirmed with ABDM's code; it cannot be "
                       "changed to another one", None)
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
                                                             "address_changed": address_changed})
        if get_settings().ABDM_ENABLED:
            from app.abdm.publish import requeue_waiting
            await requeue_waiting(db, order_id=order.id)
    return await results_abha.view(db, order, for_patient=False)
