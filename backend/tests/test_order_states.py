"""Plan 04A task 1: the order states (design §4.3), the transition table, and the database guards behind them."""

import itertools
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import text

from tests.catalogue_helpers import load_seed


def test_every_status_has_a_row_and_terminals_have_no_exit():
    from app.orders.states import CANCELLABLE, TERMINAL, TRANSITIONS, OrderStatus
    assert set(TRANSITIONS) == set(OrderStatus)
    assert len(OrderStatus) == 12   # plan 04B round 2: CLOSED_NOT_PERFORMED
    for status in TERMINAL:
        assert TRANSITIONS[status] == frozenset()
    # Cancel: before SAMPLE_COLLECTED, never after (design §4.1 step 3).
    assert {OrderStatus.AWAITING_PATIENT_CHOICE, OrderStatus.AWAITING_PATIENT_CONFIRMATION,
                           OrderStatus.SENT, OrderStatus.ACCEPTED} == CANCELLABLE
    for status in CANCELLABLE:
        assert OrderStatus.CANCELLED in TRANSITIONS[status]
    for status in set(OrderStatus) - CANCELLABLE:
        assert OrderStatus.CANCELLED not in TRANSITIONS[status]
    # DECLINED immediately returns to the patient's choice, and only there.
    assert TRANSITIONS[OrderStatus.DECLINED] == {OrderStatus.AWAITING_PATIENT_CHOICE}


def test_check_transition_refuses_unknown_moves():
    from app.errors import ApiError
    from app.orders.states import OrderStatus, check_transition
    check_transition(OrderStatus.SENT, OrderStatus.ACCEPTED)
    with pytest.raises(ApiError) as refused:
        check_transition(OrderStatus.AWAITING_PATIENT_CONFIRMATION, OrderStatus.ACCEPTED)
    assert refused.value.status_code == 409 and refused.value.code == "ORDER_STATE_CONFLICT"


async def _bare_order(owner_conn, status="AWAITING_PATIENT_CHOICE"):
    """An order row written directly (the API is tested in test_orders.py)."""
    clinic = (await owner_conn.execute(text(
        "INSERT INTO members (kind, legal_name, verification_status) VALUES ('CLINIC', 'Clinic – TEST ONLY', "
        "'APPROVED') RETURNING id"))).scalar_one()
    doctor = (await owner_conn.execute(text(
        "INSERT INTO doctors (member_id, full_name, council, registration_number, verification_status) "
        "VALUES (:m, 'Dr. Test', 'NMC', :r, 'APPROVED') RETURNING id"), {"m": clinic, "r": uuid.uuid4().hex[:8]}))\
        .scalar_one()
    patient = (await owner_conn.execute(text(
        "INSERT INTO patients (owner_member_id, clinic_member_id, full_name, age_years, sex) "
        "VALUES (:m, :m, 'Test Patient', 40, 'FEMALE') "
        "RETURNING id"), {"m": clinic})).scalar_one()
    order = (await owner_conn.execute(text(
        "INSERT INTO orders (sender_member_id, sender_kind, clinic_member_id, doctor_id, patient_id, door, "
        "entered_by_actor_type, entered_by, urgency, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
        "enc_key_fp, status, choice_mode, patient_name, patient_sex, patient_age_years) VALUES (:m, 'CLINIC', :m, :d, "
        ":p, 'API', 'API_KEY', 'x', 'ROUTINE', 'd', 'e', '******0000', 'kf', 'kf', :s, 'ASK_PATIENT', 'Test Patient', "
        "'FEMALE', 40) RETURNING id"),
        {"m": clinic, "d": doctor, "p": patient, "s": status})).scalar_one()
    return order, clinic, doctor


async def test_transition_table_matches_the_database_trigger(owner_conn):
    """Every (from, to) pair: the database refuses exactly what the Python table refuses (the trigger binds every
    writer, including a buggy one)."""
    from app.orders.states import TRANSITIONS, OrderStatus
    order, _clinic, _doctor = await _bare_order(owner_conn)
    lab = (await owner_conn.execute(text(
        "INSERT INTO members (kind, legal_name) VALUES ('LAB', 'Lab – TEST ONLY') RETURNING id"))).scalar_one()
    # Statuses at a lab need a lab, a chooser and a send (CHECK ck_orders_sent_has_lab): satisfy it once for all.
    send = (await owner_conn.execute(text(
        "INSERT INTO order_sends (order_id, seq_no, lab_member_id, choice_mode, chosen_by, evidence, "
        "evidence_actor_type, evidence_actor, total_price_paise) VALUES (:o, 1, :l, 'PATIENT_CHOSE_IN_CLINIC', "
        "'PATIENT', 'CLINIC_RECORDED_PATIENT_CHOICE', 'API_KEY', 'x', 100) RETURNING id"),
        {"o": order, "l": lab})).scalar_one()
    await owner_conn.execute(text(
        "UPDATE orders SET lab_member_id = :l, chosen_by = 'PATIENT', current_send_id = :s WHERE id = :o"),
        {"l": lab, "o": order, "s": send})
    # The table trigger is compared with the Python table on BARE pairs; the data trigger of 0040 (no going back while
    # results are current) needs real reports and is tested on its own (tests/test_plan04b_verify.py).
    await owner_conn.execute(text("ALTER TABLE orders DISABLE TRIGGER trg_orders_backward_state"))
    for before, after in itertools.product(OrderStatus, OrderStatus):
        if before == after:
            continue
        await owner_conn.execute(text("ALTER TABLE orders DISABLE TRIGGER trg_orders_status_guard"))
        await owner_conn.execute(text("UPDATE orders SET status = :s, code_digest = NULL WHERE id = :o"),
                                 {"s": before.value, "o": order})
        await owner_conn.execute(text("ALTER TABLE orders ENABLE TRIGGER trg_orders_status_guard"))
        allowed = after in TRANSITIONS[before]
        try:
            await owner_conn.execute(text("UPDATE orders SET status = :s WHERE id = :o"),
                                     {"s": after.value, "o": order})
            refused = False
        except Exception as exc:  # the trigger's check_violation
            assert "order status" in str(exc.__cause__ or exc) or "23514" in repr(exc)
            refused = True
        assert refused != allowed, f"{before} -> {after}: python allows={allowed}, database refused={refused}"
    await owner_conn.execute(text("ALTER TABLE orders ENABLE TRIGGER trg_orders_backward_state"))


async def test_order_events_are_append_only(owner_conn, db_session):
    order, _clinic, _doctor = await _bare_order(owner_conn)
    event = (await owner_conn.execute(text(
        "INSERT INTO order_events (order_id, seq, kind, to_status, actor_type, door) "
        "VALUES (:o, 1, 'STATUS_CHANGED', 'AWAITING_PATIENT_CHOICE', 'SYSTEM', 'SYSTEM') RETURNING id"),
        {"o": order})).scalar_one()
    # Even the owner cannot change or delete a history row (trigger); the service role has no grant at all.
    for statement in ("UPDATE order_events SET seq = 2 WHERE id = :e", "DELETE FROM order_events WHERE id = :e"):
        with pytest.raises(Exception, match="append-only"):
            await owner_conn.execute(text(statement), {"e": event})
    privileges = (await owner_conn.execute(text(
        "SELECT string_agg(privilege_type, ',' ORDER BY privilege_type) FROM information_schema.role_table_grants "
        "WHERE grantee = 'network_app' AND table_name = 'order_events'"))).scalar_one()
    assert privileges == "INSERT,SELECT"
    # seq is unique per order.
    with pytest.raises(Exception, match="uq_order_events_seq"):
        await owner_conn.execute(text(
            "INSERT INTO order_events (order_id, seq, kind, to_status, actor_type, door) "
            "VALUES (:o, 1, 'STATUS_CHANGED', 'SENT', 'SYSTEM', 'SYSTEM')"), {"o": order})


async def test_service_role_deletes_nothing_on_order_tables(owner_conn):
    for table in ("patients", "orders", "order_items", "order_sends", "order_send_prices", "order_events",
                  "patient_links", "patient_sessions", "order_code_attempts"):
        privileges = set((await owner_conn.execute(text(
            "SELECT privilege_type FROM information_schema.role_table_grants "
            "WHERE grantee = 'network_app' AND table_name = :t"), {"t": table})).scalars())
        assert "SELECT" in privileges and "INSERT" in privileges, table
        assert not privileges & {"DELETE", "TRUNCATE"}, table


async def test_doctor_required_for_clinic_orders_and_family_shape_allowed(owner_conn):
    """CHECK by sender kind: a CLINIC order always names its own clinic and a doctor; an APP order names both a clinic
    and a doctor (EHR) or neither (a family app, plan 05); a pre-selection always has a doctor."""
    order, clinic, _doctor = await _bare_order(owner_conn)
    with pytest.raises(Exception, match="ck_orders_clinic_has_doctor"):
        await owner_conn.execute(text("UPDATE orders SET doctor_id = NULL WHERE id = :o"), {"o": order})
    app = (await owner_conn.execute(text(
        "INSERT INTO members (kind, legal_name, app_kind) VALUES ('APP', 'App – TEST ONLY', 'PHR') RETURNING id"))
    ).scalar_one()
    patient = (await owner_conn.execute(text(
        "INSERT INTO patients (owner_member_id, family_account_ref, full_name, age_years, sex, family_relationship) "
        "VALUES (:m, 'acct-1', 'Family Member', 9, 'MALE', 'CHILD') RETURNING id"), {"m": app})).scalar_one()
    insert = ("INSERT INTO orders (sender_member_id, sender_kind, clinic_member_id, doctor_id, patient_id, door, "
              "entered_by_actor_type, entered_by, urgency, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
              "enc_key_fp, status, choice_mode, patient_name, patient_sex, patient_age_years, family_account_ref, "
              "family_relationship, patient_is_minor, consent_basis, consent_recorded_at, consent_text_version) "
              "VALUES (:a, 'APP', :c, NULL, :p, 'API', 'API_KEY', 'x', 'ROUTINE', 'd', 'e', '******0000', 'kf', 'kf', "
              "'AWAITING_PATIENT_CHOICE', :mode, 'Family Member', 'MALE', 9, :acct, :rel, :minor, :basis, :at, :v)")
    family = {"acct": "acct-1", "rel": "CHILD", "minor": True, "basis": "PARENT_OR_GUARDIAN_OF_MINOR",
              "at": datetime.now(timezone.utc), "v": "v1"}
    no_family = dict.fromkeys(family)
    await owner_conn.execute(text(insert), {"a": app, "c": None, "p": patient, "mode": "ASK_PATIENT",
                                            **family})  # family shape (plan 05: with its family facts)
    for clinic_id, mode, facts, check in ((clinic, "ASK_PATIENT", no_family, "ck_orders_app_clinic_and_doctor"),
                                          (None, "DOCTOR_PRESELECTED", family, "ck_orders_preselection")):
        with pytest.raises(Exception, match=check):
            await owner_conn.execute(text(insert), {"a": app, "c": clinic_id, "p": patient, "mode": mode, **facts})


async def test_a_pre_selection_never_sends_without_agreement_evidence(owner_conn):
    """Design §4.3 "no silent auto-send", in the database: a send chosen DOCTOR_WITH_PATIENT_AGREEMENT carries the
    staff tick or the patient's link confirmation; any other combination is refused."""
    await load_seed()
    order, _clinic, _doctor = await _bare_order(owner_conn)
    lab = (await owner_conn.execute(text(
        "INSERT INTO members (kind, legal_name) VALUES ('LAB', 'Lab – TEST ONLY') RETURNING id"))).scalar_one()
    insert = ("INSERT INTO order_sends (order_id, seq_no, lab_member_id, choice_mode, chosen_by, evidence, "
              "evidence_actor_type, evidence_actor, evidence_ref, total_price_paise) "
              "VALUES (:o, :n, :l, :mode, :by, :ev, 'DASHBOARD_USER', 'u', :ref, 1000)")
    ok = [("DOCTOR_PRESELECTED", "DOCTOR_WITH_PATIENT_AGREEMENT", "CLINIC_RECORDED_PATIENT_AGREEMENT", None),
          ("DOCTOR_PRESELECTED", "DOCTOR_WITH_PATIENT_AGREEMENT", "PATIENT_LINK_OTP", uuid.uuid4()),
          ("DOCTOR_PRESELECTED", "PATIENT", "PATIENT_LINK_OTP", uuid.uuid4()),
          ("PATIENT_CHOSE_IN_CLINIC", "PATIENT", "CLINIC_RECORDED_PATIENT_CHOICE", None),
          ("ASK_PATIENT", "PATIENT", "PATIENT_LINK_OTP", uuid.uuid4()),
          ("PATIENT_CODE_AT_LAB", "PATIENT_AT_LAB_WITH_CODE", "LAB_CODE_OTP", uuid.uuid4())]
    bad = [("DOCTOR_PRESELECTED", "DOCTOR_WITH_PATIENT_AGREEMENT", "CLINIC_RECORDED_PATIENT_CHOICE", None),
           ("DOCTOR_PRESELECTED", "PATIENT", "CLINIC_RECORDED_PATIENT_AGREEMENT", None),
           ("ASK_PATIENT", "DOCTOR_WITH_PATIENT_AGREEMENT", "PATIENT_LINK_OTP", uuid.uuid4()),
           ("ASK_PATIENT", "PATIENT", "PATIENT_LINK_OTP", None),
           ("PATIENT_CODE_AT_LAB", "PATIENT", "LAB_CODE_OTP", uuid.uuid4()),
           ("PATIENT_CHOSE_IN_CLINIC", "PATIENT", "PATIENT_LINK_OTP", uuid.uuid4())]
    n = 0
    for mode, by, evidence, ref in ok:
        n += 1
        await owner_conn.execute(text(insert), {"o": order, "n": n, "l": lab, "mode": mode, "by": by, "ev": evidence,
                                                "ref": ref})
    for mode, by, evidence, ref in bad:
        n += 1
        with pytest.raises(Exception, match="ck_order_sends_choice"):
            await owner_conn.execute(text(insert), {"o": order, "n": n, "l": lab, "mode": mode, "by": by,
                                                    "ev": evidence, "ref": ref})
