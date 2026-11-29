"""Plan 06 review round 1 — the rest: the lab's readiness view (spec M-9), a replaced link records its own publications
(data M-6), the 0061 downgrade refusal (data M-9), a not-ready lab is neither published nor discovered (P-15, security
I-9 "lab readiness in the gate"), the leak scan (data M-12)."""

from __future__ import annotations

from sqlalchemy import text

from tests.abdm_helpers import abdm_order, drain, move_ledger_due, patient_answers, patient_verifies
from tests.leak_scan import leaked


async def test_a_lab_sees_its_own_abha_readiness(client, make_member_key, owner_conn, fake_gateway):
    """Spec M-9: read-only, in the lab's words; other members are refused."""
    from tests.orders_helpers import key_headers
    from tests.results_helpers import H
    w, _o, _r = await abdm_order(client, make_member_key, owner_conn, "+919812324001")
    await owner_conn.execute(text("UPDATE lab_abdm_profiles SET dpa_signed_on = NULL, dpa_reference = NULL"))
    r = await client.get("/api/v1/lab/abdm/readiness", headers=H(w.near))
    assert r.status_code == 200, r.text
    view = r.json()
    assert (view["abdm_enabled"], view["ready"], view["missing"]) == (True, False, ["NO_DPA"])
    assert "data-processing agreement" in view["explanations"][0] and view["linked_records_served"] is True
    assert (await client.get("/api/v1/lab/abdm/readiness", headers=key_headers(w.clinic))).status_code == 403


async def test_a_replaced_link_records_its_publications_itself(client, make_member_key, owner_conn, fake_gateway):
    """Data M-6: LINK_CARE_CONTEXT met ABDM-1016; its replacement carries the chains it links, so the confirmation
    records the publication — no extra notify needed."""
    phone = "+919812324011"
    _w, order_id, rep = await abdm_order(client, make_member_key, owner_conn, phone)
    await fake_gateway.control.post("/_control/error-next", json={"op": "LINK_CARE_CONTEXT", "http_status": 404,
                                                                  "code": "ABDM-1016"})
    await patient_verifies(client, await patient_answers(client, phone))
    await drain()
    await move_ledger_due(owner_conn)
    await drain()
    assert len(fake_gateway.received("LINK_CARE_CONTEXT")) == 2 and fake_gateway.received("CONTEXT_NOTIFY") == []
    pubs = (await owner_conn.execute(text("SELECT root_report_id::text FROM abha_publications WHERE order_id = :o"),
                                     {"o": order_id})).scalars().all()
    assert pubs == [rep["id"]]


async def test_the_0061_downgrade_is_refused_while_link_codes_exist(client, make_member_key, owner_conn,
                                                                    fake_gateway):
    """Data M-9 (DONT-DO #56/#72): below 0061 a delivered ABDM link code could never be redacted."""
    from app.migration_guard import refusals
    from tests.test_abdm_discovery import _discover, _init, _order
    await _order(client, make_member_key, owner_conn, "+919812324021")
    await _init(fake_gateway, await _discover(fake_gateway))
    found = await owner_conn.run_sync(lambda c: refusals(c, ["0061_abdm_link_otp_secret"]))
    assert found and "link codes" in found[0]


async def test_a_lab_that_is_not_ready_is_neither_published_nor_discovered(client, make_member_key, owner_conn,
                                                                           fake_gateway):
    """P-15 / security I-9 (``OrderGate.ok`` ignoring readiness survived): a suspended lab gets no NEW link and is not
    discoverable — while its already-linked records stay served (P-18, test_abdm_r1_transfer)."""
    from tests.test_abdm_discovery import _discover, _found
    phone = "+919812324031"
    w, _order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' WHERE "
                                  "id = :m"), {"m": w.near.member_id})
    await patient_verifies(client, await patient_answers(client, phone))
    await drain()
    assert fake_gateway.received("GENERATE_LINK_TOKEN") == [] and fake_gateway.received("LINK_CARE_CONTEXT") == []
    assert _found(await _discover(fake_gateway)) == []


def test_the_leak_scan_looks_at_values_not_timestamps_or_ids():
    """Data M-12: the plan-04B webhook test failed about once in 600 runs on a timestamp ``…:13.5xxxxx``."""
    payload = {"occurred_at": "2026-11-29T10:00:13.512345+00:00", "short_ref": "ACBC-0013", "order_id":
               "13a5cbcf-0000-4000-8000-000000000000", "count": 135}
    assert not leaked(payload, "13.5") and not leaked(payload, "CBC")
    assert leaked({"value": 13.5}, "13.5") and leaked({"note": "Hb 13.5 g/dL"}, "13.5")
    assert leaked({"tests": ["CBC"]}, "CBC") and not leaked({"tests": ["CBCX"]}, "CBC")


def test_outgoing_bodies_are_written_down_once():
    """Spec M-7: every outgoing ABDM body is built in app/abdm/shapes.py (Part B corrects ONE module); a key BUILT as
    a dict literal (``"key":``) elsewhere in app/abdm fails this."""
    import re
    from pathlib import Path
    keys = ("phoneNo", "careContextReference", "hiRequest", "statusNotification", "statusResponses", "loginHint",
            "acknowledgement", "authData", "keyMaterial", "dhPublicKey", "communicationMedium", "abhaAddress",
            "hiTypes", "pageNumber", "otpSystem", "ABHANumber", "matchedBy")
    pattern = re.compile(r'"(' + "|".join(keys) + r')"\s*:')
    root = Path(__file__).resolve().parents[1] / "app" / "abdm"
    offenders = {p.name: sorted(set(pattern.findall(p.read_text()))) for p in root.glob("*.py")
                 if p.name != "shapes.py" and pattern.search(p.read_text())}
    assert offenders == {}


async def test_a_publication_tolerates_the_host_clock_running_ahead_of_the_database(client, make_member_key,
                                                                                   owner_conn, fake_gateway):
    """Found by round 1 (a flaky linking failure, then reproduced): an order's ``created_at`` comes from the HOST clock
    (plan 04A), a publication's ``published_at`` from the DATABASE clock (DONT-DO #30). The dev database's clock lags
    the host by about 2 s (NB-020), so a report linked within 2 s of its order was refused by plan 07's trigger
    ("published_at before the order") and the link callback failed. The trigger now allows the same few minutes of
    clock difference below as above; a time far before the order is still refused."""
    from sqlalchemy import func

    from app.db import SessionLocal
    from app.results.abha import record_publication
    from tests.abdm_helpers import abdm_order, patient_answers
    phone = "+919812324041"
    w, order_id, rep = await abdm_order(client, make_member_key, owner_conn, phone)
    await patient_answers(client, phone)
    await owner_conn.execute(text("UPDATE orders SET created_at = now() + interval '2 seconds' WHERE id = :o"),
                             {"o": order_id})
    async with SessionLocal() as db, db.begin():
        assert await record_publication(db, lab_id=w.near.member_id, order_id=order_id, root_report_id=rep["id"],
                                        published_at=func.now())
    # (append-only: no delete) a BEFORE INSERT trigger runs before ON CONFLICT, so the bound is still checked
    import pytest
    from sqlalchemy.exc import DBAPIError
    with pytest.raises(DBAPIError):
        async with SessionLocal() as db, db.begin():
            await record_publication(db, lab_id=w.near.member_id, order_id=order_id, root_report_id=rep["id"],
                                     published_at=func.now() - text("interval '10 minutes'"))
