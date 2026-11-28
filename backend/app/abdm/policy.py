"""The owner's decisions OD6-1..OD6-3 as pure functions of the settings (P6-13, P6-15, P6-24, P6-25), and the care
context's bland display name (P6-11). Built with the RECOMMENDED answers as defaults; each is a setting."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def care_context_display(hip_name: str, first_report_at: datetime) -> str:
    """``Lab report, <hip_name>, <DD Mon YYYY>`` — the India date of the first report. Never a test name, a result or a
    diagnosis (ABDM's rule; the display stays in the patient's ABHA app for good)."""
    return f"Lab report, {hip_name}, {first_report_at.astimezone(IST).strftime('%d %b %Y')}"
