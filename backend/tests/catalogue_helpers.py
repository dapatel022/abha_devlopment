"""Shared helpers for plan 03 tests (catalogue, prices, lab list)."""

from __future__ import annotations

import json

from sqlalchemy import text

OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:test"}  # noqa: E731
H = lambda k: {"X-API-Key": k.raw}  # noqa: E731
HOURS = [{"day": "MON", "opens": "08:00", "closes": "20:00"}, {"day": "SAT", "opens": "08:00", "closes": "14:00"}]


async def load_seed():
    from app.audit.service import Actor
    from app.catalogue.seed import load_catalogue
    from app.db import SessionLocal
    async with SessionLocal() as s:
        result = await load_catalogue(s, Actor("CLI", "ops:test"))
        await s.commit()
        return result


async def make_lab_receivable(owner_conn, member_id, *, lat=12.927111, lon=77.626605, nabl_verified=False):
    """Everything §7.3 asks for, set directly (the join flow is tested in plan 02)."""
    await owner_conn.execute(text(
        "UPDATE members SET verification_status = 'APPROVED', channel_confirmed_at = now(), accepting_orders = true, "
        "latitude = :lat, longitude = :lon, address_line1 = '1 Test Road', city = 'Bengaluru', state = 'KA', "
        "pincode = '560034', ce_registration_number = 'KA/CE/1', ce_registration_state = 'KA', "
        "opening_hours = CAST(:hours AS jsonb), "
        "nabl_number = CASE WHEN :nabl THEN 'MC-0001' ELSE NULL END, "
        "nabl_verified_at = CASE WHEN :nabl THEN now() ELSE NULL END WHERE id = :id"),
        {"id": member_id, "lat": lat, "lon": lon, "hours": json.dumps(HOURS), "nabl": nabl_verified})


async def receivable_lab(make_member_key, owner_conn, name="Lab – TEST ONLY", **kw):
    lab = await make_member_key("LAB", name)
    await make_lab_receivable(owner_conn, lab.member_id, **kw)
    return lab


async def price(client, lab, code, paise, lab_code=None):
    body = {"price_paise": paise, **({"lab_code": lab_code} if lab_code else {})}
    r = await client.put(f"/api/v1/members/me/tests/{code}", json=body, headers=H(lab))
    assert r.status_code == 200, r.text
    return r.json()
