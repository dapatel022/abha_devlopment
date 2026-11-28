"""Paise arithmetic, India months and financial years, and the rupee text (plan 07, P7-11, P7-14, P7-15).

★ All money is an ``int`` number of paise. Rounding is half-up on integers only (``round_half_up_div``); nothing here
  uses float, Decimal, ``/`` or ``round()`` (tests/test_billing_money.py walks the source).
★ An India month is the calendar month in ``Asia/Kolkata`` (UTC+05:30, no daylight saving). The database computes the
  same thing with ``india_month(ts)`` (migration 0052); a test compares both on 200+ instants under two session time
  zones.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from app.errors import ApiError

IST = ZoneInfo("Asia/Kolkata")
_MONTH = re.compile(r"([0-9]{4})-(0[1-9]|1[0-2])")   # used with fullmatch (DONT-DO #11)
_MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                "November", "December")


def round_half_up_div(numerator: int, denominator: int) -> int:
    """``numerator / denominator`` rounded half-up, in integers. Money is never negative where this is used."""
    if denominator <= 0:
        raise ValueError("denominator must be positive")
    if numerator < 0:
        raise ValueError("numerator must not be negative")
    return (2 * numerator + denominator) // (2 * denominator)


def tax_paise(taxable_paise: int, rate_bp: int) -> int:
    """Tax at ``rate_bp`` basis points (1800 = 18 %), half-up to the paisa (P7-14; accountant Q-A4)."""
    return round_half_up_div(taxable_paise * rate_bp, 10_000)


def _aware(moment: datetime) -> datetime:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("a time without a time zone cannot be placed in an India month")
    return moment


def india_date(moment: datetime) -> date:
    return _aware(moment).astimezone(IST).date()


def india_month(moment: datetime) -> date:
    """The 1st of the India month of ``moment``."""
    return india_date(moment).replace(day=1)


def month_start_utc(month: date) -> datetime:
    """The UTC instant at which the India month ``month`` starts."""
    return datetime.combine(month.replace(day=1), time(0, 0), tzinfo=IST).astimezone(timezone.utc)


def next_month(month: date) -> date:
    return date(month.year + 1, 1, 1) if month.month == 12 else date(month.year, month.month + 1, 1)


def previous_month(month: date) -> date:
    return date(month.year - 1, 12, 1) if month.month == 1 else date(month.year, month.month - 1, 1)


def parse_month(text: str) -> date:
    """``"2026-11"`` → ``date(2026, 11, 1)``; anything else is 422 MONTH_INVALID."""
    found = _MONTH.fullmatch(text) if isinstance(text, str) else None
    if found is None:
        raise ApiError(422, "MONTH_INVALID", "A month is written YYYY-MM, e.g. 2026-11", "month")
    return date(int(found.group(1)), int(found.group(2)), 1)


def format_month(month: date) -> str:
    return f"{month.year:04d}-{month.month:02d}"


def month_label(month: date) -> str:
    return f"{_MONTH_NAMES[month.month - 1]} {month.year}"


def day_label(day: date) -> str:
    """``"13 Dec 2026"`` — the date as the texts print it."""
    return f"{day.day} {_MONTH_NAMES[day.month - 1][:3]} {day.year}"


def financial_year(day: date) -> str:
    """India's financial year (April–March): ``2027-03-31`` → ``"2026-27"``."""
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start:04d}-{(start + 1) % 100:02d}"


def fy_short(fy: str) -> str:
    """``"2026-27"`` → ``"2627"`` (the invoice-number form)."""
    return fy[2:4] + fy[5:7]


def _group_indian(whole: int) -> str:
    digits = str(whole)
    if len(digits) <= 3:
        return digits
    head, tail = digits[:-3], digits[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ",".join(groups) + "," + tail


def format_inr(paise: int) -> str:
    """Indian grouping, always two decimals: ``12_345_678`` → ``"₹1,23,456.78"``; negatives as ``"-₹20.00"``."""
    sign = "-" if paise < 0 else ""
    whole, part = divmod(abs(paise), 100)
    return f"{sign}₹{_group_indian(whole)}.{part:02d}"
