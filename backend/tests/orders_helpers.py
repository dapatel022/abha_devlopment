"""Shared helpers for plan 04A tests (orders, patient links, lab work, webhooks, timers)."""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass

from sqlalchemy import text

from tests.catalogue_helpers import OP, H
from tests.test_lab_list import _three_labs, approved_app, approved_clinic, authorise
from tests.test_people import B, make_user, sign_in
from tests.test_shortlist import add_doctor

__all__ = ["OP", "B", "H", "World", "approved_app", "authorise", "body", "make_user", "place", "sign_in", "world"]

TESTS = ["CBC", "HBA1C", "LIPID"]
PATIENT_PHONE = "+919812300001"
_keys = itertools.count(1)
_phones = itertools.count(9000070001)


@dataclass
class World:
    near: object
    mid: object
    far: object
    clinic: object
    doctor_id: object


async def world(client, make_member_key, owner_conn) -> World:
    """Three receivable, priced labs near Koramangala (test_lab_list), an approved clinic with an approved doctor."""
    near, mid, far = await _three_labs(client, make_member_key, owner_conn)
    clinic = await approved_clinic(make_member_key, owner_conn)
    doctor_id = await add_doctor(owner_conn, clinic.member_id, registration="KA/ORD/1")
    return World(near, mid, far, clinic, doctor_id)


def body(doctor_id=None, mode="ASK_PATIENT", lab=None, agreed=None, phone=PATIENT_PHONE, tests=None, **patient):
    choice = {"mode": mode}
    if lab is not None:
        choice["lab_id"] = str(getattr(lab, "member_id", lab))
    if agreed is not None:
        choice["patient_agreed"] = agreed
    out = {"patient": {"full_name": "Meena Test", "phone": phone, "age_years": 42, "sex": "FEMALE", **patient},
           "tests": TESTS if tests is None else tests, "urgency": "ROUTINE", "lab_choice": choice}
    if doctor_id is not None:
        out["doctor_id"] = str(doctor_id)
    return out


async def place(client, headers, payload, *, expect=201, idem=None):
    headers = {**headers, "Idempotency-Key": idem or f"order-test-{next(_keys):06d}"}
    r = await client.post("/api/v1/orders", json=payload, headers=headers)
    assert r.status_code == expect, r.text
    return r.json()


def key_headers(key, actor="clinic:desk-1"):
    return {"X-API-Key": key.raw, **({"X-Actor-Id": actor} if actor else {})}


async def staff_session(client, clinic_id, role="CLINIC_STAFF"):
    phone = str(next(_phones))
    await make_user(clinic_id, role=role, phone="+91" + phone, full_name="Desk Staff Test")
    return (await sign_in(client, phone, "+91" + phone))["session_token"]


async def messages_to(phone: str) -> list[tuple[str, str]]:
    """(template, body) of every captured message to ``phone``, oldest first — after the worker ran."""
    from sqlalchemy import select

    import app.outbox.handlers  # noqa: F401
    from app.db import SessionLocal
    from app.messaging.models import OutgoingMessage
    from app.outbox.worker import run_once
    from app.security import contacts, crypto
    while await run_once():
        pass
    async with SessionLocal() as s:
        rows = (await s.execute(select(OutgoingMessage).where(
            OutgoingMessage.destination_digest.in_(contacts.phone_digests(phone)))
            .order_by(OutgoingMessage.created_at, OutgoingMessage.id))).scalars().all()
        return [(m.template.value, crypto.decrypt(m.body_encrypted)) for m in rows]


def link_token(message_body: str) -> str:
    return re.search(r"(onp_[A-Za-z0-9_-]{43})", message_body).group(1)


async def latest_link(phone: str = PATIENT_PHONE) -> str:
    bodies = [b for _t, b in await messages_to(phone) if "onp_" in b]
    return link_token(bodies[-1])


async def count(owner_conn, sql: str, **params) -> int:
    return (await owner_conn.execute(text(sql), params)).scalar_one()
