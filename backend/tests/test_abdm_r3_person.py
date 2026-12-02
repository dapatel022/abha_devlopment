"""Plan 06 review round 3 — WHOSE ABHA a report lands in (fix list S-1, T-1, S-3; security M-1; the identity survivors of
T-4: patient_rebinds_bound, c13_off, same_word_prefix, no_answer_counts_for_relative).

- S-1: every ABHA check that BINDS an order compares ABDM's verified profile with the order's patient — gender (skipped
  when the order says OTHER), year of birth (equal to the birth date's; with only an age, within one year of the year
  the age implies), name (the relaxed rule only when ABDM verified the order's own ABHA number; otherwise strict). A
  mismatch is 409 ``ABHA_PERSON_MISMATCH`` and binds nothing. A binding that linked nothing yet is replaced by the
  sender's PATCH (the old binding released, audited); after linking the operator marks it WRONG_PATIENT
  (``POST /api/v1/admin/abdm/orders/{id}/wrong-abha``, a reason code, audited) — never served again, queued transfers
  cancelled, the order's ABHA free again.
- T-1: a patient naming their OWN ABHA binds only a KYC-backed one (the ABHA-number route, or ABDM's kycVerified=true).
- S-3: every ABHA text names a step that exists (a static map checked against the app's routes, and the steps followed
  through the API).
- Security M-1: the order's ABHA is re-read under the order lock when the verification is recorded (409 ABHA_CHANGED).

Each test was written BEFORE its fix and run on the code before it (round3-red.log). State is produced through the
real routes — never by setting a column by hand (DONT-DO, round-3 lesson)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from tests.abdm_helpers import ABHA_ADDRESS, ABHA_NUMBER, abdm_order, drain, patient_answers, patient_verifies
from tests.test_abdm_discovery import BORN
from tests.test_patient_links import open_order

OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:test"}  # noqa: E731
OTHER_NUMBER = "91-1111-2222-3333"
#: The account holder / son: ABDM's verified details are another person's (a man born 1960).
RAVI = {"ABHANumber": ABHA_NUMBER, "preferredAbhaAddress": "ravi.holder@sbx", "firstName": "Ravi", "middleName": "",
        "lastName": "Holder", "gender": "M", "yearOfBirth": "1960", "mobile": "9800000001", "kycVerified": True}


def _idem():
    return {"Idempotency-Key": f"r3-{uuid.uuid4()}"}


def _india_year() -> int:
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).year


async def _profile(fake, **values):
    await fake.control.post("/_control/profile", json=values)


async def _bindings(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT count(*) FROM abha_verifications WHERE order_id = :o"),
                                     {"o": order_id})).scalar_one()


async def _cc_states(owner_conn, order_id):
    return (await owner_conn.execute(text("SELECT state::text FROM abdm_care_contexts WHERE order_id = :o ORDER BY "
                                          "created_at"), {"o": order_id})).scalars().all()


async def _patient_m1(client, patient, *, method="ABHA_NUMBER", supplied=None, agree=None):
    body = {"method": method}
    if supplied:
        body["abha_number" if method == "ABHA_NUMBER" else "abha_address"] = supplied
    r = await client.post("/api/v1/patient/order/abha/verify/start", json=body, headers=patient)
    if r.status_code != 200:
        return r
    confirm = {"attempt_id": r.json()["attempt_id"], "otp": "123456", **({"agree": agree} if agree is not None else {})}
    return await client.post("/api/v1/patient/order/abha/verify/confirm", json=confirm, headers=patient)


async def _sender_m1(client, headers, order_id):
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                          headers=headers)
    assert r.status_code == 200, r.text
    return await client.post(f"/api/v1/orders/{order_id}/abha/verify/confirm",
                             json={"attempt_id": r.json()["attempt_id"], "otp": "123456"}, headers=headers)


# ================================================================================================ S-1: the person
async def test_s1_the_sons_abha_on_the_mothers_order_never_binds(client, make_member_key, owner_conn, fake_gateway):
    """Spec I-1 J8 / security I-2: the clinic typed the SON's ABHA number on his mother's order (his phone is the order
    phone and his ABHA's mobile). The code reaches him; ABDM's details (Ravi Holder, M, 1960) are not the order's
    patient (Meena Test, F, 1984) → 409 ABHA_PERSON_MISMATCH for the patient's link AND for the clinic; nothing bound,
    nothing linked."""
    from tests.orders_helpers import key_headers
    phone = "+919812340001"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, address=None, patient_over=BORN)
    await _profile(fake_gateway, **RAVI)
    patient = await patient_answers(client, phone)
    r = await _patient_m1(client, patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_PERSON_MISMATCH", r.text
    assert "clinic or app that placed the order" in r.json()["detail"]["message"]
    r = await _sender_m1(client, key_headers(w.clinic), order_id)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_PERSON_MISMATCH", r.text
    assert f"PATCH /api/v1/orders/{order_id}/abha" in r.json()["detail"]["message"]
    await drain()
    assert await _bindings(owner_conn, order_id) == 0
    assert "LINKED" not in await _cc_states(owner_conn, order_id)


async def test_s1_a_family_app_cannot_bind_the_holders_own_abha_on_a_spouses_order(client, make_member_key, owner_conn,
                                                                                   fake_gateway):
    """Security I-2 / spec J7: the app PATCHes the account holder's OWN ABHA onto the spouse's order and confirms it with
    the code to the holder's own mobile → refused (the details are not the spouse's); the spouse is never shown the ABHA
    as verified; nothing is linked after the spouse's yes."""
    from tests.abdm_helpers import ready_lab
    from tests.family_helpers import fam_headers, family_body, family_world, place_family
    from tests.results_helpers import H, add_report
    phone = "+919812340002"
    w = await family_world(client, make_member_key, owner_conn)
    await ready_lab(owner_conn, w.near.member_id)
    order = await place_family(client, w.app, family_body(
        "CHOSEN_IN_APP", w.near, relationship="SPOUSE", basis="ADULT_PATIENT_AGREED", ref="spouse-r3", phone=phone,
        birth_date="1984-05-01", age=None, name="Meena Test"))
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{order['id']}/{step}", headers=H(w.near))).status_code == 200
    await add_report(client, H(w.near), order["id"], ["CBC"])
    p = await client.patch(f"/api/v1/orders/{order['id']}/abha", json={"abha_number": ABHA_NUMBER},
                           headers={**fam_headers(w.app), **_idem()})
    assert p.status_code == 200, p.text
    await _profile(fake_gateway, **RAVI)
    r = await _sender_m1(client, fam_headers(w.app), order["id"])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_PERSON_MISMATCH", r.text
    patient = await open_order(client, phone)
    view = (await client.get("/api/v1/patient/order/abha", headers=patient)).json()
    assert view["abha_verified"] is False
    assert (await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=patient)).status_code == 200
    await drain()
    assert await _bindings(owner_conn, order["id"]) == 0
    assert "LINKED" not in await _cc_states(owner_conn, order["id"])


async def test_s1_the_patients_own_abha_links(client, make_member_key, owner_conn, fake_gateway):
    """S-1: the correct person (the order's patient: same name, gender and birth year) → bound and linked."""
    phone = "+919812340003"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, patient_over=BORN)
    patient = await patient_answers(client, phone)
    await patient_verifies(client, patient)
    await drain()
    assert await _cc_states(owner_conn, order_id) == ["LINKED"]


@pytest.mark.parametrize("offset, binds", [(-1, True), (1, True), (0, True), (-2, False), (2, False)])
async def test_s1_an_age_only_order_accepts_one_year_either_side(client, make_member_key, owner_conn, fake_gateway,
                                                                  offset, binds):
    """S-1: an order with only an age (42) — ABDM's year of birth within one year of the year the age implies binds;
    two years away is refused."""
    phone = f"+91981234001{offset + 5}"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    await _profile(fake_gateway, yearOfBirth=str(_india_year() - 42 + offset))
    patient = await patient_answers(client, phone)
    r = await _patient_m1(client, patient)
    if binds:
        assert r.status_code == 200, r.text
        assert await _bindings(owner_conn, order_id) == 1
    else:
        assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_PERSON_MISMATCH", r.text
        assert await _bindings(owner_conn, order_id) == 0


@pytest.mark.parametrize("phone, profile, binds", [
    ("+919812340021", {"yearOfBirth": "1985"}, False),                          # a birth date: the year exactly
    ("+919812340022", {"gender": "M"}, False),
    ("+919812340023", {"firstName": "Meena", "middleName": "Kumari", "lastName": "Test"}, True),  # number verified
    ("+919812340024", {"firstName": "Test", "middleName": "", "lastName": "Meena"}, False),
], ids=["year", "gender", "middle-name", "reordered"])
async def test_s1_the_details_are_compared_on_an_order_carrying_the_number(client, make_member_key, owner_conn,
                                                                            fake_gateway, phone, profile, binds):
    """S-1: an order carrying the ABHA number — the year (exact with a birth date), the gender and the name (relaxed:
    ABDM verified the order's own number) are compared."""
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, patient_over=BORN)
    await _profile(fake_gateway, **profile)
    patient = await patient_answers(client, phone)
    r = await _patient_m1(client, patient)
    assert (r.status_code == 200) is binds, r.text
    if not binds:
        assert r.json()["detail"]["code"] == "ABHA_PERSON_MISMATCH"
    assert await _bindings(owner_conn, order_id) == (1 if binds else 0)


async def test_s1_an_address_only_order_uses_the_strict_name_rule(client, make_member_key, owner_conn, fake_gateway):
    """S-1 (Q-19 applied): no ABHA number on the order backs the relaxed rule — an extra middle name is refused."""
    phone = "+919812340031"
    _w, _order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None, patient_over=BORN)
    await _profile(fake_gateway, firstName="Meena", middleName="Kumari", lastName="Test")
    patient = await patient_answers(client, phone)
    r = await _patient_m1(client, patient, method="ABHA_ADDRESS")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_PERSON_MISMATCH", r.text


async def test_s1_gender_other_on_the_order_is_not_compared(client, make_member_key, owner_conn, fake_gateway):
    phone = "+919812340032"
    _w, _order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone,
                                          patient_over={**BORN, "sex": "OTHER"})
    await _profile(fake_gateway, gender="M")
    patient = await patient_answers(client, phone)
    r = await _patient_m1(client, patient)
    assert r.status_code == 200, r.text


# ================================================================================================ S-1: undoing
async def test_s1_the_sender_replaces_a_bound_abha_that_linked_nothing(client, make_member_key, owner_conn,
                                                                       fake_gateway):
    """S-1 (replaces R2-10's lock in this state): bound but not linked (lab not ready) → the clinic's PATCH to another
    ABHA is accepted, audited, the old binding released; the patient confirms the new one and it binds."""
    from tests.orders_helpers import key_headers
    phone = "+919812340041"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, ready=False, patient_over=BORN)
    patient = await open_order(client, phone)
    await patient_verifies(client, patient)
    r = await client.patch(f"/api/v1/orders/{order_id}/abha", json={"abha_number": OTHER_NUMBER, "abha_address":
                                                                      "meena.right@sbx"},
                           headers={**key_headers(w.clinic), **_idem()})
    assert r.status_code == 200, r.text
    assert r.json()["abha_verified"] is False
    released = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'abha.binding_released' AND subject_id = :o"),
        {"o": str(order_id)})).scalars().all()
    assert len(released) == 1 and released[0]["reason_code"] == "SENDER_CORRECTION"
    await _profile(fake_gateway, ABHANumber=OTHER_NUMBER, preferredAbhaAddress="meena.right@sbx")
    out = await patient_verifies(client, patient)
    assert out["verified"] is True and out["abha_mask"].endswith("3333")
    from app.abdm.policy import m1_binding
    from app.db import SessionLocal
    async with SessionLocal() as db:
        binding = await m1_binding(db, uuid.UUID(str(order_id)))
    assert binding is not None and binding.abha_mask.endswith("3333")


async def test_s1_the_operator_marks_a_linked_wrong_abha_and_the_right_one_links(client, make_member_key, owner_conn,
                                                                                 fake_gateway, operator_key):
    """S-1: a LINKED order whose ABHA was the wrong person's. The operator's audited route (a reason code, no free text)
    marks its care context WRONG_PATIENT: a queued transfer is cancelled and nothing is ever served from it again; the
    clinic then corrects the ABHA and the right one links to a NEW care context."""
    from tests.orders_helpers import key_headers
    from tests.test_abdm_r1_transfer import _bundles, _grant, _hi, _linked, _transfer
    w, order_id, _rep, cc = await _linked(client, make_member_key, owner_conn, "+919812340051")
    await _grant(fake_gateway, [cc], consent_id="r3-wrong")
    await drain()
    from app.abdm import inbox
    txn = await _hi(fake_gateway, "r3-wrong")
    await inbox.run_once()                                       # the transfer is QUEUED, not yet pushed
    r = await client.post(f"/api/v1/admin/abdm/orders/{order_id}/wrong-abha",
                          json={"reason_code": "ANOTHER_PERSONS_ABHA", "note": "free text"}, headers=OP(operator_key))
    assert r.status_code == 422, r.text                          # no free text
    r = await client.post(f"/api/v1/admin/abdm/orders/{order_id}/wrong-abha",
                          json={"reason_code": "ANOTHER_PERSONS_ABHA"}, headers=OP(operator_key))
    assert r.status_code == 200, r.text
    assert r.json()["care_contexts_marked"] == 1 and r.json()["transfers_cancelled"] == 1
    assert await _cc_states(owner_conn, order_id) == ["WRONG_PATIENT"]
    await drain()
    assert (await _transfer(owner_conn, txn))["status"] == "FAILED"
    assert _bundles(fake_gateway, txn) == []
    txn2 = await _hi(fake_gateway, "r3-wrong")
    await drain()
    assert _bundles(fake_gateway, txn2) == []
    audit = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'abdm.wrong_abha_marked' AND "
                                           "subject_id = :o"), {"o": str(order_id)})).scalars().all()
    assert len(audit) == 1 and audit[0]["reason_code"] == "ANOTHER_PERSONS_ABHA"
    again = await client.post(f"/api/v1/admin/abdm/orders/{order_id}/wrong-abha",
                              json={"reason_code": "ANOTHER_PERSONS_ABHA"}, headers=OP(operator_key))
    assert again.status_code == 409, again.text
    # the right ABHA: the clinic corrects the order, the patient confirms it, it links to a new care context
    p = await client.patch(f"/api/v1/orders/{order_id}/abha",
                           json={"abha_number": OTHER_NUMBER, "abha_address": "meena.right@sbx"},
                           headers={**key_headers(w.clinic), **_idem()})
    assert p.status_code == 200, p.text
    await _profile(fake_gateway, ABHANumber=OTHER_NUMBER, preferredAbhaAddress="meena.right@sbx")
    patient = await open_order(client, "+919812340051")
    await patient_verifies(client, patient)
    await drain()
    assert await _cc_states(owner_conn, order_id) == ["WRONG_PATIENT", "LINKED"]


# ================================================================================================ T-1: self-naming
@pytest.mark.parametrize("over", [BORN, None], ids=["birth-date", "age-only"])
async def test_t1_a_home_made_abha_address_never_binds_and_the_real_patient_still_links(
        client, make_member_key, owner_conn, fake_gateway, over):
    """Security I-1: the link holder makes an ABHA ADDRESS (no KYC, no number) with the patient's typed details and names
    it on the results page → 409 ABHA_SELF_LINK_NEEDS_KYC, nothing bound; the real patient's KYC ABHA (by its number)
    then binds."""
    phone = "+919812340061" if over else "+919812340062"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None, address=None,
                                          patient_over=over)
    year = "1984" if over else str(_india_year() - 42)
    await _profile(fake_gateway, ABHANumber="", preferredAbhaAddress="holder.made@sbx", firstName="Meena",
                   middleName="", lastName="Test", gender="F", yearOfBirth=year, mobile=phone[-10:], kycVerified=False)
    patient = await open_order(client, phone)
    r = await _patient_m1(client, patient, method="ABHA_ADDRESS", supplied="holder.made@sbx", agree=True)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_SELF_LINK_NEEDS_KYC", r.text
    assert "ABHA number" in r.json()["detail"]["message"]
    assert await _bindings(owner_conn, order_id) == 0
    await _profile(fake_gateway, ABHANumber=ABHA_NUMBER, preferredAbhaAddress=ABHA_ADDRESS, kycVerified=True)
    r = await _patient_m1(client, patient, supplied=ABHA_NUMBER, agree=True)
    assert r.status_code == 200, r.text
    await drain()
    assert await _cc_states(owner_conn, order_id) == ["LINKED"]


async def test_t1_a_kyc_verified_abha_address_may_be_self_named(client, make_member_key, owner_conn, fake_gateway):
    phone = "+919812340063"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None, address=None,
                                          patient_over=BORN)
    patient = await open_order(client, phone)
    r = await _patient_m1(client, patient, method="ABHA_ADDRESS", supplied=ABHA_ADDRESS)
    assert r.status_code == 200, r.text
    assert await _bindings(owner_conn, order_id) == 1


# ================================================================================================ S-3: texts
async def test_s3_the_no_birth_date_text_names_a_step_that_exists_and_it_works(client, make_member_key, owner_conn,
                                                                               fake_gateway):
    """Spec I-3: ABHA_SELF_LINK_NEEDS_DOB tells the patient to ask the clinic to ADD THEIR ABHA (no route changes a birth
    date). Followed through the API: the clinic adds the number with PATCH, the patient confirms it, it binds."""
    from tests.orders_helpers import key_headers
    phone = "+919812340071"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None, address=None)
    await _profile(fake_gateway, mobile="9812399999", yearOfBirth=str(_india_year() - 42))
    patient = await open_order(client, phone)
    r = await _patient_m1(client, patient, supplied=ABHA_NUMBER)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_SELF_LINK_NEEDS_DOB", r.text
    message = r.json()["detail"]["message"]
    assert "date of birth" not in message.split("no date of birth")[-1]
    assert "add your ABHA number or address to this order" in message
    p = await client.patch(f"/api/v1/orders/{order_id}/abha", json={"abha_number": ABHA_NUMBER},
                           headers={**key_headers(w.clinic), **_idem()})
    assert p.status_code == 200, p.text
    r = await _patient_m1(client, patient)
    assert r.status_code == 200, r.text
    assert await _bindings(owner_conn, order_id) == 1


async def test_s3_after_linking_the_patient_is_pointed_at_the_operator_not_the_clinic(client, make_member_key,
                                                                                       owner_conn, fake_gateway):
    """Spec I-3: once linked, the clinic can no longer correct the ABHA — the patient's text names the network's support
    (the operator's wrong-ABHA route), never "ask the clinic to correct it"; the clinic's PATCH says the same."""
    from tests.abdm_helpers import linked_order
    from tests.orders_helpers import key_headers
    w, order_id, _rep, patient = await linked_order(client, make_member_key, owner_conn, "+919812340072")
    r = await client.post("/api/v1/patient/order/abha/verify/start",
                          json={"method": "ABHA_NUMBER", "abha_number": OTHER_NUMBER}, headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_ON_ORDER", r.text
    assert "network operator" in r.json()["detail"]["message"]
    assert "to correct it" not in r.json()["detail"]["message"]
    p = await client.patch(f"/api/v1/orders/{order_id}/abha", json={"abha_number": OTHER_NUMBER},
                           headers={**key_headers(w.clinic), **_idem()})
    assert p.status_code == 409 and p.json()["detail"]["code"] == "ABHA_LOCKED"
    assert "network operator" in p.json()["detail"]["message"]


def test_s3_every_abha_text_code_maps_to_routes_that_exist():
    """Spec I-3 (static): every ABHA error code raised in the ABDM and ABHA-answer code is in ``NEXT_STEPS`` with the
    routes its text names, and every one of those routes exists in the app."""
    import pathlib
    import re

    from app.abdm.verification import NEXT_STEPS
    from app.main import create_app
    from tests.abdm_helpers import all_routes
    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    sources = [*(root / "abdm").glob("*.py"), root / "results" / "abha.py"]
    raised = set()
    for path in sources:
        raised |= set(re.findall(r'ApiError\(\s*\d{3},\s*"(ABHA_[A-Z_]+)"', path.read_text()))
    assert raised and raised <= set(NEXT_STEPS), sorted(raised - set(NEXT_STEPS))
    routes = {(m, r.path) for r in all_routes(create_app()) for m in getattr(r, "methods", ()) or ()}
    for code, steps in NEXT_STEPS.items():
        for step in steps:
            assert step in routes, (code, step)


# ================================================================================================ security M-1
async def test_m1_a_patch_during_the_code_check_is_never_bound_over(client, make_member_key, owner_conn,
                                                                    fake_gateway, monkeypatch):
    """Security M-1: the clinic's code check for the order's number runs its ABDM calls; meanwhile the clinic corrects
    the order to another number. The record step re-reads the order under its lock → 409 ABHA_CHANGED, nothing
    bound to the old number."""
    from app.abdm import verification
    from tests.orders_helpers import key_headers
    phone = "+919812340081"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, address=None)
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                          headers=key_headers(w.clinic))
    attempt = r.json()["attempt_id"]
    real = verification.send_sync
    done = {}

    async def send_then_patch(op, *a, **k):
        out = await real(op, *a, **k)
        if getattr(op, "value", str(op)) == "ABHA_PROFILE" and not done:
            p = await client.patch(f"/api/v1/orders/{order_id}/abha", json={"abha_number": OTHER_NUMBER},
                                   headers={**key_headers(w.clinic), **_idem()})
            done["patch"] = p.status_code
        return out
    monkeypatch.setattr(verification, "send_sync", send_then_patch)
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/confirm", json={"attempt_id": attempt, "otp": "123456"},
                          headers=key_headers(w.clinic))
    assert done["patch"] == 200
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_CHANGED", r.text
    assert await _bindings(owner_conn, order_id) == 0


# ================================================================================================ T-4 survivors
async def test_t4_a_second_self_naming_never_rebinds_a_bound_order(client, make_member_key, owner_conn, fake_gateway):
    """Survivor patient_rebinds_bound: after the patient's own ABHA bound an order sent without one, naming ANOTHER ABHA
    is refused (409 ABHA_ON_ORDER) — the order carries no ABHA, only its binding stops it."""
    phone = "+919812340091"
    _w, _order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None, address=None,
                                          patient_over=BORN, ready=False)
    patient = await open_order(client, phone)
    r = await _patient_m1(client, patient, supplied=ABHA_NUMBER)
    assert r.status_code == 200, r.text
    r = await client.post("/api/v1/patient/order/abha/verify/start",
                          json={"method": "ABHA_ADDRESS", "abha_address": "second.one@sbx"}, headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_ON_ORDER", r.text


async def test_t4_a_patch_between_discovery_and_link_confirm_never_binds_the_old_number(client, make_member_key,
                                                                                         owner_conn, fake_gateway):
    """Survivor c13_off: discovery offered the order for its number; the clinic then corrects the order to another
    number before the link confirm → the confirm binds nothing (C-13 at confirm)."""
    from tests.orders_helpers import key_headers
    from tests.test_abdm_discovery import _confirm, _discover, _found, _init, _link_code, _order
    phone = "+919812340092"
    w, order_id, _rep, _p = await _order(client, make_member_key, owner_conn, phone, verify=False)
    found = await _discover(fake_gateway, mobile=phone[-10:], address="c13.person@sbx", number=ABHA_NUMBER, txn="r3c13a")
    assert _found(found)
    init = await _init(fake_gateway, found, address="c13.person@sbx", txn="r3c13b")
    p = await client.patch(f"/api/v1/orders/{order_id}/abha", json={"abha_number": OTHER_NUMBER},
                           headers={**key_headers(w.clinic), **_idem()})
    assert p.status_code == 200, p.text
    await _confirm(fake_gateway, init["link"]["referenceNumber"], (await _link_code(phone))[:6])
    assert await _bindings(owner_conn, order_id) == 0
    assert "LINKED" not in await _cc_states(owner_conn, order_id)


@pytest.mark.parametrize("abdm_name, ok", [("Meen Test", False), ("Meena Tes", False), ("M Test", True)])
def test_t4_a_word_matches_only_itself_or_its_initial(abdm_name, ok):
    """Survivor same_word_prefix: "Meen" is not "Meena" (only a one-letter initial stands for a word)."""
    from app.abdm.discovery import names_match
    assert names_match("Meena Test", abdm_name, number_matches=False) is ok


async def test_t4_a_truncated_name_is_never_offered_by_discovery(client, make_member_key, owner_conn, fake_gateway):
    from tests.test_abdm_discovery import _discover, _found, _order
    phone = "+919812340093"
    await _order(client, make_member_key, owner_conn, phone, verify=False)
    answer = await _discover(fake_gateway, mobile=phone[-10:], name="Meen Test", number=ABHA_NUMBER, txn="r3prefix")
    assert _found(answer) == []


def test_t4_no_answer_never_counts_on_an_adult_relatives_order(monkeypatch):
    """Survivor no_answer_counts_for_relative: under the opt-out link policy, an adult relative's order with NO answer
    is never linked or served (only their own yes counts)."""
    from app.abdm import policy
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_LINK_POLICY", "AUTO_UNLESS_DECLINED")
    counting = policy.counting_channels(family=True, adult_relative=True)
    assert policy.order_allows(None, None, counting=counting, adult_relative=True, gate="link") is False
    assert policy.order_allows(None, None, counting=counting, adult_relative=False, gate="link") is True


async def test_t4_an_adult_relatives_order_with_no_answer_is_never_linked(client, make_member_key, owner_conn,
                                                                          fake_gateway, monkeypatch):
    """The same through the API: AUTO_UNLESS_DECLINED, a spouse's family order with the spouse's own ABHA confirmed by
    the app's code check, nobody answered → nothing linked."""
    from app.config import get_settings
    from tests.abdm_helpers import ready_lab
    from tests.family_helpers import fam_headers, family_body, family_world, place_family
    from tests.results_helpers import H, add_report
    monkeypatch.setattr(get_settings(), "ABDM_LINK_POLICY", "AUTO_UNLESS_DECLINED")
    phone = "+919812340094"
    w = await family_world(client, make_member_key, owner_conn)
    await ready_lab(owner_conn, w.near.member_id)
    order = await place_family(client, w.app, family_body(
        "CHOSEN_IN_APP", w.near, relationship="SPOUSE", basis="ADULT_PATIENT_AGREED", ref="spouse-r3b", phone=phone,
        birth_date="1984-05-01", age=None, name="Meena Test"))
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{order['id']}/{step}", headers=H(w.near))).status_code == 200
    await add_report(client, H(w.near), order["id"], ["CBC"])
    p = await client.patch(f"/api/v1/orders/{order['id']}/abha", json={"abha_number": ABHA_NUMBER},
                           headers={**fam_headers(w.app), **_idem()})
    assert p.status_code == 200, p.text
    r = await _sender_m1(client, fam_headers(w.app), order["id"])
    assert r.status_code == 200, r.text
    await drain()
    assert "LINKED" not in await _cc_states(owner_conn, order["id"])
    assert fake_gateway.received("LINK_CARE_CONTEXT") == []


# ================================================================================================ builder's pins
async def test_b3_an_abha_number_named_by_the_patient_binds_without_a_kyc_flag(client, make_member_key, owner_conn,
                                                                               fake_gateway):
    """T-1: the ABHA-NUMBER route is KYC-backed by itself (an ABHA number is created against an ID) — a login profile
    that carries no kycVerified flag still binds when the details are the patient's."""
    phone = "+919812340101"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None, address=None,
                                          patient_over=BORN)
    await _profile(fake_gateway, kycVerified=False)
    patient = await open_order(client, phone)
    r = await _patient_m1(client, patient, supplied=ABHA_NUMBER)
    assert r.status_code == 200, r.text
    assert await _bindings(owner_conn, order_id) == 1


async def test_b3_the_patient_named_numbers_ciphertext_is_kept_for_the_key_rotation(client, make_member_key,
                                                                                    owner_conn, fake_gateway):
    """Data M-2: the attempt keeps the named number's ciphertext beside its keyed digest (so the rotation re-keys it)."""
    from app.security import crypto
    phone = "+919812340102"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None, address=None,
                                          patient_over=BORN, ready=False)
    patient = await open_order(client, phone)
    r = await client.post("/api/v1/patient/order/abha/verify/start",
                          json={"method": "ABHA_NUMBER", "abha_number": ABHA_NUMBER}, headers=patient)
    assert r.status_code == 200, r.text
    row = (await owner_conn.execute(text("SELECT abha_digest, abha_encrypted FROM abha_verification_attempts WHERE "
                                         "order_id = :o"), {"o": order_id})).one()
    assert crypto.decrypt(row.abha_encrypted) == "91234567890123"
    assert row.abha_digest == crypto.lookup_digest("91234567890123", purpose="abha")


async def test_b3_two_self_namings_started_together_bind_once(client, make_member_key, owner_conn, fake_gateway):
    """Security M-1 (the self-named half): two code requests for two different ABHAs were started before either was
    confirmed; the first confirm binds, the second is refused ABHA_CHANGED (one order, one ABHA)."""
    phone = "+919812340103"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None, address=None,
                                          patient_over=BORN, ready=False)
    patient = await open_order(client, phone)
    first = await client.post("/api/v1/patient/order/abha/verify/start",
                              json={"method": "ABHA_NUMBER", "abha_number": ABHA_NUMBER}, headers=patient)
    second = await client.post("/api/v1/patient/order/abha/verify/start",
                               json={"method": "ABHA_ADDRESS", "abha_address": ABHA_ADDRESS}, headers=patient)
    assert first.status_code == 200 and second.status_code == 200
    r = await client.post("/api/v1/patient/order/abha/verify/confirm",
                          json={"attempt_id": first.json()["attempt_id"], "otp": "123456"}, headers=patient)
    assert r.status_code == 200, r.text
    r = await client.post("/api/v1/patient/order/abha/verify/confirm",
                          json={"attempt_id": second.json()["attempt_id"], "otp": "123456"}, headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_CHANGED", r.text
    assert await _bindings(owner_conn, order_id) == 1


async def test_b3_a_patch_marks_an_unlinked_care_context_bound_to_the_old_abha(client, make_member_key, owner_conn,
                                                                               fake_gateway):
    """S-1: the token request for the old ABHA is still unanswered (its care context PENDING_TOKEN, bound to the old
    address); the sender's PATCH marks it WRONG_PATIENT and the corrected ABHA links to a NEW care context."""
    from tests.orders_helpers import key_headers
    phone = "+919812340104"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, patient_over=BORN)
    patient = await patient_answers(client, phone)
    await fake_gateway.control.post("/_control/chaos", json={"hold": True})
    await patient_verifies(client, patient)
    await drain()
    assert await _cc_states(owner_conn, order_id) == ["PENDING_TOKEN"]
    p = await client.patch(f"/api/v1/orders/{order_id}/abha",
                           json={"abha_number": OTHER_NUMBER, "abha_address": "meena.right@sbx"},
                           headers={**key_headers(w.clinic), **_idem()})
    assert p.status_code == 200, p.text
    assert await _cc_states(owner_conn, order_id) == ["WRONG_PATIENT"]
    await fake_gateway.control.post("/_control/release")
    await fake_gateway.control.post("/_control/chaos", json={"hold": False})
    await drain()
    await _profile(fake_gateway, ABHANumber=OTHER_NUMBER, preferredAbhaAddress="meena.right@sbx")
    await patient_verifies(client, patient)
    await drain()
    assert await _cc_states(owner_conn, order_id) == ["WRONG_PATIENT", "LINKED"]
    linked = [b.body for b in fake_gateway.received("LINK_CARE_CONTEXT")]
    assert linked and all("meena.right@sbx" in str(b) for b in linked)


async def test_b3_a_notify_queued_before_the_wrong_abha_mark_is_never_sent(client, make_member_key, owner_conn,
                                                                           fake_gateway, operator_key):
    """S-1: a correction's CONTEXT_NOTIFY for the old care context was queued (not sent) when the operator marked it;
    the right ABHA is then bound — the old row is never sent to the wrong ABHA."""
    import app.outbox.handlers  # noqa: F401
    from app.outbox.worker import run_once
    from tests.orders_helpers import key_headers
    from tests.results_helpers import H, correct
    from tests.test_abdm_r1_transfer import _linked
    w, order_id, rep, cc = await _linked(client, make_member_key, owner_conn, "+919812340105")
    await correct(client, H(w.near), order_id, rep["id"], tests=["CBC", "HBA1C", "LIPID"])
    while await run_once():
        pass                                                   # the outbox queued the notify row; ABDM loop not run
    queued = (await owner_conn.execute(text("SELECT count(*) FROM abdm_requests WHERE op = 'CONTEXT_NOTIFY' AND "
                                            "order_id = :o AND status = 'QUEUED'"), {"o": order_id})).scalar_one()
    assert queued == 1
    r = await client.post(f"/api/v1/admin/abdm/orders/{order_id}/wrong-abha",
                          json={"reason_code": "SENDER_REPORTED"}, headers=OP(operator_key))
    assert r.status_code == 200, r.text
    p = await client.patch(f"/api/v1/orders/{order_id}/abha", json={"abha_number": OTHER_NUMBER, "abha_address":
                                                                      "meena.right@sbx"},
                           headers={**key_headers(w.clinic), **_idem()})
    assert p.status_code == 200, p.text
    await _profile(fake_gateway, ABHANumber=OTHER_NUMBER, preferredAbhaAddress="meena.right@sbx")
    await patient_verifies(client, await open_order(client, "+919812340105"))
    await drain()
    sent = [b.body for b in fake_gateway.received("CONTEXT_NOTIFY")]
    assert not any(cc["reference"] in str(b) for b in sent), "a notify for the wrong-patient care context was sent"


async def test_b3_the_operator_waits_while_a_link_is_in_flight(client, make_member_key, owner_conn, fake_gateway,
                                                              operator_key):
    """S-1: while a link is in flight (LINKING) the wrong-ABHA mark is refused 409 LINK_IN_FLIGHT (try again)."""
    import app.outbox.handlers  # noqa: F401
    from app.abdm import dispatcher, inbox
    from app.outbox.worker import run_once
    phone = "+919812340106"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone)
    patient = await patient_answers(client, phone)
    await patient_verifies(client, patient)
    for _ in range(20):                         # one lane at a time, until the link row is queued (LINKING)
        for one in (run_once, dispatcher.run_once, inbox.run_once):
            await one()
            if await _cc_states(owner_conn, order_id) == ["LINKING"]:
                break
        else:
            continue
        break
    assert await _cc_states(owner_conn, order_id) == ["LINKING"]
    r = await client.post(f"/api/v1/admin/abdm/orders/{order_id}/wrong-abha",
                          json={"reason_code": "PATIENT_REPORTED"}, headers=OP(operator_key))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "LINK_IN_FLIGHT", r.text
