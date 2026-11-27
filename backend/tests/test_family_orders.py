"""Plan 05 task 2: placing a family order — shape, keying, consent, the minor rule, lab choice at creation
(rulings P5-1..P5-9, P5-18 is task 7)."""

import re
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.family_helpers import (
    ACTOR,
    FAMILY_PHONE,
    child_body,
    consent,
    fam_headers,
    family_app,
    family_body,
    family_world,
    place_family,
)
from tests.orders_helpers import approved_app, body, count, key_headers, messages_to, place
from tests.test_patient_links import open_order


async def _counts(owner_conn) -> tuple[int, int, int, int]:
    return tuple([await count(owner_conn, f"SELECT count(*) FROM {t}")
                  for t in ("orders", "patients", "outgoing_messages", "outbox_events")])


async def _india_today(owner_conn) -> date:
    return (await owner_conn.execute(text("SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date"))).scalar_one()


def _years_before(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year - years)
    except ValueError:            # 29 February
        return day.replace(year=day.year - years, day=28)


# =========================================================================== the three family modes


async def test_family_order_chosen_in_app_is_sent_at_once(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near))
    assert o["status"] == "SENT" and o["lab_id"] == str(f.near.member_id) and o["choice_mode"] == "ASK_PATIENT"
    assert o["chosen_by"] == "PATIENT" and o.get("code_sent_to") is None
    send = (await owner_conn.execute(text(
        "SELECT choice_mode, chosen_by, evidence, evidence_actor, evidence_actor_type, evidence_ref FROM order_sends "
        "WHERE order_id = :o"), {"o": o["id"]})).one()
    assert tuple(send[:3]) == ("ASK_PATIENT", "PATIENT", "APP_RECORDED_PATIENT_CHOICE")
    assert send.evidence_actor == ACTOR and send.evidence_actor_type == "API_KEY" and send.evidence_ref is None
    row = (await owner_conn.execute(text(
        "SELECT clinic_member_id, doctor_id, family_account_ref, family_relationship::text, patient_is_minor, "
        "consent_basis::text, consent_text_version, entered_by, patient_scope FROM orders WHERE id = :o"),
        {"o": o["id"]})).one()
    assert row.clinic_member_id is None and row.doctor_id is None
    assert (row.family_account_ref, row.family_relationship, row.patient_is_minor, row.consent_basis) == \
        ("acct-0001", "SELF", False, "SELF")
    assert row.consent_text_version == "fam-consent-1" and row.entered_by == ACTOR
    assert row.patient_scope == "acct:acct-0001"
    templates = [t for t, _b in await messages_to(FAMILY_PHONE)]
    assert "ORDER_SENT" not in templates and templates == []     # the app shows it; nothing is texted


async def test_family_order_ask_patient_texts_a_link(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("ASK_PATIENT"))
    assert o["status"] == "AWAITING_PATIENT_CHOICE" and o["lab_id"] is None
    sent = await messages_to(FAMILY_PHONE)
    assert [t for t, _b in sent] == ["ORDER_LINK"]
    assert "onp_" in sent[0][1]


async def test_family_order_decide_later_texts_a_code_only(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("DECIDE_LATER"))
    assert o["status"] == "AWAITING_PATIENT_CHOICE" and o["code_sent_to"] == "ORDER_PHONE"
    assert not any("code" in k and k != "code_sent_to" for k in o), o
    sent = await messages_to(FAMILY_PHONE)
    assert [t for t, _b in sent] == ["ORDER_CODE"]
    # The code exists only in the text: never in the answer (compare with the REAL code — a code-shaped pattern also
    # matches digit groups inside a UUID; that made this test flaky once).
    code = re.search(r"\b([A-Z0-9]{4})-([A-Z0-9]{4})\b", sent[0][1])
    assert code is not None
    assert code.group(0) not in str(o) and code.group(1) + code.group(2) not in str(o)
    row = (await owner_conn.execute(text("SELECT status, code_digest IS NOT NULL, choice_mode FROM orders "
                                         "WHERE id = :o"), {"o": o["id"]})).one()
    assert tuple(row) == ("AWAITING_PATIENT_CHOICE", True, "ASK_PATIENT")
    kinds = (await owner_conn.execute(text("SELECT kind FROM order_events WHERE order_id = :o ORDER BY seq"),
                                      {"o": o["id"]})).scalars().all()
    assert kinds == ["STATUS_CHANGED", "CODE_ISSUED"]


# =========================================================================== refusals: nothing stored


def _refusals(f):
    adult_child = family_body("ASK_PATIENT", relationship="CHILD", age=30)
    return [
        ("clinic_id", family_body("ASK_PATIENT", clinic_id=str(f.clinic.member_id)), ACTOR, "NOT_FOR_FAMILY_ORDERS",
         "clinic_id"),
        ("doctor_id", family_body("ASK_PATIENT", doctor_id=str(f.doctor_id)), ACTOR, "NOT_FOR_FAMILY_ORDERS",
         "doctor_id"),
        ("note", family_body("ASK_PATIENT", clinical_note="fever for two days"), ACTOR, "NOT_FOR_FAMILY_ORDERS",
         "clinical_note"),
        ("urgent", family_body("ASK_PATIENT", urgency="URGENT"), ACTOR, "NOT_FOR_FAMILY_ORDERS", "urgency"),
        ("no family", {k: v for k, v in family_body("ASK_PATIENT").items() if k != "family"}, ACTOR,
         "FAMILY_REQUIRED", "family"),
        ("no ref", _without_ref(family_body("ASK_PATIENT")), ACTOR, "PATIENT_REF_REQUIRED", "patient.ref"),
        ("no actor", family_body("ASK_PATIENT"), None, "ACTOR_REQUIRED", "X-Actor-Id"),
        ("clinic mode", family_body("DOCTOR_PRESELECTED", f.near), ACTOR, "MODE_NOT_FOR_THIS_SENDER",
         "lab_choice.mode"),
        ("clinic mode 1", family_body("PATIENT_CHOSE_IN_CLINIC", f.near), ACTOR, "MODE_NOT_FOR_THIS_SENDER",
         "lab_choice.mode"),
        ("hiv", family_body("ASK_PATIENT", tests=["HIV_SCREEN"]), ACTOR, "TEST_NEEDS_A_DOCTOR", "tests"),
        ("minor preg", child_body(tests=["URINE_PREG"], sex="FEMALE"), ACTOR, "TEST_ONLY_FOR_SELF", "tests"),  # G-4
        ("minor self", family_body("ASK_PATIENT", age=8), ACTOR, "MINOR_NEEDS_GUARDIAN", "family.consent.basis"),
        ("adult guardian", family_body("ASK_PATIENT", relationship="CHILD", basis="PARENT_OR_GUARDIAN_OF_MINOR",
                                       age=30), ACTOR, "CONSENT_BASIS_MISMATCH", "family.consent.basis"),
        ("child self", adult_child, ACTOR, "CONSENT_BASIS_MISMATCH", "family.consent.basis"),
        ("future consent", _future_consent(family_body("ASK_PATIENT")), ACTOR, "CONSENT_TIME_INVALID",
         "family.consent.recorded_at"),
        ("phone account", family_body("ASK_PATIENT", account="9876543210"), ACTOR,
         "PATIENT_REF_LOOKS_LIKE_IDENTIFIER", "family.account_ref"),
    ]


def _without_ref(payload):
    payload["patient"].pop("ref")
    return payload


def _future_consent(payload):
    payload["family"]["consent"] = consent(at=datetime.now(timezone.utc) + timedelta(hours=1))
    return payload


async def test_family_order_refusals(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    before = await _counts(owner_conn)
    for label, payload, actor, code, field in _refusals(f):
        r = await place_family(client, f.app, payload, actor=actor, expect=422)
        assert (r["detail"]["code"], r["detail"]["field"]) == (code, field), (label, r)
    assert await _counts(owner_conn) == before


async def test_clinic_and_ehr_cannot_use_family_modes(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    before = await _counts(owner_conn)
    r = await place(client, key_headers(f.clinic), body(f.doctor_id, "CHOSEN_IN_APP", f.near), expect=422)
    assert r["detail"]["code"] == "MODE_NOT_FOR_THIS_SENDER"
    r = await place(client, key_headers(f.clinic), body(f.doctor_id, "DECIDE_LATER"), expect=422)
    assert r["detail"]["code"] == "MODE_NOT_FOR_THIS_SENDER"
    with_family = {**body(f.doctor_id), "family": family_body()["family"]}
    r = await place(client, key_headers(f.clinic), with_family, expect=422)
    assert r["detail"]["code"] == "FAMILY_ONLY_FOR_FAMILY_APPS"
    ehr = await approved_app(make_member_key, owner_conn, "EHR", "EHR – TEST ONLY")
    r = await place(client, key_headers(ehr), family_body("CHOSEN_IN_APP", f.near), expect=422)
    assert r["detail"]["code"] == "FAMILY_ONLY_FOR_FAMILY_APPS"
    r = await place(client, key_headers(ehr), {k: v for k, v in family_body("DECIDE_LATER").items()
                                               if k != "family"}, expect=422)
    assert r["detail"]["code"] == "MODE_NOT_FOR_THIS_SENDER"
    # An EHR never places a clinic-less order (the existing "name the clinic and the doctor" refusal).
    r = await place(client, key_headers(ehr), body(), expect=422)
    assert r["detail"]["code"] == "DOCTOR_REQUIRED"
    assert await _counts(owner_conn) == before


# =========================================================================== the minor rule on India's date


def test_is_minor_on_given_india_dates():
    from app.orders.family import is_minor
    today = date(2026, 11, 27)
    assert is_minor(date(2008, 11, 27), None, today_ist=today) is False     # 18 today
    assert is_minor(date(2008, 11, 28), None, today_ist=today) is True      # 18 tomorrow
    assert is_minor(None, 17, today_ist=today) is True
    assert is_minor(None, 18, today_ist=today) is False
    # Born on 29 February: 18 on 1 March in a year without one (the later date: a minor for longer).
    assert is_minor(date(2008, 2, 29), None, today_ist=date(2026, 2, 28)) is True
    assert is_minor(date(2008, 2, 29), None, today_ist=date(2026, 3, 1)) is False


async def test_india_today_reads_the_database_clock_in_india(db_session, owner_conn):
    from app.orders.family import india_today
    assert await india_today(db_session) == await _india_today(owner_conn)


async def test_minor_is_decided_on_india_date_at_the_birthday_boundary(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    today = await _india_today(owner_conn)
    eighteen = _years_before(today, 18)
    adult = family_body("ASK_PATIENT", tests=["URINE_PREG"], ref="bday-adult", birth_date=eighteen.isoformat())
    o = await place_family(client, f.app, adult)
    assert (await owner_conn.execute(text("SELECT patient_is_minor FROM orders WHERE id = :o"),
                                     {"o": o["id"]})).scalar_one() is False
    day_later = (eighteen + timedelta(days=1)).isoformat()
    minor = family_body("ASK_PATIENT", tests=["URINE_PREG"], ref="bday-minor", birth_date=day_later,
                        relationship="CHILD", basis="PARENT_OR_GUARDIAN_OF_MINOR")
    r = await place_family(client, f.app, minor, expect=422)
    assert r["detail"]["code"] == "TEST_ONLY_FOR_SELF"     # review round 1 (G-4); the hour-proof test: test_plan05_round1
    minor_ok = {**minor, "tests": ["CBC"]}
    o2 = await place_family(client, f.app, minor_ok)
    assert (await owner_conn.execute(text("SELECT patient_is_minor FROM orders WHERE id = :o"),
                                     {"o": o2["id"]})).scalar_one() is True


# =========================================================================== keying (P5-6) and the snapshot (P5-7)


async def test_family_patient_keyed_by_app_account_and_ref(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    o1 = await place_family(client, f.app, family_body("ASK_PATIENT", account="acct-A", ref="m1", name="Asha Old"))
    o2 = await place_family(client, f.app, family_body("ASK_PATIENT", account="acct-A", ref="m1", name="Asha New"))
    o3 = await place_family(client, f.app, family_body("ASK_PATIENT", account="acct-B", ref="m1", name="Asha Other"))
    pids = dict((await owner_conn.execute(text("SELECT id::text, patient_id FROM orders"))).all())
    assert pids[o1["id"]] == pids[o2["id"]] != pids[o3["id"]]
    scopes = (await owner_conn.execute(text("SELECT patient_scope, family_account_ref, clinic_member_id FROM patients "
                                            "ORDER BY patient_scope"))).all()
    assert [tuple(s) for s in scopes] == [("acct:acct-A", "acct-A", None), ("acct:acct-B", "acct-B", None)]
    first = (await client.get(f"/api/v1/orders/{o1['id']}", headers=fam_headers(f.app))).json()
    assert first["patient"]["full_name"] == "Asha Old" and first["patient"]["ref"] == "m1"
    second = (await client.get(f"/api/v1/orders/{o2['id']}", headers=fam_headers(f.app))).json()
    assert second["patient"]["full_name"] == "Asha New"


async def _family_order_insert(conn, *, app_id, patient_id, account: str) -> None:
    from app.security import contacts
    p = contacts.protect_phone(FAMILY_PHONE)
    hf, ef = contacts.current_fingerprints()
    await conn.execute(text(
        "INSERT INTO orders (sender_member_id, sender_kind, patient_id, door, entered_by_actor_type, entered_by, "
        "urgency, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, enc_key_fp, status, choice_mode, "
        "patient_name, patient_sex, patient_age_years, family_account_ref, family_relationship, patient_is_minor, "
        "consent_basis, consent_recorded_at, consent_text_version) VALUES (:a, 'APP', :p, 'API', 'API_KEY', 'x', "
        "'ROUTINE', :d, :e, :m, :hf, :ef, 'AWAITING_PATIENT_CHOICE', 'ASK_PATIENT', 'Someone', 'MALE', 40, :acct, "
        "'SELF', false, 'SELF', now(), 'v1')"),
        {"a": app_id, "p": patient_id, "d": p.digest, "e": p.encrypted, "m": p.mask, "hf": hf, "ef": ef,
         "acct": account})


async def test_family_order_cannot_point_at_a_clinic_or_other_account_record(client, make_member_key, owner_conn,
                                                                             db_session):
    f = await family_world(client, make_member_key, owner_conn)
    clinic_order = await place(client, key_headers(f.clinic), body(f.doctor_id))
    clinic_patient = (await owner_conn.execute(text("SELECT patient_id FROM orders WHERE id = :o"),
                                               {"o": clinic_order["id"]})).scalar_one()
    other = await place_family(client, f.app, family_body("ASK_PATIENT", account="acct-B", ref="m9"))
    other_patient = (await owner_conn.execute(text("SELECT patient_id FROM orders WHERE id = :o"),
                                              {"o": other["id"]})).scalar_one()
    # The app's own record kept under a clinic (as an EHR-style record would be): a family order may not use it either.
    own_clinic_record = (await owner_conn.execute(text(
        "INSERT INTO patients (owner_member_id, clinic_member_id, full_name, age_years, sex) "
        "VALUES (:a, :c, 'Clinic Shaped', 40, 'MALE') RETURNING id"),
        {"a": f.app.member_id, "c": f.clinic.member_id})).scalar_one()
    for patient_id in (clinic_patient, other_patient, own_clinic_record):
        with pytest.raises(IntegrityError, match="fk_orders_patient_owner"):
            await _family_order_insert(db_session, app_id=f.app.member_id, patient_id=patient_id, account="acct-A")
        await db_session.rollback()
    # Its own account's record is fine (the same INSERT, the right account).
    await _family_order_insert(db_session, app_id=f.app.member_id, patient_id=other_patient, account="acct-B")
    await db_session.rollback()


async def test_family_shape_check(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("ASK_PATIENT"))
    patient = (await owner_conn.execute(text("SELECT patient_id FROM orders WHERE id = :o"),
                                        {"o": o["id"]})).scalar_one()
    with pytest.raises(IntegrityError, match="ck_orders_family_shape"):
        await owner_conn.execute(text(
            "INSERT INTO orders (sender_member_id, sender_kind, patient_id, door, entered_by_actor_type, entered_by, "
            "urgency, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, enc_key_fp, status, choice_mode, "
            "patient_name, patient_sex, patient_age_years, family_account_ref) VALUES (:a, 'APP', :p, 'API', "
            "'API_KEY', 'x', 'ROUTINE', 'd', 'e', '******0000', 'kf', 'kf', 'AWAITING_PATIENT_CHOICE', "
            "'ASK_PATIENT', 'X', 'MALE', 40, 'acct-0001')"), {"a": f.app.member_id, "p": patient})
    for sql in ("urgency = 'URGENT'", "clinical_note = 'a note'"):
        with pytest.raises(IntegrityError, match="ck_orders_family_shape"):
            await owner_conn.execute(text(f"UPDATE orders SET {sql} WHERE id = :o"), {"o": o["id"]})
    # The family facts are written once, at creation (P5-7), even by the owner role's ordinary writes.
    for sql in ("patient_is_minor = true", "consent_basis = 'ADULT_PATIENT_AGREED'", "consent_text_version = 'v9'",
                "family_relationship = 'SPOUSE'", "consent_recorded_at = now()", "family_account_ref = 'acct-9'"):
        with pytest.raises(IntegrityError, match="family facts of an order never change"):
            await owner_conn.execute(text(f"UPDATE orders SET {sql} WHERE id = :o"), {"o": o["id"]})
    # A clinic's order never carries family facts.
    clinic_order = await place(client, key_headers(f.clinic), body(f.doctor_id))
    with pytest.raises(IntegrityError, match="ck_orders_family_shape"):
        await owner_conn.execute(text(
            "INSERT INTO orders (sender_member_id, sender_kind, clinic_member_id, doctor_id, patient_id, door, "
            "entered_by_actor_type, entered_by, urgency, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
            "enc_key_fp, status, choice_mode, patient_name, patient_sex, patient_age_years, family_account_ref, "
            "family_relationship, patient_is_minor, consent_basis, consent_recorded_at, consent_text_version) "
            "SELECT sender_member_id, sender_kind, clinic_member_id, doctor_id, patient_id, door, "
            "entered_by_actor_type, entered_by, urgency, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
            "enc_key_fp, 'AWAITING_PATIENT_CHOICE', choice_mode, patient_name, patient_sex, patient_age_years, "
            "'acct-1', 'SELF', false, 'SELF', now(), 'v1' FROM orders WHERE id = :o"), {"o": clinic_order["id"]})
    with pytest.raises(IntegrityError, match="ck_patients_scope_source"):
        await owner_conn.execute(text("INSERT INTO patients (owner_member_id, clinic_member_id, family_account_ref, "
                                      "full_name, age_years, sex, family_relationship) VALUES (:a, :c, 'acct-x', "
                                      "'Both', 40, 'MALE', 'SELF')"),
                                 {"a": f.app.member_id, "c": f.clinic.member_id})


# =========================================================================== reading, authority (R-01), replays


async def test_apps_never_see_each_others_family_orders(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    other = await family_app(make_member_key, owner_conn, "Other Family App – TEST ONLY")
    o = await place_family(client, f.app, family_body("ASK_PATIENT"))
    r = await client.get(f"/api/v1/orders/{o['id']}", headers=fam_headers(other))
    assert r.status_code == 404
    listed = (await client.get("/api/v1/orders", headers=fam_headers(other))).json()
    assert listed["total"] == 0
    mine = (await client.get("/api/v1/orders", headers=fam_headers(f.app))).json()
    assert [i["id"] for i in mine["items"]] == [o["id"]] and mine["items"][0]["doctor"] is None


async def test_family_orders_depend_on_the_app_alone(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("ASK_PATIENT"))
    assert await count(owner_conn, "SELECT count(*) FROM app_authorisations") == 0
    assert (await client.get(f"/api/v1/orders/{o['id']}", headers=fam_headers(f.app))).status_code == 200
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'OPERATOR_REVIEW' WHERE id = :a"),
                             {"a": f.app.member_id})
    r = await place_family(client, f.app, family_body("ASK_PATIENT", ref="m2"), expect=403)
    assert r["detail"]["code"]
    assert (await client.get(f"/api/v1/orders/{o['id']}", headers=fam_headers(f.app))).status_code == 200


async def test_idempotent_family_order_replays(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    payload = family_body("DECIDE_LATER")
    first = await place_family(client, f.app, payload, idem="fam-idem-0001")
    again = await place_family(client, f.app, payload, idem="fam-idem-0001")
    assert again == first
    assert [t for t, _b in await messages_to(FAMILY_PHONE)] == ["ORDER_CODE"]       # one code, once
    r = await place_family(client, f.app, family_body("ASK_PATIENT"), idem="fam-idem-0001", expect=422)
    assert r["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    stored = (await owner_conn.execute(text("SELECT response_body::text FROM idempotency_keys"))).scalars().all()
    assert all("9812300501" not in s and "0501" not in s and "acct-0001" not in s for s in stored)


async def test_order_created_audit_is_typed_and_identifier_free(client, make_member_key, owner_conn):
    from app.orders.states import ChoiceMode, Door
    from app.payloads import validate_audit_detail
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near))
    detail = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE action = 'order.created'"))
              ).scalar_one()
    assert detail == {"order_id": o["id"], "choice_mode": "ASK_PATIENT", "test_count": 3, "urgency": "ROUTINE",
                      "door": "API", "family": True}
    for mode in ChoiceMode:
        for door in Door:
            validate_audit_detail("order.created", {"order_id": uuid.uuid4(), "choice_mode": mode.value,
                                                    "test_count": 1, "urgency": "ROUTINE", "door": door.value,
                                                    "family": False})


async def test_family_rule_rechecked_at_send(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("ASK_PATIENT"))
    await owner_conn.execute(text("UPDATE catalogue_tests SET family_rule = 'NOT_ALLOWED' WHERE code = 'HBA1C'"))
    patient = await open_order(client, FAMILY_PHONE)
    r = await client.post("/api/v1/patient/order/choose", json={"lab_id": str(f.near.member_id)}, headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "TEST_NEEDS_A_DOCTOR", r.text
    assert (await owner_conn.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": o["id"]})
            ).scalar_one() == "AWAITING_PATIENT_CHOICE"


# =========================================================================== separation rule 2


_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_NAME_COMPARE = re.compile(r"legal_name\s*(==|!=|\bin\b)|(==|!=)\s*\w*\.?legal_name")


def test_no_code_names_a_particular_member():
    """No code path checks a particular member id or name: the owner's family app gets nothing another PHR app
    cannot (CLAUDE.md separation rule 2)."""
    app_dir = Path(__file__).resolve().parents[1] / "app"
    offenders = []
    for path in app_dir.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if _UUID.search(source):
            offenders.append(f"{path.name}: a literal UUID")
        if _NAME_COMPARE.search(source):
            offenders.append(f"{path.name}: compares legal_name")
    assert offenders == []
