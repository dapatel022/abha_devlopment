"""Plan 07 Task 9: money never touches the list, doctors or patients (P7-7, P7-8, P7-18, P7-21, P7-22; design §5,
§9.1, §9.2)."""

from __future__ import annotations

import ast
import json
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.billing_helpers import approved_lab, completed_order, current_india_month, set_network
from tests.catalogue_helpers import OP, H
from tests.orders_helpers import body, key_headers, messages_to, place
from tests.results_helpers import add_report, values_for
from tests.test_billing_statements import _assign, _gstin, _issue, _of, _prices

APP = Path(__file__).resolve().parents[1] / "app"
BILLING_PREFIXES = ("/api/v1/lab/billing", "/api/v1/admin/billing")
FORBIDDEN_WORDS = ("payout", "commission", "referral_fee", "cashback", "kickback")


@pytest.fixture
def network(monkeypatch):
    return set_network(monkeypatch)


# =========================================================================== static guards


def _imports_billing(path: Path) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if a.name == "app.billing" or a.name.startswith("app.billing.")]
        elif isinstance(node, ast.ImportFrom) and node.module and (
                node.module == "app.billing" or node.module.startswith("app.billing.")
                or (node.module == "app" and any(a.name == "billing" for a in node.names))):
            found.append(node.module)
    return found


def test_list_and_order_paths_never_import_billing():
    """P7-8: nothing on the list, order, result, critical-alert, messaging or webhook paths imports billing — a billing
    fault can never fail them, and no plan can reach them (including imports inside functions)."""
    files = [p for d in ("catalogue", "orders", "results", "messaging", "webhooks", "abdm", "fhir")  # + plan 06 (K-6)
             for p in (APP / d).rglob("*.py")]
    files.append(APP / "members" / "eligibility.py")
    assert len(files) > 30
    offenders = {str(p.relative_to(APP)): found for p in files if (found := _imports_billing(p))}
    assert offenders == {}


def test_the_import_scan_sees_a_planted_import():
    """The guard above is proven: a planted import (top-level or inside a function) is found."""
    import tempfile
    planted = Path(tempfile.mkdtemp(prefix="billing-scan-")) / "lab_list.py"
    planted.write_text("def f():\n    from app.billing.plans import plan_in_month\n    return plan_in_month\n")
    assert _imports_billing(planted) == ["app.billing.plans"]
    planted.write_text("import app.billing.models\nfrom app import billing\n")
    assert _imports_billing(planted) == ["app.billing.models", "app"]


async def test_lab_list_sql_never_reads_billing_tables():
    from sqlalchemy.dialects import postgresql

    from app.billing.models import BILLING_TABLES
    from app.catalogue import lab_list as ll
    for sort in ("distance", "price"):
        for name in (None, "near"):
            q = ll.ListQuery(test_ids=(uuid.uuid4(),), codes=("CBC",), latitude=12.9, longitude=77.6, sort=sort,
                             radius_km=25.0, limit=20, offset=0, name=name)
            sql = str(ll.ordered_statement(q).compile(dialect=postgresql.dialect())).lower()
            assert "members" in sql
            for table in BILLING_TABLES:
                assert table not in sql, (sort, name, table)


def _schema_names(spec: dict, schema: dict, seen: set[str]) -> set[str]:
    names: set[str] = set()
    if not isinstance(schema, dict):
        return names
    ref = schema.get("$ref")
    if ref:
        key = ref.rsplit("/", 1)[1]
        if key in seen:
            return names
        seen.add(key)
        return _schema_names(spec, spec["components"]["schemas"][key], seen)
    names |= set(schema.get("properties", {}))
    for value in schema.get("properties", {}).values():
        names |= _schema_names(spec, value, seen)
    for key in ("items", "additionalProperties", "not"):
        if isinstance(schema.get(key), dict):
            names |= _schema_names(spec, schema[key], seen)
    for key in ("allOf", "anyOf", "oneOf", "prefixItems"):
        for part in schema.get(key, []):
            names |= _schema_names(spec, part, seen)
    return names


def test_no_billing_key_in_any_non_billing_schema():
    """P7-21: no money field can reach a doctor, a clinic, an app or a patient through a shared schema."""
    from app.billing.schemas import BILLING_KEYS
    from app.main import create_app
    spec = create_app().openapi()
    checked = 0
    for path, operations in spec["paths"].items():
        if path.startswith(BILLING_PREFIXES):
            continue
        for operation in operations.values():
            if not isinstance(operation, dict):
                continue
            names = {p["name"] for p in operation.get("parameters", [])}
            for content in (operation.get("requestBody", {}).get("content", {}),
                            *(r.get("content", {}) for r in operation.get("responses", {}).values())):
                for media in content.values():
                    names |= _schema_names(spec, media.get("schema", {}), set())
            checked += 1
            assert not names & BILLING_KEYS, (path, names & BILLING_KEYS)
    assert checked > 40
    billing_names = set()
    for path, operations in spec["paths"].items():
        if path.startswith("/api/v1/lab/billing"):
            for operation in operations.values():
                for r in operation.get("responses", {}).values():
                    for media in r.get("content", {}).values():
                        billing_names |= _schema_names(spec, media.get("schema", {}), set())
    assert {"billing_plan", "balance_paise", "invoice_no", "usage_counts"} <= billing_names   # the walk works


async def test_no_payment_to_doctors_exists(owner_conn, make_member_key):
    """P7-22 / product rule 3: no payment to doctors exists anywhere; payments flow only from labs to the network."""
    from app.billing.models import BILLING_TABLES
    from tests.test_lab_list import approved_clinic
    tables = set((await owner_conn.execute(text(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))).scalars())
    columns = set((await owner_conn.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public'"))).scalars())
    for name in tables | columns:
        assert not any(word in name.lower() for word in FORBIDDEN_WORDS), name
    fks = (await owner_conn.execute(text(
        "SELECT tc.table_name, kcu.column_name, ccu.table_name AS target FROM information_schema.table_constraints tc "
        "JOIN information_schema.key_column_usage kcu ON tc.constraint_name = kcu.constraint_name "
        "JOIN information_schema.constraint_column_usage ccu ON tc.constraint_name = ccu.constraint_name "
        "WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_name = ANY(:t)"), {"t": list(BILLING_TABLES)})).all()
    assert fks
    for table, column, target in fks:
        assert target != "doctors", (table, column)
        if target == "members":
            assert column == "lab_member_id", (table, column)
    clinic = await approved_clinic(make_member_key, owner_conn)
    from sqlalchemy.exc import DBAPIError
    with pytest.raises(DBAPIError) as caught:
        await owner_conn.execute(text(
            "INSERT INTO payments (lab_member_id, kind, amount_paise, method, provider, provider_ref, received_on, "
            "recorded_by_actor_type, recorded_by) VALUES (:c, 'PAYMENT', 1, 'UPI', 'manual', 'X-1', current_date, "
            "'CLI', 'ops:test')"), {"c": clinic.member_id})
    assert "billing rows belong to labs only" in str(caught.value.orig)


# =========================================================================== nothing leaks, nothing changes


def _keys(value) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


async def test_no_billing_key_in_stored_payloads_or_patient_pages(client, operator_key, make_member_key, owner_conn,
                                                                  network):
    from app.billing.schemas import BILLING_KEYS
    from tests.family_helpers import fam_headers, family_app, family_body, place_family
    from tests.orders_helpers import world
    from tests.test_lab_list import approved_app, authorise
    from tests.test_webhooks import new_secret, set_webhook
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w = await world(client, make_member_key, owner_conn)
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    await authorise(owner_conn, w.clinic.member_id, ehr.member_id)
    await set_webhook(owner_conn, ehr.member_id, "http://127.0.0.1:9/ehr")
    await new_secret(client, ehr)
    phone = "+919812309701"
    o = await place(client, key_headers(ehr, "ehr:desk"), {**body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                                  phone=phone), "clinic_id": str(w.clinic.member_id)})
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))
    await add_report(client, H(w.near), o["id"], ["CBC", "HBA1C", "LIPID"])
    fam = await family_app(make_member_key, owner_conn)
    f = await place_family(client, fam, family_body("CHOSEN_IN_APP", w.near, phone="+919812309702"))
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{f['id']}/{step}", headers=H(w.near))
    await add_report(client, H(w.near), f["id"], ["CBC", "HBA1C", "LIPID"])
    await _assign(owner_conn, w.near.member_id, "STANDARD", month)
    await _gstin(owner_conn, w.near.member_id, "29ABCDE1234F1ZW")
    sid = _of(await _issue(client, operator_key, month, lab_id=w.near.member_id), w.near.member_id)[0]["statement_id"]
    invoice = (await client.get(f"/api/v1/admin/billing/statements/{sid}", headers=OP(operator_key))).json()
    assert invoice["document_kind"] == "TAX_INVOICE"
    paid = await client.post(f"/api/v1/admin/billing/labs/{w.near.member_id}/payments",
                             json={"amount_paise": invoice["total_paise"], "method": "UPI", "reference": "UPI-LEAK-1",
                                   "received_on": invoice["issued_on"]}, headers=OP(operator_key))
    assert paid.status_code == 201
    await messages_to(phone)                       # the worker drains the outbox (messages, webhooks queued)
    stored = []
    for sql in ("SELECT payload FROM webhook_deliveries", "SELECT payload FROM outbox_events",
                "SELECT response_body FROM idempotency_keys WHERE response_body IS NOT NULL"):
        stored += list((await owner_conn.execute(text(sql))).scalars())
    assert stored
    views = [(await client.get(f"/api/v1/orders/{o['id']}", headers=key_headers(ehr, "ehr:desk"))).json(),
             (await client.get(f"/api/v1/orders/{o['id']}", headers=H(w.clinic))).json(),
             (await client.get(f"/api/v1/orders/{o['id']}/results", headers=H(w.clinic))).json(),
             (await client.get(f"/api/v1/orders/{f['id']}/patient-results", headers=fam_headers(fam))).json()]
    from tests.test_patient_links import open_order as result_link_session
    patient = await result_link_session(client, phone)
    views.append((await client.get("/api/v1/patient/order/results", headers=patient)).json())
    views.append((await client.get("/api/v1/patient/order", headers=patient)).json())
    for value in [*stored, *views]:
        assert not _keys(value) & BILLING_KEYS, _keys(value) & BILLING_KEYS
        flat = json.dumps(value, default=str)
        assert invoice["invoice_no"] not in flat and "UPI-LEAK-1" not in flat and "29ABCDE1234F1ZW" not in flat


async def test_past_grace_lab_changes_nothing_for_doctors_and_patients(client, operator_key, make_member_key,
                                                                        owner_conn, network, monkeypatch):
    """Review focus 4: a lab past grace with a large unpaid balance keeps its list position, receives a new order,
    reports an order in progress (a critical result texts the doctor at once), its patient's result link opens, the
    ABHA answer is taken, and its webhook routes work."""
    from app.billing import dues
    from tests.orders_helpers import world
    from tests.test_critical_alerts import DOCTOR_PHONE
    from tests.test_lab_list import KORAMANGALA, lab_list
    from tests.test_patient_links import open_order as result_link_session
    from tests.test_patient_results import ABHA
    from tests.test_shortlist import doctor_session
    month = await current_india_month(owner_conn)
    await _prices(owner_conn)
    w = await world(client, make_member_key, owner_conn)
    doctor_id, _session = await doctor_session(client, owner_conn, w.clinic.member_id, DOCTOR_PHONE, "KA/CRIT/9")
    before = [i["lab_id"] for i in (await lab_list(client, w.clinic, tests="CBC,HBA1C,LIPID",
                                                   pincode=KORAMANGALA))["items"]]
    phone = "+919812309801"
    await owner_conn.execute(text("UPDATE members SET hfr_id = 'IN2910000001' WHERE id = :m"),
                             {"m": w.near.member_id})
    in_progress = await place(client, key_headers(w.clinic), body(doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                                  phone=phone, abha_number=ABHA))
    for step in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{in_progress['id']}/{step}", headers=H(w.near))
    await _assign(owner_conn, w.near.member_id, "API", month)
    sid = _of(await _issue(client, operator_key, month, lab_id=w.near.member_id), w.near.member_id)[0]["statement_id"]
    s = (await owner_conn.execute(text("SELECT issued_on, total_paise FROM statements WHERE id = :s"), {"s": sid})).one()
    assert s.total_paise == 235_882                # API plan ₹1,999 + 18 % GST, owed in full
    past = s.issued_on + timedelta(days=46)

    async def frozen(_db):
        return past
    monkeypatch.setattr(dues, "_clock_today", frozen)
    from app.db import SessionLocal
    async with SessionLocal() as session:
        owed = await dues.dues_for(session, w.near.member_id)
    assert owed.stage == dues.DuesStage.PAST_GRACE and owed.balance_paise == s.total_paise
    # 1. the same list order
    after = [i["lab_id"] for i in (await lab_list(client, w.clinic, tests="CBC,HBA1C,LIPID",
                                                  pincode=KORAMANGALA))["items"]]
    assert after == before
    # 2. a new mode-① order is sent to it
    fresh = await place(client, key_headers(w.clinic), body(doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                            phone="+919812309802"))
    assert fresh["status"] == "SENT"
    # 3. the order in progress takes a critical report; the doctor is texted at once
    rep = await add_report(client, H(w.near), in_progress["id"], ["CBC", "HBA1C", "LIPID"],
                           values=values_for("CBC", "HBA1C", "LIPID", PLT={"value_quantity": 9000,
                                                                           "flag": "CRITICAL_LOW"}))
    assert rep["critical"] is True
    templates = [t for t, _b in await messages_to("+91" + DOCTOR_PHONE)]
    assert "CRITICAL_RESULT_DOCTOR" in templates
    # 4. the patient's result link opens with the report; 5. the ABHA answer is taken
    patient = await result_link_session(client, phone)
    results = await client.get("/api/v1/patient/order/results", headers=patient)
    assert results.status_code == 200 and results.json()["reports"]
    answer = await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=patient)
    assert answer.status_code == 200, answer.text
    # 6. the lab's webhook secret and delivery log
    assert (await client.post("/api/v1/members/me/webhook-secret", headers=H(w.near))).status_code == 201
    assert (await client.get("/api/v1/members/me/webhook-deliveries", headers=H(w.near))).status_code == 200


async def test_free_lab_uses_the_api(client, make_member_key, owner_conn):
    """P7-7: no feature is gated by plan in release 1 — a FREE lab with no assignment works through its API key."""
    w, order_id = await completed_order(client, make_member_key, owner_conn, phone="+919812309901")
    status = (await owner_conn.execute(text("SELECT status::text FROM orders WHERE id = :o"), {"o": order_id})
              ).scalar_one()
    assert status == "COMPLETED"
    assert (await owner_conn.execute(text("SELECT count(*) FROM lab_plan_assignments"))).scalar_one() == 0
    assert (await client.get(f"/api/v1/lab/orders/{order_id}", headers=H(w.near))).status_code == 200
    lab = await approved_lab(make_member_key, owner_conn)
    assert (await client.get("/api/v1/lab/billing/summary", headers=H(lab))).json()["billing_plan"] == "FREE"
