"""Plan 06 task A12: isolation (P6-1), ABDM off or down (P6-32), and leak guards (P6-33) — the connector can never
slow, break or leak through the core."""

from __future__ import annotations

import ast
import asyncio
import json
import logging
import tempfile
import time
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text

from tests.abdm_helpers import ABHA_ADDRESS, ABHA_DIGITS, ABHA_NUMBER, abdm_order, drain, patient_answers

APP = Path(__file__).resolve().parents[1] / "app"
#: P6-1: the ONLY files outside app/abdm that may import it.
ALLOWED = {"results/abha.py", "outbox/handlers.py", "outbox/worker.py", "main.py", "cli.py", "models_registry.py"}


def _imports(path: Path, package: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if a.name == package or a.name.startswith(package + ".")]
        elif isinstance(node, ast.ImportFrom) and node.module and (
                node.module == package or node.module.startswith(package + ".")
                or (node.module == package.rsplit(".", 1)[0] and any(a.name == package.rsplit(".", 1)[1]
                                                                   for a in node.names))):
            found.append(node.module)
    return found


def test_only_allowed_modules_import_abdm():
    offenders = {}
    for path in APP.rglob("*.py"):
        rel = str(path.relative_to(APP))
        if rel.startswith("abdm/"):
            continue
        if _imports(path, "app.abdm") and rel not in ALLOWED:
            offenders[rel] = _imports(path, "app.abdm")
    assert offenders == {}
    planted = Path(tempfile.mkdtemp(prefix="abdm-scan-")) / "orders.py"
    planted.write_text("def f():\n    from app.abdm.publish import requeue_waiting\n    return requeue_waiting\n")
    assert _imports(planted, "app.abdm") == ["app.abdm.publish"]
    planted.write_text("import app.abdm.models\nfrom app import abdm\n")
    assert _imports(planted, "app.abdm") == ["app.abdm.models", "app"]


def test_abdm_and_fhir_never_import_billing():
    files = [p for d in ("abdm", "fhir") for p in (APP / d).rglob("*.py")]
    assert len(files) > 20
    assert {str(p): f for p in files if (f := _imports(p, "app.billing"))} == {}


def test_fhir_never_imports_abdm():
    assert {str(p): f for p in (APP / "fhir").rglob("*.py") if (f := _imports(p, "app.abdm"))} == {}


def test_no_child_processes_in_abdm():
    """Ruling C-3: the encryption runs in Python; no ABDM or FHIR module starts a process (secrets never in argv)."""
    for path in [*(APP / "abdm").rglob("*.py"), *(APP / "fhir").rglob("*.py")]:
        assert _imports(path, "subprocess") == [], path
        source = path.read_text()
        assert "os.system(" not in source and "create_subprocess" not in source, path


# --------------------------------------------------------------------------- ABDM down
def _refusing(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


@pytest.mark.parametrize("mode", ["refused", "slow"])
async def test_gateway_down_never_blocks_orders_or_results(client, make_member_key, owner_conn, fake_gateway,
                                                           monkeypatch, mode):
    from app.abdm import client as abdm_client
    from app.config import get_settings
    from tests.orders_helpers import messages_to
    from tests.results_helpers import H, add_report, correct
    if mode == "refused":
        abdm_client.set_transport_for_tests(httpx.MockTransport(_refusing))
    else:
        async def sleepy(request):
            await asyncio.sleep(30)
            return httpx.Response(202)
        monkeypatch.setattr(get_settings(), "ABDM_HTTP_TIMEOUT_SECONDS", 0.3)
        abdm_client.set_transport_for_tests(httpx.MockTransport(sleepy))
    timings = {}

    async def timed(name, coro):
        started = time.monotonic()
        result = await coro
        timings[name] = time.monotonic() - started
        return result
    phone = "+919812312001"
    # Review round 2 (Q-3 — changed deliberately): a birth date, so ABDM's text is queued (and waits) as before.
    w, order_id, rep = await timed("order+lab choice+accept+report", abdm_order(
        client, make_member_key, owner_conn, phone, tests=("CBC",), patient_over={"birth_date": "1984-05-01",
                                                                                 "age_years": None}))
    await timed("abha answer", patient_answers(client, phone))
    await timed("correction", correct(client, H(w.near), order_id, rep["id"], tests=["CBC"]))
    await timed("critical", add_report(client, H(w.near), order_id, ["HBA1C", "LIPID"], critical=True))
    started = time.monotonic()
    await drain(passes=5)
    timings["worker passes"] = time.monotonic() - started
    for name, seconds in timings.items():
        limit = 20.0 if name.startswith("order") else 2.0           # the first one builds a whole world
        assert seconds < limit, (name, seconds)
    assert [t for t, _b in await messages_to(phone)]                 # texts captured
    statuses = (await owner_conn.execute(text("SELECT status::text, attempts FROM abdm_requests"))).all()
    assert statuses and all(s in ("QUEUED", "SENDING") for s, _a in statuses)     # waiting, never answered
    deliveries = (await owner_conn.execute(text("SELECT count(*) FROM webhook_deliveries"))).scalar_one()
    assert deliveries >= 0


async def test_abdm_on_but_unconfigured_lab_changes_nothing_for_others(client, make_member_key, owner_conn,
                                                                     fake_gateway):
    from tests.results_helpers import H, add_report
    phone = "+919812312011"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, ready=False, tests=("CBC",))
    await owner_conn.execute(text("UPDATE members SET hfr_id = NULL WHERE id = :m"), {"m": w.near.member_id})
    from tests.test_patient_links import open_order
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_NOT_POSSIBLE"     # as in plan 04B
    await add_report(client, H(w.near), order_id, ["HBA1C", "LIPID"])
    await drain()
    detail = (await client.get(f"/api/v1/orders/{order_id}", headers={"X-API-Key": w.clinic.raw})).json()
    assert detail["status"] == "COMPLETED"
    view = await client.get("/api/v1/patient/order/results", headers=await open_order(client, phone))
    assert view.status_code == 200 and len(view.json()["reports"]) == 2
    del patient
    assert (await owner_conn.execute(text("SELECT count(*) FROM abdm_requests"))).scalar_one() == 0


async def _abdm_rows(owner_conn) -> dict:
    tables = (await owner_conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND "
                                            "(tablename LIKE 'abdm\\_%' OR tablename LIKE 'abha\\_verification%' "
                                            "OR tablename = 'lab_abdm_profiles')"))).scalars().all()
    return {t: (await owner_conn.execute(text(f'SELECT count(*) FROM "{t}"'))).scalar_one() for t in tables}


async def test_switch_off_core_identical(client, make_member_key, owner_conn):
    from tests.results_helpers import H, correct
    phone = "+919812312021"
    w, order_id, rep = await abdm_order(client, make_member_key, owner_conn, phone, ready=False, tests=("CBC",))
    await patient_answers(client, phone)
    await correct(client, H(w.near), order_id, rep["id"], tests=["CBC"])
    await drain()
    rows = await _abdm_rows(owner_conn)
    assert len(rows) >= 14 and set(rows.values()) == {0}, rows


async def test_no_abdm_field_in_list_or_order_payloads(client, make_member_key, owner_conn, fake_gateway):
    import uuid

    from sqlalchemy.dialects import postgresql

    from app.catalogue import lab_list as ll
    for sort in ("distance", "price"):
        q = ll.ListQuery(test_ids=(uuid.uuid4(),), codes=("CBC",), latitude=12.9, longitude=77.6, sort=sort,
                         radius_km=25.0, limit=20, offset=0, name=None)
        sql = str(ll.ordered_statement(q).compile(dialect=postgresql.dialect())).lower()
        assert "abdm" not in sql and "abha_verification" not in sql
    from tests.abdm_helpers import linked_order
    w, order_id, _rep, _patient = await linked_order(client, make_member_key, owner_conn, "+919812312031")
    detail = (await client.get(f"/api/v1/orders/{order_id}", headers={"X-API-Key": w.clinic.raw})).json()

    def keys(node, out):
        if isinstance(node, dict):
            for k, v in node.items():
                out.add(k)
                keys(v, out)
        elif isinstance(node, list):
            for v in node:
                keys(v, out)
        return out
    names = keys(detail, set())
    assert not [k for k in names if "abdm" in k.lower() or "consent_artefact" in k or "link_token" in k
                or "care_context" in k]
    assert {k for k in names if k.startswith("abha")} <= {"abha_mask", "abha_verified", "abha_address_mask", "abha",
                                                         "abha_checksum_valid"}
    payloads = (await owner_conn.execute(text("SELECT payload::text FROM webhook_deliveries"))).scalars().all()
    for payload in payloads:
        assert "abdm" not in payload.lower() and "care_context" not in payload and "link_token" not in payload


async def test_logs_carry_no_patient_data(client, make_member_key, owner_conn, fake_gateway, caplog, monkeypatch):
    from app.config import get_settings
    from app.logging_setup import quiet_libraries
    from tests.abdm_helpers import HFR_A, linked_order
    from tests.orders_helpers import messages_to
    quiet_libraries()                      # as the API and the worker do at start (ledger Ruling A12-1)
    caplog.set_level(logging.DEBUG)
    phone = "+919812312041"
    monkeypatch.setattr(get_settings(), "ABDM_DISCOVERY_POLICY", "STRICT_UNLESS_DECLINED")
    # A7 + A9: verify and link (HIP-initiated).
    _w, order_id, _rep, _patient = await linked_order(client, make_member_key, owner_conn, phone)
    cc = (await owner_conn.execute(text("SELECT c.reference, p.reference FROM abdm_care_contexts c JOIN "
                                        "abdm_patient_refs p ON p.id = c.patient_ref_id WHERE c.order_id = :o"),
                                   {"o": order_id})).one()
    # A10: consent + transfer.
    await fake_gateway.control.post("/_control/consent/grant", json={
        "consent_id": "consent-log", "hip_id": HFR_A, "care_contexts": [{"reference": cc[0],
                                                                         "patient_reference": cc[1]}]})
    await drain()
    from datetime import datetime, timedelta, timezone

    from app.abdm.headers import format_timestamp
    now = datetime.now(timezone.utc)
    await fake_gateway.control.post("/_control/hi-request", json={
        "consent_id": "consent-log", "hip_id": HFR_A, "date_from": format_timestamp(now - timedelta(days=1)),
        "date_to": format_timestamp(now + timedelta(hours=1))})
    await drain()
    assert fake_gateway.state.hiu.bundles
    # A11: discovery + link.
    await fake_gateway.control.post("/_control/discover", json={
        "hip_id": HFR_A, "abha_address": ABHA_ADDRESS, "name": "", "gender": "", "mobile": None})
    await drain()
    codes = [b[:6] for t, b in await messages_to(phone) if t in ("OTP", "ABDM_LINK_OTP")]
    secrets = [ABHA_ADDRESS, ABHA_NUMBER, ABHA_DIGITS, phone, phone[3:], "Meena", "HbA1c", "Lipid", "Haemoglobin",
               "123456", "fake-token-", "fake-link-token-", "_hiu/push", "x-token", "t-token", *codes]
    for record in caplog.records:
        line = record.getMessage() + " " + json.dumps([str(a) for a in (record.args or ())])
        for secret in secrets:
            assert secret not in line, (record.name, secret, line[:300])
    assert len(caplog.records) > 10
