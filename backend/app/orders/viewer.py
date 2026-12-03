"""Plan WEB task B7 (W-9; amendments-orders §9 "seeing is not acting"): what the caller may do with an order it can see.

★ CALLED, NEVER COPIED (DONT-DO #100): each answer runs the very checks its action route runs, in the same order —
  the route's dashboard write roles (``auth.deps.write_roles_of`` on the route function itself), then the route's own
  access rule: ``service.visible_order(..., own_only=True)`` for cancel, resend and the ABHA correction (a doctor acts
  only on orders in their own name, even when they may SEE the clinic's), and ``critical.acknowledge_role`` for the
  acknowledgement (the ordering doctor, a clinic admin, or software naming the person).
★ Only the right to act — not whether the order's STATE allows it now (the route answers 409 for that, and the page
  shows the order's state anyway).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ApiError
from app.orders import service
from app.orders.models import Order
from app.orders.schemas import ViewerActions


def _role_allows(caller: Any, endpoint) -> bool:
    from app.auth.deps import write_roles_of
    return caller.user_id is None or caller.user_role in write_roles_of(endpoint)


async def _own(db: AsyncSession, caller: Any, order: Order) -> bool:
    try:
        await service.visible_order(db, caller, order.id, own_only=True)
    except ApiError:
        return False
    return True


async def viewer_actions(db: AsyncSession, caller: Any, order: Order) -> ViewerActions:
    from app.abdm.router_verify import correct_abha
    from app.orders.router import cancel_order, resend_link
    from app.results.critical import may_acknowledge
    from app.results.router import acknowledge_critical
    own = await _own(db, caller, order)
    return ViewerActions(
        may_cancel=_role_allows(caller, cancel_order) and own,
        may_resend=_role_allows(caller, resend_link) and own,
        may_correct_abha=_role_allows(caller, correct_abha) and own,
        may_acknowledge=_role_allows(caller, acknowledge_critical) and await may_acknowledge(db, caller, order))
