"""Plan 07 Task 6: payments through a provider-agnostic port with one write path (P7-16)."""

from __future__ import annotations

import json
import uuid
from datetime import date

import pytest
from sqlalchemy import text

from tests.billing_helpers import approved_lab, current_india_month
from tests.catalogue_helpers import OP


def _payment(amount=120_242, ref="UPI-TEST-0001", method="UPI", received_on: date | None = None) -> dict:
    return {"amount_paise": amount, "method": method, "reference": ref,
            "received_on": (received_on or date(2026, 11, 1)).isoformat()}


async def test_manual_payment_recorded_once_by_reference(client, operator_key, make_member_key, owner_conn):
    lab = await approved_lab(make_member_key, owner_conn)
    url = f"/api/v1/admin/billing/labs/{lab.member_id}/payments"
    first = await client.post(url, json=_payment(), headers=OP(operator_key))
    assert first.status_code == 201, first.text
    out = first.json()
    assert (out["payment_kind"], out["amount_paise"], out["method"], out["reference"]) == ("PAYMENT", 120_242, "UPI",
                                                                                           "UPI-TEST-0001")
    again = await client.post(url, json=_payment(), headers=OP(operator_key))
    assert again.status_code == 200 and again.json()["payment_id"] == out["payment_id"]
    assert (await owner_conn.execute(text("SELECT count(*) FROM payments"))).scalar_one() == 1
    conflict = await client.post(url, json=_payment(120_241), headers=OP(operator_key))
    assert (conflict.status_code, conflict.json()["detail"]["code"]) == (409, "PAYMENT_REFERENCE_CONFLICT")
    other = await approved_lab(make_member_key, owner_conn, name="Other Lab – TEST ONLY")
    elsewhere = await client.post(f"/api/v1/admin/billing/labs/{other.member_id}/payments", json=_payment(),
                                  headers=OP(operator_key))
    # review round 2 (data M-2): a reference is unique per lab and method — another lab's payment is its own
    assert elsewhere.status_code == 201, elsewhere.text
    audit = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'billing.payment_recorded' "
                                           "ORDER BY occurred_at"))).scalars().all()
    assert audit == [{"payment_id": out["payment_id"], "amount_paise": 120_242, "method": "UPI"},
                     {"payment_id": elsewhere.json()["payment_id"], "amount_paise": 120_242, "method": "UPI"}]
    assert "UPI-TEST-0001" not in json.dumps(audit)
    for bad in (_payment(0), _payment(ref="UPI 0001"), _payment(ref="x" * 65), {**_payment(), "method": "PROVIDER"}):
        assert (await client.post(url, json=bad, headers=OP(operator_key))).status_code == 422
    month = await current_india_month(owner_conn)
    from app.billing.money import next_month
    future = await client.post(url, json=_payment(ref="UPI-FUTURE-1", received_on=next_month(next_month(month))),
                               headers=OP(operator_key))
    assert (future.status_code, future.json()["detail"]["code"]) == (422, "RECEIVED_ON_IN_THE_FUTURE")
    member = await client.post(url, json=_payment(ref="UPI-SELF-1"), headers={"X-API-Key": lab.raw})
    assert member.status_code == 403
    from tests.test_lab_list import approved_clinic
    clinic = await approved_clinic(make_member_key, owner_conn)
    not_lab = await client.post(f"/api/v1/admin/billing/labs/{clinic.member_id}/payments",
                                json=_payment(ref="UPI-CLINIC-1"), headers=OP(operator_key))
    assert (not_lab.status_code, not_lab.json()["detail"]["code"]) == (404, "LAB_NOT_FOUND")


async def test_payment_reversal_is_a_new_row(client, operator_key, make_member_key, owner_conn):
    lab = await approved_lab(make_member_key, owner_conn)
    paid = (await client.post(f"/api/v1/admin/billing/labs/{lab.member_id}/payments", json=_payment(),
                              headers=OP(operator_key))).json()
    url = f"/api/v1/admin/billing/payments/{paid['payment_id']}/reverse"
    r = await client.post(url, json={"reason": "BOUNCED"}, headers=OP(operator_key))
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "IDEMPOTENCY_KEY_REQUIRED")
    r = await client.post(url, json={"reason": "BOUNCED"}, headers={**OP(operator_key), "Idempotency-Key": "rev-0001"})
    assert r.status_code == 201, r.text
    assert (r.json()["payment_kind"], r.json()["amount_paise"]) == ("REVERSAL", 120_242)
    replay = await client.post(url, json={"reason": "BOUNCED"}, headers={**OP(operator_key),
                                                                        "Idempotency-Key": "rev-0001"})
    assert replay.status_code == 201 and replay.json()["payment_id"] == r.json()["payment_id"]
    twice = await client.post(url, json={"reason": "BOUNCED"}, headers={**OP(operator_key),
                                                                       "Idempotency-Key": "rev-0002"})
    assert (twice.status_code, twice.json()["detail"]["code"]) == (409, "ALREADY_REVERSED")
    rows = (await owner_conn.execute(text("SELECT kind, amount_paise, reverses_payment_id, reversal_reason FROM payments "
                                          "ORDER BY recorded_at"))).all()
    assert [tuple(x) for x in rows] == [("PAYMENT", 120_242, None, None),
                                        ("REVERSAL", 120_242, uuid.UUID(paid["payment_id"]), "BOUNCED")]
    reverse_reversal = await client.post(f"/api/v1/admin/billing/payments/{r.json()['payment_id']}/reverse",
                                         json={"reason": "BOUNCED"},
                                         headers={**OP(operator_key), "Idempotency-Key": "rev-0003"})
    assert (reverse_reversal.status_code, reverse_reversal.json()["detail"]["code"]) == (409, "NOT_A_PAYMENT")
    missing = await client.post(f"/api/v1/admin/billing/payments/{uuid.uuid4()}/reverse", json={"reason": "BOUNCED"},
                                headers={**OP(operator_key), "Idempotency-Key": "rev-0004"})
    assert (missing.status_code, missing.json()["detail"]["code"]) == (404, "PAYMENT_NOT_FOUND")


async def test_fake_provider_notice_round_trip(make_member_key, owner_conn, monkeypatch):
    import hashlib
    import hmac

    from app.billing import payments
    from app.config import get_settings
    from app.db import SessionLocal
    monkeypatch.setattr(get_settings(), "PAYMENT_PROVIDER", "fake")
    lab = await approved_lab(make_member_key, owner_conn)
    provider = payments.get_provider()
    assert provider.name == "fake"
    request = await provider.request_payment(lab_id=lab.member_id, statement_id=uuid.uuid4(), amount_paise=5_000)
    assert request.provider == "fake" and request.provider_ref.startswith("fake_")
    body = json.dumps({"provider": "fake", "provider_ref": request.provider_ref, "lab_id": str(lab.member_id),
                       "amount_paise": 5_000, "received_on": "2026-11-01", "method": "PROVIDER"}).encode()
    signature = hmac.new(payments.FAKE_PROVIDER_SECRET, body, hashlib.sha256).hexdigest()
    notice = provider.verify_notice({"X-Fake-Signature": signature}, body)
    async with SessionLocal() as s:
        row, created = await payments.record_payment(s, notice, actor_type="SYSTEM", actor="provider:fake")
        assert created is True
        again, created_again = await payments.record_payment(s, notice, actor_type="SYSTEM", actor="provider:fake")
        assert (again.id, created_again) == (row.id, False)
        await s.commit()
    with pytest.raises(payments.InvalidNotice):
        provider.verify_notice({"X-Fake-Signature": signature}, body.replace(b"5000", b"9000"))
    with pytest.raises(payments.InvalidNotice):
        provider.verify_notice({}, body)
    assert (await owner_conn.execute(text("SELECT count(*) FROM payments"))).scalar_one() == 1


def test_fake_provider_is_refused_outside_local_and_test(monkeypatch):
    from app.billing import payments
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "PAYMENT_PROVIDER", "fake")
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "production")
    with pytest.raises(RuntimeError):
        payments.get_provider()


async def test_manual_provider_refuses_notices():
    from app.billing import payments
    provider = payments.ManualProvider()
    with pytest.raises(payments.InvalidNotice):
        provider.verify_notice({"X-Fake-Signature": "x"}, b"{}")
    request = await provider.request_payment(lab_id=uuid.uuid4(), statement_id=uuid.uuid4(), amount_paise=100)
    assert request.provider == "manual" and request.pay_url is None and request.provider_ref is None


def test_no_public_payment_route_exists():
    """P7-16: no online collection, no payment webhook. The only routes that name payments are the operator's, plus the
    lab's own read-only list of its payments (Task 7)."""
    from app.main import create_app

    def walk(routes):
        for route in routes:
            nested = getattr(route, "original_router", None) or getattr(route, "routes", None)
            if hasattr(route, "path") and hasattr(route, "methods"):
                yield route
            elif nested is not None:
                yield from walk(nested.routes if hasattr(nested, "routes") else nested)
    found = [(r.path, sorted(r.methods)) for r in walk(create_app().routes) if "payment" in r.path.lower()]
    assert found, "the operator's payment routes exist"
    for path, methods in found:
        assert path.startswith("/api/v1/admin/billing/") or (path == "/api/v1/lab/billing/payments"
                                                              and methods == ["GET"]), (path, methods)
