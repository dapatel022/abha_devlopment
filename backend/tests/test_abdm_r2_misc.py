"""Plan 06 review round 2 — equivalence claims proven by tests, and the lab's readiness texts (fix list Q-11 — the data
reviewer's E1, E2, E3, made permanent: R1-45 called G02 / S-binding_address_ignored, R-T06 and P03 "equivalent", and
each changes what a patient or an HIU sees; spec minor M-3).

Each test passes on the code and fails with its mutant applied (round2-red.log)."""

from __future__ import annotations

from sqlalchemy import text

from tests.abdm_helpers import ABHA_NUMBER, HFR_A, drain, linked_order
from tests.test_abdm_consent_transfer import _cc, _grant, _hi, _transfer


def _log(*_a, **_k):
    return None


async def test_e1_binding_address_rule_reached_when_the_new_address_has_a_token(client, make_member_key, owner_conn,
                                                                               fake_gateway):
    """G02 / S-binding_address_ignored. Order 1 LINKED to address A; the patient's ABHA profile now names B and order 1
    is re-verified (binding B). Order 2 of the same patient at the SAME lab is linked to B — so a link token for
    (lab, B) now exists. A correction of order 1 must NOT be announced (CONTEXT_NOTIFY to B naming A's care context)."""
    from tests.abdm_helpers import patient_answers, patient_verifies
    from tests.orders_helpers import body, key_headers, place
    from tests.results_helpers import H, add_report, correct
    p1, p2 = "+919812399501", "+919812399502"
    w, order1, rep1, patient1 = await linked_order(client, make_member_key, owner_conn, p1, address=None)
    cc1 = (await owner_conn.execute(text("SELECT reference FROM abdm_care_contexts WHERE order_id = :o"),
                                    {"o": order1})).scalar_one()
    await fake_gateway.control.post("/_control/profile", json={"preferredAbhaAddress": "meena.other@sbx"})
    await patient_verifies(client, patient1)
    await drain()
    o2 = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near, phone=p2,
                                                         abha_number=ABHA_NUMBER))
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{o2['id']}/{step}", headers=H(w.near))).status_code == 200
    await add_report(client, H(w.near), o2["id"], ["CBC", "HBA1C", "LIPID"])
    patient2 = await patient_answers(client, p2)
    await patient_verifies(client, patient2)
    await drain()
    state2 = (await owner_conn.execute(text("SELECT state::text FROM abdm_care_contexts WHERE order_id = :o"),
                                       {"o": o2["id"]})).scalar_one()
    tokens_b = (await owner_conn.execute(text("SELECT count(*) FROM abdm_link_tokens WHERE lab_member_id = :l"),
                                         {"l": w.near.member_id})).scalar_one()

    def notifies_for_cc1():
        return [r for r in fake_gateway.received("CONTEXT_NOTIFY") if cc1 in str(r.body)]
    before = len(notifies_for_cc1())
    await correct(client, H(w.near), order1, rep1["id"], tests=["CBC", "HBA1C", "LIPID"])
    await drain()
    after = notifies_for_cc1()
    _log(f"\nE1 order 2 {state2}; link tokens at the lab {tokens_b}; CONTEXT_NOTIFY naming order 1's care context: "
          f"before {before}, after the correction {len(after)}; addressed to: "
          f"{[str(r.body)[str(r.body).find('@') - 12:str(r.body).find('@') + 4] for r in after]}")
    assert state2 == "LINKED" and len(after) == before


async def test_e2_a_revoke_cancels_a_transfer_that_is_pushing(client, make_member_key, owner_conn, fake_gateway):
    """R-T06. A REVOKED notice processed while the transfer is PUSHING (claimed by a worker that is mid-push, or died):
    the original code finishes it FAILED at once in the notice's transaction, every care context ERRORED
    CONSENT_REVOKED, one HI_NOTIFY queued — the HIU is told at once."""
    from app.abdm import inbox, transfer
    _w, order_id, _rep, _p = await linked_order(client, make_member_key, owner_conn, "+919812399511")
    cc = await _cc(owner_conn, order_id)
    await _grant(fake_gateway, [cc], "consent-e2")
    await drain()
    txn = await _hi(fake_gateway, "consent-e2")
    await inbox.run_once()
    claimed = await transfer._claim()
    assert claimed is not None
    await fake_gateway.control.post("/_control/consent/revoke", json={"consent_id": "consent-e2", "hip_id": HFR_A})
    await inbox.run_once()
    t = await _transfer(owner_conn, txn)
    notify_rows = (await owner_conn.execute(text("SELECT count(*) FROM abdm_requests WHERE op = 'HI_NOTIFY'"))
                   ).scalar_one()
    _log(f"\nE2 right after the revoke: transfer {t['status']}, HI_NOTIFY rows {notify_rows}")
    assert t["status"] == "FAILED" and notify_rows == 1


async def test_e3_a_withdrawal_while_the_link_is_in_flight(client, make_member_key, owner_conn, fake_gateway):
    """P03. The lab withdraws the only report (WRONG_PATIENT) while LINK_CARE_CONTEXT is in flight. When ABDM's
    on-carecontext arrives, the original code records the link (the care context is LINKED at ABDM) and skips the
    publication of the withdrawn root; the callback is DONE."""
    from tests.abdm_helpers import abdm_order, ledger, patient_answers, patient_verifies
    from tests.results_helpers import H
    phone = "+919812399521"
    w, order_id, rep = await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone)
    await fake_gateway.control.post("/_control/chaos", json={"hold": True})
    await patient_verifies(client, patient)
    await drain()                                              # token request sent, its answer held
    await fake_gateway.control.post("/_control/release")
    await fake_gateway.control.post("/_control/chaos", json={"hold": True})
    await drain()                                              # token stored → link sent, its answer held
    links = await ledger(owner_conn, "LINK_CARE_CONTEXT")
    assert links and links[-1]["status"] == "ACCEPTED", [r["status"] for r in links]
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{rep['id']}/withdraw",
                          json={"reason": "WRONG_PATIENT"}, headers=H(w.near))
    assert r.status_code == 200, r.text
    await fake_gateway.control.post("/_control/release")
    await drain()
    state = (await owner_conn.execute(text("SELECT state::text FROM abdm_care_contexts WHERE order_id = :o"),
                                      {"o": order_id})).scalar_one()
    cb = (await owner_conn.execute(text("SELECT status::text, last_error FROM abdm_callbacks WHERE kind = "
                                        "'ON_CARECONTEXT'"))).all()
    pubs = (await owner_conn.execute(text("SELECT count(*) FROM abha_publications WHERE order_id = :o"),
                                     {"o": order_id})).scalar_one()
    _log(f"\nE3 care context {state}; on-carecontext callbacks {cb}; publications {pubs}")
    assert state == "LINKED" and [c[0] for c in cb] == ["DONE"] and pubs == 0


# ================================================================================================ spec M-3
async def test_the_lab_is_told_who_links_the_bridge(client, make_member_key, owner_conn, fake_gateway):
    """Spec M-3: BRIDGE_NOT_LINKED names the next step and who takes it (the lab's HFR facility manager)."""
    from app.abdm.router_lab import EXPLAIN
    assert "facility manager" in EXPLAIN["BRIDGE_NOT_LINKED"] and "HFR" in EXPLAIN["BRIDGE_NOT_LINKED"]


async def test_a_lab_whose_hfr_id_is_held_is_never_told_to_send_it_again(client, make_member_key, owner_conn,
                                                                         fake_gateway):
    """Spec M-3 (as corrected by Q-17): a lab whose held HFR id is another approved lab's is told the id is pending
    the operator's review — never "send it in your profile" again (a loop), and never that another lab holds it."""
    from tests.abdm_helpers import lab_with_hfr
    from tests.catalogue_helpers import receivable_lab
    from tests.results_helpers import H
    holder = await receivable_lab(make_member_key, owner_conn, "Holder Lab – TEST ONLY")
    await lab_with_hfr(owner_conn, holder.member_id, "IN2918888888")
    lab = await receivable_lab(make_member_key, owner_conn, "Second Lab – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET pending_changes = '{\"hfr_id\": \"IN2918888888\"}'::jsonb WHERE "
                                  "id = :m"), {"m": lab.member_id})
    r = await client.get("/api/v1/lab/abdm/readiness", headers=H(lab))
    assert r.status_code == 200, r.text
    body = r.json()
    assert "NO_HFR_ID" in body["missing"] and body["hfr_id_held_for_review"] is True and "hfr_id_in_use" not in body
    joined = " ".join(body["explanations"])
    assert "operator" in joined and "Send it in your profile" not in joined


def test_the_conclusion_is_described_as_it_is():
    """Spec M-3: the conclusion MAY reach the patient's ABHA app — only in a single-test structured record."""
    from app.results.schemas import ReportIn
    description = ReportIn.model_fields["conclusion"].description
    assert "MAY REACH" in description and "one test" in description
