"""Plan WEB task B1a (O-5, coordinator ruling W-3): the groundwork for the patient's own "Text me a new link".

A link the PATIENT asked for is marked (``patient_links.requested_by_patient``), texted through its own essential
message (``PATIENT_NEW_LINK``) to the ORDER's phone only, counted against its own per-order limits (2 per India day, 10
minutes apart), and never uses up the clinic's resends, the lab's automatic result texts, the routine-text ceiling or a
family app's budget. Each test names the code change ("mutation") it kills.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.orders_helpers import body, count, key_headers, messages_to, place, world
from tests.results_helpers import H, add_report, at_sample

BACKEND = Path(__file__).resolve().parents[1]


async def self_link(order_id, via: str = "FIND") -> bool:
    """The patient asks for a new link (the B1b/B1c routes call exactly this)."""
    from app.db import SessionLocal
    from app.orders.self_link import send_fresh_link
    async with SessionLocal() as s:
        sent = await send_fresh_link(s, uuid.UUID(str(order_id)), via=via)
        await s.commit()
    return sent


async def age_self_links(owner_conn, order_id, minutes: int) -> None:
    """Move the order's self-requested links ``minutes`` into the past (no trigger guards patient_links)."""
    await owner_conn.execute(text("UPDATE patient_links SET created_at = created_at - make_interval(mins => :m) "
                                  "WHERE order_id = :o AND requested_by_patient"), {"m": minutes, "o": order_id})


async def self_links(owner_conn, order_id) -> int:
    return await count(owner_conn, "SELECT count(*) FROM patient_links WHERE order_id = :o AND requested_by_patient",
                       o=order_id)


async def new_link_texts(phone: str) -> list[str]:
    return [b for t, b in await messages_to(phone) if t == "PATIENT_NEW_LINK"]


async def choice_order(client, make_member_key, owner_conn, phone: str, w=None):
    w = w or await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    return w, o["id"]


# ============================================================================================ never anyone else's budget
async def test_self_links_never_use_up_the_clinics_resends(client, make_member_key, owner_conn):
    """2 self links, then the clinic still has its 4 resends (5 links a day with the order's own first link); the 5th is
    refused as before. *Kills:* self links left inside ``_counts_for_resend``."""
    phone = "+919812360001"
    w, order_id = await choice_order(client, make_member_key, owner_conn, phone)
    assert await self_link(order_id)
    await age_self_links(owner_conn, order_id, 11)
    assert await self_link(order_id)
    assert await self_links(owner_conn, order_id) == 2
    for _ in range(4):
        r = await client.post(f"/api/v1/orders/{order_id}/resend-link", headers=key_headers(w.clinic))
        assert r.status_code == 202, r.text
    r = await client.post(f"/api/v1/orders/{order_id}/resend-link", headers=key_headers(w.clinic))
    assert r.status_code == 429 and r.json()["detail"]["code"] == "TOO_MANY_LINKS"


async def test_partial_result_text_after_self_links_still_sent(client, make_member_key, owner_conn, monkeypatch):
    """A lab's partial report after 2 self RESULT links still texts the patient (cap of automatic result texts = 2 here).
    *Kills:* self links counted by ``_automatic_result_links_today``."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "RESULT_TEXTS_PER_ORDER_PER_DAY", 2)
    phone = "+919812360011"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    await add_report(client, H(w.near), order_id, ["CBC"])                     # automatic result link 1 (partial)
    assert await self_link(order_id)
    await age_self_links(owner_conn, order_id, 11)
    assert await self_link(order_id)
    before = [t for t, _b in await messages_to(phone)].count("RESULT_READY")
    await add_report(client, H(w.near), order_id, ["HBA1C"])                   # still partial: LIPID pending
    after = [t for t, _b in await messages_to(phone)].count("RESULT_READY")
    assert after == before + 1


async def test_self_link_text_never_counts_toward_the_routine_ceiling(client, make_member_key, owner_conn):
    """*Kills:* the exclusion missing in ``ceiling.texts_today``."""
    from app.db import SessionLocal
    from app.messaging.ceiling import texts_today
    phone = "+919812360021"
    w, order_id = await choice_order(client, make_member_key, owner_conn, phone)
    async with SessionLocal() as s:
        before = await texts_today(s, phone, w.clinic.member_id, w.clinic.member_id)
    assert await self_link(order_id)
    assert len(await new_link_texts(phone)) == 1
    async with SessionLocal() as s:
        assert await texts_today(s, phone, w.clinic.member_id, w.clinic.member_id) == before


async def test_self_link_text_is_essential_never_held(client, make_member_key, owner_conn, monkeypatch):
    """At the routine ceiling the new link still goes (queued, no hold row). *Kills:* ``text_class`` returning ROUTINE
    for PATIENT_NEW_LINK."""
    from app.config import get_settings
    from app.messaging.ceiling import TextClass, text_class
    from app.messaging.models import MessageTemplate
    assert text_class(MessageTemplate.PATIENT_NEW_LINK) == TextClass.ESSENTIAL
    monkeypatch.setattr(get_settings(), "PATIENT_TEXTS_PER_PHONE_PER_DAY", 0)
    phone = "+919812360031"
    _w, order_id = await choice_order(client, make_member_key, owner_conn, phone)
    assert await self_link(order_id)
    assert len(await new_link_texts(phone)) == 1
    assert await count(owner_conn, "SELECT count(*) FROM phone_text_holds") == 0


async def test_self_link_never_counts_against_a_family_app_budget(client, make_member_key, owner_conn, monkeypatch):
    """The app's own-action budget counts only texts marked ``app_action``; the self link is not one of them, so an app
    at its last text can still act. *Kills:* ``app_action=True`` on the self-link text."""
    from app.config import get_settings
    from app.db import SessionLocal
    from app.messaging.ceiling import app_may_text
    from tests.family_helpers import family_body, family_world, place_family
    phone = "+919812360041"
    f = await family_world(client, make_member_key, owner_conn)
    o = await place_family(client, f.app, family_body("ASK_PATIENT", phone=phone))      # 1 app-action text
    monkeypatch.setattr(get_settings(), "APP_TEXTS_PER_PHONE_PER_DAY", 2)
    assert await self_link(o["id"])
    assert await count(owner_conn, "SELECT count(*) FROM outgoing_messages WHERE template = 'PATIENT_NEW_LINK' AND "
                       "NOT app_action AND sender_member_id = :a AND clinic_member_id IS NULL",
                       a=f.app.member_id) == 1
    async with SessionLocal() as s:
        assert await app_may_text(s, phone, f.app.member_id, 1)


# ============================================================================================ its own per-order limits
async def test_two_self_links_per_order_per_india_day(client, make_member_key, owner_conn):
    """Third link on one India day → nothing. The India day (database clock) is the unit, hour-proof (DONT-DO #64):
    (a) two links 1 minute before India midnight today are YESTERDAY's — a new link goes (*kills:* a rolling 24-hour
    window, and a UTC day when now is 18:30–24:00 UTC); (b) two links 1 minute after India midnight are TODAY's — refused
    (*kills:* a UTC day when now is 00:00–18:30 UTC)."""
    phone = "+919812360051"
    _w, order_id = await choice_order(client, make_member_key, owner_conn, phone)
    assert await self_link(order_id)
    await age_self_links(owner_conn, order_id, 11)
    assert await self_link(order_id)
    await age_self_links(owner_conn, order_id, 11)
    assert not await self_link(order_id)                                    # the third on this India day
    assert await self_links(owner_conn, order_id) == 2
    midnight = "(date_trunc('day', now() AT TIME ZONE 'Asia/Kolkata') AT TIME ZONE 'Asia/Kolkata')"
    # (a) yesterday in India, 1 minute before midnight: today has none → allowed
    await owner_conn.execute(text(f"UPDATE patient_links SET created_at = {midnight} - interval '1 minute' "
                                  "WHERE order_id = :o AND requested_by_patient"), {"o": order_id})
    assert await self_link(order_id)
    assert await self_links(owner_conn, order_id) == 3
    # (b) today in India, 1 minute after midnight (only when that is at least 11 minutes ago — the gap rule)
    usable = (await owner_conn.execute(text(f"SELECT {midnight} + interval '1 minute' < now() - interval '11 minutes'")
                                       )).scalar_one()
    if usable:
        await owner_conn.execute(text(f"UPDATE patient_links SET created_at = {midnight} + interval '1 minute' "
                                      "WHERE order_id = :o AND requested_by_patient"), {"o": order_id})
        assert not await self_link(order_id)
        assert await self_links(owner_conn, order_id) == 3


async def test_ten_minutes_between_self_links(client, make_member_key, owner_conn):
    """*Kills:* the minimum gap missing (or measured on the host clock against a database time)."""
    phone = "+919812360061"
    _w, order_id = await choice_order(client, make_member_key, owner_conn, phone)
    assert await self_link(order_id)
    assert not await self_link(order_id)
    await age_self_links(owner_conn, order_id, 9)
    assert not await self_link(order_id)
    await age_self_links(owner_conn, order_id, 2)                          # 11 minutes ago now
    assert await self_link(order_id)
    assert await self_links(owner_conn, order_id) == 2


async def test_caps_are_per_order_not_per_phone(client, make_member_key, owner_conn):
    """Order A on a phone uses up its 2 links; order B on the SAME phone still gets its link. *Kills:* a phone-keyed
    counter (DONT-DO #62)."""
    phone = "+919812360071"
    w, a = await choice_order(client, make_member_key, owner_conn, phone)
    _w, b = await choice_order(client, make_member_key, owner_conn, phone, w=w)
    assert await self_link(a)
    await age_self_links(owner_conn, a, 11)
    assert await self_link(a)
    await age_self_links(owner_conn, a, 11)
    assert not await self_link(a)
    assert await self_link(b)
    assert await self_links(owner_conn, b) == 1


async def test_lock_order_parties_then_order(client, make_member_key, owner_conn):
    """A renew racing a suspension of the order's sender (members row locked first, then the order — the global lock
    order) finishes without a deadlock, and with the consistent outcome: the suspended sender's CHOICE order gets no
    link. *Kills:* locking the order before the member rows (40P01 in one of the two)."""
    from tests.conftest import _owner_engine
    phone = "+919812360081"
    w, order_id = await choice_order(client, make_member_key, owner_conn, phone)
    engine = _owner_engine()
    try:
        async with engine.connect() as suspender:
            tx = await suspender.begin()
            await suspender.execute(text("SELECT id FROM members WHERE id = :m FOR UPDATE"), {"m": w.clinic.member_id})
            await suspender.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' "
                                         "WHERE id = :m"), {"m": w.clinic.member_id})
            renew = asyncio.create_task(self_link(order_id))
            await asyncio.sleep(0.6)                                    # the renew is now waiting on the member row
            assert not renew.done()
            await suspender.execute(text("SELECT id FROM orders WHERE id = :o FOR UPDATE"), {"o": order_id})
            await tx.commit()
        sent = await asyncio.wait_for(renew, timeout=30)
    finally:
        await engine.dispose()
    assert sent is False
    assert await self_links(owner_conn, order_id) == 0


# ============================================================================================ the text and the database
async def test_patient_new_link_is_a_secret_template_and_redacted_after_delivery(client, make_member_key, owner_conn):
    """The text holds a live link: it is a SECRET template and the database lets the worker blank it once delivered.
    *Kills:* the trigger's secret list not extended (the redaction would be refused)."""
    from app.db import SessionLocal
    from app.messaging.models import MessageTemplate
    from app.messaging.service import redact_old_secret_bodies
    from app.messaging.templates import REDACTED_BODY, SECRET_TEMPLATES
    assert MessageTemplate.PATIENT_NEW_LINK in SECRET_TEMPLATES
    phone = "+919812360091"
    _w, order_id = await choice_order(client, make_member_key, owner_conn, phone)
    assert await self_link(order_id)
    [sent] = await new_link_texts(phone)                                    # delivered by the worker
    assert re.search(r"onp_[A-Za-z0-9_-]{43}", sent)
    async with SessionLocal() as s:
        assert await redact_old_secret_bodies(s, 0) >= 1
        await s.commit()
    assert await new_link_texts(phone) == [REDACTED_BODY]


async def test_requested_by_patient_and_clinic_never_both(client, make_member_key, owner_conn, db_session):
    """As the service role; the rule is VALID (checked for every row, DONT-DO #65)."""
    phone = "+919812360101"
    _w, order_id = await choice_order(client, make_member_key, owner_conn, phone)
    nested = await db_session.begin_nested()
    with pytest.raises(DBAPIError, match="ck_patient_links_one_requester"):
        await db_session.execute(text("UPDATE patient_links SET requested_by_patient = true, requested_by_clinic = true "
                                      "WHERE order_id = :o"), {"o": order_id})
    await nested.rollback()
    assert (await owner_conn.execute(text("SELECT convalidated FROM pg_constraint WHERE conname = "
                                          "'ck_patient_links_one_requester'"))).scalar_one() is True
    from app.db import SessionLocal
    from app.orders import patients
    from app.orders.models import Order
    async with SessionLocal() as s:
        with pytest.raises(ValueError):
            await patients.issue_link(s, await s.get(Order, uuid.UUID(order_id)), by_clinic=True, by_patient=True)
        await s.rollback()


def test_no_raw_insert_into_patient_links_outside_issue_link():
    """DONT-DO #123: every link row is written by ``patients.issue_link`` — no raw INSERT or ORM construction elsewhere
    in the code or the tests (a seed would bypass the new column's meaning)."""
    pattern = re.compile(r"insert\s+into\s+patient_links|PatientLink\(|insert\(\s*PatientLink", re.IGNORECASE)
    offenders = []
    for path in [*BACKEND.joinpath("app").rglob("*.py"), *BACKEND.joinpath("tests").rglob("*.py")]:
        if path.name == Path(__file__).name:
            continue
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if pattern.search(line) and not line.lstrip().startswith(("class PatientLink(", "#")):
                offenders.append(f"{path.relative_to(BACKEND)}:{number}")
    assert offenders == ["app/orders/patients.py:" + str(_issue_link_line())], offenders


def _issue_link_line() -> int:
    lines = BACKEND.joinpath("app", "orders", "patients.py").read_text().splitlines()
    return next(i for i, line in enumerate(lines, 1) if "db.add(PatientLink(" in line)


async def test_self_link_audit_row_has_ids_only(client, make_member_key, owner_conn):
    """The audit row names the order, the link's purpose, the door and (web review round 2, Z-13) the order's sender and
    clinic — never the phone, a name or the token."""
    phone = "+919812360111"
    w, order_id = await choice_order(client, make_member_key, owner_conn, phone)
    assert await self_link(order_id, via="RENEW")
    row = (await owner_conn.execute(text(
        "SELECT actor_type, actor_user_id, subject_id, detail FROM audit_events WHERE action = "
        "'order.link_self_requested'"))).one()
    assert row.actor_type == "PUBLIC" and row.actor_user_id is None and row.subject_id == order_id
    assert row.detail == {"order_id": order_id, "purpose": "CHOICE", "via": "RENEW",
                          "sender_member_id": str(w.clinic.member_id), "clinic_member_id": str(w.clinic.member_id)}
    assert "0111" not in str(row) and "onp_" not in str(row)


async def test_the_text_goes_to_the_orders_phone_with_its_reference(client, make_member_key, owner_conn):
    """The new link reaches the ORDER's phone, names the order's short reference and the doctor, and opens the order."""
    from tests.test_patient_links import open_order
    phone = "+919812360121"
    _w, order_id = await choice_order(client, make_member_key, owner_conn, phone)
    assert await self_link(order_id)
    [sent] = await new_link_texts(phone)
    ref = order_id.replace("-", "")[:8].upper()
    assert f"{ref[:4]}-{ref[4:]}" in sent and "Dr. Test Rao" in sent
    token = re.search(r"(onp_[A-Za-z0-9_-]{43})", sent).group(1)
    patient = await open_order(client, phone, token)
    assert (await client.get("/api/v1/patient/order", headers=patient)).json()["id"] == order_id


async def test_patient_new_link_must_name_its_sender_in_the_database(db_session):
    """The new text is a patient text: the database refuses one without the sender whose order caused it (0048's
    trigger, extended by 0076 — with its fixed search_path kept). *Kills:* 0076 not extending the sender list."""
    from app.security import contacts, crypto
    p = contacts.protect_phone("+919812360131")
    hf, ef = contacts.current_fingerprints()
    nested = await db_session.begin_nested()
    with pytest.raises(DBAPIError, match="names the sender"):
        await db_session.execute(text(
            "INSERT INTO outgoing_messages (template, channel, destination_digest, destination_encrypted, "
            "destination_mask, body_encrypted, hmac_key_fp, enc_key_fp) VALUES ('PATIENT_NEW_LINK', 'SMS', :d, :e, :m, "
            ":b, :h, :f)"), {"d": p.digest, "e": p.encrypted, "m": p.mask, "b": crypto.encrypt("x"), "h": hf, "f": ef})
    await nested.rollback()
    config = (await db_session.execute(text("SELECT proconfig FROM pg_proc WHERE proname = "
                                            "'outgoing_messages_patient_sender'"))).scalar_one()
    assert config == ["search_path=pg_catalog, public, pg_temp"]
