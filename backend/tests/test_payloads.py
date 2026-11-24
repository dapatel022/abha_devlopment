"""Typed audit-detail and outbox-payload schemas (plan 02 task 1; fixes NB-001 and NB-002).

An allow-list per action / event type replaces the deny-list as the primary rule. The regex
guard stays as a backstop on values.
"""

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import text

from app.audit.service import AuditPolicyError, AuditService
from app.outbox.service import enqueue
from app.payloads import (
    OpenTestPayload,
    Payload,
    register_audit,
    validate_audit_detail,
    validate_event_payload,
)


class _Nb001(Payload):
    phone_verified: bool
    otp_expires_at: datetime
    abha_linked: bool


register_audit("probe.nb001", _Nb001)


def _args(**overrides):
    args = dict(actor_key_id=None, actor_type="SYSTEM", actor_user_id=None, action="member.created",
                subject_type="member", subject_id=str(uuid.uuid4()), detail={"kind": "LAB"})
    args.update(overrides)
    return args


async def test_unregistered_action_is_refused(db_session, owner_conn):
    with pytest.raises(AuditPolicyError):
        await AuditService(db_session).record(**_args(action="never.registered", detail={}))
    await db_session.rollback()
    assert (await owner_conn.execute(text("SELECT count(*) FROM audit_events"))).scalar_one() == 0


def test_extra_field_is_refused():
    with pytest.raises(AuditPolicyError):
        validate_audit_detail("member.created", {"kind": "LAB", "note": "x"})


def test_wrong_type_is_refused():
    with pytest.raises(AuditPolicyError):
        validate_audit_detail("member.created", {"kind": "HOSPITAL"})


async def test_formerly_refused_fields_are_accepted(db_session, owner_conn):
    """NB-001: ordinary field names the deny-list refused are fine when declared."""
    when = datetime(2026, 11, 24, 10, 0, tzinfo=timezone.utc)
    event = await AuditService(db_session).record(**_args(
        action="probe.nb001", detail={"phone_verified": True, "otp_expires_at": when, "abha_linked": False}))
    await db_session.commit()
    stored = (await owner_conn.execute(text("SELECT detail FROM audit_events WHERE id = :id"),
                                       {"id": event.id})).scalar_one()
    assert stored == {"phone_verified": True, "otp_expires_at": "2026-11-24T10:00:00Z", "abha_linked": False}


def test_person_name_under_innocent_key_is_refused():
    """NB-002: a name under an undeclared key is refused because the key is not declared."""
    with pytest.raises(AuditPolicyError):
        validate_audit_detail("member.created", {"kind": "LAB", "label": "Asha Rao"})


def test_unregistered_event_type_is_refused():
    with pytest.raises(AuditPolicyError):
        validate_event_payload("never.registered", {})


async def test_event_payload_is_typed(db_session):
    with pytest.raises(AuditPolicyError):
        await enqueue(db_session, event_type="member.created", payload={"member_id": "not-a-uuid", "kind": "LAB"})
    member_id = uuid.uuid4()
    event = await enqueue(db_session, event_type="member.created",
                          payload={"member_id": member_id, "kind": "CLINIC"})
    assert event.payload == {"member_id": str(member_id), "kind": "CLINIC"}


def test_open_test_payload_still_runs_the_full_backstop():
    register_audit("probe.open", OpenTestPayload)
    assert validate_audit_detail("probe.open", {"order_id": "abc"}) == {"order_id": "abc"}
    with pytest.raises(AuditPolicyError):
        validate_audit_detail("probe.open", {"phone": "x"})
    with pytest.raises(AuditPolicyError):
        validate_audit_detail("probe.open", {"note": "9876543210"})


def test_payload_instances_are_accepted():
    from app.payloads import MemberCreatedDetail
    assert validate_audit_detail("member.created", MemberCreatedDetail(kind="APP")) == {"kind": "APP"}


def test_registering_twice_with_a_different_schema_is_an_error():
    class _Other(Payload):
        x: int

    with pytest.raises(ValueError):
        register_audit("member.created", _Other)
