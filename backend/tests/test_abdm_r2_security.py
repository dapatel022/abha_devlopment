"""Plan 06 review round 2 — the automated security review of the round-2 commits (coordinator rulings Q-16..Q-19).

- Q-16: a verified callback token is bound to WHAT it was used for — the callback kind (its path), the facility headers
  (X-HIP-ID / X-HIU-ID / X-CM-ID), the REQUEST-ID and the body's digest. Any reuse with another tuple is
  TOKEN_REPLAYED; an identical re-delivery is accepted once and deduplicated.
- Q-17: a lab's readiness view never says whether ANOTHER approved lab holds an HFR id (a cross-tenant oracle): a held
  id reads "pending the operator's review" whatever the conflict; only the lab's OWN released id (its own audit row) is
  explained. The operator's view shows the conflict.
- Q-18: every artefact field we store or act on comes from the SIGNED consent detail; the signature verifies only when
  the signed detail names the notification's consentId; a signed detail reused under another consentId is refused.
- Q-19: a patient naming their OWN ABHA on an order sent without one binds only with the STRICT name rule, the ABHA's
  year of birth equal to the order's birth date — or, on an order with no birth date, ABDM's verified mobile equal to
  the order's phone (else 409 ABHA_SELF_LINK_NEEDS_DOB).

Each test was written BEFORE its fix and run on the code before it (round2-red.log)."""

from __future__ import annotations

import copy
import json
import uuid
from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import text

from tests.abdm_helpers import HFR_A, HFR_B, abdm_order, drain
from tests.test_abdm_discovery import BORN
from tests.test_abdm_r1_callbacks import CONSENT_PATH
from tests.test_abdm_r1_callbacks import _lab as lab
from tests.test_abdm_r1_transfer import _bundles, _grant, _hi, _linked
from tests.test_patient_links import open_order

HI_PATH = "/api/v3/hip/health-information/request"
OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:test"}  # noqa: E731


async def _send(fake, path: str, body: dict, *, token: str, request_id: str, hip: str = HFR_A, cm: str = "sbx",
                hiu: str | None = None) -> int:
    from app.abdm.headers import format_timestamp
    headers = {"REQUEST-ID": request_id, "TIMESTAMP": format_timestamp(datetime.now(timezone.utc)), "X-CM-ID": cm,
               "X-HIP-ID": hip, "Content-Type": "application/json", "Authorization": "Bearer " + token}
    if hiu is not None:
        headers["X-HIU-ID"] = hiu
    transport = httpx.ASGITransport(app=fake.our_app, client=("203.0.113.7", 4321))
    async with httpx.AsyncClient(transport=transport, base_url="http://ours.test") as c:
        r = await c.post("/abdm" + path, content=json.dumps(body).encode(), headers=headers)
    return r.status_code


async def _rows(owner_conn):
    return [tuple(r) for r in (await owner_conn.execute(text(
        "SELECT kind::text, facility_header, status::text, drop_reason::text FROM abdm_callbacks "
        "ORDER BY received_at, id"))).all()]


# ================================================================================================ Q-16
@pytest.mark.parametrize("change", ["kind", "facility", "cm", "hiu", "request_id"])
async def test_q16_a_token_reused_for_anything_else_is_a_replay(fake_gateway, make_member_key, owner_conn, change):
    """Q-16: the same token and the same body, with ONE thing changed — the callback kind (path), the facility header,
    the X-CM-ID, an added X-HIU-ID, or the REQUEST-ID — is dropped TOKEN_REPLAYED (metadata only), never processed."""
    await lab(make_member_key, owner_conn)
    await lab(make_member_key, owner_conn, hfr=HFR_B, name="R2 Second Callback Lab – TEST ONLY")
    token = fake_gateway.state.callback_token()
    body = {"notification": {"status": "REVOKED", "consentId": f"q16-{change}"}}
    rid = str(uuid.uuid4())
    assert await _send(fake_gateway, CONSENT_PATH, body, token=token, request_id=rid) == 202
    second = {"kind": dict(path=HI_PATH), "facility": dict(hip=HFR_B), "cm": dict(cm="sbx2"),
              "hiu": dict(hiu="FAKE-HIU-1"), "request_id": dict(request_id=str(uuid.uuid4()))}[change]
    args = {"path": CONSENT_PATH, "request_id": rid} | second
    assert await _send(fake_gateway, args.pop("path"), body, token=token, **args) == 202
    rows = await _rows(owner_conn)
    assert rows[0] == ("CONSENT_HIP_NOTIFY", HFR_A, "PENDING", None)
    assert rows[1:] == [(("HI_REQUEST" if change == "kind" else "CONSENT_HIP_NOTIFY"),
                         HFR_B if change == "facility" else HFR_A, "DROPPED", "TOKEN_REPLAYED")], rows


async def test_q16_an_identical_redelivery_is_accepted_once(fake_gateway, make_member_key, owner_conn):
    """Q-16: ABDM re-delivering the same callback (token, kind, headers, request id and body all equal) is accepted
    once and deduplicated — no drop row, no second row."""
    await lab(make_member_key, owner_conn)
    token = fake_gateway.state.callback_token()
    body = {"notification": {"status": "REVOKED", "consentId": "q16-same"}}
    rid = str(uuid.uuid4())
    for _ in range(3):
        assert await _send(fake_gateway, CONSENT_PATH, body, token=token, request_id=rid) == 202
    assert await _rows(owner_conn) == [("CONSENT_HIP_NOTIFY", HFR_A, "PENDING", None)]


# ================================================================================================ Q-17
async def _two_labs_holding_ids(make_member_key, owner_conn):
    from tests.abdm_helpers import lab_with_hfr
    from tests.catalogue_helpers import receivable_lab
    holder = await receivable_lab(make_member_key, owner_conn, "Q17 Holder Lab – TEST ONLY")
    await lab_with_hfr(owner_conn, holder.member_id, "IN2917777771")
    taken = await receivable_lab(make_member_key, owner_conn, "Q17 Taken Lab – TEST ONLY")
    free = await receivable_lab(make_member_key, owner_conn, "Q17 Free Lab – TEST ONLY")
    for member, held in ((taken, "IN2917777771"), (free, "IN2917777772")):
        await owner_conn.execute(text("UPDATE members SET pending_changes = jsonb_build_object('hfr_id', "
                                      "CAST(:h AS text)) WHERE id = :m"), {"h": held, "m": member.member_id})
    return holder, taken, free


async def test_q17_a_lab_cannot_learn_that_another_lab_holds_an_hfr_id(client, make_member_key, owner_conn,
                                                                       fake_gateway):
    """Q-17: a lab holding another approved lab's HFR id and a lab holding a free one under review get the SAME
    answer — shape and text — "pending the operator's review"."""
    from tests.results_helpers import H
    _holder, taken, free = await _two_labs_holding_ids(make_member_key, owner_conn)
    a = await client.get("/api/v1/lab/abdm/readiness", headers=H(taken))
    b = await client.get("/api/v1/lab/abdm/readiness", headers=H(free))
    assert a.status_code == 200 and b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    assert "hfr_id_in_use" not in a.json() and a.json()["hfr_id_held_for_review"] is True
    joined = " ".join(a.json()["explanations"])
    assert "operator" in joined and "review" in joined and "another lab" not in joined


async def test_q17_the_operator_sees_the_conflict(client, make_member_key, owner_conn, fake_gateway, operator_key):
    """Q-17: the conflict (which id, which lab holds it) is on the operator's view only."""
    holder, taken, free = await _two_labs_holding_ids(make_member_key, owner_conn)
    r = await client.get("/api/v1/admin/abdm/labs", headers=OP(operator_key))
    assert r.status_code == 200, r.text
    by_id = {item["member_id"]: item for item in r.json()["items"]}
    assert by_id[str(taken.member_id)]["hfr_id_conflict"] == {"hfr_id": "IN2917777771",
                                                               "held_by": str(holder.member_id)}
    assert by_id[str(free.member_id)]["hfr_id_conflict"] is None


async def test_q17_a_lab_is_told_when_its_own_id_was_released(client, make_member_key, owner_conn, fake_gateway):
    """Q-17: the lab's OWN released id (its own audit row) is explained: contact the operator, do not send it again."""
    from tests.catalogue_helpers import receivable_lab
    from tests.results_helpers import H
    released = await receivable_lab(make_member_key, owner_conn, "Q17 Released Lab – TEST ONLY")
    await owner_conn.execute(text(
        "INSERT INTO audit_events (actor_type, actor_user_id, action, subject_type, subject_id, member_id, detail) "
        "VALUES ('SYSTEM', 'migration:0065', 'member.hfr_id_released', 'member', :s, :m, '{}'::jsonb)"),
        {"s": str(released.member_id), "m": released.member_id})
    body = (await client.get("/api/v1/lab/abdm/readiness", headers=H(released))).json()
    assert body["hfr_id_released"] is True
    joined = " ".join(body["explanations"])
    assert "operator" in joined and "Send it in your profile" not in joined


# ================================================================================================ Q-18
async def _refused_or_unknown(owner_conn, txn) -> bool:
    """A request on an artefact we do not hold has no transfer row (ABDM is answered with an error); one on an
    unverified artefact is REFUSED. Either way nothing is pushed."""
    row = (await owner_conn.execute(text("SELECT status::text FROM abdm_hi_transfers WHERE transaction_id = :t"),
                                    {"t": txn})).scalar_one_or_none()
    return row in (None, "REFUSED")


async def test_q18_an_outer_consent_id_that_differs_from_the_signed_one_serves_nothing(client, make_member_key,
                                                                                       owner_conn, fake_gateway):
    """Q-18: the envelope names consent "q18-outer" but the signed detail names "q18-signed" → not verified; a request
    under either id is refused and nothing is pushed."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812337101")
    await _grant(fake_gateway, [cc], consent_id="q18-signed", outer_consent_id="q18-outer")
    await drain()
    rows = [tuple(r) for r in (await owner_conn.execute(text(
        "SELECT consent_id, signature_verified FROM abdm_consent_artefacts WHERE consent_id IN ('q18-signed', "
        "'q18-outer')"))).all()]
    assert rows == [("q18-signed", False)], rows          # stored under the SIGNED id, unverified
    for consent in ("q18-outer", "q18-signed"):
        txn = await _hi(fake_gateway, consent)
        await drain()
        assert _bundles(fake_gateway, txn) == [], consent
        assert await _refused_or_unknown(owner_conn, txn), consent


async def test_q18_a_signed_detail_reused_under_a_new_consent_id_is_refused(client, make_member_key, owner_conn,
                                                                             fake_gateway):
    """Q-18: a genuinely signed GRANTED is re-posted with a NEW envelope consentId (the signed detail untouched) → the
    copy serves nothing; the original stays as it was."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812337111")
    await _grant(fake_gateway, [cc], consent_id="q18-orig")
    await drain()
    sent = [b for path, _h, b, _s in fake_gateway.state.callbacks_sent if path.endswith("/consent/request/hip/notify")]
    copy_body = copy.deepcopy(sent[-1])
    copy_body["notification"]["consentId"] = "q18-copy"
    r = await fake_gateway.control.post("/_control/callback", json={"kind": "CONSENT_HIP_NOTIFY", "body": copy_body,
                                                                     "hip": HFR_A})
    assert r.status_code == 200 and r.json()["status"] == 202
    await drain()
    txn = await _hi(fake_gateway, "q18-copy")
    await drain()
    assert _bundles(fake_gateway, txn) == []
    assert await _refused_or_unknown(owner_conn, txn)
    verified = (await owner_conn.execute(text(
        "SELECT consent_id, signature_verified FROM abdm_consent_artefacts WHERE consent_id IN ('q18-orig', "
        "'q18-copy') ORDER BY consent_id"))).all()
    assert [tuple(v) for v in verified if v[1]] == [("q18-orig", True)]


async def test_q18_only_the_signed_care_contexts_are_used(client, make_member_key, owner_conn, fake_gateway):
    """Q-18: an envelope that lists an extra care context beside the signed detail → only the signed list is stored and
    served."""
    _w, _o, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812337121")
    _w2, _o2, _rep2, cc2 = await _linked(client, make_member_key, owner_conn, "+919812337122", hip="LabB NET",
                                         hfr=HFR_B)
    await _grant(fake_gateway, [cc], consent_id="q18-ccs", outer_care_contexts=[
        {"reference": c["reference"], "patient_reference": c["patient_reference"]} for c in (cc, cc2)])
    await drain()
    stored = (await owner_conn.execute(text(
        "SELECT care_contexts FROM abdm_consent_artefacts WHERE consent_id = 'q18-ccs'"))).scalar_one()
    assert [c["care_context_reference"] for c in stored] == [cc["reference"]]
    txn = await _hi(fake_gateway, "q18-ccs")
    await drain()
    assert len(_bundles(fake_gateway, txn)) == 1


# ================================================================================================ Q-19
async def _self_name(client, make_member_key, owner_conn, fake_gateway, phone, *, profile=None, patient_over=BORN):
    order = await abdm_order(client, make_member_key, owner_conn, phone, number=None, address=None,
                             patient_over=patient_over)
    if profile:
        await fake_gateway.control.post("/_control/profile", json=profile)
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/abha/verify/start",
                          json={"method": "ABHA_NUMBER", "abha_number": "91-2345-6789-0123"}, headers=patient)
    assert r.status_code == 200, r.text
    r = await client.post("/api/v1/patient/order/abha/verify/confirm",
                          json={"attempt_id": r.json()["attempt_id"], "otp": "123456"}, headers=patient)
    bound = (await owner_conn.execute(text("SELECT count(*) FROM abha_verifications WHERE order_id = :o"),
                                      {"o": order[1]})).scalar_one()
    return r, bound


@pytest.mark.parametrize("names", [{"firstName": "Test", "lastName": "Meena"},                    # reordered
                                   {"firstName": "Meena", "middleName": "Kumari", "lastName": "Test"}])  # extra word
async def test_q19_the_strict_name_rule_applies_to_a_self_named_abha(client, make_member_key, owner_conn,
                                                                     fake_gateway, names):
    """Q-19.1: no order number backs the relaxed rule — reordered or extra name words are refused."""
    phone = "+919812337201" if "middleName" in names else "+919812337202"
    r, bound = await _self_name(client, make_member_key, owner_conn, fake_gateway, phone,
                                profile={"middleName": "", **names})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_PERSON_MISMATCH", r.text   # round 3 (S-1)
    assert bound == 0


@pytest.mark.parametrize("year", ["1985", "", None, "nineteen"])
async def test_q19_the_year_of_birth_must_equal_the_orders(client, make_member_key, owner_conn, fake_gateway, year):
    """Q-19.2: the right name with the wrong year, or no / an unreadable year → refused."""
    phone = {"1985": "+919812337211", "": "+919812337212", None: "+919812337213", "nineteen": "+919812337214"}[year]
    r, bound = await _self_name(client, make_member_key, owner_conn, fake_gateway, phone,
                                profile={"yearOfBirth": year})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_PERSON_MISMATCH", r.text   # round 3 (S-1)
    assert bound == 0


async def test_q19_no_birth_date_and_another_mobile_is_refused(client, make_member_key, owner_conn, fake_gateway):
    """Q-19.3: an order with only an age, and ABDM's verified mobile is not the order's phone → 409
    ABHA_SELF_LINK_NEEDS_DOB; review round 3 (S-3 — changed deliberately): the patient is told to ask the clinic or app
    to add their ABHA to the order (no route adds a date of birth)."""
    r, bound = await _self_name(client, make_member_key, owner_conn, fake_gateway, "+919812337221",
                                profile={"mobile": "9812399999"}, patient_over=None)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_SELF_LINK_NEEDS_DOB", r.text
    message = r.json()["detail"]["message"]
    assert "add your ABHA number or address to this order" in message and "clinic or app" in message
    assert bound == 0


async def test_q19_no_birth_date_and_the_orders_own_mobile_binds(client, make_member_key, owner_conn, fake_gateway):
    """Q-19.3: an order with only an age, and ABDM's verified mobile IS the order's phone → bound."""
    r, bound = await _self_name(client, make_member_key, owner_conn, fake_gateway, "+919812337231",
                                profile={"mobile": "9812337231"}, patient_over=None)
    assert r.status_code == 200, r.text
    assert bound == 1


async def test_q19_the_normal_case_binds(client, make_member_key, owner_conn, fake_gateway):
    """Q-19: the order's patient's own ABHA (same name, gender, year of birth) → bound."""
    r, bound = await _self_name(client, make_member_key, owner_conn, fake_gateway, "+919812337241")
    assert r.status_code == 200, r.text
    assert bound == 1
