"""Plan 06 task A10: consent artefacts (P6-18), record requests validated never trimmed (P6-19), Fidelius-encrypted
transfers (P6-20), out-of-order callbacks (P6-21) and the egress checks (P6-27) — against the FAKE gateway and HIU."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app.abdm.headers import format_timestamp
from tests.abdm_helpers import ABHA_ADDRESS, HFR_A, HFR_B, drain, ledger, linked_order
from tests.results_helpers import H, add_report, correct

NOW = datetime.now(timezone.utc)
RANGE_FROM = NOW - timedelta(days=30)
RANGE_TO = NOW + timedelta(days=2)


async def _cc(owner_conn, order_id):
    return (await owner_conn.execute(text(
        "SELECT c.*, p.reference AS patient_reference FROM abdm_care_contexts c JOIN abdm_patient_refs p "
        "ON p.id = c.patient_ref_id WHERE c.order_id = :o"), {"o": order_id})).mappings().one()


async def _grant(fake, ccs, consent_id="consent-1", **extra):
    body = {"consent_id": consent_id, "hip_id": HFR_A, "patient": ABHA_ADDRESS,
            "care_contexts": [{"reference": c["reference"], "patient_reference": c["patient_reference"]} for c in ccs],
            "date_from": format_timestamp(RANGE_FROM), "date_to": format_timestamp(RANGE_TO), **extra}
    r = await fake.control.post("/_control/consent/grant", json=body)
    assert r.status_code == 200 and r.json()["status"] == 202, r.text
    return consent_id


async def _hi(fake, consent_id="consent-1", *, date_from=None, date_to=None, **extra):
    r = await fake.control.post("/_control/hi-request", json={
        "consent_id": consent_id, "hip_id": HFR_A,
        "date_from": format_timestamp(date_from or NOW - timedelta(days=7)),
        "date_to": format_timestamp(date_to or NOW + timedelta(hours=1)), **extra})
    assert r.status_code == 200 and r.json()["status"] == 202, r.text
    return r.json()["transaction_id"]


def _on_request(fake):
    return [r.body["hiRequest"] | {"error": r.body.get("error")} for r in fake.received("HI_ON_REQUEST")]


def _notify(fake):
    return [r.body["notification"]["statusNotification"] for r in fake.received("HI_NOTIFY")]


async def _transfer(owner_conn, txn):
    return (await owner_conn.execute(text("SELECT * FROM abdm_hi_transfers WHERE transaction_id = :t"),
                                     {"t": txn})).mappings().one()


async def _setup(client, make_member_key, owner_conn, phone, **kw):
    w, order_id, rep, _patient = await linked_order(client, make_member_key, owner_conn, phone, **kw)
    return w, order_id, rep, await _cc(owner_conn, order_id)


async def test_grant_stored_and_acknowledged(client, make_member_key, owner_conn, fake_gateway):
    _w, _o, _rep, cc = await _setup(client, make_member_key, owner_conn, "+919812310001")
    await _grant(fake_gateway, [cc])
    await drain()
    a = (await owner_conn.execute(text("SELECT * FROM abdm_consent_artefacts"))).mappings().one()
    assert (a["consent_id"], a["purpose_code"], a["hi_types"], a["access_mode"], a["hip_id"], a["facility_id"],
            a["hiu_id"], a["schema_version"]) == ("consent-1", "CAREMGT", ["DiagnosticReport"], "VIEW", HFR_A, HFR_A,
                                                  "FAKE-HIU-1", "v3")
    assert abs((a["date_from"] - RANGE_FROM).total_seconds()) < 1 and abs((a["date_to"] - RANGE_TO).total_seconds()) < 1
    assert a["data_erase_at"] > NOW + timedelta(days=29) and a["frequency"] == {"unit": "HOUR", "value": 1,
                                                                               "repeats": 0}
    assert a["care_contexts"] == [{"patient_reference": cc["patient_reference"],
                                   "care_context_reference": cc["reference"]}]
    assert ABHA_ADDRESS not in a["raw_encrypted"] and a["patient_abha_address_digest"]
    # Review round 2 (Q-14 — changed deliberately): the fake now SIGNS the artefact, and we verify it.
    assert a["signature"] and a["signature_verified"] is True
    events = (await owner_conn.execute(text("SELECT status FROM abdm_consent_events"))).scalars().all()
    assert events == ["GRANTED"]
    [ack] = await ledger(owner_conn, "CONSENT_ON_NOTIFY")
    assert ack["status"] == "DONE"          # ledger Ruling A10-2: a sync reply is DONE once ABDM took it
    [sent] = fake_gateway.received("CONSENT_ON_NOTIFY")
    assert sent.body["acknowledgement"] == {"status": "OK", "consentId": "consent-1"}


async def test_revoked_before_granted_stays_revoked(client, make_member_key, owner_conn, fake_gateway):
    from app.abdm.consent import artefact_state
    from app.db import SessionLocal
    _w, _o, _rep, cc = await _setup(client, make_member_key, owner_conn, "+919812310011")
    await fake_gateway.control.post("/_control/chaos", json={"hold": True})
    r1 = await fake_gateway.control.post("/_control/consent/grant", json={
        "consent_id": "consent-1", "hip_id": HFR_A, "care_contexts": [
            {"reference": cc["reference"], "patient_reference": cc["patient_reference"]}]})
    r2 = await fake_gateway.control.post("/_control/consent/revoke", json={"consent_id": "consent-1",
                                                                            "hip_id": HFR_A})
    assert r1.status_code == r2.status_code == 200
    released = await fake_gateway.control.post("/_control/release", json={"reverse": True})
    assert released.json()["released"] == 2
    await drain()
    async with SessionLocal() as s:
        state = await artefact_state(s, "consent-1")
    assert (state.status, state.usable) == ("REVOKED", False)
    await _hi(fake_gateway)
    await drain()
    [answer] = _on_request(fake_gateway)
    assert answer["sessionStatus"] == "ERRORED" and answer["error"]["code"] == "CONSENT_REVOKED"
    assert fake_gateway.state.hiu.bundles == {}


async def test_expired_by_erase_at(client, make_member_key, owner_conn, fake_gateway):
    _w, _o, _rep, cc = await _setup(client, make_member_key, owner_conn, "+919812310021")
    await _grant(fake_gateway, [cc], erase_at=format_timestamp(NOW - timedelta(minutes=1)))
    await drain()
    txn = await _hi(fake_gateway)
    await drain()
    [answer] = _on_request(fake_gateway)
    assert answer["sessionStatus"] == "ERRORED" and answer["error"]["code"] == "CONSENT_EXPIRED"
    t = await _transfer(owner_conn, txn)
    assert (t["status"], t["refuse_code"], t["push_host"], t["push_url_encrypted"]) == ("REFUSED", "CONSENT_EXPIRED",
                                                                                        None, None)


async def test_happy_transfer_decrypts_at_hiu(client, make_member_key, owner_conn, fake_gateway):
    from app.abdm.bundles import bundles_for_care_context
    from app.abdm.models import AbdmCareContext
    from app.db import SessionLocal
    _w, order_id, rep, cc = await _setup(client, make_member_key, owner_conn, "+919812310031")
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway)
    await drain()
    [answer] = _on_request(fake_gateway)
    assert answer == {"transactionId": txn, "sessionStatus": "ACKNOWLEDGED", "error": None}
    hiu = fake_gateway.state.hiu
    assert hiu.checksum_failures == 0 and hiu.pages[txn] == [(1, 1)]
    [(ref, bundle, plain)] = hiu.bundles[txn]
    assert ref == cc["reference"]
    async with SessionLocal() as s:
        expected = await bundles_for_care_context(s, await s.get(AbdmCareContext, cc["id"]), date_from=None,
                                                  date_to=None)
    assert [(str(root), body) for root, body in expected] == [(rep["id"], plain)]
    assert bundle["type"] == "document" and bundle["entry"][0]["resource"]["resourceType"] == "Composition"
    [status] = _notify(fake_gateway)
    assert status["sessionStatus"] == "TRANSFERRED"
    assert status["statusResponses"] == [{"careContextReference": cc["reference"], "hiStatus": "DELIVERED",
                                          "description": "OK"}]
    t = await _transfer(owner_conn, txn)
    assert (t["status"], t["pages_total"], t["pages_sent"], t["push_host"]) == ("TRANSFERRED", 1, 1, "127.0.0.1")
    for col in ("push_url_encrypted", "hiu_key_encrypted"):
        assert "_hiu/push" not in t[col] and hiu.keys[txn].public_key_b64 not in t[col]
    items = (await owner_conn.execute(text("SELECT hi_status, reason, root_report_ids FROM abdm_hi_transfer_items"))
             ).all()
    assert [(i[0], i[1], [str(x) for x in i[2]]) for i in items] == [("DELIVERED", None, [rep["id"]])]
    del order_id


async def test_hi_request_before_grant_waits_then_serves(client, make_member_key, owner_conn, fake_gateway):
    _w, _o, _rep, cc = await _setup(client, make_member_key, owner_conn, "+919812310041")
    txn = await _hi(fake_gateway)
    await drain()
    assert _on_request(fake_gateway) == []           # waiting (retried every 5 s)
    await _grant(fake_gateway, [cc])
    await drain()
    await owner_conn.execute(text("UPDATE abdm_callbacks SET available_at = now() WHERE status = 'PENDING'"))
    await drain()
    [answer] = _on_request(fake_gateway)
    assert answer["sessionStatus"] == "ACKNOWLEDGED"
    assert len(fake_gateway.state.hiu.bundles[txn]) == 1


async def test_unknown_consent_refused_after_the_reorder_wait(client, make_member_key, owner_conn, fake_gateway,
                                                              monkeypatch):
    from app.config import get_settings
    await _setup(client, make_member_key, owner_conn, "+919812310045")
    await _hi(fake_gateway, "consent-never")
    await drain()
    assert _on_request(fake_gateway) == []                    # waiting (received_at is frozen: shorten the wait)
    monkeypatch.setattr(get_settings(), "ABDM_REORDER_WAIT_SECONDS", 0.001)
    await owner_conn.execute(text("UPDATE abdm_callbacks SET available_at = now() WHERE status = 'PENDING'"))
    await drain()
    [answer] = _on_request(fake_gateway)
    assert answer["sessionStatus"] == "ERRORED" and answer["error"]["code"] == "CONSENT_UNKNOWN"


async def test_wider_date_range_refused_not_trimmed(client, make_member_key, owner_conn, fake_gateway):
    _w, _o, _rep, cc = await _setup(client, make_member_key, owner_conn, "+919812310051")
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway, date_from=RANGE_FROM - timedelta(days=1))
    await drain()
    [answer] = _on_request(fake_gateway)
    assert answer["sessionStatus"] == "ERRORED" and answer["error"]["code"] == "ABDM-1063"
    assert (await _transfer(owner_conn, txn))["status"] == "REFUSED"
    assert fake_gateway.state.hiu.bundles == {} and fake_gateway.received("HI_NOTIFY") == []


async def test_foreign_care_context_errored(client, make_member_key, owner_conn, fake_gateway):
    _w, _o, _rep, ours = await _setup(client, make_member_key, owner_conn, "+919812310061")
    _w2, _o2, _r2, theirs = await _setup(client, make_member_key, owner_conn, "+919812310062", hfr=HFR_B,
                                         hip="LabB NET")
    await _grant(fake_gateway, [ours, theirs])
    await drain()
    txn = await _hi(fake_gateway)
    await drain()
    [status] = _notify(fake_gateway)
    assert status["sessionStatus"] == "TRANSFERRED"
    assert {s["careContextReference"]: (s["hiStatus"], s["description"]) for s in status["statusResponses"]} == {
        ours["reference"]: ("DELIVERED", "OK"), theirs["reference"]: ("ERRORED", "NOT_OURS")}
    assert [b[0] for b in fake_gateway.state.hiu.bundles[txn]] == [ours["reference"]]


async def test_withdrawn_report_never_served(client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    from app.config import get_settings
    w, order_id, rep, cc = await _setup(client, make_member_key, owner_conn, "+919812310071")
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{rep['id']}/withdraw", json={"reason": "WRONG_FILE"},
                          headers=H(w.near))
    assert r.status_code == 200, r.text
    await _grant(fake_gateway, [cc])
    await drain()
    await _hi(fake_gateway)
    await drain()
    [status] = _notify(fake_gateway)
    assert status["statusResponses"][0]["hiStatus"] == "ERRORED"
    assert status["statusResponses"][0]["description"] == "NO_CURRENT_REPORT"
    # OD6-5 ENTERED_IN_ERROR: a bundle that says so and carries no values.
    monkeypatch.setattr(get_settings(), "ABDM_WITHDRAWN_SERVE", "ENTERED_IN_ERROR")
    txn = await _hi(fake_gateway)
    await drain()
    [(_ref, bundle, plain)] = fake_gateway.state.hiu.bundles[txn]
    statuses = {e["resource"]["resourceType"]: e["resource"].get("status") for e in bundle["entry"]}
    assert statuses["Composition"] == statuses["DiagnosticReport"] == "entered-in-error"
    assert "Observation" not in statuses and "DocumentReference" not in statuses
    assert b"13.5" not in plain and b"valueQuantity" not in plain


async def test_correction_served_as_current_version(client, make_member_key, owner_conn, fake_gateway):
    w, order_id, rep, cc = await _setup(client, make_member_key, owner_conn, "+919812310081")
    second = await correct(client, H(w.near), order_id, rep["id"], tests=["CBC", "HBA1C", "LIPID"])
    await drain()
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway)
    await drain()
    [(_ref, bundle, _plain)] = fake_gateway.state.hiu.bundles[txn]
    assert bundle["meta"]["versionId"] == "2"
    items = (await owner_conn.execute(text("SELECT root_report_ids FROM abdm_hi_transfer_items"))).scalar_one()
    assert [str(x) for x in items] == [rep["id"]]           # the chain's root: one publication, never two
    del second


async def test_declined_after_link_not_served(client, make_member_key, owner_conn, fake_gateway):
    from tests.abdm_helpers import linked_order as _lo
    w, order_id, rep, patient = await _lo(client, make_member_key, owner_conn, "+919812310091")
    cc = await _cc(owner_conn, order_id)
    assert (await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)).status_code == 200
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway)
    await drain()
    [status] = _notify(fake_gateway)
    # Review round 2 (security M-6 — changed deliberately): the HIU is told "not available", never the patient's "no".
    assert status["statusResponses"][0]["description"] == "NOT_AVAILABLE"
    assert txn not in fake_gateway.state.hiu.bundles
    del w, rep


async def test_push_to_private_address_refused(client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    """Outside local/test (egress sees "production"), a dataPushUrl resolving to a private address is refused before
    any connection: the fake HIU receives nothing, the notify says FAILED, the row keeps only the host."""
    from types import SimpleNamespace

    from app.security import egress
    _w, _o, _rep, cc = await _setup(client, make_member_key, owner_conn, "+919812310101")
    await _grant(fake_gateway, [cc])
    await drain()
    monkeypatch.setattr(egress, "get_settings", lambda: SimpleNamespace(ENVIRONMENT="production"))
    for n, address in enumerate(("10.0.0.5", "169.254.169.254", "::1")):
        async def resolver(host, port, address=address):
            return [(None, None, None, None, (address, port))]
        monkeypatch.setattr(egress, "_getaddrinfo", resolver)
        txn = await _hi(fake_gateway, push_url=f"https://hiu-{n}.example.test/push")
        await drain()
        assert txn not in fake_gateway.state.hiu.pages
        t = await _transfer(owner_conn, txn)
        assert (t["status"], t["push_host"], t["pages_sent"]) == ("FAILED", f"hiu-{n}.example.test", 0)
        assert "example.test" not in t["push_url_encrypted"]
    assert [s["sessionStatus"] for s in _notify(fake_gateway)] == ["FAILED"] * 3
    assert {s["statusResponses"][0]["description"] for s in _notify(fake_gateway)} == {"PUSH_FAILED"}


async def test_deadline_stops_transfer(client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    from app.abdm import transfer
    w, order_id, _rep, cc = await _setup(client, make_member_key, owner_conn, "+919812310111", tests=("CBC",))
    await add_report(client, H(w.near), order_id, ["HBA1C", "LIPID"])
    await drain()
    await _grant(fake_gateway, [cc])
    await drain()
    monkeypatch.setattr(transfer.get_settings(), "ABDM_TRANSFER_MAX_PAGE_BYTES", 1)     # one entry per page
    # deadline_at is frozen by the database: the clock "passes" it after the first page instead.
    real_push, real_deadline = transfer.push_page, transfer._past_deadline
    pushed = []

    async def push_and_count(url, body):
        status = await real_push(url, body)
        pushed.append(body["pageNumber"])
        return status

    async def past_after_first_page(transfer_id):
        return bool(pushed) or await real_deadline(transfer_id)
    monkeypatch.setattr(transfer, "push_page", push_and_count)
    monkeypatch.setattr(transfer, "_past_deadline", past_after_first_page)
    txn = await _hi(fake_gateway)
    await drain()
    assert fake_gateway.state.hiu.pages[txn] == [(1, 2)]                     # page 2 never sent
    t = await _transfer(owner_conn, txn)
    assert (t["status"], t["pages_total"], t["pages_sent"]) == ("FAILED", 2, 1)
    [status] = _notify(fake_gateway)
    assert status["sessionStatus"] == "FAILED"


async def test_fresh_key_per_transfer(client, make_member_key, owner_conn, fake_gateway):
    _w, _o, _rep, cc = await _setup(client, make_member_key, owner_conn, "+919812310121")
    await _grant(fake_gateway, [cc])
    await drain()
    first, second = await _hi(fake_gateway), await _hi(fake_gateway)
    await drain()
    hiu = fake_gateway.state.hiu
    [(k1, n1)], [(k2, n2)] = hiu.hip_keys[first], hiu.hip_keys[second]
    assert k1 != k2 and n1 != n2
    assert len(hiu.bundles[first]) == len(hiu.bundles[second]) == 1


async def test_large_report_paginated(client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    """Ledger Ruling A10-3: pages hold whole entries (paginate); two report chains whose entries do not fit one page
    go in two pages and the HIU reassembles both."""
    from app.abdm import transfer
    w, order_id, rep, cc = await _setup(client, make_member_key, owner_conn, "+919812310131", tests=("CBC",))
    second = await add_report(client, H(w.near), order_id, ["HBA1C", "LIPID"])
    await drain()
    await _grant(fake_gateway, [cc])
    await drain()
    monkeypatch.setattr(transfer.get_settings(), "ABDM_TRANSFER_MAX_PAGE_BYTES", 12_000)
    txn = await _hi(fake_gateway)
    await drain()
    hiu = fake_gateway.state.hiu
    assert hiu.pages[txn] == [(1, 2), (2, 2)] and hiu.checksum_failures == 0
    versions = sorted(b["id"] for _r, b, _p in hiu.bundles[txn])
    assert len(versions) == 2
    items = (await owner_conn.execute(text("SELECT root_report_ids FROM abdm_hi_transfer_items"))).scalar_one()
    assert sorted(str(x) for x in items) == sorted([rep["id"], second["id"]])


async def test_webhook_host_checks_unchanged():
    """The webhook dispatcher re-exports the moved checks; tests/test_webhooks.py exercises them through it."""
    from app.security import egress
    from app.webhooks import dispatcher
    assert dispatcher.Refused is egress.Refused
    assert dispatcher._blocked is egress._blocked
    assert json.dumps(["ok"])
