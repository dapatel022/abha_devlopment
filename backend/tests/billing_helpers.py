"""Shared helpers for plan 07 tests (money)."""

from __future__ import annotations

import hashlib
import itertools
from datetime import date

from sqlalchemy import text

from tests.catalogue_helpers import make_lab_receivable
from tests.results_helpers import H, add_report, at_sample

__all__ = ["approved_lab", "completed_order", "price_list", "sweep"]

_versions = itertools.count(1)
ALL_TESTS = ("CBC", "HBA1C", "LIPID")


async def approved_lab(make_member_key, owner_conn, *, state: str = "KA", name: str = "Billing Lab – TEST ONLY",
                       verified_at_sql: str = "now()"):
    """A receivable LAB approved by the operator (``verified_at`` set — billing starts in that India month, P7-27)."""
    lab = await make_member_key("LAB", name)
    await make_lab_receivable(owner_conn, lab.member_id)
    await owner_conn.execute(text(f"UPDATE members SET state = :s, verified_at = {verified_at_sql} WHERE id = :i"),
                             {"s": state, "i": lab.member_id})
    return lab


async def completed_order(client, make_member_key, owner_conn, *, world=None, phone="+919812300401", **kw):
    """An order placed by the clinic at the NEAR lab, sampled and fully reported → COMPLETED. Returns (world, order id).
    With ``world`` given, a further order in the same world."""
    if world is None:
        w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone, **kw)
    else:
        from tests.orders_helpers import body, key_headers, place
        w = world
        o = await place(client, key_headers(w.clinic), {**body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                               phone=phone), **kw})
        order_id = o["id"]
        for step in ("accept", "sample-collected"):
            r = await client.post(f"/api/v1/lab/orders/{order_id}/{step}", headers=H(w.near))
            assert r.status_code == 200, r.text
    await add_report(client, H(w.near), order_id, ALL_TESTS)
    return w, order_id


async def price_list(conn, *, effective_from: date | None = None, standard: int = 0, api: int = 0,
                     order_completed: int = 0, fee_enabled: bool | None = None, gst_rate_bp: int = 1800,
                     sac_code: str = "998319") -> int:
    """Insert a price-list version DIRECTLY (owner connection) — the loader refuses past months; tests need them.
    ``effective_from`` defaults to the current India month (database clock). Returns the version."""
    enabled = order_completed > 0 if fee_enabled is None else fee_enabled
    version = (await conn.execute(text("SELECT coalesce(max(version), 0) + 1 FROM billing_price_lists"))).scalar_one()
    sha = hashlib.sha256(f"test-price-list-{next(_versions)}-{version}".encode()).hexdigest()
    await conn.execute(text(
        "INSERT INTO billing_price_lists (version, effective_from, standard_monthly_paise, api_monthly_paise, "
        "order_completed_paise, abha_report_paise, api_order_paise, per_order_fee_enabled, gst_rate_bp, sac_code, "
        "source_note, content_sha256, loaded_by_actor_type, loaded_by) VALUES (:v, coalesce(:ef, india_month(now())), "
        ":std, :api, :oc, 0, 0, :fee, :gst, :sac, 'test', :sha, 'CLI', 'ops:test')"),
        {"v": version, "ef": effective_from, "std": standard, "api": api, "oc": order_completed, "fee": enabled,
         "gst": gst_rate_bp, "sac": sac_code, "sha": sha})
    return version


async def sweep(**kw) -> dict:
    """Run the usage sweep in its own session and commit (as the worker does)."""
    from app.billing import usage
    from app.db import SessionLocal
    async with SessionLocal() as s:
        counts = await usage.sweep_usage(s, **kw)
        await s.commit()
        return counts


async def current_india_month(conn) -> date:
    return (await conn.execute(text("SELECT india_month(now())"))).scalar_one()


#: The supplier details and fee switch most money tests run with (a registered network in Karnataka).
NETWORK = {"NETWORK_LEGAL_NAME": "Order Network – TEST", "NETWORK_GSTIN": "29AAACN1234Q1Z6", "NETWORK_STATE": "KA",
           "NETWORK_ADDRESS": "1 Test Road, Bengaluru 560034", "BILLING_PER_ORDER_FEE_ALLOWED": True}


def set_network(monkeypatch):
    from app.config import get_settings
    from app.india import IndianState
    s = get_settings()
    for name, value in NETWORK.items():
        monkeypatch.setattr(s, name, IndianState(value) if name == "NETWORK_STATE" else value)
    return s
