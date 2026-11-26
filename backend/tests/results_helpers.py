"""Shared helpers for plan 04B tests (results): an order at the sample stage, a PDF upload, a report."""

from __future__ import annotations

import itertools

from tests.orders_helpers import B, H, body, key_headers, place, world
from tests.test_people import make_user, sign_in

__all__ = ["PDF", "B", "H", "add_report", "at_sample", "correct", "lab_staff", "upload", "values_for"]

#: A small but real-looking PDF — with NUL and high bytes, as real PDFs have (the app-wide NUL check must ignore it).
PDF = (b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
       b"2 0 obj\n<< /Length 12 >>\nstream\n\x00\x01\x02binary\xff\nendstream\nendobj\n" * 40 + b"trailer\n%%EOF\n")
_phones = itertools.count(9000081001)

#: One quantity per catalogue code we report in tests (FHIR Observation shape).
VALUE = {
    "HB": {"value_quantity": "13.50", "unit": "g/dL", "reference_low": "12.0", "reference_high": "15.5", "flag": "NORMAL"},
    "PLT": {"value_quantity": 250000, "unit": "/uL", "reference_low": 150000, "reference_high": 410000,
            "flag": "NORMAL"},
    "HBA1C": {"value_quantity": "6.1", "unit": "%", "reference_text": "< 5.7 normal", "flag": "HIGH"},
    "CHOL": {"value_quantity": 182, "unit": "mg/dL", "reference_high": 200, "flag": "NORMAL"},
    "TG": {"value_quantity": 140, "unit": "mg/dL", "reference_high": 150, "flag": "NORMAL"},
}
#: Which code stands for an ordered item when reporting values (a panel reports its components).
FOR_ITEM = {"CBC": ["HB", "PLT"], "HBA1C": ["HBA1C"], "LIPID": ["CHOL", "TG"]}


def values_for(*items: str, **overrides) -> list[dict]:
    out = []
    for item in items:
        for code in FOR_ITEM.get(item, [item]):
            out.append({"test_code": code, **VALUE.get(code, {"value_text": "Reported"}), **overrides.get(code, {})})
    return out


async def lab_staff(client, lab_id, role="LAB_STAFF") -> dict:
    phone = str(next(_phones))
    await make_user(lab_id, role=role, phone="+91" + phone, full_name="Lab Bench Test")
    return B((await sign_in(client, phone, "+91" + phone))["session_token"])


async def at_sample(client, make_member_key, owner_conn, *, phone="+919812300401", status="SAMPLE_COLLECTED",
                    sender=None, **order):
    """An order placed by the clinic (mode ①) at the NEAR lab, accepted and sampled (or IN_TESTING)."""
    w = await world(client, make_member_key, owner_conn)
    payload = {**body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=phone), **order}
    o = await place(client, sender(w) if sender else key_headers(w.clinic), payload)
    for step in ("accept", "sample-collected") + (("in-testing",) if status == "IN_TESTING" else ()):
        r = await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
        assert r.status_code == 200, r.text
    return w, o["id"]


async def upload(client, headers, order_id, pdf: bytes = PDF, *, expect=201, content_type="application/pdf"):
    r = await client.post(f"/api/v1/lab/orders/{order_id}/report-files", content=pdf,
                          headers={**headers, "Content-Type": content_type})
    assert r.status_code == expect, r.text
    return r.json()


async def add_report(client, headers, order_id, tests, *, values=None, critical=False, expect=201, file_id=None,
                     **extra):
    file_id = file_id or (await upload(client, headers, order_id))["file_id"]
    payload = {"file_id": file_id, "tests": list(tests), "critical": critical, **extra}
    payload["values"] = values_for(*tests) if values is None else values
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports", json=payload, headers=headers)
    assert r.status_code == expect, r.text
    return r.json()


async def correct(client, headers, order_id, report_id, *, reason="VALUE_ERROR", note=None, values=None,
                  critical=False, expect=201, tests=None):
    file_id = (await upload(client, headers, order_id))["file_id"]
    payload = {"file_id": file_id, "reason": reason, "critical": critical, "tests": list(tests),
               **({"note": note} if note else {}), "values": values if values is not None else values_for(*tests)}
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{report_id}/correction", json=payload,
                          headers=headers)
    assert r.status_code == expect, r.text
    return r.json()


async def move_alert_clock(owner_conn, sql: str, params: dict) -> None:
    """Move an alert's timer columns into the PAST for a test (plan 04B round 3): the database lets "reached nobody"
    and the failure clock only move forward, so the one-way trigger is paused for this owner-role statement."""
    from sqlalchemy import text
    await owner_conn.execute(text("ALTER TABLE critical_alerts DISABLE TRIGGER trg_critical_alerts_one_way"))
    try:
        await owner_conn.execute(text(sql), params)
    finally:
        await owner_conn.execute(text("ALTER TABLE critical_alerts ENABLE TRIGGER trg_critical_alerts_one_way"))
