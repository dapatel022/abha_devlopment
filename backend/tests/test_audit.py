import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.audit.models import AuditEvent
from app.audit.service import AuditPolicyError, AuditService, assert_clean_payload, assert_no_identifier


async def _write(db_session, **overrides) -> AuditEvent:
    args = dict(actor_key_id=uuid.uuid4(), actor_type="API_KEY", actor_user_id="user-7", action="member.created",
                subject_type="member", subject_id=str(uuid.uuid4()), member_id=uuid.uuid4(),
                detail={"kind": "LAB"})
    args.update(overrides)
    event = await AuditService(db_session).record(**args)
    await db_session.commit()
    return event


async def test_audit_row_is_written_with_its_values(db_session, owner_conn):
    event = await _write(db_session)
    row = (await owner_conn.execute(text(
        "SELECT action, subject_type, actor_user_id, detail FROM audit_events WHERE id = :id"),
        {"id": event.id})).one()
    assert row.action == "member.created" and row.subject_type == "member"
    assert row.actor_user_id == "user-7" and row.detail == {"kind": "LAB"}


async def test_audit_row_cannot_be_updated_even_by_owner(db_session, owner_conn):
    event = await _write(db_session)
    with pytest.raises(DBAPIError, match="append-only"):
        await owner_conn.execute(text("UPDATE audit_events SET action = 'x' WHERE id = :id"), {"id": event.id})


async def test_audit_row_cannot_be_deleted_by_app_role(db_session):
    event = await _write(db_session)
    with pytest.raises(DBAPIError):
        await db_session.execute(text("DELETE FROM audit_events WHERE id = :id"), {"id": event.id})


async def test_app_role_has_no_update_privilege_on_audit(owner_conn):
    allowed = (await owner_conn.execute(text(
        "SELECT has_table_privilege('network_app', 'audit_events', 'UPDATE'), "
        "has_table_privilege('network_app', 'audit_events', 'DELETE'), "
        "has_table_privilege('network_app', 'audit_events', 'INSERT')"))).one()
    assert tuple(allowed) == (False, False, True)


@pytest.mark.parametrize("detail", [
    {"phone": "x"}, {"Mobile": "x"}, {"abha_number": "x"}, {"aadhaar": "x"}, {"api_key": "x"},
])
def test_detail_with_forbidden_key_is_refused(detail):
    with pytest.raises(AuditPolicyError):
        assert_clean_payload(detail)


async def test_refused_detail_writes_nothing(db_session, owner_conn):
    with pytest.raises(AuditPolicyError):
        await _write(db_session, detail={"phone": "9876543210"})
    await db_session.rollback()
    count = (await owner_conn.execute(text("SELECT count(*) FROM audit_events"))).scalar_one()
    assert count == 0


@pytest.mark.parametrize("value", [
    "91-2345-6789-0123", "91234567890123", "1234 5678 9012",
    "9876543210", "+91 98765 43210", "98765-43210", "call me on 09876543210",
])
def test_identifier_shapes_in_free_text_are_refused(value):
    with pytest.raises(AuditPolicyError):
        assert_no_identifier(value, "reason")


def test_formatted_abha_in_actor_is_refused():
    with pytest.raises(AuditPolicyError):
        assert_no_identifier("91-2345-6789-0123", "actor_user_id")


def test_spaced_aadhaar_shape_in_nested_detail_is_refused():
    with pytest.raises(AuditPolicyError):
        assert_clean_payload({"note": {"text": "card 1234 5678 9012"}})


def test_identifier_inside_a_list_or_as_a_number_is_refused():
    with pytest.raises(AuditPolicyError):
        assert_clean_payload({"notes": ["91234567890123"]})
    with pytest.raises(AuditPolicyError):
        assert_clean_payload({"n": 9876543210})


@pytest.mark.parametrize("detail", [
    {"subject_id": str(uuid.uuid4())},
    {"member_id": str(uuid.uuid4())},
    {"subject_ref": "sr_6789012345abcdef6789012345abcdef"},
    {"dates": "2026-01-15 2026-01-16"},
    {"count": 42, "ok": True, "kind": "LAB"},
    {"legal_name": "Sahyadri Test Diagnostics – TEST ONLY"},
])
def test_ordinary_values_are_allowed(detail):
    assert_clean_payload(detail)


async def test_record_read_marks_access_read(db_session):
    event = await AuditService(db_session).record_read(
        actor_key_id=None, actor_type="SYSTEM", actor_user_id=None, action="member.viewed",
        subject_type="member", subject_id=str(uuid.uuid4()))
    assert event.detail == {"access": "READ"}
