"""Shared helpers for plan 05 tests (family orders placed by a PHR app through the public API)."""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from tests.orders_helpers import approved_app, place, world

FAMILY_PHONE = "+919812300501"
ACTOR = "acct-holder-7"
_accounts = itertools.count(1)


@dataclass
class FamilyWorld:
    near: object
    mid: object
    far: object
    clinic: object
    doctor_id: object
    app: object


async def family_world(client, make_member_key, owner_conn, name="Family App – TEST ONLY") -> FamilyWorld:
    """The orders world (three priced labs, a clinic with a doctor) plus an approved PHR app with its own key."""
    w = await world(client, make_member_key, owner_conn)
    app = await family_app(make_member_key, owner_conn, name)
    return FamilyWorld(w.near, w.mid, w.far, w.clinic, w.doctor_id, app)


async def family_app(make_member_key, owner_conn, name="Family App – TEST ONLY"):
    return await approved_app(make_member_key, owner_conn, "PHR", name)


def fam_headers(app, actor: str | None = ACTOR) -> dict:
    return {"X-API-Key": app.raw, **({"X-Actor-Id": actor} if actor else {})}


def consent(basis: str = "SELF", *, version: str = "fam-consent-1", at: datetime | None = None) -> dict:
    at = at or datetime.now(timezone.utc) - timedelta(hours=1)   # robust to a Docker VM clock behind the host (NB-020)
    return {"basis": basis, "recorded_at": at.isoformat(), "text_version": version}


def family_body(mode: str = "CHOSEN_IN_APP", lab=None, *, account: str | None = None, ref: str = "member-1",
                relationship: str = "SELF", basis: str = "SELF", phone: str = FAMILY_PHONE, tests=None,
                age: int | None = 42, birth_date: str | None = None, sex: str = "FEMALE", name: str = "Asha Family",
                **extra) -> dict:
    """Review round 2 (H-2): an account has ONE SELF patient — by default each SELF patient reference gets its own
    account (``acct-0001`` for the default ref ``member-1``); other relationships default to ``acct-0001``."""
    if account is None:
        account = "acct-0001" if relationship != "SELF" or ref == "member-1" else f"acct-{ref}"
    choice: dict = {"mode": mode}
    if lab is not None:
        choice["lab_id"] = str(getattr(lab, "member_id", lab))
    patient = {"ref": ref, "full_name": name, "phone": phone, "sex": sex}
    if birth_date is not None:
        patient["birth_date"] = birth_date
    else:
        patient["age_years"] = age
    out = {"patient": patient, "tests": ["CBC", "HBA1C", "LIPID"] if tests is None else tests,
           "lab_choice": choice,
           "family": {"account_ref": account, "relationship": relationship, "consent": consent(basis)}}
    out.update(extra)
    return out


def child_body(mode: str = "ASK_PATIENT", lab=None, **kw) -> dict:
    kw.setdefault("ref", "child-1")
    kw.setdefault("name", "Ravi Family")
    kw.setdefault("sex", "MALE")
    return family_body(mode, lab, relationship="CHILD", basis="PARENT_OR_GUARDIAN_OF_MINOR", age=8, **kw)


async def place_family(client, app, payload, *, expect=201, actor: str | None = ACTOR, idem=None):
    return await place(client, fam_headers(app, actor), payload, expect=expect, idem=idem)


def new_account() -> str:
    return f"acct-{next(_accounts):04d}"


async def move_holds_back(owner_conn, days: int = 1) -> None:
    """Move held-text rows to earlier India days for a test (review round 1, G-7): the database lets a hold keep its day
    for good, so the legal-change trigger is paused for this owner-role statement only."""
    from sqlalchemy import text
    await owner_conn.execute(text("ALTER TABLE phone_text_holds DISABLE TRIGGER trg_phone_text_holds_legal"))
    try:
        await owner_conn.execute(text("UPDATE phone_text_holds SET held_on = held_on - CAST(:d AS integer)"), {"d": days})
    finally:
        await owner_conn.execute(text("ALTER TABLE phone_text_holds ENABLE TRIGGER trg_phone_text_holds_legal"))
