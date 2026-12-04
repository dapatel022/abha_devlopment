"""Count-only alert routes for the web pages' background checks (plan WEB task B3; WD-9).

★ COUNTS ONLY, PATIENT-FREE: no ids, no names, no tests — so a page can poll them every 60 seconds without reading
  patients' data. NOT audited (nothing about a patient is shown); never a results read (it never clears a flag — E-7).
★ ONE RULE WITH THE LISTS (DONT-DO #100): the clinic's counts are the totals of ``service.list_orders`` with
  ``critical=True`` and ``attention=True`` (the same ``service.list_clauses``, the caller's visibility included); the
  lab's are the lab list's totals for SENT, ``critical=true`` (an OPEN critical alert of this lab's reports,
  ``lab.open_alert_clause``) and ``overdue=true`` (``lab.overdue_clause``) — ``lab.lab_list_clauses`` (web review round 2,
  Z-5: the list's filters and marks are these clauses).
★ BACKGROUND (plan WEB B4): the routes are ``@background_read`` — they never keep a dashboard session alive.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.orders import lab, service
from app.orders.states import OrderStatus


async def clinic_counts(db: AsyncSession, caller: Any) -> dict:
    critical = await service.list_clauses(db, caller, critical=True)
    attention = await service.list_clauses(db, caller, attention=True)
    return {"critical_unacknowledged": await service.count_where(db, critical),
            "attention": await service.count_where(db, attention)}


async def lab_counts(db: AsyncSession, lab_id: uuid.UUID) -> dict:
    """The lab list's own filters' totals (Z-5: ``critical=true`` and ``overdue=true`` are these clauses)."""
    return {"new_orders": await service.count_where(db, lab.lab_list_clauses(lab_id, [OrderStatus.SENT])),
            "critical_open": await service.count_where(db, lab.lab_list_clauses(lab_id, critical=True)),
            "overdue": await service.count_where(db, lab.lab_list_clauses(lab_id, overdue=True))}
