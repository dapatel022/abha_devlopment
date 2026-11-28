"""Plan 06 task A8: lab readiness, computed fresh (P6-29), the bridge check, and the operator's ABDM API (P6-33) —
metadata only, never a name, phone, ABHA value, OTP, token or body."""

from __future__ import annotations

import json
import uuid

from sqlalchemy import text

from tests.abdm_helpers import ABHA_ADDRESS, ABHA_DIGITS, ABHA_NUMBER, HFR_A, HFR_B, lab_with_hfr, ledger
from tests.catalogue_helpers import OP, H, receivable_lab

BASE = "/api/v1/admin/abdm"


async def _readiness(lab_id):
    from app.abdm.readiness import lab_readiness
    from app.db import SessionLocal
    from app.members.models import Member
    async with SessionLocal() as s:
        return await lab_readiness(s, await s.get(Member, lab_id))


async def _bridge(fake, *hfrs):
    await fake.control.post("/_control/bridge-services", json={"services": [
        {"id": h, "name": "Lab", "isHip": True, "isHiu": False, "active": True} for h in hfrs]})


async def test_readiness_reasons(client, operator_key, make_member_key, owner_conn, fake_gateway):
    lab = await receivable_lab(make_member_key, owner_conn, "Ready Lab – TEST ONLY")
    await lab_with_hfr(owner_conn, lab.member_id)
    r = await _readiness(lab.member_id)
    assert (r.ready, r.missing) == (False, ["NO_HIP_NAME", "BRIDGE_NOT_LINKED", "NO_DPA"])
    put = await client.put(f"{BASE}/labs/{lab.member_id}", json={"hip_name": "LabA NET"}, headers=OP(operator_key))
    assert put.status_code == 200, put.text
    assert (await _readiness(lab.member_id)).missing == ["BRIDGE_NOT_LINKED", "NO_DPA"]
    await _bridge(fake_gateway, HFR_A)
    assert (await client.post(f"{BASE}/bridge/check", headers=OP(operator_key))).status_code == 200
    assert (await _readiness(lab.member_id)).missing == ["NO_DPA"]
    put = await client.put(f"{BASE}/labs/{lab.member_id}", json={"dpa_signed_on": "2026-11-20",
                                                                 "dpa_reference": "DPA-2026-001"},
                           headers=OP(operator_key))
    assert put.status_code == 200, put.text
    r = await _readiness(lab.member_id)
    assert (r.ready, r.missing) == (True, [])
    # A HELD (pending) HFR id is not in force; a suspended lab is not approved.
    await owner_conn.execute(text("UPDATE members SET hfr_id = NULL, pending_changes = CAST(:p AS jsonb) WHERE id = :m"),
                             {"p": json.dumps({"hfr_id": HFR_A}), "m": lab.member_id})
    assert "NO_HFR_ID" in (await _readiness(lab.member_id)).missing
    await lab_with_hfr(owner_conn, lab.member_id)
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' WHERE "
                                  "id = :m"), {"m": lab.member_id})
    assert (await _readiness(lab.member_id)).missing[0] == "NOT_APPROVED"


async def test_dpa_not_required_in_test_when_setting_false(make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    lab = await receivable_lab(make_member_key, owner_conn, "No DPA Lab – TEST ONLY")
    await lab_with_hfr(owner_conn, lab.member_id)
    await owner_conn.execute(text("INSERT INTO lab_abdm_profiles (lab_member_id, hip_name, bridge_is_hip, "
                                  "bridge_checked_at) VALUES (:m, 'NoDpa NET', true, now())"), {"m": lab.member_id})
    assert (await _readiness(lab.member_id)).missing == ["NO_DPA"]
    monkeypatch.setattr(get_settings(), "ABDM_REQUIRE_LAB_DPA", False)
    assert (await _readiness(lab.member_id)).ready is True


async def test_bridge_check_sets_flags(client, operator_key, make_member_key, owner_conn, fake_gateway):
    a = await receivable_lab(make_member_key, owner_conn, "Bridge Lab A – TEST ONLY")
    b = await receivable_lab(make_member_key, owner_conn, "Bridge Lab B – TEST ONLY")
    await lab_with_hfr(owner_conn, a.member_id, HFR_A)
    await lab_with_hfr(owner_conn, b.member_id, HFR_B)
    await _bridge(fake_gateway, HFR_A)
    r = await client.post(f"{BASE}/bridge/check", headers=OP(operator_key))
    assert r.status_code == 200 and r.json() == {"labs_as_hip": 1, "labs_changed": 1}
    assert "BRIDGE_NOT_LINKED" not in (await _readiness(a.member_id)).missing
    assert "BRIDGE_NOT_LINKED" in (await _readiness(b.member_id)).missing
    await _bridge(fake_gateway)
    await client.post(f"{BASE}/bridge/check", headers=OP(operator_key))
    assert "BRIDGE_NOT_LINKED" in (await _readiness(a.member_id)).missing
    audit = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = "
                                           "'abdm.bridge_check_requested' ORDER BY occurred_at"))).scalars().all()
    assert audit == [{"labs_as_hip": 1, "labs_changed": 1}, {"labs_as_hip": 0, "labs_changed": 1}]


async def test_profile_update_audited_and_requeues(client, operator_key, make_member_key, owner_conn, monkeypatch):
    from app.abdm import publish
    calls = []

    async def spy(db, *, lab_id=None, order_id=None):
        calls.append((lab_id, order_id))
        return 0
    monkeypatch.setattr(publish, "requeue_waiting", spy)
    lab = await receivable_lab(make_member_key, owner_conn, "Audit Lab – TEST ONLY")
    await lab_with_hfr(owner_conn, lab.member_id)
    r = await client.put(f"{BASE}/labs/{lab.member_id}", json={"hip_name": "Audit NET", "dpa_signed_on": "2026-11-01",
                                                               "dpa_reference": "DPA-9"}, headers=OP(operator_key))
    assert r.status_code == 200, r.text
    detail = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = "
                                            "'abdm.lab_profile_updated'"))).scalar_one()
    assert detail == {"member_id": str(lab.member_id), "fields": ["hip_name", "dpa_signed_on", "dpa_reference"]}
    assert HFR_A not in json.dumps(detail) and "Audit NET" not in json.dumps(detail)
    assert calls == [(lab.member_id, None)]
    # Refusals: not a lab, a bad hip name, a hip name taken, a DPA reference that looks like a phone.
    app = await make_member_key("APP", "Not A Lab – TEST ONLY")
    assert (await client.put(f"{BASE}/labs/{app.member_id}", json={"hip_name": "App NET"},
                             headers=OP(operator_key))).status_code == 404
    assert (await client.put(f"{BASE}/labs/{lab.member_id}", json={"hip_name": "Lab-One NET"},
                             headers=OP(operator_key))).status_code == 422
    other = await receivable_lab(make_member_key, owner_conn, "Other Lab – TEST ONLY")
    r = await client.put(f"{BASE}/labs/{other.member_id}", json={"hip_name": "Audit NET"}, headers=OP(operator_key))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "HIP_NAME_TAKEN"
    r = await client.put(f"{BASE}/labs/{lab.member_id}", json={"dpa_signed_on": "2026-11-01",
                                                               "dpa_reference": "9876543210"}, headers=OP(operator_key))
    assert r.status_code == 422


async def _seed_activity(client, make_member_key, owner_conn, fake_gateway):
    """A verified order, a link request, dropped and failed callbacks, a failed request."""
    from tests.test_abha_verification import _confirm, _order, _start
    from tests.test_patient_links import open_order
    phone = "+919812308001"
    w, order_id = await _order(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    attempt = (await _start(client, patient)).json()["attempt_id"]
    assert (await _confirm(client, patient, attempt)).status_code == 200
    from app.abdm import dispatcher
    from app.abdm.ledger import queue_call
    from app.abdm.operations import Op
    from app.db import SessionLocal
    async with SessionLocal() as s:
        await queue_call(s, Op.LINK_CARE_CONTEXT, {"abhaAddress": ABHA_ADDRESS, "patient": [
            {"referenceNumber": "RHXPATIENTAAA", "display": "Meena Test", "careContexts": []}]}, facility_id=HFR_A)
        # BRIDGE_URL has no pre-send gate (CONTEXT_NOTIFY without a care context is dropped by A9's gate).
        failing = await queue_call(s, Op.BRIDGE_URL, {"url": "https://rhx.example.test/abdm"}, facility_id=None)
        await s.commit()
    await fake_gateway.control.post("/_control/error-next", json={"op": "BRIDGE_URL", "http_status": 400,
                                                                  "code": "ABDM-1063"})
    await dispatcher.run_once()
    await fake_gateway.control.post("/_control/chaos", json={"foreign_hip": "IN9999999999"})
    await fake_gateway.control.post("/_control/callback", json={"kind": "DISCOVER", "body": {
        "patient": {"name": "Meena Test", "id": ABHA_ADDRESS}}, "hip": HFR_A})
    await fake_gateway.control.post("/_control/chaos", json={"foreign_hip": None, "drop_bearer": True})
    await fake_gateway.control.post("/_control/callback", json={"kind": "DISCOVER", "body": {}, "hip": HFR_A,
                                                                "bearer": False})
    return w, order_id, failing.id


async def test_admin_lists_carry_metadata_only(client, operator_key, make_member_key, owner_conn, fake_gateway):
    from app.security.identifiers import looks_like_identifier
    await _seed_activity(client, make_member_key, owner_conn, fake_gateway)
    secrets = [ABHA_ADDRESS, ABHA_NUMBER, ABHA_DIGITS, "Meena", "9812308001", "123456", "fake-token", "txn-",
               fake_gateway.state.tokens_issued[0]]
    for path in ("/status", "/labs", "/callbacks?status=DROPPED", "/callbacks?status=FAILED",
                 "/requests?status=FAILED", "/requests?status=NO_ANSWER", "/requests?status=DROPPED_BY_GATE",
                 "/linked-then-withdrawn", "/declined-after-link"):
        r = await client.get(BASE + path, headers=OP(operator_key))
        assert r.status_code == 200, (path, r.text)
        dump = r.text
        assert not any(s in dump for s in secrets), (path, dump[:500])

        def walk(node, path=path):
            if isinstance(node, dict):
                for k, v in node.items():
                    if k not in ("id", "request_id", "callback_id", "retry_of_request_id", "order_id", "lab_id",
                                 "member_id", "care_context_id", "root_report_id", "facility_id", "facility_header",
                                 "response_request_id"):
                        walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)
            elif isinstance(node, str):
                assert not looks_like_identifier(node), (path, node)
        walk(r.json())
    dropped = (await client.get(BASE + "/callbacks?status=DROPPED", headers=OP(operator_key))).json()["items"]
    assert {d["drop_reason"] for d in dropped} == {"FOREIGN_FACILITY", "NO_BEARER"}
    assert set(dropped[0]) == {"id", "kind", "status", "drop_reason", "facility_header", "received_at", "request_id",
                               "response_request_id", "attempts", "last_error"}
    failed = (await client.get(BASE + "/requests?status=FAILED", headers=OP(operator_key))).json()["items"]
    assert [f["op"] for f in failed] == ["BRIDGE_URL"] and failed[0]["error_code"] == "ABDM-1063"


async def test_ledger_and_inbox_store_no_plaintext(client, operator_key, make_member_key, owner_conn, fake_gateway):
    await _seed_activity(client, make_member_key, owner_conn, fake_gateway)
    from tests.abdm_helpers import drain
    await drain()
    tables = (await owner_conn.execute(text("SELECT tablename FROM pg_tables WHERE tablename LIKE 'abdm\\_%' OR "
                                            "tablename LIKE 'abha\\_verification%'"))).scalars().all()
    assert len(tables) >= 13
    for table in tables:
        cols = (await owner_conn.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = :t AND data_type IN "
            "('text', 'character varying', 'jsonb', 'ARRAY')"), {"t": table})).scalars().all()
        for col in cols:
            dump = (await owner_conn.execute(text(f"SELECT coalesce(string_agg({col}::text, ' '), '') FROM {table}"))
                    ).scalar_one()
            for secret in (ABHA_ADDRESS, ABHA_NUMBER, ABHA_DIGITS, "Meena Test", "9812308001"):
                assert secret not in dump, (table, col, secret)


async def test_retry_makes_new_row_and_needs_operator(client, operator_key, member_key, make_member_key, owner_conn,
                                                      fake_gateway):
    _w, _o, failing = await _seed_activity(client, make_member_key, owner_conn, fake_gateway)
    url = f"{BASE}/requests/{failing}/retry"
    assert (await client.post(url, headers={**H(member_key), "Idempotency-Key": "retry-key-0"})).status_code == 403
    r = await client.post(url, headers=OP(operator_key))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    r = await client.post(url, headers={**OP(operator_key), "Idempotency-Key": "retry-key-1"})
    assert r.status_code == 201, r.text
    new_id = r.json()["request_id"]
    assert new_id != str(failing) and r.json()["retry_of_request_id"] == str(failing)
    again = await client.post(url, headers={**OP(operator_key), "Idempotency-Key": "retry-key-1"})
    assert again.json()["request_id"] == new_id                 # the same key: the same answer
    rows = {str(r["id"]): r for r in await ledger(owner_conn)}
    assert rows[new_id]["status"] == "QUEUED" and str(rows[new_id]["retry_of_request_id"]) == str(failing)
    detail = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'abdm.request_retried'"))
              ).scalar_one()
    assert detail == {"request_id": str(failing), "new_request_id": new_id}
    answered = next(r for r in await ledger(owner_conn) if r["status"] in ("ACCEPTED", "ANSWERED", "DONE"))
    r = await client.post(f"{BASE}/requests/{answered['id']}/retry", headers={**OP(operator_key),
                                                                               "Idempotency-Key": "retry-key-2"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "NOT_RETRYABLE"
    r = await client.post(f"{BASE}/requests/{uuid.uuid4()}/retry", headers={**OP(operator_key),
                                                                            "Idempotency-Key": "retry-key-3"})
    assert r.status_code == 404


async def test_status_shows_blocked_and_clock_gap(client, operator_key, owner_conn, fake_gateway):
    await owner_conn.execute(text("INSERT INTO abdm_host_pauses (host, paused_until, reason_code) VALUES "
                                  "('gateway', now() + interval '24 hours', 'ABDM-1027')"))
    r = await client.get(BASE + "/status", headers=OP(operator_key))
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["enabled"] is True and s["environment"] == "sandbox"
    assert s["hosts"] == {"gateway": "BLOCKED", "abha": "OK"}
    assert isinstance(s["host_db_clock_gap_seconds"], float) and abs(s["host_db_clock_gap_seconds"]) < 1200
    assert set(s["requests"]) >= {"QUEUED", "FAILED", "NO_ANSWER"} and "dropped_last_24h" in s
    assert "waiting_publications" in s


async def test_routes_need_actor_id(client, operator_key):
    from app.main import create_app
    from tests.abdm_helpers import all_routes
    paths = [r for r in all_routes(create_app()) if getattr(r, "path", "").startswith(BASE)]
    assert len(paths) >= 10
    for route in paths:
        path = route.path.replace("{member_id}", str(uuid.uuid4())).replace("{request_id}", str(uuid.uuid4()))
        for method in route.methods - {"HEAD", "OPTIONS"}:
            r = await client.request(method, path, headers={"X-API-Key": operator_key.raw})
            assert r.status_code == 400 and r.json()["detail"]["code"] == "ACTOR_REQUIRED", (method, path)


def test_cli_abdm_status_and_requeue_waiting(owner_conn):
    from tests.test_rotation import _cli
    status = _cli("abdm-status")
    assert status.returncode == 0, status.stderr[-500:]
    assert "enabled\t" in status.stdout and "gateway\tOK" in status.stdout
    refused = _cli("abdm-requeue-waiting")
    assert refused.returncode != 0
    done = _cli("abdm-requeue-waiting", "--actor", "ops:test")
    assert done.returncode == 0 and "queued\t0" in done.stdout, done.stderr[-500:]
