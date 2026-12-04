"""Plan 06 review round 1 — the transfer path (fix list P-9, P-10, P-11, P-15, P-18, P-4 serving, data M-1/M-2/M-7/M-8,
security minors: consent frequency, a malformed HIU key, a transfer's lab tied to its artefact's lab).

Each test was written BEFORE its fix and seen to fail on the code at 5d49e18 (round1-red.log in the plan folder)."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.abdm.headers import format_timestamp
from tests.abdm_helpers import ABHA_ADDRESS, HFR_A, drain, linked_order
from tests.results_helpers import H, add_report


def _now():
    return datetime.now(timezone.utc)


async def _cc(owner_conn, order_id):
    return (await owner_conn.execute(text(
        "SELECT c.*, p.reference AS patient_reference FROM abdm_care_contexts c JOIN abdm_patient_refs p "
        "ON p.id = c.patient_ref_id WHERE c.order_id = :o"), {"o": order_id})).mappings().one()


async def _grant(fake, ccs, consent_id="consent-r1", **extra):
    body = {"consent_id": consent_id, "hip_id": HFR_A, "patient": ABHA_ADDRESS,
            "care_contexts": [{"reference": c["reference"], "patient_reference": c["patient_reference"]} for c in ccs],
            "date_from": format_timestamp(_now() - timedelta(days=30)),
            "date_to": format_timestamp(_now() + timedelta(days=2)), **extra}
    r = await fake.control.post("/_control/consent/grant", json=body)
    assert r.status_code == 200 and r.json()["status"] == 202, r.text
    return consent_id


async def _revoke(fake, consent_id="consent-r1", action="revoke"):
    r = await fake.control.post(f"/_control/consent/{action}", json={"consent_id": consent_id, "hip_id": HFR_A})
    assert r.status_code == 200 and r.json()["status"] == 202, r.text


async def _hi(fake, consent_id="consent-r1", *, date_from=None, date_to=None, **extra):
    r = await fake.control.post("/_control/hi-request", json={
        "consent_id": consent_id, "hip_id": HFR_A,
        "date_from": format_timestamp(date_from or _now() - timedelta(days=7)),
        "date_to": format_timestamp(date_to or _now() + timedelta(hours=1)), **extra})
    assert r.status_code == 200 and r.json()["status"] == 202, r.text
    return r.json()["transaction_id"]


def _on_request(fake):
    return [r.body["hiRequest"] | {"error": r.body.get("error")} for r in fake.received("HI_ON_REQUEST")]


def _notify(fake):
    return [r.body["notification"]["statusNotification"] for r in fake.received("HI_NOTIFY")]


def _bundles(fake, txn):
    hiu = fake.state.hiu
    return [] if hiu is None else hiu.bundles.get(txn, [])


async def _transfer(owner_conn, txn):
    return (await owner_conn.execute(text("SELECT * FROM abdm_hi_transfers WHERE transaction_id = :t"),
                                     {"t": txn})).mappings().one()


async def _linked(client, make_member_key, owner_conn, phone, *, chains: int = 1, tests=None, **kw):
    """A LINKED order (agree → verify → link through the fake), with ``chains`` report chains (the second report is
    ``w.second`` when there is one)."""
    first = tests or (("CBC",) if chains > 1 else ("CBC", "HBA1C", "LIPID"))
    w, order_id, rep, _patient = await linked_order(client, make_member_key, owner_conn, phone, tests=first, **kw)
    w.second = None
    if chains > 1:
        w.second = await add_report(client, H(w.near), order_id, ["HBA1C", "LIPID"])
        await drain()
    return w, order_id, rep, await _cc(owner_conn, order_id)


# ================================================================================================ P-9 (CRITICAL)
async def test_revoke_after_queueing_cancels_the_transfer_and_nothing_is_pushed(client, make_member_key, owner_conn,
                                                                                 fake_gateway):
    """P-9 / D1: the HI request was accepted (QUEUED); the REVOKED notice is processed before the transfer pass. The
    revocation cancels the queued transfer IN ITS OWN TRANSACTION, and nothing reaches the HIU."""
    from app.abdm import inbox
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320001")
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway)
    await inbox.run_once()
    assert (await _transfer(owner_conn, txn))["status"] == "QUEUED"
    await _revoke(fake_gateway)
    await inbox.run_once()                               # the revocation alone: no transfer pass yet
    t = await _transfer(owner_conn, txn)
    assert (t["status"], t["pages_sent"]) == ("FAILED", 0)
    await drain()
    assert _bundles(fake_gateway, txn) == []
    [status] = _notify(fake_gateway)
    assert status["sessionStatus"] == "FAILED"
    assert {(s["hiStatus"], s["description"]) for s in status["statusResponses"]} == {("ERRORED", "CONSENT_REVOKED")}


async def test_one_worker_pass_with_request_and_revoke_pending_pushes_nothing(client, make_member_key, owner_conn,
                                                                             fake_gateway):
    """P-9 / security C-1 probe: both callbacks wait in the inbox; ONE ordinary pass of the ABDM loop runs."""
    from app.abdm import worker
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320011")
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway)
    await _revoke(fake_gateway)
    await worker.run_passes()
    await drain()
    assert _bundles(fake_gateway, txn) == []
    assert (await _transfer(owner_conn, txn))["status"] == "FAILED"


async def test_revoke_between_page_one_and_two_never_pushes_page_two(client, make_member_key, owner_conn,
                                                                    fake_gateway, monkeypatch):
    """P-9: two report chains are two pages; the patient revokes after page 1 is pushed."""
    from app.abdm import inbox, transfer
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320021", chains=2)
    await _grant(fake_gateway, [cc])
    await drain()
    real_push = transfer.push_page

    async def push_then_revoke(url, body):
        status = await real_push(url, body)
        if body["pageNumber"] == 1:
            await _revoke(fake_gateway)
            await inbox.run_once()
        return status
    monkeypatch.setattr(transfer, "push_page", push_then_revoke)
    txn = await _hi(fake_gateway)
    await drain()
    assert fake_gateway.state.hiu.pages[txn] == [(1, 2)]          # page 2 never pushed
    assert len(_bundles(fake_gateway, txn)) == 1
    [status] = _notify(fake_gateway)                                # told once, FAILED, with the reason
    assert status["sessionStatus"] == "FAILED"
    assert {s["description"] for s in status["statusResponses"]} == {"CONSENT_REVOKED"}


async def test_revoked_event_between_pages_is_seen_by_the_page_check(client, make_member_key, owner_conn,
                                                                     fake_gateway, monkeypatch):
    """P-9: the check BEFORE EACH PAGE stands on its own (here the REVOKED event is written directly, so the inbox's
    cancellation cannot be what stops page 2)."""
    from app.abdm import transfer
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320031", chains=2)
    consent = await _grant(fake_gateway, [cc])
    await drain()
    real_push = transfer.push_page

    async def push_then_record(url, body):
        status = await real_push(url, body)
        if body["pageNumber"] == 1:
            await owner_conn.execute(text("INSERT INTO abdm_consent_events (consent_id, status) VALUES (:c, "
                                          "'REVOKED')"), {"c": consent})
        return status
    monkeypatch.setattr(transfer, "push_page", push_then_record)
    txn = await _hi(fake_gateway)
    await drain()
    assert fake_gateway.state.hiu.pages[txn] == [(1, 2)]
    t = await _transfer(owner_conn, txn)
    assert (t["status"], t["pages_sent"]) == ("FAILED", 1)
    [status] = _notify(fake_gateway)
    assert status["sessionStatus"] == "FAILED"
    assert "CONSENT_REVOKED" in {s["description"] for s in status["statusResponses"]}


async def test_expiry_passing_while_queued_pushes_nothing(client, make_member_key, owner_conn, fake_gateway):
    """P-9 / D1c: ``dataEraseAt`` passes between the accepted request and the push (no notice arrives at all)."""
    from app.abdm import inbox
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320041")
    await _grant(fake_gateway, [cc], erase_at=format_timestamp(_now() + timedelta(seconds=3)))
    await drain()
    txn = await _hi(fake_gateway)
    await inbox.run_once()
    assert (await _transfer(owner_conn, txn))["status"] == "QUEUED"
    await asyncio.sleep(3.5)
    await drain()
    assert _bundles(fake_gateway, txn) == []
    assert (await _transfer(owner_conn, txn))["status"] == "FAILED"
    [status] = _notify(fake_gateway)
    assert {s["description"] for s in status["statusResponses"]} == {"CONSENT_EXPIRED"}


async def test_requeued_after_its_lease_ran_out_post_revocation_pushes_nothing(client, make_member_key, owner_conn,
                                                                               fake_gateway):
    """P-9 / D1b: a worker died mid-push (PUSHING, lease lapsed); the consent was revoked meanwhile (the event written
    directly: the pick-up check must catch it on its own)."""
    from app.abdm import inbox, transfer
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320051")
    consent = await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway)
    await inbox.run_once()
    await owner_conn.execute(text("UPDATE abdm_hi_transfers SET status = 'PUSHING', attempts = attempts + 1, "
                                  "leased_until = now() - interval '1 second' WHERE transaction_id = :t"), {"t": txn})
    await owner_conn.execute(text("INSERT INTO abdm_consent_events (consent_id, status) VALUES (:c, 'REVOKED')"),
                             {"c": consent})
    await transfer.run_once()
    await drain()
    assert _bundles(fake_gateway, txn) == []
    assert (await _transfer(owner_conn, txn))["status"] == "FAILED"


async def test_a_lapsed_lease_is_requeued_and_pushed_once(client, make_member_key, owner_conn, fake_gateway):
    """Data A19: the A10-9 re-queue of a PUSHING transfer whose worker died (no revocation): pushed, attempt 2."""
    from app.abdm import inbox, transfer
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320061")
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway)
    await inbox.run_once()
    await owner_conn.execute(text("UPDATE abdm_hi_transfers SET status = 'PUSHING', attempts = attempts + 1, "
                                  "leased_until = now() - interval '1 second' WHERE transaction_id = :t"), {"t": txn})
    await transfer.run_once()
    t = await _transfer(owner_conn, txn)
    assert (t["status"], t["attempts"]) == ("TRANSFERRED", 2)
    assert len(_bundles(fake_gateway, txn)) == 1


# ================================================================================================ P-10
@pytest.mark.parametrize("patient", ["", "not an address!"])
async def test_artefact_with_unreadable_patient_stores_no_care_contexts_and_serves_nothing(
        client, make_member_key, owner_conn, fake_gateway, patient):
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320071")
    await _grant(fake_gateway, [cc], patient=patient)
    await drain()
    stored = (await owner_conn.execute(text("SELECT care_contexts, patient_abha_address_digest FROM "
                                            "abdm_consent_artefacts"))).one()
    assert stored == ([], None)
    txn = await _hi(fake_gateway)
    await drain()
    [answer] = _on_request(fake_gateway)
    assert answer["sessionStatus"] == "ERRORED" and answer["error"]["code"] == "PATIENT_UNKNOWN"
    assert _bundles(fake_gateway, txn) == []


async def test_request_on_an_artefact_without_a_patient_is_refused(client, make_member_key, owner_conn,
                                                                  fake_gateway):
    """P-10 at the REQUEST, standing alone: an artefact row (written directly) that names our care context but no
    patient is refused PATIENT_UNKNOWN."""
    from tests.abdm_helpers import protected
    w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320081")
    p = protected("{}", "abha_address")
    await owner_conn.execute(text(
        "INSERT INTO abdm_consent_artefacts (consent_id, lab_member_id, facility_id, hip_id, hi_types, date_from, "
        "date_to, data_erase_at, care_contexts, raw_encrypted, hmac_key_fp, enc_key_fp) VALUES ('consent-r1', :lab, "
        ":f, :f, ARRAY['DiagnosticReport'], now() - interval '30 days', now() + interval '2 days', now() + interval "
        "'30 days', CAST(:ccs AS jsonb), :raw, :hf, :ef)"),
        {"lab": w.near.member_id, "f": HFR_A, "raw": p["encrypted"], "hf": p["hf"], "ef": p["ef"],
         "ccs": f'[{{"patient_reference": "{cc["patient_reference"]}", "care_context_reference": '
                f'"{cc["reference"]}"}}]'})
    await owner_conn.execute(text("INSERT INTO abdm_consent_events (consent_id, status) VALUES ('consent-r1', "
                                  "'GRANTED')"))
    txn = await _hi(fake_gateway)
    await drain()
    [answer] = _on_request(fake_gateway)
    assert answer["sessionStatus"] == "ERRORED" and answer["error"]["code"] == "PATIENT_UNKNOWN"
    assert _bundles(fake_gateway, txn) == []


async def test_artefact_for_another_patient_serves_nothing(client, make_member_key, owner_conn, fake_gateway):
    """P-10 at SERVING (data A13): a valid address that is not the one this care context is bound to → NOT_OURS."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320091")
    await _grant(fake_gateway, [cc], patient="someone.else@sbx")
    await drain()
    txn = await _hi(fake_gateway)
    await drain()
    assert _bundles(fake_gateway, txn) == []
    [status] = _notify(fake_gateway)
    assert [(s["hiStatus"], s["description"]) for s in status["statusResponses"]] == [("ERRORED", "NOT_OURS")]


# ================================================================================================ P-11
async def test_every_entry_has_its_own_key_and_nonce(client, make_member_key, owner_conn, fake_gateway):
    """P-11 / security I-2: two entries (two report chains) never share an AES-GCM key and IV: one entry per page, a
    fresh key pair and nonce per page — and the reviewer's c1 ⊕ c2 ⊕ p1 == p2 probe is False."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320101", chains=2)
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway)
    await drain()
    hiu = fake_gateway.state.hiu
    assert hiu.pages[txn] == [(1, 2), (2, 2)] and hiu.checksum_failures == 0
    [(c1, k1, n1), (c2, k2, n2)] = hiu.ciphertexts[txn]
    assert k1 != k2 and n1 != n2
    [(_r1, _b1, p1), (_r2, _b2, p2)] = hiu.bundles[txn]
    raw1, raw2 = base64.b64decode(c1), base64.b64decode(c2)
    n = min(len(p1), len(p2))
    assert bytes(a ^ b ^ c for a, b, c in zip(raw1[:n], raw2[:n], p1[:n], strict=True)) != p2[:n]


# ================================================================================================ P-15 / P-21 (A10)
async def test_artefact_for_another_hip_stores_no_care_contexts_and_its_requests_are_refused(
        client, make_member_key, owner_conn, fake_gateway):
    """Security I-9 (store_foreign_hip_ccs, hip_ignored) / data A03, A09: Ruling A10-7 had no test."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320111")
    await _grant(fake_gateway, [cc], artefact_hip_id="IN2910009999")
    await drain()
    stored = (await owner_conn.execute(text("SELECT care_contexts, hip_id FROM abdm_consent_artefacts"))).one()
    assert stored == ([], "IN2910009999")
    txn = await _hi(fake_gateway)
    await drain()
    [answer] = _on_request(fake_gateway)
    assert answer["sessionStatus"] == "ERRORED" and answer["error"]["code"] == "HIP_MISMATCH"
    assert _bundles(fake_gateway, txn) == []


async def test_other_hi_types_refused(client, make_member_key, owner_conn, fake_gateway):
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320121")
    await _grant(fake_gateway, [cc], hi_types=["Prescription"])
    await drain()
    await _hi(fake_gateway)
    await drain()
    [answer] = _on_request(fake_gateway)
    assert answer["error"]["code"] == "HI_TYPE_NOT_SERVED"


async def test_expired_hiu_key_refused(client, make_member_key, owner_conn, fake_gateway):
    """Security I-9 / data A07."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320131")
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway, key_expiry=format_timestamp(_now() - timedelta(minutes=1)))
    await drain()
    [answer] = _on_request(fake_gateway)
    assert answer["error"]["code"] == "KEY_EXPIRED"
    assert (await _transfer(owner_conn, txn))["status"] == "REFUSED"


async def test_request_ending_after_the_consent_is_refused(client, make_member_key, owner_conn, fake_gateway):
    """Data A06: a request whose ``to`` lies after the consent's is refused (never trimmed)."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320141")
    await _grant(fake_gateway, [cc])
    await drain()
    await _hi(fake_gateway, date_to=_now() + timedelta(days=5))
    await drain()
    [answer] = _on_request(fake_gateway)
    assert answer["error"]["code"] == "ABDM-1063"


async def test_reports_outside_the_requested_range_are_not_served(client, make_member_key, owner_conn,
                                                                 fake_gateway):
    """Data A21: the bundle's date filter (the report was made now; the request ends yesterday)."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320151")
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway, date_from=_now() - timedelta(days=20), date_to=_now() - timedelta(days=1))
    await drain()
    assert _bundles(fake_gateway, txn) == []
    [status] = _notify(fake_gateway)
    assert [s["description"] for s in status["statusResponses"]] == ["NO_CURRENT_REPORT"]


async def test_the_transfer_deadline_is_twenty_minutes_from_receipt(client, make_member_key, owner_conn,
                                                                   fake_gateway):
    """Data A11: Ruling A10-8's value (ABDM_TRANSFER_DEADLINE_MINUTES = 20) from the callback's database receipt."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320161")
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway)
    await drain()
    gap = (await owner_conn.execute(text(
        "SELECT extract(epoch FROM t.deadline_at - c.received_at) FROM abdm_hi_transfers t JOIN abdm_callbacks c "
        "ON c.id = t.callback_id WHERE t.transaction_id = :t"), {"t": txn})).scalar_one()
    assert float(gap) == 20 * 60


async def test_only_linked_care_contexts_are_served(client, make_member_key, owner_conn, fake_gateway):
    """Data A15: a care context of ours that is NOT linked (PENDING_LINK) is never served."""
    from tests.orders_helpers import body, key_headers, place
    w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320171")
    other_order = (await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                                   phone="+919812320172")))["id"]
    lab = w.near.member_id
    await owner_conn.execute(text(
        "INSERT INTO abdm_care_contexts (order_id, lab_member_id, reference, display, state) VALUES "
        "(:o, :l, 'RHXAAAAAAAAAA', 'Lab report, LabA NET, 01 Jan 2026', 'PENDING_LINK')"),
        {"o": other_order, "l": lab})
    await _grant(fake_gateway, [cc, {"reference": "RHXAAAAAAAAAA", "patient_reference": cc["patient_reference"]}])
    await drain()
    txn = await _hi(fake_gateway)
    await drain()
    [status] = _notify(fake_gateway)
    assert {s["careContextReference"]: s["description"] for s in status["statusResponses"]} == {
        cc["reference"]: "OK", "RHXAAAAAAAAAA": "NOT_OURS"}
    assert len(_bundles(fake_gateway, txn)) == 1
    del w


# ================================================================================================ P-18
async def test_a_suspended_lab_keeps_serving_linked_records_and_never_says_declined(client, make_member_key,
                                                                                    owner_conn, fake_gateway):
    """P-18 / data D11, Q-1: suspension and one missed bridge check never stop serving a linked record."""
    w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320181")
    await _grant(fake_gateway, [cc])
    await drain()
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' WHERE "
                                  "id = :m"), {"m": w.near.member_id})
    first = await _hi(fake_gateway)
    await drain()
    assert len(_bundles(fake_gateway, first)) == 1
    await owner_conn.execute(text("UPDATE lab_abdm_profiles SET bridge_is_hip = false WHERE lab_member_id = :m"),
                             {"m": w.near.member_id})
    second = await _hi(fake_gateway)
    await drain()
    assert len(_bundles(fake_gateway, second)) == 1
    descriptions = {s["description"] for st in _notify(fake_gateway) for s in st["statusResponses"]}
    assert "DECLINED" not in descriptions


async def test_a_confirmed_bridge_removal_stops_serving_with_its_own_reason(client, make_member_key, owner_conn,
                                                                           fake_gateway):
    """P-18: only a CONFIRMED removal (missing from the bridge list longer than the grace period) stops serving — told
    as LAB_NOT_SERVED, never DECLINED."""
    w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320191")
    await _grant(fake_gateway, [cc])
    await drain()
    await owner_conn.execute(text(
        "UPDATE lab_abdm_profiles SET bridge_is_hip = false, bridge_missing_since = now() - interval '4 days' "
        "WHERE lab_member_id = :m"), {"m": w.near.member_id})
    txn = await _hi(fake_gateway)
    await drain()
    assert _bundles(fake_gateway, txn) == []
    [status] = _notify(fake_gateway)
    assert [s["description"] for s in status["statusResponses"]] == ["LAB_NOT_SERVED"]


# ================================================================================================ P-4 (serving)
async def test_a_report_inside_its_quiet_period_is_not_served(client, make_member_key, owner_conn, fake_gateway,
                                                              monkeypatch):
    """P-4 / spec I-5: a linked order gets a NEW report seconds old; a record request serves only the older one."""
    from app.config import get_settings
    w, order_id, rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320201", tests=("CBC",))
    await _grant(fake_gateway, [cc])
    await drain()
    # The linked report was made seconds ago too: it is moved two hours into the past (owner role, test only).
    await owner_conn.execute(text("UPDATE order_reports SET created_at = created_at - interval '2 hours' WHERE id = :r"),
                             {"r": rep["id"]})
    monkeypatch.setattr(get_settings(), "ABDM_LINK_QUIET_MINUTES", 60)
    young = await add_report(client, H(w.near), order_id, ["HBA1C"])
    await owner_conn.execute(text("UPDATE abdm_callbacks SET available_at = now()"))
    txn = await _hi(fake_gateway)
    await drain()
    served = {b["id"] for _r, b, _p in _bundles(fake_gateway, txn)}
    assert len(served) == 1
    roots = (await owner_conn.execute(text("SELECT root_report_ids FROM abdm_hi_transfer_items"))).scalar_one()
    assert [str(x) for x in roots] == [rep["id"]] and young["id"] not in {str(x) for x in roots}
    monkeypatch.setattr(get_settings(), "ABDM_LINK_QUIET_MINUTES", 0)            # the hour has passed
    later = await _hi(fake_gateway)
    await drain()
    assert len(_bundles(fake_gateway, later)) == 2


async def test_only_young_reports_answer_not_yet_available(client, make_member_key, owner_conn, fake_gateway,
                                                          monkeypatch):
    from app.config import get_settings
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320211")
    await _grant(fake_gateway, [cc])
    await drain()
    monkeypatch.setattr(get_settings(), "ABDM_LINK_QUIET_MINUTES", 60)
    txn = await _hi(fake_gateway)
    await drain()
    assert _bundles(fake_gateway, txn) == []
    [status] = _notify(fake_gateway)
    assert [s["description"] for s in status["statusResponses"]] == ["NOT_YET_AVAILABLE"]


# ================================================================================================ data minors
async def test_a_repeated_request_is_answered_again(client, make_member_key, owner_conn, fake_gateway):
    """Data M-7: the same transaction id again (our first answer may have been lost) gets an answer — never silence —
    and starts no second transfer."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320221")
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway)
    await drain()
    await _hi(fake_gateway, transaction_id=txn)
    await drain()
    answers = _on_request(fake_gateway)
    assert [a["sessionStatus"] for a in answers] == ["ACKNOWLEDGED", "ACKNOWLEDGED"]
    assert (await owner_conn.execute(text("SELECT count(*) FROM abdm_hi_transfers"))).scalar_one() == 1
    assert len(_bundles(fake_gateway, txn)) == 1


async def test_a_repeated_refused_request_gets_the_same_refusal(client, make_member_key, owner_conn, fake_gateway):
    """Data M-7 / mutant A12: a repeat answers with the FIRST outcome — a request refused (wider than the consent) and
    then repeated with the same transaction id is refused again, never re-judged into a transfer."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320231")
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway, date_from=_now() - timedelta(days=400))
    await drain()
    await _hi(fake_gateway, transaction_id=txn)
    await drain()
    answers = _on_request(fake_gateway)
    assert [a["sessionStatus"] for a in answers] == ["ERRORED", "ERRORED"]
    assert answers[0]["error"]["code"] == answers[1]["error"]["code"]
    assert _bundles(fake_gateway, txn) == []


async def test_a_care_context_whose_link_failed_is_never_served(client, make_member_key, owner_conn, fake_gateway):
    """Data A15 (survived: the earlier test's unlinked care context had no address, so it was refused anyway): a
    care context whose link ABDM REFUSED (LINK_FAILED) — its address, the patient's yes and the ABHA binding all in
    place — is never served."""
    from tests.abdm_helpers import abdm_order, patient_answers, patient_verifies
    phone = "+919812320241"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone)
    await fake_gateway.control.post("/_control/answer-next", json={"op": "LINK_CARE_CONTEXT", "answer": "ABDM-1204"})
    await patient_verifies(client, patient)
    await drain()
    cc = await _cc(owner_conn, order_id)
    assert cc["state"] == "LINK_FAILED" and cc["abha_address_digest"] is not None
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway)
    await drain()
    assert _bundles(fake_gateway, txn) == []
    [status] = _notify(fake_gateway)
    assert [s["description"] for s in status["statusResponses"]] == ["NOT_OURS"]


async def test_a_no_between_pages_stops_the_next_page(client, make_member_key, owner_conn, fake_gateway,
                                                     monkeypatch):
    """P-9 (mutant R-T04: the per-page CARE-CONTEXT check): the patient says "no" after page 1 was pushed — page 2 (the
    second chain of the same order) is never pushed and ABDM is told DECLINED."""
    from app.abdm import transfer
    w, order_id, _rep, patient = await linked_order(client, make_member_key, owner_conn, "+919812320251",
                                                    tests=("CBC",))
    await add_report(client, H(w.near), order_id, ["HBA1C", "LIPID"])
    await drain()
    from tests.test_patient_links import open_order
    patient = await open_order(client, "+919812320251")      # a fresh session (the new report's link)
    cc = await _cc(owner_conn, order_id)
    await _grant(fake_gateway, [cc])
    await drain()
    real = transfer.push_page
    pushed, answered = [], []

    async def push_then_decline(url, body):
        result = await real(url, body)
        pushed.append(body["pageNumber"])
        if len(pushed) == 1:
            r = await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)
            answered.append((r.status_code, r.text[:300]))
        return result
    monkeypatch.setattr(transfer, "push_page", push_then_decline)
    await _hi(fake_gateway)
    await drain()
    assert [a[0] for a in answered] == [200], answered
    assert pushed == [1]
    [status] = _notify(fake_gateway)
    # review round 2 (security M-6 — changed deliberately): the HIU is never told the patient's own "no"
    assert status["sessionStatus"] == "FAILED" and status["statusResponses"][0]["description"] == "NOT_AVAILABLE"


async def test_records_linked_to_an_address_the_order_is_no_longer_bound_to_are_not_served(
        client, make_member_key, owner_conn, fake_gateway):
    """C-10 / C-11 (mutant R-P02): linked to address A; the patient's ABHA profile then names address B and they confirm
    again (the binding is B). A consent for A serves nothing (NOT_OURS)."""
    from tests.abdm_helpers import patient_verifies
    _w, order_id, _rep, patient = await linked_order(client, make_member_key, owner_conn, "+919812320261",
                                                     address=None)
    cc = await _cc(owner_conn, order_id)
    await fake_gateway.control.post("/_control/profile", json={"preferredAbhaAddress": "meena.other@sbx"})
    await patient_verifies(client, patient)
    await drain()
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway)
    await drain()
    assert _bundles(fake_gateway, txn) == []
    assert [s["description"] for s in _notify(fake_gateway)[-1]["statusResponses"]] == ["NOT_OURS"]


async def test_records_whose_agreement_no_longer_counts_are_not_served(client, make_member_key, owner_conn,
                                                                       fake_gateway, monkeypatch):
    """P-18 honest reasons (mutant R-P03): linked under AUTO_UNLESS_DECLINED with no answer (test labs only, P-20);
    the operator then returns to PER_ORDER_AGREEMENT — a consent serves nothing and ABDM is told NOT_AGREED (never
    DECLINED: the patient said nothing)."""
    from app.config import get_settings
    from tests.abdm_helpers import abdm_order, patient_verifies
    from tests.test_patient_links import open_order
    monkeypatch.setattr(get_settings(), "ABDM_LINK_POLICY", "AUTO_UNLESS_DECLINED")
    phone = "+919812320271"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    await patient_verifies(client, await open_order(client, phone))
    await drain()
    cc = await _cc(owner_conn, order_id)
    assert cc["state"] == "LINKED"
    monkeypatch.setattr(get_settings(), "ABDM_LINK_POLICY", "PER_ORDER_AGREEMENT")
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway)
    await drain()
    assert _bundles(fake_gateway, txn) == []
    # review round 2 (security M-6 — changed deliberately): neutral to the HIU; our own item keeps NOT_AGREED
    assert [s["description"] for s in _notify(fake_gateway)[-1]["statusResponses"]] == ["NOT_AVAILABLE"]


async def test_a_lab_no_longer_approved_for_its_hfr_id_is_not_served(client, make_member_key, owner_conn,
                                                                    fake_gateway, db_session):
    """P-18 (mutant R-R01): only the approved lab holding the HFR id is served — a lab whose approval was withdrawn
    (another approved lab may later hold the id) serves nothing; a suspension alone still does."""
    from app.abdm.readiness import lab_served
    w, _o, _rep, _cc_row = await _linked(client, make_member_key, owner_conn, "+919812320281")
    assert await lab_served(db_session, w.near.member_id)
    await owner_conn.execute(text("UPDATE members SET verification_status = 'REJECTED' WHERE id = :m"),
                             {"m": w.near.member_id})
    db_session.expire_all()
    assert not await lab_served(db_session, w.near.member_id)


async def test_finish_after_a_lost_lease_writes_nothing(client, make_member_key, owner_conn, fake_gateway):
    """Data M-2: the fenced final update matched no row (another worker took the transfer): nothing is written —
    no items, no second notify."""
    from app.abdm import inbox, transfer
    from app.abdm.models import HiItemStatus
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320231")
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway)
    await inbox.run_once()
    claimed = await transfer._claim()
    assert claimed is not None
    tid, attempts = claimed
    facts = {"transaction_id": txn, "consent_id": "consent-r1", "facility_id": HFR_A}
    with pytest.raises(Exception):  # noqa: B017 — any refusal: the point is that nothing was committed
        await transfer._finish(tid, attempts + 7, facts, [(cc["reference"], HiItemStatus.DELIVERED, None, [])],
                               ok=True)
    assert (await owner_conn.execute(text("SELECT count(*) FROM abdm_hi_transfer_items"))).scalar_one() == 0
    assert (await owner_conn.execute(text("SELECT count(*) FROM abdm_requests WHERE op = 'HI_NOTIFY'"))
            ).scalar_one() == 0


async def test_the_lease_is_renewed_per_page(client, make_member_key, owner_conn, fake_gateway, monkeypatch):
    """Data M-2: a push that outlives one lease is not taken over by another worker — each page renews it."""
    from app.abdm import transfer
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320241", chains=2)
    await _grant(fake_gateway, [cc])
    await drain()
    real_push, leases = transfer.push_page, []

    async def push_and_note(url, body):
        leases.append((await owner_conn.execute(text("SELECT leased_until FROM abdm_hi_transfers"))).scalar_one())
        await asyncio.sleep(0.05)
        return await real_push(url, body)
    monkeypatch.setattr(transfer, "push_page", push_and_note)
    await _hi(fake_gateway)
    await drain()
    assert len(leases) == 2 and leases[1] > leases[0]


async def test_no_transaction_is_open_while_report_files_are_read(client, make_member_key, owner_conn,
                                                                  fake_gateway, monkeypatch, db_session):
    """Data M-1 (DONT-DO #46 in spirit): the PDFs are streamed from storage with no database transaction open."""
    from app.storage import envelope
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320251")
    await _grant(fake_gateway, [cc])
    await drain()
    real_open, seen = envelope.open_stream, []

    def open_and_look(*args, **kwargs):
        async def gen():
            # As the service role itself: another role's session state is hidden from a non-superuser.
            seen.append((await db_session.execute(text(
                "SELECT count(*) FROM pg_stat_activity WHERE usename = 'network_app' AND state LIKE "
                "'idle in transaction%' AND pid <> pg_backend_pid() "
                # Only this database: the dev API/worker on the same server is not this test's business.
                "AND datname = current_database()"))).scalar_one())
            async for piece in real_open(*args, **kwargs):
                yield piece
        return gen()
    monkeypatch.setattr(envelope, "open_stream", open_and_look)
    txn = await _hi(fake_gateway)
    await drain()
    assert len(_bundles(fake_gateway, txn)) == 1
    assert seen and set(seen) == {0}


async def test_a_repush_whose_page_count_changed_fails_honestly(client, make_member_key, owner_conn, fake_gateway,
                                                                monkeypatch):
    """Data M-8: the page count is set once; a re-push (A10-9) that would send a different number of pages ends FAILED
    with its reason instead of breaking the page check."""
    from app.abdm import inbox, transfer
    w, order_id, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320261", chains=2)
    await _grant(fake_gateway, [cc])
    await drain()
    txn = await _hi(fake_gateway)
    await inbox.run_once()
    real_push = transfer.push_page

    async def die_on_page_two(url, body):
        if body["pageNumber"] == 2:
            raise RuntimeError("worker died")
        return await real_push(url, body)
    monkeypatch.setattr(transfer, "push_page", die_on_page_two)
    await transfer.run_once()
    t = await _transfer(owner_conn, txn)
    assert (t["status"], t["pages_total"], t["pages_sent"]) == ("PUSHING", 2, 1)
    monkeypatch.setattr(transfer, "push_page", real_push)
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{w.second['id']}/withdraw",
                          json={"reason": "WRONG_FILE"}, headers=H(w.near))   # one entry now, not two
    assert r.status_code == 200, r.text
    await owner_conn.execute(text("UPDATE abdm_hi_transfers SET leased_until = now() - interval '1 second'"))
    await transfer.run_once()
    t = await _transfer(owner_conn, txn)
    assert (t["status"], t["pages_total"], t["pages_sent"]) == ("FAILED", 2, 1)
    await drain()
    [status] = _notify(fake_gateway)
    assert {s["description"] for s in status["statusResponses"]} == {"CONTENT_CHANGED"}


# ================================================================================================ security minors
async def test_malformed_hiu_key_refused_once_with_a_reason(client, make_member_key, owner_conn, fake_gateway):
    """Security M-2: a key or nonce that does not decode is refused at the request — never a job that dies and is
    re-queued every lease until the deadline."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320271")
    await _grant(fake_gateway, [cc])
    await drain()
    bad_key = await _hi(fake_gateway, key_value="bm90IGEga2V5")
    bad_nonce = await _hi(fake_gateway, nonce="c2hvcnQ=")
    await drain()
    for txn in (bad_key, bad_nonce):
        t = await _transfer(owner_conn, txn)
        assert (t["status"], t["refuse_code"], t["attempts"]) == ("REFUSED", "BAD_KEY", 0)
    assert [a["error"]["code"] for a in _on_request(fake_gateway)] == ["BAD_KEY", "BAD_KEY"]


async def test_consent_frequency_recorded_and_enforced_only_when_switched_on(client, make_member_key, owner_conn,
                                                                            fake_gateway, monkeypatch):
    """Security minor (owner Q3): the artefact's frequency is recorded; ABDM_ENFORCE_CONSENT_FREQUENCY (default
    false until B5) refuses a second request inside the same window."""
    from app.config import get_settings
    assert get_settings().ABDM_ENFORCE_CONSENT_FREQUENCY is False
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320281")
    await _grant(fake_gateway, [cc], frequency={"unit": "HOUR", "value": 1, "repeats": 0})
    await drain()
    assert (await owner_conn.execute(text("SELECT frequency FROM abdm_consent_artefacts"))).scalar_one() == {
        "unit": "HOUR", "value": 1, "repeats": 0}
    await _hi(fake_gateway)
    await _hi(fake_gateway)
    await drain()
    assert [a["sessionStatus"] for a in _on_request(fake_gateway)] == ["ACKNOWLEDGED", "ACKNOWLEDGED"]
    monkeypatch.setattr(get_settings(), "ABDM_ENFORCE_CONSENT_FREQUENCY", True)
    await _hi(fake_gateway)
    await drain()
    third = _on_request(fake_gateway)[2]
    assert third["sessionStatus"] == "ERRORED" and third["error"]["code"] == "FREQUENCY_EXCEEDED"


async def test_a_transfer_names_its_artefacts_lab(client, make_member_key, owner_conn, fake_gateway, db_session):
    """Security M-3: the database ties a transfer's lab to its artefact's lab (the service role cannot insert one for
    another lab)."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812320291")
    await _grant(fake_gateway, [cc])
    await drain()
    artefact = (await owner_conn.execute(text("SELECT id FROM abdm_consent_artefacts"))).scalar_one()
    other_lab = (await owner_conn.execute(text("SELECT id FROM members WHERE kind = 'LAB' AND id <> (SELECT "
                                               "lab_member_id FROM abdm_consent_artefacts) LIMIT 1"))).scalar_one()
    with pytest.raises(DBAPIError, match="artefact"):
        await db_session.execute(text(
            "INSERT INTO abdm_hi_transfers (transaction_id, consent_id, consent_artefact_id, lab_member_id, status, "
            "refuse_code, deadline_at) VALUES ('txn-other-lab', 'consent-r1', :a, :l, 'REFUSED', 'X', now())"),
            {"a": artefact, "l": other_lab})


async def test_a_declined_report_is_never_even_read_for_a_transfer(client, make_member_key, owner_conn, fake_gateway,
                                                                    monkeypatch):
    """P-9 / data A14 (survived round 1's first mutation pass: the page check also stops it): a care context the
    patient said "no" to is refused when the transfer is PLANNED — its report file is never read or rendered (only
    what may be sent is ever decrypted), and ABDM is told DECLINED."""
    from app.abdm import bundles
    w, order_id, _rep, patient = await linked_order(client, make_member_key, owner_conn, "+919812320991")
    cc = await _cc(owner_conn, order_id)
    r = await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)
    assert r.status_code == 200, r.text
    await _grant(fake_gateway, [cc])
    await drain()
    rendered = []
    real = bundles.render

    async def spy(items):
        rendered.append(len(items))
        return await real(items)
    monkeypatch.setattr(bundles, "render", spy)
    txn = await _hi(fake_gateway)
    await drain()
    assert rendered == [] and _bundles(fake_gateway, txn) == []
    [status] = _notify(fake_gateway)
    assert [s["description"] for s in status["statusResponses"]] == ["NOT_AVAILABLE"]   # review round 2, security M-6
    del w, order_id
