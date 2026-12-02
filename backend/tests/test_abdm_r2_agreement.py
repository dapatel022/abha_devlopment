"""Plan 06 review round 2 — whose "yes" counts (fix list fix-r2.md Q-1, Q-2; spec minors M-1, M-2).

Q-1 (P-3 reversed; design §8.2 [LAW]): only the patient's OWN act is the patient's agreement — their answer through
the order's link, their own verify route, a link from their own ABHA app, or (SELF / child family orders) the family
app's answer. A clinic or EHR sender's "agree" is the SENDER's statement only (an audit row), never an agreement row.
Q-2: on an adult relative's order, once ANY own-act answer exists, the app's later answer is refused 409
PHONE_HOLDER_DECIDED — one shared set of channels (``policy.OWN_ACT_CHANNELS``) for the block and for the gate.

Each test was written BEFORE its fix and seen to fail on the code before it (round2-red.log)."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.abdm_helpers import (
    abdm_order,
    drain,
    insert_callback,
    linked_order,
    patient_answers,
    patient_verifies,
)
from tests.results_helpers import H


async def _channels(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT channel::text FROM abha_agreements WHERE order_id = :o ORDER BY "
                                          "seq"), {"o": order_id})).scalars().all()


async def _cc_state(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT state::text FROM abdm_care_contexts WHERE order_id = :o"),
                                     {"o": order_id})).scalar_one_or_none()


async def _abha(client, patient):
    r = await client.get("/api/v1/patient/order/abha", headers=patient)
    assert r.status_code == 200, r.text
    return r.json()


async def _clinic_verifies(client, w, order_id, *, agree):
    from tests.orders_helpers import key_headers
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                          headers=key_headers(w.clinic))
    assert r.status_code == 200, r.text
    attempt = r.json()["attempt_id"]
    # Review round 3 (S-2 — changed deliberately): a clinic's or EHR's answer is REFUSED before the code is used; the
    # same code then confirms the ABHA without it (identity only).
    if agree is not None:
        r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/confirm", json={
            "attempt_id": attempt, "otp": "123456", "agree": agree}, headers=key_headers(w.clinic))
        assert r.status_code == 422 and r.json()["detail"]["code"] == "ABHA_DECISION_PATIENT_ONLY", r.text
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/confirm", json={
        "attempt_id": attempt, "otp": "123456"}, headers=key_headers(w.clinic))
    assert r.status_code == 200, r.text
    return r.json()


# ================================================================================================ Q-1
async def test_a_clinics_agree_with_the_code_is_identity_only_and_links_nothing(client, make_member_key, owner_conn,
                                                                                fake_gateway):
    """Q-1: the clinic's verify-confirm with ``agree`` records the IDENTITY (the M1 verification) and the clinic's
    statement (an audit row) — never an agreement row; nothing is linked until the patient answers through the link."""
    phone = "+919812333001"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    out = await _clinic_verifies(client, w, order_id, agree=True)
    await drain()
    methods = (await owner_conn.execute(text("SELECT method::text FROM abha_verifications WHERE order_id = :o"),
                                        {"o": order_id})).scalars().all()
    assert methods == ["M1_ABHA_NUMBER_OTP"]
    assert await _channels(owner_conn, order_id) == []
    assert out["abha"]["decision"] is None
    statement = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'abha.sender_statement_recorded' AND subject_id = :o"),
        {"o": str(order_id)})).scalars().all()
    assert statement == []                    # round 3 (S-2): refused, so not even the statement is recorded
    assert fake_gateway.received("GENERATE_LINK_TOKEN") == [] and fake_gateway.received("LINK_CARE_CONTEXT") == []
    assert await _cc_state(owner_conn, order_id) in (None, "PENDING_TOKEN")
    # The patient's own answer through the link links (the clinic's verification is the identity evidence).
    await patient_answers(client, phone, agree=True)
    await drain()
    assert await _channels(owner_conn, order_id) == ["ORDER_PHONE_LINK"]
    assert await _cc_state(owner_conn, order_id) == "LINKED"


async def test_a_clinics_no_with_the_code_is_never_the_patients_no(client, make_member_key, owner_conn,
                                                                   fake_gateway):
    """Q-1, the other answer: a clinic's "no" is its statement too — it neither grants nor withdraws."""
    phone = "+919812333002"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    out = await _clinic_verifies(client, w, order_id, agree=False)
    assert await _channels(owner_conn, order_id) == []
    assert out["abha"]["decision"] is None


def test_the_gate_never_counts_a_clinic_channel():
    """Q-1: an older CLINIC row (round 1 wrote them) is never the patient's agreement, on any order kind."""
    from app.abdm import policy
    from app.results.models import AbhaDecision
    for family, adult in ((False, False), (True, False), (True, True)):
        counting = policy.counting_channels(family=family, adult_relative=adult)
        assert "CLINIC" not in counting
        assert not policy.order_allows(AbhaDecision.AGREED, "CLINIC", counting=counting, adult_relative=adult,
                                       gate="link")
        assert not policy.sms_allowed_for(AbhaDecision.AGREED, "CLINIC", counting=counting, adult_relative=adult)
        assert policy.order_allows(AbhaDecision.AGREED, "ORDER_PHONE_LINK", counting=counting, adult_relative=adult,
                                   gate="link")
    assert policy.order_allows(AbhaDecision.AGREED, "FAMILY_APP", adult_relative=False, gate="link",
                               counting=policy.counting_channels(family=True, adult_relative=False))
    assert not policy.order_allows(AbhaDecision.AGREED, "FAMILY_APP", adult_relative=False, gate="link",
                                   counting=policy.counting_channels(family=False, adult_relative=False))
    assert not policy.order_allows(AbhaDecision.AGREED, "FAMILY_APP", adult_relative=True, gate="link",
                                   counting=policy.counting_channels(family=True, adult_relative=True))


async def test_the_database_refuses_a_new_clinic_agreement(client, make_member_key, owner_conn, fake_gateway,
                                                           db_session):
    """Q-1 in the database: the service role can no longer write a CLINIC agreement row."""
    phone = "+919812333003"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    await _clinic_verifies(client, w, order_id, agree=None)
    vid = (await owner_conn.execute(text("SELECT id FROM abha_verifications WHERE order_id = :o"),
                                    {"o": order_id})).scalar_one()
    nested = await db_session.begin_nested()
    with pytest.raises(DBAPIError) as refused:
        await db_session.execute(text(
            "INSERT INTO abha_agreements (order_id, decision, channel, abha_verification_id, question_version) "
            "VALUES (:o, 'AGREED', 'CLINIC', :v, 'ABHA_Q1')"), {"o": order_id, "v": vid})
    await nested.rollback()
    assert "patient's agreement" in str(refused.value)


async def test_every_agreement_row_records_the_question_it_answered(client, make_member_key, owner_conn,
                                                                    fake_gateway):
    """Q-1: the question wording (its version) is stored with every agreement row, and maps to the text shown."""
    from app.results.abha import QUESTION, QUESTIONS
    phone = "+919812333004"
    _w, order_id, _rep, patient = await linked_order(client, make_member_key, owner_conn, phone)
    await patient_verifies(client, patient, agree=True)            # the ABHA holder's own answer too
    rows = (await owner_conn.execute(text("SELECT channel::text, question_version FROM abha_agreements WHERE "
                                          "order_id = :o ORDER BY seq"), {"o": order_id})).all()
    assert [tuple(r) for r in rows] == [("ORDER_PHONE_LINK", "ABHA_Q1"), ("ABHA_HOLDER_OTP", "ABHA_Q1")]
    assert QUESTIONS["ABHA_Q1"] == QUESTION
    assert (await _abha(client, patient))["question"] == QUESTION


async def test_an_agreement_row_without_its_question_is_refused(client, make_member_key, owner_conn, fake_gateway,
                                                                db_session):
    phone = "+919812333005"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone)
    row = (await owner_conn.execute(text("SELECT patient_link_id, patient_session_id FROM abha_agreements WHERE "
                                         "order_id = :o"), {"o": order_id})).one()
    for version in (None, "SOMETHING_ELSE", "ABDM_PHR_LINK_1"):
        nested = await db_session.begin_nested()
        with pytest.raises(DBAPIError):
            await db_session.execute(text(
                "INSERT INTO abha_agreements (order_id, decision, channel, patient_link_id, patient_session_id, "
                "question_version) VALUES (:o, 'AGREED', 'ORDER_PHONE_LINK', :l, :s, :q)"),
                {"o": order_id, "l": row[0], "s": row[1], "q": version})
        await nested.rollback()
    del patient


# ================================================================================================ Q-2
async def _relative(client, make_member_key, owner_conn, phone):
    from tests.test_abdm_r1_publish import _adult_relative_order
    return await _adult_relative_order(client, make_member_key, owner_conn, phone)


async def _app_answers(client, w, order_id, agree):
    from tests.family_helpers import fam_headers
    return await client.post(f"/api/v1/orders/{order_id}/abha", json={"agree": agree}, headers=fam_headers(w.app))


@pytest.mark.parametrize("agree", [False, True])
async def test_the_app_never_overturns_a_relatives_own_yes_with_the_abha_code(client, make_member_key, owner_conn,
                                                                              fake_gateway, agree):
    """Q-2 / spec I-1 (the reviewer's probe): the relative's own yes through their verify route (ABHA_HOLDER_OTP)
    links; the app's later answer — even a redundant yes — is refused and changes nothing."""
    from tests.test_patient_links import open_order
    phone = "+919812333011" if agree else "+919812333012"
    w, order_id = await _relative(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    await patient_verifies(client, patient, agree=True)
    await drain()
    assert await _cc_state(owner_conn, order_id) == "LINKED"
    before = await _abha(client, patient)
    assert before["publish_status"] == "ADDED"
    r = await _app_answers(client, w, order_id, agree)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PHONE_HOLDER_DECIDED", r.text
    assert await _channels(owner_conn, order_id) == ["FAMILY_APP", "ABHA_HOLDER_OTP"]
    after = await _abha(client, patient)
    assert (after["publish_status"], after["message"], after["decision"]) == (
        before["publish_status"], before["message"], before["decision"])


async def test_the_app_never_overturns_a_relatives_own_yes_through_the_order_link(client, make_member_key,
                                                                                  owner_conn, fake_gateway):
    """Q-2, the plan-05 channel (ORDER_PHONE_LINK) through the same shared set."""
    phone = "+919812333013"
    w, order_id = await _relative(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone, agree=True)
    before = await _abha(client, patient)
    r = await _app_answers(client, w, order_id, False)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PHONE_HOLDER_DECIDED", r.text
    assert await _channels(owner_conn, order_id) == ["FAMILY_APP", "ORDER_PHONE_LINK"]
    assert (await _abha(client, patient))["message"] == before["message"]


async def test_the_app_never_overturns_a_relatives_own_link_from_their_abha_app(client, make_member_key, owner_conn,
                                                                                fake_gateway):
    """Q-2, the third own-act channel (ABDM_PHR_LINK) — written directly: on an adult relative's order discovery
    records it only after an earlier holder answer, which would already block the app."""
    phone = "+919812333014"
    w, order_id = await _relative(client, make_member_key, owner_conn, phone)
    cb = await insert_callback(owner_conn, kind="LINK_CONFIRM", status="DONE")
    await owner_conn.execute(text(
        "INSERT INTO abha_agreements (order_id, decision, channel, callback_id, question_version) VALUES "
        "(:o, 'AGREED', 'ABDM_PHR_LINK', :c, 'ABDM_PHR_LINK_1')"), {"o": order_id, "c": cb})
    r = await _app_answers(client, w, order_id, False)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PHONE_HOLDER_DECIDED", r.text
    assert await _channels(owner_conn, order_id) == ["FAMILY_APP", "ABDM_PHR_LINK"]


def test_one_set_of_own_act_channels_for_the_block_and_the_gate():
    """Q-2: the block in results/abha.py and the gate read the SAME set (a widening in one place reaches both)."""
    import inspect

    from app.abdm import policy
    from app.results import abha
    assert frozenset({"ORDER_PHONE_LINK", "ABHA_HOLDER_OTP", "ABDM_PHR_LINK"}) == policy.OWN_ACT_CHANNELS
    assert policy.counting_channels(family=True, adult_relative=True) == policy.OWN_ACT_CHANNELS
    assert "OWN_ACT_CHANNELS" in inspect.getsource(abha._record)
    assert "ORDER_PHONE_LINK" not in inspect.getsource(abha._record)


# ================================================================================================ spec M-1, M-2
async def test_an_adult_relative_who_has_not_answered_is_told_only_they_decide(client, make_member_key, owner_conn,
                                                                               fake_gateway):
    """Spec M-1: before verifying, the relative never reads "Thank you", and never sees the app's answer as theirs."""
    from tests.test_patient_links import open_order
    phone = "+919812333021"
    _w, _order_id = await _relative(client, make_member_key, owner_conn, phone)
    patient = await open_order(client, phone)
    view = await _abha(client, patient)
    assert view["decision"] is None
    assert view["publish_status"] == "WAITING_FOR_YOUR_ANSWER"
    assert "Thank you" not in view["message"] and "Only you" in view["message"]


async def test_a_withdrawal_never_promises_a_new_report(client, make_member_key, owner_conn, fake_gateway):
    """Spec M-2: WITHDRAWN_BY_LAB says what happens IF the lab sends a new report."""
    w, order_id, rep, patient = await linked_order(client, make_member_key, owner_conn, "+919812333031")
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{rep['id']}/withdraw",
                          json={"reason": "WRONG_PATIENT"}, headers=H(w.near))
    assert r.status_code == 200, r.text
    view = await _abha(client, patient)
    assert view["publish_status"] == "WITHDRAWN_BY_LAB"
    assert "If the lab sends a new report" in view["message"]
    assert "A new report from the lab will be added" not in view["message"]
