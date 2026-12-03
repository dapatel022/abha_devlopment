"""Plan WEB task B7 (W-9; amendments-orders §9 "seeing is not acting"): what the caller may do with an order it can see.

★ CALLED, NEVER COPIED (DONT-DO #100): each answer runs the very checks its action route runs, in the same order —
  the route's dashboard write roles (``auth.deps.write_roles_of`` on the route function the running app serves), then the route's own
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


def route_endpoint(app, method: str, path: str):
    """The function the RUNNING app serves ``method path`` with (FastAPI 0.165 nests included routers). Looked up, not
    imported: the orders module never imports the ABDM connector (``tests/test_abdm_isolation.py``)."""
    stack = list(app.routes)
    while stack:
        entry = stack.pop()
        nested = getattr(getattr(entry, "original_router", None), "routes", None)
        if nested:
            stack.extend(nested)
        elif getattr(entry, "path", None) == path and method in (getattr(entry, "methods", None) or ()):
            return entry.endpoint
    raise LookupError(f"{method} {path} is not served")


async def _own(db: AsyncSession, caller: Any, order: Order) -> bool:
    try:
        await service.visible_order(db, caller, order.id, own_only=True)
    except ApiError:
        return False
    return True


async def viewer_actions(db: AsyncSession, caller: Any, order: Order, app) -> ViewerActions:
    """``app``: the running FastAPI app — each action's route function is looked up on it (its write roles)."""
    from app.results.critical import may_acknowledge
    base = "/api/v1/orders/{order_id}"
    own = await _own(db, caller, order)
    return ViewerActions(
        may_cancel=_role_allows(caller, route_endpoint(app, "POST", f"{base}/cancel")) and own,
        may_resend=_role_allows(caller, route_endpoint(app, "POST", f"{base}/resend-link")) and own,
        may_correct_abha=_role_allows(caller, route_endpoint(app, "PATCH", f"{base}/abha")) and own,
        may_acknowledge=_role_allows(caller, route_endpoint(app, "POST", f"{base}/critical-alerts/acknowledge"))
        and await may_acknowledge(db, caller, order))
