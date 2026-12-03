"""Count-only alert routes for the web pages' background checks (plan WEB task B3; WD-9).

★ COUNTS ONLY, PATIENT-FREE: no ids, no names, no tests — so a page can poll them every 60 seconds without reading
  patients' data. NOT audited (nothing about a patient is shown); never a results read (it never clears a flag — E-7).
★ ONE RULE WITH THE LISTS (DONT-DO #100): the clinic's counts are the totals of ``service.list_orders`` with
  ``critical=True`` and ``attention=True`` (the same ``service.list_clauses``, the caller's visibility included); the
  lab's are the lab list's total for SENT (``lab.lab_list_clauses``), the orders whose lab view shows an OPEN critical
  alert of this lab's reports (``results.service.open_alert_conditions``), and those its view marks ``overdue``
  (``lab.overdue_clause``).
★ BACKGROUND (plan WEB B4): the routes are ``@background_read`` — they never keep a dashboard session alive.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.orders import lab, service
from app.orders.models import Order
from app.orders.states import OrderStatus


async def clinic_counts(db: AsyncSession, caller: Any) -> dict:
    critical = await service.list_clauses(db, caller, critical=True)
    attention = await service.list_clauses(db, caller, attention=True)
    return {"critical_unacknowledged": await service.count_where(db, critical),
            "attention": await service.count_where(db, attention)}


def lab_open_alert_clause(lab_id: uuid.UUID):
    """An open critical alert on one of THIS lab's reports of the order (the lab view's ``critical_alert``)."""
    from sqlalchemy.orm import aliased

    from app.results.models import CriticalAlert, OrderReport
    from app.results.service import open_alert_conditions
    mine = aliased(OrderReport)     # open_alert_conditions has its own OrderReport subquery: never correlate into it
    return exists(select(CriticalAlert.id).join(mine, mine.id == CriticalAlert.report_id).where(
        CriticalAlert.order_id == Order.id, mine.lab_member_id == lab_id, *open_alert_conditions()))


async def lab_counts(db: AsyncSession, lab_id: uuid.UUID) -> dict:
    base = lab.lab_list_clauses(lab_id)
    return {"new_orders": await service.count_where(db, lab.lab_list_clauses(lab_id, [OrderStatus.SENT])),
            "critical_open": await service.count_where(db, [*base, lab_open_alert_clause(lab_id)]),
            "overdue": await service.count_where(db, [*base, lab.overdue_clause()])}
